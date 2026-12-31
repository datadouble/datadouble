# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The planner: from a spec, a live catalog and a lock to an execution plan.

Planning resolves every name in the spec, applies excludes and strict mode,
builds the reference graph with its fallbacks, assigns tables to image groups,
works out what each group's image needs (package planning, in
:mod:`datadouble.closure`), chooses a strategy and checks the anonymization
rules. It reports every problem it finds, not just the first.
"""

import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import assert_never

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from datadouble import jailer
from datadouble.catalog import (
    Catalog,
    CatalogLock,
    Column,
    ColumnKind,
    Dependency,
    ForeignKey,
    Limit,
    LimitUnit,
    ObjectRef,
    Requirement,
    Table,
)
from datadouble.charsets import checker
from datadouble.classify import JUDGES, VARIABLE, ClassifyError, ModelEntry, load_models
from datadouble.closure import Closure, GroupInput, Packaging, Pulled, RowsRule, close
from datadouble.fixed import stored, unstorable
from datadouble.images import version_line
from datadouble.jsonpath import PathError, parse_path
from datadouble.locales import PACKS, Detector, Pack
from datadouble.names import (
    ColumnName,
    ColumnRef,
    EngineName,
    GroupName,
    SourceName,
    SpecName,
    TableName,
)
from datadouble.resolve import Reference, ResolveError, Resolver
from datadouble.spec import (
    AccountPrivileges,
    Assertion,
    EdgePolicy,
    ExpressionRule,
    FakerKind,
    FakerRule,
    FixedRule,
    FixedValue,
    FormatPreservingRule,
    HashRule,
    ImageFormat,
    Locale,
    NullOptions,
    NullRule,
    Objects,
    OnMissing,
    PathsFrom,
    PathsRule,
    PulledRows,
    Rule,
    ScrubKind,
    ScrubRule,
    Selection,
    SelectorKind,
    ShortenRule,
    Spec,
    SpecLayer,
    Strategy,
    Strict,
    StrictLevel,
    StrictOverrides,
    Unselected,
    anonymizes,
    shortens,
)
from datadouble.strict import (
    OBJECT_KINDS,
    Difference,
    Excludes,
    Finding,
    Match,
    PatternMatch,
    StrictReport,
    check_strict,
    resolve_excludes,
    resolve_selection,
)
from datadouble.subset import (
    Edge,
    EdgeMode,
    Graph,
    SubsetError,
    TableRule,
    nested_conditions,
)


class AccountNames(BaseModel):
    """The user names an engine can give copies' accounts (``package.accounts``)."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    max_characters: int | None = None
    """The longest name, in characters."""
    max_bytes: int | None = None
    """The longest name, in bytes of UTF-8."""
    reserved: tuple[str, ...] = ()
    """Names the engine or Datadouble keeps for itself, such as its build user."""
    reserved_prefixes: tuple[str, ...] = ()
    """Prefixes the engine keeps for its own names."""
    keep_all: tuple[str, ...] = ()
    """Names an account can have only with ``privileges: all``, such as a bootstrap
    superuser that cannot lose its privileges."""

    def problems(self, engine: str, user: str, privileges: AccountPrivileges) -> list[str]:
        """Why ``engine`` cannot give an account ``user`` these privileges, if it cannot."""
        found: list[str] = []
        if user in self.keep_all and privileges is not AccountPrivileges.ALL:
            found.append(
                f"package.accounts: {user!r} must keep every privilege on {engine}"
                " (privileges: all)"
            )
        if self.max_characters is not None and len(user) > self.max_characters:
            found.append(
                f"package.accounts: {user!r} is longer than the {self.max_characters}"
                f" characters {engine} allows"
            )
        if self.max_bytes is not None and len(user.encode()) > self.max_bytes:
            found.append(
                f"package.accounts: {user!r} is longer than the {self.max_bytes}"
                f" bytes {engine} allows"
            )
        if user in self.reserved:
            found.append(f"package.accounts: {user!r} is a name {engine} keeps for itself")
        found.extend(
            f"package.accounts: {user!r} starts with {prefix!r}, which {engine} keeps for itself"
            for prefix in self.reserved_prefixes
            if user.startswith(prefix)
        )
        return found


class TypeLimit(BaseModel):
    """The limit of the text column types one pattern matches.

    ``pattern`` must match the whole type, as the catalog spells it, ignoring
    case. Its first group is the size, unless ``size`` gives one.
    """

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    pattern: str
    unit: LimitUnit
    size: int | None = None

    def limit(self, column_type: str) -> Limit | None:
        """The limit of ``column_type``, if this pattern matches it."""
        found = re.fullmatch(self.pattern, column_type.strip(), re.IGNORECASE)
        if found is None:
            return None
        size = self.size if self.size is not None else int(found[1])
        return Limit(size=size, unit=self.unit)


class Capabilities(BaseModel):
    """What an engine adapter can do, as far as planning is concerned."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    formats: tuple[ImageFormat, ...]
    expressions: bool
    """Whether the expression strategy is available (an engine-native language)."""
    nested: bool
    """Whether strategy A is available (the engine evaluates nested selections)."""
    hooks: bool = True
    """Whether ``before_load`` and ``after_transform`` hooks can run."""
    sql_dialect: str | None = None
    """The SQL dialect the engine speaks, as sqlglot names it, such as ``postgres``: what
    a refine session reads hooks in. None for an engine whose hooks aren't SQL, which
    sqlglot's own dialect then reads."""
    containers: bool = True
    """Whether the engine runs software in containers, so a build needs the
    spec's ``runtime``. Without, a spec may leave ``runtime`` out."""
    complete: bool = False
    """Whether every table must be seeded or excluded, as a file tree's top-level
    directories must be: nothing in the source goes unconsidered."""
    version_line: int = Field(default=1, ge=1)
    """How many leading numbers of a server version name its compatibility line:
    1 for PostgreSQL (``17``), 2 for MySQL (``8.4``), whose minor releases change
    what a data directory holds."""
    accounts: AccountNames | None = None
    """The names physical images' accounts (``package.accounts``) can have; None
    when the adapter cannot give images accounts."""
    standalone: bool = False
    """Whether the adapter can build standalone images: load what a closure
    pulls in, and leave out of the image every object the closure lacks."""
    joins_outermost: bool = True
    """Whether one query can join tables in different outermost namespaces.
    PostgreSQL's databases cannot be joined, so a virtual reference between
    two of them fails the plan."""
    several_sources: bool = False
    """Whether one working server can hold several sources' extracts, so a
    spec may name more than one source."""
    json_text: bool = False
    """Whether value rules read a JSON column's values as JSON text, as SQL
    engines do, so ``paths`` rules can apply to it. A document store's object
    fields are not text; rules address their nested fields by field path."""
    set_types: tuple[str, ...] = ()
    """The column types that hold each value once in a row, as a Redis set does,
    so two values cut to the same text would become one."""
    limits: tuple[TypeLimit, ...] = ()
    """The text column types whose values have a most they can hold; the
    first that matches a type gives its limit. A type none matches holds any
    length."""

    def limit(self, column: Column) -> Limit | None:
        """The most a value of ``column`` can hold, for a text column whose type has a limit."""
        if column.kind is not ColumnKind.TEXT:
            return None
        found = (limit.limit(column.type) for limit in self.limits)
        return next((limit for limit in found if limit is not None), None)


@dataclass(frozen=True, slots=True)
class SourceCatalog:
    """What planning needs from one source: its catalog and its server's version."""

    name: SourceName
    catalog: Catalog
    server_version: str
    namespaces: tuple[str, ...] = ()
    """The databases the source reads, empty ones included (``SourceSession.namespaces``)."""

    def databases(self) -> tuple[str, ...]:
        """Its outermost namespaces: those it reads, and those its tables are in."""
        found = (*self.namespaces, *(t.name.outermost for t in self.catalog.tables))
        return tuple(dict.fromkeys(found))


class PlanError(Exception):
    """A spec that cannot be planned against the catalog."""

    def __init__(self, problems: tuple[str, ...], strict: StrictReport | None = None) -> None:
        """Keep every problem, and the strict-mode report if it failed.

        Each problem is a note too, so a traceback, such as a failing test's,
        says what they were.
        """
        count = len(problems)
        super().__init__(f"the plan has {count} problem{'s' if count != 1 else ''}")
        self.problems = problems
        self.strict = strict
        for problem in problems:
            self.add_note(problem)


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class PlannedRule(_Model):
    """An anonymization rule resolved to a column."""

    column: ColumnRef
    kind: ColumnKind
    type: str
    """The column's type as the engine spells it."""
    rule: Rule
    limit: Limit | None = Field(default=None, exclude_if=lambda value: value is None)
    """The most a value of the column can hold, for a text column whose type has
    a limit; value rules cut their replacements to fit it."""


class Fixup(_Model):
    """A fallback applied to a working database at load."""

    edge: Edge
    mode: EdgeMode
    parent_present: bool
    """Whether the parent table is in the same working database."""


class PlannedGroup(_Model):
    """One image group: its tables, what it needs, and how references leaving it are handled."""

    name: GroupName
    tables: tuple[TableName, ...]
    requires: tuple[GroupName, ...]
    omitted_references: tuple[str, ...]
    """References whose constraints are left out because the parent is elsewhere."""
    fixups: tuple[Fixup, ...]
    standalone: bool = False
    """Whether the image must work on its own, holding everything in ``pulled``."""
    roots: tuple[ObjectRef, ...] = ()
    """The objects the spec and the group declare in ``objects``."""
    objects: tuple[ObjectRef, ...] = ()
    """Every object the image needs, dependencies first: those that come with
    its tables, its roots, and what they need."""
    pulled: tuple[Pulled, ...] = ()
    """What a standalone group's closure pulled in from outside the group, and from where."""

    def packaged(self) -> tuple[TableName, ...]:
        """The tables its image holds: its own, then those its closure pulls in."""
        return (*self.tables, *(p.table for p in self.pulled if p.table is not None))

    def rowless(self) -> frozenset[TableName]:
        """Pulled-in tables that come without rows."""
        return frozenset(
            p.table for p in self.pulled if p.table is not None and p.rows is PulledRows.NONE
        )

    def rows(self) -> dict[TableName, PulledRows]:
        """Which rows of each pulled-in table its image holds."""
        return {p.table: p.rows for p in self.pulled if p.table is not None and p.rows}


class PiiAllow(_Model):
    """Values the PII scan accepts in one column, as ``LIKE`` patterns."""

    column: ColumnRef
    path: str = ""
    """The JSON path inside the column's documents that the patterns cover,
    such as ``$.contact.email``, or empty for the column's whole values."""
    kind: Detector | None = None
    """The one kind of finding the patterns excuse, or None for every kind."""
    patterns: tuple[str, ...]


_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_ALLOW_PATH = re.compile(r"\$[.\[]")


class PlannedPaths(_Model):
    """How the chosen rows of one table name files: ``files.paths_from``, resolved."""

    table: TableName
    columns: tuple[ColumnName, ...]
    """The columns the template names, in the order its placeholders first use them."""
    template: str
    """The path, with ``{column}`` for each column's value."""
    match: str | None = None
    """A regular expression whose first group, where it matches, is the path."""

    def path(self, values: tuple[object, ...]) -> str | None:
        """The path one row names, given its values of ``columns``; None if it names none."""
        if any(value is None for value in values):
            return None
        by_column = dict(zip(self.columns, (str(value) for value in values), strict=True))
        filled = _PLACEHOLDER.sub(lambda found: by_column[ColumnName(found[1])], self.template)
        if self.match is None:
            return filled
        matched = re.search(self.match, filled)
        return matched[1] if matched else None


class PlannedSource(_Model):
    """One of the spec's sources, as planned."""

    name: SourceName
    server_version: str
    catalog_fingerprint: str
    """Its live catalog's fingerprint, which its snapshot checks again."""
    namespaces: tuple[str, ...]
    """The outermost namespaces (databases) of its tables, which no other source has."""
    requirements: tuple[Requirement, ...] = ()
    """The requirements it uses that the copies keep, which the working image must provide."""


class SourceReference(_Model):
    """A reference between two sources, read under different snapshots."""

    edge: str
    """The reference's name, as the plan's edges give it."""
    child: TableName
    child_source: SourceName
    parent: TableName
    parent_source: SourceName


class PlannedSeed(_Model):
    """One ``subset.seeds`` key and the tables it gave a seed to."""

    pattern: str
    """The key as the spec wrote it: a table name or a glob."""
    tables: tuple[TableName, ...]
    """The tables it gave its condition to; a table's own name wins over a pattern."""


class Plan(_Model):
    """Everything the later stages need, recorded in the plan's manifest."""

    spec: SpecName
    engine: EngineName
    as_of: AwareDatetime
    strategy: Strategy
    catalog_fingerprint: str
    excludes: Excludes
    strict: StrictReport | None
    tables: tuple[TableRule, ...]
    edges: tuple[Edge, ...]
    groups: tuple[PlannedGroup, ...]
    formats: tuple[ImageFormat, ...]
    anonymization: tuple[PlannedRule, ...]
    rewrites: tuple[ColumnRef, ...]
    pii_allow: tuple[PiiAllow, ...]
    locales: tuple[Locale, ...] = (Locale.US,)
    """The locale packs the PII scan runs and fakes come from, first pack
    first. Plans written without them come from versions that had only ``us``."""
    models: tuple[ModelEntry, ...] = ()
    """The entries of the machine's model list that ``scrub`` rules use to
    find ``person`` and ``address``; each such rule names its entry."""
    assertions: tuple[Assertion, ...]
    catalog: Catalog
    """The live catalog minus excluded tables, objects and requirements."""
    omitted: tuple[Requirement, ...] = ()
    """The sources' requirements that ``exclude.requirements`` leaves out."""
    left_out_views: tuple[ObjectRef, ...] = ()
    """Views no ``exclude`` entry names that copies lack all the same: each reads
    an excluded table, itself or through another such view."""
    warnings: tuple[str, ...]
    paths_from: PlannedPaths | None = None
    """How the chosen rows name the files to copy too."""
    seeds: tuple[PlannedSeed, ...] = ()
    """Each seed key and the tables it matched."""
    unselected: tuple[TableName, ...] = ()
    """Kept tables no seed or followed reference selected, handled by ``subset.unselected``."""
    sources: tuple[PlannedSource, ...] = ()
    """Every source, in the spec's order, with its version and namespaces."""
    between_sources: tuple[SourceReference, ...] = ()
    """References whose child and parent are in different sources: each side is
    read under its own snapshot, so the pair is not one point in time."""
    spec_layers: tuple[SpecLayer, ...] = ()
    """Every file the spec was read from, with its SHA-256, the spec's own file last."""

    def graph(self) -> Graph:
        """The selection graph."""
        return Graph({rule.table: rule for rule in self.tables}, self.edges)

    def extracted(self) -> tuple[TableName, ...]:
        """Tables whose definitions and rows are extracted."""
        excluded = self.excludes.excluded()
        return tuple(rule.table for rule in self.tables if rule.table not in excluded)

    def source_of(self, table: TableName) -> SourceName:
        """The source a table belongs to."""
        return next(s.name for s in self.sources if table.outermost in s.namespaces)

    def of_source(self, name: SourceName) -> "Plan":
        """This plan as one source's snapshot sees it: its tables, edges and catalog only.

        Its ``catalog_fingerprint`` is the source's own, which the snapshot
        checks against its catalog.
        """
        source = next(s for s in self.sources if s.name == name)
        namespaces = frozenset(source.namespaces)

        def own(table: TableName) -> bool:
            return table.outermost in namespaces

        def matches(found: tuple[PatternMatch, ...]) -> tuple[PatternMatch, ...]:
            return tuple(
                m.model_copy(update={"tables": tuple(t for t in m.tables if own(t))}) for m in found
            )

        def excluded(found: tuple[Match, ...]) -> tuple[Match, ...]:
            return tuple(
                m.model_copy(
                    update={
                        "tables": tuple(t for t in m.tables if own(t)),
                        "objects": tuple(o for o in m.objects if o.namespace[0] in namespaces),
                    }
                )
                for m in found
            )

        return self.model_copy(
            update={
                "catalog_fingerprint": source.catalog_fingerprint,
                "catalog": self.catalog.model_copy(
                    update={"tables": tuple(t for t in self.catalog.tables if own(t.name))}
                ),
                "tables": tuple(rule for rule in self.tables if own(rule.table)),
                "edges": tuple(e for e in self.edges if own(e.child) and own(e.parent)),
                "excludes": Excludes(
                    exclude=excluded(self.excludes.exclude),
                    structure_only=matches(self.excludes.structure_only),
                ),
                "between_sources": (),
            }
        )


class PlanOptions(_Model):
    """Overrides from the request, applied over the spec."""

    now: AwareDatetime | None = None
    """The time ``as_of`` defaults to when the spec has none; the current time if omitted."""
    strict: StrictOverrides | None = None
    """Levels set over the spec's ``strict``, for the kinds named."""
    strategy: Strategy | None = None
    formats: tuple[ImageFormat, ...] | None = None
    layers: tuple[SpecLayer, ...] = ()
    """The files the spec was read from, recorded in the plan."""


_FAKER_KINDS: dict[FakerKind, frozenset[ColumnKind]] = {
    FakerKind.DATE_OF_BIRTH: frozenset({ColumnKind.DATE, ColumnKind.TIMESTAMP, ColumnKind.TEXT}),
}
_TEXT = frozenset({ColumnKind.TEXT})
_TEXT_OR_INTEGER = frozenset({ColumnKind.TEXT, ColumnKind.INTEGER})
_TEXT_OR_JSON = frozenset({ColumnKind.TEXT, ColumnKind.JSON})


class _Planner:
    def __init__(
        self,
        spec: Spec,
        catalog: Catalog,
        lock: CatalogLock | None,
        capabilities: Capabilities,
        options: PlanOptions,
    ) -> None:
        self.spec = spec
        self.listed: tuple[ModelEntry, ...] | None = None
        """The machine's model list, read when a rule first needs it."""
        self.models: dict[str, ModelEntry] = {}
        """The entries the rules use, by name."""
        self.catalog = catalog
        self.lock = lock
        self.capabilities = capabilities
        self.options = options
        self.resolver = Resolver(catalog, case_sensitive=spec.case_sensitive)
        self.problems: list[str] = []
        self.warnings: list[str] = []
        self.group_roots: dict[GroupName, tuple[ObjectRef, ...]] = {}
        self.closures: dict[GroupName, Closure] = {}
        self.sources: tuple[PlannedSource, ...] = ()
        self.excluded_objects: frozenset[ObjectRef] = frozenset()

    def attempt[**P, T](
        self, action: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T | None:
        try:
            return action(*args, **kwargs)
        except ResolveError as error:
            self.problems.append(str(error))
            return None

    def allow_key(self, text: str) -> tuple[str, str]:
        """Split a PII allow key, ``table.column`` or ``table.column$.path``.

        The path takes the syntax of ``paths`` rules.
        """
        for match in _ALLOW_PATH.finditer(text):
            column, path = text[: match.start()], text[match.start() :]
            if "." not in column:
                continue
            try:
                parse_path(path)
            except PathError as error:
                self.problems.append(f"verify.pii_scan.allow: {error}")
            return column, path
        return text, ""

    def allow_kinds(
        self, text: str, given: tuple[str, ...] | dict[str, tuple[str, ...]]
    ) -> list[tuple[Detector | None, tuple[str, ...]]]:
        """A PII allow entry's patterns, by the kind they excuse (None for every kind)."""
        if isinstance(given, tuple):
            return [(None, given)]
        kinds: list[tuple[Detector | None, tuple[str, ...]]] = []
        listed = self.spec.verify.pii_scan.locales
        for name, patterns in given.items():
            owner = next(
                (
                    locale
                    for locale, pack in PACKS.items()
                    if any(kind == name for kind, _ in pack.identifiers)
                ),
                None,
            )
            if owner is not None and owner not in listed:
                self.problems.append(
                    f"verify.pii_scan.allow.{text}: the scan reports {name} only with the"
                    f" {owner} locale pack, which verify.pii_scan.locales does not list"
                )
            elif name in Detector:
                kinds.append((Detector(name), patterns))
            else:
                known = ", ".join(Detector)
                self.problems.append(
                    f"verify.pii_scan.allow.{text}: {name!r} is not a kind the scan reports;"
                    f" use one of {known}"
                )
        return kinds

    # Excludes and strict mode

    def levels(self) -> Strict:
        overrides = self.options.strict
        return self.spec.strict if overrides is None else overrides.over(self.spec.strict)

    def strict_report(self, excludes: Excludes) -> StrictReport | None:
        strict = self.levels()
        if self.lock is None:
            if strict.data is StrictLevel.OFF and not strict.failing():
                self.warnings.append("no catalog lock: strict mode cannot compare anything")
            else:
                self.problems.append(
                    "strict mode cannot compare the catalog without a catalog lock; "
                    "write one with `datadouble lock`"
                )
            return None
        # What an entry matched in the lock is excluded too: a table that left
        # the source after the lock was written is no difference.
        locked = resolve_excludes(
            Resolver(self.lock.catalog, case_sensitive=self.spec.case_sensitive),
            self.spec.exclude,
            (),
        )
        left_out = excludes.left_out() | locked.left_out()
        report = check_strict(self.catalog, self.lock, left_out, strict, self.breaks)
        self.warnings.extend(
            f"strict mode: {finding}" for finding in report.findings if finding.severity == "warn"
        )
        return report

    def breaks(self, finding: Finding) -> str | None:
        """What a difference from the lock breaks, if anything.

        A changed column breaks its anonymization rule when the rule no longer
        fits it. A removed object breaks a packaged table or a root that still
        needs it; a new or changed object breaks an image whose closure reaches
        it and then something the image cannot have (package planning).
        """
        if finding.ref is not None:
            return self.object_breaks(finding, finding.ref)
        if finding.difference is not Difference.COLUMN_CHANGED:
            return None
        found = self.rules_by_column().get(finding.object)
        if found is None:
            return None
        column, rule = found
        problem = misfit(column, rule, json_text=self.capabilities.json_text)
        which = "anonymization" if anonymizes(rule) else "shorten"
        return None if problem is None else f"its {which} rule no longer fits: {problem}"

    def object_breaks(self, finding: Finding, ref: ObjectRef) -> str | None:
        """What a new, changed or removed object breaks in the images, if anything."""
        if finding.difference is not Difference.OBJECT_REMOVED:
            reasons = [c.broken[ref] for c in self.closures.values() if ref in c.broken]
            return "; ".join(dict.fromkeys(reasons)) or None
        # Strict mode compares only with a lock.
        lock = self.lock.catalog if self.lock is not None else self.catalog
        packaged = {t for closure in self.closures.values() for t in closure.tables}
        needing = [
            f"packaged table {table.name} still needs it"
            for table in lock.tables
            if table.name in packaged
            and any(edge.object == ref and not edge.inferred for edge in table.depends_on)
        ]
        locked = Resolver(lock, case_sensitive=self.spec.case_sensitive)
        needing.extend(
            f"{_declarer(name)} declares it in objects"
            for name, roots in self.declared()
            if any(ref in match.objects for match in resolve_selection(locked, roots))
        )
        return "; ".join(dict.fromkeys(needing)) or None

    def declared(self) -> list[tuple[GroupName | None, Objects]]:
        """The spec's roots, and each group's."""
        return [
            (None, self.spec.objects),
            *((name, group.objects) for name, group in self.spec.images.items()),
        ]

    def roots(self) -> dict[GroupName, tuple[ObjectRef, ...]]:
        """Each group's roots, the spec's first; an entry that matches no object is a problem."""
        resolved: dict[GroupName | None, list[ObjectRef]] = {}
        for name, roots in self.declared():
            found: list[ObjectRef] = []
            for match in resolve_selection(self.resolver, roots):
                if not match.objects:
                    self.problems.append(
                        f"{_declarer(name)}: objects: {match.kind}: {match.pattern!r} matches"
                        " nothing in the catalog"
                    )
                found.extend(match.objects)
            resolved[name] = found
        shared = resolved[None]
        return {name: tuple(dict.fromkeys((*shared, *resolved[name]))) for name in self.spec.images}

    def rules_by_column(self) -> dict[str, tuple[Column, Rule]]:
        """Each anonymized column, by name, with its rule.

        Names that do not resolve are skipped here and reported by :meth:`anonymization`.
        """
        found: dict[str, tuple[Column, Rule]] = {}
        for table_text, columns in self.spec.anonymize.items():
            try:
                table = self.resolver.table(table_text)
                for column_text, rule in columns.items():
                    column = self.resolver.column_of(table, column_text)
                    found[str(ColumnRef(table=table.name, column=column.name))] = (column, rule)
            except ResolveError:
                continue
        return found

    # References

    def _declared(self, reference: Reference) -> ForeignKey | None:
        candidates = [
            fk
            for fk in reference.child.foreign_keys
            if fk.target == reference.parent.name
            and (reference.columns is None or fk.columns == reference.columns)
            and (reference.parent_columns is None or fk.target_columns == reference.parent_columns)
        ]
        if len(candidates) > 1:
            names = ", ".join(fk.name for fk in candidates)
            message = (
                f"{reference.child.name} has several references to {reference.parent.name} "
                f"({names}); name the columns, as child.column -> parent"
            )
            raise ResolveError(message)
        return candidates[0] if candidates else None

    def virtual_edges(self) -> list[Edge]:
        edges: list[Edge] = []
        for text, virtual in self.spec.subset.virtual_fks.items():
            reference = self.attempt(self.resolver.reference, text)
            if reference is None:
                continue
            if reference.columns is None:
                self.problems.append(f"virtual reference {text!r} must name the child columns")
                continue
            child, parent = reference.child.name, reference.parent.name
            if not self.capabilities.joins_outermost and child.outermost != parent.outermost:
                self.problems.append(
                    f"virtual reference {text!r} joins {child.outermost} and {parent.outermost},"
                    f" which one {self.catalog.engine} query cannot read together"
                )
                continue
            parent_columns = reference.parent_columns or reference.parent.primary_key
            if len(parent_columns) != len(reference.columns):
                self.problems.append(
                    f"virtual reference {text!r} has {len(reference.columns)} child column(s) "
                    f"and {len(parent_columns)} parent column(s)"
                )
                continue
            edges.append(
                Edge(
                    name=f"virtual: {text}",
                    child=reference.child.name,
                    columns=reference.columns,
                    parent=reference.parent.name,
                    parent_columns=parent_columns,
                    when=virtual.when,
                    virtual=True,
                    parent_unique=parent_columns == reference.parent.primary_key,
                )
            )
        return edges

    def find_edge(self, edges: list[Edge], reference: Reference, text: str) -> int | None:
        try:
            declared = self._declared(reference)
        except ResolveError as error:
            self.problems.append(str(error))
            return None
        for index, edge in enumerate(edges):
            if edge.child != reference.child.name or edge.parent != reference.parent.name:
                continue
            if declared is not None and not edge.virtual and edge.name == declared.name:
                return index
            if edge.virtual and (reference.columns is None or edge.columns == reference.columns):
                return index
        if declared is not None:
            # Edges hold every kept table's foreign keys, so a declared one
            # missing from them belongs to an excluded table.
            self.problems.append(
                f"{text!r} is a reference of {reference.child.name}, which exclude leaves out"
            )
            return None
        self.problems.append(f"{text!r} matches no reference in the catalog or virtual_fks")
        return None

    def edges(self, tables: Iterable[Table]) -> list[Edge]:
        edges = [
            Edge(
                name=fk.name,
                child=table.name,
                columns=fk.columns,
                parent=fk.target,
                parent_columns=fk.target_columns,
            )
            for table in tables
            for fk in table.foreign_keys
        ]
        edges.extend(self.virtual_edges())
        for text, policy in self.spec.subset.edges.items():
            reference = self.attempt(self.resolver.reference, text)
            index = None if reference is None else self.find_edge(edges, reference, text)
            if index is not None:
                edges[index] = replace(edges[index], mode=edge_mode(policy))
        for text in self.spec.subset.follow.down:
            reference = self.attempt(self.resolver.downward, text)
            index = None if reference is None else self.find_edge(edges, reference, text)
            if index is not None:
                edges[index] = replace(edges[index], down=True)
        return edges

    def check_edge(
        self, edge: Edge, rules: dict[TableName, TableRule], excluded: frozenset[TableName]
    ) -> None:
        child_rule = rules.get(edge.child)
        if child_rule is None or not child_rule.rows_kept:
            # A child without rows references nothing, so its references need no fallback.
            return
        parent_rule = rules.get(edge.parent)
        parent_keeps_rows = parent_rule is not None and parent_rule.rows_kept
        if edge.mode in {EdgeMode.FOLLOW, EdgeMode.ALL} and not parent_keeps_rows:
            why = "is excluded" if edge.parent in excluded else "keeps no rows"
            self.problems.append(
                f"{edge.child} references {edge.parent} ({edge.name}), which {why}; "
                "give the reference a fallback: on_missing null, stub or drop"
            )
        child = self.catalog.table(edge.child)
        if child is not None and edge.mode is EdgeMode.NULL:
            fixed = [c for c in edge.columns if not (col := child.column(c)) or not col.nullable]
            if fixed:
                self.problems.append(
                    f"{edge.name}: on_missing null needs nullable columns, but "
                    f"{', '.join(fixed)} cannot be null"
                )
        if edge.mode is EdgeMode.STUB:
            self.check_stub(edge, parent_keeps_rows=parent_keeps_rows)
        if edge.mode is EdgeMode.DROP and edge.when is not None:
            self.problems.append(
                f"{edge.name}: on_missing drop is not supported on a reference with `when`; "
                "use on_missing null"
            )

    def check_stub(self, edge: Edge, *, parent_keeps_rows: bool) -> None:
        parent = self.catalog.table(edge.parent)
        if parent is None or not parent_keeps_rows:
            self.problems.append(
                f"{edge.name}: on_missing stub needs {edge.parent} in the image, with rows"
            )
            return
        own = {c for fk in parent.foreign_keys for c in fk.columns} - set(edge.parent_columns)
        blocked = [c.name for c in parent.columns if c.name in own and not c.nullable]
        if blocked:
            self.problems.append(
                f"{edge.name}: cannot stub {edge.parent}, whose references "
                f"{', '.join(blocked)} cannot be null"
            )

    # Groups

    def included(self) -> dict[GroupName, tuple[Match, ...]]:
        """What each group's ``include`` patterns match."""
        return {
            name: resolve_selection(self.resolver, group.include)
            for name, group in self.spec.images.items()
        }

    def placement(
        self, included: dict[GroupName, tuple[Match, ...]]
    ) -> dict[ObjectRef, tuple[GroupName, ...]]:
        """The groups whose ``include`` patterns match each object."""
        placed: dict[ObjectRef, tuple[GroupName, ...]] = {}
        for name, matches in included.items():
            for ref in dict.fromkeys(ref for match in matches for ref in match.objects):
                if ref not in self.excluded_objects:
                    placed[ref] = (*placed.get(ref, ()), name)
        return placed

    def rows_rules(self, name: GroupName, edges: list[Edge]) -> tuple[RowsRule, ...]:
        """A group's ``rows`` overrides, resolved: references to edges, tables to names."""
        found: list[RowsRule] = []
        for key, rows in self.spec.images[name].rows.items():
            if "->" in key:
                reference = self.attempt(self.resolver.reference, key)
                index = None if reference is None else self.find_edge(edges, reference, key)
                if index is not None:
                    found.append(RowsRule(key=key, rows=rows, edge=edges[index]))
                continue
            if _is_glob(key):
                tables = self.resolver.glob(key.strip())
            else:
                table = self.attempt(self.resolver.table, key)
                tables = () if table is None else (table.name,)
            if tables:
                found.append(RowsRule(key=key, rows=rows, tables=frozenset(tables)))
            elif _is_glob(key):
                self.problems.append(f"group {name!r}: rows: {key!r} matches no table")
        return tuple(found)

    def check_standalone(self) -> None:
        """Refuse standalone groups the engine adapter cannot build."""
        if self.capabilities.standalone:
            return
        for name, group in self.spec.images.items():
            closure = self.closures[name]
            if group.standalone and (closure.pulled or self.catalog.objects):
                self.problems.append(
                    f"group {name!r} is standalone, and the {self.catalog.engine} adapter "
                    "cannot build standalone images yet"
                )

    def members(
        self, kept: tuple[TableName, ...], included: dict[GroupName, tuple[Match, ...]]
    ) -> dict[GroupName, tuple[TableName, ...]]:
        """The kept tables each group's patterns include."""
        found: dict[GroupName, tuple[TableName, ...]] = {}
        for name, matches in included.items():
            tables = frozenset(table for match in matches for table in match.tables)
            found[name] = tuple(table for table in kept if table in tables)
        return found

    def check_namespaces(self) -> None:
        """Refuse ``namespaces`` patterns when the source's tables have no namespaces."""
        if not self.catalog.tables or any(t.name.namespace for t in self.catalog.tables):
            return
        users: list[tuple[str, Selection]] = [("exclude", self.spec.exclude)]
        users += [(f"group {name!r}: include", g.include) for name, g in self.spec.images.items()]
        self.problems.extend(
            f"{where}: namespaces: a {self.catalog.engine} source's tables have no"
            " namespaces; select them with `tables`"
            for where, selection in users
            if selection.namespaces
        )

    def check_excluded_objects(self, excluded: frozenset[TableName]) -> None:
        """Fail what copies keep that needs an excluded object, naming both.

        A kept table or object that needs one by an exact edge is a problem;
        by an inferred edge, a warning. Objects that need an excluded table
        are left out of copies, so they need nothing.
        """
        gone = self.excluded_objects
        if not gone:
            return
        kept: list[tuple[str, tuple[Dependency, ...]]] = [
            (f"table {table.name}", table.depends_on)
            for table in self.catalog.tables
            if table.name not in excluded
        ]
        kept += [
            (str(item.ref), item.depends_on)
            for item in self.catalog.objects
            if item.ref not in gone and not item.needs_table(excluded)
        ]
        for holder, edges in kept:
            for edge in edges:
                if edge.object not in gone:
                    continue
                if edge.inferred:
                    self.warnings.append(
                        f"{holder} may need {edge.object} (an inferred dependency), which"
                        " exclude leaves out"
                    )
                else:
                    self.problems.append(
                        f"{holder} needs {edge.object}, which exclude leaves out; exclude"
                        f" {holder} too, or keep {edge.object}"
                    )
        for name, roots in self.group_roots.items():
            self.problems.extend(
                f"group {name!r}: objects declares {ref}, which exclude leaves out"
                for ref in roots
                if ref in gone
            )

    def left_out_views(self, excluded: frozenset[TableName]) -> tuple[ObjectRef, ...]:
        """The kept views that read an excluded table, itself or through another such view."""
        views = [
            item
            for item in self.catalog.objects
            if item.ref.kind in OBJECT_KINDS[SelectorKind.VIEWS]
            and item.ref not in self.excluded_objects
        ]
        gone: set[ObjectRef] = set()
        while True:
            more = frozenset(
                view.ref
                for view in views
                if view.ref not in gone
                and any(
                    edge.table in excluded or edge.object in gone
                    for edge in view.depends_on
                    if not edge.inferred
                )
            )
            if not more:
                return tuple(view.ref for view in views if view.ref in gone)
            gone |= more

    def check_uses(self, excluded: frozenset[TableName], left_out: tuple[Requirement, ...]) -> None:
        """Fail each kept object that uses an excluded requirement, naming the entry to add.

        A copy lacks the requirement, so the object could not be created in
        it. Objects that need an excluded table are left out of copies, so
        they use nothing.
        """
        gone = {requirement.name: requirement for requirement in left_out}
        for item in self.catalog.objects:
            if item.ref in self.excluded_objects or item.needs_table(excluded):
                continue
            kind = next(key for key, kinds in OBJECT_KINDS.items() if item.ref.kind in kinds)
            self.problems.extend(
                f"{item.ref} uses {gone[name].kind} {name}, which exclude leaves out, so copies"
                f" cannot have it; exclude it too, with {Resolver.pattern_of(item.ref)!r} or a"
                f" pattern that matches it under `exclude.{kind}`"
                for name in item.uses
                if name in gone
            )

    def groups(
        self,
        kept: tuple[TableName, ...],
        edges: list[Edge],
        rules: dict[TableName, TableRule],
        members: dict[GroupName, tuple[TableName, ...]],
    ) -> tuple[PlannedGroup, ...]:
        placed = {table for tables in members.values() for table in tables}
        placed |= {t for closure in self.closures.values() for t in closure.tables}
        self.warnings.extend(
            f"{table} is in no image group: its rows are extracted but not packaged"
            for table in kept
            if table not in placed
        )
        planned: list[PlannedGroup] = []
        for name, group in self.spec.images.items():
            closure = self.closures[name]
            # A standalone group holds what its closure pulls in, too; a
            # pulled-in table without rows cannot keep references to it.
            tables = set(closure.tables)
            rowless = {p.table for p in closure.pulled if p.rows is PulledRows.NONE}
            reachable = self.required(name)
            omitted: list[str] = []
            fixups: list[Fixup] = []
            for edge in edges:
                if edge.child not in tables:
                    continue
                if edge.parent in rowless and edge.child not in rowless:
                    omitted.append(edge.name)
                    continue
                parent_here = edge.parent in tables
                parent_rule = rules.get(edge.parent)
                parent_rows = parent_rule is not None and parent_rule.rows_kept
                if not parent_here:
                    omitted.append(edge.name)
                    self.check_crossing(
                        name, edge, parent_rows=parent_rows, members=members, reachable=reachable
                    )
                if edge.mode in {EdgeMode.NULL, EdgeMode.STUB}:
                    fixups.append(Fixup(edge=edge, mode=edge.mode, parent_present=parent_here))
            planned.append(
                PlannedGroup(
                    name=name,
                    tables=members[name],
                    requires=group.requires,
                    omitted_references=tuple(omitted),
                    fixups=tuple(fixups),
                    standalone=group.standalone,
                    roots=self.group_roots[name],
                    objects=closure.objects,
                    pulled=closure.pulled,
                )
            )
        return tuple(planned)

    def required(self, name: GroupName) -> frozenset[GroupName]:
        seen: set[GroupName] = set()
        pending = list(self.spec.images[name].requires)
        while pending:
            group = pending.pop()
            if group not in seen:
                seen.add(group)
                pending.extend(self.spec.images[group].requires)
        return frozenset(seen)

    def check_crossing(
        self,
        name: GroupName,
        edge: Edge,
        *,
        parent_rows: bool,
        members: dict[GroupName, tuple[TableName, ...]],
        reachable: frozenset[GroupName],
    ) -> None:
        if not parent_rows or edge.mode is EdgeMode.NULL:
            return
        if edge.mode in {EdgeMode.STUB, EdgeMode.DROP}:
            self.problems.append(
                f"group {name!r}: {edge.name} leaves the group with on_missing "
                f"{edge.mode}, which version 1 supports only within a group; "
                "use on_missing null or `requires`"
            )
            return
        if not any(edge.parent in members[group] for group in reachable):
            self.problems.append(
                f"group {name!r}: {edge.child} references {edge.parent} ({edge.name}) in "
                "another group; add `requires:` for a group containing it, or give the "
                "reference a fallback"
            )

    # Anonymization

    def anonymization(
        self, excluded: frozenset[TableName], key_columns: frozenset[ColumnRef]
    ) -> tuple[PlannedRule, ...]:
        planned: list[PlannedRule] = []
        for table_text, columns in self.spec.anonymize.items():
            table = self.attempt(self.resolver.table, table_text)
            if table is None:
                continue
            if table.name in excluded:
                self.problems.append(f"anonymization rules name {table.name}, which is excluded")
                continue
            for column_text, rule in columns.items():
                column = self.attempt(self.resolver.column_of, table, column_text)
                if column is None:
                    continue
                ref = ColumnRef(table=table.name, column=column.name)
                modelled = self.with_model(ref, _nulled(rule))
                self.check_rule(ref, column, modelled, key_columns)
                limit = self.capabilities.limit(column)
                if isinstance(modelled, FixedRule):
                    found = unfixable(column, modelled.fixed, limit)
                    self.problems.extend(f"{ref} {problem}" for problem in found)
                self.problems.extend(
                    f"{ref} {problem}"
                    for problem in unshortenable(column, rule, self.capabilities.set_types)
                )
                planned.append(
                    PlannedRule(
                        column=ref, kind=column.kind, type=column.type, rule=modelled, limit=limit
                    )
                )
        self.check_derived({r.column for r in planned if anonymizes(r.rule)}, excluded)
        return tuple(planned)

    def check_derived(self, ruled: set[ColumnRef], excluded: frozenset[TableName]) -> None:
        """Fail a column that some rows build from anonymized columns, but that keeps its values.

        ``ruled`` holds the columns whose rules anonymize: a shortened column keeps real text.
        """
        for table in self.catalog.tables:
            if table.name in excluded:
                continue
            for column in table.columns:
                if column.derived_from is None:
                    continue
                if ColumnRef(table=table.name, column=column.name) in ruled:
                    continue
                parts = [
                    part
                    for part in column.derived_from
                    if ColumnRef(table=table.name, column=part) in ruled
                ]
                if parts:
                    self.problems.append(
                        f"{table.name}.{column.name} is built from {', '.join(parts)} on some"
                        " rows, so it holds their real values there; give it a rule that"
                        " anonymizes too"
                    )

    def check_rule(
        self,
        ref: ColumnRef,
        column: Column,
        rule: Rule,
        key_columns: frozenset[ColumnRef],
    ) -> None:
        if ref in key_columns:
            self.problems.append(
                f"{ref} is part of a primary or foreign key; "
                f"{'anonymizing' if anonymizes(rule) else 'shortening'} key columns "
                "is not supported"
            )
        if column.generated_from is not None:
            self.problems.append(_generated(ref, column.generated_from, rule))
        if isinstance(rule, ExpressionRule) and not self.capabilities.expressions:
            self.problems.append(
                f"{ref}: the {self.catalog.engine} adapter has no expression language"
            )
        problem = misfit(column, rule, json_text=self.capabilities.json_text)
        if problem is not None:
            self.problems.append(f"{ref} {problem}")
        self.problems.extend(f"{ref}: {problem}" for problem in self.fakes(rule))

    def fakes(self, rule: Rule) -> list[str]:
        """Why the locale packs cannot give the fakes a rule, or a rule inside it, asks for."""
        if isinstance(rule, PathsRule):
            return [problem for inner in rule.paths.values() for problem in self.fakes(inner)]
        if isinstance(rule, ScrubRule):
            return self.scrubbed(rule)
        if not isinstance(rule, FakerRule):
            return []
        named = self.spec.verify.pii_scan.locales
        locale = rule.locale or named[0]
        if locale not in named:
            listed = ", ".join(named)
            message = (
                f"the {locale} locale pack is not in verify.pii_scan.locales ({listed}); "
                "add it there, so the scan knows its fakes"
            )
            return [message]
        offers: dict[FakerKind, tuple[str, Callable[[Pack], bool]]] = {
            FakerKind.IBAN: ("IBANs", lambda pack: pack.iban is not None),
            FakerKind.NATIONAL_ID: ("national IDs", lambda pack: pack.national_id is not None),
            FakerKind.CREDIT_CARD: ("card brands", lambda pack: bool(pack.cards)),
        }
        what, offered = offers.get(rule.faker, ("", lambda _pack: True))
        if offered(PACKS[locale]):
            return []
        having = ", ".join(sorted(p for p, pack in PACKS.items() if offered(pack)))
        return [f"the {locale} locale pack has no {what}; name one that has, such as {having}"]

    def with_model(self, ref: ColumnRef, rule: Rule) -> Rule:
        """``rule`` with each scrub rule that lists a model kind naming the entry it uses."""
        if isinstance(rule, PathsRule):
            paths = {path: self.with_model(ref, inner) for path, inner in rule.paths.items()}
            return rule.model_copy(update={"paths": paths})
        if not isinstance(rule, ScrubRule) or not rule.model_kinds():
            return rule
        entry = self.model_entry(ref, rule)
        if entry is None:
            return rule
        self.models.setdefault(entry.name, entry)
        return rule.model_copy(update={"model": entry.name})

    def model_entry(self, ref: ColumnRef, rule: ScrubRule) -> ModelEntry | None:
        """The listed entry that finds ``rule``'s model kinds; a problem if there is none."""
        kinds = " and ".join(sorted(rule.model_kinds()))
        try:
            if self.listed is None:
                self.listed = load_models()
        except ClassifyError as error:
            self.problems.append(f"{ref}: scrub lists {kinds}, so it needs a model: {error}")
            return None
        named = rule.model or self.spec.survey.model
        where = "its model" if rule.model is not None else "the spec's survey.model"
        entry: ModelEntry | None
        if named is None:
            if not self.listed:
                self.problems.append(
                    f"{ref}: scrub lists {kinds}, which only a span model finds, and this"
                    f" machine's model list (the file {VARIABLE} names) has no entries; list a"
                    f" span model there, or remove {kinds} from the rule"
                )
                return None
            entry = self.listed[0]
        else:
            entry = next((e for e in self.listed if e.name == named), None)
            if entry is None:
                listed = ", ".join(e.name for e in self.listed) or "none"
                self.problems.append(
                    f"{ref}: scrub lists {kinds}, and {where} names {named!r}, which this"
                    f" machine's model list doesn't hold (listed: {listed}); add it to the file"
                    f" {VARIABLE} names, or name a listed one. Datadouble never falls back to"
                    " another model"
                )
                return None
        if entry.kind in JUDGES:
            self.problems.append(
                f"{ref}: scrub lists {kinds}, and model {entry.name!r} is a generative model"
                f" (kind {entry.kind}) that judges whole tables and cannot mark names in"
                " text; give the rule a model of a span model, such as one of kind builtin"
            )
            return None
        return entry

    def scrubbed(self, rule: ScrubRule) -> list[str]:
        """Why the listed locale packs cannot find a kind a scrub rule names."""
        named = self.spec.verify.pii_scan.locales
        finds: dict[ScrubKind, Callable[[Pack], bool]] = {
            ScrubKind.CREDIT_CARD: lambda pack: bool(pack.cards),
            ScrubKind.NATIONAL_ID: lambda pack: pack.national_id is not None,
        }
        problems: list[str] = []
        for kind in rule.scrub:
            found = finds.get(kind)
            if found is None or any(found(PACKS[locale]) for locale in named):
                continue
            listed = ", ".join(named)
            having = ", ".join(sorted(p for p, pack in PACKS.items() if found(pack)))
            problems.append(
                f"scrub cannot find {kind}: no locale pack in verify.pii_scan.locales"
                f" ({listed}) has a detector for it; list one that has, such as {having}"
            )
        return problems

    # The whole plan

    def formats(self) -> tuple[ImageFormat, ...]:
        wanted = self.options.formats or self.spec.package.formats or self.capabilities.formats
        unsupported = [f for f in wanted if f not in self.capabilities.formats]
        if unsupported:
            supported = ", ".join(self.capabilities.formats)
            self.problems.append(
                f"the {self.catalog.engine} adapter cannot produce "
                f"{', '.join(unsupported)} images; it supports {supported}"
            )
        self.accounts(wanted)
        return tuple(dict.fromkeys(wanted))

    def accounts(self, wanted: tuple[ImageFormat, ...]) -> None:
        """Check ``package.accounts`` against the adapter and the formats."""
        accounts = self.spec.package.accounts
        if not accounts:
            return
        users = [account.user for account in accounts]
        self.problems.extend(
            f"package.accounts names {user!r} more than once"
            for user in dict.fromkeys(users)
            if users.count(user) > 1
        )
        engine = self.catalog.engine
        names = self.capabilities.accounts
        if names is None:
            self.problems.append(
                f"the {engine} adapter cannot give copies accounts (package.accounts)"
            )
            return
        if ImageFormat.PHYSICAL not in wanted:
            self.problems.append(
                "package.accounts applies to physical images, and this build makes none"
            )
        firsts = {account.user: account for account in reversed(accounts)}
        for user in dict.fromkeys(users):
            self.problems.extend(names.problems(engine, user, firsts[user].privileges))

    def strategy(self, graph: Graph, between: tuple[SourceReference, ...]) -> Strategy:
        wanted = self.options.strategy or self.spec.subset.strategy
        acyclic = graph.is_acyclic() and self.capabilities.nested
        if wanted is Strategy.AUTO:
            # No query reads two servers, so references between sources need keys.
            return Strategy.NESTED if acyclic and not between else Strategy.KEYS
        if wanted is Strategy.NESTED and between:
            self.problems.extend(
                f"{reference.edge} joins sources {reference.child_source} and"
                f" {reference.parent_source}, which no one query can read; use the keys strategy"
                for reference in between
            )
        elif wanted is Strategy.NESTED:
            if not self.capabilities.nested:
                self.problems.append(
                    f"the {self.catalog.engine} adapter cannot run the nested strategy"
                )
            else:
                try:
                    nested_conditions(graph)
                except SubsetError as error:
                    self.problems.append(f"{error}; the nested strategy cannot run, use keys")
        return wanted

    def seeds(
        self, rules: dict[TableName, TableRule], excluded: frozenset[TableName]
    ) -> tuple[PlannedSeed, ...]:
        """Give each seeded table its condition; a table's own name wins over a pattern."""
        exact: dict[TableName, tuple[str, str]] = {}
        by_pattern: dict[TableName, list[tuple[str, str]]] = {}
        for text, predicate in self.spec.subset.seeds.items():
            if _is_glob(text):
                for name in self.seed_pattern(text, rules, excluded):
                    by_pattern.setdefault(name, []).append((text, predicate))
            elif (seeded := self.seed_table(text, rules, excluded)) is not None:
                if seeded in exact:
                    self.problems.append(
                        f"seeds {exact[seeded][0]!r} and {text!r} both name {seeded}"
                    )
                exact[seeded] = (text, predicate)
        for name, found in by_pattern.items():
            if name in exact:
                continue
            if len(found) > 1:
                patterns = ", ".join(repr(text) for text, _ in found)
                self.problems.append(
                    f"{name} matches more than one seed pattern ({patterns}); "
                    "give it a seed of its own, or narrow the patterns"
                )
            else:
                exact[name] = found[0]
        seeded_by: dict[str, list[TableName]] = {text: [] for text in self.spec.subset.seeds}
        for name, (text, predicate) in exact.items():
            rules[name] = rules[name].model_copy(update={"seed": predicate})
            seeded_by[text].append(name)
        return tuple(
            PlannedSeed(pattern=text, tables=tuple(sorted(names, key=str)))
            for text, names in seeded_by.items()
        )

    def seed_pattern(
        self, text: str, rules: dict[TableName, TableRule], excluded: frozenset[TableName]
    ) -> tuple[TableName, ...]:
        """The tables a seed glob gives rows to: those it matches that keep rows."""
        matched = tuple(
            name
            for name in self.resolver.glob(text.strip())
            if name not in excluded and rules[name].rows_kept
        )
        if not matched:
            self.problems.append(f"seed pattern {text!r} matches no table that keeps rows")
        return matched

    def seed_table(
        self, text: str, rules: dict[TableName, TableRule], excluded: frozenset[TableName]
    ) -> TableName | None:
        """The table a seed names, if it can take a seed."""
        table = self.attempt(self.resolver.table, text)
        if table is None:
            return None
        if table.name in excluded:
            self.problems.append(f"seed {text!r} names {table.name}, which is excluded")
            return None
        if not rules[table.name].rows_kept:
            self.problems.append(f"seed {text!r} names {table.name}, which is structure-only")
            return None
        return table.name

    def unselected(
        self, rules: dict[TableName, TableRule], edges: list[Edge], kept: tuple[TableName, ...]
    ) -> tuple[TableName, ...]:
        """Kept tables nothing selects rows from, handled as ``subset.unselected`` says."""
        if self.capabilities.complete:
            return ()  # Every table must already be seeded or excluded.
        keeps = frozenset(name for name in kept if rules[name].rows_kept)
        chosen = _reached(rules, edges, keeps)
        missing = tuple(name for name in kept if name in keeps and name not in chosen)
        policy = self.spec.subset.unselected or Unselected.FAIL
        match policy:
            case Unselected.FAIL:
                self.problems.extend(
                    f"no seed or followed reference selects rows of {name}; seed it "
                    "(seed keys take globs), follow a reference to it, make it "
                    "structure_only, exclude it, or set subset.unselected to none or all"
                    for name in missing
                )
            case Unselected.NONE:
                self.warnings.extend(
                    f"no seed or followed reference selects rows of {name}; "
                    "it is copied without rows (subset.unselected: none)"
                    for name in missing
                )
            case Unselected.ALL:
                for name in missing:
                    rules[name] = rules[name].model_copy(update={"every_row": True})
            case _:
                assert_never(policy)
        return missing

    def plan(self) -> Plan:
        excludes = resolve_excludes(self.resolver, self.spec.exclude, self.spec.structure_only)
        excluded = excludes.excluded()
        self.excluded_objects = excludes.objects()
        structure_only = excludes.structure_only_tables()
        self.check_namespaces()
        kept_tables = [t for t in self.catalog.tables if t.name not in excluded]
        kept = tuple(table.name for table in kept_tables)
        # Package planning comes before strict mode, which asks it what a
        # difference from the lock breaks.
        edges = self.edges(kept_tables)
        included = self.included()
        members = self.members(kept, included)
        self.group_roots = self.roots()
        self.check_excluded_objects(excluded)
        self.check_uses(excluded, excludes.requirements())
        packaging = Packaging(
            self.catalog,
            excluded,
            structure_only,
            tuple(edges),
            self.placement(included),
            self.excluded_objects,
        )
        self.closures = {
            name: close(
                packaging,
                GroupInput(
                    name=name,
                    tables=frozenset(members[name]),
                    roots=self.group_roots[name],
                    standalone=group.standalone,
                    allowed=self.required(name) | {name},
                    elsewhere=frozenset(
                        table for other in self.required(name) for table in members[other]
                    ),
                    rows=self.rows_rules(name, edges),
                ),
            )
            for name, group in self.spec.images.items()
        }
        self.check_standalone()
        strict = self.strict_report(excludes)
        if strict is not None and strict.failed():
            failures = tuple(f"strict mode: {f}" for f in strict.findings if f.severity == "fail")
            raise PlanError((*self.problems, *failures), strict)
        for closure in self.closures.values():
            self.problems.extend(closure.problems)
            self.warnings.extend(closure.warnings)
        rules = {
            table.name: TableRule(table=table.name, rows_kept=table.name not in structure_only)
            for table in kept_tables
        }
        rules.update({name: TableRule(table=name, rows_kept=False) for name in excluded})
        seeds = self.seeds(rules, excluded)
        if self.capabilities.complete:
            self.problems.extend(
                f"{rule.table} is neither selected nor excluded"
                for rule in rules.values()
                if rule.seed is None and rule.table not in excluded and rule.rows_kept
            )
        for edge in edges:
            self.check_edge(edge, rules, excluded)
        unselected = self.unselected(rules, edges, kept)
        graph = Graph(rules, tuple(edges))
        groups = self.groups(kept, edges, rules, members)
        key_columns = frozenset(
            [ColumnRef(table=e.child, column=c) for e in edges for c in e.columns]
            + [ColumnRef(table=e.parent, column=c) for e in edges for c in e.parent_columns]
            + [ColumnRef(table=t.name, column=c) for t in kept_tables for c in t.primary_key]
        )
        anonymization = self.anonymization(excluded, key_columns)
        rewrites = tuple(
            ref
            for hook in self.spec.hooks.after_transform
            for text in hook.rewrites
            if (ref := self.attempt(self.resolver.column, text)) is not None
        )
        pii_allow = tuple(
            PiiAllow(column=ref, path=path, kind=kind, patterns=patterns)
            for text, given in self.spec.source_verify.pii_scan.allow.items()
            for column, path in [self.allow_key(text)]
            if (ref := self.attempt(self.resolver.column, column)) is not None
            for kind, patterns in self.allow_kinds(text, given)
        )
        if not self.capabilities.hooks and (
            self.spec.hooks.before_load or self.spec.hooks.after_transform
        ):
            self.problems.append(f"the {self.catalog.engine} adapter does not run hooks")
        omitted = excludes.requirements()
        names = frozenset(r.name for r in omitted)
        self.problems.extend(
            f"{table.name} is made by {table.made_by}, which exclude leaves out, so copies"
            f" have no such table; exclude it too"
            for table in self.catalog.tables
            if table.made_by in names and table.name not in excluded
        )
        formats = self.formats()
        between = self.between_sources(edges)
        strategy = self.strategy(graph, between)
        paths_from = self.paths_from(excluded)
        if self.problems:
            raise PlanError(tuple(self.problems), strict)
        now = self.options.now or dt.datetime.now(tz=dt.UTC)
        as_of = self.spec.subset.as_of or now.replace(microsecond=0)
        return Plan(
            spec=self.spec.name,
            engine=self.catalog.engine,
            as_of=as_of,
            strategy=strategy,
            catalog_fingerprint=self.catalog.fingerprint(),
            excludes=excludes,
            strict=strict,
            tables=tuple(rules[name] for name in (*kept, *sorted(excluded, key=str))),
            edges=tuple(edges),
            groups=groups,
            formats=formats,
            anonymization=anonymization,
            rewrites=rewrites,
            pii_allow=pii_allow,
            locales=self.spec.verify.pii_scan.locales,
            models=tuple(self.models.values()),
            assertions=self.spec.source_verify.assertions,
            catalog=self.catalog.without(excluded, self.excluded_objects).model_copy(
                update={
                    "requirements": tuple(r for r in self.catalog.requirements if r not in omitted)
                }
            ),
            omitted=omitted,
            left_out_views=self.left_out_views(excluded),
            warnings=tuple(self.warnings),
            paths_from=paths_from,
            seeds=seeds,
            unselected=unselected,
            sources=self.sources,
            between_sources=between,
            spec_layers=self.options.layers,
        )

    def between_sources(self, edges: Iterable[Edge]) -> tuple[SourceReference, ...]:
        """References whose child and parent are in different sources."""
        owner = {n: s.name for s in self.sources for n in s.namespaces}
        return tuple(
            SourceReference(
                edge=edge.name,
                child=edge.child,
                child_source=owner[edge.child.outermost],
                parent=edge.parent,
                parent_source=owner[edge.parent.outermost],
            )
            for edge in edges
            if owner.get(edge.child.outermost) != owner.get(edge.parent.outermost)
        )

    def placeholders(self, table: Table, template: str) -> dict[str, ColumnName]:
        names: dict[str, ColumnName] = {}
        for text in _PLACEHOLDER.findall(template):
            column = self.attempt(self.resolver.column_of, table, text)
            if column is not None:
                names[text] = column.name
        if not names:
            self.problems.append("files.paths_from.path names no column, as {column}")
        return names

    def check_match(self, pattern: str) -> None:
        try:
            groups = re.compile(pattern).groups
        except re.error as error:
            self.problems.append(f"files.paths_from.match is not a regular expression: {error}")
            return
        if groups < 1:
            self.problems.append("files.paths_from.match needs a group for the path")

    def paths_from(self, excluded: frozenset[TableName]) -> PlannedPaths | None:
        files = self.spec.files
        if files is None or files.paths_from is None:
            return None
        given = files.paths_from
        if isinstance(given, str):
            # `table.column` is the template `{column}` over that table.
            ref = self.attempt(self.resolver.column, given)
            if ref is None:
                return None
            given = PathsFrom(table=str(ref.table), path=f"{{{ref.column}}}")
        table = self.attempt(self.resolver.table, given.table)
        if table is None:
            return None
        if table.name in excluded:
            self.problems.append(f"files.paths_from names {table.name}, which is excluded")
        names = self.placeholders(table, given.path)
        if given.match is not None:
            self.check_match(given.match)
        template = _PLACEHOLDER.sub(
            lambda found: f"{{{names.get(found[1], found[1])}}}", given.path
        )
        return PlannedPaths(
            table=table.name,
            columns=tuple(dict.fromkeys(names.values())),
            template=template,
            match=given.match,
        )


def _declarer(group: GroupName | None) -> str:
    """Who declares roots: ``the spec`` or ``group 'billing'``."""
    return "the spec" if group is None else f"group {group!r}"


def _generated(ref: ColumnRef, sources: tuple[ColumnName, ...], rule: Rule) -> str:
    """Why ``rule`` cannot apply to a generated column, and which columns to change instead."""
    if not sources:
        return f"{ref} is a generated column; the engine computes it, so it takes no rules"
    named = ", ".join(str(source) for source in sources)
    which = "that column" if len(sources) == 1 else "those columns"
    act, made = ("anonymize", "anonymized") if anonymizes(rule) else ("shorten", "shortened")
    return (
        f"{ref} is a generated column, computed from {named}; {act} {which} instead, "
        f"and the copy computes it from the {made} values"
    )


def _nulled(rule: Rule) -> Rule:
    """``rule``, with ``fixed: null`` as the ``null`` rule it means."""
    if isinstance(rule, FixedRule) and rule.fixed is None:
        return NullRule(null=NullOptions())
    return rule


def unfixable(column: Column, value: FixedValue, limit: Limit | None) -> list[str]:
    """Why ``column`` can't store ``value`` in every row, beyond its kind and type.

    The value's text must fit the column's length and character set, and the
    column must not be in a unique index, since two rows would then share a
    value. A null value, or one :func:`misfit` refuses, has nothing to check.
    """
    if value is None or unstorable(column, value) is not None:
        return []
    text = stored(value, column.kind)
    problems: list[str] = []
    if limit is not None and not limit.fits(text):
        problems.append(f"holds at most {limit}, and the fixed value is {limit.length(text)} long")
    stores = checker(column.charset)
    if stores is not None and not stores(text):
        problems.append(
            f"stores the {column.charset} character set, which can't hold every character"
            " of the fixed value"
        )
    if column.unique:
        problems.append(
            "is in a unique index, so no two rows can share the fixed value; use a faker"
            " with unique, or hash"
        )
    return problems


def unshortenable(column: Column, rule: Rule, set_types: tuple[str, ...]) -> list[str]:
    """Why ``column`` can't take the cut ``rule`` makes, beyond its kind.

    Two values can start the same, so a column in a unique index can't hold
    their cut text, and one of ``set_types`` would lose one of them. The
    rule's own kind is :func:`misfit`'s to check.
    """
    if not shortens(rule):
        return []
    if column.type in set_types:
        return [
            (
                f"is a {column.type}, which holds each value once, and two values cut short can"
                " be the same, so shortening would lose some; remove shorten, or keep fewer of"
                " the table's rows"
            )
        ]
    if not column.unique:
        return []
    return [
        (
            "is in a unique index, and two values cut short can be the same, so it can't be"
            " shortened; remove shorten, or keep fewer of the table's rows"
        )
    ]


def _refused_on_json(column: Column, rule: Rule, *, json_text: bool) -> str | None:
    """Why a JSON column cannot take ``rule``, for the reasons that need saying."""
    if column.kind is not ColumnKind.JSON:
        return None
    if shortens(rule):
        return (
            "is a json column, and a document cut short is not JSON, so shorten cannot"
            " apply; use null on it, or keep fewer of the table's rows"
        )
    if isinstance(rule, PathsRule) and not json_text:
        return (
            "is a json column whose values this adapter's rules do not read as JSON "
            "text, so paths cannot apply; on a document store, give the fields inside "
            "it rules by field path, such as address.city"
        )
    return None


def misfit(column: Column, rule: Rule, *, json_text: bool) -> str | None:
    """Why ``rule`` cannot apply to ``column``, if it cannot."""
    refused = _refused_on_json(column, rule, json_text=json_text)
    if refused is not None:
        return refused
    allowed: frozenset[ColumnKind] | None
    match rule:
        case PathsRule():
            allowed = _TEXT_OR_JSON if json_text else _TEXT
        case FakerRule():
            allowed = _FAKER_KINDS.get(rule.faker, _TEXT)
        case HashRule() | FormatPreservingRule():
            allowed = _TEXT_OR_INTEGER
        case ScrubRule() | ShortenRule():
            allowed = _TEXT
        case NullRule() | FixedRule(fixed=None):
            return None if column.nullable else "cannot be null, so the null rule cannot apply"
        case FixedRule():
            return unstorable(column, rule.fixed)
        case ExpressionRule():
            return None
        case _:
            assert_never(rule)
    if column.kind in allowed:
        return None
    return f"is a {column.kind} column; this rule needs {', '.join(sorted(allowed))}"


_FALLBACKS: dict[OnMissing, EdgeMode] = {
    OnMissing.NULL: EdgeMode.NULL,
    OnMissing.STUB: EdgeMode.STUB,
    OnMissing.DROP: EdgeMode.DROP,
}


_PULLS_PARENTS = frozenset({EdgeMode.FOLLOW, EdgeMode.ALL})
"""Edge modes under which a chosen child row brings in its parent rows."""


def _is_glob(text: str) -> bool:
    """Whether a seed key is a pattern rather than a table name."""
    return any(character in text for character in "*?[")


def _reached(
    rules: Mapping[TableName, TableRule], edges: Iterable[Edge], keeps: frozenset[TableName]
) -> set[TableName]:
    """Tables among ``keeps`` that a seed, ``follow: all`` or a followed edge gives rows."""
    edges = tuple(edges)
    chosen = {name for name in keeps if rules[name].seed is not None or rules[name].every_row}
    chosen |= {e.parent for e in edges if e.mode is EdgeMode.ALL and e.parent in keeps}
    grew = True
    while grew:
        grew = False
        for edge in edges:
            pulled: list[TableName] = []
            if edge.child in chosen and edge.mode in _PULLS_PARENTS:
                pulled.append(edge.parent)
            if edge.down and edge.parent in chosen:
                pulled.append(edge.child)
            for name in pulled:
                if name in keeps and name not in chosen:
                    chosen.add(name)
                    grew = True
    return chosen


def edge_mode(policy: EdgePolicy) -> EdgeMode:
    """How an entry under ``subset.edges`` has its reference honoured."""
    # EdgePolicy holds exactly one of `follow: all` and `on_missing`.
    return EdgeMode.ALL if policy.on_missing is None else _FALLBACKS[policy.on_missing]


def collisions(sources: Sequence[SourceCatalog]) -> list[str]:
    """Each database (outermost namespace) more than one source reads, named.

    One working server holds every source's databases under their own names,
    so none may repeat, even one without tables.
    """
    holders: dict[str, list[SourceName]] = {}
    for source in sources:
        for namespace in source.databases():
            holders.setdefault(namespace, []).append(source.name)
    return [
        f"{namespace} is in sources {' and '.join(names)}; one working server holds every"
        " source, so database names must not repeat across sources"
        for namespace, names in holders.items()
        if len(names) > 1
    ]


def merge(sources: Sequence[SourceCatalog]) -> Catalog:
    """Every source's catalog as one, for planning and the lock.

    Requirements are listed once each. A table only the :func:`collisions`
    already report could repeat; the first source's is kept.
    """
    if not sources:
        message = "a spec needs at least one source"
        raise ValueError(message)
    if len(sources) == 1:
        return sources[0].catalog
    tables: dict[TableName, Table] = {}
    requirements: dict[Requirement, None] = {}
    for source in sources:
        for table in source.catalog.tables:
            tables.setdefault(table.name, table)
        requirements.update(dict.fromkeys(source.catalog.requirements))
    return Catalog(
        engine=sources[0].catalog.engine,
        tables=tuple(tables.values()),
        requirements=tuple(requirements),
    )


def _key(requirement: Requirement) -> tuple[str, str]:
    return (requirement.kind, requirement.name)


def _requirement_problems(sources: Sequence[SourceCatalog]) -> list[str]:
    """Requirements the sources use at different versions.

    One working server provides each requirement once, at one version, or not at all.
    """
    problems: list[str] = []
    users: dict[tuple[str, str], list[tuple[SourceName, Requirement]]] = {}
    for source in sources:
        for requirement in source.catalog.requirements:
            users.setdefault(_key(requirement), []).append((source.name, requirement))
    for (kind, name), found in users.items():
        first_source, first = found[0]
        for other_source, other in found[1:]:
            if other.version != first.version:
                problems.append(
                    f"{kind} {name} is at version {first.version} in source {first_source}"
                    f" and {other.version} in source {other_source}; one working server"
                    " provides one version, so the sources must agree"
                )
    return problems


def _planned_sources(
    spec: Spec, sources: Sequence[SourceCatalog], capabilities: Capabilities
) -> tuple[tuple[PlannedSource, ...], list[str]]:
    """Each source as planned, without the requirements the copies leave out, and problems."""
    problems: list[str] = []
    if len(sources) > 1 and not capabilities.several_sources:
        problems.append(
            f"the {sources[0].catalog.engine} adapter reads one source per spec;"
            f" this spec has {len(sources)}"
        )
        return (), problems
    problems.extend(collisions(sources))
    lines = {
        source.name: version_line(source.server_version, capabilities.version_line)
        for source in sources
    }
    if len(set(lines.values())) > 1:
        listed = ", ".join(f"{s.name} {s.server_version}" for s in sources)
        problems.append(
            f"the sources run different version lines ({listed}); one working server"
            " cannot hold them all, so every source must share a line"
        )
    problems.extend(_requirement_problems(sources))
    resolver = Resolver(merge(sources), case_sensitive=spec.case_sensitive)
    omitted = resolve_excludes(resolver, spec.exclude, ()).requirements()
    planned = tuple(
        PlannedSource(
            name=source.name,
            server_version=source.server_version,
            catalog_fingerprint=source.catalog.fingerprint(),
            namespaces=source.databases(),
            requirements=tuple(r for r in source.catalog.requirements if r not in omitted),
        )
        for source in sources
    )
    return planned, problems


def plan(
    spec: Spec,
    sources: Sequence[SourceCatalog],
    lock: CatalogLock | None,
    capabilities: Capabilities,
    options: PlanOptions | None = None,
) -> Plan:
    """Plan a build; raises :class:`PlanError` listing every problem found.

    ``sources`` are the spec's sources' live catalogs, in the spec's order;
    they are planned as one catalog. A subset from Jailer is translated
    against it first; its excluded tables join the spec's. When a ``scrub``
    rule lists ``person`` or ``address``, the machine's model list is read
    from ``DATADOUBLE_MODELS``.
    """
    planned_sources, problems = _planned_sources(spec, sources, capabilities)
    if not planned_sources:
        raise PlanError(tuple(problems))
    catalog = merge(sources)
    warnings: tuple[str, ...] = ()
    if spec.subset.jailer is not None:
        try:
            translated = jailer.load(
                spec.subset.jailer.model,
                spec.subset.jailer.datamodel,
                catalog,
                case_sensitive=spec.case_sensitive,
            )
        except jailer.JailerError as error:
            raise PlanError((f"the Jailer subset: {error}",)) from None
        subset = translated.subset.model_copy(
            update={"as_of": spec.subset.as_of, "strategy": spec.subset.strategy}
        )
        tables = tuple(dict.fromkeys((*spec.exclude.tables, *translated.exclude)))
        exclude = spec.exclude.model_copy(update={"tables": tables})
        spec = spec.model_copy(update={"subset": subset, "exclude": exclude})
        warnings = tuple(f"Jailer subset: {line}" for line in translated.report)
    planner = _Planner(spec, catalog, lock, capabilities, options or PlanOptions())
    planner.sources = planned_sources
    planner.problems.extend(problems)
    planned = planner.plan()
    return planned.model_copy(update={"warnings": (*warnings, *planned.warnings)})
