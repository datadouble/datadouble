# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A fake org: a SQLite file, served over the REST APIs the adapter uses.

A spec reaches it with ``connection: {fake: /path/to/org.sqlite}``, so tests,
demonstrations and the conformance suite run the whole adapter, its HTTP
client included, without an org. :class:`FakeOrg` builds the file: objects and
their fields, records, installed packages, and the connecting user, an
administrator or a read-only user (:class:`FakeUser`). :class:`FakeTransport` answers
``httpx`` requests from it, as Salesforce would: the API versions, the object
list, describes, REST and Tooling queries with paging, and Bulk API 2.0 query
jobs, whose status reads ``InProgress`` once before ``JobComplete``.

Queries go through :func:`datadouble_salesforce.soql.translate`, so the fake
answers the SOQL that module translates. Each request opens the file afresh,
so records another connection adds are seen at once: like an org, the fake
has no snapshots.
"""

import csv
import datetime as dt
import io
import json
import re
import sqlite3
import uuid
from collections.abc import Generator, Iterable, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import JsonValue

from datadouble_salesforce.soql import (
    NoFieldError,
    SoqlError,
    Translated,
    Value,
    datetime_literal,
    translate,
)

VERSIONS = ("60.0", "61.0", "62.0", "63.0", "64.0")
_PAGE = 2000
_BOOLEAN = {"boolean"}
_INTEGER = {"int", "long"}
_NUMBER = {"double", "currency", "percent"}
_LENGTHS = {
    "string": 255,
    "textarea": 32_000,
    "email": 80,
    "phone": 40,
    "url": 255,
    "picklist": 255,
    "multipicklist": 4099,
    "combobox": 255,
    "encryptedstring": 175,
}
"""What a text field holds unless its field says otherwise, in UTF-16 code units."""
_PREFIXES = {
    "Account": "001",
    "Contact": "003",
    "Opportunity": "006",
    "User": "005",
    "Case": "500",
    "RecordType": "012",
}
_VERSION_PATH = re.compile(r"^/services/data/v(?P<version>\d+\.\d+)(?P<rest>/.*)$")
_FIELD_DEFINITIONS = re.compile(r"^SELECT .* FROM FieldDefinition WHERE ", re.IGNORECASE)
_FIELD_PERMISSIONS = re.compile(r"^SELECT .* FROM FieldPermissions WHERE ", re.IGNORECASE)
_ENTITY_DEFINITIONS = re.compile(r"^SELECT .* FROM EntityDefinition WHERE ", re.IGNORECASE)
_QUOTED = re.compile(r"'([^']*)'")
_COUNT = re.compile(r"^SELECT COUNT\(\) FROM ", re.IGNORECASE)
_COUNT_DISTINCT = re.compile(r"^SELECT COUNT_DISTINCT\((\w+)\) FROM ", re.IGNORECASE)


class FakeUser(StrEnum):
    """Who the fake's requests come from.

    Salesforce's describes answer for the user who asks: ``createable`` says
    whether that user may create an object's records or set a field.
    """

    ADMIN = "admin"
    """May create every object and set every field that can be."""
    READ_ONLY = "read-only"
    """May read every object, create or set nothing, and not list the installed packages."""


@dataclass(frozen=True, slots=True)
class FakeField:
    """A field of a fake object, with its Salesforce type."""

    name: str
    type: str = "string"
    nillable: bool = True
    reference_to: tuple[str, ...] = ()
    hidden: bool = False
    """Hidden by field-level security: defined and granted, but not described or queryable."""
    internal: bool = False
    """Defined but granted to no one, like a field of a feature the org does not use."""
    calculated: bool = False
    """A formula or roll-up summary field."""
    auto_number: bool = False
    """Numbered by the org when a record is created."""
    compound_field_name: str | None = None
    """The compound field this field is part of."""
    label: str | None = None
    """Its label; the describe gives its name when there is none."""
    help: str | None = None
    """Its help text."""
    picklist: tuple[str, ...] = ()
    """The values a picklist allows."""
    restricted: bool = True
    """Whether a picklist takes only its values; an unrestricted one takes any text."""
    createable: bool = True
    """Whether a record's value can be set when it is created, by a user who may set it."""
    length: int | None = None
    """The most a text field holds, in UTF-16 code units; its type's usual length when None."""

    def holds(self) -> int:
        """The length its describe gives: 0 for a field that isn't text."""
        return _LENGTHS.get(self.type, 0) if self.length is None else self.length


@dataclass(frozen=True, slots=True)
class _Object:
    name: str
    prefix: str
    custom: bool
    queryable: bool
    createable: bool
    """Whether anyone may create its records: Salesforce's ``IsEverCreatable``."""
    fields: tuple[FakeField, ...]


def _affinity(field_type: str) -> str:
    if field_type in _BOOLEAN | _INTEGER:
        return "INTEGER"
    return "REAL" if field_type in _NUMBER else "TEXT"


class FakeOrg:
    """A fake org's file: create it, then add objects, records and packages."""

    def __init__(self, path: Path) -> None:
        """Open the fake at ``path``, creating its tables if they are not there."""
        self.path = path
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS _objects (
                    name TEXT PRIMARY KEY COLLATE NOCASE, prefix TEXT, custom INTEGER,
                    queryable INTEGER, createable INTEGER);
                CREATE TABLE IF NOT EXISTS _fields (
                    object TEXT COLLATE NOCASE, name TEXT, type TEXT, nillable INTEGER,
                    reference_to TEXT, position INTEGER, hidden INTEGER, internal INTEGER,
                    calculated INTEGER, auto_number INTEGER, compound_field_name TEXT,
                    label TEXT, help TEXT, picklist TEXT, createable INTEGER, restricted INTEGER,
                    length INTEGER);
                CREATE TABLE IF NOT EXISTS _packages (namespace TEXT, name TEXT, version TEXT);
                CREATE TABLE IF NOT EXISTS _user (user TEXT);
                """
            )

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            yield connection

    def add_object(
        self,
        name: str,
        fields: Iterable[FakeField] = (),
        *,
        custom: bool = False,
        queryable: bool = True,
        createable: bool = True,
    ) -> None:
        """Add an object, with an ``Id`` field before ``fields``.

        ``createable`` says whether anyone may create its records. Every
        object can be replicated, as most are in an org.
        """
        with self._connect() as connection:
            count = connection.execute("SELECT COUNT(*) FROM _objects").fetchone()[0]
            prefix = _PREFIXES.get(name, f"a{count:02d}")
            connection.execute(
                "INSERT INTO _objects VALUES (?, ?, ?, ?, ?)",
                (name, prefix, custom, queryable, createable),
            )
            connection.execute(f'CREATE TABLE "{name}" ("Id" TEXT PRIMARY KEY)')
        for added in (FakeField("Id", "id", nillable=False), *fields):
            self.add_field(name, added)

    def add_field(self, object_name: str, added: FakeField) -> None:
        """Add a field to an object."""
        with self._connect() as connection:
            position = connection.execute(
                "SELECT COUNT(*) FROM _fields WHERE object = ?", (object_name,)
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO _fields VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    object_name,
                    added.name,
                    added.type,
                    added.nillable,
                    ",".join(added.reference_to),
                    position,
                    added.hidden,
                    added.internal,
                    added.calculated,
                    added.auto_number,
                    added.compound_field_name,
                    added.label,
                    added.help,
                    json.dumps(added.picklist),
                    added.createable,
                    added.restricted,
                    added.length,
                ),
            )
            if added.name != "Id":
                affinity = _affinity(added.type)
                connection.execute(f'ALTER TABLE "{object_name}" ADD "{added.name}" {affinity}')

    def insert(self, object_name: str, record: Mapping[str, Value | dt.datetime]) -> str:
        """Insert a record, and return its Id, which is made up unless ``record`` has one.

        ValueError if a text value is longer than its field, as Salesforce
        refuses such a record.
        """
        found = self.object(object_name)
        values = {key: _stored(value) for key, value in record.items()}
        for described in found.fields:
            value = values.get(described.name)
            if isinstance(value, str) and 0 < described.holds() < _units(value):
                message = f"STRING_TOO_LONG: {found.name}.{described.name}"
                raise ValueError(message)
        with self._connect() as connection:
            if "Id" not in values:
                number = connection.execute(f'SELECT COUNT(*) FROM "{found.name}"').fetchone()[0]
                values = {"Id": f"{found.prefix}{number + 1:012d}AAA", **values}
            columns = ", ".join(f'"{key}"' for key in values)
            marks = ", ".join("?" for _ in values)
            connection.execute(
                f'INSERT INTO "{found.name}" ({columns}) VALUES ({marks})', tuple(values.values())
            )
        return str(values["Id"])

    def add_package(self, namespace: str, name: str, version: str) -> None:
        """Record an installed package."""
        with self._connect() as connection:
            connection.execute("INSERT INTO _packages VALUES (?, ?, ?)", (namespace, name, version))

    def connect_as(self, user: FakeUser) -> None:
        """Answer later requests as Salesforce would answer ``user``."""
        with self._connect() as connection:
            connection.execute("DELETE FROM _user")
            connection.execute("INSERT INTO _user VALUES (?)", (user.value,))

    def user(self) -> FakeUser:
        """Who requests come from: an administrator, unless :meth:`connect_as` said otherwise."""
        with self._connect() as connection:
            found = connection.execute("SELECT user FROM _user").fetchone()
        return FakeUser.ADMIN if found is None else FakeUser(str(found[0]))

    def objects(self) -> list[_Object]:
        """Every object, with its fields."""
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM _objects ORDER BY name").fetchall()
            fields = connection.execute(
                "SELECT object, name, type, nillable, reference_to, hidden, internal,"
                " calculated, auto_number, compound_field_name, label, help, picklist, createable,"
                " restricted, length"
                " FROM _fields ORDER BY position"
            ).fetchall()
        by_object: dict[str, list[FakeField]] = {}
        for (
            object_name,
            name,
            field_type,
            nillable,
            reference_to,
            hidden,
            internal,
            calculated,
            auto_number,
            compound,
            label,
            help_text,
            picklist,
            createable,
            restricted,
            length,
        ) in fields:
            by_object.setdefault(str(object_name).lower(), []).append(
                FakeField(
                    str(name),
                    str(field_type),
                    bool(nillable),
                    tuple(str(reference_to).split(",")) if reference_to else (),
                    hidden=bool(hidden),
                    internal=bool(internal),
                    calculated=bool(calculated),
                    auto_number=bool(auto_number),
                    compound_field_name=None if compound is None else str(compound),
                    label=None if label is None else str(label),
                    help=None if help_text is None else str(help_text),
                    picklist=tuple(json.loads(str(picklist))),
                    createable=bool(createable),
                    restricted=bool(restricted),
                    length=length,
                )
            )
        return [
            _Object(
                name=str(name),
                prefix=str(prefix),
                custom=bool(custom),
                queryable=bool(queryable),
                createable=bool(createable),
                fields=tuple(by_object.get(str(name).lower(), [])),
            )
            for name, prefix, custom, queryable, createable in rows
        ]

    def object(self, name: str) -> _Object:
        """The object called ``name``, ignoring case; KeyError if there is none."""
        found = next((o for o in self.objects() if o.name.lower() == name.lower()), None)
        if found is None:
            raise KeyError(name)
        return found

    def run(self, query: str) -> tuple[tuple[str, ...], list[dict[str, JsonValue]]]:
        """The fields a SOQL query selects, and the records it returns, typed as JSON."""
        objects = {o.name.lower(): o for o in self.objects()}

        def fields(name: str) -> Mapping[str, str] | None:
            found = objects.get(name.lower())
            return (
                None
                if found is None
                else {f.name.lower(): f.name for f in found.fields if _described(f)}
            )

        translated: Translated = translate(query, fields)
        queried = objects[translated.object.lower()]
        types = {f.name: f.type for f in queried.fields}
        with self._connect() as connection:
            rows = connection.execute(translated.sql, translated.parameters).fetchall()
        return translated.fields, [
            {
                name: _json(value, types[name])
                for name, value in zip(translated.fields, row, strict=True)
            }
            for row in rows
        ]

    def count_distinct(self, query: str) -> int:
        """The number a ``SELECT COUNT_DISTINCT(field) FROM ...`` query returns."""
        found = _COUNT_DISTINCT.match(query)
        if found is None:
            message = "not a COUNT_DISTINCT() query"
            raise SoqlError(message)
        _, rows = self.run(_COUNT_DISTINCT.sub(f"SELECT {found[1]} FROM ", query, count=1))
        return len({str(row[found[1]]) for row in rows if row.get(found[1]) is not None})

    def count(self, query: str) -> int:
        """The number a ``SELECT COUNT() FROM ...`` query returns."""
        _, rows = self.run(_COUNT.sub("SELECT Id FROM ", query, count=1))
        return len(rows)

    def packages(self) -> list[tuple[str, str, str]]:
        """The installed packages: namespace, name and version."""
        with self._connect() as connection:
            return [
                (str(a), str(b), str(c))
                for a, b, c in connection.execute("SELECT * FROM _packages ORDER BY namespace")
            ]


def _described(found: FakeField) -> bool:
    """Whether a field is in its object's description and can be queried."""
    return not (found.hidden or found.internal)


def _units(text: str) -> int:
    """How long Salesforce counts ``text``: its UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def _stored(value: Value | dt.datetime) -> Value:
    return datetime_literal(value) if isinstance(value, dt.datetime) else value


def _json(value: object, field_type: str) -> JsonValue:
    if value is None:
        return None
    if field_type in _BOOLEAN:
        return bool(value)
    if field_type in _INTEGER:
        return int(str(value))
    if field_type in _NUMBER:
        return float(str(value))
    return str(value)


def _text(value: JsonValue) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _failure(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json=[{"errorCode": code, "message": code}])


def _batch(rows: list[dict[str, JsonValue]]) -> httpx.Response:
    """Definitions, which Salesforce gives in one batch or refuses: they have no pages."""
    if len(rows) > _PAGE:
        return _failure(400, "EXCEEDED_ID_LIMIT")
    records: list[JsonValue] = [{"attributes": {"type": "record"}, **row} for row in rows]
    return httpx.Response(200, json={"totalSize": len(rows), "done": True, "records": records})


@dataclass
class _Job:
    rows: list[dict[str, JsonValue]]
    fields: tuple[str, ...]
    polls: int = 0
    ends: str = "JobComplete"


@dataclass
class FakeTransport(httpx.BaseTransport):
    """Answers the adapter's requests from a :class:`FakeOrg`."""

    org: FakeOrg
    page: int = _PAGE
    _cursors: dict[str, list[dict[str, JsonValue]]] = field(
        default_factory=dict[str, list[dict[str, JsonValue]]]
    )
    _jobs: dict[str, _Job] = field(default_factory=dict[str, _Job])

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        if not request.headers.get("Authorization", "").startswith("Bearer "):
            return _failure(401, "INVALID_SESSION_ID")
        path = urlsplit(str(request.url)).path
        if path == "/services/data/":
            return httpx.Response(
                200, json=[{"version": v, "url": f"/services/data/v{v}"} for v in VERSIONS]
            )
        matched = _VERSION_PATH.match(path)
        if matched is None:
            return _failure(404, "NOT_FOUND")
        try:
            return self._answer(request, matched["version"], matched["rest"])
        except SoqlError as error:
            named = isinstance(error, NoFieldError)
            return _failure(400, "INVALID_FIELD" if named else "MALFORMED_QUERY")
        except KeyError:
            return _failure(404, "NOT_FOUND")

    def _answer(self, request: httpx.Request, version: str, rest: str) -> httpx.Response:
        query = {key: values[0] for key, values in parse_qs(request.url.query.decode()).items()}
        answer: JsonValue = None
        match request.method, rest.strip("/").split("/"):
            case "GET", ["sobjects"]:
                answer = {"sobjects": self._summaries()}
            case "GET", ["sobjects", name, "describe"]:
                answer = self._describe(name)
            case "GET", ["limits", "recordCount"]:
                answer = {"sObjects": self._counts(query["sObjects"].split(","))}
            case "GET", ["query"]:
                answer = self._rest_query(version, query["q"])
            case "GET", ["query", cursor]:
                key, offset = cursor.rsplit("-", 1)
                answer = self._page(version, key, self._cursors[key], int(offset))
            case "GET", ["tooling", "query"]:
                return self._tooling(query["q"])
            case "POST", ["jobs", "query"]:
                return self._export(str(json.loads(request.content)["query"]))
            case "GET", ["jobs", "query", job]:
                found = self._jobs[job]
                found.polls += 1
                answer = {"id": job, "state": "InProgress" if found.polls == 1 else found.ends}
            case "GET", ["jobs", "query", job, "results"]:
                return self._results(self._jobs[job], query)
            case _:
                raise KeyError(rest)
        return httpx.Response(200, json=answer)

    def _export(self, soql: str) -> httpx.Response:
        """A new Bulk API query job.

        A query that can't be parsed is refused at once. One that names a
        field the object doesn't have is accepted, and its job fails.
        """
        job = str(uuid.uuid4())
        try:
            fields, rows = self.org.run(soql)
        except NoFieldError:
            self._jobs[job] = _Job([], (), ends="Failed")
        except SoqlError:
            return _failure(400, "INVALIDJOB")
        else:
            self._jobs[job] = _Job(rows, fields)
        return httpx.Response(200, json={"id": job, "state": "UploadComplete"})

    def _rest_query(self, version: str, soql: str) -> JsonValue:
        """The first page of a REST query's records, or a ``COUNT()`` query's number."""
        if _COUNT.match(soql):
            return {"totalSize": self.org.count(soql), "done": True, "records": []}
        if _COUNT_DISTINCT.match(soql):
            aggregate: dict[str, JsonValue] = {
                "attributes": {"type": "AggregateResult"},
                "expr0": self.org.count_distinct(soql),
            }
            return {"totalSize": 1, "done": True, "records": [aggregate]}
        return self._page(version, str(uuid.uuid4()), self._query(soql), 0)

    def _query(self, soql: str) -> list[dict[str, JsonValue]]:
        if _FIELD_PERMISSIONS.match(soql):
            return self._granted(soql)
        _, rows = self.org.run(soql)
        return rows

    def _tooling(self, soql: str) -> httpx.Response:
        if _FIELD_DEFINITIONS.match(soql):
            return _batch(self._defined(soql))
        if _ENTITY_DEFINITIONS.match(soql):
            entities: list[dict[str, JsonValue]] = [
                {"QualifiedApiName": o.name, "IsEverCreatable": o.createable}
                for o in self._named(soql)
            ]
            return _batch(entities)
        # Only View All Data or Download AppExchange Packages shows the installed packages.
        if (
            "installedsubscriberpackage" not in soql.lower()
            or self.org.user() is not FakeUser.ADMIN
        ):
            return _failure(400, "INVALID_TYPE")
        return httpx.Response(200, json=self._packages())

    def _counts(self, names: list[str]) -> list[JsonValue]:
        """Each named object's record count."""
        found: list[JsonValue] = []
        for name in names:
            listed = self.org.object(name)
            found.append(
                {"name": listed.name, "count": self.org.count(f"SELECT COUNT() FROM {name}")}
            )
        return found

    def _summaries(self) -> list[JsonValue]:
        admin = self.org.user() is FakeUser.ADMIN
        return [
            {
                "name": o.name,
                "custom": o.custom,
                "queryable": o.queryable,
                "retrieveable": o.queryable,
                "createable": o.createable and admin,
                "replicateable": True,
                "keyPrefix": o.prefix,
            }
            for o in self.org.objects()
        ]

    def _describe(self, name: str) -> JsonValue:
        found = self.org.object(name)
        admin = self.org.user() is FakeUser.ADMIN
        return {
            "name": found.name,
            "fields": [
                {
                    "name": f.name,
                    "type": f.type,
                    "length": f.holds(),
                    "nillable": f.nillable,
                    "referenceTo": list(f.reference_to),
                    "calculated": f.calculated,
                    "autoNumber": f.auto_number,
                    "compoundFieldName": f.compound_field_name,
                    "label": f.label or f.name,
                    "inlineHelpText": f.help,
                    "picklistValues": [{"value": v, "active": True} for v in f.picklist],
                    "restrictedPicklist": f.restricted and f.type in {"picklist", "multipicklist"},
                    "filterable": f.type != "textarea",
                    "createable": f.createable and admin,
                }
                for f in found.fields
                if _described(f)
            ],
        }

    def _named(self, query: str) -> list[_Object]:
        """The objects a field query's ``IN`` list names."""
        names = {name.lower() for name in _QUOTED.findall(query)}
        return [o for o in self.org.objects() if o.name.lower() in names]

    def _defined(self, query: str) -> list[dict[str, JsonValue]]:
        return [
            {"EntityDefinition": {"QualifiedApiName": o.name}, "QualifiedApiName": f.name}
            for o in self._named(query)
            for f in o.fields
        ]

    def _granted(self, query: str) -> list[dict[str, JsonValue]]:
        """A row per granted field with a name the query names, on any object.

        Salesforce matches on the field's name, answering for same-named
        fields of other objects too.
        """
        named = {name.rsplit(".", 1)[-1].lower() for name in _QUOTED.findall(query)}
        return [
            {"Field": f"{o.name}.{f.name}"}
            for o in self.org.objects()
            for f in o.fields
            if f.name.lower() in named
            and not f.internal
            and f.name != "Id"
            and (f.nillable or f.hidden)
        ]

    def _page(
        self, version: str, key: str, rows: list[dict[str, JsonValue]], offset: int
    ) -> JsonValue:
        end = offset + self.page
        done = end >= len(rows)
        body: dict[str, JsonValue] = {
            "totalSize": len(rows),
            "done": done,
            "records": [{"attributes": {"type": "record"}, **row} for row in rows[offset:end]],
        }
        if not done:
            self._cursors[key] = rows
            body["nextRecordsUrl"] = f"/services/data/v{version}/query/{key}-{end}"
        return body

    def _packages(self) -> JsonValue:
        records: list[JsonValue] = []
        for namespace, name, version in self.org.packages():
            major, minor, patch = [*version.split("."), "0", "0"][:3]
            records.append(
                {
                    "SubscriberPackage": {"NamespacePrefix": namespace or None, "Name": name},
                    "SubscriberPackageVersion": {
                        "MajorVersion": int(major),
                        "MinorVersion": int(minor),
                        "PatchVersion": int(patch),
                    },
                }
            )
        return {"totalSize": len(records), "done": True, "records": records}

    def _results(self, job: _Job, query: Mapping[str, str]) -> httpx.Response:
        start = int(query.get("locator") or 0)
        end = start + min(int(query.get("maxRecords", self.page)), self.page)
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(job.fields)
        for row in job.rows[start:end]:
            writer.writerow([_text(row[name]) for name in job.fields])
        locator = str(end) if end < len(job.rows) else "null"
        return httpx.Response(
            200,
            text=out.getvalue(),
            headers={"Content-Type": "text/csv", "Sforce-Locator": locator},
        )


_INDUSTRIES = ("Technology", "Retail", "Energy")
_STAGES = ("Prospecting", "Negotiation", "Closed Won")
_FIRST = ("Ada", "Grace", "Alan", "Edsger", "Barbara", "Donald", "Frances", "Ken")
_LAST = ("Lovelace", "Hopper", "Turing", "Dijkstra", "Liskov", "Knuth", "Allen", "Thompson")


def sample_org(path: Path) -> FakeOrg:
    """A small fake org with made-up records, for tests and demonstrations.

    Accounts (some with parent accounts), their contacts, opportunities and
    cases; a custom field whose label, not its name, says it holds a name;
    fields the org derives (a contact's compound ``Name`` and formula
    ``Greeting__c``, a case's auto-numbered ``CaseNumber``, and its
    ``ContactEmail``, which mirrors its contact's), which the
    catalog leaves out; tasks whose references are
    polymorphic; leads; record types of accounts and leads, one of them the
    managed package's, with the same developer name as the org's; history and
    non-queryable objects the catalog leaves out; and a managed package,
    ``dd_ratings``, whose object rates accounts. Phone numbers are in the
    fictional 555-01xx range and email addresses at example.com.
    """
    org = FakeOrg(path)
    created = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)
    org.add_object(
        "Account",
        (
            FakeField("Name", nillable=False, compound_field_name="Name"),
            FakeField("Industry", "picklist", picklist=_INDUSTRIES),
            FakeField("Phone", "phone"),
            FakeField("Website", "url"),
            FakeField("AnnualRevenue", "currency"),
            FakeField("NumberOfEmployees", "int"),
            FakeField("BillingAddress", "address"),
            FakeField("BillingCity"),
            FakeField("CompareName", internal=True),
            FakeField("ParentId", "reference", reference_to=("Account",)),
            FakeField("RecordTypeId", "reference", reference_to=("RecordType",)),
            FakeField("CreatedDate", "datetime", nillable=False),
        ),
    )
    # Configuration, not records: queryable and replicated, but never created
    # through the data APIs, so the catalog leaves it out.
    org.add_object(
        "RecordType",
        (
            FakeField("SobjectType", nillable=False),
            FakeField("NamespacePrefix"),
            FakeField("DeveloperName", nillable=False),
        ),
        createable=False,
    )
    record_types = {
        name: org.insert("RecordType", {"SobjectType": "Account", "DeveloperName": name})
        for name in ("Customer", "Partner")
    }
    org.insert("RecordType", {"SobjectType": "Lead", "DeveloperName": "Inbound"})
    # The managed package's own, which shares a developer name with the org's.
    org.insert(
        "RecordType",
        {"SobjectType": "Account", "NamespacePrefix": "dd_ratings", "DeveloperName": "Partner"},
    )
    org.add_object(
        "Contact",
        (
            FakeField("AccountId", "reference", reference_to=("Account",)),
            FakeField("FirstName", compound_field_name="Name"),
            FakeField("LastName", nillable=False, compound_field_name="Name"),
            FakeField("Name", nillable=False, createable=False),
            FakeField("Greeting__c", calculated=True),
            FakeField(
                "Partner__c",
                label="Spouse Name",
                help="Who to invite with the contact to events.",
            ),
            FakeField("Email", "email"),
            FakeField("Phone", "phone"),
            FakeField("Birthdate", "date"),
            FakeField("HasOptedOutOfEmail", "boolean", nillable=False),
            FakeField("CreatedDate", "datetime", nillable=False),
        ),
    )
    org.add_object(
        "Opportunity",
        (
            FakeField("AccountId", "reference", reference_to=("Account",)),
            FakeField("Name", nillable=False),
            FakeField("StageName", "picklist", nillable=False),
            FakeField("Amount", "currency"),
            FakeField("Probability", "percent"),
            FakeField("CloseDate", "date", nillable=False),
        ),
    )
    org.add_object(
        "Case",
        (
            FakeField("AccountId", "reference", reference_to=("Account",)),
            FakeField("ContactId", "reference", reference_to=("Contact",)),
            FakeField("CaseNumber", nillable=False, auto_number=True),
            FakeField("ContactEmail", "email", createable=False),
            FakeField("Subject"),
            FakeField("Status", "picklist"),
            FakeField("Description", "textarea"),
        ),
    )
    org.add_object(
        "Task",
        (
            FakeField("WhoId", "reference", reference_to=("Contact", "Lead")),
            FakeField("WhatId", "reference", reference_to=("Account", "Opportunity")),
            FakeField("Subject"),
        ),
    )
    org.add_object(
        "Lead",
        (
            FakeField("FirstName"),
            FakeField("LastName", nillable=False),
            FakeField("Email", "email"),
            FakeField("Company", nillable=False),
        ),
    )
    org.add_object(
        "dd_ratings__Rating__c",
        (
            FakeField("dd_ratings__Account__c", "reference", reference_to=("Account",)),
            FakeField("dd_ratings__Score__c", "double"),
        ),
        custom=True,
    )
    org.add_object("AccountHistory", (FakeField("AccountId", "reference"),), createable=False)
    org.add_object("AppMenuItem", (FakeField("Name"),), queryable=False)
    org.add_package("dd_ratings", "Datadouble Ratings", "1.4.0")
    accounts: list[str] = []
    for number in range(30):
        accounts.append(
            org.insert(
                "Account",
                {
                    "Name": f"Account {number:02d}",
                    "Industry": _INDUSTRIES[number % 3],
                    "Phone": f"212-555-01{number % 100:02d}",
                    "Website": f"https://account{number:02d}.example.com",
                    "AnnualRevenue": 10_000.5 * number,
                    "NumberOfEmployees": 10 * number,
                    "BillingCity": "Springfield",
                    "ParentId": accounts[number // 4 - 1] if number and number % 4 == 0 else None,
                    "RecordTypeId": record_types["Partner" if number % 5 == 0 else "Customer"],
                    "CreatedDate": created + dt.timedelta(days=number),
                },
            )
        )
    contacts: list[str] = []
    emails: list[str] = []
    for number in range(60):
        first, last = _FIRST[number % 8], _LAST[(number // 8) % 8]
        emails.append(f"{first}.{last}{number}@example.com".lower())
        contacts.append(
            org.insert(
                "Contact",
                {
                    "AccountId": accounts[number % 30] if number % 10 else None,
                    "FirstName": first,
                    "LastName": last,
                    "Name": f"{first} {last}",
                    "Greeting__c": f"Dear {first}",
                    "Partner__c": f"{_FIRST[(number + 3) % 8]} {last}" if number % 2 else None,
                    "Email": emails[-1],
                    "Phone": f"312-555-01{number % 100:02d}",
                    "Birthdate": f"19{60 + number % 30}-0{1 + number % 9}-1{number % 10}",
                    "HasOptedOutOfEmail": number % 3 == 0,
                    "CreatedDate": created + dt.timedelta(hours=number),
                },
            )
        )
    opportunities = [
        org.insert(
            "Opportunity",
            {
                "AccountId": accounts[(number * 7) % 30],
                "Name": f"Deal {number:02d}",
                "StageName": _STAGES[number % 3],
                "Amount": 1500.25 * (number + 1),
                "Probability": 10.0 * (number % 10),
                "CloseDate": f"2025-0{1 + number % 9}-15",
            },
        )
        for number in range(40)
    ]
    for number in range(25):
        org.insert(
            "Case",
            {
                "AccountId": accounts[(number * 3) % 30],
                "ContactId": contacts[number * 2],
                "CaseNumber": f"{number + 1:08d}",
                "ContactEmail": emails[number * 2],
                "Subject": f"Question {number:02d}",
                "Status": "New" if number % 2 else "Closed",
                "Description": "The customer asked about an invoice.",
            },
        )
    leads = [
        org.insert(
            "Lead",
            {
                "FirstName": _FIRST[n % 8],
                "LastName": _LAST[n % 8],
                "Email": f"lead{n}@example.com",
                "Company": f"Prospect {n:02d}",
            },
        )
        for n in range(10)
    ]
    for number in range(20):
        org.insert(
            "Task",
            {
                "WhoId": contacts[number] if number % 2 else leads[number % 10],
                "WhatId": opportunities[number] if number % 3 else accounts[number],
                "Subject": f"Call {number:02d}",
            },
        )
    for number in range(15):
        org.insert(
            "dd_ratings__Rating__c",
            {"dd_ratings__Account__c": accounts[number * 2], "dd_ratings__Score__c": number / 3},
        )
    return org


def add_person_accounts(org: FakeOrg) -> list[str]:
    """Turn Person Accounts on in a sample org, and add two person accounts; their Ids.

    As in an org with Person Accounts on, an account's ``FirstName``,
    ``LastName`` and ``Salutation`` name ``Name`` as their compound field.
    ``Name`` names itself too, and is stored, since business accounts set it
    themselves; a person account's ``Name`` holds the person's name.
    """
    for added in (
        FakeField("Salutation", "picklist", compound_field_name="Name"),
        FakeField("FirstName", compound_field_name="Name"),
        FakeField("LastName", compound_field_name="Name"),
    ):
        org.add_field("Account", added)
    created = dt.datetime(2024, 3, 1, tzinfo=dt.UTC)
    return [
        org.insert(
            "Account",
            {
                "Name": f"{first} {last}",
                "Salutation": "Dr.",
                "FirstName": first,
                "LastName": last,
                "Industry": "Retail",
                "CreatedDate": created + dt.timedelta(days=number),
            },
        )
        for number, (first, last) in enumerate((("Grace", "Hopper"), ("Alan", "Turing")))
    ]
