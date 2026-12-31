# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a spec's sources: what ``datadouble survey`` records as a survey's first facts.

Writing the first spec for a production database means deciding which tables
to leave out, how much of each to copy for each size, and which columns hold
personal data. :func:`profile` gathers the evidence for those decisions with
bounded, read-only queries, and :mod:`datadouble.survey.first` records it in
a new survey as facts, decisions and questions.

Sampled values are read into memory and reduced to counts, classes and
shapes there: nothing this module returns holds a data value (decision 55).
It reads the source, so it runs only inside the privacy boundary (decision 98).

The engine work is behind :class:`~datadouble.engine.Profiling`; everything
here is engine-neutral heuristics over what the adapter returns.
"""

import concurrent.futures
import contextvars
import datetime as dt
import json
import math
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datadouble import progress
from datadouble.boundary import require_inside
from datadouble.catalog import Catalog, Column, ColumnKind, Table
from datadouble.classify import (
    ASKED,
    CLEARED,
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
    Seen,
    Verdict,
    load_models,
    select,
    unquoted,
)
from datadouble.engine import (
    ColumnNotes,
    Described,
    EngineError,
    Profile,
    Profiling,
    SampleMethod,
    SampleRow,
    SourceSession,
    TableStats,
    utc,
)
from datadouble.jsonpath import Member, PathError, parse_path
from datadouble.locales import Detector, packs
from datadouble.names import ColumnName, SourceName, TableName
from datadouble.pii import Detectors
from datadouble.planner import SourceCatalog, collisions, merge, misfit
from datadouble.registry import Registry, RegistryError
from datadouble.resolve import ResolveError, Resolver
from datadouble.run import catalogs
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    FixedRule,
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
    ShortenRule,
    Spec,
    anonymizes,
)
from datadouble.strict import resolve_excludes
from datadouble.survey import roots
from datadouble.survey.keys import SubjectKeyError, normal_path
from datadouble.survey.long_text import LongText, measured

DEFAULT_WINDOWS = (7, 30, 90, 365)
"""The time windows, in days, that volumes and sizes are estimated for."""

_STALE_DAYS = 365
CHILD_COUNTS = 3
"""Children of each candidate core table whose parents profiling counts per window."""
_JSON_PATHS = 200
_JSON_DEPTH = 8
_SHORT_TEXT = 32
_LABEL_WORDS = re.compile(r"[^0-9A-Za-z]+")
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


class ProfilingError(Exception):
    """A survey's profiling that cannot be carried out."""


class JudgeCallError(ProfilingError):
    """A call to the judge model that failed, after its retries, for a patient profiler.

    The message names the table only: a model's own message can quote what it read.
    """


class Treatment(StrEnum):
    """What the spec does with a table today."""

    COPIED = "copied"
    STRUCTURE_ONLY = "structure-only"
    EXCLUDED = "excluded"


class Signal(StrEnum):
    """Kinds of personal data found in sampled values.

    The first four are the PII scan's detectors (decision 55). ``ipv4`` is
    the survey's own, for any IPv4 address outside the reserved ranges, and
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
    """How sure profiling is that an uncovered column holds personal data.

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
        # "Ada and Alan Example". A salutation alone is usually a title, such as "Dr.".
        (r"(^|_)greetings?($|_)", Hint.NAME),
        (r"(^|_)(formal|informal|household|joint|letter|mailing)_?salutation($|_)", Hint.NAME),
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

FAKERS: Mapping[Signal | Hint, FakerKind] = {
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
"""The faker each finding suggests, for the findings a faker fits."""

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
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TIME_NAMES: tuple[tuple[str, ...], ...] = (
    ("created", "inserted", "added"),
    ("date", "time", "_at", "_on"),
    ("updated", "modified", "changed"),
)


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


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
    reason: str | None = None
    """Why, in one sentence of the judge's own words, from the surest call that gave this kind;
    None when no such call gave one that quotes no sampled value."""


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


class Shape(_Model):
    """What some values hold, as counts of classes, detector matches and prose.

    No lengths: the shortest or longest value's length is an exact figure from one row.
    """

    sampled: int
    """Values read, nulls included."""
    nulls: int
    classes: dict[ValueClass, int] = Field(default_factory=dict[ValueClass, int])
    signals: dict[Signal, int] = Field(default_factory=dict[Signal, int])
    """Values the detectors matched."""
    prose: int = 0
    """Values that read as free text: longer than 32 characters, with spaces."""
    blank: int = 0
    """Values that aren't null and are empty or only spaces."""
    topped_up: int = 0
    """Non-empty values a second sample found, counted nowhere else here."""


class ColumnShape(_Model):
    """The shape of one sampled column, and of each JSON path inside it."""

    column: ColumnName
    shape: Shape
    paths: dict[str, Shape] = Field(default_factory=dict[str, Shape])
    """Each JSON path's leaves, by the path's normal form, the most often seen first."""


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
    """Whether the spec has a rule that anonymizes the column."""
    labels: tuple[ModelLabel, ...] = ()
    """What the model found, when one labelled the column."""
    short: int = 0
    """Sampled values of 32 characters or fewer."""
    distinct: int = 0
    """Distinct sampled values."""
    empty: bool = False
    """Whether every value read was null or blank, in the whole table or after a second
    sample of the column's own values found none."""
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
    shapes: tuple[ColumnShape, ...] = ()
    """The shape of every sampled column, in the table's column order."""
    clutter: bool
    """Whether the name looks like a backup, copy, test or temporary table."""
    stale: bool
    """Whether nothing is known to have been written in the last year."""
    long_text: LongText | None = None
    """The long text that fills the table, when it does (decision 430)."""
    log: bool | None = None
    """Whether the judge read the table as a log; None when none judged it or its calls differ."""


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
    advised: ColumnName | None = None
    """The column the suggested rule goes on: the column itself, or a generated column's
    source. None when no rule fits, so a person has to decide."""
    paths: dict[str, str] = Field(default_factory=dict)
    """What was found at each JSON path the suggested paths rule names, in words, so
    each path's decision gives only its own reasons."""
    basis: str | None = None
    """What the suggested rule rests on, in words, when that is less than ``found``: the
    judge's verdict on the whole column. The rule's decision gives it as its reason."""


class SizeEstimate(_Model):
    """Roughly how big a copy seeded to one time window would be."""

    days: int | None
    """The window; None for every row."""
    rows: int
    bytes: int
    seeds: dict[str, str]
    """Seeds that cut every table with a time column to the window, and copy the rest whole."""


class ParentCount(_Model):
    """How many rows of a parent table a child's rows of one time window refer to, counted."""

    parent: str
    child: str
    reference: ColumnName
    """The child's column that refers to the parent."""
    column: ColumnName
    """The child's time column."""
    days: int
    parents: int


class Suggestions(_Model):
    """Heuristic spec changes, which a survey records as its own decisions."""

    exclude: tuple[str, ...] = ()
    virtual_fks: tuple[str, ...] = ()
    anonymize: dict[str, dict[ColumnName, Rule]] = Field(
        default_factory=dict[str, dict[ColumnName, Rule]]
    )


class Bundle(_Model):
    """Everything profiling found, as counts, classes and shapes."""

    spec: str
    engine: str
    as_of: dt.datetime
    sample_rows: int
    tables: tuple[TableProfile, ...]
    references: tuple[InferredReference, ...]
    gaps: tuple[Gap, ...]
    sizes: tuple[SizeEstimate, ...]
    suggestions: Suggestions
    parents: tuple[ParentCount, ...] = ()
    """For each candidate core table's largest time-stamped children, the parents per window."""
    """How big a copy seeded from each candidate core table would be, by way and window."""
    classifier: ClassifierInfo | None = None
    """The model that labelled values, or None when none ran."""
    skipped: tuple[str, ...]
    """Queries that failed or ran past the time limit, each with the reason; their numbers
    are estimated from the sample or missing."""


@dataclass(frozen=True, slots=True)
class Options:
    """How to profile a spec's sources."""

    work: Path
    """Where a model started for the run keeps its files: the survey's state directory."""
    sample_rows: int = 1000
    """Rows sampled per table to look for personal data, and values checked per reference."""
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
class Profiled:
    """What profiling found, and the catalog of every source, merged."""

    bundle: Bundle
    catalog: Catalog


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


def shape(leaves: Sequence[Scalar]) -> Shape:
    """The shape of some values, nulls included: classes, detector matches and prose."""
    present = [leaf for leaf in leaves if leaf is not None]
    texts = [leaf if isinstance(leaf, str) else json.dumps(leaf) for leaf in present]
    found: Counter[Signal] = Counter()
    for leaf in present:
        if isinstance(leaf, str):
            found.update(signals(leaf))
    classes = Counter(value_class(leaf) for leaf in present)
    return Shape(
        sampled=len(leaves),
        nulls=len(leaves) - len(present),
        classes=dict(sorted(classes.items())),
        signals=dict(sorted(found.items())),
        prose=sum(1 for t in texts if len(t) > _SHORT_TEXT and " " in t.strip()),
        blank=sum(1 for t in texts if not t.strip()),
    )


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


def normal_paths(values: Sequence[str]) -> dict[str, list[Scalar]]:
    """Each JSON path's leaves, keyed by the path's normal form, the most often seen first.

    Paths whose names have no normal form are left out. A member whose key
    looks like data (``$.*``) and an array's element (``$[*]``) share a
    normal form, so their leaves are merged under it.
    """
    leaves = path_values(values)
    found: dict[str, list[Scalar]] = {}
    for seen in json_paths(values):
        try:
            path = normal_path(seen.path)
        except SubjectKeyError:
            continue
        found.setdefault(path, []).extend(leaves[seen.path])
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


def time_named(name: str) -> bool:
    """Whether a column's name says when a row was written or changed, such as ``created_at``."""
    lowered = name.lower()
    return any(word in lowered for words in _TIME_NAMES for word in words)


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
        if item in FAKERS:
            candidates.append(FakerRule(faker=FAKERS[item]))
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
            words = f"faker `{rule.faker}`"
        case FormatPreservingRule():
            luhn = " (with luhn)" if rule.format_preserving.luhn else ""
            words = f"format_preserving{luhn}"
        case HashRule():
            words = "hash"
        case ScrubRule():
            words = f"scrub `{', '.join(rule.scrub)}`"
            if rule.shorten is not None:
                words += f", then keep the first {rule.shorten.characters} characters"
        case ShortenRule():
            words = f"shorten to {rule.shorten.characters} characters, not anonymized"
        case PathsRule():
            words = f"paths ({', '.join(f'`{p}`' for p in rule.paths)})"
        case FixedRule() if rule.fixed is not None:
            value = rule.fixed if isinstance(rule.fixed, str) else json.dumps(rule.fixed)
            words = f"fixed `{value}`"
        case ExpressionRule():
            words = "expression"
        case _:
            words = "null"
    return words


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
"""Tables whose calls fail in a row, after retries, before profiling stops using the model."""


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


_WEIGHED: tuple[frozenset[Judged], ...] = (
    PERSONAL,
    frozenset({Judged.UNCLEAR}),
    frozenset({Judged.USER_TEXT}),
    frozenset({Judged.LOCATION}),
    CLEARED,
)
"""Kinds by how much a wrong ``none`` would cost, the costliest first: calls that disagree
settle on the first group any of them gave."""


_EARNED = frozenset({Judged.PUBLIC_TEXT, Judged.GENERATED})
"""Kinds that clear a column only when the judge is sure."""


def merged(judgements: Sequence[Judgement]) -> dict[tuple[str, str | None], ColumnVerdict]:
    """One verdict per column or path from several calls' (decision 185).

    Any call saying personal makes it personal, with the kind most calls gave;
    ``agreed`` counts them, so calls that disagree show. Where no call did, one
    that couldn't tell comes next, then text people wrote for the public, then
    ``location``. A kind that clears a column counts only when every call gave one,
    whichever it was. ``public_text`` or ``generated`` on thin evidence is ``unclear``.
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
        weighed = [[v for v in verdicts if v.kind in kinds] for kinds in _WEIGHED]
        pool = next(group for group in weighed if group)
        counts = Counter(v.kind for v in pool)
        top = {k: max(v.confidence for v in pool if v.kind is k) for k in counts}
        kind = max(counts, key=lambda k: (counts[k], top[k]))
        reasons = sorted(
            (v for v in pool if v.kind is kind and v.reason), key=lambda v: -v.confidence
        )
        merged_verdict = ColumnVerdict(
            path=key[1],
            kind=kind,
            confidence=round(top[kind], 3),
            agreed=len(pool) if kind in CLEARED else counts[kind],
            calls=calls,
            reason=reasons[0].reason if reasons else None,
        )
        if kind in _EARNED and not _sure(merged_verdict):
            merged_verdict = merged_verdict.model_copy(update={"kind": Judged.UNCLEAR})
        found[key] = merged_verdict
    return found


class _Run:
    """One profiling run over every source of a spec."""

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
        self.classifier: Classifier | None = None
        self.entry: ModelEntry | None = None
        self.checked = 0
        self.dropped = 0
        self.pending: dict[str, dict[ColumnName, _Inputs]] = {}
        self.judge: Judge | None = None
        self._judging = threading.Lock()
        self.kept: dict[str, _Kept] = {}
        self.unlisted: dict[str, dict[ColumnName, ColumnProfile]] = {}
        self.logs: dict[str, bool] = {}
        """What the judge said of each table it judged: whether it is a log."""
        self.notes: dict[TableName, Mapping[ColumnName, ColumnNotes]] = {}
        """Each copied table's column notes, from engines that record them."""
        self.judged = 0
        self.calls = 0
        self.failed_in_a_row = 0
        self.patient = False
        """Whether a failed call is the caller's to retry, rather than a reason to stop judging."""

    def _treatments(self) -> dict[TableName, Treatment]:
        found = dict.fromkeys(self.catalog.names(), Treatment.COPIED)
        for pattern in self.spec.structure_only:
            for name in self.resolver.glob(pattern):
                found[name] = Treatment.STRUCTURE_ONLY
        excludes = resolve_excludes(self.resolver, self.spec.exclude, ())
        for name in excludes.excluded():
            found[name] = Treatment.EXCLUDED
        return found

    def _covered(self) -> set[tuple[TableName, ColumnName]]:
        """The columns whose rule anonymizes them: a shortened one keeps real text, so isn't one."""
        covered: set[tuple[TableName, ColumnName]] = set()
        for table_text, rules in self.spec.anonymize.items():
            try:
                table = self.resolver.table(table_text)
            except ResolveError:
                continue
            for column_text, rule in rules.items():
                if not anonymizes(rule):
                    continue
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

    def skip(self, what: str, error: EngineError) -> None:
        """Record a query that failed or ran past the time limit; profiling carries on."""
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
                self.skip(f"sampling {table.name}", error)
        values: dict[ColumnName, list[str]] = {
            c.name: [v for row in sampled if (v := row[i]) is not None]
            for i, c in enumerate(columns)
        }
        spread = method not in {None, SampleMethod.WHOLE} and (rows is None or rows > len(sampled))
        more: dict[ColumnName, list[str]] = {}
        searched = frozenset(c.name for c in columns) if sampled else frozenset[ColumnName]()
        if spread:
            more, searched = self._top_up(profile, table, columns, values, rows)
        empty = frozenset(
            name for name in searched if name not in more and not any(map(str.strip, values[name]))
        )
        for name, extra in more.items():
            values[name] = [*values[name], *extra]
        time = None
        if chosen is not None and treatment is Treatment.COPIED:
            time = self.time(profile, table.name, chosen, stats, values[chosen.name])
        if treatment is Treatment.COPIED:
            self.notes[table.name] = self._notes(profile, table)
        newest = time.newest if time else None
        written = stats.written if stats else None
        known = [moment for moment in (newest, written) if moment is not None]
        stale = bool(known) and max(known) < self.as_of - dt.timedelta(days=_STALE_DAYS)
        profiled = self._columns(table, columns, values, (more, empty), sampled)
        documents = {column.column for column in profiled if _holds_documents(column)}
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
            columns=profiled,
            shapes=_shapes(columns, sampled, more),
            clutter=clutter(table.name),
            stale=stale,
            long_text=_long_text(columns, sampled, stats, documents),
        )

    def _notes(self, profile: Profile, table: Table) -> Mapping[ColumnName, ColumnNotes]:
        """The labels, help text and allowed values the engine records for the table's columns."""
        if not isinstance(profile, Described):
            return {}
        try:
            return profile.notes(table.name)
        except EngineError as error:
            self.skip(f"reading the labels of {table.name}", error)
            return {}

    def _top_up(
        self,
        profile: Profile,
        table: Table,
        columns: Sequence[Column],
        values: Mapping[ColumnName, Sequence[str]],
        rows: int | None,
    ) -> tuple[dict[ColumnName, list[str]], frozenset[ColumnName]]:
        """More non-empty values of text and JSON columns the sample found few of (decision 185).

        Asked only when the sample wasn't the whole table. The second part names the
        columns that a search found no more values of.
        """
        sparse = [
            c
            for c in columns
            if c.kind in {ColumnKind.JSON, ColumnKind.TEXT}
            and sum(1 for v in values[c.name] if v.strip()) < SPARSE
        ]
        found: dict[ColumnName, list[str]] = {}
        bare: set[ColumnName] = set()
        for column in sparse[: self.options.sparse_columns]:
            try:
                extra = profile.present(table.name, column.name, self.options.sparse_values, rows)
            except EngineError as error:
                self.skip(f"topping up {table.name}.{column.name}", error)
                continue
            if extra:
                found[column.name] = list(extra)
            else:
                bare.add(column.name)
        return found, frozenset(bare)

    def _columns(
        self,
        table: Table,
        columns: Sequence[Column],
        values: Mapping[ColumnName, Sequence[str]],
        searched: tuple[Mapping[ColumnName, Sequence[str]], frozenset[ColumnName]],
        sampled: Sequence[SampleRow],
    ) -> tuple[ColumnProfile, ...]:
        more, empty = searched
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
            noted = self.notes.get(table.name, {}).get(column.name)
            # A value chosen from a list, such as a picklist's, is nobody's name.
            named = () if noted and noted.listed else hints(column.name, column.kind)
            label = noted.label if noted and not noted.listed else None
            if not named and label:
                # A label such as "Date of Birth" names what a field like DOB__c holds.
                named = hints(_LABEL_WORDS.sub("_", label), column.kind)
            queued = self._queue(table.name, column.name, texts, budget) if textual else 0
            budget -= queued
            profiled = ColumnProfile(
                column=column.name,
                kind=column.kind,
                sampled=len(texts),
                prose=sum(1 for t in texts if len(t) > _SHORT_TEXT and " " in t.strip()),
                short=sum(1 for t in texts if len(t) <= _SHORT_TEXT),
                distinct=len(set(texts)),
                empty=column.name in empty,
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
            kept = self._kept(
                table, [c for c in columns if c.name not in empty], (columns, sampled), more, found
            )
            if kept[0].columns:
                self.unlisted[str(table.name)] = unlisted
                self.kept[str(table.name)] = kept
        return tuple(found)

    def _kept(
        self,
        table: Table,
        held: Sequence[Column],
        read: tuple[Sequence[Column], Sequence[SampleRow]],
        more: Mapping[ColumnName, Sequence[str]],
        profiled: Sequence[ColumnProfile],
    ) -> "_Kept":
        """What the judge will read of a table: its schema, rows and top-ups, values cut short.

        ``held`` leaves out the columns with no value in them, which give the judge nothing
        to judge (decision 427). ``read`` is every column sampled, and the rows.
        """
        columns, sampled = read
        size = self.options.judge_characters
        paths = {c.column: tuple(p.path for p in c.json_paths) for c in profiled}
        place = {c.name: index for index, c in enumerate(columns)}
        notes = self.notes.get(table.name, {})
        brief = Brief(
            table=str(table.name),
            columns=tuple(
                BriefColumn(
                    name=str(c.name),
                    type=c.type,
                    nullable=c.nullable,
                    paths=paths.get(c.name, ()),
                    label=notes[c.name].label if c.name in notes else None,
                    description=notes[c.name].description if c.name in notes else None,
                    values=notes[c.name].values if c.name in notes else (),
                    seen=Seen.of([row[place[c.name]] for row in sampled]),
                )
                for c in held
            ),
            primary_key=tuple(str(k) for k in table.primary_key),
            references=tuple(
                f"{', '.join(fk.columns)} -> {fk.target}.{', '.join(fk.target_columns)}"
                for fk in table.foreign_keys
            ),
        )
        rows: list[Row] = [
            {str(c.name): None if (v := row[place[c.name]]) is None else v[:size] for c in held}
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
                f"survey: labelled {table.table}, {count} values,"
                f" in {progress.duration(time.monotonic() - started)}"
            )
            found.append(table.model_copy(update={"columns": tuple(columns)}))
        progress.note(
            f"survey: labelled {values} values in {len(self.pending)} tables with model"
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
            if table.table not in self.kept:
                return table
            return self.judge_one(table) or table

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
            f"survey: judged {self.judged} tables in {self.calls} calls with model"
            f" {self._name()}, {workers} at a time, in"
            f" {progress.duration(time.monotonic() - began)}"
        )
        return found

    def judge_one(self, table: TableProfile) -> TableProfile | None:
        """One table kept for the judge, with its verdicts; None if the model gave it none."""
        kept = self.kept[table.table]
        started = time.monotonic()
        verdicts = self._judge(table.table, kept)
        if verdicts is None:
            return None
        took = progress.duration(time.monotonic() - started)
        order = [c.name for c in kept[0].columns]
        progress.note(f"survey: judged {table.table} in {took}: {findings(verdicts, order)}")
        return self._with_verdicts(table, verdicts)

    def _judge(
        self, table: str, kept: "_Kept"
    ) -> dict[tuple[str, str | None], ColumnVerdict] | None:
        """The merged verdicts of the table's calls; None if it got none.

        A table with more columns and JSON paths than ``judge_call_entries`` is split into
        parts (#279), each sent with its own columns' values, in up to ``judge_calls``
        calls. A call that still fails after its retries loses the table; after
        ``_FAILED_IN_A_ROW`` tables in a row, profiling stops using the model. Safe to call
        from several threads: the counters change under ``_judging``.
        """
        brief, rows, more = kept
        budget = self.options.judge_call_characters
        found: dict[tuple[str, str | None], ColumnVerdict] = {}
        split = parts(brief, max(self.options.judge_call_entries, 2))
        if len(split) > 1:
            entries = sum(1 + len(c.paths) for c in brief.columns)
            progress.note(
                f"survey: judging {table} in {len(split)} parts: {entries} columns and paths"
            )
        answered = False
        logs: set[bool | None] = set()
        for part in split:
            names = {c.name for c in part.columns}
            part_rows = [{k: v for k, v in row.items() if k in names} for row in rows]
            part_more = {k: v for k, v in more.items() if k in names}
            extra = len(json.dumps(part_more, ensure_ascii=False))
            judgements: list[Judgement] = []
            for chunk in slices(
                part_rows, max(budget - extra, budget // 2), self.options.judge_calls
            ):
                answer = self._call(table, part, chunk, part_more)
                if answer is None:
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
            logs.update(judgement.log for judgement in judgements)
            answered = answered or bool(judgements)
            for key, verdict in merged(judgements).items():
                found.setdefault(key, verdict)
        with self._judging:
            self.failed_in_a_row = 0
            if answered:
                self.judged += 1
            # Calls that disagree, or that don't say, settle nothing.
            said = logs.pop() if len(logs) == 1 else None
            self.logs.pop(table, None)
            if said is not None:
                self.logs[table] = said
        return found if answered else None

    def _call(
        self, table: str, part: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement | None:
        """One call to the judge; None when there is no judge, or the call failed.

        A patient run raises :class:`JudgeCallError` for a failed call instead.
        """
        judge = self.judge
        if judge is None:
            return None
        try:
            return unquoted(judge.judge(part, rows, more), rows, more)
        except ClassifyError as error:
            self._failed(table, error)
            if self.patient:
                message = f"the judge model's call for {table} failed"
                raise JudgeCallError(message) from error
            return None

    def _failed(self, table: str, error: ClassifyError) -> None:
        """Record a table lost to a failed call; stop using the model after several in a row."""
        with self._judging:
            if self.judge is None:
                return
            self.failed_in_a_row += 1
            if self.failed_in_a_row >= _FAILED_IN_A_ROW and not self.patient:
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
        read = [c.name for c in self.kept[table.table][0].columns]
        order = [*read, *(name for name in listed if name not in read)]
        columns: list[ColumnProfile] = []
        for name in order:
            found = tuple(by_column.get(name, ()))
            column = listed.get(name)
            if column is None and found:
                # A column only the model has something to say of, if only that it is fine.
                column = unlisted.get(name)
            if column is not None:
                columns.append(column.model_copy(update={"verdicts": found}))
        return table.model_copy(
            update={"columns": tuple(columns), "log": self.logs.get(table.table)}
        )

    def _name(self) -> str:
        return repr(self.entry.name) if self.entry else "?"

    def time(
        self,
        profile: Profile,
        table: TableName,
        column: Column,
        stats: TableStats | None,
        sampled: Sequence[str],
    ) -> TimeProfile:
        """A time column's newest value and its rows by window, counted where an index allows."""
        moments = [m for m in map(parse_time, sampled) if m is not None]
        is_indexed = stats is not None and column.name in stats.indexed
        rows = stats.rows if stats else None
        newest = max(moments, default=None)
        if is_indexed:
            try:
                newest = profile.newest(table, column.name)
            except EngineError as error:
                self.skip(f"the newest {table}.{column.name}", error)
        cutoffs = tuple(self.as_of - dt.timedelta(days=days) for days in self.options.windows)
        counts: tuple[int | None, ...] = (None,) * len(cutoffs)
        if is_indexed and cutoffs:
            try:
                counts = tuple(profile.counts_since(table, column.name, cutoffs))
            except EngineError as error:
                self.skip(f"counting {table} by window", error)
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
                        self.skip(f"checking {table.name}.{column.name} -> {parent}", error)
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

    def parents(
        self,
        readings: Mapping[SourceName, Profile],
        profiled: Sequence[TableProfile],
        references: Sequence[InferredReference],
    ) -> list[ParentCount]:
        """Count, while the sources are open, the parents each window of a child refers to.

        It ranks the tables as a refine session does (:func:`roots.rank`), and
        for each candidate core table counts, for its :data:`CHILD_COUNTS`
        largest children whose time column leads an index, how many of its
        rows each window's child rows refer to. The survey ranks again on what
        it recorded and estimates its sizes from these counts where they
        match, and from the window counts where they don't.
        """
        nodes = graph_nodes(profiled)
        links = graph_links(self.catalog, profiled, references)
        by_name = {table.table: table for table in profiled}
        found: list[ParentCount] = []
        for candidate in roots.rank(nodes, links):
            if candidate.role is roots.CoreRole.LOOKUP:
                continue
            timed = sorted(
                (
                    (-(child.rows or 0), link.child, link.column, link, child.time)
                    for link in links
                    if link.parent == candidate.table
                    and link.child != candidate.table
                    and (child := by_name[link.child]).time is not None
                    and child.time.indexed
                ),
                key=lambda each: each[:3],
            )
            for *_, link, clock in timed[:CHILD_COUNTS]:
                found.extend(self.window_parents(readings[by_name[link.child].source], link, clock))
        return found

    def window_parents(
        self, reading: Profile, link: roots.Link, time: TimeProfile
    ) -> list[ParentCount]:
        """The parents each window of ``link``'s child refers to, or none when counting fails."""
        days = [w.days for w in time.windows if w.days is not None]
        cutoffs = tuple(self.as_of - dt.timedelta(days=each) for each in days)
        table = next(t.name for t in self.catalog.tables if str(t.name) == link.child)
        try:
            counted = reading.parents_since(table, time.column, link.column, cutoffs)
        except EngineError as error:
            self.skip(f"counting {link.child}'s {link.parent} rows by window", error)
            return []
        return [
            ParentCount(
                parent=link.parent,
                child=link.child,
                reference=link.column,
                column=time.column,
                days=each,
                parents=number,
            )
            for each, number in zip(days, counted, strict=True)
        ]


def graph_nodes(profiled: Sequence[TableProfile]) -> list[roots.Node]:
    """The tables a copy keeps rows of, as the ranking of core tables reads them."""
    return [
        roots.Node(
            name=table.table,
            rows=table.rows or 0,
            bytes=table.bytes or 0,
            time=None if table.time is None else table.time.column,
            stale=table.stale,
        )
        for table in profiled
        if table.treatment is Treatment.COPIED
    ]


def graph_links(
    catalog: Catalog, profiled: Sequence[TableProfile], references: Sequence[InferredReference]
) -> list[roots.Link]:
    """Declared single-column foreign keys, and inferred references that hold."""
    kept = {table.table for table in profiled if table.treatment is Treatment.COPIED}
    found = [
        roots.Link(parent=str(fk.target), child=str(table.name), column=fk.columns[0])
        for table in catalog.tables
        for fk in table.foreign_keys
        if len(fk.columns) == 1
    ]
    found.extend(
        roots.Link(parent=reference.parent, child=reference.child, column=reference.column)
        for reference in references
        if holds(reference)
    )
    return [link for link in found if link.parent in kept and link.child in kept]


class TableProfiler:
    """Profiles and judges one table at a time, for a refine session's judge pass.

    :func:`profile` reads every table of a spec in one run. A judge pass
    takes one table at a time instead, in the background, each on its own
    connection: :meth:`profile` reads a table as :func:`profile` would,
    :meth:`judge` has the judge model read what it sampled once the
    connection is closed, and :meth:`findings` says which of its columns
    look personal and the rule each should get. Several threads may use one
    profiler, each on its own table.
    """

    def __init__(
        self,
        spec: Spec,
        sources: Sequence[SourceCatalog],
        options: Options,
        *,
        json_text: bool,
        model: tuple[Judge, ModelEntry] | None,
    ) -> None:
        """A profiler of the tables in ``sources``, judged by ``model`` if there is one."""
        self._run = _Run(spec, sources, options, json_text=json_text)
        if model is not None:
            self._run.judge, self._run.entry = model
        self._run.covered = set()
        # The pass retries a failed call itself, so the judge is never switched off.
        self._run.patient = True

    @property
    def catalog(self) -> Catalog:
        """Every source's catalog, merged."""
        return self._run.catalog

    @property
    def skipped(self) -> tuple[str, ...]:
        """Queries and model calls that failed or ran past the time limit, each with the reason."""
        return tuple(self._run.skipped)

    def source_of(self, table: TableName) -> SourceName:
        """The source that holds ``table``."""
        return self._run.source_of[table]

    def profile(
        self, reading: Profile, table: Table, stats: TableStats | None, ruled: Iterable[ColumnName]
    ) -> TableProfile:
        """What sampling ``table`` shows, as :func:`profile` records it for a copied table.

        The ``ruled`` columns already have a rule, so :meth:`findings` passes them by.
        """
        self._run.treatments[table.name] = Treatment.COPIED
        self._run.covered.update((table.name, column) for column in ruled)
        return self._run.table(reading, table, stats)

    def windows(
        self, reading: Profile, table: Table, column: Column, stats: TableStats | None
    ) -> TableProfile:
        """``table`` with only its rows by window, counted by ``column``.

        A column that leads no index is sampled instead, on its own.
        """
        sampled: list[str] = []
        if stats is None or column.name not in stats.indexed:
            rows = None if stats is None else stats.rows
            try:
                taken = reading.sample(
                    table.name, (column.name,), self._run.options.sample_rows, rows
                )
                sampled = [row[0] for row in taken.rows if row[0] is not None]
            except EngineError as error:
                self._run.skip(f"sampling {table.name}.{column.name}", error)
        return TableProfile(
            table=str(table.name),
            source=self.source_of(table.name),
            treatment=Treatment.COPIED,
            rows=None if stats is None else stats.rows,
            bytes=None if stats is None else stats.bytes,
            written=None if stats is None else stats.written,
            sampled=0,
            time=self._run.time(reading, table.name, column, stats, sampled),
            columns=(),
            clutter=False,
            stale=False,
        )

    def parents(self, reading: Profile, link: roots.Link, time: TimeProfile) -> list[ParentCount]:
        """How many of a parent's rows each window of ``link``'s child refers to."""
        return self._run.window_parents(reading, link, time)

    def judge(self, profiled: TableProfile) -> TableProfile | None:
        """``profiled`` with the judge's verdicts; None when the judge read it and gave none.

        A table the judge has nothing to read of, or that no judge runs for,
        comes back as it was. A failed call raises :class:`JudgeCallError`,
        and the judge stays on for the next table. Whatever happens, the
        values kept for the judge go: a retry profiles the table again.
        """
        name = profiled.table
        try:
            if self._run.judge is None or name not in self._run.kept:
                return profiled
            return self._run.judge_one(profiled)
        finally:
            self._run.kept.pop(name, None)
            self._run.unlisted.pop(name, None)
            self._run.pending.pop(name, None)

    def findings(self, profiled: TableProfile) -> tuple[tuple[Gap, ...], Suggestions]:
        """The columns of ``profiled`` that look personal and have no rule, and their rules."""
        found = gaps([profiled], self._run.catalog, json_text=self._run.json_text)
        return tuple(found), _suggestions([profiled], (), self._run)


def _long_text(
    columns: Sequence[Column],
    sampled: Sequence[SampleRow],
    stats: TableStats | None,
    documents: Collection[ColumnName],
) -> LongText | None:
    """The long text that fills a table, with the text columns that hold JSON marked."""
    if stats is None:
        return None
    found = measured(columns, sampled, stats.rows, stats.bytes)
    if found is None:
        return None
    marked = tuple(
        each.model_copy(update={"documents": each.documents or each.column in documents})
        for each in found.columns
    )
    return found.model_copy(update={"columns": marked})


def _shapes(
    columns: Sequence[Column],
    sampled: Sequence[SampleRow],
    more: Mapping[ColumnName, Sequence[str]],
) -> tuple[ColumnShape, ...]:
    """Each sampled column's shape, and its JSON paths' when it holds JSON, top-ups only counted."""
    if not sampled:
        return ()
    found: list[ColumnShape] = []
    for index, column in enumerate(columns):
        leaves = [row[index] for row in sampled]
        paths: dict[str, Shape] = {}
        if column.kind in {ColumnKind.TEXT, ColumnKind.JSON}:
            present = [leaf for leaf in leaves if leaf is not None]
            ranked = list(normal_paths(present).items())[:_JSON_PATHS]
            paths = {path: shape(values) for path, values in ranked}
        whole = shape(leaves).model_copy(update={"topped_up": len(more.get(column.name, ()))})
        found.append(ColumnShape(column=column.name, shape=whole, paths=paths))
    return tuple(found)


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
    basis: str | None = None
    """What the rule rests on, in words, when that is less than everything found: the
    judge's verdict on the whole column. None when the rule rests on all of it."""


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


_ASK: Mapping[Judged, str] = {
    Judged.USER_TEXT: (
        "its users wrote it for anyone to read: keep it if the copies may show who said what,"
        " or scrub or replace it"
    ),
    Judged.UNCLEAR: (
        "the judge model couldn't tell: see how the application uses it, then keep it or give"
        " it a rule"
    ),
}
"""What a person is asked about a column whose kind suggests no rule."""


def _asked(column: ColumnProfile, *, key: bool) -> str | None:
    """What to ask a person when no rule fits, or the evidence supports none; None otherwise."""
    if key:
        return (
            "a key column takes no rule: exclude the table, keep it"
            " structure-only, or rewrite the key in an after_transform hook"
        )
    if column.empty:
        return (
            "every value read was empty, so only its name suggests personal data: keep it if"
            " it is never filled in, or give it a rule for what it will hold"
        )
    paths = _holds_documents(column) and bool(_personal(column))
    if column.signals:
        # What the judge says of a whole document says nothing of the paths patterns matched.
        cleared = None if _judged(column) or paths else _clear(column)
        if cleared is None:
            return None
        return (
            f"the judge model read it as {cleared.kind}"
            + (f" ({cleared.reason})" if cleared.reason else "")
            + ", so the patterns may have matched something else: look at it, then keep it or"
            " give it a rule"
        )
    if paths or _notable(column) or any(v.kind in PERSONAL for v in _agreed(column)):
        return None
    open_verdicts = [v for v in column.verdicts if v.kind in ASKED]
    first = min(open_verdicts, key=lambda v: v.path is not None, default=None)
    return None if first is None else _ASK[first.kind]


def advise(table: Table, column: ColumnProfile, *, json_text: bool) -> Advice:
    """The rule a personal-looking column should get, and the reason, in words."""
    found = next(c for c in table.columns if c.name == column.column)
    keys = set(table.primary_key) | {c for fk in table.foreign_keys for c in fk.columns}
    if found.generated_from is not None:
        return _generated(table, found, column, json_text=json_text)
    asked = _asked(column, key=column.column in keys)
    if asked is not None:
        return Advice(column.column, None, asked)
    if any(v.kind in PERSONAL for v in _agreed(column)):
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


_JUDGED_REFINED: Mapping[Judged, frozenset[Hint]] = {
    Judged.PERSON: frozenset({Hint.FIRST_NAME, Hint.LAST_NAME, Hint.NAME}),
    Judged.ADDRESS: frozenset({Hint.ADDRESS, Hint.CITY, Hint.POSTCODE}),
    Judged.IP_ADDRESS: frozenset({Hint.IP}),
}
"""The hints a path's key can add to a judged kind, for a more precise faker."""


def judged_path_rule(kind: Judged, path: str) -> PathRule:
    """The rule for a JSON path judged ``kind``: the faker its key names, if it fits the kind.

    ``$.contact.last_name`` judged a person gets ``last_name``, not ``name``,
    as a column of that name does. A key that says nothing more keeps the
    kind's own rule.
    """
    try:
        steps = parse_path(path)
    except PathError:
        steps = ()
    names = [step.name for step in steps if isinstance(step, Member)]
    refined = _refined(kind, hints(names[-1])) if names else []
    return FakerRule(faker=FAKERS[refined[0]]) if refined else _JUDGED_PATH_RULES[kind]


def _refined(kind: Judged, found: Iterable[Hint]) -> list[Hint]:
    """The hints a name gives that make a judged kind more precise, such as ``last-name``."""
    return [hint for hint in found if hint in _JUDGED_REFINED.get(kind, frozenset())]


def findings(verdicts: Mapping[tuple[str, str | None], ColumnVerdict], order: Sequence[str]) -> str:
    """What the model found in a table, for its progress line: names, kinds and confidences.

    Never a value, since the line goes to CI logs. Columns the judge cleared are counted.
    """
    rank = {name: index for index, name in enumerate(order)}
    found: list[str] = []
    personal: set[str] = set()
    for (name, path), verdict in sorted(
        verdicts.items(), key=lambda i: (rank.get(i[0][0], len(rank)), i[0][0], i[0][1] or "")
    ):
        if verdict.kind in CLEARED:
            continue
        personal.add(name)
        where = name if path is None else f"{name} {path}"
        calls = (
            ""
            if verdict.agreed == verdict.calls
            else f", {verdict.agreed} of {verdict.calls} calls"
        )
        said = "is" if verdict.kind is Judged.UNCLEAR else "looks like"
        found.append(f"{where} {said} {verdict.kind.value} ({verdict.confidence:.2f}{calls})")
    judged = {name for name, _ in verdicts}
    rest = len([name for name in order if name in judged and name not in personal])
    missed = len([name for name in order if name not in judged])
    if rest or not (found or missed):
        found.append(f"{rest} column{'' if rest == 1 else 's'} nothing personal")
    if missed:
        found.append(f"{missed} column{'' if missed == 1 else 's'} the model left out")
    return "; ".join(found)


def _judged(column: ColumnProfile) -> tuple[ColumnVerdict, ...]:
    """Verdicts that the column, or a JSON path in it, holds personal data, or may."""
    return tuple(v for v in column.verdicts if v.kind in PERSONAL | ASKED)


DOCUMENT_SHARE = 0.5
"""The share of a column's sampled values that must be JSON documents, in a column whose
type isn't JSON, for the survey to treat it as a column of documents."""


def _holds_documents(column: ColumnProfile) -> bool:
    """Whether a column holds JSON documents: its type is JSON, or most sampled values are.

    A path's ``seen`` counts the documents that hold it, so the most-seen path's count
    is how many sampled values were documents, at least. A text column with a stray
    ``["x"]`` among its names isn't one.
    """
    if column.kind is ColumnKind.JSON:
        return True
    documents = max((path.seen for path in column.json_paths), default=0)
    return documents > DOCUMENT_SHARE * column.sampled


VERDICT_MAJORITY = 0.5
"""The share of a table's judge calls that must give a verdict before the survey proposes
a rule from it. More than half: 2 of 3 calls, or the only call when there is one. A
verdict fewer calls gave still makes the column a gap, so a person looks at it."""


def _agreed(column: ColumnProfile) -> tuple[ColumnVerdict, ...]:
    """Personal verdicts most of the judge's calls gave: the ones a rule may rest on."""
    return tuple(v for v in _judged(column) if v.agreed > VERDICT_MAJORITY * v.calls)


def _cleared(column: ColumnProfile) -> bool:
    """Whether the model is sure a column flagged only by its name holds nothing personal.

    Values the detectors or the span model matched still make a column a gap.
    """
    flagged = column.signals or _personal(column) or _notable(column) or _judged(column)
    return not flagged and _clear(column) is not None


def _clear(column: ColumnProfile) -> ColumnVerdict | None:
    """The verdict that a whole column holds nothing personal, when every call is sure of it."""
    return next(
        (v for v in column.verdicts if v.kind in CLEARED and v.path is None and _sure(v)), None
    )


def _sure(verdict: ColumnVerdict) -> bool:
    """A verdict confident enough, and agreed by every call, to make a column a high gap."""
    return verdict.confidence >= LABEL_SCORE and verdict.agreed == verdict.calls


def _verdict_advice(found: Column, column: ColumnProfile, *, json_text: bool) -> Advice:
    """The rule a judged column's kind suggests: for the column, or for its JSON paths.

    Only verdicts most calls agree on count (:func:`_agreed`). A column of JSON
    documents (:func:`_holds_documents`) takes rules for its paths, never one for all
    of it: a verdict on the whole document would replace every document with
    one fake value.
    """
    whole = [v for v in _agreed(column) if v.path is None and v.kind in PERSONAL]
    if whole and not _holds_documents(column):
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
        hinted = [*_refined(best.kind, column.hints), _JUDGED_HINTS[best.kind]]
        rule = suggest_rule(found, hinted, json_text=json_text)
        if rule is None:
            return Advice(
                column.column, None, "write an expression rule for it, or exclude the table"
            )
        basis = (
            f"the judge model called the whole column {best.kind}"
            f" (confidence {best.confidence:.2f}, {best.agreed} of {best.calls} calls)"
            + (f": {best.reason}" if best.reason else "")
        )
        return Advice(column.column, rule, f"add a {describe_rule(rule)} rule", basis)
    detected = _paths_rule(column)
    rules: dict[str, PathRule] = dict(detected.paths) if detected else {}
    for verdict in _agreed(column):
        path = verdict.path
        if (
            path is not None
            and path not in rules
            and verdict.kind in _JUDGED_PATH_RULES
            and not _HIDDEN.search(path)
        ):
            rules[path] = judged_path_rule(verdict.kind, path)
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
            "a generated column takes no rule, and it reads no other"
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
                f"a generated column takes no rule: add a"
                f" {describe_rule(rule)} rule to its source {named}",
            )
    return Advice(
        column.column,
        None,
        f"a generated column takes no rule: anonymize {named} instead",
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
    parts.extend(_judged_words(verdict, at=True) for verdict in _judged(column))
    hits = sum(column.signals.values())
    high = bool(column.signals) and (
        Signal.PAYMENT_CARD in column.signals
        or Signal.US_SSN in column.signals
        or hits >= _HIGH_SHARE * max(column.sampled, 1)
    )
    high = high or (not _short_and_repeated(column) and any(map(_strong, column.labels)))
    high = high or any(v.kind in PERSONAL and _sure(v) for v in _judged(column))
    return Gap(
        table=profiled.table,
        column=column.column,
        found="; ".join(parts),
        severity=Severity.HIGH if high else Severity.REVIEW,
        recommendation=advice.recommendation,
        advised=None if advice.rule is None else advice.column,
        paths=_path_findings(column, advice.rule),
        basis=advice.basis,
    )


def _judged_words(verdict: ColumnVerdict, *, at: bool) -> str:
    """A verdict in words, naming its path when ``at`` and it has one."""
    return (
        f"the model judged it {verdict.kind}"
        + (f" at {verdict.path}" if at and verdict.path else "")
        + f" (confidence {verdict.confidence:.2f}, {verdict.agreed} of {verdict.calls} calls)"
        + (f": {verdict.reason}" if verdict.reason else "")
    )


def _path_findings(column: ColumnProfile, rule: Rule | None) -> dict[str, str]:
    """What was found at each path ``rule`` names, if it is a paths rule: that path's only."""
    if not isinstance(rule, PathsRule):
        return {}
    found: dict[str, str] = {}
    for path in rule.paths:
        parts = [
            f"{kind} in {n} of {each.seen} sampled values"
            for each in column.json_paths
            if each.path == path
            for kind, n in sorted(each.classes.items())
            if kind in _PERSONAL_CLASSES
        ]
        parts.extend(
            f"the model found {label.kind} in {label.hits} of {label.checked} values"
            f" (best score {label.max_score:.2f})"
            for label in column.labels
            if label.path == path
        )
        parts.extend(
            _judged_words(verdict, at=False) for verdict in _judged(column) if verdict.path == path
        )
        found[path] = "; ".join(parts)
    return found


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
    run: "_Run",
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
    virtual = tuple(f"{r.child}.{r.column} -> {r.parent}" for r in references if holds(r))
    return Suggestions(
        exclude=_excludes(tables, run.resolver), virtual_fks=virtual, anonymize=anonymize
    )


def holds(reference: InferredReference) -> bool:
    """Whether an inferred reference matched in enough sampled values to follow it."""
    return matches(reference.matched, reference.checked)


def matches(matched: int, checked: int) -> bool:
    """Whether ``matched`` of ``checked`` sampled values are enough to call it a reference."""
    return matched >= _MATCHED_SHARE * checked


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
                f"survey is not supported for {spec.engine} sources yet; it profiles"
                " MySQL, PostgreSQL and Salesforce"
            )
            raise ProfilingError(message)
        sessions[name] = session
        profiling[name] = session
    return sessions, profiling


def profile(spec: Spec, registry: Registry, options: Options) -> Profiled:
    """Profile every source of ``spec``: what it holds, as counts, classes and shapes."""
    require_inside("survey", registry)
    with ExitStack() as models:
        with ExitStack() as stack:
            sessions, profiling = _sessions(spec, registry, stack)
            sources = catalogs(sessions)
            problems = collisions(sources)
            if problems:
                raise ProfilingError("; ".join(problems))
            json_text = registry.engine(spec.engine).capabilities().json_text
            run = _Run(spec, sources, options, json_text=json_text)
            _start_model(spec, registry, options, run, models)
            profiled: list[TableProfile] = []
            references: list[InferredReference] = []
            since: dict[str, dict[int, str]] = {}
            readings: dict[SourceName, Profile] = {}
            for source in sources:
                reading = stack.enter_context(profiling[source.name].profile(options.timeout))
                readings[source.name] = reading
                stats = {s.table: s for s in reading.stats()}
                tables = source.catalog.tables
                for table in progress.each("survey: reading table", tables, run.progress_name):
                    found = run.table(reading, table, stats.get(table.name))
                    profiled.append(found)
                    if found.time is not None:
                        since[found.table] = {
                            days: reading.since(found.time.column, days) for days in options.windows
                        }
                references.extend(run.references(reading, source.catalog.tables))
            parents = run.parents(readings, profiled, references)
        # The model reads after every source connection is closed: on a CPU it can take
        # long enough that a connection held open would be dropped as idle.
        profiled = run.label(profiled)
        profiled = run.judge_tables(profiled)
    found_gaps = gaps(profiled, run.catalog, json_text=run.json_text)
    bundle = Bundle(
        spec=spec.name,
        engine=spec.engine,
        as_of=run.as_of,
        sample_rows=options.sample_rows,
        tables=tuple(profiled),
        references=tuple(references),
        gaps=tuple(found_gaps),
        sizes=tuple(_sizes(profiled, options, since)),
        suggestions=_suggestions(profiled, references, run),
        parents=tuple(parents),
        classifier=_classifier_info(run),
        skipped=tuple(run.skipped),
    )
    return Profiled(bundle=bundle, catalog=run.catalog)


def _start_model(
    spec: Spec, registry: Registry, options: Options, run: _Run, stack: ExitStack
) -> None:
    """Start the model the machine's list and the spec choose; warn and go on if it won't."""
    try:
        entries = options.models if options.models is not None else load_models()
        entry = select(entries, spec.survey.model)
    except ClassifyError as error:
        raise ProfilingError(str(error)) from error
    if entry is None:
        return
    run.entry = entry
    try:
        factory = registry.classifier(entry.kind)
    except RegistryError as error:
        message = f"model {entry.name!r}: {error}"
        raise ProfilingError(message) from error
    runtime = None
    if spec.runtime is not None:
        ((kind, settings),) = spec.runtime.items()
        runtime = registry.runtime(kind, settings)
    owner = (options.work / ".model").resolve()
    try:
        started = stack.enter_context(factory(entry, runtime, owner))
        if isinstance(started, Judge):
            run.judge = started
        else:
            run.classifier = started
    except ModelSettingsError as error:
        raise ProfilingError(str(error)) from error
    except ClassifyError as error:
        run.skipped.append(
            f"labelling with model {entry.name!r} skipped, so free text wasn't labelled"
            f" and only the detectors ran: {error}"
        )


def _classifier_info(run: _Run) -> ClassifierInfo | None:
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
