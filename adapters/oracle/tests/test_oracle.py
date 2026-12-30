# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Oracle behaviour beyond the conformance suite: fallbacks, schema, odd values, failures."""

import datetime as dt
import json
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest

from datadouble.catalog import CatalogLock, ColumnKind
from datadouble.engine import EngineError, Tooling, Transformation, Unscanned, WorkingDatabases
from datadouble.images import unpack
from datadouble.names import ColumnName, ColumnRef, Generation, TableName
from datadouble.planner import Plan, PlannedRule, PlanOptions
from datadouble.registry import Registry, installed
from datadouble.run import Run, RunOptions, RunResult, Stage
from datadouble.spec import HashOptions, HashRule, ImageFormat, Strategy, parse_spec
from datadouble.storage import filesystem_store
from datadouble.subset import AllRows, Predicate
from datadouble_conformance.engine import files_holding, runtime_for_tests
from datadouble_oracle import OracleEngine
from datadouble_oracle.driver import Error
from datadouble_oracle.server import OracleServer, Tools, default_image
from datadouble_oracle.source import OracleSession
from datadouble_oracle.working import OracleRestored
from test_oracle_conformance import OracleScratch, scratch

pytestmark = pytest.mark.integration

VERSION = "23.26.3.0.0"

SCHEMA = [
    """CREATE TABLE parent (
        id NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name VARCHAR2(20) NOT NULL,
        born DATE NOT NULL
    )""",
    """CREATE TABLE child (
        id NUMBER PRIMARY KEY,
        parent_id NUMBER,
        other_id NUMBER,
        kind VARCHAR2(5) CHECK (kind IN ('x', 'y', 'X', 'Y')),
        label VARCHAR2(20),
        changed TIMESTAMP(9) DEFAULT TIMESTAMP '2001-01-01 00:00:00.123456789' NOT NULL,
        zoned TIMESTAMP WITH TIME ZONE,
        took INTERVAL DAY TO SECOND,
        doubled NUMBER GENERATED ALWAYS AS (id * 2) VIRTUAL,
        CONSTRAINT fk_child_parent FOREIGN KEY (parent_id) REFERENCES parent (id)
    )""",
    "CREATE INDEX ix_child_label ON child (label DESC)",
    "CREATE TABLE files (id NUMBER PRIMARY KEY, data BLOB, owner NUMBER, memo CLOB)",
    (
        "ALTER TABLE files ADD CONSTRAINT fk_files_child FOREIGN KEY (owner) REFERENCES child (id)"
        " DISABLE"
    ),
    "CREATE TABLE child_log (child_id NUMBER, note VARCHAR2(20))",
    """CREATE TRIGGER child_changed AFTER UPDATE ON child FOR EACH ROW
        BEGIN INSERT INTO child_log (child_id, note) VALUES (:NEW.id, 'changed'); END;""",
    """CREATE TRIGGER child_quiet BEFORE INSERT ON child FOR EACH ROW
        BEGIN :NEW.label := 'never'; END;""",
    "ALTER TRIGGER child_quiet DISABLE",
    'CREATE VIEW item_ids AS SELECT "id" FROM items',
    "CREATE VIEW child_ids AS SELECT id FROM child",
    "CREATE VIEW child_ids_again AS SELECT id FROM child_ids",
    "CREATE FUNCTION twice (x NUMBER) RETURN NUMBER IS BEGIN RETURN x * 2; END;",
    "CREATE SEQUENCE seq START WITH 10",
    "INSERT INTO parent (name, born) VALUES ('Ann', DATE '2000-01-01')",
    "INSERT INTO parent (name, born) VALUES ('Bo', DATE '2000-01-02')",
    "INSERT INTO parent (name, born) VALUES ('Cy', DATE '2000-01-03')",
    (
        "INSERT INTO child (id, parent_id, other_id, kind, label, zoned, took) VALUES"
        " (1, 1, 7, 'x', 'a', TIMESTAMP '2022-01-01 10:00:00 Europe/Paris',"
        " INTERVAL '1 02:03:04.5' DAY TO SECOND)"
    ),
    "INSERT INTO child (id, parent_id, other_id, kind, label) VALUES (2, 2, 3, 'y', 'b')",
    "INSERT INTO child (id, parent_id, other_id, kind, label) VALUES (3, 3, 2, 'x', 'c')",
    "INSERT INTO files (id, data, memo) VALUES (1, HEXTORAW('00FF0A'), TO_CLOB('a memo'))",
]

SPEC = """
name: scratch
sources:
  app:
    engine: oracle
    connection: CONNECTION
exclude:
  tables: ["items"]
subset:
  unselected: none
  seeds:
    child: "id <= 2"
    files: "id > 0"
  edges:
    child.parent_id -> parent:
      on_missing: stub
    child.other_id -> parent:
      on_missing: null
    files.owner -> child:
      on_missing: null
  virtual_fks:
    child.other_id -> parent:
      when: "kind = 'x'"
hooks:
  before_load:
    - sql: "SELECT 1 FROM dual"
  after_transform:
    - sql: "UPDATE child SET label = 'done-' || id"
anonymize:
  parent:
    name:
      faker: first_name
  child:
    kind:
      expression: "UPPER(kind)"
store:
  - filesystem:
      path: STORE
"""


@pytest.fixture
def source() -> Generator[OracleScratch]:
    with scratch() as made:
        assert isinstance(made, OracleScratch)
        for statement in SCHEMA:
            made.execute(statement)
        yield made


def registry() -> Registry:
    return Registry(
        engines={"oracle": OracleEngine},
        stores={"filesystem": filesystem_store},
        runtimes=installed().runtimes,
    )


def tooling(image: str | None = None) -> Tooling:
    ((kind, settings),) = runtime_for_tests().items()
    return Tooling(runtime=installed().runtime(kind, settings), image=image)


_OPENED: list[WorkingDatabases] = []


def working_databases(scratch_dir: Path, image: str | None = None) -> WorkingDatabases:
    """Working databases a test uses, closed after it: their server outlives a call."""
    working = OracleEngine().working(scratch_dir, tooling(image), VERSION)
    _OPENED.append(working)
    return working


@pytest.fixture(autouse=True)
def _close_working_databases() -> Generator[None]:
    yield
    while _OPENED:
        _OPENED.pop().close()


def build(
    source: OracleScratch,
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
    with OracleEngine().connect(source.connection) as session:
        lock = CatalogLock.of(session.catalog())
    run_options = RunOptions(
        stages=stages, work=tmp_path / "work", resume=resume, plan=options or PlanOptions()
    )
    return Run(parsed, lock, registry(), run_options).execute()


def test_fallbacks_schema_and_odd_values(source: OracleScratch, tmp_path: Path) -> None:
    result = build(source, tmp_path)
    assert not result.failed(), result.verification
    (summary,) = result.images
    working = working_databases(tmp_path / "check")
    images: dict[ImageFormat, Path] = {}
    for archive in summary.archives:
        image, _ = unpack(tmp_path / "store" / archive.key, tmp_path / f"unpacked-{archive.format}")
        images[archive.format] = image
        with working.restore(
            image, archive.format, tmp_path / f"check-{archive.format}"
        ) as restored:
            parents = TableName.of(source.schema, "PARENT")
            children = TableName.of(source.schema, "CHILD")
            assert restored.counts([parents, children]) == {parents: 2, children: 2}
            # Children 1 and 2 are chosen; parents are not followed, so stubs stand in.
            born = ColumnRef(table=parents, column=ColumnName("BORN"))
            assert set(restored.text_values(born)) == {" 1970-01-02 00:00:00"}
            # Child 1 is a kind 'x' row whose other parent (7) does not exist: nulled.
            other = ColumnRef(table=children, column=ColumnName("OTHER_ID"))
            assert set(restored.text_values(other)) == {"3"}
            label = ColumnRef(table=children, column=ColumnName("LABEL"))
            assert set(restored.text_values(label)) == {"done-1", "done-2"}
            kinds = ColumnRef(table=children, column=ColumnName("KIND"))
            assert set(restored.text_values(kinds)) == {"X", "Y"}
            changed = ColumnRef(table=children, column=ColumnName("CHANGED"))
            assert set(restored.text_values(changed)) == {" 2001-01-01 00:00:00.123456789"}
            zoned = ColumnRef(table=children, column=ColumnName("ZONED"))
            assert set(restored.text_values(zoned)) == {
                " 2022-01-01 10:00:00.000000000 EUROPE/PARIS"
            }
            checks = {
                (
                    "SELECT 1 FROM child WHERE id = 1"
                    " AND took <> INTERVAL '1 02:03:04.5' DAY TO SECOND"
                ),
                "SELECT 1 FROM child WHERE doubled <> id * 2",
                (
                    "SELECT 1 FROM files"
                    " WHERE DBMS_LOB.COMPARE(data, TO_BLOB(HEXTORAW('00FF0A'))) <> 0"
                ),
                # Loading and anonymizing fired no trigger; each is back as it was.
                "SELECT 1 FROM child_log",
                (
                    "SELECT 1 FROM all_triggers"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND trigger_name = 'CHILD_CHANGED'"
                    " AND status <> 'ENABLED'"
                ),
                (
                    "SELECT 1 FROM all_triggers"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND trigger_name = 'CHILD_QUIET'"
                    " AND status <> 'DISABLED'"
                ),
                # Constraints, indexes, views and PL/SQL came across.
                (
                    "SELECT 1 FROM all_constraints"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND constraint_name = 'FK_FILES_CHILD'"
                    " AND status <> 'DISABLED'"
                ),
                (
                    "SELECT 1 FROM dual WHERE NOT EXISTS"
                    " (SELECT 1 FROM all_indexes"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND index_name = 'IX_CHILD_LABEL')"
                ),
                (
                    "SELECT 1 FROM dual WHERE NOT EXISTS"
                    " (SELECT 1 FROM all_views"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND view_name = 'CHILD_IDS_AGAIN')"
                ),
                "SELECT 1 FROM dual WHERE twice(2) <> 4",
                (
                    "SELECT 1 FROM all_objects"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND status <> 'VALID'"
                ),
                # The identity column goes on after the stub rows.
                (
                    "SELECT 1 FROM all_tab_identity_cols"
                    " WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
                    " AND table_name = 'PARENT'"
                    " AND generation_type <> 'ALWAYS'"
                ),
            }
            for check in checks:
                assert restored.failing_rows(check) == 0, check
            # LOBs are read whole, and one over the scan limit is reported unscanned.
            memo = ColumnRef(table=TableName.of(source.schema, "FILES"), column=ColumnName("MEMO"))
            assert list(restored.text_values(memo)) == ["a memo"]
            assert isinstance(restored, OracleRestored)
            restored.scan_limit = 3
            assert list(restored.text_values(memo)) == [Unscanned(6)]
            # The view over the excluded table is left out.
            with pytest.raises(EngineError, match="ORA-00942"):
                restored.failing_rows("SELECT 1 FROM item_ids")
            nope = ColumnRef(table=children, column=ColumnName("NOPE"))
            with pytest.raises(EngineError, match=r"scanning .*CHILD\.NOPE failed"):
                list(restored.text_values(nope))
    plan = OracleEngine().server(images[ImageFormat.PHYSICAL], None)
    assert plan.image == default_image(VERSION)


def test_unsupported_tables_are_refused(source: OracleScratch, tmp_path: Path) -> None:
    source.execute("CREATE TABLE odd (id NUMBER PRIMARY KEY, raw_row ROWID)")
    with pytest.raises(EngineError, match=r"ODD has column RAW_ROW of type ROWID"):
        build(source, tmp_path, stages=(Stage.PLAN, Stage.EXTRACT))
    source.execute("DROP TABLE odd")
    source.execute("CREATE MATERIALIZED VIEW kept AS SELECT id FROM parent")
    with pytest.raises(EngineError, match=r"KEPT holds a materialized view"):
        build(source, tmp_path / "view", stages=(Stage.PLAN, Stage.EXTRACT))
    spec = SPEC.replace('tables: ["items"]', 'tables: ["items", "kept"]')
    extracted = build(source, tmp_path / "excluded", spec=spec, stages=(Stage.PLAN, Stage.EXTRACT))
    assert not extracted.failed()


def test_excluded_parents_are_nulled(source: OracleScratch, tmp_path: Path) -> None:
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


def test_failing_hooks_name_objects_not_values(source: OracleScratch, tmp_path: Path) -> None:
    broken = SPEC.replace("UPDATE child SET label = 'done-' || id", "UPDATE parent SET name = NULL")
    with pytest.raises(EngineError, match=r"an after_transform hook failed: ORA-01407"):
        build(source, tmp_path, spec=broken)
    before = SPEC.replace("SELECT 1 FROM dual", "SELEKT 1 FROM dual")
    with pytest.raises(EngineError, match=r"a before_load hook failed: ORA-00900"):
        build(source, tmp_path / "again", spec=before)


def test_bad_seeds_fail_in_both_strategies(source: OracleScratch, tmp_path: Path) -> None:
    bad = SPEC.replace('"id <= 2"', '"nope <= 2"')
    for strategy in (Strategy.NESTED, Strategy.KEYS):
        with pytest.raises(EngineError, match=r"(extracting|reading keys of) .*\.\w+ failed"):
            build(
                source,
                tmp_path / str(strategy),
                spec=bad,
                stages=(Stage.PLAN, Stage.EXTRACT),
                options=PlanOptions(strategy=strategy),
            )


def test_schema_changes_after_planning_are_caught(source: OracleScratch, tmp_path: Path) -> None:
    planned = build(source, tmp_path, stages=(Stage.PLAN,))
    source.add_column("late")
    with pytest.raises(EngineError, match="schema changed between planning and the snapshot"):
        build(source, tmp_path, stages=(Stage.EXTRACT,), resume=planned.generation)


def test_corrupt_extracts_fail_to_load(source: OracleScratch, tmp_path: Path) -> None:
    extracted = build(source, tmp_path, stages=(Stage.PLAN, Stage.EXTRACT))
    data = tmp_path / "work" / "scratch" / extracted.generation / "extract" / "data" / "app"
    for file in data.glob("*.dat"):
        file.write_bytes(b"\x03\x00\x00\x00abc" * 20)
    with pytest.raises(EngineError, match=r"loading .*\.\w+ failed: ORA-"):
        build(source, tmp_path, stages=(Stage.LOAD,), resume=extracted.generation)


def test_closed_connections_and_snapshot_reads(source: OracleScratch) -> None:
    with OracleEngine().connect(source.connection) as session:
        assert isinstance(session, OracleSession)
        with session.snapshot(dt.datetime.now(tz=dt.UTC)) as snapshot:
            child = TableName.of(source.schema, "CHILD")
            assert len(list(snapshot.project(child, AllRows(), (ColumnName("ID"),)))) == 3
            with pytest.raises(EngineError, match=r"reading keys of .*CHILD failed"):
                snapshot.project(child, Predicate("nope = 1"), (ColumnName("ID"),))
        with (
            pytest.raises(EngineError, match=r"reading the snapshot failed"),
            session.snapshot(dt.datetime.now(tz=dt.UTC)),
        ):
            raise Error(1)
        session.settings["password"] += "-but-wrong"
        with (
            pytest.raises(EngineError, match="opening the snapshot failed"),
            session.snapshot(dt.datetime.now(tz=dt.UTC)),
        ):
            pass
        session.connection.close()
        with pytest.raises(EngineError, match="reading the catalog failed"):
            session.catalog()


def test_bad_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DD_BAD_URL", "oracle://nobody:wrong@oracle:1521/FREEPDB1")
    with (
        pytest.raises(EngineError, match=r"connecting to the source failed"),
        OracleEngine().connect({"url": {"env": "DD_BAD_URL"}}),
    ):
        pass


def test_working_failures(source: OracleScratch, tmp_path: Path) -> None:
    loaded = build(source, tmp_path, stages=(Stage.PLAN, Stage.EXTRACT, Stage.LOAD))
    work = tmp_path / "work" / "scratch" / loaded.generation
    plan = Plan.model_validate_json((work / "plan" / "plan.json").read_bytes())
    working = working_databases(work / "scratch")
    missing = PlannedRule(
        column=ColumnRef(table=TableName.of(source.schema, "CHILD"), column=ColumnName("NOPE")),
        kind=ColumnKind.TEXT,
        type="VARCHAR2(20 BYTE)",
        rule=HashRule(hash=HashOptions()),
    )
    transformation = Transformation((missing,), lambda _rule, _values: {}, ())
    with pytest.raises(EngineError, match="cannot copy missing"):
        working.transform(plan.groups[0], work / "missing", tmp_path / "t1", transformation)
    with pytest.raises(EngineError, match=r"reading .*CHILD\.NOPE failed"):
        working.transform(
            plan.groups[0], work / "load" / "all" / "db", tmp_path / "t2", transformation
        )
    label = missing.model_copy(
        update={
            "column": ColumnRef(
                table=TableName.of(source.schema, "CHILD"), column=ColumnName("LABEL")
            )
        }
    )
    long = Transformation((label,), lambda _rule, values: dict.fromkeys(values, "x" * 5000), ())
    with pytest.raises(EngineError, match="longer than 4000 bytes"):
        working.transform(plan.groups[0], work / "load" / "all" / "db", tmp_path / "t3", long)
    # Oracle stores '' as NULL, which the replacements table's key refuses.
    blank = Transformation((label,), lambda _rule, _values: {"": "x"}, ())
    with pytest.raises(EngineError, match="preparing replacements failed: ORA-01400"):
        working.transform(plan.groups[0], work / "load" / "all" / "db", tmp_path / "t4", blank)


def test_working_images_must_match_the_source(source: OracleScratch, tmp_path: Path) -> None:
    extracted = build(source, tmp_path, stages=(Stage.PLAN, Stage.EXTRACT))
    work = tmp_path / "work" / "scratch" / extracted.generation
    plan = Plan.model_validate_json((work / "plan" / "plan.json").read_bytes())
    index = work / "extract" / "data" / "app" / "index.json"
    index.write_text(index.read_text("utf-8").replace(VERSION, "23.26.0.0.0"), "utf-8")
    working = working_databases(tmp_path / "w", default_image(VERSION))
    with pytest.raises(EngineError, match=r"the source runs 23\.26\.0\.0\.0"):
        working.load(
            plan, plan.groups[0], (work / "extract" / "data" / "app",), tmp_path / "db", ()
        )
    assert working.server_version() == VERSION


def test_instances_take_only_their_password(tmp_path: Path) -> None:
    server = OracleServer(
        Tools(tooling().runtime, default_image(VERSION)), tmp_path / "db", tmp_path
    )
    with (
        server.running(),
        pytest.raises(EngineError, match=r"connecting to the working database failed"),
    ):
        server.connect("NOPE")
    with (
        pytest.raises(EngineError, match=r"using the working database failed"),
        server.running(),
    ):
        raise Error(1)


TEXT_SPEC = """
name: scratch
sources:
  app:
    engine: oracle
    connection: CONNECTION
exclude:
  requirements: OMIT
  tables: ["items", "parent", "child", "files", "child_log"]
subset:
  unselected: none
  seeds:
    notes: "id > 0"
"""


def test_domain_indexes_need_their_index_types(source: OracleScratch, tmp_path: Path) -> None:
    source.execute("CREATE TABLE notes (id NUMBER PRIMARY KEY, body VARCHAR2(100))")
    source.execute("INSERT INTO notes VALUES (1, 'hello world')")
    source.execute("CREATE INDEX ix_notes_body ON notes (body) INDEXTYPE IS CTXSYS.CONTEXT")
    with OracleEngine().connect(source.connection) as session:
        catalog = session.catalog()
    assert [str(r) for r in catalog.requirements] == ["option CTXSYS.CONTEXT"]
    working = working_databases(tmp_path / "scratch")
    first = working.available() or ()
    assert "option CTXSYS.CONTEXT" in {str(r) for r in first}
    # Asked again, it answers from the first server without starting another.
    assert working.available() == first
    for omit in ([], ["CTXSYS.CONTEXT"]):
        work = tmp_path / str(len(omit))
        result = build(
            source,
            work,
            spec=TEXT_SPEC.replace("OMIT", json.dumps(omit)),
            stages=(Stage.PLAN, Stage.EXTRACT, Stage.LOAD),
        )
        assert not result.failed(), result.verification
        loaded = [
            (info.parent / "schema.json").read_text("utf-8")
            for info in (work / "work").rglob("database.json")
        ]
        assert loaded
        assert all(("IX_NOTES_BODY" in schema) == (not omit) for schema in loaded)


def test_generated_columns_name_their_sources(source: OracleScratch) -> None:
    with OracleEngine().connect(source.connection) as session:
        catalog = session.catalog()
    child = next(t for t in catalog.tables if t.name.name.lower() == "child")
    columns = {column.name.lower(): column for column in child.columns}
    sources = columns["doubled"].generated_from
    assert sources is not None
    assert [source.lower() for source in sources] == ["id"]
    assert columns["label"].generated_from is None


CANARY_SPEC = """
name: canary
sources:
  app:
    engine: oracle
    connection: CONNECTION
subset:
  unselected: all
anonymize:
  people:
    email:
      hash: {}
    note:
      null: {}
    trail:
      shorten:
        characters: 3
    label:
      shorten:
        characters: 3
    face:
      shorten:
        characters: 1
"""

CANARY_SCHEMA = [
    """CREATE TABLE people (
        id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        email VARCHAR2(100),
        note CLOB,
        trail CLOB,
        label VARCHAR2(200),
        face CLOB,
        position NUMBER,
        doubled AS (position * 2) VIRTUAL
    )""",
    "CREATE TABLE people_log (person_id NUMBER)",
    "CREATE VIEW people_ids AS SELECT id FROM people",
    "CREATE FUNCTION twice (n NUMBER) RETURN NUMBER IS BEGIN RETURN n * 2; END;",
    """CREATE TRIGGER people_added AFTER INSERT ON people FOR EACH ROW
        BEGIN INSERT INTO people_log VALUES (:NEW.id); END;""",
]


def test_physical_images_hold_no_replaced_value_and_keep_the_schema(tmp_path: Path) -> None:
    """A physical image is a fresh pluggable database, so no datafile holds an old value."""
    canary = f"canary-{uuid.uuid4().hex}"
    with scratch() as made:
        assert isinstance(made, OracleScratch)
        for statement in CANARY_SCHEMA:
            made.execute(statement)
        for number in range(50):
            made.execute(
                "INSERT INTO people (email, note, position, trail, label, face)"
                " VALUES (:1, :2, :3, :4, :5, :6)",
                [
                    f"{canary}-{number}@example.com",
                    f"{canary} {uuid.uuid4().hex * 200}",
                    number,
                    # The third character takes two of a CLOB's units, and a cut never splits it.
                    f"xx\N{GRINNING FACE} {canary} {uuid.uuid4().hex * 200}",
                    f"xx\N{GRINNING FACE} {canary}",
                    f"\N{GRINNING FACE} {canary}",
                ],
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
        working = working_databases(tmp_path / "check")
        with working.restore(
            images[ImageFormat.PHYSICAL], ImageFormat.PHYSICAL, tmp_path / "restored"
        ) as restored:
            for query, rows in (
                ("SELECT 1 FROM people_ids", 50),
                ("SELECT 1 FROM people WHERE note IS NULL AND doubled = position * 2", 50),
                ("SELECT 1 FROM people WHERE LENGTH4(TO_CHAR(trail)) = 3", 50),
                ("SELECT 1 FROM people WHERE LENGTH4(TO_CHAR(face)) = 1", 50),
                ("SELECT 1 FROM people WHERE LENGTH4(label) = 3 AND label LIKE 'xx_'", 50),
                ("SELECT 1 FROM people_log", 50),
                ("SELECT 1 FROM dual WHERE twice(2) = 4", 1),
                ("SELECT 1 FROM all_triggers WHERE trigger_name = 'PEOPLE_ADDED'", 1),
            ):
                assert restored.failing_rows(query) == rows, query
