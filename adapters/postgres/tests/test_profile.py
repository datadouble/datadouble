# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling a PostgreSQL source for ``datadouble survey``."""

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
from datadouble.names import ColumnName, TableName
from datadouble.spec import parse_spec
from datadouble.survey import profiling
from datadouble_postgres import PostgresEngine
from datadouble_postgres.introspect import introspect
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
CREATE TABLE public.notes (id integer PRIMARY KEY, about_type text, about_id integer);
INSERT INTO public.notes VALUES
    (1, 'Account', 1), (2, 'Account', 2), (3, 'Contact', 300), (4, 'It''s\\odd', 5);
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


def test_survey_profiles_a_postgres_source(prefix: str, tmp_path: Path) -> None:
    spec = parse_spec(SPEC.replace("PREFIX", prefix).replace("DSN_VARIABLE", DSN_VARIABLE))
    options = profiling.Options(work=tmp_path / "state", sample_rows=50, timeout=10)
    bundle = profiling.profile(spec, registry(), options).bundle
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
    # accounts is a core table with no time column of its own: profiling counts, per window,
    # the distinct accounts that contacts, its child with an indexed time column, refer to.
    counted = [
        (c.parent, c.child, c.reference, c.column, c.days, c.parents) for c in bundle.parents
    ]
    assert counted == [
        (
            f"{prefix}_crm.public.accounts",
            f"{prefix}_crm.public.contacts",
            "account_id",
            "created_at",
            days,
            parents,
        )
        for days, parents in ((7, 6), (30, 20), (90, 20), (365, 20))
    ]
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
        notes = TableName.of(crm, "public", "notes")
        accounts = TableName.of(crm, "public", "accounts")
        about, kind, key = ColumnName("about_id"), ColumnName("about_type"), ColumnName("id")
        odd = Typed(about, kind, "It's\\odd")
        assert checked.matched(notes, about, accounts, key, 10) == (4, 3)
        assert checked.matched(notes, Typed(about, kind, "Account"), accounts, key, 10) == (2, 2)
        assert checked.matched(notes, Typed(about, kind, "Contact"), accounts, key, 10) == (1, 0)
        assert checked.matched(notes, odd, accounts, key, 10) == (1, 1)
        # What a virtual foreign key's ``when`` says picks the same rows.
        chosen_rows = sql.SQL("SELECT id FROM public.notes WHERE {}").format(
            trusted(checked.equals(odd))
        )
        assert connection.execute(chosen_rows).fetchall() == [(4,)]
        newest = checked.newest(contacts, ColumnName("created_at"))
        assert newest is not None
        assert newest < dt.datetime.now(dt.UTC)
        columns = (ColumnName("id"), ColumnName("email"))
        paged = checked.sample(contacts, columns, 10, 10**9)
        assert len(paged.rows) <= 10
        assert paged.method is SampleMethod.RANDOM
        chosen = checked.sample(contacts, columns, 10, 400)
        assert (len(chosen.rows), chosen.method) == (10, SampleMethod.RANDOM)
        every = checked.sample(contacts, columns, 1000, 400)
        assert (len(every.rows), every.method) == (400, SampleMethod.WHOLE)
        email = ColumnName("email")
        assert len(checked.present(contacts, email, 5, 400)) == 5
        # Too few pages to find five values: read from the table's start.
        assert len(checked.present(contacts, email, 5, 10**9)) == 5
        assert isinstance(profile, PostgresProfile)


def test_sessions_can_profile(prefix: str) -> None:
    with PostgresEngine().connect(
        {"dsn": {"env": DSN_VARIABLE}, "databases": [f"{prefix}_crm"]}
    ) as session:
        assert isinstance(session, Profiling)
        with session.profile(5) as profile:
            assert profile.stats()


def _terminate(conninfo: str, pid: int) -> None:
    with psycopg.connect(conninfo, autocommit=True) as admin:
        admin.execute("SELECT pg_catalog.pg_terminate_backend(%s)", (pid,))


def test_a_lost_connection_reconnects_once(prefix: str) -> None:
    crm = f"{prefix}_crm"
    conninfo = make_conninfo(os.environ[DSN_VARIABLE], dbname=crm)
    with PostgresEngine().connect({"dsn": {"env": DSN_VARIABLE}, "databases": [crm]}) as session:
        assert isinstance(session, Profiling)
        with session.profile(1) as opened:
            assert isinstance(opened, PostgresProfile)
            _terminate(conninfo, opened.connections[crm].info.backend_pid)
            assert opened.fetch(crm, sql.SQL("SELECT 1"), (), "checking") == [(1,)]
            # The new connection is set up as the first was: read-only.
            writing = sql.SQL("CREATE TABLE public.nope (id integer)")
            with pytest.raises(EngineError, match="writing failed"):
                opened.fetch(crm, writing, (), "writing")
            _terminate(conninfo, opened.connections[crm].info.backend_pid)
            with pytest.raises(EngineError, match="writing failed"):
                opened.fetch(crm, writing, (), "writing")
            _terminate(conninfo, opened.connections[crm].info.backend_pid)
            with pytest.raises(ProfileTimeoutError, match="sleeping ran past the time limit"):
                opened.fetch(crm, sql.SQL("SELECT pg_sleep(3)"), (), "sleeping")
            assert len(opened.opened) == 3
        assert all(c.closed for c in opened.opened)


def test_without_a_way_to_reconnect_a_lost_connection_fails(prefix: str) -> None:
    crm = f"{prefix}_crm"
    conninfo = make_conninfo(os.environ[DSN_VARIABLE], dbname=crm)
    with psycopg.connect(conninfo, autocommit=True) as connection:
        profile = prepare({crm: connection}, timeout=5)
        _terminate(conninfo, connection.info.backend_pid)
        with pytest.raises(EngineError, match="checking failed"):
            profile.fetch(crm, sql.SQL("SELECT 1"), (), "checking")


def test_inquiries_count_read_rows_and_name_narrow_encodings(prefix: str) -> None:
    admin = os.environ[DSN_VARIABLE]
    crm, latin = f"{prefix}_crm", f"{prefix}_latin"
    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(
            sql.SQL(
                "CREATE DATABASE {} ENCODING 'LATIN1' LC_COLLATE 'C' LC_CTYPE 'C'"
                " TEMPLATE template0"
            ).format(sql.Identifier(latin))
        )
    try:
        with psycopg.connect(make_conninfo(admin, dbname=latin), autocommit=True) as connection:
            connection.execute(
                trusted(
                    "CREATE TABLE public.notes (id integer PRIMARY KEY, body text,"
                    " code varchar(8) UNIQUE, doc jsonb, n integer);"
                    " INSERT INTO public.notes VALUES (1, 'café', 'a', '{}', 1);"
                    ' CREATE TABLE public."odd%name" ("pct%col" text);'
                    " INSERT INTO public.\"odd%name\" VALUES ('a'), ('b')"
                )
            )
        with (
            psycopg.connect(make_conninfo(admin, dbname=crm), autocommit=True) as first,
            psycopg.connect(make_conninfo(admin, dbname=latin), autocommit=True) as second,
        ):
            catalog, _ = introspect(second, latin)
            listed = catalog.table(TableName.of(latin, "public", "notes"))
            assert listed is not None
            # The catalog names a narrow encoding on text columns, and the unique columns.
            assert {c.name: (c.charset, c.unique) for c in listed.columns} == {
                "id": (None, False),
                "body": ("LATIN1", False),
                "code": ("LATIN1", True),
                "doc": (None, False),
                "n": (None, False),
            }
            assert all(
                c.charset is None for t in introspect(first, crm)[0].tables for c in t.columns
            )
            profile = prepare({crm: first, latin: second}, timeout=5)
            assert isinstance(profile, Inquiring)
            contacts = TableName.of(crm, "public", "contacts")
            as_of = dt.datetime.now(dt.UTC)
            assert profile.count(contacts, None, as_of) == 400
            recent = "created_at >= :as_of - interval '30 days'"
            assert profile.count(contacts, recent, as_of) == 29
            assert profile.count(contacts, "email LIKE 'person1%'", as_of) == 111
            email = ColumnName("email")
            both = Selection(as_of=as_of, where="id <= 2", expression="upper(email)")
            assert sorted(profile.matching(contacts, email, 5, both)) == [
                ("person1@corp.net", "PERSON1@CORP.NET"),
                ("person2@corp.net", "PERSON2@CORP.NET"),
            ]
            one = Selection(as_of=as_of, where="id = 7")
            assert profile.matching(contacts, email, 5, one) == [("person7@corp.net",)]
            with pytest.raises(EngineError):
                profile.matching(contacts, email, 5, Selection(as_of, expression="nope(email)"))
            assert profile.charsets(contacts) == {}
            notes = TableName.of(latin, "public", "notes")
            assert profile.charsets(notes) == {"body": "LATIN1", "code": "LATIN1", "doc": "LATIN1"}
            # A % in a name is no parameter.
            odd = TableName.of(latin, "public", "odd%name")
            assert profile.count(odd, "\"pct%col\" LIKE 'a%'", as_of) == 1
            column = ColumnName("pct%col")
            assert sorted(profile.matching(odd, column, 5, Selection(as_of, where="true"))) == [
                ("a",),
                ("b",),
            ]
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(latin))
            )
