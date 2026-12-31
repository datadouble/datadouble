# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a MySQL source for ``datadouble survey``."""

import datetime as dt
import json
from collections.abc import Generator
from pathlib import Path

import pymysql
import pytest
from test_mysql import registry

from datadouble.engine import (
    EngineError,
    Inquiring,
    Profile,
    ProfileTimeoutError,
    Profiling,
    SampleMethod,
    Selection,
    Typed,
)
from datadouble.names import ColumnName, SpecName, TableName
from datadouble.spec import ExpressionRule, FakerKind, FakerRule, parse_spec
from datadouble.survey import profiling
from datadouble.survey import session as refining
from datadouble.survey.inquiries import Inside, count, references, shape, try_rule
from datadouble.survey.judging import JudgePass
from datadouble.survey.keys import ColumnKey, PathKey, TableKey
from datadouble.survey.model import (
    Channel,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    FactObserved,
    HandlingChoice,
    Method,
    RuleError,
    ShapeFact,
)
from datadouble.survey.render import render
from datadouble.survey.source import SpecSource, read_catalog
from datadouble_mysql import MysqlEngine
from datadouble_mysql.profile import MysqlProfile, lost
from datadouble_mysql.render import compose, quote
from test_mysql_conformance import MysqlScratch, scratch

pytestmark = pytest.mark.integration

SCHEMA = [
    "CREATE TABLE accounts (id INT PRIMARY KEY, name VARCHAR(40) NOT NULL)",
    """CREATE TABLE contacts (
        id INT PRIMARY KEY,
        email VARCHAR(80) NOT NULL,
        created_at DATETIME NOT NULL,
        profile JSON,
        account_id INT,
        INDEX contacts_created (created_at)
    )""",
    "CREATE TABLE events (id INT NOT NULL, at DATE NOT NULL)",
    "CREATE TABLE notes (id INT PRIMARY KEY, about_type VARCHAR(40), about_id INT)",
    """INSERT INTO accounts
        WITH RECURSIVE seq (g) AS (SELECT 1 UNION ALL SELECT g + 1 FROM seq WHERE g < 20)
        SELECT g, CONCAT('Account ', g) FROM seq""",
    """INSERT INTO contacts
        WITH RECURSIVE seq (g) AS (SELECT 1 UNION ALL SELECT g + 1 FROM seq WHERE g < 400)
        SELECT g, CONCAT('person', g, '@corp.net'),
               UTC_TIMESTAMP() - INTERVAL g DAY - INTERVAL 12 HOUR,
               JSON_OBJECT('contact', JSON_OBJECT('email', CONCAT('p', g, '@corp.net'))),
               1 + g % 20
        FROM seq""",
    "INSERT INTO events VALUES (1, '2024-01-01'), (2, '2024-02-01')",
    r"""INSERT INTO notes VALUES
        (1, 'Account', 1), (2, 'Account', 2), (3, 'Contact', 300), (4, 'It''s\\odd', 5)""",
    "ANALYZE TABLE contacts",
]

SPEC = """
name: crm
sources:
  app:
    engine: mysql
    connection:
      url:
        env: VARIABLE
"""


@pytest.fixture
def source() -> Generator[MysqlScratch]:
    with scratch() as made:
        assert isinstance(made, MysqlScratch)
        for statement in SCHEMA:
            made.execute(statement)
        yield made


def test_survey_profiles_a_mysql_source(source: MysqlScratch, tmp_path: Path) -> None:
    spec = parse_spec(SPEC.replace("VARIABLE", source.variable))
    options = profiling.Options(work=tmp_path / "state", sample_rows=50, timeout=10)
    bundle = profiling.profile(spec, registry(), options).bundle
    tables = {t.table: t for t in bundle.tables}

    contacts = tables[f"{source.database}.contacts"]
    assert contacts.rows
    assert contacts.bytes
    assert contacts.written is not None
    assert contacts.sampled == 50
    assert contacts.time is not None
    assert contacts.time.indexed
    assert [(w.days, w.rows, w.estimated) for w in contacts.time.windows][1:] == [
        (7, 6, False),
        (30, 29, False),
        (90, 89, False),
        (365, 364, False),
    ]
    email = next(c for c in contacts.columns if c.column == "email")
    assert email.signals == {"email": 50}
    profile = next(c for c in contacts.columns if c.column == "profile")
    assert [p.path for p in profile.json_paths] == ["$.contact.email"]

    events = tables[f"{source.database}.events"]
    assert events.sampled == 2
    assert events.time is not None
    assert not events.time.indexed

    assert [(r.column, r.parent, r.checked, r.matched) for r in bundle.references] == [
        ("account_id", f"{source.database}.accounts", 20, 20)
    ]
    seeds = next(s for s in bundle.sizes if s.days == 30).seeds
    assert seeds[f"{source.database}.contacts"] == "`created_at` >= :as_of - INTERVAL 30 DAY"
    # accounts is a core table with no time column of its own: profiling counts, per window,
    # the distinct accounts that contacts, its child with an indexed time column, refer to.
    counted = [
        (c.parent, c.child, c.reference, c.column, c.days, c.parents) for c in bundle.parents
    ]
    assert counted == [
        (
            f"{source.database}.accounts",
            f"{source.database}.contacts",
            "account_id",
            "created_at",
            days,
            parents,
        )
        for days, parents in ((7, 6), (30, 20), (90, 20), (365, 20))
    ]
    assert bundle.skipped == ()


def test_a_typed_reference_reads_only_its_own_rows(source: MysqlScratch) -> None:
    about, kind, key = ColumnName("about_id"), ColumnName("about_type"), ColumnName("id")
    notes = TableName.of(source.database, "notes")
    accounts = TableName.of(source.database, "accounts")
    with MysqlEngine().connect(source.connection) as session:
        assert isinstance(session, Profiling)
        with session.profile(10) as profile:
            assert profile.matched(notes, about, accounts, key, 10) == (4, 3)
            account, contact = Typed(about, kind, "Account"), Typed(about, kind, "Contact")
            assert profile.matched(notes, account, accounts, key, 10) == (2, 2)
            assert profile.equals(account) == "`about_type` = 'Account'"
            assert profile.matched(notes, contact, accounts, key, 10) == (1, 0)
            odd = Typed(about, kind, "It's\\odd")
            assert profile.matched(notes, odd, accounts, key, 10) == (1, 1)
            # What a virtual foreign key's ``when`` says picks the same rows.
            condition = profile.equals(odd)
            assert condition == r"`about_type` = 'It''s\\odd'"
            assert isinstance(profile, MysqlProfile)
            chosen = profile.fetch(
                compose("SELECT id FROM {} WHERE {}", quote("notes"), condition), (), "reading"
            )
            assert [row[0] for row in chosen] == [4]
            profile.fetch(
                "SET SESSION sql_mode = CONCAT(@@sql_mode, ',NO_BACKSLASH_ESCAPES')", (), "setting"
            )
            condition = profile.equals(odd)
            assert condition == r"`about_type` = 'It''s\odd'"
            chosen = profile.fetch(
                compose("SELECT id FROM {} WHERE {}", quote("notes"), condition), (), "reading"
            )
            assert [row[0] for row in chosen] == [4]


def test_profiling_is_read_only_and_time_limited(source: MysqlScratch) -> None:
    with MysqlEngine().connect(source.connection) as session:
        assert isinstance(session, Profiling)
        with session.profile(1) as opened:
            assert isinstance(opened, MysqlProfile)
            profile: Profile = opened
            with pytest.raises(ProfileTimeoutError, match="counting ran past the time limit"):
                opened.fetch(
                    "WITH RECURSIVE s (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM s WHERE"
                    " n < 900) SELECT COUNT(*) FROM s a, s b, s c",
                    (),
                    "counting",
                )
            with pytest.raises(EngineError, match="writing failed"):
                opened.fetch("INSERT INTO accounts VALUES (99, 'x')", (), "writing")
            contacts = TableName.of(source.database, "contacts")
            newest = profile.newest(contacts, ColumnName("created_at"))
            assert newest is not None
            assert newest < dt.datetime.now(dt.UTC)


SAMPLING = [
    "CREATE TABLE spread (id INT PRIMARY KEY, note VARCHAR(40), full_name VARCHAR(40) NOT NULL)",
    """INSERT INTO spread
        WITH RECURSIVE seq (g) AS (SELECT 0 UNION ALL SELECT g + 1 FROM seq WHERE g < 999)
        SELECT n, IF(n % 500 = 0, CONCAT('note ', n), NULL), CONCAT('Name ', n)
        FROM (SELECT a.g * 1000 + b.g + 1 AS n FROM seq a JOIN seq b WHERE a.g < 2) numbers""",
    "CREATE TABLE coded (code VARCHAR(10) PRIMARY KEY, note VARCHAR(40))",
    """INSERT INTO coded
        WITH RECURSIVE seq (g) AS (SELECT 1 UNION ALL SELECT g + 1 FROM seq WHERE g < 30)
        SELECT CONCAT('c', LPAD(g, 3, '0')), IF(g = 7, 'only one', '') FROM seq""",
    "CREATE TABLE loose (note VARCHAR(40))",
    """INSERT INTO loose
        WITH RECURSIVE seq (g) AS (SELECT 1 UNION ALL SELECT g + 1 FROM seq WHERE g < 30)
        SELECT IF(g = 3, 'the one', NULL) FROM seq""",
    "CREATE TABLE `empty` (id INT PRIMARY KEY, note VARCHAR(40))",
]


def _apart(*_: object) -> list[int]:
    """Eight runs from points across the spread table's key, none overlapping the others."""
    return [1, 250, 500, 750, 1000, 1250, 1500, 1750]


def _at_the_end(*_: object) -> list[int]:
    """Eight runs that all start at the spread table's last key."""
    return [2000] * 8


def test_samples_spread_across_the_key_and_sparse_columns_are_topped_up(
    source: MysqlScratch,
) -> None:
    for statement in SAMPLING:
        source.execute(statement)
    db = source.database
    spread, coded = TableName.of(db, "spread"), TableName.of(db, "coded")
    loose, empty = TableName.of(db, "loose"), TableName.of(db, "empty")
    key, note = ColumnName("id"), ColumnName("note")
    with MysqlEngine().connect(source.connection) as session:
        assert isinstance(session, Profiling)
        with session.profile(10) as profile:
            # Random runs make the sample random, so the points are fixed here: eight runs
            # that don't overlap, and the newest run, fill the sample with no topping up.
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(MysqlProfile, "_starts", _apart)
                sampled = profile.sample(spread, (key, note), 90, 2000)
            assert sampled.method is SampleMethod.SPREAD
            ids = sorted(int(str(row[0])) for row in sampled.rows)
            runs = [range(start, start + 10) for start in (*_apart(), 1991)]
            assert ids == [i for run in runs for i in run]
            # Runs that all start at the key's end find one row; the newest fill the rest.
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(MysqlProfile, "_starts", _at_the_end)
                full = profile.sample(spread, (key,), 90, 2000)
            assert len({row[0] for row in full.rows}) == 90
            # An estimate too low to trust is checked, and the spread is used.
            assert profile.sample(spread, (key,), 100, 50).method is SampleMethod.SPREAD
            whole = profile.sample(spread, (key,), 5000, 2000)
            assert (len(whole.rows), whole.method) == (2000, SampleMethod.WHOLE)
            newest = profile.sample(coded, (ColumnName("code"),), 10, 1000)
            assert newest.method is SampleMethod.NEWEST
            assert newest.rows[0] == ("c030",)
            first = profile.sample(loose, (note,), 10, 1000)
            assert (len(first.rows), first.method) == (10, SampleMethod.FIRST)
            assert profile.sample(empty, (key, note), 10, 1000).rows == []

            assert sorted(profile.present(spread, note, 10, 2000)) == [
                "note 1000",
                "note 1500",
                "note 2000",
                "note 500",
            ]
            assert len(profile.present(spread, ColumnName("full_name"), 1, 2000)) == 1
            assert profile.present(coded, note, 5, 30) == ["only one"]
            assert profile.present(loose, note, 5, 30) == ["the one"]
            assert profile.present(empty, note, 5, 0) == []


def test_a_lost_connection_reconnects_once(source: MysqlScratch) -> None:
    with MysqlEngine().connect(source.connection) as session:
        assert isinstance(session, Profiling)
        with session.profile(5) as opened:
            assert isinstance(opened, MysqlProfile)
            source.execute("KILL %s", [_connection_id(opened)])
            ((one,),) = opened.fetch("SELECT 1", (), "checking")
            assert one == 1
            # The new connection is set up as the first was: read-only.
            with pytest.raises(EngineError, match="writing failed"):
                opened.fetch("INSERT INTO accounts VALUES (99, 'x')", (), "writing")
            source.execute("KILL %s", [_connection_id(opened)])
            with pytest.raises(EngineError, match="writing failed"):
                opened.fetch("INSERT INTO accounts VALUES (99, 'x')", (), "writing")


def test_lost_connections_are_recognized() -> None:
    assert lost(pymysql.err.OperationalError(2013, "Lost connection to MySQL server"))
    assert lost(pymysql.err.OperationalError(2006, "MySQL server has gone away"))
    assert lost(pymysql.err.InterfaceError(0, ""))
    assert not lost(pymysql.err.OperationalError(1792, "read only transaction"))


def _connection_id(profile: MysqlProfile) -> object:
    ((found,),) = profile.fetch("SELECT CONNECTION_ID()", (), "asking for the connection")
    return found


INQUIRED = [
    """CREATE TABLE people (
        id INT PRIMARY KEY,
        nickname VARCHAR(40) CHARACTER SET utf8mb3,
        city VARCHAR(40) CHARACTER SET latin1,
        email VARCHAR(80) UNIQUE,
        payload JSON
    )""",
    """INSERT INTO people
        WITH RECURSIVE seq (g) AS (SELECT 1 UNION ALL SELECT g + 1 FROM seq WHERE g < 12)
        SELECT g, CONCAT('Zeb', g), CONCAT('Quarrington', g),
               CONCAT('zeb', g, '@quarrington-mail.net'),
               IF(g % 2 = 0,
                  JSON_OBJECT('phone', CONCAT('(415) 867-53', LPAD(g, 2, '0'))),
                  JSON_OBJECT('phone', JSON_ARRAY(CONCAT('(415) 867-53', LPAD(g, 2, '0')))))
        FROM seq""",
    "CREATE TABLE `odd%name` (`pct%col` VARCHAR(10))",
    "INSERT INTO `odd%name` VALUES ('a'), ('b')",
]


def test_the_catalog_names_narrow_charsets_and_unique_columns(source: MysqlScratch) -> None:
    for statement in INQUIRED:
        source.execute(statement)
    with MysqlEngine().connect(source.connection) as session:
        listed = session.catalog().table(TableName.of(source.database, "people"))
    assert listed is not None
    assert {c.name: (c.charset, c.unique) for c in listed.columns} == {
        "id": (None, False),
        "nickname": ("utf8mb3", False),
        "city": ("latin1", False),
        "email": (None, True),
        "payload": (None, False),
    }


def test_inquiries_run_against_a_mysql_source(source: MysqlScratch) -> None:
    for statement in INQUIRED:
        source.execute(statement)
    db = source.database
    people = TableName.of(db, "people")
    table = TableKey((db, "people"))
    nickname = ColumnKey(table, ColumnName("nickname"))
    payload = ColumnKey(table, ColumnName("payload"))
    as_of = dt.datetime.now(dt.UTC)
    engine = MysqlEngine()
    with engine.connect(source.connection) as session:
        assert isinstance(session, Profiling)
        with session.profile(10) as profile:
            assert isinstance(profile, Inquiring)
            assert profile.count(people, None, as_of) == 12
            assert profile.count(people, "id <= 5 AND email LIKE 'zeb%'", as_of) == 5
            assert profile.count(people, ":as_of > '2000-01-01'", as_of) == 12
            selection = Selection(as_of=as_of, where="id <= 2", expression="UPPER(nickname)")
            assert sorted(profile.matching(people, ColumnName("nickname"), 5, selection)) == [
                ("Zeb1", "ZEB1"),
                ("Zeb2", "ZEB2"),
            ]
            only = Selection(as_of=as_of, where="id = 3")
            assert profile.matching(people, ColumnName("city"), 5, only) == [("Quarrington3",)]
            with pytest.raises(EngineError):
                profile.matching(
                    people, ColumnName("city"), 5, Selection(as_of, expression="nope()")
                )
            assert profile.charsets(people) == {"nickname": "utf8mb3", "city": "latin1"}
            # A % in a name is no parameter.
            odd = TableName.of(db, "odd%name")
            assert profile.count(odd, "`pct%col` LIKE 'a%'", as_of) == 1
            every = Selection(as_of=as_of, where="TRUE")
            assert sorted(profile.matching(odd, ColumnName("pct%col"), 5, every)) == [
                ("a",),
                ("b",),
            ]

            inside = Inside(
                profile=profile, catalog=session.catalog(), capabilities=engine.capabilities()
            )
            assert count(inside, table, "id > 6").fact.rows == 6
            shown = shape(inside, payload)
            assert sorted(str(p.subject) for p in shown.paths) == [
                f"{db}.people.payload:$.phone",
                f"{db}.people.payload:$.phone[*]",
            ]
            # A JSON path rule fails on the rows whose path holds an array.
            phone = PathKey(payload, "$.phone")
            tried = try_rule(inside, phone, FakerRule(faker=FakerKind.PHONE_NUMBER)).fact
            assert (tried.errors, tried.changed) == ({RuleError.HOLDS_ARRAY: 6}, 6)
            # MySQL refuses to mix the column's character set with a 4-byte character's.
            mixed = ExpressionRule(expression="CONCAT(nickname, _utf8mb4 0xF09F9880)")
            tried = try_rule(inside, nickname, mixed).fact
            assert (tried.errors, tried.charset) == ({RuleError.ENGINE: 1}, "utf8mb3")
            # Converted first, the rewrite has a 4-byte character, which utf8mb3 can't store.
            emoji = ExpressionRule(
                expression="CONCAT(CONVERT(nickname USING utf8mb4), _utf8mb4 0xF09F9880)"
            )
            tried = try_rule(inside, nickname, emoji).fact
            assert (tried.charset, tried.unstorable, tried.changed) == ("utf8mb3", 12, 12)
            # And one with a character latin1 lacks.
            city = ColumnKey(table, ColumnName("city"))
            omega = ExpressionRule(
                expression="CONCAT(CONVERT(UPPER(city) USING utf8mb4), _utf8mb4 0xCEA9)"
            )
            tried = try_rule(inside, city, omega, where="id <= 4").fact
            assert (tried.charset, tried.tried, tried.unstorable) == ("latin1", 4, 4)
            # MySQL's latin1 stores the five characters Windows-1252 leaves undefined.
            gaps = ExpressionRule(expression="CONCAT(CONVERT(city USING utf8mb4), _utf8mb4 0xC281)")
            assert try_rule(inside, city, gaps).fact.unstorable == 0
            written = json.dumps([shown.model_dump(mode="json"), tried.model_dump(mode="json")])
            assert "Quarrington" not in written
            assert "867-53" not in written


def test_inquiries_find_tables_a_survey_names_bare() -> None:
    """A source URL that names its database lets specs, and so surveys, name tables bare."""
    spec = parse_spec(
        "name: sakila\n"
        "sources: {app: {engine: mysql, connection: {url: {env: DATADOUBLE_TEST_MYSQL_URL}}}}\n"
    )
    source = SpecSource(spec, registry())
    customer = TableKey(("customer",))
    store_id = ColumnKey(customer, ColumnName("store_id"))
    with source.inside(store_id) as inside:
        assert count(inside, customer).fact.rows == 599
        found = references(inside, store_id)
    # The declared parent, then any the column's name suggests, all named bare like the survey.
    parents = [(str(r.parent), r.declared) for r in found.references]
    assert parents[0] == ("store.store_id", True)
    assert all(len(r.parent.table.parts) == 1 for r in found.references)


SAKILA_QA = """\
# Sakila's copy for QA, written by hand before it had a survey.
name: sakila-qa

sources:
  app:
    engine: mysql
    connection:
      url:
        env: DATADOUBLE_TEST_MYSQL_URL

# Nobody tests against the staff's passwords or pictures.
exclude:
  tables:
    - staff

structure_only:
  - payment

anonymize:
  customer:
    email:
      faker: email
    last_name:
      faker: last_name
"""


def test_a_survey_started_from_sakilas_specs_adopts_them_and_judges_the_rest(
    tmp_path: Path,
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "sakila-qa.yml").write_text(SAKILA_QA, encoding="utf-8")
    spec = parse_spec(SAKILA_QA)
    found = registry()
    options = refining.Options(
        owner="ana",
        pipeline=SpecName("sakila"),
        table_parts=1,
        specs=specs,
        catalog=lambda: read_catalog(spec, found),
    )
    refine = refining.Refine.start(tmp_path / "state", options, None)
    try:
        state = refine.state
        rendered = {f"{n}.yml": s.text(SAKILA_QA) for n, s in render(state).items()}
        assert rendered == {"sakila-qa.yml": SAKILA_QA}
        # Every table is recorded; the ones the spec leaves alone are kept, their columns real.
        film = TableKey(("film",))
        kept = state.decision(film, Channel.DISPOSITION)
        assert kept is not None
        assert kept.choice == DispositionChoice(disposition=Disposition.KEEP)
        address = state.decision(
            ColumnKey(TableKey(("address",)), ColumnName("phone")), Channel.HANDLING
        )
        assert address is not None
        assert address.choice == HandlingChoice(method=Method.KEEP_REAL)
        assert (
            state.decision(ColumnKey(TableKey(("staff",)), ColumnName("email")), Channel.HANDLING)
            is None
        )
        # No judge model here: the pass profiles and runs the detectors.
        judge_pass = JudgePass(
            refine,
            SpecSource(spec, found),
            entry=None,
            options=profiling.Options(work=tmp_path / "state", windows=(), models=()),
        )
        judge_pass.start().join(timeout=600)
        report = judge_pass.report()
        assert isinstance(report, dict)
        assert report["state"] == "done"
        assert report["failed"] == 0
        assert report["judged"] == report["tables"]
        assert report["model"] is None
        # The pass wrote what it found about the columns kept real, as the survey session.
        phone = ColumnKey(TableKey(("address",)), ColumnName("phone"))
        shapes = [
            event
            for event in refine.survey.events
            if isinstance(event, FactObserved)
            and event.subject == phone
            and isinstance(event.fact, ShapeFact)
        ]
        assert [event.actor.id for event in shapes] == ["session/survey"]
        # It proposes, and leaves deciding to a person: what the spec says stays current.
        assert all(
            record.status is DecisionStatus.PROPOSED
            for record in refine.state.decisions.values()
            if record.proposed_by.id == "session/survey"
        )
        assert refine.state.decision(phone, Channel.HANDLING) == address
    finally:
        refine.stop()
