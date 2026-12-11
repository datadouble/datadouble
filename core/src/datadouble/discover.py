# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a spec's sources to help write the spec (``datadouble discover``).

Writing the first spec for a production database means deciding which tables
to leave out, how much of each to copy for each size, and which columns hold
personal data. ``discover`` gathers the evidence for those decisions with
bounded, read-only queries, and writes it for a person or an AI agent to
decide with. It never edits the spec.

At the ``profile`` level, the default, sampled values are read into memory
and reduced to counts, classes and shapes there: nothing written holds a data
value (decision 55). At the ``sample`` level, a few rows per table are also
written to a separate file, only once the operator has named where those
values will go. Both levels read the source, so both run only inside the
privacy boundary (decision 98).

The engine work is behind :class:`~datadouble.engine.Profiling`; everything
here is engine-neutral heuristics over what the adapter returns.
"""

import concurrent.futures
import contextvars
import datetime as dt
import getpass
import json
import math
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datadouble import progress
from datadouble.boundary import require_inside
from datadouble.catalog import Catalog, Column, ColumnKind, Table
from datadouble.classify import (
    PERSONAL,
    Brief,
    BriefColumn,
    Classifier,
    ClassifyError,
    Judge,
    Judged,
    Judgement,
    Kind,
    ModelEntry,
    ModelSettingsError,
    Row,
    Verdict,
    load_models,
    select,
)
from datadouble.engine import (
    EngineError,
    Profile,
    Profiling,
    SampleMethod,
    SampleRow,
    SourceSession,
    TableStats,
    utc,
)
from datadouble.locales import Detector, packs
from datadouble.names import ColumnName, SourceName, TableName
from datadouble.pii import Detectors
from datadouble.planner import SourceCatalog, collisions, merge, misfit
from datadouble.registry import Registry, RegistryError
from datadouble.resolve import ResolveError, Resolver
from datadouble.run import catalogs
from datadouble.spec import (
    FakerKind,
    FakerRule,
    FormatPreservingOptions,
    FormatPreservingRule,
    HashOptions,
    HashRule,
    Locale,
    NullOptions,
    NullRule,
    PathRule,
    PathsRule,
    Rule,
    ScrubKind,
    ScrubRule,
    Spec,
)

BUNDLE_VERSION: Literal[1] = 1
"""The version of the bundle's schema; it changes whenever a field changes meaning or goes."""

DEFAULT_WINDOWS = (7, 30, 90, 365)
"""The time windows, in days, that volumes and sizes are estimated for."""

_STALE_DAYS = 365
_JSON_PATHS = 200
_JSON_DEPTH = 8
_TEXT_CELL = 500
_SHORT_TEXT = 32
_HIGH_SHARE = 0.01
LABEL_SCORE = 0.8
"""A model label makes a column a high gap only if its best score reaches this..."""

SPARSE = 20
"""A text or JSON column with fewer non-empty sampled values than this gets a top-up."""
LABEL_SHARE = 0.2
"""...and it found its kind in at least this share of the values it read."""
SHORT_SHARE = 0.8
"""A column is short text when at least this share of its sampled values are 32 characters
or fewer..."""
DISTINCT_SHARE = 0.2
"""...and few distinct: at most this share of its sampled values. A model label alone
makes such a column a review gap at most, since place names, such as states or counties,
are the model's usual mistake for names."""
_MATCHED_SHARE = 0.95


class DiscoverError(Exception):
    """A discover request that cannot be carried out."""


class Level(StrEnum):
    """How much of the source's data ``discover`` may write out.

    ``profile`` writes counts, classes and shapes only. ``sample`` also writes a
    few rows per table to a separate file, for a reviewer who must read values.
    """

    PROFILE = "profile"
    SAMPLE = "sample"


class Treatment(StrEnum):
    """What the spec does with a table today."""

    COPIED = "copied"
    STRUCTURE_ONLY = "structure-only"
    EXCLUDED = "excluded"


class Signal(StrEnum):
    """Kinds of personal data found in sampled values.

    The first four are the PII scan's detectors (decision 55). ``ipv4`` is
    discover's own, for any IPv4 address outside the reserved ranges, and
    ``ip-address`` is the scan's, for a public IPv6 address.
    """

    EMAIL = Detector.EMAIL.value
    PAYMENT_CARD = Detector.PAYMENT_CARD.value
    US_SSN = Detector.US_SSN.value
    PHONE = Detector.PHONE.value
    IPV4 = "ipv4"
    IP_ADDRESS = Detector.IP_ADDRESS.value


class Hint(StrEnum):
    """Kinds of personal data a column's name suggests."""

    FIRST_NAME = "first-name"
    LAST_NAME = "last-name"
    NAME = "name"
    USER_NAME = "user-name"
    EMAIL = "email"
    PHONE = "phone"
    ADDRESS = "address"
    CITY = "city"
    POSTCODE = "postcode"
    BIRTH_DATE = "birth-date"
    IP = "ip"
    NATIONAL_ID = "national-id"
    CREDENTIAL = "credential"


class ValueClass(StrEnum):
    """The shape of a value inside a JSON document, reported instead of the value."""

    EMAIL = "email"
    PHONE = "phone"
    PAYMENT_CARD = "payment-card"
    US_SSN = "us-ssn"
    IPV4 = "ipv4"
    IP_ADDRESS = "ip-address"
    URL = "url"
    DATE = "date"
    NUMBER = "number"
    BOOLEAN = "boolean"
    NULL = "null"
    SHORT_TEXT = "short-text"
    LONG_TEXT = "long-text"


class Severity(StrEnum):
    """How sure discover is that an uncovered column holds personal data.

    ``high``: sampled values matched a detector. ``review``: only the column's
    name, or a value class inside its JSON, suggests it.
    """

    HIGH = "high"
    REVIEW = "review"


_PERSONAL_CLASSES = frozenset(
    {
        ValueClass.EMAIL,
        ValueClass.PHONE,
        ValueClass.PAYMENT_CARD,
        ValueClass.US_SSN,
        ValueClass.IPV4,
        ValueClass.IP_ADDRESS,
    }
)

_HINTS: tuple[tuple[re.Pattern[str], Hint], ...] = tuple(
    (re.compile(pattern), hint)
    for pattern, hint in (
        (r"(^|_)(first_?name|given_?name|fname)($|_)", Hint.FIRST_NAME),
        (r"(^|_)(last_?name|surname|family_?name|lname)($|_)", Hint.LAST_NAME),
        (r"(^|_)(user_?name|login)($|_)", Hint.USER_NAME),
        (r"(^|_)(full_?name|contact_?name|display_?name|name)$", Hint.NAME),
        (r"e_?mail", Hint.EMAIL),
        (r"(^|_)(phone|mobile|cell|fax|tel)", Hint.PHONE),
        (r"(^|_)(address|street|addr)(_?\d)?($|_)", Hint.ADDRESS),
        (r"(^|_)city($|_)", Hint.CITY),
        (r"(^|_)(zip|zip_?code|postcode|postal_?code)($|_)", Hint.POSTCODE),
        (r"(birth|(^|_)dob($|_))", Hint.BIRTH_DATE),
        (r"(^|_)(ip|ip_?address|ipv4|remote_?addr)($|_)", Hint.IP),
        (r"(ssn|social_?security|national_?id|tax_?id|passport)", Hint.NATIONAL_ID),
        (r"(password|passwd|secret|token|api_?key)", Hint.CREDENTIAL),
    )
)

_SHADOWED: Mapping[Hint, set[Hint]] = {
    Hint.NAME: {Hint.FIRST_NAME, Hint.LAST_NAME, Hint.USER_NAME},
    Hint.ADDRESS: {Hint.IP},
}
"""General hints that a more specific one replaces: ``first_name`` is not also a ``name``."""

_NO_HINTS = frozenset(
    {ColumnKind.BOOLEAN, ColumnKind.INTEGER, ColumnKind.DECIMAL, ColumnKind.FLOAT}
)

_FAKERS: Mapping[Signal | Hint, FakerKind] = {
    Signal.EMAIL: FakerKind.EMAIL,
    Signal.PHONE: FakerKind.PHONE_NUMBER,
    Signal.IPV4: FakerKind.IPV4,
    Hint.FIRST_NAME: FakerKind.FIRST_NAME,
    Hint.LAST_NAME: FakerKind.LAST_NAME,
    Hint.NAME: FakerKind.NAME,
    Hint.USER_NAME: FakerKind.USER_NAME,
    Hint.EMAIL: FakerKind.EMAIL,
    Hint.PHONE: FakerKind.PHONE_NUMBER,
    Hint.ADDRESS: FakerKind.STREET_ADDRESS,
    Hint.CITY: FakerKind.CITY,
    Hint.POSTCODE: FakerKind.POSTCODE,
    Hint.BIRTH_DATE: FakerKind.DATE_OF_BIRTH,
    Hint.IP: FakerKind.IPV4,
}

_WORD = re.compile(
    r"(^|_)(bak|backup|old|tmp|temp|test|copy|archive|deleted|dup|scratch)(_|\d|$)", re.IGNORECASE
)
_DATED = re.compile(r"_\d{6,8}$")
_IPV4 = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://\S+$", re.IGNORECASE)
_DATE = re.compile(
    r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?(Z|[+-]\d{2}(:?\d{2})?)?$"
)
_NUMBER = re.compile(r"^-?\d+(\.\d+)?([eE][+-]?\d+)?$")
_DATA_KEY = re.compile(
    r"^(-?\d+(\.\d+)?|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|\d{4}-\d{2}-\d{2}.*|[0-9a-f]{16,})$",
    re.IGNORECASE,
)
_MEMBER = re.compile(r"""[^.\[\]\s'"*]+""")
_HIDDEN = re.compile(r"\.\*|\.<[a-z0-9-]+>")
_PROSE_SHARE = 0.5
_KEY_LENGTH = 40
_KEY_DOCUMENTS = 10
_KEY_SHARE = 0.01
_OCTET = 255
_PRIVATE = 0o600
_KILO = 1024
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TIME_NAMES: tuple[tuple[str, ...], ...] = (
    ("created", "inserted", "added"),
    ("date", "time", "_at", "_on"),
    ("updated", "modified", "changed"),
)


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class Acknowledgment(_Model):
    """Who agreed, and when, that sampled values may go to a named destination."""

    destination: str
    """Where the sampled values will go, as the operator wrote it."""
    by: str
    """The operating-system user who ran discover."""
    at: dt.datetime


class WindowCount(_Model):
    """How many rows fall in one time window."""

    days: int | None
    """The window's length; None for every row."""
    rows: int | None
    """Rows in the window; None when it could not be counted or estimated."""
    estimated: bool
    """Whether ``rows`` was estimated from the sample rather than counted."""


class TimeProfile(_Model):
    """The table's best time column, and how its rows spread over time."""

    column: ColumnName
    indexed: bool
    newest: dt.datetime | None
    windows: tuple[WindowCount, ...]


class JsonPath(_Model):
    """A key path inside a JSON column, and the classes of its values."""

    path: str
    """Such as ``$.contact.email`` or ``$.items[*].sku``."""
    seen: int
    """Sampled documents in which the path holds a value."""
    classes: dict[ValueClass, int]


class ModelLabel(_Model):
    """What the model found in one column, or one JSON path of it, as counts and scores only."""

    path: str | None
    """The JSON path, as in ``json_paths``; None for the column's own values."""
    kind: Kind
    checked: int
    """Sampled values the model read."""
    hits: int
    """Of those, values in which it found at least one ``kind``."""
    max_score: float
    """The highest confidence of any span it found, from 0 to 1."""
    mean_score: float
    """The mean of each hit value's highest confidence."""
    cut: int = 0
    """Of the values checked, those longer than the model reads, so cut before it read them."""


class ColumnVerdict(_Model):
    """A generative model's judgement of one column, or one JSON path in it (decision 185)."""

    path: str | None
    """The JSON path, as in ``json_paths``; None for the column's own values."""
    kind: Judged
    confidence: float
    """The highest confidence any call gave this kind, from 0 to 1."""
    agreed: int
    """Calls that gave this kind."""
    calls: int
    """Calls that judged the table, each with different rows."""


class ClassifierInfo(_Model):
    """Which model labelled or judged the columns, from the machine's model list (decision 181)."""

    name: str
    kind: str
    model: str
    languages: tuple[str, ...]
    checked: int
    """Values (span model) or rows (judge) sent to the model, across every table."""
    dropped: int
    """Pieces of the model's answers dropped as malformed: offsets outside the text,
    columns or paths the table doesn't have, unknown kinds or scores outside 0 to 1."""
    judged: int = 0
    """Tables a generative model judged whole (decision 185); zero for a span model."""
    calls: int = 0
    """Calls made to judge them."""


class ColumnProfile(_Model):
    """What the sample showed about one column, as counts only."""

    column: ColumnName
    kind: ColumnKind
    sampled: int
    """Non-null values sampled."""
    signals: dict[Signal, int] = Field(default_factory=dict[Signal, int])
    """Sampled values that matched each detector."""
    hints: tuple[Hint, ...] = ()
    """What the column's name suggests."""
    json_paths: tuple[JsonPath, ...] = ()
    prose: int = 0
    """Sampled values that read as free text: longer than 32 characters, with spaces."""
    covered: bool
    """Whether the spec has an anonymization rule for the column."""
    labels: tuple[ModelLabel, ...] = ()
    """What the model found, when one labelled the column."""
    short: int = 0
    """Sampled values of 32 characters or fewer."""
    distinct: int = 0
    """Distinct sampled values."""
    topped_up: int = 0
    """Of the values sampled, those read by a second sample of the column's own non-empty
    values, because the first found too few (decision 185)."""
    verdicts: tuple[ColumnVerdict, ...] = ()
    """What a generative model judged the column, or its JSON paths, to hold."""


class TableProfile(_Model):
    """One table: its size, its time profile, and the columns worth a look."""

    table: str
    source: SourceName
    treatment: Treatment
    rows: int | None
    bytes: int | None
    written: dt.datetime | None
    """The engine's last-write time, where it keeps one."""
    sampled: int
    """Rows sampled; zero for tables the spec does not copy."""
    sampling: SampleMethod | None = None
    """How the engine chose the rows; None when nothing was sampled."""
    time: TimeProfile | None
    columns: tuple[ColumnProfile, ...]
    """Columns with a signal, a hint or JSON paths; others are left out."""
    clutter: bool
    """Whether the name looks like a backup, copy, test or temporary table."""
    stale: bool
    """Whether nothing is known to have been written in the last year."""


class InferredReference(_Model):
    """A reference the schema does not declare, and how well it holds on a sample."""

    child: str
    column: ColumnName
    parent: str
    key: ColumnName
    checked: int
    matched: int


class Gap(_Model):
    """A column that looks personal and that the spec copies without a rule."""

    table: str
    column: ColumnName
    found: str
    """What was found, in words, as counts and classes only."""
    severity: Severity
    recommendation: str


class SizeEstimate(_Model):
    """Roughly how big a copy seeded to one time window would be."""

    days: int | None
    """The window; None for every row."""
    rows: int
    bytes: int
    seeds: dict[str, str]
    """Seeds that cut every table with a time column to the window, and copy the rest whole."""


class Suggestions(_Model):
    """Heuristic spec changes, for a person to review; never applied by discover."""

    exclude: tuple[str, ...] = ()
    virtual_fks: tuple[str, ...] = ()
    anonymize: dict[str, dict[ColumnName, Rule]] = Field(
        default_factory=dict[str, dict[ColumnName, Rule]]
    )


class Bundle(_Model):
    """Everything discover found, as counts, classes and shapes: the agent's input."""

    version: Literal[1] = BUNDLE_VERSION
    spec: str
    engine: str
    level: Level
    as_of: dt.datetime
    sample_rows: int
    acknowledgment: Acknowledgment | None
    tables: tuple[TableProfile, ...]
    references: tuple[InferredReference, ...]
    gaps: tuple[Gap, ...]
    sizes: tuple[SizeEstimate, ...]
    suggestions: Suggestions
    classifier: ClassifierInfo | None = None
    """The model that labelled values, or None when none ran."""
    skipped: tuple[str, ...]
    """Queries that failed or ran past the time limit, each with the reason; their numbers
    are estimated from the sample or missing."""


@dataclass(frozen=True, slots=True)
class Options:
    """How to run discover."""

    output: Path
    level: Level = Level.PROFILE
    destination: str | None = None
    """Where sampled values will go; needed at the ``sample`` level only."""
    sample_rows: int = 1000
    """Rows sampled per table to look for personal data, and values checked per reference."""
    sample_values: int = 5
    """Rows per table written to ``samples.json`` at the ``sample`` level."""
    timeout: int = 30
    """Seconds each query may run."""
    windows: tuple[int, ...] = DEFAULT_WINDOWS
    label_values: int = 50
    """Sampled values per column, or per JSON path, that the model reads."""
    label_characters: int = 2000
    """Characters of each value the model reads; the rest is cut off."""
    label_table_values: int = 200
    """Values per table, across its columns and paths, that the model reads."""
    sparse_values: int = 50
    """Non-empty values a sparse column's top-up reads (decision 185)."""
    sparse_columns: int = 20
    """Sparse columns per table that get a top-up, in the table's column order."""
    judge_characters: int = 500
    """Characters of each value a generative model judging a table reads."""
    judge_call_characters: int = 100_000
    """Characters of rows in one call to judge a table, roughly 25,000 tokens."""
    judge_calls: int = 3
    """Calls per table at most, each with different rows."""
    judge_call_entries: int = 40
    """Columns and JSON paths one call asks about at most; a wider table is split (#279)."""
    models: tuple[ModelEntry, ...] | None = None
    """The machine's model list; None reads it from ``DATADOUBLE_MODELS``."""


@dataclass(frozen=True, slots=True)
class Discovered:
    """The bundle, and the files written."""

    bundle: Bundle
    files: tuple[Path, ...]


def operator() -> str:
    """The operating-system user running discover, for the acknowledgment."""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return f"uid {os.getuid()}"


def hints(name: str, kind: ColumnKind = ColumnKind.TEXT) -> tuple[Hint, ...]:
    """What a column's name suggests it holds, given its kind.

    Booleans and numbers take no hints (``email_verified`` holds no email),
    and dates and times only ``birth-date`` (``token_expires_at`` holds no
    token).
    """
    if kind in _NO_HINTS:
        return ()
    snake = _CAMEL.sub("_", name).lower()
    found = {hint for pattern, hint in _HINTS if pattern.search(snake)}
    if kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP, ColumnKind.TIME}:
        found &= {Hint.BIRTH_DATE}
    return tuple(hint for hint in Hint if hint in found and not _SHADOWED.get(hint, set()) & found)


def _ipv4(value: str) -> bool:
    for match in _IPV4.finditer(value):
        octets = [int(part) for part in match[1].split(".")]
        if max(octets) > _OCTET:
            continue
        if octets[:3] == [192, 0, 2] or octets[0] in {0, 127}:
            continue
        return True
    return False


_US = Detectors(packs((Locale.US,)))
"""The ``us`` pack's detectors, whose kinds the signals name."""


def signals(value: str) -> tuple[Signal, ...]:
    """The personal data a sampled value appears to hold."""
    detected = _US.detect(value)
    found = [Signal(d.value) for d in detected if d is not Detector.IP_ADDRESS]
    if _ipv4(value):
        found.append(Signal.IPV4)
    elif Detector.IP_ADDRESS in detected:
        found.append(Signal.IP_ADDRESS)
    return tuple(found)


type Scalar = str | bool | int | float | None
"""A leaf of a JSON document."""


def value_class(value: Scalar) -> ValueClass:
    """The class of one leaf value inside a JSON document."""
    match value:
        case None:
            return ValueClass.NULL
        case bool():
            return ValueClass.BOOLEAN
        case int() | float():
            return ValueClass.NUMBER
        case _:
            return _text_class(value)


def _text_class(value: str) -> ValueClass:
    found = signals(value)
    if found:
        return ValueClass(found[0].value)
    text = value.strip()
    if _URL.match(text):
        return ValueClass.URL
    if _DATE.match(text):
        return ValueClass.DATE
    if _NUMBER.match(text):
        return ValueClass.NUMBER
    return ValueClass.SHORT_TEXT if len(text) <= _SHORT_TEXT else ValueClass.LONG_TEXT


def json_key(key: str) -> str:
    """A key as a path shows it: a key that looks like data becomes ``<kind>`` or ``*``.

    Documents that use data as keys, such as a map from email address to
    settings, would otherwise put values into the paths.
    """
    found = signals(key)
    if found:
        return f"<{found[0]}>"
    if len(key) > _KEY_LENGTH or _DATA_KEY.match(key):
        return "*"
    return key


type _Parts = tuple[str | None, ...]
"""A path inside a document as raw keys, with None for an array's items."""


def _leaves(value: JsonValue, parts: _Parts) -> Iterator[tuple[_Parts, Scalar]]:
    if isinstance(value, dict | list) and len(parts) >= _JSON_DEPTH:
        yield parts, "…"
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, (*parts, key))
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item, (*parts, None))
    else:
        yield parts, value


def _step(key: str) -> str:
    """A key as one step of a path that ``paths`` rules accept: ``.key`` or ``["key"]``."""
    if _MEMBER.fullmatch(key):
        return f".{key}"
    if '"' not in key:
        return f'["{key}"]'
    if "'" not in key:
        return f"['{key}']"
    return ".*"


def _documents(values: Sequence[str]) -> list[list[tuple[_Parts, Scalar]]]:
    """The leaves of each sampled value that is a JSON object or array."""
    found: list[list[tuple[_Parts, Scalar]]] = []
    for text in values:
        try:
            document: JsonValue = json.loads(text)
        except ValueError:
            continue
        if isinstance(document, (dict, list)):
            found.append(list(_leaves(document, ())))
    return found


def json_paths(values: Sequence[str]) -> tuple[JsonPath, ...]:
    """Key paths in sampled JSON documents and the classes of their values.

    Values that are not JSON objects or arrays are ignored. A key stays in a
    path only when it does not look like data (:func:`json_key`) and appears
    in at least 10 sampled documents and at least 1% of them, the PII scan's
    rule for naming a key; otherwise it shows as ``*``. So a document that
    uses names or IDs as keys shows its shape, not its keys. At most 200 paths are
    kept, the most often seen first, and paths stop eight levels deep.
    """
    documents = _documents(values)
    shown = _namer(documents)
    seen: Counter[str] = Counter()
    classes: dict[str, Counter[ValueClass]] = {}
    for leaves in documents:
        paths: set[str] = set()
        for parts, leaf in leaves:
            path = shown(parts)
            classes.setdefault(path, Counter())[value_class(leaf)] += 1
            paths.add(path)
        seen.update(paths)
    ranked = sorted(seen, key=lambda path: (-seen[path], path))[:_JSON_PATHS]
    return tuple(
        JsonPath(path=path, seen=seen[path], classes=dict(sorted(classes[path].items())))
        for path in ranked
    )


def path_values(values: Sequence[str]) -> dict[str, list[Scalar]]:
    """Each JSON path's leaf values in the sampled documents.

    Paths are named as :func:`json_paths` names them. Values that are not
    JSON objects or arrays are ignored. An array's elements are leaves of
    the path that ends in ``[*]``.
    """
    documents = _documents(values)
    shown = _namer(documents)
    found: dict[str, list[Scalar]] = {}
    for leaves in documents:
        for parts, leaf in leaves:
            found.setdefault(shown(parts), []).append(leaf)
    return found


def _namer(documents: Sequence[Sequence[tuple[_Parts, Scalar]]]) -> Callable[[_Parts], str]:
    """How :func:`json_paths` shows a leaf's path, given every sampled document."""
    in_documents: Counter[tuple[_Parts, str]] = Counter()
    for leaves in documents:
        in_documents.update(
            {
                (parts[:i], part)
                for parts, _ in leaves
                for i, part in enumerate(parts)
                if part is not None
            }
        )
    needed = max(_KEY_DOCUMENTS, _KEY_SHARE * len(documents))

    def shown(parts: _Parts) -> str:
        path = "$"
        for i, part in enumerate(parts):
            if part is None:
                path += "[*]"
                continue
            key = json_key(part)
            if key == part and in_documents[parts[:i], part] < needed:
                key = "*"
            path += _step(key) if key == part else f".{key}"
        return path

    return shown


_LABELLED_CLASSES = frozenset({ValueClass.SHORT_TEXT, ValueClass.LONG_TEXT})


type _Inputs = dict[str | None, tuple[list[str], int]]
"""What the model reads of one column: per path, the values cut to size and how many were cut."""


def _label_inputs(texts: Sequence[str]) -> dict[str | None, list[str]]:
    """The text a model should read: each JSON path's strings, or the values themselves.

    A column whose sampled values include JSON objects or arrays gives its
    string leaves, grouped by path as :func:`json_paths` names them; any
    other column gives its values. Either way only short and long text goes,
    not values the detectors already class, such as emails or dates.
    """
    documents = _documents(texts)
    if not documents:
        return {None: [t for t in texts if _text_class(t) in _LABELLED_CLASSES]}
    shown = _namer(documents)
    groups: dict[str | None, list[str]] = {}
    for leaves in documents:
        for parts, leaf in leaves:
            if isinstance(leaf, str) and _text_class(leaf) in _LABELLED_CLASSES:
                groups.setdefault(shown(parts), []).append(leaf)
    return groups


def time_column(table: Table, indexed: frozenset[ColumnName]) -> Column | None:
    """The column that best says when a row was written: indexed first, then by name.

    Columns whose names suggest personal data, such as ``dob``, are never
    chosen, since their newest value would describe a person.
    """
    candidates = [
        c
        for c in table.columns
        if c.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP} and not hints(c.name, c.kind)
    ]

    def rank(column: Column) -> tuple[int, int]:
        name = column.name.lower()
        tier = next(
            (n for n, words in enumerate(_TIME_NAMES) if any(w in name for w in words)),
            len(_TIME_NAMES),
        )
        return (0 if column.name in indexed else 1, tier)

    return min(candidates, key=rank, default=None)


def clutter(name: TableName) -> bool:
    """Whether a table's name looks like a backup, copy, test or temporary table."""
    return bool(_WORD.search(name.name) or _DATED.search(name.name))


def parse_time(text: str) -> dt.datetime | None:
    """A sampled date or time, as UTC; None when it is not one."""
    try:
        return utc(dt.datetime.fromisoformat(text.strip()))
    except ValueError:
        return None


def suggest_rule(
    column: Column, found: Sequence[Signal | Hint], *, json_text: bool = False
) -> Rule | None:
    """The first rule the findings suggest that fits the column."""
    for item in found:
        candidates: list[Rule] = []
        if item in _FAKERS:
            candidates.append(FakerRule(faker=_FAKERS[item]))
        # The fakers make values the PII scan accepts (#238): cards that
        # fail Luhn, national IDs from never-issued ranges. A numeric column can't hold
        # them, and the scan reads only text and JSON, so format_preserving is safe there.
        if item is Signal.PAYMENT_CARD:
            options = FormatPreservingOptions(luhn=True)
            candidates.append(FakerRule(faker=FakerKind.CREDIT_CARD))
            candidates.append(FormatPreservingRule(format_preserving=options))
        if item in {Signal.US_SSN, Hint.NATIONAL_ID}:
            candidates.append(FakerRule(faker=FakerKind.NATIONAL_ID))
            candidates.append(FormatPreservingRule(format_preserving=FormatPreservingOptions()))
        if item is Hint.CREDENTIAL:
            candidates.append(HashRule(hash=HashOptions()))
        candidates.append(NullRule(null=NullOptions()))
        for rule in candidates:
            if misfit(column, rule, json_text=json_text) is None:
                return rule
    return None


def describe_rule(rule: Rule) -> str:
    """A rule in words, such as ``faker `email```."""
    match rule:
        case FakerRule():
            return f"faker `{rule.faker}`"
        case FormatPreservingRule():
            return "format_preserving" + (" (with luhn)" if rule.format_preserving.luhn else "")
        case HashRule():
            return "hash"
        case ScrubRule():
            return f"scrub `{', '.join(rule.scrub)}`"
        case PathsRule():
            return f"paths ({', '.join(f'`{p}`' for p in rule.paths)})"
        case _:
            return "null"


type _Kept = tuple[Brief, list[Row], dict[str, list[str]]]
"""What a judge reads of one table: its schema, rows and sparse columns' top-ups."""


def slices(rows: Sequence[Row], budget: int, calls: int) -> list[list[Row]]:
    """``rows`` dealt into at most ``calls`` groups of about ``budget`` characters each.

    Rows are dealt in turn, so each group takes rows from across the sample. As
    few groups are made as hold every row; rows that fit in none are left out,
    and a group holds at least one row whatever its size.
    """
    sizes = [len(json.dumps(row, ensure_ascii=False)) for row in rows]
    count = max(1, min(calls, math.ceil(sum(sizes) / max(budget, 1))))
    groups: list[list[Row]] = [[] for _ in range(count)]
    used = [0] * count
    for index, (row, size) in enumerate(zip(rows, sizes, strict=True)):
        group = index % count
        if not groups[group] or used[group] + size <= budget:
            groups[group].append(row)
            used[group] += size
    return [group for group in groups if group]


_FAILED_IN_A_ROW = 3
"""Tables whose calls fail in a row, after retries, before discover stops using the model."""


def parts(brief: Brief, cap: int) -> list[Brief]:
    """``brief`` split so each part asks about at most ``cap`` columns and JSON paths.

    A column counts once, and each of its paths once more. A column with more paths
    than fit goes on into the next part, which names it again with the rest of its
    paths; only the first part's verdict on the column itself is kept.
    """
    found: list[Brief] = []
    current: list[BriefColumn] = []
    size = 0
    for column in brief.columns:
        paths = column.paths
        while True:
            # The column, and one of its paths if it has any, must fit.
            if current and size + 1 + bool(paths) > cap:
                found.append(replace(brief, columns=tuple(current)))
                current, size = [], 0
            room = max(cap - size - 1, 1)
            current.append(replace(column, paths=paths[:room]))
            size += 1 + len(paths[:room])
            paths = paths[room:]
            if not paths:
                break
            found.append(replace(brief, columns=tuple(current)))
            current, size = [], 0
    found.append(replace(brief, columns=tuple(current)))
    return found


def merged(judgements: Sequence[Judgement]) -> dict[tuple[str, str | None], ColumnVerdict]:
    """One verdict per column or path from several calls' (decision 185).

    Any call saying personal makes it personal, with the kind most calls gave;
    ``agreed`` counts them, so calls that disagree show. ``location`` counts
    only where no call said personal, and ``none`` only where no call said
    either.
    """
    calls = len(judgements)
    seen: dict[tuple[str, str | None], list[Verdict]] = {}
    for judgement in judgements:
        best: dict[tuple[str, str | None], Verdict] = {}
        for verdict in judgement.verdicts:
            key = (verdict.column, verdict.path)
            if key not in best or verdict.confidence > best[key].confidence:
                best[key] = verdict
        for key, verdict in best.items():
            seen.setdefault(key, []).append(verdict)
    found: dict[tuple[str, str | None], ColumnVerdict] = {}
    for key, verdicts in seen.items():
        personal = [v for v in verdicts if v.kind in PERSONAL]
        places = [v for v in verdicts if v.kind is Judged.LOCATION]
        pool = personal or places or verdicts
        counts = Counter(v.kind for v in pool)
        top = {k: max(v.confidence for v in pool if v.kind is k) for k in counts}
        kind = max(counts, key=lambda k: (counts[k], top[k]))
        found[key] = ColumnVerdict(
            path=key[1], kind=kind, confidence=round(top[kind], 3), agreed=counts[kind], calls=calls
        )
    return found


class _Discovery:
    """One discover run over every source of a spec."""

    def __init__(
        self,
        spec: Spec,
        sources: Sequence[SourceCatalog],
        options: Options,
        *,
        json_text: bool,
    ) -> None:
        self.spec = spec
        self.json_text = json_text
        self.options = options
        self.as_of = dt.datetime.now(dt.UTC).replace(microsecond=0)
        self.catalog: Catalog = merge(sources)
        self.resolver = Resolver(self.catalog, case_sensitive=spec.case_sensitive)
        self.source_of = {t.name: s.name for s in sources for t in s.catalog.tables}
        self.treatments = self._treatments()
        self.covered = self._covered()
        self.skipped: list[str] = []
        self.samples: dict[str, list[dict[str, str | None]]] = {}
        self.classifier: Classifier | None = None
        self.entry: ModelEntry | None = None
        self.checked = 0
        self.dropped = 0
        self.pending: dict[str, dict[ColumnName, _Inputs]] = {}
        self.judge: Judge | None = None
        self._judging = threading.Lock()
        self.kept: dict[str, _Kept] = {}
        self.unlisted: dict[str, dict[ColumnName, ColumnProfile]] = {}
        self.judged = 0
        self.calls = 0
        self.failed_in_a_row = 0

    def _treatments(self) -> dict[TableName, Treatment]:
        found = dict.fromkeys(self.catalog.names(), Treatment.COPIED)
        for pattern in self.spec.structure_only:
            for name in self.resolver.glob(pattern):
                found[name] = Treatment.STRUCTURE_ONLY
        for pattern in self.spec.exclude:
            for name in self.resolver.glob(pattern):
                found[name] = Treatment.EXCLUDED
        return found

    def _covered(self) -> set[tuple[TableName, ColumnName]]:
        covered: set[tuple[TableName, ColumnName]] = set()
        for table_text, rules in self.spec.anonymize.items():
            try:
                table = self.resolver.table(table_text)
            except ResolveError:
                continue
            for column_text in rules:
                try:
                    covered.add((table.name, self.resolver.column_of(table, column_text).name))
                except ResolveError:
                    continue
        return covered

    def progress_name(self, table: Table) -> str:
        """How the progress line names a table; an excluded one is listed, never read."""
        if self.treatments[table.name] is Treatment.EXCLUDED:
            return f"{table.name} (excluded, not read)"
        return str(table.name)

    def _skip(self, what: str, error: EngineError) -> None:
        """Record a query that failed or ran past the time limit; discover carries on."""
        self.skipped.append(f"{what} skipped: {error}")

    def table(self, profile: Profile, table: Table, stats: TableStats | None) -> TableProfile:
        treatment = self.treatments[table.name]
        rows = stats.rows if stats else None
        indexed = frozenset(stats.indexed) if stats else frozenset[ColumnName]()
        chosen = time_column(table, indexed)
        sampled: Sequence[SampleRow] = ()
        method: SampleMethod | None = None
        columns = tuple(c for c in table.columns if c.kind is not ColumnKind.BINARY)
        if treatment is Treatment.COPIED and columns:
            try:
                taken = profile.sample(
                    table.name, tuple(c.name for c in columns), self.options.sample_rows, rows
                )
                sampled, method = taken.rows, taken.method
            except EngineError as error:
                self._skip(f"sampling {table.name}", error)
        if self.options.level is Level.SAMPLE and sampled:
            self.samples[str(table.name)] = [
                {
                    c.name: None if v is None else v[:_TEXT_CELL]
                    for c, v in zip(columns, row, strict=True)
                }
                for row in sampled[: self.options.sample_values]
            ]
        values: dict[ColumnName, list[str]] = {
            c.name: [v for row in sampled if (v := row[i]) is not None]
            for i, c in enumerate(columns)
        }
        spread = method not in {None, SampleMethod.WHOLE} and (rows is None or rows > len(sampled))
        more = self._top_up(profile, table, columns, values, rows) if spread else {}
        for name, extra in more.items():
            values[name] = [*values[name], *extra]
        time = None
        if chosen is not None and treatment is Treatment.COPIED:
            time = self._time(profile, table.name, chosen, stats, values[chosen.name])
        newest = time.newest if time else None
        written = stats.written if stats else None
        known = [moment for moment in (newest, written) if moment is not None]
        stale = bool(known) and max(known) < self.as_of - dt.timedelta(days=_STALE_DAYS)
        return TableProfile(
            table=str(table.name),
            source=self.source_of[table.name],
            treatment=treatment,
            rows=rows,
            bytes=stats.bytes if stats else None,
            written=written,
            sampled=len(sampled),
            sampling=method,
            time=time,
            columns=self._columns(table, columns, values, more, sampled),
            clutter=clutter(table.name),
            stale=stale,
        )

    def _top_up(
        self,
        profile: Profile,
        table: Table,
        columns: Sequence[Column],
        values: Mapping[ColumnName, Sequence[str]],
        rows: int | None,
    ) -> dict[ColumnName, list[str]]:
        """More non-empty values of text and JSON columns the sample found few of (decision 185).

        Asked only when the sample wasn't the whole table.
        """
        sparse = [
            c
            for c in columns
            if c.kind in {ColumnKind.JSON, ColumnKind.TEXT}
            and sum(1 for v in values[c.name] if v.strip()) < SPARSE
        ]
        found: dict[ColumnName, list[str]] = {}
        for column in sparse[: self.options.sparse_columns]:
            try:
                extra = profile.present(table.name, column.name, self.options.sparse_values, rows)
            except EngineError as error:
                self._skip(f"topping up {table.name}.{column.name}", error)
                continue
            if extra:
                found[column.name] = list(extra)
        return found

    def _columns(
        self,
        table: Table,
        columns: Sequence[Column],
        values: Mapping[ColumnName, Sequence[str]],
        more: Mapping[ColumnName, Sequence[str]],
        sampled: Sequence[SampleRow],
    ) -> tuple[ColumnProfile, ...]:
        found: list[ColumnProfile] = []
        unlisted: dict[ColumnName, ColumnProfile] = {}
        budget = self.options.label_table_values
        for column in columns:
            texts = values[column.name]
            counted: Counter[Signal] = Counter()
            for text in texts:
                counted.update(signals(text))
            textual = column.kind in {ColumnKind.JSON, ColumnKind.TEXT}
            paths = json_paths(texts) if textual else ()
            named = hints(column.name, column.kind)
            queued = self._queue(table.name, column.name, texts, budget) if textual else 0
            budget -= queued
            profiled = ColumnProfile(
                column=column.name,
                kind=column.kind,
                sampled=len(texts),
                prose=sum(1 for t in texts if len(t) > _SHORT_TEXT and " " in t.strip()),
                short=sum(1 for t in texts if len(t) <= _SHORT_TEXT),
                distinct=len(set(texts)),
                signals=dict(sorted(counted.items())),
                hints=named,
                json_paths=paths,
                covered=(table.name, column.name) in self.covered,
                topped_up=len(more.get(column.name, ())),
            )
            if counted or named or paths or queued:
                found.append(profiled)
            else:
                unlisted[column.name] = profiled
        if self.judge is not None and sampled:
            self.unlisted[str(table.name)] = unlisted
            self.kept[str(table.name)] = self._kept(table, columns, sampled, more, found)
        return tuple(found)

    def _kept(
        self,
        table: Table,
        columns: Sequence[Column],
        sampled: Sequence[SampleRow],
        more: Mapping[ColumnName, Sequence[str]],
        profiled: Sequence[ColumnProfile],
    ) -> "_Kept":
        """What the judge will read of a table: its schema, rows and top-ups, values cut short."""
        size = self.options.judge_characters
        paths = {c.column: tuple(p.path for p in c.json_paths) for c in profiled}
        brief = Brief(
            table=str(table.name),
            columns=tuple(
                BriefColumn(
                    name=str(c.name), type=c.type, nullable=c.nullable, paths=paths.get(c.name, ())
                )
                for c in columns
            ),
            primary_key=tuple(str(k) for k in table.primary_key),
            references=tuple(
                f"{', '.join(fk.columns)} -> {fk.target}.{', '.join(fk.target_columns)}"
                for fk in table.foreign_keys
            ),
        )
        rows: list[Row] = [
            {
                str(c.name): None if v is None else v[:size]
                for c, v in zip(columns, row, strict=True)
            }
            for row in sampled
        ]
        extra = {str(name): [v[:size] for v in values] for name, values in more.items()}
        return brief, rows, extra

    def _queue(
        self, table: TableName, column: ColumnName, texts: Sequence[str], budget: int
    ) -> int:
        """Keep what the model will read of a column, up to ``budget`` values; how many.

        Only text the detectors would class as short or long text goes to the
        model: emails, numbers, dates and the like have rules of their own. The
        model reads after every query is done, so no source connection waits on it.
        """
        if self.classifier is None:
            return 0
        cap, size = self.options.label_values, self.options.label_characters
        chosen: _Inputs = {}
        left = budget
        for path, values in _label_inputs(texts).items():
            taken = values[: min(cap, left)]
            if not taken:
                break
            chosen[path] = ([t[:size] for t in taken], sum(1 for t in taken if len(t) > size))
            left -= len(taken)
        if chosen:
            self.pending.setdefault(str(table), {})[column] = chosen
        return budget - left

    def label(self, profiled: Sequence[TableProfile]) -> list[TableProfile]:
        """Every table, with what the model found in the values queued for it."""
        if not self.pending:
            return list(profiled)
        began, values = time.monotonic(), 0
        found: list[TableProfile] = []
        for table in profiled:
            queued = self.pending.get(table.table)
            if not queued:
                found.append(table)
                continue
            started = time.monotonic()
            columns: list[ColumnProfile] = []
            for profiled_column in table.columns:
                inputs = queued.get(profiled_column.column)
                column = profiled_column
                if inputs:
                    labels = self.labels(table.table, column.column, inputs)
                    column = column.model_copy(update={"labels": labels})
                if column.signals or column.hints or column.json_paths or column.labels:
                    columns.append(column)
            count = sum(len(texts) for inputs in queued.values() for texts, _ in inputs.values())
            values += count
            progress.note(
                f"discover: labelled {table.table}, {count} values,"
                f" in {progress.duration(time.monotonic() - started)}"
            )
            found.append(table.model_copy(update={"columns": tuple(columns)}))
        progress.note(
            f"discover: labelled {values} values in {len(self.pending)} tables with model"
            f" {self._name()}, in {progress.duration(time.monotonic() - began)}"
        )
        return found

    def labels(self, table: str, column: str, chosen: "_Inputs") -> tuple[ModelLabel, ...]:
        """What the model finds in a column's queued text, or in each JSON path's strings."""
        if self.classifier is None:
            return ()
        flat = [text for texts, _ in chosen.values() for text in texts]
        try:
            answer = self.classifier.classify(flat, tuple(Kind))
        except ClassifyError as error:
            self.skipped.append(
                f"labelling with model {self._name()} stopped at {table}.{column}: {error}"
            )
            self.classifier = None
            return ()
        self.checked += len(flat)
        self.dropped += answer.dropped
        found: list[ModelLabel] = []
        offset = 0
        for path, (values, cut) in chosen.items():
            spans = answer.spans[offset : offset + len(values)]
            offset += len(values)
            for kind in Kind:
                best = [max((s.score for s in v if s.kind is kind), default=0.0) for v in spans]
                hit = [score for score in best if score > 0]
                if hit:
                    found.append(
                        ModelLabel(
                            path=path,
                            kind=kind,
                            checked=len(values),
                            hits=len(hit),
                            max_score=round(max(hit), 3),
                            mean_score=round(sum(hit) / len(hit), 3),
                            cut=cut,
                        )
                    )
        return tuple(found)

    def judge_tables(self, profiled: Sequence[TableProfile]) -> list[TableProfile]:
        """Every table, with the generative model's verdicts on the ones it judged.

        Up to the model entry's ``concurrency`` tables are judged at once. The result keeps
        the order of ``profiled``; progress lines arrive as each table finishes.
        """
        if not self.kept:
            return list(profiled)
        began = time.monotonic()
        workers = self.entry.concurrency if self.entry is not None else 1

        def one(table: TableProfile) -> TableProfile:
            kept = self.kept.get(table.table)
            if kept is None:
                return table
            started = time.monotonic()
            verdicts = self._judge(table.table, kept)
            if verdicts is None:
                return table
            took = progress.duration(time.monotonic() - started)
            order = [c.name for c in kept[0].columns]
            progress.note(f"discover: judged {table.table} in {took}: {findings(verdicts, order)}")
            return self._with_verdicts(table, verdicts)

        if workers == 1:
            found = [one(table) for table in profiled]
        else:
            # Each call runs in a copy of this context, so its progress lines still print.
            context = contextvars.copy_context()

            def in_context(table: TableProfile) -> TableProfile:
                return context.copy().run(one, table)

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                found = list(pool.map(in_context, profiled))
        progress.note(
            f"discover: judged {self.judged} tables in {self.calls} calls with model"
            f" {self._name()}, {workers} at a time, in"
            f" {progress.duration(time.monotonic() - began)}"
        )
        return found

    def _judge(
        self, table: str, kept: "_Kept"
    ) -> dict[tuple[str, str | None], ColumnVerdict] | None:
        """The merged verdicts of the table's calls; None if it got none.

        A table with more columns and JSON paths than ``judge_call_entries`` is split into
        parts (#279), each sent with its own columns' values, in up to ``judge_calls``
        calls. A call that still fails after its retries loses the table; after
        ``_FAILED_IN_A_ROW`` tables in a row, discover stops using the model. Safe to call
        from several threads: the counters change under ``_judging``.
        """
        brief, rows, more = kept
        budget = self.options.judge_call_characters
        found: dict[tuple[str, str | None], ColumnVerdict] = {}
        split = parts(brief, max(self.options.judge_call_entries, 2))
        if len(split) > 1:
            entries = sum(1 + len(c.paths) for c in brief.columns)
            progress.note(
                f"discover: judging {table} in {len(split)} parts: {entries} columns and paths"
            )
        answered = False
        for part in split:
            names = {c.name for c in part.columns}
            part_rows = [{k: v for k, v in row.items() if k in names} for row in rows]
            part_more = {k: v for k, v in more.items() if k in names}
            extra = len(json.dumps(part_more, ensure_ascii=False))
            judgements: list[Judgement] = []
            for chunk in slices(
                part_rows, max(budget - extra, budget // 2), self.options.judge_calls
            ):
                judge = self.judge
                if judge is None:
                    return None
                try:
                    answer = judge.judge(part, chunk, part_more)
                except ClassifyError as error:
                    self._failed(table, error)
                    return None
                with self._judging:
                    self.calls += 1
                    self.checked += len(chunk)
                    self.dropped += answer.dropped
                    if answer.unreadable:
                        self.skipped.append(
                            f"model {self._name()}'s answer for {table} couldn't be read"
                        )
                if not answer.unreadable:
                    judgements.append(answer)
            answered = answered or bool(judgements)
            for key, verdict in merged(judgements).items():
                found.setdefault(key, verdict)
        with self._judging:
            self.failed_in_a_row = 0
            if answered:
                self.judged += 1
        return found if answered else None

    def _failed(self, table: str, error: ClassifyError) -> None:
        """Record a table lost to a failed call; stop using the model after several in a row."""
        with self._judging:
            if self.judge is None:
                return
            self.failed_in_a_row += 1
            if self.failed_in_a_row >= _FAILED_IN_A_ROW:
                self.skipped.append(
                    f"judging with model {self._name()} stopped after {self.failed_in_a_row}"
                    f" tables in a row failed, the last {table}: {error}"
                )
                self.judge = None
            else:
                self.skipped.append(
                    f"judging {table} with model {self._name()} failed, so it has no verdicts:"
                    f" {error}"
                )

    def _with_verdicts(
        self, table: TableProfile, verdicts: Mapping[tuple[str, str | None], ColumnVerdict]
    ) -> TableProfile:
        by_column: dict[str, list[ColumnVerdict]] = {}
        for (named, _), verdict in sorted(verdicts.items(), key=lambda i: (i[0][0], i[0][1] or "")):
            by_column.setdefault(named, []).append(verdict)
        listed = {str(c.column): c for c in table.columns}
        unlisted = {str(n): c for n, c in self.unlisted.get(table.table, {}).items()}
        order = [c.name for c in self.kept[table.table][0].columns]
        columns: list[ColumnProfile] = []
        for name in order:
            found = tuple(by_column.get(name, ()))
            column = listed.get(name)
            if column is None and any(v.kind is not Judged.NONE for v in found):
                # A column only the model noticed; ``none`` alone doesn't list one.
                column = unlisted.get(name)
            if column is not None:
                columns.append(column.model_copy(update={"verdicts": found}))
        return table.model_copy(update={"columns": tuple(columns)})

    def _name(self) -> str:
        return repr(self.entry.name) if self.entry else "?"

    def _time(
        self,
        profile: Profile,
        table: TableName,
        column: Column,
        stats: TableStats | None,
        sampled: Sequence[str],
    ) -> TimeProfile:
        moments = [m for m in map(parse_time, sampled) if m is not None]
        is_indexed = stats is not None and column.name in stats.indexed
        rows = stats.rows if stats else None
        newest = max(moments, default=None)
        if is_indexed:
            try:
                newest = profile.newest(table, column.name)
            except EngineError as error:
                self._skip(f"the newest {table}.{column.name}", error)
        cutoffs = tuple(self.as_of - dt.timedelta(days=days) for days in self.options.windows)
        counts: tuple[int | None, ...] = (None,) * len(cutoffs)
        if is_indexed:
            try:
                counts = tuple(profile.counts_since(table, column.name, cutoffs))
            except EngineError as error:
                self._skip(f"counting {table} by window", error)
        windows = [WindowCount(days=None, rows=rows, estimated=False)]
        for days, since, counted in zip(self.options.windows, cutoffs, counts, strict=True):
            if counted is not None:
                windows.append(WindowCount(days=days, rows=counted, estimated=False))
            elif moments and rows is not None:
                share = sum(1 for m in moments if m >= since) / len(moments)
                windows.append(WindowCount(days=days, rows=round(rows * share), estimated=True))
            else:
                windows.append(WindowCount(days=days, rows=None, estimated=True))
        day = None if newest is None else newest.replace(hour=0, minute=0, second=0, microsecond=0)
        return TimeProfile(
            column=column.name, indexed=is_indexed, newest=day, windows=tuple(windows)
        )

    def references(self, profile: Profile, tables: Sequence[Table]) -> list[InferredReference]:
        """Undeclared references whose names suggest them, measured on a sample."""
        parents = Parents(tuple(t for t in tables if self.treatments[t.name] is Treatment.COPIED))
        found: list[InferredReference] = []
        for table in tables:
            if self.treatments[table.name] is not Treatment.COPIED:
                continue
            declared = {c for fk in table.foreign_keys for c in fk.columns}
            for column in table.columns:
                if column.name in declared or column.name in table.primary_key:
                    continue
                for parent, key in parents.of(table, column):
                    try:
                        measured = profile.matched(
                            table.name, column.name, parent, key, self.options.sample_rows
                        )
                    except EngineError as error:
                        self._skip(f"checking {table.name}.{column.name} -> {parent}", error)
                        continue
                    if measured is None or measured[0] == 0:
                        continue
                    found.append(
                        InferredReference(
                            child=str(table.name),
                            column=column.name,
                            parent=str(parent),
                            key=key,
                            checked=measured[0],
                            matched=measured[1],
                        )
                    )
        return found


class Parents:
    """Tables with a single-column primary key, by name and by key name."""

    def __init__(self, tables: Sequence[Table]) -> None:
        """Index ``tables`` that have a single-column primary key."""
        self.by_name: dict[str, list[tuple[Table, Column]]] = {}
        self.by_key: dict[str, list[tuple[Table, Column]]] = {}
        for table in tables:
            key = table.column(table.primary_key[0]) if len(table.primary_key) == 1 else None
            if key is None:
                continue
            self.by_name.setdefault(table.name.name.lower(), []).append((table, key))
            if key.name.lower() != "id":
                self.by_key.setdefault(key.name.lower(), []).append((table, key))

    def of(self, table: Table, column: Column) -> list[tuple[TableName, ColumnName]]:
        """Tables the column's name says it may refer to, and their keys, of the same kind.

        ``customer_id`` and ``customerId`` may refer to ``customer``,
        ``customers`` or ``customeres`` (``category_id`` to ``categories``), and
        to any table whose key is itself called ``customer_id``.
        """
        name = _CAMEL.sub("_", column.name).lower()
        if name == "id" or not name.endswith("id"):
            return []
        stem = re.sub(r"_?id$", "", name)
        nouns = {stem, f"{stem}s", f"{stem}es"}
        if stem.endswith("y"):
            nouns.add(f"{stem[:-1]}ies")
        candidates = [p for noun in sorted(nouns) for p in self.by_name.get(noun, [])]
        candidates += self.by_key.get(column.name.lower(), [])
        found: dict[TableName, ColumnName] = {}
        for parent, key in candidates:
            if parent.name != table.name and key.kind is column.kind:
                found.setdefault(parent.name, key.name)
        return list(found.items())


@dataclass(frozen=True, slots=True)
class Advice:
    """What to do about one personal-looking column: a rule for a column, and why."""

    column: ColumnName
    """The column the rule goes on: the column itself, or a generated column's source."""
    rule: Rule | None
    recommendation: str


_PATH_RULES: Mapping[ValueClass, PathRule] = {
    ValueClass.EMAIL: FakerRule(faker=FakerKind.EMAIL),
    ValueClass.PHONE: FakerRule(faker=FakerKind.PHONE_NUMBER),
    ValueClass.IPV4: FakerRule(faker=FakerKind.IPV4),
    ValueClass.IP_ADDRESS: HashRule(hash=HashOptions()),
    ValueClass.PAYMENT_CARD: FakerRule(faker=FakerKind.CREDIT_CARD),
    ValueClass.US_SSN: FakerRule(faker=FakerKind.NATIONAL_ID),
}

_SCRUBBED: Mapping[Signal, ScrubKind] = {
    Signal.EMAIL: ScrubKind.EMAIL,
    Signal.PHONE: ScrubKind.PHONE_NUMBER,
    Signal.PAYMENT_CARD: ScrubKind.CREDIT_CARD,
    Signal.US_SSN: ScrubKind.NATIONAL_ID,
}
_LABELLED: Mapping[Kind, ScrubKind] = {
    Kind.PERSON: ScrubKind.PERSON,
    Kind.ADDRESS: ScrubKind.ADDRESS,
}


def _personal(column: ColumnProfile) -> set[ValueClass]:
    return {cls for path in column.json_paths for cls in path.classes if cls in _PERSONAL_CLASSES}


def _paths_rule(column: ColumnProfile) -> PathsRule | None:
    """A ``paths`` rule giving each JSON path that holds personal data its fake.

    Paths whose keys the bundle hides are left out: a wildcard there would
    rewrite every member, whatever it holds.
    """
    rules: dict[str, PathRule] = {}
    for path in column.json_paths:
        personal = {c: n for c, n in path.classes.items() if c in _PERSONAL_CLASSES}
        if not personal or _HIDDEN.search(path.path):
            continue
        chosen = max(sorted(personal), key=lambda c: personal[c])
        rules.setdefault(path.path, _PATH_RULES[chosen])
    return PathsRule(paths=rules) if rules else None


def _free_text(column: ColumnProfile) -> bool:
    return column.sampled > 0 and column.prose >= _PROSE_SHARE * column.sampled


def advise(table: Table, column: ColumnProfile, *, json_text: bool) -> Advice:
    """The rule a personal-looking column should get, and the reason, in words."""
    found = next(c for c in table.columns if c.name == column.column)
    keys = set(table.primary_key) | {c for fk in table.foreign_keys for c in fk.columns}
    if found.generated_from is not None:
        return _generated(table, found, column, json_text=json_text)
    if column.column in keys:
        return Advice(
            column.column,
            None,
            "a key column takes no rule (decision 52): exclude the table, keep it"
            " structure-only, or rewrite the key in an after_transform hook",
        )
    if _judged(column):
        return _verdict_advice(found, column, json_text=json_text)
    if _personal(column):
        return _json_advice(found, column, json_text=json_text)
    # Free text with patterns, or values only the span model labelled, take scrub.
    scrubbed = _free_text(column) and bool(column.signals)
    rule = None if scrubbed else _suggested(found, column, json_text=json_text)
    if scrubbed or (rule is None and _notable(column) and not (column.signals or column.hints)):
        return _scrub_advice(found, column, json_text=json_text)
    otherwise = "write an expression rule for it, or exclude the table"
    if rule is not None:
        otherwise = f"add a {describe_rule(rule)} rule"
    return Advice(column.column, rule, otherwise)


_SLOW = (
    "; the build then runs the span model over every value, at about 6,000 characters a"
    " second on a CPU"
)


_JUDGED_HINTS: Mapping[Judged, Signal | Hint] = {
    Judged.PERSON: Hint.NAME,
    Judged.EMAIL: Hint.EMAIL,
    Judged.PHONE_NUMBER: Hint.PHONE,
    Judged.ADDRESS: Hint.ADDRESS,
    Judged.NATIONAL_ID: Hint.NATIONAL_ID,
    Judged.PAYMENT_CARD: Signal.PAYMENT_CARD,
    Judged.DATE_OF_BIRTH: Hint.BIRTH_DATE,
    Judged.IP_ADDRESS: Hint.IP,
    Judged.CREDENTIAL: Hint.CREDENTIAL,
}
"""The finding a judged kind counts as when choosing a column's rule, as a name would."""

_JUDGED_PATH_RULES: Mapping[Judged, PathRule] = {
    Judged.PERSON: FakerRule(faker=FakerKind.NAME),
    Judged.EMAIL: FakerRule(faker=FakerKind.EMAIL),
    Judged.PHONE_NUMBER: FakerRule(faker=FakerKind.PHONE_NUMBER),
    Judged.ADDRESS: FakerRule(faker=FakerKind.STREET_ADDRESS),
    Judged.NATIONAL_ID: FakerRule(faker=FakerKind.NATIONAL_ID),
    Judged.PAYMENT_CARD: FakerRule(faker=FakerKind.CREDIT_CARD),
    Judged.DATE_OF_BIRTH: FakerRule(faker=FakerKind.DATE_OF_BIRTH),
    Judged.IP_ADDRESS: HashRule(hash=HashOptions()),
    Judged.CREDENTIAL: HashRule(hash=HashOptions()),
}


def findings(verdicts: Mapping[tuple[str, str | None], ColumnVerdict], order: Sequence[str]) -> str:
    """What the model found in a table, for its progress line: names, kinds and confidences.

    Never a value, since the line goes to CI logs. Columns judged ``none`` are counted.
    """
    rank = {name: index for index, name in enumerate(order)}
    found: list[str] = []
    personal: set[str] = set()
    for (name, path), verdict in sorted(
        verdicts.items(), key=lambda i: (rank.get(i[0][0], len(rank)), i[0][0], i[0][1] or "")
    ):
        if verdict.kind is Judged.NONE:
            continue
        personal.add(name)
        where = name if path is None else f"{name} {path}"
        calls = (
            ""
            if verdict.agreed == verdict.calls
            else f", {verdict.agreed} of {verdict.calls} calls"
        )
        found.append(f"{where} looks like {verdict.kind.value} ({verdict.confidence:.2f}{calls})")
    rest = len([name for name in order if name not in personal])
    plain = f"{rest} column{'' if rest == 1 else 's'} nothing personal"
    return "; ".join([*found, plain]) if rest or not found else "; ".join(found)


def _judged(column: ColumnProfile) -> tuple[ColumnVerdict, ...]:
    """Verdicts that the column, or a JSON path in it, holds personal data."""
    return tuple(v for v in column.verdicts if v.kind in PERSONAL)


def _cleared(column: ColumnProfile) -> bool:
    """Whether the model is sure a column flagged only by its name holds nothing personal.

    Values the detectors or the span model matched still make a column a gap.
    """
    flagged = column.signals or _personal(column) or _notable(column) or _judged(column)
    return not flagged and any(
        v.kind is Judged.NONE and v.path is None and _sure(v) for v in column.verdicts
    )


def _sure(verdict: ColumnVerdict) -> bool:
    """A verdict confident enough, and agreed by every call, to make a column a high gap."""
    return verdict.confidence >= LABEL_SCORE and verdict.agreed == verdict.calls


def _verdict_advice(found: Column, column: ColumnProfile, *, json_text: bool) -> Advice:
    """The rule a judged column's kind suggests: for the column, or for its JSON paths."""
    whole = [v for v in _judged(column) if v.path is None]
    if whole:
        best = max(whole, key=lambda v: v.confidence)
        if best.kind is Judged.FREE_TEXT:
            if column.signals or _notable(column):
                return _scrub_advice(found, column, json_text=json_text)
            return Advice(
                column.column,
                None,
                "free text with personal data the patterns don't find: if it is names or"
                " addresses, scrub it with person and address, which the span model finds;"
                " otherwise null it, rewrite it with an expression, or exclude the table",
            )
        rule = suggest_rule(found, [_JUDGED_HINTS[best.kind]], json_text=json_text)
        if rule is None:
            return Advice(
                column.column, None, "write an expression rule for it, or exclude the table"
            )
        return Advice(column.column, rule, f"add a {describe_rule(rule)} rule")
    detected = _paths_rule(column)
    rules: dict[str, PathRule] = dict(detected.paths) if detected else {}
    for verdict in _judged(column):
        path = verdict.path or ""
        if path not in rules and verdict.kind in _JUDGED_PATH_RULES and not _HIDDEN.search(path):
            rules[path] = _JUDGED_PATH_RULES[verdict.kind]
    paths = PathsRule(paths=rules) if rules else None
    if paths is not None and misfit(found, paths, json_text=json_text) is None:
        return Advice(column.column, paths, f"add a {describe_rule(paths)} rule")
    return Advice(
        column.column,
        None,
        "give the JSON paths that hold personal data a paths rule (paths with hidden keys need"
        " a person to name them), or null the column",
    )


_PERSONAL_KINDS = frozenset({Kind.PERSON, Kind.ADDRESS})
"""Kinds that make a column a gap; ``location`` never does on its own."""


def _strong(label: ModelLabel) -> bool:
    """A name or address label sure enough, and common enough, to make a column a high gap."""
    return (
        label.kind in _PERSONAL_KINDS
        and label.max_score >= LABEL_SCORE
        and label.hits >= LABEL_SHARE * label.checked
    )


def _notable(column: ColumnProfile) -> tuple[ModelLabel, ...]:
    """Name or address labels over either bar: enough to make a column a gap to review."""
    return tuple(
        label
        for label in column.labels
        if label.kind in _PERSONAL_KINDS
        and (label.max_score >= LABEL_SCORE or label.hits >= LABEL_SHARE * label.checked)
    )


def _short_and_repeated(column: ColumnProfile) -> bool:
    """Mostly short values, few of them distinct: more often codes or places than names."""
    sampled = max(column.sampled, 1)
    return column.short >= SHORT_SHARE * sampled and column.distinct <= DISTINCT_SHARE * sampled


def _json_advice(found: Column, column: ColumnProfile, *, json_text: bool) -> Advice:
    paths = _paths_rule(column)
    if paths is not None and misfit(found, paths, json_text=json_text) is None:
        return Advice(column.column, paths, f"add a {describe_rule(paths)} rule")
    return Advice(
        column.column,
        None,
        "give the JSON paths that hold personal data a paths rule (paths with hidden keys need"
        " a person to name them), or null the column",
    )


def _scrub_advice(found: Column, column: ColumnProfile, *, json_text: bool) -> Advice:
    """A ``scrub`` rule for the patterns found in a column, and the names and addresses.

    ``person`` and ``address`` are suggested only where the span model found
    them (decision 184), since they make the build run the model on every value.
    """
    if set(column.signals) <= set(_SCRUBBED):
        labelled = sorted({_LABELLED[label.kind] for label in _notable(column)})
        scrub = ScrubRule(scrub=(*(_SCRUBBED[s] for s in column.signals), *labelled))
        if misfit(found, scrub, json_text=json_text) is None:
            slow = _SLOW if labelled else ""
            return Advice(column.column, scrub, f"add a {describe_rule(scrub)} rule{slow}")
    return Advice(
        column.column,
        None,
        "free text with personal data that scrub doesn't find, such as IP addresses:"
        " null it, or rewrite it with an expression",
    )


def _generated(table: Table, found: Column, column: ColumnProfile, *, json_text: bool) -> Advice:
    """A generated column takes no rule; its single source may take the one it suggests."""
    sources = found.generated_from or ()
    if not sources:
        return Advice(
            column.column,
            None,
            "a generated column takes no rule (decision 153), and it reads no other"
            " column: exclude the table or keep it structure-only",
        )
    named = ", ".join(f"`{s}`" for s in sources)
    if len(sources) == 1:
        source = next(c for c in table.columns if c.name == sources[0])
        rule = _suggested(source, column, json_text=json_text)
        if rule is not None:
            return Advice(
                source.name,
                rule,
                f"a generated column takes no rule (decision 153): add a"
                f" {describe_rule(rule)} rule to its source {named}",
            )
    return Advice(
        column.column,
        None,
        f"a generated column takes no rule (decision 153): anonymize {named} instead",
    )


def gaps(tables: Sequence[TableProfile], catalog: Catalog, *, json_text: bool) -> list[Gap]:
    """Every copied column that looks personal and has no rule."""
    found: list[Gap] = []
    for profiled in tables:
        if profiled.treatment is not Treatment.COPIED:
            continue
        table = next(t for t in catalog.tables if str(t.name) == profiled.table)
        for column in profiled.columns:
            if (
                column.covered
                or _cleared(column)
                or not (
                    column.signals
                    or column.hints
                    or _personal(column)
                    or _notable(column)
                    or _judged(column)
                )
            ):
                continue
            advice = advise(table, column, json_text=json_text)
            found.append(_gap(profiled, column, advice))
    return found


def _gap(profiled: TableProfile, column: ColumnProfile, advice: Advice) -> Gap:
    parts = [
        f"{kind} in {n} of {column.sampled} sampled values" for kind, n in column.signals.items()
    ]
    if column.hints:
        parts.append(f"its name suggests {', '.join(column.hints)}")
    personal = _personal(column)
    if personal:
        parts.append(f"JSON values classed as {', '.join(sorted(personal))}")
    parts.extend(
        f"the model found {label.kind} in {label.hits} of {label.checked} values"
        + (f" at {label.path}" if label.path else "")
        + f" (best score {label.max_score:.2f})"
        for label in column.labels
    )
    parts.extend(
        f"the model judged it {verdict.kind}"
        + (f" at {verdict.path}" if verdict.path else "")
        + f" (confidence {verdict.confidence:.2f}, {verdict.agreed} of {verdict.calls} calls)"
        for verdict in _judged(column)
    )
    hits = sum(column.signals.values())
    high = bool(column.signals) and (
        Signal.PAYMENT_CARD in column.signals
        or Signal.US_SSN in column.signals
        or hits >= _HIGH_SHARE * max(column.sampled, 1)
    )
    high = high or (not _short_and_repeated(column) and any(map(_strong, column.labels)))
    high = high or any(map(_sure, _judged(column)))
    return Gap(
        table=profiled.table,
        column=column.column,
        found="; ".join(parts),
        severity=Severity.HIGH if high else Severity.REVIEW,
        recommendation=advice.recommendation,
    )


def _suggested(found: Column, column: ColumnProfile, *, json_text: bool) -> Rule | None:
    ranked = sorted(column.signals.items(), key=lambda item: -item[1])
    ordered: list[Signal | Hint] = [signal for signal, _ in ranked]
    ordered.extend(column.hints)
    return suggest_rule(found, ordered, json_text=json_text)


def _share(profiled: TableProfile, days: int | None) -> float | None:
    """The share of a table's rows in the window; None when it is not known."""
    if days is None or profiled.time is None or not profiled.rows:
        return None
    window = next(w for w in profiled.time.windows if w.days == days)
    return None if window.rows is None else min(1.0, window.rows / profiled.rows)


def _sizes(
    tables: Sequence[TableProfile], options: Options, since: Mapping[str, Mapping[int, str]]
) -> list[SizeEstimate]:
    found: list[SizeEstimate] = []
    for days in (*options.windows, None):
        rows = 0
        size = 0
        seeds: dict[str, str] = {"*": "TRUE"}
        for profiled in tables:
            if profiled.treatment is not Treatment.COPIED:
                continue
            share = _share(profiled, days)
            if share is not None and days is not None:
                seeds[profiled.table] = since[profiled.table][days]
            else:
                share = 1.0
            rows += round((profiled.rows or 0) * share)
            size += round((profiled.bytes or 0) * share)
        found.append(SizeEstimate(days=days, rows=rows, bytes=size, seeds=seeds))
    return found


def _excludes(tables: Sequence[TableProfile], resolver: Resolver) -> tuple[str, ...]:
    """Clutter tables as globs where a glob matches only clutter, by name otherwise."""
    cluttered = [t for t in tables if t.clutter and t.treatment is not Treatment.EXCLUDED]
    names = {t.table for t in cluttered}
    found: list[str] = []
    for profiled in cluttered:
        last = profiled.table.rsplit(".", 1)[-1]
        word = _WORD.search(last)
        glob = f"*{word[2]}*" if word else _DATED.sub("_*", last)
        if all(str(name) in names for name in resolver.glob(glob)):
            found.append(glob)
        else:
            found.append(profiled.table)
    return tuple(dict.fromkeys(found))


def _suggestions(
    tables: Sequence[TableProfile],
    references: Sequence[InferredReference],
    run: "_Discovery",
) -> Suggestions:
    anonymize: dict[str, dict[ColumnName, Rule]] = {}
    for profiled in tables:
        if profiled.treatment is not Treatment.COPIED:
            continue
        table = next(t for t in run.catalog.tables if str(t.name) == profiled.table)
        for column in profiled.columns:
            if column.covered or _cleared(column):
                continue
            advice = advise(table, column, json_text=run.json_text)
            if advice.rule is None or (table.name, advice.column) in run.covered:
                continue
            anonymize.setdefault(profiled.table, {}).setdefault(advice.column, advice.rule)
    virtual = tuple(
        f"{r.child}.{r.column} -> {r.parent}"
        for r in references
        if r.matched >= _MATCHED_SHARE * r.checked
    )
    return Suggestions(
        exclude=_excludes(tables, run.resolver), virtual_fks=virtual, anonymize=anonymize
    )


def _sessions(
    spec: Spec, registry: Registry, stack: ExitStack
) -> tuple[dict[SourceName, SourceSession], dict[SourceName, Profiling]]:
    engine = registry.engine(spec.engine)
    sessions: dict[SourceName, SourceSession] = {}
    profiling: dict[SourceName, Profiling] = {}
    for name, source in spec.sources.items():
        session = stack.enter_context(engine.connect(source.connection))
        if not isinstance(session, Profiling):
            message = (
                f"discover is not supported for {spec.engine} sources yet; it profiles"
                " MySQL and PostgreSQL"
            )
            raise DiscoverError(message)
        sessions[name] = session
        profiling[name] = session
    return sessions, profiling


def discover(spec: Spec, registry: Registry, options: Options) -> Discovered:
    """Profile every source of ``spec`` and write the bundle and suggestions."""
    if options.level is Level.SAMPLE and not (options.destination or "").strip():
        message = (
            "the sample level writes real values; name where they will go with"
            " --acknowledge-destination (acknowledge_destination in JSON)"
        )
        raise DiscoverError(message)
    if options.level is Level.PROFILE and options.destination is not None:
        message = "acknowledge_destination applies only to the sample level"
        raise DiscoverError(message)
    require_inside("discover", registry)
    with ExitStack() as models:
        with ExitStack() as stack:
            sessions, profiling = _sessions(spec, registry, stack)
            sources = catalogs(sessions)
            problems = collisions(sources)
            if problems:
                raise DiscoverError("; ".join(problems))
            json_text = registry.engine(spec.engine).capabilities().json_text
            run = _Discovery(spec, sources, options, json_text=json_text)
            _start_model(spec, registry, options, run, models)
            profiled: list[TableProfile] = []
            references: list[InferredReference] = []
            since: dict[str, dict[int, str]] = {}
            for source in sources:
                profile = stack.enter_context(profiling[source.name].profile(options.timeout))
                stats = {s.table: s for s in profile.stats()}
                tables = source.catalog.tables
                for table in progress.each("discover: reading table", tables, run.progress_name):
                    found = run.table(profile, table, stats.get(table.name))
                    profiled.append(found)
                    if found.time is not None:
                        since[found.table] = {
                            days: profile.since(found.time.column, days) for days in options.windows
                        }
                references.extend(run.references(profile, source.catalog.tables))
        # The model reads after every source connection is closed: on a CPU it can take
        # long enough that a connection held open would be dropped as idle.
        profiled = run.label(profiled)
        profiled = run.judge_tables(profiled)
    found_gaps = gaps(profiled, run.catalog, json_text=run.json_text)
    acknowledgment = None
    if options.level is Level.SAMPLE:
        acknowledgment = Acknowledgment(
            destination=(options.destination or "").strip(), by=operator(), at=run.as_of
        )
    bundle = Bundle(
        spec=spec.name,
        engine=spec.engine,
        level=options.level,
        as_of=run.as_of,
        sample_rows=options.sample_rows,
        acknowledgment=acknowledgment,
        tables=tuple(profiled),
        references=tuple(references),
        gaps=tuple(found_gaps),
        sizes=tuple(_sizes(profiled, options, since)),
        suggestions=_suggestions(profiled, references, run),
        classifier=_classifier_info(run),
        skipped=tuple(run.skipped),
    )
    return Discovered(bundle=bundle, files=write(bundle, run.samples, options.output))


def _start_model(
    spec: Spec, registry: Registry, options: Options, run: _Discovery, stack: ExitStack
) -> None:
    """Start the model the machine's list and the spec choose; warn and go on if it won't."""
    try:
        entries = options.models if options.models is not None else load_models()
        entry = select(entries, spec.discover.model)
    except ClassifyError as error:
        raise DiscoverError(str(error)) from error
    if entry is None:
        return
    run.entry = entry
    try:
        factory = registry.classifier(entry.kind)
    except RegistryError as error:
        message = f"model {entry.name!r}: {error}"
        raise DiscoverError(message) from error
    runtime = None
    if spec.runtime is not None:
        ((kind, settings),) = spec.runtime.items()
        runtime = registry.runtime(kind, settings)
    owner = (options.output / ".model").resolve()
    try:
        started = stack.enter_context(factory(entry, runtime, owner))
        if isinstance(started, Judge):
            run.judge = started
        else:
            run.classifier = started
    except ModelSettingsError as error:
        raise DiscoverError(str(error)) from error
    except ClassifyError as error:
        run.skipped.append(
            f"labelling with model {entry.name!r} skipped, so free text wasn't labelled"
            f" and only the detectors ran: {error}"
        )


def _classifier_info(run: _Discovery) -> ClassifierInfo | None:
    if run.entry is None or (run.checked == 0 and run.classifier is None and run.judge is None):
        return None
    return ClassifierInfo(
        name=run.entry.name,
        kind=run.entry.kind,
        model=run.entry.model,
        languages=run.entry.languages,
        checked=run.checked,
        dropped=run.dropped,
        judged=run.judged,
        calls=run.calls,
    )


def _yaml(document: Mapping[str, JsonValue]) -> str:
    return yaml.safe_dump(
        dict(document), sort_keys=False, default_flow_style=False, allow_unicode=True
    )


_OVERLAY_HEADER = (
    "# Suggested by datadouble discover on {as_of}. These are heuristics, not decisions:\n"
    "# review each entry, then copy what you keep into your spec. This file is not a\n"
    "# spec on its own.\n"
)


def write(
    bundle: Bundle, samples: Mapping[str, Sequence[Mapping[str, str | None]]], output: Path
) -> tuple[Path, ...]:
    """Write the bundle, the summary and the suggested overlays, and samples at that level.

    Files an earlier run left are removed first, so the directory never holds
    an older ``samples.json`` or size beside a profile-level run's files.
    Every file is readable by its owner only.
    """
    output.mkdir(parents=True, exist_ok=True)
    for stale in (output / "samples.json", *sorted((output / "sizes").glob("*.yml"))):
        stale.unlink(missing_ok=True)
    header = _OVERLAY_HEADER.format(as_of=bundle.as_of.isoformat())
    files: dict[Path, str] = {
        output / "bundle.json": bundle.model_dump_json(indent=2) + "\n",
        output / "summary.md": summary(bundle),
    }
    suggested = bundle.suggestions.model_dump(mode="json", exclude_defaults=True)
    files[output / "suggested.yml"] = header + (_yaml(suggested) if suggested else "{}\n")
    for size in bundle.sizes:
        overlay: dict[str, JsonValue] = {"subset": {"seeds": dict(size.seeds)}}
        files[output / "sizes" / f"{_window(size.days)}.yml"] = header + _yaml(overlay)
    if bundle.level is Level.SAMPLE:
        document = {
            "acknowledgment": None
            if bundle.acknowledgment is None
            else bundle.acknowledgment.model_dump(mode="json"),
            "tables": samples,
        }
        files[output / "samples.json"] = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _PRIVATE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
    return tuple(files)


def _window(days: int | None) -> str:
    return "all" if days is None else f"{days}d"


def human_bytes(count: int | None) -> str:
    """A size for people, such as ``3.0 MB``; ``?`` when it is not known."""
    if count is None:
        return "?"
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < _KILO:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= _KILO
    return f"{size:.1f} TB"


def _count(rows: int | None) -> str:
    return "?" if rows is None else f"{rows:,}"


def summary(bundle: Bundle) -> str:
    """The bundle for people, as Markdown. It holds no data values, like the bundle."""
    level = bundle.level.value
    lines = [
        f"# Discover: {bundle.spec}",
        "",
        (
            f"Profiled at the `{level}` level on {bundle.as_of.isoformat()}, sampling up to"
            f" {bundle.sample_rows} rows per table. Everything below is counts, classes and"
            " names; suggestions are heuristics for a person to review."
        ),
    ]
    if bundle.acknowledgment is not None:
        ack = bundle.acknowledgment
        lines += [
            "",
            (
                f"Sampled values were written to `samples.json`, for {ack.destination},"
                f" as acknowledged by {ack.by} at {ack.at.isoformat()}."
            ),
        ]
    info = bundle.classifier
    if info is None or info.judged == 0:
        found_by = (
            "patterns, column names and a span model's labels"
            if info is not None and info.judged == 0 and info.calls == 0 and info.checked
            else "patterns and column names"
        )
        lines += [
            "",
            (
                f"**Best effort.** No generative model judged these tables, so the suggestions"
                f" come from {found_by}, which can't tell what a column is for. Review every"
                " one. With AI-assisted discovery, a generative model inside your boundary"
                " judges each table whole: see `docs/using/ai-assisted-discovery.md`."
            ),
        ]
    lines += _model_section(bundle)
    lines += ["", "## Personal data without a rule", ""]
    if bundle.gaps:
        lines += ["| Column | Found | Severity | Recommendation |", "|---|---|---|---|"]
        lines += [
            f"| `{g.table}.{g.column}` | {g.found} | {g.severity} | {g.recommendation} |"
            for g in bundle.gaps
        ]
    else:
        lines.append("None found in the sample.")
    lines += ["", "## Sizes by time window", ""]
    lines += ["| Window | Rows | Size |", "|---|---|---|"]
    lines += [
        f"| {_window(s.days)} | {_count(s.rows)} | {human_bytes(s.bytes)} |" for s in bundle.sizes
    ]
    lines += [
        "",
        (
            "Each size cuts every copied table that has a time column to the window and copies"
            " the rest whole, before references pull in parent rows. `sizes/` holds the seeds."
        ),
        "",
        "## Largest tables",
        "",
        "| Table | Spec | Rows | Size | Time column | Newest |",
        "|---|---|---|---|---|---|",
    ]
    largest = sorted(bundle.tables, key=lambda t: -(t.bytes or 0))[:25]
    for t in largest:
        column = f"`{t.time.column}`" if t.time else ""
        newest = t.time.newest.date().isoformat() if t.time and t.time.newest else ""
        lines.append(
            f"| `{t.table}` | {t.treatment} | {_count(t.rows)} | {human_bytes(t.bytes)} |"
            f" {column} | {newest} |"
        )
    lines += _list_section(
        "Sampled from one end",
        [
            f"`{t.table}`: {t.sampling}"
            for t in bundle.tables
            if t.sampling in {SampleMethod.NEWEST, SampleMethod.FIRST}
        ],
        "These tables have no single-column integer key to spread the sample across, so it"
        " holds their newest rows, or the first the engine returned. Older rows may hold what"
        " the sample missed.",
    )
    lines += _list_section(
        "Clutter",
        [f"`{t.table}`" for t in bundle.tables if t.clutter],
        "Names that look like backups, copies, tests or temporary tables.",
    )
    lines += _list_section(
        "Not written for a year",
        [f"`{t.table}`" for t in bundle.tables if t.stale],
        "Lookup tables are often never written; others may be safe to leave out.",
    )
    lines += _list_section(
        "Inferred references",
        [
            f"`{r.child}.{r.column} -> {r.parent}`: {r.matched} of {r.checked} values match"
            for r in bundle.references
        ],
        "References the schema does not declare, measured on a sample.",
    )
    lines += _list_section(
        "Skipped",
        list(bundle.skipped),
        "Queries that failed or ran past the time limit; their numbers are estimated or missing.",
    )
    return "\n".join(lines) + "\n"


def _model_section(bundle: Bundle) -> list[str]:
    """Which model labelled or judged values, and every column it named, covered or not."""
    info = bundle.classifier
    if info is None:
        return ["", "No model labelled values; only the detectors ran."]
    if info.judged:
        return _judged_section(bundle, info)
    lines = [
        "",
        "## Labelled by the model",
        "",
        (
            f"Model `{info.name}` ({info.kind}, `{info.model}`, reads"
            f" {', '.join(info.languages)}) read {info.checked} sampled values inside the"
            f" boundary and returned only labels. It dropped {info.dropped} malformed"
            " pieces of its answers."
        ),
        "",
    ]
    rows = [(t, c, label) for t in bundle.tables for c in t.columns for label in c.labels]
    if not rows:
        lines.append("It found no names or addresses.")
        return lines
    lines += ["| Column | Path | Kind | Values | Mean score | Rule |", "|---|---|---|---|---|---|"]
    lines += [
        f"| `{t.table}.{c.column}` | {f'`{label.path}`' if label.path else ''} | {label.kind} |"
        f" {label.hits} of {label.checked} | {label.mean_score:.2f} |"
        f" {'yes' if c.covered else 'no'} |"
        for t, c, label in rows
    ]
    return lines


def _judged_section(bundle: Bundle, info: ClassifierInfo) -> list[str]:
    lines = [
        "",
        "## Judged by the model",
        "",
        (
            f"Model `{info.name}` ({info.kind}, `{info.model}`, reads"
            f" {', '.join(info.languages)}) judged {info.judged} tables in {info.calls} calls,"
            f" from {info.checked} sampled rows read inside the boundary, and returned only"
            f" kinds and confidences. It dropped {info.dropped} malformed verdicts."
        ),
        "",
    ]
    rows = [(t, c, v) for t in bundle.tables for c in t.columns for v in c.verdicts]
    if not rows:
        lines.append("It judged no column personal.")
        return lines
    lines += [
        "| Column | Path | Kind | Confidence | Calls agreeing | Rule |",
        "|---|---|---|---|---|---|",
    ]
    lines += [
        f"| `{t.table}.{c.column}` | {f'`{v.path}`' if v.path else ''} | {v.kind} |"
        f" {v.confidence:.2f} | {v.agreed} of {v.calls} | {'yes' if c.covered else 'no'} |"
        for t, c, v in rows
    ]
    return lines


def _list_section(title: str, items: Sequence[str], intro: str) -> list[str]:
    if not items:
        return []
    return ["", f"## {title}", "", intro, "", *(f"- {item}" for item in items)]
