# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""PostgreSQL behavior beyond the conformance suite: fallbacks, hooks and failures."""

import base64
import datetime as dt
import json
import os
import re
import secrets
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from datadouble.anonymize import AnonymizeError
from datadouble.catalog import (
    CatalogLock,
    ColumnKind,
    ObjectKind,
    ObjectRef,
    SourceObject,
    definition_fingerprint,
)
from datadouble.engine import (
    Account,
    Accounts,
    EngineError,
    Tooling,
    Transformation,
    WorkingDatabases,
)
from datadouble.images import unpack
from datadouble.names import ColumnName, ColumnRef, Generation, GroupName, TableName
from datadouble.planner import Plan, PlanError, PlannedGroup, PlannedRule, PlanOptions
from datadouble.registry import Registry, installed
from datadouble.run import Run, RunOptions, RunResult, Stage
from datadouble.runtime import Container, Server
from datadouble.spec import (
    AccountPrivileges,
    HashOptions,
    HashRule,
    ImageFormat,
    NullOptions,
    NullRule,
    Spec,
    Strategy,
    parse_spec,
)
from datadouble.storage import filesystem_store
from datadouble.strict import Difference
from datadouble.subset import AllRows, Predicate
from datadouble_conformance.engine import ScratchSource, files_holding, runtime_for_tests
from datadouble_postgres import PostgresEngine, list_databases
from datadouble_postgres import working as postgres_working
from datadouble_postgres.cluster import Cluster, Tools, default_image
from datadouble_postgres.render import trusted
from datadouble_postgres.source import PostgresSession
from datadouble_s3 import S3Store, s3_store
from test_conformance import DSN_VARIABLE, PostgresScratch, scratch

pytestmark = pytest.mark.integration

SCHEMA = """
CREATE TABLE public.parent (id integer PRIMARY KEY, name text NOT NULL, born date NOT NULL);
CREATE TABLE public.child (
    id integer PRIMARY KEY,
    parent_id integer REFERENCES public.parent (id),
    other_id integer,
    kind text,
    label text
);
CREATE TABLE public.p (id integer PRIMARY KEY) PARTITION BY RANGE (id);
CREATE TABLE public.p1 PARTITION OF public.p FOR VALUES FROM (0) TO (100);
CREATE TABLE public.r (id integer PRIMARY KEY, pid integer REFERENCES public.p1 (id));
INSERT INTO public.parent VALUES
    (1, 'Ann', '2000-01-01'), (2, 'Bo', '2000-01-02'), (3, 'Cy', '2000-01-03');
INSERT INTO public.child VALUES
    (1, 1, 7, 'x', 'a'), (2, 2, 3, 'y', 'b'), (3, 3, 2, 'x', 'c');
INSERT INTO public.p VALUES (5);
INSERT INTO public.r VALUES (1, 5);
"""

SPEC = """
name: scratch
sources:
  app:
    engine: postgres
    connection: CONNECTION
exclude:
  tables: ["items"]
subset:
  unselected: none
  seeds:
    child: "id <= 2"
    r: "id = 1"
  edges:
    child.parent_id -> parent:
      on_missing: stub
    child.other_id -> parent:
      on_missing: null
  virtual_fks:
    child.other_id -> parent:
      when: "kind = 'x'"
hooks:
  before_load:
    - sql: "SELECT 1"
  after_transform:
    - sql: "UPDATE public.child SET label = 'done'"
anonymize:
  parent:
    name:
      faker: first_name
  child:
    kind:
      expression: "upper(kind)"
store:
  - filesystem:
      path: STORE
"""


@pytest.fixture
def source() -> Generator[PostgresScratch]:
    with scratch() as made:
        assert isinstance(made, PostgresScratch)
        made.execute(trusted(SCHEMA))
        yield made


def registry() -> Registry:
    return Registry(
        engines={"postgres": PostgresEngine},
        stores={"filesystem": filesystem_store, "s3": s3_store},
        runtimes=installed().runtimes,
    )


def tooling() -> Tooling:
    ((kind, settings),) = runtime_for_tests().items()
    return Tooling(runtime=installed().runtime(kind, settings))


def working_databases(scratch: Path) -> WorkingDatabases:
    return PostgresEngine().working(scratch, tooling(), "18")


def build(
    source: ScratchSource,
    tmp_path: Path,
    *,
    spec: str = SPEC,
    stages: tuple[Stage, ...] = tuple(Stage),
    options: PlanOptions | None = None,
    resume: Generation | None = None,
) -> RunResult:
    parsed = parse_spec(
        spec.replace("CONNECTION", json.dumps(dict(source.connection))).replace(
            "STORE", str(tmp_path / "store")
        )
        + f"\nruntime: {json.dumps(runtime_for_tests())}\n"
    )
    with PostgresEngine().connect(source.connection) as session:
        lock = CatalogLock.of(session.catalog())
    run_options = RunOptions(
        stages=stages,
        work=tmp_path / "work",
        resume=resume,
        plan=options or PlanOptions(),
    )
    return Run(parsed, lock, registry(), run_options).execute()


def test_fallbacks_hooks_and_partition_references(source: PostgresScratch, tmp_path: Path) -> None:
    result = build(source, tmp_path)
    assert not result.failed(), result.verification
    (summary,) = result.images
    archive = next(a for a in summary.archives if a.format is ImageFormat.LOGICAL)
    image, _ = unpack(tmp_path / "store" / archive.key, tmp_path / "unpacked")
    working = working_databases(tmp_path / "check")
    with working.restore(image, ImageFormat.LOGICAL, tmp_path / "check" / "db") as restored:
        parents = TableName.of(source.database, "public", "parent")
        children = TableName.of(source.database, "public", "child")
        assert restored.counts([parents, children]) == {parents: 2, children: 2}
        # Children 1 and 2 are chosen; parents are not followed, so stubs stand in.
        assert set(restored.text_values(ColumnRef(table=parents, column=ColumnName("born")))) == {
            "1970-01-01"
        }
        # Child 1 is a kind 'x' row whose other parent (7) does not exist: nulled.
        assert set(
            restored.text_values(ColumnRef(table=children, column=ColumnName("other_id")))
        ) == {"3"}
        assert set(restored.text_values(ColumnRef(table=children, column=ColumnName("label")))) == {
            "done"
        }
        with pytest.raises(EngineError, match=r"running an assertion failed: \[42703\b"):
            restored.failing_rows("SELECT nope FROM public.child")
        scanning = rf"scanning {re.escape(source.database)}\.public\.child\.nope failed"
        with pytest.raises(EngineError, match=scanning):
            list(restored.text_values(ColumnRef(table=children, column=ColumnName("nope"))))


LEADS = """
CREATE TABLE public.leads (id integer PRIMARY KEY, payload jsonb, raw text, notes text);
INSERT INTO public.leads VALUES
    (1, '{"Email": "Alice@Example.NET", "Phone": "(217) 555-1234", "Pad": "PAD"}',
        '{"Contact":{"Email":"alice@example.net"}}',
        'Call 2175551234 or mail ALICE@EXAMPLE.NET about order 123456789012.'
        ' Card 4111 1111 1111 1111, SSN 123-45-6789.'),
    (2, NULL, 'not json', NULL);
"""

LEADS_RULES = """anonymize:
  leads:
    payload:
      paths:
        $.Email:
          faker: email
        $.Phone:
          faker: phone_number
    raw:
      paths:
        $.Contact.Email:
          faker: email
    notes:
      scrub: [email, phone_number, credit_card, national_id]
"""


def test_paths_and_scrub_rewrite_values_inside_documents(
    source: PostgresScratch, tmp_path: Path
) -> None:
    # The padding makes the document longer than a B-tree index entry can be.
    source.execute(trusted(LEADS.replace("PAD", "x" * 4000)))
    spec = SPEC.replace('    r: "id = 1"\n', '    r: "id = 1"\n    leads: "id > 0"\n').replace(
        "anonymize:\n", LEADS_RULES
    )
    result = build(source, tmp_path, spec=spec)
    assert not result.failed(), result.verification
    (summary,) = result.images
    archive = next(a for a in summary.archives if a.format is ImageFormat.LOGICAL)
    image, _ = unpack(tmp_path / "store" / archive.key, tmp_path / "unpacked")
    working = working_databases(tmp_path / "check")
    with working.restore(image, ImageFormat.LOGICAL, tmp_path / "check" / "db") as restored:
        leads = TableName.of(source.database, "public", "leads")
        (payload,) = restored.text_values(ColumnRef(table=leads, column=ColumnName("payload")))
        document = json.loads(str(payload))
        assert document["Pad"] == "x" * 4000
        assert document["Email"].endswith(("@example.com", "@example.net", "@example.org"))
        assert re.fullmatch(r"\([2-9]\d\d\) 555-01\d\d", document["Phone"])
        raws = set(restored.text_values(ColumnRef(table=leads, column=ColumnName("raw"))))
        assert "not json" in raws
        (raw,) = raws - {"not json"}
        # The same person, written in another case in another column, gets the same fake.
        assert json.loads(str(raw))["Contact"]["Email"] == document["Email"]
        # Free text keeps its words, and the same person gets the same fakes.
        (notes,) = restored.text_values(ColumnRef(table=leads, column=ColumnName("notes")))
        digits = re.sub(r"\D", "", document["Phone"])
        start = f"Call {digits} or mail {document['Email'].upper()} about order 123456789012."
        rest = str(notes).removeprefix(start)
        assert re.fullmatch(r" Card \d{4} \d{4} \d{4} \d{4}, SSN 000-\d\d-\d{4}\.", rest), notes


def test_images_go_to_s3(source: PostgresScratch, tmp_path: Path) -> None:
    endpoint = os.environ.get("DATADOUBLE_TEST_S3_ENDPOINT")
    if not endpoint:
        pytest.skip("no S3 endpoint; run in the Compose default group")
    bucket = f"dd-{uuid.uuid4().hex[:12]}"
    store = s3_store({"bucket": bucket, "endpoint_url": endpoint})
    assert isinstance(store, S3Store)
    store.client.create_bucket(Bucket=bucket)
    spec = SPEC.replace(
        "  - filesystem:\n      path: STORE",
        f"  - s3:\n      bucket: {bucket}\n      prefix: golden\n      endpoint_url: '{endpoint}'",
    )
    result = build(source, tmp_path, spec=spec)
    assert not result.failed()
    (summary,) = result.images
    assert result.stored == (f"s3://{bucket}/golden/{summary.identity.summary_key()}",)
    keys = store.list("golden/")
    assert f"golden/{summary.identity.summary_key()}" in keys
    assert len(keys) == 4


def test_failing_hooks_name_objects_not_values(source: PostgresScratch, tmp_path: Path) -> None:
    broken = SPEC.replace(
        "UPDATE public.child SET label = 'done'", "UPDATE public.parent SET name = NULL"
    )
    with pytest.raises(EngineError) as caught:
        build(source, tmp_path, spec=broken)
    assert str(caught.value) == (
        "an after_transform hook failed: [23502 not_null_violation] null value in column"
        ' "name" of relation "parent" violates not-null constraint (schema public, table parent,'
        " column name) (a NOT NULL column was given NULL)"
    )
    before = SPEC.replace("SELECT 1", "SELEKT 1")
    with pytest.raises(EngineError, match=r"a before_load hook failed: \[42601 syntax_error\]"):
        build(source, tmp_path / "again", spec=before)


def test_bad_seeds_fail_in_both_strategies(source: PostgresScratch, tmp_path: Path) -> None:
    bad = SPEC.replace('"id <= 2"', '"nope <= 2"')
    table = rf"{re.escape(source.database)}\.public\.\w+"
    for strategy in (Strategy.NESTED, Strategy.KEYS):
        with pytest.raises(EngineError, match=rf"(extracting|reading keys of) {table} failed"):
            build(
                source,
                tmp_path / str(strategy),
                spec=bad,
                stages=(Stage.PLAN, Stage.EXTRACT),
                options=PlanOptions(strategy=strategy),
            )


def test_schema_changes_after_planning_are_caught(source: PostgresScratch, tmp_path: Path) -> None:
    planned = build(source, tmp_path, stages=(Stage.PLAN,))
    source.add_column("late")
    with pytest.raises(EngineError, match="schema changed between planning and the snapshot"):
        build(source, tmp_path, stages=(Stage.EXTRACT,), resume=planned.generation)


def test_excluded_parents_are_nulled(source: PostgresScratch, tmp_path: Path) -> None:
    spec = (
        SPEC.replace('tables: ["items"]', 'tables: ["items", "parent"]')
        .replace(
            "child.parent_id -> parent:\n      on_missing: stub",
            "child.parent_id -> parent:\n      on_missing: null",
        )
        .replace("  parent:\n    name:\n      faker: first_name\n", "")
    )
    result = build(source, tmp_path, spec=spec)
    assert not result.failed(), result.verification


def test_corrupt_extracts_fail_to_load(source: PostgresScratch, tmp_path: Path) -> None:
    spec = SPEC.replace('exclude:\n  tables: ["items"]\n', "")
    extracted = build(source, tmp_path, spec=spec, stages=(Stage.PLAN, Stage.EXTRACT))
    data = tmp_path / "work" / "scratch" / extracted.generation / "extract" / "data" / "app"
    for file in data.glob("*.copy"):
        file.write_text("not\ta\trow\tat\tall\n", encoding="utf-8")
    table = rf"{re.escape(source.database)}\.public\.\w+"
    with pytest.raises(EngineError, match=rf"loading {table} failed: \[22P02\b"):
        build(source, tmp_path, spec=spec, stages=(Stage.LOAD,), resume=extracted.generation)


def test_closed_connections(source: PostgresScratch) -> None:
    with PostgresEngine().connect(source.connection) as session:
        assert isinstance(session, PostgresSession)
        session.connection.close()
        with pytest.raises(EngineError, match="reading the catalog failed"):
            session.catalog()
        with (
            pytest.raises(EngineError, match="reading the snapshot failed"),
            session.snapshot(dt.datetime.now(tz=dt.UTC)),
        ):
            pass


def test_snapshot_reads(source: PostgresScratch) -> None:
    with (
        PostgresEngine().connect(source.connection) as session,
        session.snapshot(dt.datetime.now(tz=dt.UTC)) as snapshot,
    ):
        child = TableName.of(source.database, "public", "child")
        assert len(list(snapshot.project(child, AllRows(), (ColumnName("id"),)))) == 3
        failed = rf"reading keys of {re.escape(source.database)}\.public\.child failed"
        with pytest.raises(EngineError, match=failed):
            snapshot.project(child, Predicate("nope = 1"), (ColumnName("id"),))


def test_bad_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DD_BAD_DSN", "postgresql://nobody:wrong@postgres:5432/nowhere")
    with (
        pytest.raises(EngineError, match=r"connecting to the source failed"),
        PostgresEngine().connect({"dsn": {"env": "DD_BAD_DSN"}}),
    ):
        pass


def test_working_failures(source: PostgresScratch, tmp_path: Path) -> None:
    loaded = build(source, tmp_path, stages=(Stage.PLAN, Stage.EXTRACT, Stage.LOAD))
    work = tmp_path / "work" / "scratch" / loaded.generation
    plan = Plan.model_validate_json((work / "plan" / "plan.json").read_bytes())
    working = working_databases(work / "scratch")
    missing = PlannedRule(
        column=ColumnRef(
            table=TableName.of(source.database, "public", "child"), column=ColumnName("nope")
        ),
        kind=ColumnKind.TEXT,
        type="text",
        rule=HashRule(hash=HashOptions()),
    )
    transformation = Transformation((missing,), lambda _rule, _values: {}, ())
    with pytest.raises(EngineError, match="cannot copy missing"):
        working.transform(plan.groups[0], work / "missing", tmp_path / "t1", transformation)
    with pytest.raises(
        EngineError, match=rf"reading {re.escape(source.database)}\.public\.child\.nope failed"
    ):
        working.transform(
            plan.groups[0], work / "load" / "all" / "db", tmp_path / "t2", transformation
        )
    # A chunk key the table lacks fails while the table is split into chunks.
    blank = missing.model_copy(update={"rule": NullRule(null=NullOptions())})
    split = Transformation(
        (blank,), lambda _rule, _values: {}, (), keys={blank.column.table: ColumnName("nope")}
    )
    with pytest.raises(
        EngineError, match=rf"splitting {re.escape(source.database)}\.public\.child failed"
    ):
        working.transform(plan.groups[0], work / "load" / "all" / "db", tmp_path / "t3", split)


def test_clusters(tmp_path: Path) -> None:
    tools = Tools(tooling().runtime, default_image("18"), tmp_path / "home")
    cluster = Cluster(tools, tmp_path / "db" / "pgdata", tmp_path / "db")
    cluster.initialize()
    with cluster.running():
        cluster.create_database("postgres")
        cluster.create_database("other")
        with cluster.connect("other") as connection:
            assert connection.execute("SELECT 1").fetchone() == (1,)


@contextmanager
def served_like_a_consumer(tools: Tools, image: Path) -> Generator[Server]:
    """A server on the image's data directory, started by the official image's own entrypoint."""
    container = Container(
        image=tools.image,
        command=("docker-entrypoint.sh", "postgres"),
        owner=image,
        mounts=(image,),
        env={"PGDATA": str(image / "pgdata")},
        port=5432,
        ready=("pg_isready", "--host=127.0.0.1"),
    )
    with tools.runtime.serve(container) as server:
        yield server


def test_images_get_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    working = working_databases(tmp_path / "scratch")
    assert isinstance(working, Accounts)
    tools = Tools(tooling().runtime, default_image("18"), tmp_path / "home")
    image = tmp_path / "image"
    Cluster(tools, image / "pgdata", image).initialize()
    first, second, reading = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    working.add_accounts(image, [Account("copyadmin", first), Account("reports", reading)])
    cluster = Cluster(tools, image / "pgdata", image)
    with cluster.running():
        cluster.create_database("shop")
        with cluster.connect("shop") as connection:
            connection.execute("CREATE SCHEMA store")
            connection.execute("CREATE TABLE store.items (id serial PRIMARY KEY)")
            connection.execute("INSERT INTO store.items DEFAULT VALUES")
            connection.execute("CREATE VIEW store.item_ids AS SELECT id FROM store.items")
    # Giving them again resets the password, leaves exactly the declared privileges,
    # and the image's pg_hba.conf keeps one password rule.
    read = Account("reports", reading, AccountPrivileges.READ)
    working.add_accounts(image, [Account("copyadmin", second), read])
    hba = (image / "pgdata" / "pg_hba.conf").read_text("utf-8")
    assert hba.splitlines().count("host all all all scram-sha-256") == 1
    with served_like_a_consumer(tools, image) as server:
        endpoint = server.endpoint

        def login(
            user: str, password: str, dbname: str = "postgres"
        ) -> psycopg.Connection[tuple[object, ...]]:
            conninfo = make_conninfo(
                host=endpoint.host, port=str(endpoint.port), dbname=dbname, user=user
            )
            return psycopg.connect(conninfo, password=password, autocommit=True)

        with pytest.raises(psycopg.OperationalError):
            login("copyadmin", first)
        with login("copyadmin", second) as connection:
            row = connection.execute(
                "SELECT rolname, rolcanlogin, rolsuper, left(rolpassword, 14)"
                " FROM pg_authid WHERE rolname IN ('copyadmin', 'reports') ORDER BY rolname"
            ).fetchall()
            assert row == [
                ("copyadmin", True, True, "SCRAM-SHA-256$"),
                ("reports", True, False, "SCRAM-SHA-256$"),
            ]
        with login("copyadmin", second, "shop") as connection:
            connection.execute("INSERT INTO store.items DEFAULT VALUES")
        with login("reports", reading, "shop") as connection:
            assert connection.execute("SELECT id FROM store.item_ids").fetchall() == [(1,), (2,)]
            assert connection.execute("SELECT last_value FROM store.items_id_seq").fetchone()
            for statement in (
                "INSERT INTO store.items DEFAULT VALUES",
                "CREATE TABLE store.more (id int)",
                "CREATE TABLE more (id int)",
                "CREATE ROLE other",
                # Unlike pg_read_all_data, no password hashes.
                "SELECT rolpassword FROM pg_authid",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(statement)
    with pytest.raises(EngineError, match="giving the image the account 'pg_reserved' failed"):
        working.add_accounts(image, [Account("pg_reserved", first)])
    monkeypatch.setattr(postgres_working, "_SCRAM", "SCRAM-SHA-1$")
    with pytest.raises(EngineError, match="checking the image's account 'reports' failed"):
        working.add_accounts(image, [read])
    monkeypatch.undo()
    nowhere = "host=127.0.0.1 port=1 dbname=postgres user=copyadmin connect_timeout=2"

    def unreachable(**_: str) -> str:
        return nowhere

    monkeypatch.setattr(postgres_working, "make_conninfo", unreachable)
    with pytest.raises(EngineError, match="logging in with the image's account 'copyadmin'"):
        working.add_accounts(image, [Account("copyadmin", first)])


# Three databases on one server, as an application spread across them keeps
# them: customers and their addresses in the first, another set of customers
# and their invoices in the second, orders in the third. Both customer tables
# are public.customers, so only their database tells them apart.
DATABASES_SCHEMA = {
    "a": """
CREATE TABLE public.customers (id integer PRIMARY KEY, email text NOT NULL);
CREATE TABLE public.addresses (
    id integer PRIMARY KEY, customer_id integer NOT NULL REFERENCES public.customers, line text
);
INSERT INTO public.customers VALUES (1, 'ann@shop.test'), (2, 'bo@shop.test'), (3, 'cy@x.test');
INSERT INTO public.addresses VALUES (10, 1, 'one'), (11, 2, 'two'), (12, 3, 'three');
CREATE VIEW public.emails AS SELECT email FROM public.customers;
""",
    "b": """
CREATE SCHEMA billing;
CREATE TABLE public.customers (id integer PRIMARY KEY, email text NOT NULL);
CREATE TABLE billing.invoices (
    id integer PRIMARY KEY, customer_id integer NOT NULL REFERENCES public.customers, amount int,
    referred_by integer REFERENCES public.customers
);
INSERT INTO public.customers VALUES (1, 'dee@pay.test'), (2, 'ed@pay.test');
INSERT INTO billing.invoices VALUES (20, 1, 5, 2), (21, 1, 6, NULL), (22, 2, 7, 1);
CREATE VIEW public.emails AS SELECT email FROM public.customers;
""",
    "c": """
CREATE TABLE public.orders (id integer PRIMARY KEY, note text);
INSERT INTO public.orders VALUES (30, 'x'), (31, 'y');
""",
}

DATABASES_SPEC = """
name: scratch
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: VARIABLE
      databases: ["PREFIX_*"]
subset:
  unselected: none
  seeds:
    PREFIX_a.public.customers: "id <= 2"
    PREFIX_b.public.customers: "id = 1"
    orders: "true"
  follow:
    down:
      - PREFIX_a.public.customers -> addresses
      - PREFIX_b.public.customers -> invoices.customer_id
  edges:
    invoices.referred_by -> PREFIX_b.public.customers:
      on_missing: null
hooks:
  after_transform:
    - sql: "UPDATE public.addresses SET line = 'moved'"
anonymize:
  PREFIX_a.public.customers:
    email:
      faker: email
  PREFIX_b.public.customers:
    email:
      faker: email
verify:
  assertions:
    - name: addresses moved
      sql: "SELECT 1 FROM public.addresses WHERE line <> 'moved'"
store:
  - filesystem:
      path: STORE
"""


@pytest.fixture
def databases() -> Generator[tuple[str, str]]:
    """Three scratch databases, ``<prefix>_a`` to ``_c``; the prefix and a DSN variable.

    The DSN names the server's own database, which is not read, so the first
    database read is the default.
    """
    admin = os.environ[DSN_VARIABLE]
    prefix = f"dd_many_{uuid.uuid4().hex[:8]}"
    variable = f"DD_{prefix.upper()}"
    os.environ[variable] = admin
    try:
        for suffix, schema in DATABASES_SCHEMA.items():
            name = f"{prefix}_{suffix}"
            with psycopg.connect(admin, autocommit=True) as connection:
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            with psycopg.connect(make_conninfo(admin, dbname=name), autocommit=True) as connection:
                connection.execute(trusted(schema))
        yield prefix, variable
    finally:
        os.environ.pop(variable, None)
        with psycopg.connect(admin, autocommit=True) as connection:
            for suffix in "abcd":
                dropped = sql.Identifier(f"{prefix}_{suffix}")
                connection.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(dropped)
                )


def databases_spec(prefix: str, variable: str, tmp_path: Path, spec: str = DATABASES_SPEC) -> Spec:
    return parse_spec(
        spec.replace("PREFIX", prefix)
        .replace("VARIABLE", variable)
        .replace("STORE", str(tmp_path / "store"))
        + f"\nruntime: {json.dumps(runtime_for_tests())}\n"
    )


def test_several_databases_build_one_image(databases: tuple[str, str], tmp_path: Path) -> None:
    prefix, variable = databases
    a, b, c = (f"{prefix}_{suffix}" for suffix in "abc")
    spec = databases_spec(prefix, variable, tmp_path)
    with PostgresEngine().connect(spec.working.connection) as session:
        assert isinstance(session, PostgresSession)
        assert (tuple(session.connections), session.default) == ((a, b, c), a)
        lock = CatalogLock.of(session.catalog())
    # Each database's objects, named with it, depend only on its own tables.
    assert {
        str(item.ref): {str(edge) for edge in item.depends_on} for item in lock.catalog.objects
    } == {
        f"view {a}.public.emails": {f"table {a}.public.customers"},
        f"view {b}.public.emails": {f"table {b}.public.customers"},
    }
    options = RunOptions(stages=tuple(Stage), work=tmp_path / "work")
    result = Run(spec, lock, registry(), options).execute()
    assert not result.failed(), result.verification
    manifest = tmp_path / "work" / "scratch" / result.generation / "extract" / "manifest.json"
    (read,) = json.loads(manifest.read_text())["outputs"]["sources"]
    extracted = read["result"]
    assert extracted["snapshot"] == ""
    assert set(extracted["snapshots"]) == {a, b, c}
    tables = {
        name: TableName.of(*name.split("."))
        for name in (
            f"{a}.public.customers",
            f"{a}.public.addresses",
            f"{b}.public.customers",
            f"{b}.billing.invoices",
            f"{c}.public.orders",
        )
    }
    (summary,) = result.images
    working = working_databases(tmp_path / "check")
    for archive in summary.archives:
        image, _ = unpack(tmp_path / "store" / archive.key, tmp_path / f"unpacked-{archive.format}")
        with working.restore(image, archive.format, tmp_path / f"r-{archive.format}") as restored:
            counts = restored.counts(tables.values())
            assert {str(table): rows for table, rows in counts.items()} == {
                f"{a}.public.customers": 2,
                f"{a}.public.addresses": 2,
                f"{b}.public.customers": 1,
                f"{b}.billing.invoices": 2,
                f"{c}.public.orders": 2,
            }
            # Spec SQL that names no table runs in the default database.
            assert restored.failing_rows("SELECT 1 FROM public.addresses") == 2
            # Invoice 20 was referred by customer 2, who is not copied: nulled.
            referred = ColumnRef(
                table=tables[f"{b}.billing.invoices"], column=ColumnName("referred_by")
            )
            assert set(restored.text_values(referred)) == set()
            emails = ColumnRef(table=tables[f"{b}.public.customers"], column=ColumnName("email"))
            assert "dee@pay.test" not in set(restored.text_values(emails))


def test_names_across_databases(databases: tuple[str, str], tmp_path: Path) -> None:
    prefix, variable = databases
    a, c = f"{prefix}_a", f"{prefix}_c"
    plan_only = RunOptions(stages=(Stage.PLAN,), work=tmp_path / "work")
    spec = databases_spec(prefix, variable, tmp_path)
    with PostgresEngine().connect(spec.working.connection) as session:
        lock = CatalogLock.of(session.catalog())
    # A name two databases share fails, naming both; a virtual reference
    # between databases cannot be read in one query.
    broken = databases_spec(
        prefix,
        variable,
        tmp_path,
        DATABASES_SPEC.replace(
            '    orders: "true"\n', '    orders: "true"\n    customers: "true"\n'
        ).replace(
            "  follow:\n",
            "  virtual_fks: {orders.id -> PREFIX_a.public.customers: {}}\n  follow:\n",
        ),
    )
    with pytest.raises(PlanError) as caught:
        Run(broken, lock, registry(), plan_only).execute()
    problems = caught.value.problems
    assert (
        f"table 'customers' is ambiguous: it matches {a}.public.customers,"
        f" {prefix}_b.public.customers; qualify it"
    ) in problems
    assert (
        f"virtual reference 'orders.id -> {a}.public.customers' joins {c} and {a},"
        " which one postgres query cannot read together"
    ) in problems
    # A new database the pattern matches is new tables to strict mode.
    admin = os.environ[DSN_VARIABLE]
    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(f"{prefix}_d")))
    with psycopg.connect(make_conninfo(admin, dbname=f"{prefix}_d"), autocommit=True) as connection:
        connection.execute("CREATE TABLE public.extra (id integer PRIMARY KEY)")
    with pytest.raises(PlanError) as caught:
        Run(spec, lock, registry(), plan_only).execute()
    assert caught.value.strict is not None
    assert {(f.difference, f.object) for f in caught.value.strict.findings} == {
        (Difference.NEW_TABLE, f"{prefix}_d.public.extra")
    }


def test_listing_databases_fails_on_a_closed_connection(source: PostgresScratch) -> None:
    with PostgresEngine().connect(source.connection) as session:
        assert isinstance(session, PostgresSession)
        session.connection.close()
        with pytest.raises(EngineError, match="listing the databases failed"):
            list_databases(session.connection)


def test_dropping_an_object_fails_on_a_closed_connection(source: PostgresScratch) -> None:
    unused = ObjectRef(
        kind=ObjectKind.FUNCTION,
        namespace=(source.database, "public"),
        name="unused",
        signature="()",
    )
    objects = (SourceObject(ref=unused, fingerprint=definition_fingerprint("RETURN 1")),)
    group = PlannedGroup(
        name=GroupName("billing"),
        tables=(),
        requires=(),
        omitted_references=(),
        fixups=(),
        standalone=True,
    )
    with PostgresEngine().connect(source.connection) as session:
        assert isinstance(session, PostgresSession)
        session.connection.close()
        with pytest.raises(EngineError, match=r"dropping function .*\.public\.unused\(\) failed"):
            postgres_working.drop_outside(session.connection, objects, group, source.database)


# A slice of one schema: billing's invoices refer to shop's customers, a
# trigger on them calls a function in audit, and applications call a public
# function. A standalone billing image pulls all of that in, and nothing else.
SLICE_SCHEMA = """
CREATE SCHEMA shop;
CREATE SCHEMA billing;
CREATE SCHEMA audit;
CREATE TABLE billing.teams (id integer PRIMARY KEY);
CREATE TABLE billing.clerks (id integer PRIMARY KEY, team_id integer REFERENCES billing.teams);
CREATE TABLE shop.customers (
    id integer PRIMARY KEY, email text NOT NULL, manager_id integer REFERENCES billing.clerks
);
CREATE VIEW shop.emails AS SELECT email FROM shop.customers;
CREATE TABLE billing.invoices (
    id integer PRIMARY KEY, customer_id integer NOT NULL REFERENCES shop.customers, amount int
);
CREATE TABLE audit.entries (id serial PRIMARY KEY, invoice_id integer);
CREATE FUNCTION audit.record() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO audit.entries (invoice_id) VALUES (NEW.id);
    RETURN NEW;
END $$;
CREATE TRIGGER invoices_audit AFTER INSERT ON billing.invoices
    FOR EACH ROW EXECUTE FUNCTION audit.record();
CREATE FUNCTION public.greet(name text) RETURNS text LANGUAGE sql IMMUTABLE RETURN 'hello ' || name;
CREATE FUNCTION public.unused() RETURNS integer LANGUAGE sql IMMUTABLE RETURN 1;
-- An expression index and a row-level security policy call functions the
-- table therefore needs, though nothing else names them.
CREATE FUNCTION shop.cents(amount integer) RETURNS integer LANGUAGE sql IMMUTABLE
    RETURN amount * 100;
CREATE INDEX invoices_cents ON billing.invoices (shop.cents(amount));
CREATE FUNCTION shop.visible(customer integer) RETURNS boolean LANGUAGE sql STABLE
    RETURN customer > 0;
ALTER TABLE billing.invoices ENABLE ROW LEVEL SECURITY;
CREATE POLICY invoices_visible ON billing.invoices USING (shop.visible(customer_id));
-- A policy reading another table brings that table, without rows; a view's
-- INSTEAD OF trigger comes with the view.
CREATE TABLE shop.blocked (customer_id integer PRIMARY KEY);
CREATE POLICY invoices_unblocked ON billing.invoices USING (
    NOT EXISTS (SELECT 1 FROM shop.blocked b WHERE b.customer_id = invoices.customer_id));
CREATE VIEW shop.recent AS SELECT id, email FROM shop.customers;
CREATE FUNCTION shop.recent_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO shop.customers (id, email) VALUES (NEW.id, NEW.email);
    RETURN NEW;
END $$;
CREATE TRIGGER recent_write INSTEAD OF INSERT ON shop.recent
    FOR EACH ROW EXECUTE FUNCTION shop.recent_insert();
-- Nothing reaches a domain, an enum, or a view and its INSTEAD OF trigger,
-- so the standalone image drops them, the trigger before its view.
CREATE DOMAIN public.positive AS integer CHECK (VALUE > 0);
CREATE TYPE public.mood AS ENUM ('calm', 'cross');
CREATE VIEW public.stale AS SELECT 1 AS id;
CREATE FUNCTION public.stale_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RETURN NULL;
END $$;
CREATE TRIGGER stale_write INSTEAD OF INSERT ON public.stale
    FOR EACH ROW EXECUTE FUNCTION public.stale_insert();
INSERT INTO billing.teams VALUES (1), (2);
INSERT INTO billing.clerks VALUES (1, 1), (2, 2);
INSERT INTO shop.customers VALUES
    (1, 'ann@shop.test', 1), (2, 'bo@shop.test', NULL), (3, 'cy@x.test', 2);
INSERT INTO billing.invoices VALUES (10, 1, 5), (11, 2, 6);
"""

SLICE_SPEC = """
name: scratch
sources:
  app:
    engine: postgres
    connection: CONNECTION
exclude:
  tables: [items]
objects:
  functions: [public.greet]
subset:
  unselected: none
  seeds:
    invoices: "true"
    clerks: "id = 1"
images:
  billing:
    include:
      tables: ["billing.*"]
      functions: ["billing.*"]
      views: ["billing.*"]
      triggers: ["billing.*"]
      types: ["billing.*"]
      sequences: ["billing.*"]
      events: ["billing.*"]
    standalone: true ROWS
  rest:
    include:
      tables: ["shop.*", "audit.*"]
      functions: ["shop.*", "audit.*"]
      views: ["shop.*", "audit.*"]
      triggers: ["shop.*", "audit.*"]
      types: ["shop.*", "audit.*"]
      sequences: ["shop.*", "audit.*"]
      events: ["shop.*", "audit.*"]
    requires: [billing]
anonymize:
  customers:
    email:
      faker: email
store:
  - filesystem:
      path: STORE
"""

SLICE_CHECKS = {
    "SELECT 1 FROM pg_catalog.pg_proc"
    " WHERE pronamespace::regnamespace::text IN ('public', 'audit')": 2,
    "SELECT 1 FROM pg_catalog.pg_proc WHERE proname = 'unused'": 0,
    "SELECT 1 FROM pg_catalog.pg_proc WHERE pronamespace::regnamespace::text = 'shop'": 3,
    "SELECT 1 FROM pg_catalog.pg_indexes WHERE indexname = 'invoices_cents'": 1,
    "SELECT 1 FROM pg_catalog.pg_policies WHERE tablename = 'invoices'": 2,
    "SELECT 1 FROM pg_catalog.pg_trigger WHERE tgname = 'recent_write'": 1,
    "SELECT 1 FROM shop.blocked": 0,
    "SELECT 1 FROM pg_catalog.pg_trigger WHERE tgname = 'invoices_audit'": 1,
    "SELECT 1 FROM pg_catalog.pg_views WHERE viewname = 'emails'": 1,
    "SELECT 1 FROM pg_catalog.pg_type WHERE typname IN ('positive', 'mood')": 0,
    "SELECT 1 FROM pg_catalog.pg_views WHERE viewname = 'stale'": 0,
    "SELECT 1 FROM pg_catalog.pg_trigger WHERE tgname = 'stale_write'": 0,
    "SELECT 1 WHERE public.greet('x') <> 'hello x'": 0,
    "SELECT 1 FROM pg_catalog.pg_constraint WHERE contype = 'f'": 3,
}


@pytest.mark.parametrize(
    ("rows", "customers"),
    [("", 2), ("\n    rows:\n      customers: all", 3)],
    ids=["referenced", "all"],
)
def test_a_standalone_slice_holds_its_closure(tmp_path: Path, rows: str, customers: int) -> None:
    # Every customer brings its manager, a clerk of the slice's own, and the
    # clerk's team: own tables that gain rows bring their parents too.
    clerks = customers - 1
    with scratch() as made:
        made.execute(trusted(SLICE_SCHEMA))
        spec = SLICE_SPEC.replace("ROWS", rows)
        planned = build(made, tmp_path, spec=spec, stages=(Stage.PLAN,))
        assert any(
            "audit.entries is reached only through objects or policies" in w
            for w in planned.warnings
        )
        result = build(made, tmp_path, spec=spec, resume=planned.generation)
        assert not result.failed(), result.verification
        billing = next(s for s in result.images if s.identity.group == "billing")
        tables = {
            name: TableName.of(made.database, *name.split("."))
            for name in (
                "billing.invoices",
                "billing.clerks",
                "billing.teams",
                "shop.customers",
                "audit.entries",
            )
        }
        working = working_databases(tmp_path / "check")
        for archive in billing.archives:
            image, _ = unpack(tmp_path / "store" / archive.key, tmp_path / f"u-{archive.format}")
            with working.restore(image, archive.format, tmp_path / f"r-{archive.format}") as found:
                counts = found.counts(tables.values())
                assert {str(t).split(".", 1)[1]: n for t, n in counts.items()} == {
                    "billing.invoices": 2,
                    "billing.clerks": clerks,
                    "billing.teams": clerks,
                    "shop.customers": customers,
                    "audit.entries": 0,
                }
                for query, expected in SLICE_CHECKS.items():
                    assert found.failing_rows(query) == expected, query
                # Only the closure's tables are there.
                assert (
                    found.failing_rows(
                        "SELECT 1 FROM pg_catalog.pg_tables"
                        " WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
                    )
                    == 6
                )


def test_a_dependency_the_catalog_lacks_stops_a_standalone_load(tmp_path: Path) -> None:
    with scratch() as made:
        made.execute(trusted(SLICE_SCHEMA))
        # Aggregates are not in the catalog, so nothing keeps the function this one uses.
        made.execute(
            trusted(
                "CREATE FUNCTION public.add_up(a integer, b integer) RETURNS integer"
                " LANGUAGE sql IMMUTABLE RETURN a + b;"
                " CREATE AGGREGATE public.total(integer) (sfunc = public.add_up, stype = integer)"
            )
        )
        with pytest.raises(EngineError) as caught:
            build(made, tmp_path, spec=SLICE_SPEC.replace("ROWS", ""))
        assert str(caught.value).startswith(
            f"dropping function {made.database}.public.add_up(a integer, b integer), which "
            "the closure of group 'billing' lacks, failed: something outside the closure, "
            "perhaps not in the catalog, depends on it ("
        )
        assert str(caught.value).endswith(
            "); declare function public.add_up in the group's `objects` to keep it"
        )


def test_generated_columns_name_their_sources(source: PostgresScratch) -> None:
    source.execute(
        trusted(
            "ALTER TABLE public.child ADD COLUMN shout text"
            " GENERATED ALWAYS AS (upper(label)) STORED"
        )
    )
    with PostgresEngine().connect(source.connection) as session:
        catalog = session.catalog()
    child = next(t for t in catalog.tables if t.name.name.lower() == "child")
    columns = {column.name.lower(): column for column in child.columns}
    sources = columns["shout"].generated_from
    assert sources is not None
    assert [source.lower() for source in sources] == ["label"]
    assert columns["label"].generated_from is None


CANARY_SPEC = """
name: canary
sources:
  app:
    engine: postgres
    connection: CONNECTION
subset:
  unselected: all
hooks:
  before_load:
    - sql: "ALTER SYSTEM SET work_mem = '7MB'"
anonymize:
  people:
    email:
      hash: {}
    note:
      null: {}
"""

CANARY_SCHEMA = """
CREATE TABLE people (
    id serial PRIMARY KEY,
    email text COLLATE "C",
    note text,
    position integer,
    doubled integer GENERATED ALWAYS AS (position * 2) STORED
);
CREATE TABLE visits (id integer, at date NOT NULL) PARTITION BY RANGE (at);
CREATE TABLE visits_2026 PARTITION OF visits FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
CREATE TABLE audit (person_id integer);
CREATE VIEW people_ids AS SELECT id FROM people;
CREATE FUNCTION twice(n integer) RETURNS integer LANGUAGE sql IMMUTABLE RETURN n * 2;
CREATE FUNCTION remember() RETURNS trigger LANGUAGE plpgsql AS
    $$BEGIN INSERT INTO audit VALUES (NEW.id); RETURN NEW; END$$;
CREATE TRIGGER people_added AFTER INSERT ON people FOR EACH ROW EXECUTE FUNCTION remember();
INSERT INTO visits VALUES (1, '2026-05-01');
"""


COLLATED = """
SELECT 1 FROM pg_attribute WHERE attrelid = 'people'::regclass AND attname = 'email'
AND attcollation = 'pg_catalog."C"'::regcollation
"""


def test_physical_images_hold_no_replaced_value_and_keep_the_schema(tmp_path: Path) -> None:
    """A physical image is built on a clean cluster, so no file holds an old value."""
    canary = f"canary-{uuid.uuid4().hex}"
    with scratch() as made:
        assert isinstance(made, PostgresScratch)
        made.execute(sql.SQL(CANARY_SCHEMA))
        for number in range(50):
            made.execute(
                sql.SQL("INSERT INTO people (email, note, position) VALUES ({}, {}, {})").format(
                    f"{canary}-{number}@example.com",
                    f"{canary} {secrets.token_hex(2000)}",
                    number,
                )
            )
        result = build(made, tmp_path, spec=CANARY_SPEC, stages=tuple(Stage)[:6])
        assert not result.failed(), result.verification
        (summary,) = result.images
        package = tmp_path / "work" / "canary" / result.generation / "package" / "all"
        images: dict[ImageFormat, Path] = {}
        for archive in summary.archives:
            images[archive.format], _ = unpack(
                package / archive.key.rsplit("/", 1)[1], tmp_path / f"image-{archive.format}"
            )
            leaked = files_holding(images[archive.format], canary)
            assert not leaked, (archive.format, leaked)
        with working_databases(tmp_path / "check").restore(
            images[ImageFormat.PHYSICAL], ImageFormat.PHYSICAL, tmp_path / "restored"
        ) as restored:
            for query, rows in (
                ("SELECT 1 FROM people_ids", 50),
                ("SELECT 1 FROM people WHERE note IS NULL AND doubled = position * 2", 50),
                ("SELECT 1 FROM visits", 1),
                ("SELECT 1 FROM audit", 50),
                ("SELECT twice(2) WHERE twice(2) = 4", 1),
                ("SELECT 1 FROM pg_trigger WHERE tgname = 'people_added'", 1),
                ("SELECT 1 FROM pg_inherits WHERE inhparent = 'visits'::regclass", 1),
                (COLLATED, 1),
                ("SELECT 1 FROM pg_sequences WHERE last_value = 50", 1),
                ("SELECT 1 FROM pg_file_settings WHERE name = 'work_mem' AND setting = '7MB'", 1),
            ):
                assert restored.failing_rows(query) == rows, query


# An extension with a configuration table, shaped like pg_cron's `cron.job`: its
# script makes the schema and table, inserts a row of its own, and marks the
# table and its sequence with pg_extension_config_dump, keeping its own row out.
# It stands in for pg_cron, which no test image ships, and which a scratch database
# could not use anyway: it must be preloaded and runs in one database only
# (`cron.database_name`).
SCHEDULER_CONTROL = """\
comment = 'a test scheduler with a configuration table'
default_version = '1.0'
relocatable = false
schema = pg_catalog
"""

SCHEDULER_SCRIPT = """\
CREATE SCHEMA scheduler;
CREATE SEQUENCE scheduler.jobid_seq;
CREATE TABLE scheduler.job (
    jobid bigint PRIMARY KEY DEFAULT pg_catalog.nextval('scheduler.jobid_seq'),
    schedule text NOT NULL,
    command text NOT NULL,
    database text NOT NULL DEFAULT pg_catalog.current_database(),
    username text NOT NULL DEFAULT CURRENT_USER,
    builtin boolean NOT NULL DEFAULT false
);
INSERT INTO scheduler.job (schedule, command, builtin) VALUES ('0 3 * * *', 'VACUUM', true);
SELECT pg_catalog.pg_extension_config_dump('scheduler.job', 'WHERE NOT builtin');
SELECT pg_catalog.pg_extension_config_dump('scheduler.jobid_seq', '');
"""

SCHEDULER_FILES = {
    "task_scheduler.control": SCHEDULER_CONTROL,
    "task_scheduler--1.0.sql": SCHEDULER_SCRIPT,
}


def install_extension(
    source: PostgresScratch, extension: str, files: dict[str, str], then: str
) -> None:
    """Install an extension's files on the source server, and create it in the scratch database.

    The files go to a directory of their own in the server's data directory, found
    through ``extension_control_path`` for this session only, so nothing else on the
    shared server sees them. ``then`` runs in the same session, which can see them.
    """
    with psycopg.connect(os.environ[source.variable], autocommit=True) as connection:
        found = connection.execute("SELECT pg_catalog.current_setting('data_directory')")
        (data,) = found.fetchone() or ("",)
        folder = f"{data}/dd-extension-{uuid.uuid4().hex[:12]}"
        for name, text in files.items():
            encoded = base64.b64encode(text.encode()).decode()
            write = f"mkdir -p {folder}/extension && base64 -d > {folder}/extension/{name}"
            connection.execute(
                sql.SQL("COPY (SELECT {}) TO PROGRAM {}").format(
                    sql.Literal(encoded), sql.Literal(write)
                )
            )
        connection.execute(
            sql.SQL("SET extension_control_path = {}").format(sql.Literal(f"$system:{folder}"))
        )
        connection.execute(sql.SQL("CREATE EXTENSION {}").format(sql.Identifier(extension)))
        connection.execute(trusted(then))


def install_scheduler(source: PostgresScratch) -> None:
    """Install the scheduler on the source server, with two jobs besides its own."""
    install_extension(
        source,
        "task_scheduler",
        SCHEDULER_FILES,
        "INSERT INTO scheduler.job (schedule, command) VALUES"
        " ('0 * * * *', 'SELECT keep_me'), ('5 * * * *', 'SELECT not_me')",
    )


@pytest.fixture
def scheduled(source: PostgresScratch, monkeypatch: pytest.MonkeyPatch) -> PostgresScratch:
    """The scratch source with the extension, and working clusters that can create it."""
    install_scheduler(source)
    initialize = Cluster.initialize

    def with_the_extension(cluster: Cluster) -> None:
        initialize(cluster)
        root = cluster.tools.home / "test-extensions"
        (root / "extension").mkdir(parents=True, exist_ok=True)
        for name, text in SCHEDULER_FILES.items():
            (root / "extension" / name).write_text(text, encoding="utf-8")
        with (cluster.datadir / "postgresql.conf").open("a", encoding="utf-8") as conf:
            conf.write(f"extension_control_path = '$system:{root}'\n")

    monkeypatch.setattr(Cluster, "initialize", with_the_extension)
    return source


SCHEDULED_SPEC = """
name: scratch
sources:
  app:
    engine: postgres
    connection: CONNECTION
subset:
  unselected: none
  seeds:
    items: "true"
SEEDS
anonymize:
  scheduler.job:
    username:
      expression: "'scheduler'"
store:
  - filesystem:
      path: STORE
"""

SEED = "    scheduler.job: \"command LIKE '%keep%'\"\n"

GROUPS = """images:
  jobs:
    include:
      namespaces: [scheduler]
  rest:
    include:
      namespaces: [public]
"""


def test_extension_configuration_tables_are_copied(
    scheduled: PostgresScratch, tmp_path: Path
) -> None:
    job = TableName.of(scheduled.database, "scheduler", "job")
    command = ColumnRef(table=job, column=ColumnName("command"))
    username = ColumnRef(table=job, column=ColumnName("username"))
    with PostgresEngine().connect(scheduled.connection) as session:
        catalog = session.catalog()
    assert catalog.table(job) is not None
    # The extension's own sequence is not an object of the source.
    assert not any(o.ref.name == "jobid_seq" for o in catalog.objects)
    # A seed selects a job; the jobs go to one group's image, the rest to another.
    seeded = SCHEDULED_SPEC.replace("SEEDS\n", SEED) + GROUPS
    result = build(scheduled, tmp_path / "seeded", spec=seeded)
    assert not result.failed(), result.verification
    working = working_databases(tmp_path / "check")
    for group, expected in (("jobs", {"VACUUM", "SELECT keep_me"}), ("rest", {"VACUUM"})):
        summary = next(s for s in result.images if s.identity.group == group)
        archive = next(a for a in summary.archives if a.format is ImageFormat.LOGICAL)
        image, _ = unpack(tmp_path / "seeded" / "store" / archive.key, tmp_path / group)
        with working.restore(image, ImageFormat.LOGICAL, tmp_path / "check" / group) as restored:
            # The extension's own row, made again by CREATE EXTENSION, and the
            # selected job in its own group's image; the other image keeps the table.
            assert set(restored.text_values(command)) == expected
            if group == "jobs":
                # The copied job's user was anonymized; the source's role is gone.
                users = set(restored.text_values(username))
                assert "scheduler" in users
                assert "datadouble" not in users
                # The sequence moved past the copied job, so a new job gets a new number.
                assert (
                    restored.failing_rows(
                        "SELECT 1 WHERE pg_catalog.nextval('scheduler.jobid_seq')"
                        " <= (SELECT max(jobid) FROM scheduler.job)"
                    )
                    == 0
                )
    # Without a seed, the table follows `unselected` and keeps only the extension's row.
    result = build(scheduled, tmp_path / "plain", spec=SCHEDULED_SPEC.replace("SEEDS\n", ""))
    assert not result.failed(), result.verification
    (summary,) = result.images
    archive = next(a for a in summary.archives if a.format is ImageFormat.PHYSICAL)
    image, _ = unpack(tmp_path / "plain" / "store" / archive.key, tmp_path / "plain-unpacked")
    with working.restore(image, ImageFormat.PHYSICAL, tmp_path / "check" / "plain") as restored:
        assert set(restored.text_values(command)) == {"VACUUM"}
    # Excluding the extension without excluding its table fails, saying so.
    omitting = SCHEDULED_SPEC.replace("SEEDS\n", SEED).replace(
        "subset:\n", "exclude:\n  requirements: [task_scheduler]\nsubset:\n"
    )
    with pytest.raises(PlanError) as caught:
        build(scheduled, tmp_path / "omitting", spec=omitting)
    assert f"{job} is made by task_scheduler, which exclude leaves out" in str(
        caught.value.problems
    )
    # An excluded configuration table stays, as CREATE EXTENSION makes it, with only the
    # extension's own row.
    excluding = (
        SCHEDULED_SPEC.replace("SEEDS\n", "")
        .replace("subset:\n", 'exclude:\n  tables: ["scheduler.job"]\nsubset:\n')
        .replace(
            "anonymize:\n  scheduler.job:\n    username:\n      expression: \"'scheduler'\"\n", ""
        )
    )
    result = build(scheduled, tmp_path / "excluding", spec=excluding)
    assert not result.failed(), result.verification
    (summary,) = result.images
    archive = next(a for a in summary.archives if a.format is ImageFormat.LOGICAL)
    image, _ = unpack(tmp_path / "excluding" / "store" / archive.key, tmp_path / "excl")
    with working.restore(image, ImageFormat.LOGICAL, tmp_path / "check" / "excl") as restored:
        assert set(restored.text_values(command)) == {"VACUUM"}


LIMITED_SPEC = """
name: limited
sources:
  app:
    engine: postgres
    connection: CONNECTION
exclude:
  tables: ["items"]
subset:
  unselected: all
store:
  - filesystem:
      path: STORE
anonymize:
  messages:
    note:
      scrub: [email]
    handle:
      faker: email
"""

DOCUMENT_RULE = """    doc:
      paths:
        $.e:
          faker: email
"""


def test_replacements_are_cut_to_fit_their_column(source: PostgresScratch, tmp_path: Path) -> None:
    """A fake longer than what it replaces is cut to fit a full varchar column."""
    # doc holds no personal data, so the first build verifies without a rule
    # on it; the paths rule's email fake then outgrows its 16 characters.
    source.execute(
        trusted(
            "CREATE TABLE public.messages (id integer PRIMARY KEY, note varchar(12),"
            " handle varchar(8), doc varchar(16));"
            "INSERT INTO public.messages VALUES"
            """ (1, 'mail a@b.co!', 'a@b.co', '{"e": "x"}')"""
        )
    )
    result = build(source, tmp_path / "cut", spec=LIMITED_SPEC)
    assert not result.failed(), result.verification
    messages = TableName.of(source.database, "public", "messages")
    assert [w.split(" did not fit")[0] for w in result.warnings if "cut them short" in w] == [
        f"{messages}.note: 1 replacement(s)",
        f"{messages}.handle: 1 replacement(s)",
    ]
    (summary,) = result.images
    archive = next(a for a in summary.archives if a.format is ImageFormat.LOGICAL)
    image, _ = unpack(tmp_path / "cut" / "store" / archive.key, tmp_path / "unpacked")
    working = working_databases(tmp_path / "check")
    with working.restore(image, ImageFormat.LOGICAL, tmp_path / "check-db") as restored:
        (note,) = restored.text_values(ColumnRef(table=messages, column=ColumnName("note")))
        assert isinstance(note, str)
        # The fake email would not fit whole, so the cut ends before it.
        assert note == "mail "
        (handle,) = restored.text_values(ColumnRef(table=messages, column=ColumnName("handle")))
        assert isinstance(handle, str)
        assert len(handle) == 8
    # A JSON document cut short would not be JSON, so one that outgrows its column fails.
    stages = (Stage.PLAN, Stage.EXTRACT, Stage.LOAD, Stage.TRANSFORM)
    outgrown = (
        rf"{re.escape(str(messages))}\.doc: a rewritten JSON document is \d+ characters"
        r" long, more than the 16 characters the column holds"
    )
    with pytest.raises(AnonymizeError, match=outgrown):
        build(source, tmp_path / "paths", spec=LIMITED_SPEC + DOCUMENT_RULE, stages=stages)


# An extension only functions and views use, as PL/Python is where monitoring
# helpers are written in it. It stands in for one no working image has: nothing
# installs it in the working clusters, so a copy can only be built without it.
HOST_TOOLS_FILES = {
    "host_tools.control": (
        "comment = 'a test extension that code uses'\n"
        "default_version = '1.0'\nrelocatable = false\nschema = pg_catalog\n"
    ),
    "host_tools--1.0.sql": (
        "CREATE SCHEMA host;\n"
        "CREATE DOMAIN host.load AS double precision;\n"
        "CREATE FUNCTION host.load_average() RETURNS host.load\n"
        "    LANGUAGE sql AS 'SELECT 0.5::host.load';\n"
    ),
}

MONITORING = """
CREATE FUNCTION public.get_load_average() RETURNS host.load
    LANGUAGE sql AS 'SELECT host.load_average()';
COMMENT ON FUNCTION public.get_load_average() IS 'for the monitoring agent';
CREATE VIEW public.load_now AS SELECT host.load_average() AS load;
CREATE FUNCTION public.shout(value text) RETURNS text LANGUAGE sql AS 'SELECT upper(value)';
COMMENT ON FUNCTION public.shout(text) IS 'no application calls it';
CREATE VIEW public.parents AS SELECT id FROM public.parent;
CREATE MATERIALIZED VIEW public.child_kinds AS SELECT DISTINCT kind FROM public.child;
CREATE INDEX child_kinds_kind ON public.child_kinds (kind);
"""

LEFT_OUT = """
SELECT 1 FROM pg_catalog.pg_proc WHERE proname IN ('get_load_average', 'shout')
UNION ALL
SELECT 1 FROM pg_catalog.pg_class
WHERE relname IN ('load_now', 'child_kinds', 'child_kinds_kind')
UNION ALL
SELECT 1 FROM pg_catalog.pg_extension WHERE extname = 'host_tools'
UNION ALL
SELECT 1 FROM pg_catalog.pg_description WHERE description = 'no application calls it'
"""

MONITORED_SPEC = """
name: scratch
sources:
  app:
    engine: postgres
    connection: CONNECTION
exclude:
  tables: ["items"]
  requirements: [host_tools]
MORE
subset:
  unselected: none
  seeds:
    parent: "true"
store:
  - filesystem:
      path: STORE
"""


def test_excluded_objects_are_left_out_of_copies(source: PostgresScratch, tmp_path: Path) -> None:
    install_extension(source, "host_tools", HOST_TOOLS_FILES, MONITORING)
    database = source.database
    with PostgresEngine().connect(source.connection) as session:
        uses = {str(o.ref): o.uses for o in session.catalog().objects if o.uses}
    assert uses == {
        f"function {database}.public.get_load_average()": ("host_tools",),
        f"view {database}.public.load_now": ("host_tools",),
    }
    # The plan names what uses the excluded extension, and the entry that leaves it out.
    with pytest.raises(PlanError) as caught:
        build(source, tmp_path / "using", spec=MONITORED_SPEC.replace("MORE\n", ""))
    assert caught.value.problems == (
        (
            f"function {database}.public.get_load_average() uses extension host_tools, which"
            " exclude leaves out, so copies cannot have it; exclude it too, with"
            f" '{database}.public.get_load_average()' or a pattern that matches it under"
            " `exclude.functions`"
        ),
        (
            f"view {database}.public.load_now uses extension host_tools, which exclude leaves"
            f" out, so copies cannot have it; exclude it too, with '{database}.public.load_now'"
            " or a pattern that matches it under `exclude.views`"
        ),
    )
    # With them excluded, and a function and a materialized view nothing needs, the
    # copy builds without the extension and holds none of them.
    more = (
        "  functions: [get_load_average, 'shout(value text)']\n  views: [load_now, child_kinds]\n"
    )
    result = build(source, tmp_path / "left-out", spec=MONITORED_SPEC.replace("MORE\n", more))
    assert not result.failed(), result.verification
    (summary,) = result.images
    working = working_databases(tmp_path / "check")
    for image_format in (ImageFormat.LOGICAL, ImageFormat.PHYSICAL):
        archive = next(a for a in summary.archives if a.format is image_format)
        folder = tmp_path / f"unpacked-{image_format}"
        image, _ = unpack(tmp_path / "left-out" / "store" / archive.key, folder)
        scratch_folder = tmp_path / "check" / str(image_format)
        with working.restore(image, image_format, scratch_folder) as restored:
            assert restored.failing_rows(LEFT_OUT) == 0
            # What the spec kept is there.
            assert restored.failing_rows("SELECT id FROM public.parents") == 3
