# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a PostgreSQL source for ``datadouble discover``."""

import datetime as dt
import os
import uuid
from collections.abc import Generator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from test_postgres import registry

from datadouble.discover import Level, Options, discover
from datadouble.engine import EngineError, Profile, ProfileTimeoutError, Profiling
from datadouble.names import ColumnName, TableName
from datadouble.spec import parse_spec
from datadouble_postgres import PostgresEngine
from datadouble_postgres.profile import PostgresProfile, prepare
from datadouble_postgres.render import trusted
from test_conformance import DSN_VARIABLE

pytestmark = pytest.mark.integration

CRM = """
CREATE TABLE public.accounts (id integer PRIMARY KEY, name text NOT NULL);
CREATE TABLE public.contacts (
    id integer PRIMARY KEY,
    email text NOT NULL,
    created_at timestamptz NOT NULL,
    profile jsonb,
    account_id integer
);
CREATE INDEX contacts_created ON public.contacts (created_at);
CREATE TABLE public.events (id integer NOT NULL, at date NOT NULL) PARTITION BY RANGE (at);
CREATE TABLE public.events_2020 PARTITION OF public.events
    FOR VALUES FROM ('2020-01-01') TO ('2030-01-01');
INSERT INTO public.accounts SELECT g, 'Account ' || g FROM generate_series(1, 20) g;
INSERT INTO public.contacts
SELECT g, 'person' || g || '@corp.net', now() - make_interval(days => g, hours => 12),
       jsonb_build_object('contact', jsonb_build_object('email', 'p' || g || '@corp.net')),
       1 + g % 20
FROM generate_series(1, 400) g;
INSERT INTO public.events VALUES (1, '2024-01-01'), (2, '2024-02-01');
ANALYZE public.contacts;
"""

OTHER = "CREATE TABLE public.owners (id integer PRIMARY KEY);"

SPEC = """
name: crm
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: DSN_VARIABLE
      databases: [PREFIX_crm, PREFIX_other]
"""


@pytest.fixture
def prefix() -> Generator[str]:
    """Two databases on the test server, named after a fresh prefix."""
    chosen = f"dd_profile_{uuid.uuid4().hex[:8]}"
    admin = os.environ[DSN_VARIABLE]
    try:
        for suffix, schema in (("crm", CRM), ("other", OTHER)):
            name = f"{chosen}_{suffix}"
            with psycopg.connect(admin, autocommit=True) as connection:
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            with psycopg.connect(make_conninfo(admin, dbname=name), autocommit=True) as connection:
                connection.execute(trusted(schema))
        yield chosen
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            for suffix in ("crm", "other"):
                dropped = sql.Identifier(f"{chosen}_{suffix}")
                connection.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(dropped)
                )


def test_discover_profiles_a_postgres_source(prefix: str, tmp_path: Path) -> None:
    spec = parse_spec(SPEC.replace("PREFIX", prefix).replace("DSN_VARIABLE", DSN_VARIABLE))
    options = Options(output=tmp_path / "out", level=Level.PROFILE, sample_rows=50, timeout=10)
    bundle = discover(spec, registry(), options).bundle
    tables = {t.table: t for t in bundle.tables}

    contacts = tables[f"{prefix}_crm.public.contacts"]
    assert contacts.rows == 400
    assert contacts.bytes
    assert contacts.sampled == 50
    assert contacts.time is not None
    assert contacts.time.column == "created_at"
    assert contacts.time.indexed
    assert [(w.days, w.rows, w.estimated) for w in contacts.time.windows] == [
        (None, 400, False),
        (7, 6, False),
        (30, 29, False),
        (90, 89, False),
        (365, 364, False),
    ]
    email = next(c for c in contacts.columns if c.column == "email")
    assert email.signals == {"email": 50}
    profile = next(c for c in contacts.columns if c.column == "profile")
    assert [p.path for p in profile.json_paths] == ["$.contact.email"]

    events = tables[f"{prefix}_crm.public.events"]
    assert events.rows is None
    assert events.sampled == 2
    assert events.time is not None
    assert not events.time.indexed

    assert [(r.child, r.column, r.parent, r.checked, r.matched) for r in bundle.references] == [
        (f"{prefix}_crm.public.contacts", "account_id", f"{prefix}_crm.public.accounts", 20, 20)
    ]
    seeds = next(s for s in bundle.sizes if s.days == 30).seeds
    assert seeds[f"{prefix}_crm.public.contacts"] == (
        "\"created_at\" >= :as_of - interval '30 days'"
    )
    assert bundle.skipped == ()


def test_profiling_is_read_only_and_time_limited(prefix: str) -> None:
    conninfo = make_conninfo(os.environ[DSN_VARIABLE], dbname=f"{prefix}_crm")
    other = make_conninfo(os.environ[DSN_VARIABLE], dbname=f"{prefix}_other")
    with (
        psycopg.connect(conninfo, autocommit=True) as connection,
        psycopg.connect(other, autocommit=True) as second,
    ):
        crm, owners = f"{prefix}_crm", f"{prefix}_other"
        profile = prepare({crm: connection, owners: second}, timeout=1)
        checked: Profile = profile
        with pytest.raises(ProfileTimeoutError, match="sleeping ran past the time limit"):
            profile.fetch(crm, sql.SQL("SELECT pg_sleep(3)"), (), "sleeping")
        with pytest.raises(EngineError, match="writing failed"):
            profile.fetch(crm, sql.SQL("CREATE TABLE public.nope (id integer)"), (), "writing")
        contacts = TableName.of(crm, "public", "contacts")
        assert (
            checked.matched(
                contacts,
                ColumnName("account_id"),
                TableName.of(owners, "public", "owners"),
                ColumnName("id"),
                10,
            )
            is None
        )
        newest = checked.newest(contacts, ColumnName("created_at"))
        assert newest is not None
        assert newest < dt.datetime.now(dt.UTC)
        columns = (ColumnName("id"), ColumnName("email"))
        assert len(checked.sample(contacts, columns, 10, 10**9)) <= 10
        assert isinstance(profile, PostgresProfile)


def test_sessions_can_profile(prefix: str) -> None:
    with PostgresEngine().connect(
        {"dsn": {"env": DSN_VARIABLE}, "databases": [f"{prefix}_crm"]}
    ) as session:
        assert isinstance(session, Profiling)
        with session.profile(5) as profile:
            assert profile.stats()
