# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a MySQL source for ``datadouble discover``."""

import datetime as dt
from collections.abc import Generator
from pathlib import Path

import pymysql
import pytest
from test_mysql import registry

from datadouble.discover import Options, discover
from datadouble.engine import (
    EngineError,
    Profile,
    ProfileTimeoutError,
    Profiling,
    SampleMethod,
)
from datadouble.names import ColumnName, TableName
from datadouble.spec import parse_spec
from datadouble_mysql import MysqlEngine
from datadouble_mysql.profile import MysqlProfile, lost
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


def test_discover_profiles_a_mysql_source(source: MysqlScratch, tmp_path: Path) -> None:
    spec = parse_spec(SPEC.replace("VARIABLE", source.variable))
    options = Options(output=tmp_path / "out", sample_rows=50, timeout=10)
    bundle = discover(spec, registry(), options).bundle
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
    assert bundle.skipped == ()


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
            sampled = profile.sample(spread, (key, note), 90, 2000)
            assert sampled.method is SampleMethod.SPREAD
            ids = sorted(int(str(row[0])) for row in sampled.rows)
            assert len(ids) == 90
            assert ids[-1] == 2000
            # Eight runs from random points: some row comes from the older half.
            assert ids[0] <= 1000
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
