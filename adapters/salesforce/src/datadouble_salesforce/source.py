# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The source side: the org's catalog, key reads and the extract.

Each object is a table in one namespace, its fields the columns and ``Id``
its key. The catalog lists the objects that can be queried, read and
replicated, and that the org lets anyone create, leaving out history, feed,
share and change-event objects, custom metadata types, platform events, and
external and big objects; the connection's ``objects`` patterns narrow it
further, and each must keep an object. Fields field-level
security hides from the connecting user are missing from an object's
description, so the catalog finds them and fails unless the connection's
``hidden`` setting accepts their absence. Fields the org derives are left
out: formula and roll-up summary fields, auto-numbers, and compound fields
(names, addresses and locations), whose parts are fields too. Their values
would be computed from production's records and survive anonymization of the
fields they come from. Base64 fields, which the Bulk API cannot export, are
left out too. A reference field that can
point at one object in the catalog is a foreign key to its ``Id``;
polymorphic references (``WhoId``, ``WhatId``, often ``OwnerId``) are not,
and are declared as virtual foreign keys where a subset must follow them.

An org has no snapshots: each read sees the records as they are then, so a
record changed during the extract may be seen before or after the change.
The extract checks that the objects it reads still have the fields the plan
saw, and exports each through the Bulk API as JSON lines. It also names the
record types of the objects it reads, by object, namespace and developer
name, since their Ids mean nothing in another org.
"""

import datetime as dt
import fnmatch
import json
import time
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datadouble import progress
from datadouble.catalog import (
    Catalog,
    Column,
    ColumnKind,
    ForeignKey,
    Requirement,
    RequirementKind,
    Table,
    VersionFrom,
)
from datadouble.engine import (
    EngineError,
    ExtractResult,
    Profile,
    Snapshot,
    TableCount,
    Tooling,
    outermost,
)
from datadouble.names import ColumnName, EngineName, TableName
from datadouble.planner import Plan
from datadouble.subset import AllOf, AnyOf, Condition, KeyTuple, NoRows, Predicate
from datadouble_salesforce.org import (
    ExportError,
    FieldDescription,
    ObjectDescription,
    ObjectSummary,
    Org,
    RefusedError,
)
from datadouble_salesforce.profile import SalesforceProfile
from datadouble_salesforce.soql import BULK_LIMIT, REST_LIMIT, literal, settled, where, wheres

ENGINE = EngineName("salesforce")
ID = ColumnName("Id")
RECORDS = "records"
"""The extract's directory of JSON lines, one file per object."""
_SKIPPED_SUFFIXES = ("History", "Feed", "Share", "ChangeEvent", "__mdt", "__e", "__x", "__b")
# The Bulk API exports none of these. Address and location fields are also
# compound, but are skipped by type even when field-level security hides
# their parts.
_SKIPPED_TYPES = {"address", "location", "base64"}
_KINDS = {
    "boolean": ColumnKind.BOOLEAN,
    "int": ColumnKind.INTEGER,
    "long": ColumnKind.INTEGER,
    "double": ColumnKind.FLOAT,
    "percent": ColumnKind.FLOAT,
    "currency": ColumnKind.DECIMAL,
    "date": ColumnKind.DATE,
    "datetime": ColumnKind.TIMESTAMP,
    "time": ColumnKind.TIME,
}
# Record IDs are kind other: not text the PII scan reads.
_TEXT = {
    "string",
    "textarea",
    "email",
    "phone",
    "url",
    "picklist",
    "multipicklist",
    "combobox",
    "encryptedstring",
}
FIELD_CHUNK = 100
"""The most objects or fields one metadata query names."""
BATCH = 2000
"""The most rows a query of FieldDefinition or EntityDefinition may have: it has no pages."""
_EXPECTED = BATCH // 2
"""The most described fields one FieldDefinition query asks about. The rest of the batch is
room for the fields it defines that the descriptions leave out."""
_SHAPE_CODES = frozenset({"MALFORMED_QUERY", "INVALID_FIELD", "INVALID_QUERY_FILTER_OPERATOR"})
"""The codes with which Salesforce refuses a query for what it says. Others, such as an
expired session or a spent API allowance, are about the request, so no seed is to blame."""
_PACKAGES = (
    "SELECT SubscriberPackage.NamespacePrefix, SubscriberPackage.Name,"
    " SubscriberPackageVersion.MajorVersion, SubscriberPackageVersion.MinorVersion,"
    " SubscriberPackageVersion.PatchVersion FROM InstalledSubscriberPackage"
)


def kind(field_type: str) -> ColumnKind:
    """The column kind of a Salesforce field type."""
    if field_type in _TEXT:
        return ColumnKind.TEXT
    return _KINDS.get(field_type, ColumnKind.OTHER)


def spelled(field: FieldDescription) -> str:
    """A field's type as the catalog spells it: with its length, for text, as ``string(80)``."""
    if kind(field.type) is ColumnKind.TEXT and field.length > 0:
        return f"{field.type}({field.length})"
    return field.type


def matches(name: str, patterns: tuple[str, ...]) -> bool:
    """Whether the connection's ``objects`` patterns choose an object; all, when there are none."""
    return not patterns or any(fnmatch.fnmatchcase(name, p) for p in patterns)


def unfit(summary: ObjectSummary) -> str | None:
    """Why an object's summary alone keeps it out of the catalog, or None."""
    if not (summary.queryable and summary.retrieveable and summary.replicateable):
        return "can't be queried, read and replicated"
    if summary.name.endswith(_SKIPPED_SUFFIXES):
        return (
            "is a history, feed, share or change-event object, a custom metadata type,"
            " a platform event, or an external or big object"
        )
    return None


_NEVER_CREATED = "can never be created, so its records couldn't be loaded into an org"
_EVER_CREATABLE = (
    "SELECT QualifiedApiName, IsEverCreatable FROM EntityDefinition WHERE QualifiedApiName IN ({})"
)


class _Creatable(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    name: str = Field(alias="QualifiedApiName")
    ever: bool = Field(alias="IsEverCreatable")


def ever_creatable(org: Org, names: Iterable[str]) -> frozenset[str]:
    """Which of the objects called ``names`` the org lets anyone create.

    The global describe's ``createable`` answers for the connecting user, so
    a read-only user gets false for every object. ``EntityDefinition``
    answers for the org.
    """
    listed = sorted(names)
    found: set[str] = set()
    for start in range(0, len(listed), FIELD_CHUNK):
        chunk = ", ".join(literal(name) for name in listed[start : start + FIELD_CHUNK])
        for record in org.tooling_query(_EVER_CREATABLE.format(chunk)):
            entity = _Creatable.model_validate(record)
            if entity.ever:
                found.add(entity.name)
    return frozenset(found)


_LISTED = 10
"""The most left-out objects one problem names."""


def chosen(org: Org, patterns: tuple[str, ...]) -> frozenset[str]:
    """The names of the objects in the catalog.

    An object is in it when it can be queried, read and replicated, isn't of
    a kind the catalog skips, can be created by someone, and matches the
    connection's ``objects`` patterns. Fails if a pattern keeps no object.
    """
    matched = [s for s in org.objects() if matches(s.name, patterns)]
    reasons = {s.name: reason for s in matched if (reason := unfit(s)) is not None}
    # An object the user can create can be created; only the others need asking about.
    unsure = [s.name for s in matched if s.name not in reasons and not s.createable]
    creatable = ever_creatable(org, unsure) if unsure else frozenset[str]()
    reasons.update((name, _NEVER_CREATED) for name in unsure if name not in creatable)
    kept = frozenset(s.name for s in matched if s.name not in reasons)
    problems: list[str] = []
    for pattern in patterns:
        hits = sorted(s.name for s in matched if fnmatch.fnmatchcase(s.name, pattern))
        if not hits:
            problems.append(f"{pattern!r} matches no object the connecting user can see")
        elif kept.isdisjoint(hits):
            named = "; ".join(f"{name} {reasons[name]}" for name in hits[:_LISTED])
            more = f"; and {len(hits) - _LISTED} more" if len(hits) > _LISTED else ""
            problems.append(f"{pattern!r} keeps no object: {named}{more}")
    if problems:
        message = (
            "each pattern in sources.<name>.connection.objects must keep an object: "
            + "; ".join(problems)
        )
        raise EngineError(message)
    return kept


def compounds(description: ObjectDescription) -> dict[str, tuple[str, ...]]:
    """Each compound field of an object, and the fields that name it as their compound.

    A field naming itself, as an account's ``Name`` does, is not counted.
    """
    found: dict[str, list[str]] = {}
    for field in description.fields:
        target = field.compound_field_name
        if target is not None and target != field.name:
            found.setdefault(target, []).append(field.name)
    return {target: tuple(parts) for target, parts in found.items()}


MIRRORS: Mapping[str, frozenset[str]] = {
    "Case": frozenset({"ContactEmail", "ContactPhone", "ContactMobile", "ContactFax"}),
}
"""Fields that show another record's values, which the describe doesn't flag.

A case's ``ContactEmail`` holds its contact's ``Email``: it can't be set,
and anonymizing the contact leaves it unchanged. The describe calls it
neither calculated nor compound, so it is named here.
"""


def derived(description: ObjectDescription) -> frozenset[str]:
    """The fields of an object whose values the org derives from other fields or itself.

    Formula and roll-up summary fields are ``calculated``. A compound field,
    such as a contact's ``Name``, carries no flag of its own: its parts name it
    as their ``compoundFieldName``. A compound field that names itself too is
    stored: with Person Accounts on, an account's ``Name`` is the compound of
    ``FirstName`` and ``LastName``, but business accounts set it themselves.
    The describe's ``createable`` would tell them apart only for a user who
    may create records, so it isn't read. Fields that mirror another
    record's, listed in :data:`MIRRORS`, are derived too.
    """
    built = compounds(description)
    mirrors = MIRRORS.get(description.name, frozenset())
    return frozenset(
        field.name
        for field in description.fields
        if field.calculated
        or field.auto_number
        or (field.name in built and field.compound_field_name != field.name)
        or field.name in mirrors
    )


def _table(description: ObjectDescription, names: frozenset[str]) -> Table:
    columns: list[Column] = []
    keys: list[ForeignKey] = []
    skipped = derived(description)
    built = compounds(description)
    for field in description.fields:
        if field.type in _SKIPPED_TYPES or field.name in skipped:
            continue
        # A stored compound field holds its parts' values on the records that build it.
        parts = tuple(ColumnName(part) for part in built.get(field.name, ()))
        columns.append(
            Column(
                name=ColumnName(field.name),
                type=spelled(field),
                kind=kind(field.type),
                nullable=field.nillable and field.name != ID,
                derived_from=parts or None,
            )
        )
        targets = field.reference_to
        if field.type == "reference" and len(targets) == 1 and targets[0] in names:
            keys.append(
                ForeignKey(
                    name=f"{description.name}.{field.name}",
                    columns=(ColumnName(field.name),),
                    target=TableName.of(targets[0]),
                    target_columns=(ID,),
                )
            )
    return Table(
        name=TableName.of(description.name),
        columns=tuple(columns),
        primary_key=(ID,),
        foreign_keys=tuple(keys),
    )


def _version(record: Mapping[str, JsonValue]) -> str:
    version = record.get("SubscriberPackageVersion")
    parts = version if isinstance(version, dict) else {}
    return ".".join(
        str(parts.get(part, 0)) for part in ("MajorVersion", "MinorVersion", "PatchVersion")
    )


def _listed(org: Org) -> tuple[Requirement, ...]:
    """The installed packages the Tooling API lists, by namespace (or name, without one)."""
    found: list[Requirement] = []
    for record in org.tooling_query(_PACKAGES):
        package = record.get("SubscriberPackage")
        details = package if isinstance(package, dict) else {}
        name = details.get("NamespacePrefix") or details.get("Name")
        if isinstance(name, str) and name:
            found.append(
                Requirement(kind=RequirementKind.PACKAGE, name=name, version=_version(record))
            )
    return tuple(found)


_NAMESPACED = 3
"""The parts of a namespaced name: the namespace, the name and the suffix."""


def namespace(name: str) -> str | None:
    """The namespace prefix of an object or field name, such as ``acme`` in ``acme__Score__c``."""
    parts = name.split("__")
    return parts[0] if len(parts) == _NAMESPACED and all(parts) else None


_INVALID_TYPE = "INVALID_TYPE"
"""Salesforce's answer to a query of an object the user can't see."""


def packages(
    org: Org, descriptions: Iterable[ObjectDescription], versions: Mapping[str, str]
) -> tuple[Requirement, ...]:
    """The org's installed packages, by namespace (or name, for those without one).

    A user without View All Data or Download AppExchange Packages can't see
    the list. Then the packages are the namespaces of the objects and fields in
    ``descriptions``, at the versions ``versions`` gives, or at unknown ones.
    When the list can be read, ``versions`` must agree with it.
    """
    try:
        listed = _listed(org)
    except RefusedError as error:
        if _INVALID_TYPE not in error.codes:
            raise
        found = {
            prefix
            for description in descriptions
            for name in (description.name, *(f.name for f in description.fields))
            if (prefix := namespace(name)) is not None
        }
        return tuple(
            Requirement(
                kind=RequirementKind.PACKAGE,
                name=name,
                version=versions.get(name),
                version_from=VersionFrom.SPEC if name in versions else VersionFrom.UNKNOWN,
            )
            for name in sorted(found | versions.keys())
        )
    installed = {r.name: r.version for r in listed}
    problems = [
        f"{name} is not installed"
        if name not in installed
        else f"{name} is at version {installed[name]}, not {version}"
        for name, version in sorted(versions.items())
        if installed.get(name) != version
    ]
    if problems:
        message = (
            "sources.<name>.connection.package_versions disagrees with the org's installed"
            f" packages: {'; '.join(problems)}"
        )
        raise EngineError(message)
    return listed


_DEFINED = (
    "SELECT EntityDefinition.QualifiedApiName, QualifiedApiName FROM FieldDefinition"
    " WHERE EntityDefinition.QualifiedApiName IN ({})"
)
# Not grouped: Salesforce's GROUP BY on FieldPermissions leaves out some fields.
_GRANTED = "SELECT Field FROM FieldPermissions WHERE Field IN ({})"


class _Entity(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    name: str = Field(alias="QualifiedApiName")


class _Defined(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    entity: _Entity = Field(alias="EntityDefinition")
    name: str = Field(alias="QualifiedApiName")


def _field_groups(descriptions: Iterable[ObjectDescription]) -> list[list[str]]:
    """The objects' names, grouped so that each group's fields should fit in one batch."""
    groups: list[list[str]] = []
    size = 0
    for described in sorted(descriptions, key=lambda d: d.name):
        count = len(described.fields)
        if not groups or size + count > _EXPECTED or len(groups[-1]) == FIELD_CHUNK:
            groups.append([])
            size = 0
        groups[-1].append(described.name)
        size += count
    return groups


_TOO_MANY = "EXCEEDED_ID_LIMIT"
"""Salesforce's answer to a query whose rows don't fit in the one batch its object allows."""


def _defined(org: Org, names: list[str]) -> set[str]:
    """The fields defined on the objects called ``names``, as ``Object.Field``.

    ``FieldDefinition`` answers in one batch or refuses. How many fields an
    object defines isn't known before asking, so a refused group is halved.
    """
    listed = ", ".join(literal(name) for name in names)
    try:
        fields = [_Defined.model_validate(r) for r in org.tooling_query(_DEFINED.format(listed))]
    except RefusedError as error:
        if _TOO_MANY not in error.codes or len(names) == 1:
            raise
        middle = len(names) // 2
        return _defined(org, names[:middle]) | _defined(org, names[middle:])
    return {f"{field.entity.name}.{field.name}" for field in fields}


class _Granted(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    field: str = Field(alias="Field")


def hidden_fields(org: Org, descriptions: tuple[ObjectDescription, ...]) -> frozenset[str]:
    """Fields field-level security hides from the connecting user, as ``Object.Field``.

    A hidden field is defined on its object and granted to some profile or
    permission set, but missing from the object's description. Fields that
    are defined but granted to none are internal, or belong to features the
    org does not use, and are never described.
    """
    described = {f"{d.name}.{f.name}" for d in descriptions for f in d.fields}
    defined: set[str] = set()
    granted: set[str] = set()
    for names in _field_groups(descriptions):
        defined |= _defined(org, names)
    # Only the fields the descriptions leave out need asking about.
    candidates = sorted(defined - described)
    for start in range(0, len(candidates), FIELD_CHUNK):
        listed = ", ".join(literal(name) for name in candidates[start : start + FIELD_CHUNK])
        granted.update(_Granted.model_validate(r).field for r in org.query(_GRANTED.format(listed)))
    # Salesforce also answers with same-named fields of other objects.
    return frozenset(granted.intersection(candidates))


def introspect(
    org: Org,
    patterns: tuple[str, ...],
    accepted: frozenset[str],
    versions: Mapping[str, str],
) -> Catalog:
    """The catalog: the chosen objects, their fields and references, and the packages.

    Fails if an ``objects`` pattern keeps no object, or if field-level security
    hides fields that ``accepted`` does not list. ``versions`` gives packages'
    versions, by namespace, for a user who can't list them.
    """
    names = chosen(org, patterns)
    descriptions = tuple(org.describe(name) for name in sorted(names))
    unaccepted = sorted(hidden_fields(org, descriptions) - accepted)
    if unaccepted:
        message = (
            f"field-level security hides {len(unaccepted)} field(s) from the connecting user,"
            f" so copies would lack them: {', '.join(unaccepted)}; grant the user read access"
            " to them, or list them in sources.<name>.connection.hidden"
        )
        raise EngineError(message)
    tables = [_table(description, names) for description in descriptions]
    return Catalog(
        engine=ENGINE, tables=tuple(tables), requirements=packages(org, descriptions, versions)
    )


class StoredColumn(BaseModel):
    """A column in an extract or image: its name, its type as the catalog spells it, and kind."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    name: ColumnName
    type: str
    kind: ColumnKind


class ObjectRecords(BaseModel):
    """One object in an extract or image."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    table: TableName
    columns: tuple[StoredColumn, ...]
    records: int


class RecordType(BaseModel):
    """A record type of an object in an extract or image, by its source org's Id.

    Record type Ids differ between orgs, so a loader maps each record's
    ``RecordTypeId`` to the target org's record type of the same object,
    namespace and developer name.
    """

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    id: str
    object: str
    developer_name: str
    namespace: str | None = None
    """The namespace prefix of the package it comes from; None for the org's own.

    A managed package's record type and the org's own can share a developer name.
    """


class Objects(BaseModel):
    """What an extract or image holds: ``objects.json``."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    api_version: str
    objects: tuple[ObjectRecords, ...]
    record_types: tuple[RecordType, ...] = ()
    """The record types of its objects: configuration, read from the org, not records."""

    def kept(self, tables: Iterable[TableName]) -> "Objects":
        """Only the objects in ``tables``, with their record types."""
        members = set(tables)
        objects = tuple(o for o in self.objects if o.table in members)
        names = {o.table.name for o in objects}
        return self.model_copy(
            update={
                "objects": objects,
                "record_types": tuple(r for r in self.record_types if r.object in names),
            }
        )


_RECORD_TYPES = (
    "SELECT Id, SobjectType, NamespacePrefix, DeveloperName FROM RecordType"
    " WHERE SobjectType IN ({})"
)


def record_types(org: Org, names: Iterable[str]) -> tuple[RecordType, ...]:
    """The record types of the objects called ``names``, by object, namespace and developer name."""
    listed = sorted(names)
    found: list[RecordType] = []
    for start in range(0, len(listed), FIELD_CHUNK):
        chunk = ", ".join(literal(name) for name in listed[start : start + FIELD_CHUNK])
        found.extend(
            RecordType(
                id=str(record.get("Id")),
                object=str(record.get("SobjectType")),
                developer_name=str(record.get("DeveloperName")),
                namespace=prefix
                if isinstance(prefix := record.get("NamespacePrefix"), str)
                else None,
            )
            for record in org.query(_RECORD_TYPES.format(chunk))
        )
    return tuple(sorted(found, key=lambda r: (r.object, r.namespace or "", r.developer_name, r.id)))


def typed(value: str, column: StoredColumn) -> JsonValue:
    """An exported text value as JSON, by the column's kind; empty text is null."""
    if value == "":
        return None
    try:
        match column.kind:
            case ColumnKind.BOOLEAN:
                return {"true": True, "false": False}[value.lower()]
            case ColumnKind.INTEGER:
                return int(value)
            case ColumnKind.FLOAT:
                return float(value)
            case _:
                return value
    except (KeyError, ValueError):
        message = f"an exported value of {column.name} is not a {column.type}"
        raise EngineError(message) from None


def _key(value: JsonValue) -> KeyTuple:
    return (value if isinstance(value, str | int | float | bool) else None,)


def _predicates(condition: Condition) -> Iterator[Predicate]:
    """The seeds and ``when`` clauses in a condition."""
    if isinstance(condition, Predicate):
        yield condition
    elif isinstance(condition, AnyOf | AllOf):
        for part in condition.parts:
            yield from _predicates(part)


class SalesforceSnapshot:
    """Reads of the org; without snapshots, each sees the records as they are then."""

    def __init__(self, source: "SalesforceSource", as_of: dt.datetime) -> None:
        """Read through ``source``."""
        self.source = source
        self.as_of = as_of
        self.opened = time.monotonic()

    def project(
        self, table: TableName, condition: Condition, columns: tuple[ColumnName, ...]
    ) -> Iterable[KeyTuple]:
        """Distinct values of ``columns`` for the chosen records."""
        condition = settled(condition)
        if isinstance(condition, NoRows):
            return set()
        with self._blaming(table, condition):
            return self._projected(table, condition, columns)

    def _projected(
        self, table: TableName, condition: Condition, columns: tuple[ColumnName, ...]
    ) -> set[KeyTuple]:
        found: set[KeyTuple] = set()
        listed = ", ".join(columns)
        for clause in wheres(condition, self.as_of, REST_LIMIT):
            soql = f"SELECT {listed} FROM {table.name}" + (f" WHERE {clause}" if clause else "")
            for record in self.source.org.query(soql):
                values = {key.lower(): value for key, value in record.items()}
                found.add(
                    tuple(part for column in columns for part in _key(values.get(column.lower())))
                )
        return found

    @contextmanager
    def _blaming(self, table: TableName, condition: Condition) -> Generator[None]:
        """Say which of the spec's settings a refused query of ``table`` is about, if one is.

        Salesforce says only that the whole query is wrong, and its message
        can quote values. So each seed and ``when`` in ``condition`` is tried
        alone, and the error names the settings of those it refuses. The Bulk
        API accepts some queries and then fails the job, without a code.
        """
        try:
            yield
        except (RefusedError, ExportError):
            refused = [
                f"{predicate.setting or 'a condition'} ({', '.join(codes)})"
                for predicate in dict.fromkeys(_predicates(condition))
                if (codes := self._refusal(table, predicate))
            ]
            if not refused:
                raise
            message = (
                f"{table.name}: Salesforce refuses {' and '.join(refused)};"
                " it must be a SOQL condition on the object's fields"
            )
            raise EngineError(message) from None

    def _refusal(self, table: TableName, predicate: Predicate) -> tuple[str, ...]:
        """The codes Salesforce refuses ``predicate`` alone with for what it says.

        None when it accepts it, or refuses it for another reason, such as an expired session.
        """
        soql = f"SELECT Id FROM {table.name} WHERE {where(predicate, self.as_of)} LIMIT 1"
        try:
            for _ in self.source.org.query(soql):
                pass
        except RefusedError as error:
            return tuple(code for code in error.codes if code in _SHAPE_CODES)
        return ()

    def extract(
        self,
        plan: Plan,
        selections: Mapping[TableName, Condition],
        directory: Path,
        tooling: Tooling,  # noqa: ARG002 - extract reads through the API, without tools
    ) -> ExtractResult:
        """Export the chosen records of each object as JSON lines."""
        org = self.source.org
        (directory / RECORDS).mkdir(parents=True, exist_ok=True)
        written: list[ObjectRecords] = []
        for table in progress.each("extracting object", plan.extracted()):
            planned = plan.catalog.table(table)
            current = _table(org.describe(table.name), frozenset())
            if planned is None or current.columns != planned.columns:
                message = (
                    f"{table.name}'s fields changed between planning and the extract;"
                    " plan again (start a new generation)"
                )
                raise EngineError(message)
            columns = tuple(
                StoredColumn(name=c.name, type=c.type, kind=c.kind) for c in planned.columns
            )
            count = self._export(table, columns, selections[table], directory)
            written.append(ObjectRecords(table=table, columns=columns, records=count))
        objects = Objects(
            api_version=self.source.api_version,
            objects=tuple(written),
            record_types=record_types(org, (o.table.name for o in written)),
        )
        (directory / "objects.json").write_text(objects.model_dump_json(indent=2), "utf-8")
        return ExtractResult(
            server_version=self.source.api_version,
            snapshot="",
            snapshot_seconds=round(time.monotonic() - self.opened, 3),
            counts=tuple(TableCount(table=o.table, rows=o.records) for o in written),
        )

    def _export(
        self,
        table: TableName,
        columns: tuple[StoredColumn, ...],
        condition: Condition,
        directory: Path,
    ) -> int:
        listed = ", ".join(c.name for c in columns)
        condition = settled(condition)
        clauses = [] if isinstance(condition, NoRows) else wheres(condition, self.as_of, BULK_LIMIT)
        # Split conditions can choose a record more than once.
        seen: set[str] = set()
        count = 0
        path = directory / RECORDS / f"{table.name}.jsonl"
        with path.open("w", encoding="utf-8") as out, self._blaming(table, condition):
            for clause in clauses:
                soql = f"SELECT {listed} FROM {table.name}" + (f" WHERE {clause}" if clause else "")
                for row in self.source.org.export(soql):
                    record = {c.name: typed(row.get(c.name, ""), c) for c in columns}
                    if len(clauses) > 1:
                        if str(record[ID]) in seen:
                            continue
                        seen.add(str(record[ID]))
                    out.write(json.dumps(record, separators=(",", ":")) + "\n")
                    count += 1
        return count


class SalesforceSource:
    """An open connection to an org."""

    def __init__(
        self,
        org: Org,
        api_version: str,
        patterns: tuple[str, ...],
        hidden: frozenset[str] = frozenset(),
        package_versions: Mapping[str, str] | None = None,
    ) -> None:
        """Read ``org`` through API ``api_version``; ``patterns`` choose the objects.

        ``hidden`` lists the fields, as ``Object.Field``, that field-level
        security may hide without failing the catalog. ``package_versions``
        gives installed packages' versions, by namespace, for a user who can't
        list them.
        """
        self.org = org
        self.api_version = api_version
        self.patterns = patterns
        self.hidden = hidden
        self.package_versions: Mapping[str, str] = package_versions or {}

    def server_version(self) -> str:
        """The API version the adapter uses, once the org is known to offer it."""
        offered = self.org.versions()
        if self.api_version not in offered:
            latest = max(offered, key=lambda v: tuple(map(int, v.split("."))), default="none")
            message = (
                f"the org does not offer API version {self.api_version}; its latest is {latest}"
            )
            raise EngineError(message)
        return self.api_version

    def namespaces(self) -> tuple[str, ...]:
        """The outermost namespaces of the catalog's tables."""
        return outermost(self.catalog())

    def catalog(self) -> Catalog:
        """Introspect the org."""
        return introspect(self.org, self.patterns, self.hidden, self.package_versions)

    @contextmanager
    def profile(self, timeout: int) -> Generator[Profile]:
        """Profile for a survey: read-only queries, each limited to ``timeout`` seconds."""
        yield SalesforceProfile(self.org.limited(timeout), self.catalog())

    @contextmanager
    def snapshot(self, as_of: dt.datetime) -> Generator[Snapshot]:
        """Reads of the org; it has no snapshots, so each sees the records as they are then."""
        yield SalesforceSnapshot(self, as_of)
