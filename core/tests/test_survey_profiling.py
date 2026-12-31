# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import datetime as dt
import json
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

import pytest
from pydantic import JsonValue

from datadouble import api
from datadouble.catalog import Catalog, Column, ColumnKind, Table
from datadouble.engine import (
    ColumnNotes,
    Described,
    Profile,
    ProfileTimeoutError,
    Profiling,
    Sample,
    SampleMethod,
    SampleRow,
    SourceSession,
    TableStats,
    Typed,
    utc,
)
from datadouble.names import ColumnName, TableName
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    FixedRule,
    FormatPreservingOptions,
    FormatPreservingRule,
    HashOptions,
    HashRule,
    ImageFormat,
    NullOptions,
    NullRule,
    PathsRule,
    Rule,
    ScrubKind,
    ScrubRule,
    load_spec,
)
from datadouble.survey import profiling
from datadouble.survey.profiling import (
    Bundle,
    Hint,
    Options,
    ProfilingError,
    Severity,
    Signal,
    Treatment,
    ValueClass,
)
from fake_engine import FakeEngine, FakeServer, FakeSession
from fakes import FakeSource, catalog, table

TEXT = ColumnKind.TEXT
STAMP = ColumnKind.TIMESTAMP
NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)


def name(text: str) -> TableName:
    return TableName.of("crm", text)


def ago(days: int) -> str:
    return (NOW - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S+00")


def crm() -> Catalog:
    """A small CRM: contacts with personal data, accounts, clutter and an excluded table."""
    return catalog(
        table(
            "contacts",
            [
                "id",
                "email",
                "first_name",
                "phone",
                "created_at",
                "profile",
                "account_id",
                "notes",
                "ssn",
            ],
            nullable=["phone", "profile", "notes", "ssn"],
            kinds={
                "email": TEXT,
                "first_name": TEXT,
                "phone": TEXT,
                "created_at": STAMP,
                "profile": ColumnKind.JSON,
                "notes": TEXT,
                "ssn": TEXT,
            },
            namespace="crm",
        ),
        table(
            "accounts",
            ["id", "name", "updated_at", "api_token", "owner_id"],
            nullable=["api_token"],
            kinds={"name": TEXT, "updated_at": STAMP, "api_token": TEXT},
            namespace="crm",
        ),
        table(
            "owners",
            ["id", "email_ref", "birth_year"],
            kinds={"email_ref": ColumnKind.UUID},
            namespace="crm",
        ),
        table(
            "activities",
            ["id", "contact_id", "kind", "happened"],
            kinds={"kind": TEXT, "happened": ColumnKind.DATE},
            references=[("activities_fk", ("id",), "contacts", ("id",))],
            namespace="crm",
        ),
        table("contacts_backup_20240101", ["id", "email"], kinds={"email": TEXT}, namespace="crm"),
        table("orders_20231231", ["id"], namespace="crm"),
        table("test_runs", ["id"], namespace="crm"),
        table("latest", ["id"], namespace="crm"),
        table(
            "countries",
            ["code", "name"],
            key=("code",),
            kinds={"code": TEXT, "name": TEXT},
            namespace="crm",
        ),
        table("audit_log", ["id", "email"], kinds={"email": TEXT}, namespace="crm"),
        table("sessions", ["id", "token"], kinds={"token": TEXT}, namespace="crm"),
        table("blobs", ["data"], key=(), kinds={"data": ColumnKind.BINARY}, namespace="crm"),
        table(
            "tickets",
            ["id", "contactId", "card", "client_ip", "opened", "category_id", "owner_id"],
            nullable=["card", "client_ip"],
            kinds={"card": TEXT, "client_ip": TEXT, "opened": STAMP, "owner_id": TEXT},
            namespace="crm",
        ),
        table("categories", ["id"], namespace="crm"),
        generated(
            table(
                "notes",
                [
                    "id",
                    "body",
                    "memo",
                    "email",
                    "email_lower",
                    "full_name",
                    "owner_email",
                    "contact_email",
                ],
                nullable=["body", "memo"],
                kinds={
                    "body": TEXT,
                    "memo": TEXT,
                    "email": TEXT,
                    "email_lower": TEXT,
                    "full_name": TEXT,
                    "owner_email": TEXT,
                    "contact_email": TEXT,
                },
                namespace="crm",
            ),
            email_lower=("email",),
            full_name=("body", "memo"),
            owner_email=(),
            contact_email=("id",),
        ),
        table("subscribers", ["email"], key=("email",), kinds={"email": TEXT}, namespace="crm"),
        table(
            "plans",
            ["id", "meta", "plan_id"],
            kinds={"meta": ColumnKind.JSON},
            namespace="crm",
        ),
    )


def generated(found: Table, **sources: tuple[str, ...]) -> Table:
    """``found`` with the named columns generated from the given ones."""
    columns = tuple(
        c.model_copy(update={"generated_from": tuple(ColumnName(s) for s in sources[c.name])})
        if c.name in sources
        else c
        for c in found.columns
    )
    return found.model_copy(update={"columns": columns})


def contact_rows() -> list[SampleRow]:
    profile = json.dumps(
        {
            "contact": {"email": "pat@corp.net", "phones": ["+1 212-484-2290"]},
            "prefs": {"alice@corp.net": True, "12345": 1, "2024-01-01": None},
            "deep": {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": 1}}}}}}}},
            "list": [[[[[[[[1]]]]]]]],
            "site": "https://shop.example/a",
            "since": "2024-05-01",
            "count": "42",
            "tag": "vip",
            "bio": "x" * 400,
            "k" * 41: 1,
            "f": 1.5,
        }
    )
    return [
        ("1", "pat@corp.net", "Pat", "212-484-2290", ago(3), profile, "7", None, "123-45-6789"),
        ("2", "sam@corp.net", "Sam", None, ago(20), profile, "8", "call me", None),
        ("3", "kim@corp.net", "Kim", None, ago(100), "[1, 2]", "9", None, None),
        ("4", "lee@corp.net", "Lee", None, ago(400), "7", "99", None, None),
    ]


@dataclass
class Script:
    """What the fake profile answers, and what it was asked."""

    stats: tuple[TableStats, ...]
    samples: dict[TableName, list[SampleRow]]
    counts: dict[TableName, int | None] = field(default_factory=dict[TableName, int | None])
    """Rows since any cutoff, per table; None times out."""
    newest: dict[TableName, dt.datetime | None] = field(
        default_factory=dict[TableName, dt.datetime | None]
    )
    matched: dict[tuple[TableName, TableName], tuple[int, int] | str | None] = field(
        default_factory=dict[tuple[TableName, TableName], tuple[int, int] | str | None]
    )
    """Answers per child and parent; ``"slow"`` times out."""
    slow: frozenset[TableName] = frozenset()
    """Tables whose sample times out; a slow table's newest row does too."""
    asked: list[str] = field(default_factory=list[str])
    methods: dict[TableName, SampleMethod] = field(default_factory=dict[TableName, SampleMethod])
    """How each table's sample was chosen; whole by default, so nothing is topped up."""
    present: dict[tuple[TableName, ColumnName], list[str] | None] = field(
        default_factory=dict[tuple[TableName, ColumnName], list[str] | None]
    )
    """A sparse column's top-up; None times out."""
    parents: dict[TableName, int | None] = field(default_factory=dict[TableName, int | None])
    """Distinct references since any cutoff, per child table; None times out."""
    notes: dict[TableName, dict[ColumnName, ColumnNotes] | None] = field(
        default_factory=dict[TableName, dict[ColumnName, ColumnNotes] | None]
    )
    """Column notes per table; None times out."""


def slow(what: str) -> NoReturn:
    message = f"{what} ran past the limit"
    raise ProfileTimeoutError(message)


@dataclass
class ScriptedProfile:
    script: Script

    def stats(self) -> tuple[TableStats, ...]:
        return self.script.stats

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        self.script.asked.append(f"sample {table} {rows} {estimate}")
        if table in self.script.slow:
            slow(f"sampling {table}")
        found = [row[: len(columns)] for row in self.script.samples.get(table, [])][:rows]
        return Sample(found, self.script.methods.get(table, SampleMethod.WHOLE))

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        self.script.asked.append(f"present {table}.{column} {rows} {estimate}")
        found = self.script.present.get((table, column), [])
        if found is None:
            slow(f"sampling {table}.{column}")
        return found[:rows]

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        counted = self.script.counts.get(table)
        if counted is None:
            slow("counting")
        return (counted,) * len(cutoffs)

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        self.script.asked.append(f"parents {table}.{reference} by {column}")
        counted = self.script.parents.get(table)
        if counted is None:
            slow("counting parents")
        return (counted,) * len(cutoffs)

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        if table in self.script.slow:
            slow("newest")
        return self.script.newest.get(table)

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        named = f"{column.column} {column.value}" if isinstance(column, Typed) else column
        self.script.asked.append(f"match {child}.{named} {parent}")
        answer = self.script.matched.get((child, parent), (0, 0))
        if answer == "slow":
            slow("matching")
        assert not isinstance(answer, str)
        return answer

    def since(self, column: ColumnName, days: int) -> str:
        return f"{column} >= :as_of - {days}d"

    def equals(self, typed: Typed) -> str:
        return f"{typed.type} = '{typed.value}'"


@dataclass
class DescribedProfile(ScriptedProfile):
    """A profile of an engine that records column notes."""

    def notes(self, table: TableName) -> Mapping[ColumnName, ColumnNotes]:
        found = self.script.notes.get(table, {})
        if found is None:
            slow(f"reading the labels of {table}")
        return found


@dataclass
class ProfilingSession(FakeSession):
    script: Script | None = None

    @contextmanager
    def profile(self, timeout: int) -> Generator[Profile]:
        assert self.script is not None
        self.script.asked.append(f"timeout {timeout}")
        # Only a script with notes is of an engine that records them.
        yield (DescribedProfile if self.script.notes else ScriptedProfile)(self.script)
        self.script.asked.append("profiling ended")


@dataclass
class ProfilingEngine(FakeEngine):
    script: Script | None = None

    @contextmanager
    def connect(self, connection: Mapping[str, JsonValue]) -> Generator[SourceSession]:
        server = connection.get("server")
        yield ProfilingSession(
            self, self.servers[server] if isinstance(server, str) else None, self.script
        )


def stats(**rows: int | None) -> tuple[TableStats, ...]:
    indexed = {"contacts": ("created_at", "email"), "tickets": ("opened",)}
    written = {"countries": NOW - dt.timedelta(days=900)}
    return tuple(
        TableStats(
            table=name(table_name),
            rows=count,
            bytes=None if count is None else count * 100,
            written=written.get(table_name),
            indexed=tuple(ColumnName(c) for c in indexed.get(table_name, ())),
        )
        for table_name, count in rows.items()
    )


def script() -> Script:
    return Script(
        stats=stats(
            contacts=1000,
            accounts=50,
            activities=500,
            countries=200,
            contacts_backup_20240101=10,
            audit_log=10,
            tickets=None,
        ),
        samples={
            name("contacts"): contact_rows(),
            name("accounts"): [
                ("1", "Acme", ago(2), "s3cret", "1"),
                ("2", "Initech", ago(800), None, "2"),
            ],
            name("activities"): [("1", "1", "call", ago(1)[:10]), ("2", "2", "mail", "junk")],
            name("countries"): [("US", "United States")],
            name("plans"): [("1", '{"tier": "gold"}', "1")],
            name("notes"): [
                (
                    "1",
                    "Call back on 212-484-2290 or write to pat@corp.net about the order",
                    "Card on file is 4111 1111 1111 1111, ask before charging it again",
                    "pat@corp.net",
                    "pat@corp.net",
                    "x",
                    "y",
                    "z",
                ),
            ],
            name("tickets"): [
                ("1", "1", "4111 1111 1111 1111", "203.0.113.9", ago(5), "1", "o1"),
                ("2", "2", None, "192.0.2.4", ago(9), None, "o2"),
            ],
        },
        counts={name("contacts"): 400},
        newest={name("contacts"): NOW},
        matched={
            (name("accounts"), name("owners")): (50, 50),
            (name("tickets"), name("contacts")): (10, 4),
            (name("activities"), name("contacts")): None,
        },
        slow=frozenset({name("tickets")}),
    )


SPEC = """\
name: crm
sources:
  app:
    engine: fake
exclude:
  tables:
    - audit_log
structure_only:
  - sessions
anonymize:
  contacts:
    email:
      faker: email
    nowhere:
      null: {}
  missing_table:
    x:
      null: {}
"""


@pytest.fixture
def engine() -> ProfilingEngine:
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    return ProfilingEngine(
        catalog=crm(), source=FakeSource(rows={}), script=script(), capabilities_=capabilities
    )


@pytest.fixture
def registry(engine: ProfilingEngine) -> Registry:
    return Registry(engines={"fake": lambda: engine}, stores={})


@pytest.fixture
def spec_file(tmp_path: Path) -> Path:
    path = tmp_path / "crm.yml"
    path.write_text(SPEC, encoding="utf-8")
    return path


def run(
    spec_file: Path,
    registry: Registry,
    *,
    windows: tuple[int, ...] = profiling.DEFAULT_WINDOWS,
) -> profiling.Profiled:
    chosen = Options(work=spec_file.parent / "state", windows=windows)
    return profiling.profile(load_spec(spec_file), registry, chosen)


def by_table(bundle: Bundle) -> dict[str, profiling.TableProfile]:
    return {t.table.removeprefix("crm."): t for t in bundle.tables}


def test_profile_level_reads_only_copied_tables(spec_file: Path, registry: Registry) -> None:
    found = run(spec_file, registry)
    bundle = found.bundle
    tables = by_table(bundle)

    assert tables["audit_log"].treatment is Treatment.EXCLUDED
    assert tables["sessions"].treatment is Treatment.STRUCTURE_ONLY
    assert tables["audit_log"].sampled == tables["sessions"].sampled == 0
    assert tables["contacts"].sampled == 4


def test_tables_in_an_excluded_namespace_are_not_read(tmp_path: Path, registry: Registry) -> None:
    path = tmp_path / "crm.yml"
    path.write_text(
        "name: crm\nsources:\n  app:\n    engine: fake\nexclude:\n  namespaces:\n    - crm\n",
        encoding="utf-8",
    )
    bundle = run(path, registry).bundle
    assert {t.treatment for t in bundle.tables} == {Treatment.EXCLUDED}
    assert {t.sampled for t in bundle.tables} == {0}


def test_time_windows_from_an_index(spec_file: Path, registry: Registry) -> None:
    found = run(spec_file, registry)
    bundle = found.bundle
    tables = by_table(bundle)

    contacts = tables["contacts"]
    assert contacts.time is not None
    assert contacts.time.column == "created_at"
    assert contacts.time.indexed
    assert contacts.time.newest == NOW.replace(hour=0, minute=0, second=0)
    assert [(w.days, w.rows, w.estimated) for w in contacts.time.windows] == [
        (None, 1000, False),
        (7, 400, False),
        (30, 400, False),
        (90, 400, False),
        (365, 400, False),
    ]


def test_columns_hold_counts_and_shapes(spec_file: Path, registry: Registry) -> None:
    found = run(spec_file, registry)
    bundle = found.bundle
    tables = by_table(bundle)

    contacts = tables["contacts"]
    columns: dict[str, profiling.ColumnProfile] = {c.column: c for c in contacts.columns}
    assert columns["email"].covered
    assert columns["email"].signals == {Signal.EMAIL: 4}
    assert columns["phone"].signals == {Signal.PHONE: 1}
    assert columns["first_name"].hints == (Hint.FIRST_NAME,)
    assert columns["ssn"].signals == {Signal.US_SSN: 1}
    assert "notes" not in columns
    hidden = {p.path for p in columns["profile"].json_paths}
    assert "$.contact.email" not in hidden
    assert "$.*.*" in hidden
    assert any(ValueClass.EMAIL in p.classes for p in columns["profile"].json_paths)


def test_common_json_keys_are_named() -> None:
    document = contact_rows()[0][5]
    assert document is not None
    paths = {p.path: p for p in profiling.json_paths([document] * 10)}
    assert paths["$.contact.email"].classes == {ValueClass.EMAIL: 10}
    assert paths["$.contact.phones[*]"].classes == {ValueClass.PHONE: 10}
    assert "$.prefs.<email>" in paths
    assert paths["$.prefs.*"].classes == {ValueClass.NUMBER: 10, ValueClass.NULL: 10}
    assert paths["$.deep.a.b.c.d.e.f.g"].classes == {ValueClass.SHORT_TEXT: 10}
    assert paths["$.list[*][*][*][*][*][*][*]"].seen == 10
    assert paths["$.site"].classes == {ValueClass.URL: 10}
    assert paths["$.since"].classes == {ValueClass.DATE: 10}
    assert paths["$.count"].classes == {ValueClass.NUMBER: 10}
    assert paths["$.tag"].classes == {ValueClass.SHORT_TEXT: 10}
    assert paths["$.bio"].classes == {ValueClass.LONG_TEXT: 10}
    assert paths["$.*"].classes == {ValueClass.NUMBER: 10}
    assert paths["$.f"].classes == {ValueClass.NUMBER: 10}


def test_time_windows_without_an_index(spec_file: Path, registry: Registry) -> None:
    found = run(spec_file, registry)
    bundle = found.bundle
    tables = by_table(bundle)

    accounts = tables["accounts"]
    assert accounts.time is not None
    assert not accounts.time.indexed
    assert [(w.days, w.rows, w.estimated) for w in accounts.time.windows][1:] == [
        (7, 25, True),
        (30, 25, True),
        (90, 25, True),
        (365, 25, True),
    ]
    activities = tables["activities"]
    assert activities.time is not None
    assert activities.time.windows[1] == profiling.WindowCount(days=7, rows=500, estimated=True)

    countries = tables["countries"]
    assert countries.time is None
    assert countries.stale
    assert not tables["accounts"].stale

    tickets = tables["tickets"]
    assert tickets.rows is None
    assert tickets.sampled == 0
    assert tickets.time is not None
    assert [w.rows for w in tickets.time.windows] == [None] * 5
    assert tables["owners"].bytes is None
    assert tables["blobs"].columns == ()
    assert tables["blobs"].sampled == 0


def test_gaps(spec_file: Path, registry: Registry) -> None:
    bundle = run(spec_file, registry).bundle

    gaps: dict[tuple[str, str], profiling.Gap] = {
        (g.table.removeprefix("crm."), g.column): g for g in bundle.gaps
    }
    assert gaps["contacts", "phone"].severity is Severity.HIGH
    assert gaps["contacts", "phone"].recommendation == "add a faker `phone_number` rule"
    assert (
        gaps["contacts", "phone"].found == "phone in 1 of 1 sampled values; its name suggests phone"
    )
    assert gaps["contacts", "first_name"].severity is Severity.REVIEW
    assert gaps["contacts", "ssn"].recommendation == "add a faker `national_id` rule"
    assert gaps["contacts", "profile"].recommendation.startswith("give the JSON paths")
    assert "JSON values classed as email, phone" in gaps["contacts", "profile"].found
    assert gaps["accounts", "api_token"].recommendation == "add a hash rule"
    assert gaps["accounts", "name"].recommendation == "add a faker `name` rule"
    assert ("owners", "birth_year") not in gaps
    assert gaps["owners", "email_ref"].recommendation == (
        "write an expression rule for it, or exclude the table"
    )
    assert gaps["countries", "name"].severity is Severity.REVIEW
    assert ("contacts", "email") not in gaps
    assert ("plans", "meta") not in gaps
    assert gaps["subscribers", "email"].recommendation.startswith("a key column takes no rule")
    assert ("audit_log", "email") not in gaps


def test_labels_hint_at_what_columns_hold(
    spec_file: Path, registry: Registry, engine: ProfilingEngine
) -> None:
    scripted = engine.script
    assert scripted is not None
    scripted.notes[name("contacts")] = {
        ColumnName("notes"): ColumnNotes(label="Home Phone"),
        ColumnName("email"): ColumnNotes(label="Spouse Name"),
        # Chosen from a list, as a picklist's values are: neither its name nor its
        # label says what it holds.
        ColumnName("first_name"): ColumnNotes(label="Phone", values=("a", "b"), listed=True),
    }
    scripted.notes[name("accounts")] = None
    bundle = run(spec_file, registry).bundle
    columns = {c.column: c for c in by_table(bundle)["contacts"].columns}
    # A label speaks only for a column whose name suggests nothing.
    assert columns[ColumnName("notes")].hints == (Hint.PHONE,)
    assert columns[ColumnName("email")].hints == (Hint.EMAIL,)
    # Its values carry no signal either, so it isn't listed at all.
    assert ColumnName("first_name") not in columns
    assert "reading the labels of crm.accounts skipped: reading the labels" in "\n".join(
        bundle.skipped
    )


def test_references_suggestions_and_sizes(
    spec_file: Path, registry: Registry, engine: ProfilingEngine
) -> None:
    bundle = run(spec_file, registry).bundle

    assert [(r.child, r.column, r.parent, r.checked, r.matched) for r in bundle.references] == [
        ("crm.accounts", "owner_id", "crm.owners", 50, 50),
        ("crm.tickets", "contactId", "crm.contacts", 10, 4),
    ]
    assert any("crm.tickets" in item for item in bundle.skipped)

    suggestions = bundle.suggestions
    assert suggestions.exclude == ("*backup*", "orders_*", "crm.test_runs")
    assert suggestions.virtual_fks == ("crm.accounts.owner_id -> crm.owners",)
    assert suggestions.anonymize["crm.contacts"] == {
        "phone": FakerRule(faker=FakerKind.PHONE_NUMBER),
        "first_name": FakerRule(faker=FakerKind.FIRST_NAME),
        "ssn": FakerRule(faker=FakerKind.NATIONAL_ID),
    }
    assert suggestions.anonymize["crm.accounts"] == {
        "name": FakerRule(faker=FakerKind.NAME),
        "api_token": HashRule(hash=HashOptions()),
    }

    sizes = {s.days: s for s in bundle.sizes}
    assert sizes[None].seeds == {"*": "TRUE"}
    assert sizes[7].seeds == {
        "*": "TRUE",
        "crm.contacts": "created_at >= :as_of - 7d",
        "crm.accounts": "updated_at >= :as_of - 7d",
        "crm.activities": "happened >= :as_of - 7d",
    }
    assert sizes[None].rows == 1000 + 50 + 500 + 200 + 10
    assert sizes[7].rows == 400 + 25 + 500 + 200 + 10
    assert sizes[7].bytes == sizes[7].rows * 100

    assert engine.script is not None
    assert "timeout 30" in engine.script.asked
    assert f"sample {name('contacts')} 1000 1000" in engine.script.asked


def test_profiles_hold_no_values(spec_file: Path, registry: Registry) -> None:
    found = run(spec_file, registry)
    text = found.bundle.model_dump_json()
    for value in ("pat@corp.net", "212-484-2290", "123-45-6789", "4111", "Acme", "s3cret"):
        assert value not in text
    contacts = by_table(found.bundle)["contacts"]
    shapes = {str(s.column): s for s in contacts.shapes}
    assert shapes["email"].shape.signals == {Signal.EMAIL: 4}
    assert shapes["notes"].shape.nulls == 3
    assert any(ValueClass.EMAIL in path.classes for path in shapes["profile"].paths.values())
    assert by_table(found.bundle)["audit_log"].shapes == ()
    assert found.catalog.table(name("contacts")) is not None


def test_unsupported_engines_fail_cleanly(spec_file: Path) -> None:
    plain = FakeEngine(catalog=crm(), source=FakeSource(rows={}))
    registry = Registry(engines={"fake": lambda: plain}, stores={})
    with pytest.raises(ProfilingError, match="not supported for fake sources"):
        run(spec_file, registry)


def test_outside_the_boundary(
    spec_file: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATADOUBLE_BOUNDARY")
    response = api.handle(
        api.SurveyRequest(
            command=api.Command.SURVEY,
            spec=spec_file,
            state=spec_file.parent / "state",
            pipeline="crm",
            specs=spec_file.parent / "specs",
        ),
        registry,
    )
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.OUTSIDE_BOUNDARY


def test_sources_sharing_a_database(tmp_path: Path, engine: ProfilingEngine) -> None:
    engine.servers["other"] = FakeServer(crm(), FakeSource(rows={}))
    path = tmp_path / "two.yml"
    path.write_text(
        SPEC.replace(
            "    engine: fake\n",
            "    engine: fake\n  other:\n    engine: fake\n    connection:\n      server: other\n",
        ),
        encoding="utf-8",
    )
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    with pytest.raises(ProfilingError, match="crm is in sources app and other"):
        run(path, registry)


def test_several_sources(tmp_path: Path, engine: ProfilingEngine) -> None:
    other = catalog(table("leads", ["id", "email"], kinds={"email": TEXT}, namespace="sales"))
    engine.servers["other"] = FakeServer(other, FakeSource(rows={}))
    path = tmp_path / "two.yml"
    path.write_text(
        SPEC.replace(
            "    engine: fake\n",
            "    engine: fake\n  other:\n    engine: fake\n    connection:\n      server: other\n",
        ),
        encoding="utf-8",
    )
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    bundle = run(path, registry).bundle
    leads = next(t for t in bundle.tables if t.table == "sales.leads")
    assert leads.source == "other"
    assert leads.rows is None


def test_timeouts_fall_back_to_estimates(
    spec_file: Path, registry: Registry, engine: ProfilingEngine
) -> None:
    assert engine.script is not None
    engine.script.counts = {}
    engine.script.matched[name("accounts"), name("owners")] = "slow"
    bundle = run(spec_file, registry, windows=(30,)).bundle
    contacts = by_table(bundle)["contacts"]
    assert contacts.time is not None
    assert contacts.time.windows[1] == profiling.WindowCount(days=30, rows=500, estimated=True)
    assert [r.child for r in bundle.references] == ["crm.tickets"]
    assert any("counting crm.contacts by window" in item for item in bundle.skipped)
    assert any("checking crm.accounts.owner_id -> crm.owners" in item for item in bundle.skipped)


def test_no_gaps(tmp_path: Path) -> None:
    quiet = catalog(table("widgets", ["id", "size"], namespace="crm"))
    engine = ProfilingEngine(
        catalog=quiet,
        source=FakeSource(rows={}),
        script=Script(stats=stats(widgets=0), samples={name("widgets"): [("1", "2")]}),
    )
    path = tmp_path / "quiet.yml"
    path.write_text("name: quiet\nsources:\n  app:\n    engine: fake\n", encoding="utf-8")
    found = run(path, Registry(engines={"fake": lambda: engine}, stores={}))
    assert found.bundle.gaps == ()
    assert found.bundle.suggestions == profiling.Suggestions()


def test_rare_and_crowded_keys_are_hidden() -> None:
    rare = profiling.json_paths([json.dumps({"jsmith": 1}), json.dumps({"adoe": 2})])
    assert [p.path for p in rare] == ["$.*"]
    crowded = [json.dumps({f"k{i}": 1 for i in range(start, start + 30)}) for start in (0, 25)]
    assert [p.path for p in profiling.json_paths(crowded)] == ["$.*"]
    common = profiling.json_paths([json.dumps({"theme": "dark"})] * 10)
    assert [(p.path, p.seen) for p in common] == [("$.theme", 10)]
    rare = profiling.json_paths([json.dumps({"theme": "dark"})] * 9)
    assert [p.path for p in rare] == ["$.*"]


def profiled(column: str, kind: ColumnKind, **fields: object) -> profiling.ColumnProfile:
    document = {"column": column, "kind": kind, "sampled": 10, "covered": False, **fields}
    return profiling.ColumnProfile.model_validate_json(json.dumps(document))


def test_keys_that_need_quoting_are_quoted() -> None:
    documents = [json.dumps({"home phone": 1, 'say "hi"': 2, 'it\'s "both"': 3})] * 10
    paths = {p.path for p in profiling.json_paths(documents)}
    assert paths == {'$["home phone"]', """$['say "hi"']""", "$.*"}


def test_ip_addresses_in_json_get_a_class_and_a_rule() -> None:
    v4 = profiling.json_paths([json.dumps({"seen_from": "8.8.8.8"})] * 10)
    v6 = profiling.json_paths([json.dumps({"seen_from": "2606:4700:4700::1111"})] * 10)
    assert v4[0].classes == {ValueClass.IPV4: 10}
    assert v6[0].classes == {ValueClass.IP_ADDRESS: 10}
    doc = Column(name=ColumnName("doc"), type="text", kind=TEXT, nullable=True)
    found = profiled(
        "doc",
        TEXT,
        json_paths=[{"path": "$.seen_from", "seen": 10, "classes": {"ip-address": 10}}],
    )
    advice = profiling.advise(Table(name=name("docs"), columns=(doc,)), found, json_text=False)
    assert advice.rule == PathsRule(paths={"$.seen_from": HashRule(hash=HashOptions())})


def test_named_json_paths_get_a_paths_rule() -> None:
    doc = Column(name=ColumnName("doc"), type="text", kind=TEXT, nullable=True)
    found = profiled(
        "doc",
        TEXT,
        json_paths=[
            {"path": "$.contact.email", "seen": 10, "classes": {"email": 9, "short-text": 1}},
            {"path": '$["home phone"]', "seen": 10, "classes": {"phone": 10}},
            {"path": "$.cards[*]", "seen": 10, "classes": {"payment-card": 10}},
            {"path": "$.*", "seen": 10, "classes": {"email": 10}},
            {"path": "$.tier", "seen": 10, "classes": {"short-text": 10}},
        ],
    )
    table = Table(name=name("docs"), columns=(doc,))
    advice = profiling.advise(table, found, json_text=False)
    assert advice.rule == PathsRule(
        paths={
            "$.contact.email": FakerRule(faker=FakerKind.EMAIL),
            '$["home phone"]': FakerRule(faker=FakerKind.PHONE_NUMBER),
            "$.cards[*]": FakerRule(faker=FakerKind.CREDIT_CARD),
        }
    )
    assert advice.recommendation.startswith("add a paths (`$.contact.email`")


def test_free_text_gets_a_scrub_rule() -> None:
    notes = Column(name=ColumnName("notes"), type="text", kind=TEXT, nullable=True)
    table = Table(name=name("docs"), columns=(notes,))
    prose = profiled("notes", TEXT, prose=8, signals={"email": 3, "phone": 1})
    advice = profiling.advise(table, prose, json_text=False)
    assert advice.rule == ScrubRule(scrub=(ScrubKind.EMAIL, ScrubKind.PHONE_NUMBER))
    assert advice.recommendation == "add a scrub `email, phone_number` rule"
    cards = profiled("notes", TEXT, prose=8, signals={"payment-card": 1, "us-ssn": 2})
    assert profiling.advise(table, cards, json_text=False).rule == ScrubRule(
        scrub=(ScrubKind.CREDIT_CARD, ScrubKind.NATIONAL_ID)
    )
    addresses = profiled("notes", TEXT, prose=8, signals={"email": 3, "ipv4": 1})
    unscrubbed = profiling.advise(table, addresses, json_text=False)
    assert unscrubbed.rule is None
    assert unscrubbed.recommendation.startswith("free text with personal data that scrub")
    json_notes = Column(name=ColumnName("notes"), type="json", kind=ColumnKind.JSON, nullable=False)
    json_table = Table(name=name("docs"), columns=(json_notes,))
    as_json = profiled("notes", ColumnKind.JSON, prose=8, signals={"email": 3})
    assert profiling.advise(json_table, as_json, json_text=False).rule is None
    short = profiled("notes", TEXT, prose=1, signals={"email": 3})
    assert profiling.advise(table, short, json_text=False).rule == FakerRule(faker=FakerKind.EMAIL)


def test_generated_columns_point_at_their_sources(spec_file: Path, registry: Registry) -> None:
    bundle = run(spec_file, registry).bundle
    gaps: dict[str, profiling.Gap] = {g.column: g for g in bundle.gaps if g.table == "crm.notes"}
    assert gaps["email_lower"].recommendation == (
        "a generated column takes no rule: add a faker `email` rule to its source `email`"
    )
    assert gaps["full_name"].recommendation == (
        "a generated column takes no rule: anonymize `body`, `memo` instead"
    )
    assert "reads no other column" in gaps["owner_email"].recommendation
    assert gaps["contact_email"].recommendation == (
        "a generated column takes no rule: anonymize `id` instead"
    )
    assert gaps["body"].recommendation == "add a scrub `email, phone_number` rule"
    assert gaps["memo"].recommendation == "add a scrub `credit_card` rule"
    notes: dict[str, Rule] = {
        str(k): v for k, v in bundle.suggestions.anonymize["crm.notes"].items()
    }
    assert notes["email"] == FakerRule(faker=FakerKind.EMAIL)
    assert "email_lower" not in notes
    assert notes["body"] == ScrubRule(scrub=(ScrubKind.EMAIL, ScrubKind.PHONE_NUMBER))


def test_rules_fit_their_columns() -> None:
    text = Column(name=ColumnName("c"), type="text", kind=TEXT, nullable=True)
    number = Column(name=ColumnName("n"), type="int", kind=ColumnKind.INTEGER, nullable=False)
    # Fakers the PII scan accepts; format_preserving only where the scan doesn't read.
    assert profiling.suggest_rule(text, [Signal.PAYMENT_CARD]) == FakerRule(
        faker=FakerKind.CREDIT_CARD
    )
    national = FakerRule(faker=FakerKind.NATIONAL_ID)
    assert profiling.suggest_rule(text, [Hint.NATIONAL_ID]) == national
    assert profiling.suggest_rule(number, [Signal.PAYMENT_CARD]) == FormatPreservingRule(
        format_preserving=FormatPreservingOptions(luhn=True)
    )
    assert profiling.suggest_rule(number, [Hint.NATIONAL_ID]) == FormatPreservingRule(
        format_preserving=FormatPreservingOptions()
    )
    assert profiling.suggest_rule(number, [Hint.EMAIL]) is None
    assert profiling.suggest_rule(text, [Hint.CITY]) == FakerRule(faker=FakerKind.CITY)
    luhn = FormatPreservingRule(format_preserving=FormatPreservingOptions(luhn=True))
    assert profiling.describe_rule(luhn) == "format_preserving (with luhn)"
    assert profiling.describe_rule(NullRule(null=NullOptions())) == "null"
    assert profiling.describe_rule(FixedRule(fixed="redacted")) == "fixed `redacted`"
    assert profiling.describe_rule(FixedRule(fixed=False)) == "fixed `false`"
    assert profiling.describe_rule(FixedRule(fixed=None)) == "null"
    assert profiling.describe_rule(ExpressionRule(expression="'x'")) == "expression"


@pytest.mark.parametrize(
    ("value", "found"),
    [
        ("203.0.113.9", (Signal.IPV4,)),
        ("8.8.8.8", (Signal.IPV4,)),
        ("from 2606:4700:4700::1111", (Signal.IP_ADDRESS,)),
        ("192.0.2.1", ()),
        ("127.0.0.1", ()),
        ("0.0.0.9", ()),
        ("300.1.1.1 and 10.0.0.1", (Signal.IPV4,)),
        ("1.2.3.4.5", ()),
        ("4111-1111-1111-1111", (Signal.PAYMENT_CARD,)),
    ],
)
def test_signals(value: str, found: tuple[Signal, ...]) -> None:
    assert profiling.signals(value) == found


@pytest.mark.parametrize(
    ("column", "found"),
    [
        ("firstName", (Hint.FIRST_NAME,)),
        ("surname", (Hint.LAST_NAME,)),
        ("user_name", (Hint.USER_NAME,)),
        ("display_name", (Hint.NAME,)),
        ("table_name", (Hint.NAME,)),
        ("mobile", (Hint.PHONE,)),
        ("address_2", (Hint.ADDRESS,)),
        ("postal_code", (Hint.POSTCODE,)),
        ("dob", (Hint.BIRTH_DATE,)),
        ("remote_addr", (Hint.IP,)),
        ("passport_no", (Hint.NATIONAL_ID,)),
        ("password_hash", (Hint.CREDENTIAL,)),
        ("total", ()),
    ],
)
def test_hints(column: str, found: tuple[Hint, ...]) -> None:
    assert profiling.hints(column) == found


def test_birth_dates_are_never_the_time_column() -> None:
    people = table(
        "people",
        ["id", "dob", "created_at"],
        kinds={"dob": ColumnKind.DATE, "created_at": STAMP},
        namespace="crm",
    )
    chosen = profiling.time_column(people, frozenset({ColumnName("dob")}))
    assert chosen is not None
    assert chosen.name == "created_at"


def test_hints_depend_on_the_kind() -> None:
    assert profiling.hints("email_verified", ColumnKind.BOOLEAN) == ()
    assert profiling.hints("token_expires_at", STAMP) == ()
    assert profiling.hints("date_of_birth", ColumnKind.DATE) == (Hint.BIRTH_DATE,)
    # A greeting names people; a salutation alone is a title.
    for column in ("Formal_Greeting__c", "greeting", "informalSalutation", "mailing_salutation"):
        assert profiling.hints(column) == (Hint.NAME,)
    for column in ("salutation", "Salutation__c", "greeted_at"):
        assert profiling.hints(column) == ()


def test_times() -> None:
    ten = dt.datetime(2024, 5, 1, 10, tzinfo=dt.UTC)
    assert profiling.parse_time("2024-05-01 10:00:00+00") == ten
    assert profiling.parse_time("2024-05-01") == dt.datetime(2024, 5, 1, tzinfo=dt.UTC)
    assert profiling.parse_time("soon") is None
    assert utc(dt.date(2024, 5, 1)) == dt.datetime(2024, 5, 1, tzinfo=dt.UTC)
    eastern = dt.timezone(dt.timedelta(hours=-5))
    noon = dt.datetime(2024, 5, 1, 12, tzinfo=dt.UTC)
    assert utc(dt.datetime(2024, 5, 1, 7, tzinfo=eastern)) == noon
    assert utc("2024-05-01") is None
    naive = dt.datetime(2024, 5, 1, tzinfo=dt.UTC).replace(tzinfo=None)
    assert utc(naive) == dt.datetime(2024, 5, 1, tzinfo=dt.UTC)


def test_protocols() -> None:
    session = ProfilingSession(ProfilingEngine(catalog=crm(), source=FakeSource(rows={})))
    assert isinstance(session, Profiling)
    profile: Profile = ScriptedProfile(script())
    assert not isinstance(profile, Described)
    assert isinstance(DescribedProfile(script()), Described)
    assert profile.since(ColumnName("c"), 7) == "c >= :as_of - 7d"
