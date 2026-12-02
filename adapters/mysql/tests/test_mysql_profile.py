# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a MySQL source for ``datadouble discover``."""

import datetime as dt
from collections.abc import Generator
from pathlib import Path

import pytest
from test_mysql import registry

from datadouble.discover import Options, discover
from datadouble.engine import EngineError, Profile, ProfileTimeoutError, Profiling
from datadouble.names import ColumnName, TableName
from datadouble.spec import parse_spec
from datadouble_mysql import MysqlEngine
from datadouble_mysql.profile import MysqlProfile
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
