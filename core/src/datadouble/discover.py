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
production boundary (decision 98).

The engine work is behind :class:`~datadouble.engine.Profiling`; everything
here is engine-neutral heuristics over what the adapter returns.
"""

import datetime as dt
import getpass
import json
import os
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datadouble.boundary import require_inside
from datadouble.catalog import Catalog, Column, ColumnKind, Table
from datadouble.engine import (
    EngineError,
    Profile,
    Profiling,
    SourceSession,
    TableStats,
    utc,
)
from datadouble.locales import Detector, packs
from datadouble.names import ColumnName, SourceName, TableName
from datadouble.pii import Detectors
from datadouble.planner import SourceCatalog, collisions, merge, misfit
from datadouble.registry import Registry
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
        if item is Signal.PAYMENT_CARD:
            options = FormatPreservingOptions(luhn=True)
            candidates.append(FormatPreservingRule(format_preserving=options))
        if item in {Signal.US_SSN, Hint.NATIONAL_ID}:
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

    def _skip(self, what: str, error: EngineError) -> None:
        """Record a query that failed or ran past the time limit; discover carries on."""
        self.skipped.append(f"{what} skipped: {error}")

    def table(self, profile: Profile, table: Table, stats: TableStats | None) -> TableProfile:
        treatment = self.treatments[table.name]
        rows = stats.rows if stats else None
        indexed = frozenset(stats.indexed) if stats else frozenset[ColumnName]()
        chosen = time_column(table, indexed)
        sampled: Sequence[tuple[str | None, ...]] = ()
        columns = tuple(c for c in table.columns if c.kind is not ColumnKind.BINARY)
        if treatment is Treatment.COPIED and columns:
            try:
                sampled = profile.sample(
                    table.name, tuple(c.name for c in columns), self.options.sample_rows, rows
                )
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
            time=time,
            columns=self._columns(table, columns, values),
            clutter=clutter(table.name),
            stale=stale,
        )

    def _columns(
        self,
        table: Table,
        columns: Sequence[Column],
        values: Mapping[ColumnName, Sequence[str]],
    ) -> tuple[ColumnProfile, ...]:
        found: list[ColumnProfile] = []
        for column in columns:
            texts = values[column.name]
            counted: Counter[Signal] = Counter()
            for text in texts:
                counted.update(signals(text))
            paths = json_paths(texts) if column.kind in {ColumnKind.JSON, ColumnKind.TEXT} else ()
            named = hints(column.name, column.kind)
            if not (counted or named or paths):
                continue
            found.append(
                ColumnProfile(
                    column=column.name,
                    kind=column.kind,
                    sampled=len(texts),
                    prose=sum(1 for t in texts if len(t) > _SHORT_TEXT and " " in t.strip()),
                    signals=dict(sorted(counted.items())),
                    hints=named,
                    json_paths=paths,
                    covered=(table.name, column.name) in self.covered,
                )
            )
        return tuple(found)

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
        parents = _Parents(tuple(t for t in tables if self.treatments[t.name] is Treatment.COPIED))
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


class _Parents:
    """Tables with a single-column primary key, by name and by key name."""

    def __init__(self, tables: Sequence[Table]) -> None:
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
    ValueClass.PAYMENT_CARD: FormatPreservingRule(
        format_preserving=FormatPreservingOptions(luhn=True)
    ),
    ValueClass.US_SSN: FormatPreservingRule(format_preserving=FormatPreservingOptions()),
}

_SCRUBBED: Mapping[Signal, ScrubKind] = {
    Signal.EMAIL: ScrubKind.EMAIL,
    Signal.PHONE: ScrubKind.PHONE_NUMBER,
    Signal.PAYMENT_CARD: ScrubKind.CREDIT_CARD,
    Signal.US_SSN: ScrubKind.NATIONAL_ID,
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
    if _personal(column):
        return _json_advice(found, column, json_text=json_text)
    if _free_text(column) and column.signals:
        return _scrub_advice(found, column, json_text=json_text)
    rule = _suggested(found, column, json_text=json_text)
    if rule is not None:
        return Advice(column.column, rule, f"add a {describe_rule(rule)} rule")
    return Advice(column.column, None, "write an expression rule for it, or exclude the table")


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
    if set(column.signals) <= set(_SCRUBBED):
        scrub = ScrubRule(scrub=tuple(_SCRUBBED[s] for s in column.signals))
        if misfit(found, scrub, json_text=json_text) is None:
            return Advice(column.column, scrub, f"add a {describe_rule(scrub)} rule")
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


def _gaps(tables: Sequence[TableProfile], catalog: Catalog, *, json_text: bool) -> list[Gap]:
    found: list[Gap] = []
    for profiled in tables:
        if profiled.treatment is not Treatment.COPIED:
            continue
        table = next(t for t in catalog.tables if str(t.name) == profiled.table)
        for column in profiled.columns:
            if column.covered or not (column.signals or column.hints or _personal(column)):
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
    hits = sum(column.signals.values())
    high = bool(column.signals) and (
        Signal.PAYMENT_CARD in column.signals
        or Signal.US_SSN in column.signals
        or hits >= _HIGH_SHARE * max(column.sampled, 1)
    )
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
            if column.covered:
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
    with ExitStack() as stack:
        sessions, profiling = _sessions(spec, registry, stack)
        sources = catalogs(sessions)
        problems = collisions(sources)
        if problems:
            raise DiscoverError("; ".join(problems))
        json_text = registry.engine(spec.engine).capabilities().json_text
        run = _Discovery(spec, sources, options, json_text=json_text)
        profiled: list[TableProfile] = []
        references: list[InferredReference] = []
        since: dict[str, dict[int, str]] = {}
        for source in sources:
            profile = stack.enter_context(profiling[source.name].profile(options.timeout))
            stats = {s.table: s for s in profile.stats()}
            for table in source.catalog.tables:
                found = run.table(profile, table, stats.get(table.name))
                profiled.append(found)
                if found.time is not None:
                    since[found.table] = {
                        days: profile.since(found.time.column, days) for days in options.windows
                    }
            references.extend(run.references(profile, source.catalog.tables))
    gaps = _gaps(profiled, run.catalog, json_text=run.json_text)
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
        gaps=tuple(gaps),
        sizes=tuple(_sizes(profiled, options, since)),
        suggestions=_suggestions(profiled, references, run),
        skipped=tuple(run.skipped),
    )
    return Discovered(bundle=bundle, files=write(bundle, run.samples, options.output))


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


def _list_section(title: str, items: Sequence[str], intro: str) -> list[str]:
    if not items:
        return []
    return ["", f"## {title}", "", intro, "", *(f"- {item}" for item in items)]
