# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The engine adapter interface.

An engine adapter does everything that depends on the engine: introspecting
the catalog, reading one consistent snapshot, building working databases in
scratch space, applying anonymization in native updates, packaging golden
images and restoring them for verification. The core drives these through the
protocols below and never contains engine-specific logic.

Engine software (servers and tools) runs in the vendor's container images
through a :class:`~datadouble.runtime.ContainerRuntime`; see
:mod:`datadouble.runtime`.

Adapters register under the ``datadouble.engines`` entry point group; the
entry point names a zero-argument callable that returns an
:class:`EngineAdapter`.
"""

import datetime as dt
import fnmatch
import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datadouble.catalog import Catalog, Requirement
from datadouble.names import ColumnName, ColumnRef, EngineName, GroupName, TableName
from datadouble.planner import Capabilities, Plan, PlannedGroup, PlannedRule
from datadouble.runtime import ContainerRuntime, identity
from datadouble.spec import (
    CHUNK_ROWS,
    AccountPrivileges,
    ExpressionRule,
    Hook,
    ImageFormat,
    ScrubRule,
    ShortenRule,
    TransformHook,
    shortens,
)
from datadouble.subset import Condition, Edge, KeyReader


class EngineError(Exception):
    """An engine operation that failed; the message is safe to show and log."""


class RequirementError(Exception):
    """The working image lacks requirements the sources use.

    ``problems`` lists each, with the source that uses it.
    """

    def __init__(self, problems: tuple[tuple[str, str], ...]) -> None:
        """Name every unmet requirement and its source."""
        super().__init__(
            f"the working image lacks {len(problems)} requirement(s) of the sources;"
            " name an image that has them in sources.<name>.image, or leave them out with"
            " exclude.requirements"
        )
        self.problems = problems


def unmet(needed: Iterable[Requirement], available: Iterable[Requirement]) -> tuple[str, ...]:
    """What ``needed`` asks for that ``available`` does not provide.

    An available requirement without a version provides every version.
    """
    offered: dict[tuple[str, str], set[str | None]] = {}
    for requirement in available:
        offered.setdefault((requirement.kind, requirement.name), set()).add(requirement.version)
    problems: list[str] = []
    for requirement in needed:
        versions = offered.get((requirement.kind, requirement.name))
        if versions is None:
            problems.append(f"{requirement.kind} {requirement.name} is not in the working image")
        elif None not in versions and requirement.version not in versions:
            listed = ", ".join(sorted(v for v in versions if v is not None))
            problems.append(
                f"{requirement.kind} {requirement.name} {requirement.version} is not in the"
                f" working image, which has {listed}"
            )
    return tuple(problems)


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class TableCount(_Model):
    """Rows in one table."""

    table: TableName
    rows: int


class ExtractResult(_Model):
    """What ``extract`` read."""

    server_version: str
    snapshot: str
    """The engine's identifier for the snapshot, for the manifest."""
    snapshots: dict[str, str] = Field(default_factory=dict[str, str])
    """Each database's snapshot, by database, for engines that read each
    database under its own (``snapshot`` is then empty)."""
    snapshot_seconds: float
    """How long the snapshot was held open."""
    counts: tuple[TableCount, ...]


@dataclass(frozen=True, slots=True)
class Tooling:
    """Where engine software runs: the runtime, the spec's image override and server settings."""

    runtime: ContainerRuntime
    image: str | None = None
    """The sources' ``image``; when None the adapter picks the vendor image itself."""
    server: Mapping[str, JsonValue] = field(default_factory=dict[str, JsonValue])
    """The sources' ``server`` settings, which the adapter parses."""


type Mapper = Callable[[PlannedRule, Iterable[str]], Mapping[str, str]]
"""Turns a rule and the distinct values of its column into replacements."""


@dataclass(frozen=True, slots=True)
class Transformation:
    """The anonymization ``transform`` applies to one working database.

    No transaction spans the whole transformation: each statement commits on
    its own. A failed transform leaves no stage manifest, so nothing packages
    the half-changed copy, and the next attempt starts from a fresh copy of
    the loaded database.
    """

    rules: tuple[PlannedRule, ...]
    mapper: Mapper
    """Replacements for value rules (faker, hash, format-preserving)."""
    hooks: tuple[TransformHook, ...]
    keys: Mapping[TableName, ColumnName] = field(default_factory=dict[TableName, ColumnName])
    """The column each table's updates are split by: its primary key, when
    that is one integer column that no rule changes. A table not listed is
    updated in one statement."""
    chunk_rows: int = CHUNK_ROWS
    """The rows each chunk of a table listed in ``keys`` holds, at most."""

    def tables(self) -> dict[TableName, list[PlannedRule]]:
        """The rules, by table, in the order they first appear."""
        by_table: dict[TableName, list[PlannedRule]] = {}
        for rule in self.rules:
            by_table.setdefault(rule.column.table, []).append(rule)
        return by_table

    def steps(self, rules: Sequence[PlannedRule]) -> Iterator["Transformation"]:
        """One table's ``rules`` as steps to apply in turn, each finished before the next is asked.

        An engine whose rules see what earlier ones wrote applies these, so an
        expression, or its ``where``, never reads text a cut has shortened: a
        condition that looks for something past the cut would miss the row and
        leave its real values. The cuts are a second step, after every other
        rule. Text that is scrubbed and cut is scrubbed whole in the first, so
        an expression reads what it would without the cut. A table with no
        expression, or no cut, takes one step.
        """
        cutting = [rule for rule in rules if shortens(rule.rule)]
        if not cutting or not any(isinstance(rule.rule, ExpressionRule) for rule in rules):
            yield replace(self, rules=tuple(rules))
            return
        full = {rule.column: rule for rule in cutting}
        cuts: dict[ColumnRef, dict[str, str]] = {}

        def whole(rule: PlannedRule, values: Iterable[str]) -> Mapping[str, str]:
            if rule.column not in full:
                return self.mapper(rule, values)
            values = tuple(values)
            scrubbed = self.mapper(rule, values)
            cut = self.mapper(full[rule.column], values)
            cuts[rule.column] = {scrubbed[value]: cut[value] for value in values}
            return scrubbed

        def shortened(rule: PlannedRule, values: Iterable[str]) -> Mapping[str, str]:
            if isinstance(rule.rule, ShortenRule):
                return self.mapper(rule, values)
            known = cuts[rule.column]
            values = tuple(values)
            if not known.keys() >= set(values):
                message = (
                    f"{rule.column}: the text changed after it was scrubbed, by an expression on"
                    " another column or as the engine stored it, so it can't be shortened;"
                    " remove shorten from the rule"
                )
                raise EngineError(message)
            return {value: known[value] for value in values}

        first = tuple(
            rule.model_copy(update={"rule": rule.rule.model_copy(update={"shorten": None})})
            if isinstance(rule.rule, ScrubRule)
            else rule
            for rule in rules
            if not isinstance(rule.rule, ShortenRule)
        )
        yield replace(self, rules=first, mapper=whole)
        yield replace(self, rules=tuple(cutting), mapper=shortened)


type KeyRange = tuple[int | None, int | None]
"""Keys after the first bound, up to and including the second; None leaves that end open."""


def key_ranges(
    key: ColumnName | None, following: Callable[[ColumnName, int | None], int | None]
) -> Iterator[KeyRange]:
    """Ranges of ``key`` that together cover every row, each about one chunk long.

    ``following(key, low)`` returns the key a chunk's worth of rows after
    ``low`` (after the start when None), or None when fewer rows than that
    remain. Each range is asked for only after the one before it has been
    yielded, so a caller may update the rows of one range before the next is
    found. A table without a key is one range, ``(None, None)``.
    """
    low: int | None = None
    while True:
        high = None if key is None else following(key, low)
        yield low, high
        if high is None:
            return
        low = high


def key_condition(column: str, bounds: KeyRange) -> str:
    """SQL selecting the rows whose ``column`` (already quoted) falls in ``bounds``."""
    low, high = bounds
    parts = [
        *([f"{column} > {low:d}"] if low is not None else []),
        *([f"{column} <= {high:d}"] if high is not None else []),
    ]
    return " AND ".join(parts) or "1 = 1"


def integer_key(value: object) -> int:
    """A key value read back from the server, which must be a whole number."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float | Decimal) and math.isfinite(value) and value == int(value):
        return int(value)
    message = f"a chunk key read back as {value!r}, not an integer"
    raise EngineError(message)


class Snapshot(KeyReader, Protocol):
    """One consistent point-in-time view of the source."""

    def extract(
        self,
        plan: Plan,
        selections: Mapping[TableName, Condition],
        directory: Path,
        tooling: Tooling,
    ) -> ExtractResult:
        """Write every extracted table's definition and chosen rows under ``directory``."""
        ...


class SourceSession(Protocol):
    """An open connection to the source."""

    def server_version(self) -> str:
        """The source server's version, which picks the default working image."""
        ...

    def namespaces(self) -> tuple[str, ...]:
        """The outermost namespaces (databases) the source reads, empty ones included.

        Several sources of a spec must not share one, since one working server
        holds them all. Engines whose namespaces exist only through their
        tables answer :func:`outermost` of the catalog.
        """
        ...

    def catalog(self) -> Catalog:
        """Introspect the tables, columns, keys and requirements."""
        ...

    def snapshot(self, as_of: dt.datetime) -> AbstractContextManager[Snapshot]:
        """Open a consistent snapshot; every read inside it sees the same data.

        ``as_of`` is the plan's anchor time, bound wherever spec SQL says ``:as_of``.
        """
        ...


SCAN_LIMIT = 16 * 1024 * 1024
"""The longest value, in characters, an adapter reads for the PII scan."""


class UnscannedReason(StrEnum):
    """Why the PII scan did not read a value, as its report says."""

    TOO_LONG = "too long to scan"
    """The value is longer than ``SCAN_LIMIT``."""
    UNREADABLE = "in a format the scan cannot read"
    """The value is stored in a form the adapter cannot turn into text, such
    as a compressed file."""


@dataclass(frozen=True, slots=True)
class Unscanned:
    """A value the PII scan does not read, or does not read all of."""

    length: int
    """The value's length, in the adapter's unit: characters or bytes."""
    reason: UnscannedReason = UnscannedReason.TOO_LONG


class RestoredImage(Protocol):
    """A golden image restored into scratch space for verification."""

    def counts(self, tables: Iterable[TableName]) -> dict[TableName, int]:
        """Rows in each table."""
        ...

    def orphans(self, edge: Edge) -> int:
        """Child rows whose non-null reference has no parent row."""
        ...

    def text_values(self, column: ColumnRef) -> Iterable[str | Unscanned]:
        """The distinct non-null values of a column, as text.

        An adapter that would have to cut long values short yields
        ``Unscanned`` for a value over ``SCAN_LIMIT`` instead, so that the scan
        reports it. So does one that cannot read part of a value, after
        yielding the text it could read.
        """
        ...

    def failing_rows(self, query: str) -> int:
        """Rows a native assertion query returns; zero means it passed."""
        ...


class WorkingDatabases(Protocol):
    """Working databases and images in scratch space."""

    def server_version(self) -> str:
        """The version of the server that builds and restores images."""
        ...

    def available(self) -> tuple[Requirement, ...] | None:
        """The requirements the working image can provide, one entry per version.

        An entry without a version provides every version of it. None means the
        working databases need none of the source's add-ons to hold its data,
        such as Salesforce's local copies of an org's managed packages' objects.
        """
        ...

    def close(self) -> None:
        """Stop whatever the working databases kept running between calls.

        A run calls it once it has finished with them, even after a failure;
        nothing is called afterwards.
        """
        ...

    def load(
        self,
        plan: Plan,
        group: PlannedGroup,
        extracts: tuple[Path, ...],
        directory: Path,
        hooks: tuple[Hook, ...],
    ) -> tuple[TableCount, ...]:
        """Build the group's working database in ``directory`` from the extracts.

        ``extracts`` holds one directory per source, in the spec's order, each
        written by that source's snapshot; every source's databases go into
        the one working database. There is more than one only when the
        engine's capabilities allow several sources. Runs ``before_load``
        hooks first, in the first source's default database, applies the
        group's fixups, and leaves the database stopped. A standalone group's
        database holds exactly its closure: the tables of ``group.packaged()``,
        with the rows of :func:`group_extract` where it has them, and of the
        group's objects, created in dependency order, no others.
        """
        ...

    def transform(
        self,
        group: PlannedGroup,
        source: Path,
        directory: Path,
        transformation: Transformation,
    ) -> tuple[TableCount, ...]:
        """Copy the loaded database to ``directory`` and anonymize it there.

        Every rule for a table is applied in one native update per chunk of
        the table's key (``transformation.keys``), and then the
        ``after_transform`` hooks run. Each statement or chunk commits on its
        own. An interrupted transform leaves a half-done copy, which the run
        never packages: it writes the stage's manifest only once this returns.
        Returns the row counts afterwards, since hooks may add or remove rows.
        """
        ...

    def package(self, source: Path, image_format: ImageFormat, directory: Path) -> None:
        """Write the working database in ``source`` as an image in ``directory``.

        A physical image's files may be hard links to the working database's
        (:func:`~datadouble.files.link_tree`): nothing writes them before they
        are archived, except accounts, and the run gives the image files of its
        own (:func:`~datadouble.files.detach_tree`) before adding those.
        """
        ...

    def restore(
        self, image: Path, image_format: ImageFormat, directory: Path
    ) -> AbstractContextManager[RestoredImage]:
        """Restore an image into ``directory`` and open it for checks.

        ``image`` is an unpacked archive the caller removes afterwards, so a
        physical image's files may be moved into ``directory``
        (:func:`~datadouble.files.move_tree`) rather than copied.
        """
        ...


class ProfileTimeoutError(EngineError):
    """A profiling query that ran past the survey's time limit; the survey carries on without it."""


class TableStats(_Model):
    """What the engine's own statistics say about a table, without reading its rows."""

    table: TableName
    rows: int | None
    """Estimated rows; None when the engine has no estimate yet, such as a table never analyzed."""
    bytes: int | None
    """Estimated size on disk, indexes included; None when the engine has no estimate."""
    written: dt.datetime | None = None
    """When the table was last written, for engines that keep it (MySQL), in UTC."""
    indexed: tuple[ColumnName, ...] = ()
    """Columns that lead an index, so a range count on them is cheap."""


type SampleRow = tuple[str | None, ...]
"""One sampled row's values as text, in the order the columns were asked for."""


class SampleMethod(StrEnum):
    """How an engine chose a sample's rows, so a reader can judge how well it covers the table."""

    WHOLE = "whole"
    """Every row: the table is no bigger than the sample."""
    RANDOM = "random"
    """Rows chosen at random across the table, such as from a random sample of its pages."""
    SPREAD = "spread"
    """Short runs from random points across a single-column integer key, and the newest run."""
    NEWEST = "newest"
    """The newest rows by a key that can't be spread over, such as a text key."""
    FIRST = "first"
    """Rows in the order the engine returns them: the table has no key to order by."""


@dataclass(frozen=True, slots=True)
class Sample:
    """Sampled rows, and how they were chosen."""

    rows: Sequence[SampleRow]
    method: SampleMethod


@dataclass(frozen=True, slots=True)
class Typed:
    """A polymorphic column's values for one of its parents: those whose type column says so."""

    column: ColumnName
    """The column that holds the parent's key, such as ``subject_id``."""
    type: ColumnName
    """The column beside it that names the parent, such as ``subject_type``."""
    value: str
    """What it says, such as ``Order``."""


class Profile(Protocol):
    """Read-only, bounded queries for ``datadouble survey``, under its per-query time limit.

    Every method raises :class:`ProfileTimeoutError` when a query runs past the
    limit, and :class:`EngineError` for any other failure.
    """

    def stats(self) -> tuple[TableStats, ...]:
        """Every table's statistics, from the engine's catalog."""
        ...

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        """At most ``rows`` rows of ``columns``, spread across the table (decision 185).

        ``estimate`` is the table's estimated row count, for engines that sample a
        fraction of its pages. Reads use indexes or page samples, never a scan of
        the whole table.
        """
        ...

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        """At most ``rows`` non-empty values of one sparse column, as text, spread as ``sample``.

        A survey asks only for text and JSON columns that were mostly empty in
        the sample. The query may run until the per-query time limit stops it.
        """
        ...

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        """Rows whose ``column`` is at or after each cutoff, in one pass over the widest.

        Asked only of columns that lead an index.
        """
        ...

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        """Distinct non-null ``reference`` values of the rows at or after each cutoff.

        How many parent rows the rows of each time window reference, counted in
        one pass over the widest. Asked only of columns that lead an index.
        """
        ...

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """The latest value of ``column``, in UTC; asked only of indexed columns."""
        ...

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        """How many of a sample of ``child.column``'s values ``parent.key`` holds.

        Returns how many distinct non-null values were checked, at most
        ``rows``, and how many of them the parent has; None when the engine
        cannot join the two tables, such as PostgreSQL tables in different
        databases. A :class:`Typed` column's values come only from the
        child rows whose type column names this parent.
        """
        ...

    def since(self, column: ColumnName, days: int) -> str:
        """A seed condition for rows from the ``days`` days before ``:as_of``.

        It is written in the engine's own query language, as a spec's seeds are.
        """
        ...

    def equals(self, typed: Typed) -> str:
        """A condition for the rows whose type is ``typed``'s, as :meth:`since` writes one.

        It becomes the ``when`` of a polymorphic reference: ``subject_type = 'Order'``.
        """
        ...


@dataclass(frozen=True, slots=True)
class Selection:
    """Which rows an inquiry reads, and what it computes from each."""

    as_of: dt.datetime
    """The time ``:as_of`` stands for."""
    where: str | None = None
    """Only rows that match this condition; every row without it."""
    expression: str | None = None
    """An expression over each row, read beside the column."""


@runtime_checkable
class Inquiring(Profile, Protocol):
    """A profile that also answers inquiries (``datadouble.survey.inquiries``).

    Conditions and expressions are SQL a driver wrote, in the engine's own
    language, with ``:as_of`` bound to ``as_of``, as in a spec's seeds. They
    run in the profile's read-only, time-limited session.
    """

    def count(self, table: TableName, where: str | None, as_of: dt.datetime) -> int:
        """How many rows of ``table`` match ``where``, or every row without it."""
        ...

    def matching(
        self, table: TableName, column: ColumnName, rows: int, selection: "Selection"
    ) -> Sequence[SampleRow]:
        """At most ``rows`` rows that match the selection's condition, read as text.

        Each row is ``column``'s value, then the selection's expression over
        the same row when it has one.
        """
        ...

    def charsets(self, table: TableName) -> Mapping[ColumnName, str]:
        """The character set of each of ``table``'s text columns, as the engine names it.

        Columns the engine stores in a character set that holds every
        character may be left out.
        """
        ...


class ColumnNotes(_Model):
    """What an engine records about a column for the people who use it, besides its name and type.

    A survey gives them to the model that judges the column, and takes
    name hints from the label when the name itself suggests nothing. A
    ``listed`` column takes no name hints.
    """

    label: str | None = None
    """The column's display name, such as ``Date of Birth`` for ``DOB__c``."""
    description: str | None = None
    """Help text or a comment, describing what the column holds."""
    values: tuple[str, ...] = ()
    """The values the column allows, such as a picklist's."""
    listed: bool = False
    """Whether the column holds only values chosen from a list the engine keeps, as
    a picklist does. Its name then says nothing of what it holds: a stage's
    ``StageName`` holds no person's name."""


@runtime_checkable
class Described(Protocol):
    """A :class:`Profile` of an engine that records labels or help text for columns."""

    def notes(self, table: TableName) -> Mapping[ColumnName, ColumnNotes]:
        """The notes of ``table``'s columns that have any."""
        ...


@runtime_checkable
class Profiling(Protocol):
    """A source session that ``datadouble survey`` can profile."""

    def profile(self, timeout: int) -> AbstractContextManager[Profile]:
        """Open read-only profiling, each query limited to ``timeout`` seconds."""
        ...


def utc(value: object) -> dt.datetime | None:
    """A date or time the engine returned, as an aware UTC time; None for anything else.

    A date is taken as its midnight, and a time without a zone as UTC.
    """
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.UTC)
        return value.astimezone(dt.UTC)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.UTC)
    return None


@dataclass(frozen=True)
class Account:
    """One of ``package.accounts``, with its password resolved; the password never prints."""

    user: str
    password: str = field(repr=False)
    privileges: AccountPrivileges = AccountPrivileges.ALL


@runtime_checkable
class Accounts(Protocol):
    """Working databases that can give a physical image accounts (``Capabilities.accounts``)."""

    def add_accounts(self, image: Path, accounts: Sequence[Account]) -> None:
        """Give the physical image in ``image`` the accounts, each with its privileges.

        An existing user of an account's name gets the account's password and
        privileges. Each account must then log in over the network with its
        password, and only with it, or this raises :class:`EngineError`. The
        password must not appear in messages, or in plain text in any statement
        a server could log.
        """
        ...


class ServerPlan(_Model):
    """How to run a server on a copy of a physical image, in a container.

    The copy is mounted at ``mount``, owned by ``owner``; ``command`` runs as
    that owner, with the copy's password in the environment variable
    ``DATADOUBLE_PASSWORD``, and must leave a server listening on ``port``
    that accepts ``user`` with that password over the network. ``ready``
    exits successfully once it does.
    """

    image: str
    mount: str
    owner: str
    command: tuple[str, ...]
    ready: tuple[str, ...]
    port: int
    database: str
    """The database clients connect to by default; a copy holds every database
    its image does, and this is the source's default one."""
    user: str


GROUP_EXTRACTS = "groups"
"""Where, in the extract stage's directory beside ``data``, standalone groups' own rows go."""


def group_extract_path(extract: Path, group: GroupName) -> Path:
    """Where a standalone group's own rows from one source are extracted.

    ``extract`` is that source's shared extract, ``data/<source>``; the
    group's own extract of it is ``groups/<group>/<source>``, beside ``data``,
    so it can never be taken for a source's.
    """
    return extract.parent.parent / GROUP_EXTRACTS / group / extract.name


def group_extract(extract: Path, group: GroupName) -> Path | None:
    """A standalone group's own extract, if it has one.

    It holds, in the shared extract's format, the rows of the tables the
    group's closure pulls in, and of its own tables when they gained rows a
    pulled-in table references. ``load`` takes the tables it lists from
    here, the group's other own tables from the shared extract, and leaves
    pulled-in tables it does not list without rows.
    """
    path = group_extract_path(extract, group)
    return path if path.is_dir() else None


def choose_databases(
    present: Iterable[str], wanted: Iterable[str], reserved: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """The databases a source's ``connection.databases`` names or matches, sorted.

    Each entry is a name or a shell-style glob. A name must be ``present`` and a
    glob must match at least one present database, so a typing mistake fails
    rather than quietly reading less. ``reserved`` databases (the engine's own)
    are never matched, and naming one fails.
    """
    available = frozenset(present)
    chosen: set[str] = set()
    for entry in wanted:
        if not any(character in entry for character in "*?["):
            if entry in reserved:
                message = f"database {entry} belongs to the server itself and cannot be read"
                raise EngineError(message)
            if entry not in available:
                message = f"database {entry} is not on the source, or the user cannot see it"
                raise EngineError(message)
            chosen.add(entry)
            continue
        matched = {name for name in available - reserved if fnmatch.fnmatchcase(name, entry)}
        if not matched:
            message = f"the database pattern {entry} matches no database on the source"
            raise EngineError(message)
        chosen |= matched
    return tuple(sorted(chosen))


def outermost(catalog: Catalog) -> tuple[str, ...]:
    """The outermost namespaces of a catalog's tables, in catalog order."""
    return tuple(dict.fromkeys(table.name.outermost for table in catalog.tables))


def one_extract(extracts: tuple[Path, ...]) -> Path:
    """The one extract of an engine that reads one source per spec."""
    if len(extracts) != 1:
        message = f"this engine loads one source's extract, not {len(extracts)}"
        raise EngineError(message)
    return extracts[0]


def check_owner(engine: "EngineAdapter") -> None:
    """Fail unless Datadouble runs as the user the engine's copies are served as."""
    if identity() != engine.owner:
        message = (
            f"{engine.name} images are served as {engine.owner}, so their files must belong to"
            f" that user and group; Datadouble runs as {identity()}. Run it as {engine.owner}"
            f" (for example `docker run --user {engine.owner}` or a pod's runAsUser and"
            " runAsGroup)"
        )
        raise EngineError(message)


class EngineAdapter(Protocol):
    """An engine: its capabilities, the source side and the scratch side."""

    @property
    def name(self) -> EngineName:
        """The name specs use for this engine."""
        ...

    @property
    def owner(self) -> str:
        """The ``uid:gid`` a copy of its images is served as, in its vendor's image.

        Datadouble runs as this user to build, fetch and replicate the engine's
        images, so their files already belong to the server that will open
        them (decision 86).
        """
        ...

    def capabilities(self) -> Capabilities:
        """What the engine supports, for planning."""
        ...

    def connect(self, connection: Mapping[str, JsonValue]) -> AbstractContextManager[SourceSession]:
        """Open one source, described by its ``connection`` in the spec's ``sources``."""
        ...

    def working(self, scratch: Path, tooling: Tooling, source_version: str) -> WorkingDatabases:
        """Working databases under ``scratch``, which only holds files this run owns.

        They run in ``tooling.image``, or by default the vendor's image for
        ``source_version``: the newest version of the sources the extracts
        were read from, which all share one version line.
        """
        ...

    def server(self, image: Path, server_image: str | None) -> ServerPlan:
        """How to serve a copy of the unpacked physical image ``image``.

        ``server_image`` overrides the container image the engine would choose.
        """
        ...
