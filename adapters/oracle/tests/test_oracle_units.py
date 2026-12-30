# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Oracle adapter's pieces that need no server."""

import datetime as dt
import struct
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import Self

import pytest

from datadouble.catalog import Column, ColumnKind, Dependency, ObjectKind, ObjectRef
from datadouble.engine import EngineError, Tooling
from datadouble.names import ColumnName, TableName
from datadouble.registry import installed
from datadouble.runtime import Completed, Container, Endpoint, Server
from datadouble.settings import SettingsError
from datadouble.subset import (
    AllOf,
    AllRows,
    AnyNull,
    AnyOf,
    NoRows,
    Predicate,
    SelectedBy,
    ValuesIn,
)
from datadouble_oracle import OracleEngine, parse_url
from datadouble_oracle.driver import Binds, Error, Row, Value, read
from datadouble_oracle.errors import database_error, redact
from datadouble_oracle.introspect import (
    Declared,
    Physical,
    family,
    kind_of,
    table_problem,
    type_text,
)
from datadouble_oracle.objects import read_objects
from datadouble_oracle.render import Renderer, as_of_value, bindable, quote, uses_as_of
from datadouble_oracle.script import ObjectScripts, Phase, Schema, Statement, split_trigger
from datadouble_oracle.server import OracleServer, Tools, default_image, literal
from datadouble_oracle.source import (
    ExtractIndex,
    as_text,
    extracted_table,
    field,
    from_text,
    schema_for,
)
from datadouble_oracle.working import (
    DatabaseInfo,
    OracleWorking,
    placeholder,
    read_rows,
    shortened,
)

AS_OF = dt.datetime(2026, 1, 1, 12, 30, tzinfo=dt.timezone(dt.timedelta(hours=2)))
UTC_AS_OF = dt.datetime(2026, 1, 1, 10, 30, tzinfo=dt.UTC).replace(tzinfo=None)
C = ColumnName
T = TableName.of("SHOP", "ORDERS")


def test_conditions() -> None:
    renderer = Renderer(AS_OF)
    assert renderer.condition(AllRows()) == "1 = 1"
    assert renderer.condition(NoRows()) == "1 = 0"
    assert renderer.condition(ValuesIn((C("ID"),), frozenset())) == "1 = 0"
    assert renderer.condition(ValuesIn((C("ID"),), frozenset({(2,), (1,)}))) == (
        't."ID" IN (:p0, :p1)'
    )
    assert renderer.condition(ValuesIn((C("A"), C("B")), frozenset({(1, "x")}))) == (
        '(t."A", t."B") IN ((:p2, :p3))'
    )
    assert renderer.condition(AnyNull((C("A"), C("B")))) == '(t."A" IS NULL OR t."B" IS NULL)'
    assert renderer.condition(AnyOf((AllRows(), AllOf((NoRows(), Predicate("x > 1")))))) == (
        "(1 = 1 OR (1 = 0 AND (x > 1)))"
    )
    assert "as_of" not in renderer.params
    assert renderer.condition(Predicate("t < :as_of")) == "(t < :as_of)"
    assert renderer.params["as_of"] == UTC_AS_OF
    many = Renderer(AS_OF).condition(ValuesIn((C("ID"),), frozenset((i,) for i in range(1500))))
    assert many.startswith('(t."ID" IN (')
    assert ' OR t."ID" IN (' in many
    with pytest.raises(EngineError, match="cannot bind a frozenset value"):
        bindable(frozenset[int]())


def test_nested_selections() -> None:
    parent = TableName.of("SHOP", "CUSTOMER")
    renderer = Renderer(AS_OF, {parent: Predicate("id < :as_of")})
    query = renderer.select(
        T,
        ['t."ID"'],
        SelectedBy((C("CUSTOMER_ID"),), parent, (C("ID"),), where="kind = 'x'"),
        distinct=True,
    )
    assert query.text == (
        'WITH "DD_SELECTED_0" AS (SELECT * FROM "SHOP"."CUSTOMER" s2 WHERE (id < :as_of)) '
        'SELECT DISTINCT t."ID" FROM "SHOP"."ORDERS" t WHERE '
        't."CUSTOMER_ID" IN (SELECT s1."ID" FROM "DD_SELECTED_0" s1 WHERE (kind = \'x\'))'
    )
    inline = Renderer(AS_OF).condition(
        SelectedBy((C("A"), C("B")), parent, (C("X"), C("Y")), source_condition=AllRows())
    )
    assert (
        inline == '(t."A", t."B") IN (SELECT s1."X", s1."Y" FROM "SHOP"."CUSTOMER" s1 WHERE 1 = 1)'
    )
    keys = Renderer(AS_OF).keys(T, (C("ID"),), AllRows())
    assert keys.text == 'SELECT DISTINCT t."ID" FROM "SHOP"."ORDERS" t WHERE 1 = 1'
    with pytest.raises(EngineError, match="no selection"):
        Renderer(AS_OF).condition(SelectedBy((C("A"),), parent, (C("X"),)))


def test_errors_say_what_they_mean() -> None:
    def failed(message: str) -> str:
        return str(database_error(Error(SimpleNamespace(message=message)), "anonymizing"))

    assert failed("ORA-54017: UPDATE operation disallowed on virtual columns") == (
        "anonymizing failed: ORA-54017: UPDATE operation disallowed on virtual columns (a"
        " statement gave a value to a virtual column, which the server computes from other"
        " columns; an anonymization rule cannot name one, so anonymize the columns it is"
        " computed from)"
    )
    assert failed("ORA-20001: no user 'a@b.c'") == (
        "anonymizing failed: ORA-20001: no user '…' (a trigger or procedure raised this error"
        " itself, with RAISE_APPLICATION_ERROR)"
    )
    assert failed("ORA-99999: something new") == "anonymizing failed: ORA-99999: something new"
    assert failed(" ") == "anonymizing failed: "
    assert str(database_error(Error(), "anonymizing")) == "anonymizing failed: Error"


def test_quoting_and_errors() -> None:
    assert quote('we"ird') == '"we""ird"'
    assert literal("it's") == "'it''s'"
    assert uses_as_of("x < :as_of")
    assert not uses_as_of("x < :as_offset")
    assert as_of_value(AS_OF) == UTC_AS_OF
    message = (
        "ORA-00001: unique constraint (SHOP.PK) violated on table SHOP.T columns (EMAIL)\n"
        "ORA-03301: (ORA-00001 details) row with column values (EMAIL:'a@b.c') already exists"
    )
    assert redact(message) == (
        "ORA-00001: unique constraint (SHOP.PK) violated on table SHOP.T columns (EMAIL)"
        " (also ORA-03301)"
    )
    assert redact("ORA-12899: value too large: 'secret'") == "ORA-12899: value too large: '…'"
    assert redact("ORA-1: insert values (1, 'x')") == "ORA-1: insert values (…)"
    assert redact("") == ""
    # Data values are hidden, in every shape listed; identifiers are kept.
    hidden = {
        'ORA-01722: unable to convert string value containing x to a number: "SHOP"."T"."N"': (
            'ORA-01722: unable to convert string value containing … to a number: "SHOP"."T"."N"'
        ),
        "ORA-03302: (ORA-01722 details) invalid string value: 12x": (
            "ORA-03302: (ORA-01722 details) invalid string value: …"
        ),
        'ORA-01438: value 12345 greater than specified precision (3, 0) for column "N"': (
            'ORA-01438: value … greater than specified precision (3, 0) for column "N"'
        ),
    }
    for message, redacted in hidden.items():
        assert redact(message) == redacted
    for message in (
        'ORA-12899: value too large for column "SHOP"."T"."C" (actual: 20, maximum: 10)',
        "ORA-27037: unable to obtain file status for file '/u01/app/x.dbf'",
    ):
        assert redact(message) == message
    # A user-raised message (RAISE_APPLICATION_ERROR) hides every quoted string.
    raised = "ORA-20001: unknown user 'a@b.c' for file 'x'\nORA-06512: at line 3"
    assert redact(raised) == "ORA-20001: unknown user '…' for file '…' (also ORA-06512)"
    assert redact("ORA-01756: quoted string not properly terminated: q'[x]'") == (
        "ORA-01756: quoted string not properly terminated: q'…'"
    )


def test_a_cut_keeps_whole_characters() -> None:
    assert shortened('"BODY"', "VARCHAR2", 5) == 'SUBSTR4("BODY", 1, 5)'
    # A LOB counts an emoji as two, so the cut keeps all of one it would split.
    assert shortened('"BODY"', "CLOB", 5) == (
        'CASE WHEN LENGTH(SUBSTR("BODY", 5, 2)) = 2'
        ' AND LENGTH4(TO_CHAR(SUBSTR("BODY", 5, 2))) = 1'
        ' THEN SUBSTR("BODY", 1, 6) ELSE SUBSTR("BODY", 1, 5) END'
    )
    # So a value that starts with one never becomes empty, which Oracle reads as null.
    assert 'THEN SUBSTR("BODY", 1, 2) ELSE' in shortened('"BODY"', "NCLOB", 1)


def test_types() -> None:
    assert family("TIMESTAMP(6) WITH TIME ZONE") == "TIMESTAMP WITH TIME ZONE"
    assert family("INTERVAL DAY(2) TO SECOND(6)") == "INTERVAL DAY TO SECOND"
    assert family("INTERVAL YEAR(2) TO MONTH") == "INTERVAL YEAR TO MONTH"
    assert kind_of("NUMBER", 0) is ColumnKind.INTEGER
    assert kind_of("NUMBER", 2) is ColumnKind.DECIMAL
    assert kind_of("DATE", None) is ColumnKind.TIMESTAMP
    assert kind_of("INTERVAL DAY(2) TO SECOND(6)", None) is ColumnKind.OTHER
    assert type_text(Declared("NUMBER", 22, 5, 2, 0, "B")) == "NUMBER(5,2)"
    assert type_text(Declared("NUMBER", 22, None, 0, 0, "B")) == "NUMBER(*,0)"
    assert type_text(Declared("VARCHAR2", 180, None, None, 45, "C")) == "VARCHAR2(45 CHAR)"
    assert type_text(Declared("CHAR", 1, None, None, 1, "B")) == "CHAR(1 BYTE)"
    assert type_text(Declared("NVARCHAR2", 100, None, None, 50, "C")) == "NVARCHAR2(50)"
    assert type_text(Declared("RAW", 8, None, None, 0, "B")) == "RAW(8)"
    assert type_text(Declared("CLOB", 4000, None, None, 0, "B")) == "CLOB"
    assert table_problem((0, 0, 0, 0)) is None
    assert table_problem((0, 1, 1, 0)) == (
        "is an external table, which the Oracle adapter does not support yet"
    )
    physical = Physical(
        types={T: {C("ID"): "NUMBER", C("LABEL"): "VARCHAR2", C("V"): "VARCHAR2"}},
        virtual={T: frozenset({C("V")})},
    )
    assert physical.loaded(T) == (C("ID"), C("LABEL"))
    entry = extracted_table(physical, T, "00000.dat", 3)
    assert (entry.columns, entry.types, entry.rows) == (
        (C("ID"), C("LABEL")),
        ("NUMBER", "VARCHAR2"),
        3,
    )
    index = ExtractIndex(schemas=("SHOP",), server_version="23.26.3.0.0", tables=(entry,))
    assert index.table(T) == entry
    assert index.table(TableName.of("SHOP", "MISSING")) is None


def test_text_forms(tmp_path: Path) -> None:
    assert as_text("c", "NUMBER") == "TO_CHAR(c, 'TM9')"
    assert as_text("c", "TIMESTAMP WITH TIME ZONE") == (
        "TO_CHAR(c, 'SYYYY-MM-DD HH24:MI:SS.FF9 TZR')"
    )
    assert as_text("c", "VARCHAR2") == "c"
    assert from_text(":1", "DATE") == "TO_DATE(:1, 'SYYYY-MM-DD HH24:MI:SS')"
    assert from_text(":1", "RAW") == "HEXTORAW(:1)"
    assert from_text(":1", "CLOB") == ":1"
    assert field(None) == struct.pack("<i", -1)
    assert field(b"\x00\xff") == struct.pack("<i", 4) + b"00ff"
    assert field("é") == struct.pack("<i", 2) + "é".encode()
    assert read("x") == "x"
    data = tmp_path / "rows.dat"
    data.write_bytes(field("a") + field(None) + field("") + field("b") + struct.pack("<i", 1))
    assert list(read_rows(data, 2)) == [["a", None], ["", "b"]]


def test_schema_filtering_and_triggers() -> None:
    excluded = TableName.of("SHOP", "SECRET")
    statements = (
        Statement(phase=Phase.SCHEMA, owner="SHOP", name="SHOP.SEQ", sql="CREATE SEQUENCE s"),
        Statement(phase=Phase.TABLE, owner="SHOP", name="SHOP.SECRET", sql="x", table=excluded),
        Statement(phase=Phase.TABLE, owner="SHOP", name="SHOP.ORDERS", sql="y", table=T),
    )
    schema = Schema(schemas=("SHOP",), statements=statements, identities=())
    kept = schema_for(schema, frozenset({excluded}))
    assert [s.name for s in kept.statements] == ["SHOP.SEQ", "SHOP.ORDERS"]
    assert [s.name for s in kept.phase(Phase.TABLE)] == ["SHOP.ORDERS"]
    ddl = 'CREATE OR REPLACE TRIGGER "SHOP"."T" BEFORE INSERT ON t BEGIN NULL; END;'
    assert split_trigger(ddl + '\nALTER TRIGGER "SHOP"."T" ENABLE') == (ddl, False)
    assert split_trigger(ddl + '\nALTER TRIGGER "SHOP"."T" DISABLE') == (ddl, True)
    assert split_trigger(ddl) == (ddl, False)


def test_urls_settings_and_images() -> None:
    assert parse_url("oracle://u%40x:p%2Fw@db.internal/SHOPPDB") == {
        "user": "u@x",
        "password": "p/w",
        "dsn": "db.internal:1521/SHOPPDB",
    }
    for bad in ("mysql://h/db", "oracle:///db", "oracle://h/"):
        with pytest.raises(EngineError, match="oracle url must look like"):
            parse_url(bad)
    assert default_image("23.26.3.0.0") == "container-registry.oracle.com/database/free:23.26.3.0"
    with pytest.raises(EngineError, match=r"no Oracle image is known for version 19c"):
        default_image("19c")


def test_placeholders() -> None:
    text = Column(name=C("N"), type="VARCHAR2(5 BYTE)", kind=ColumnKind.TEXT, nullable=False)
    assert placeholder(T, text) == "' '"
    with pytest.raises(EngineError, match="no placeholder for G"):
        placeholder(T, Column(name=C("G"), type="INTERVAL", kind=ColumnKind.OTHER, nullable=False))


@dataclass
class IdleRuntime:
    """A runtime that is never asked to run anything."""

    def run(self, container: Container) -> Completed:
        raise NotImplementedError

    def serve(self, container: Container) -> AbstractContextManager[Server]:
        raise NotImplementedError

    def release(self, owner: Path) -> None:
        raise NotImplementedError


class IdleServer:
    """A server that is never asked to run anything."""

    endpoint = Endpoint("localhost", 1521)

    def execute(self, command: Sequence[str], env: Mapping[str, str] | None = None) -> Completed:
        raise NotImplementedError


@dataclass
class ServingRuntime(IdleRuntime):
    """A runtime that only starts and stops servers, noting whose."""

    served: list[Path]

    @contextmanager
    def _serve(self, container: Container) -> Generator[Server]:
        self.served.append(container.owner)
        yield IdleServer()

    def serve(self, container: Container) -> AbstractContextManager[Server]:
        return self._serve(container)

    def release(self, owner: Path) -> None:
        pass


def test_containers_for_paths_outside_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def version(_server: OracleServer) -> str:
        return "23.26.3.0.0"

    def index_types(_server: OracleServer) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(OracleServer, "version", version)
    monkeypatch.setattr(OracleServer, "index_types", index_types)
    runtime = ServingRuntime([])
    # The scratch directory resolves outside the run's, so the probe gets its own container.
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "scratch").symlink_to(tmp_path / "elsewhere")
    working = OracleWorking(Tools(runtime, "image"), tmp_path / "run" / "scratch")
    assert working.server_version() == "23.26.3.0.0"
    assert runtime.served == [tmp_path / "run" / "scratch"]
    working.close()

    def failing(_server: OracleServer) -> str:
        raise Error(1)

    monkeypatch.setattr(OracleServer, "version", failing)
    shared = OracleWorking(Tools(runtime, "image"), tmp_path / "run" / "other")
    with pytest.raises(EngineError, match="using the working database failed"):
        shared.server_version()
    assert runtime.served[1:] == [tmp_path / "run" / "other" / "server"]


def test_engine(tmp_path: Path) -> None:
    engine = installed().engine("oracle")
    assert isinstance(engine, OracleEngine)
    assert (engine.name, engine.owner) == ("oracle", "54321:54321")
    capabilities = engine.capabilities()
    assert (capabilities.nested, capabilities.hooks, capabilities.expressions) == (True, True, True)
    working = engine.working(tmp_path, Tooling(IdleRuntime()), "23.26.3.0.0")
    assert isinstance(working, OracleWorking)
    assert working.tools.image.endswith("free:23.26.3.0")
    with pytest.raises(SettingsError, match="edition"):
        engine.working(tmp_path, Tooling(IdleRuntime(), server={"edition": "x"}), "23.26.3.0.0")
    server = OracleServer(Tools(IdleRuntime(), "image"), tmp_path / "db", tmp_path)
    assert server.data == tmp_path / "db" / "data"
    with pytest.raises(EngineError, match="not running"):
        _ = server.server
    (tmp_path / "database.json").write_text(
        DatabaseInfo(
            schemas=("SHOP",), server_version="23.26.3.0.0", unplugged_from="/w/a'b/data"
        ).model_dump_json(),
        "utf-8",
    )
    plan = engine.server(tmp_path, None)
    assert (plan.image, plan.port, plan.database, plan.user, plan.owner) == (
        "container-registry.oracle.com/database/free:23.26.3.0",
        1521,
        "DATADOUBLE",
        "datadouble",
        "54321:54321",
    )
    script = plan.command[2]
    assert "SOURCE_FILE_NAME_CONVERT = ('/w/a''b/data/', '/var/lib/datadouble/data/')" in script
    assert 'IDENTIFIED BY "$password"' in script
    assert engine.server(tmp_path, "mirror/oracle:23").image == "mirror/oracle:23"


class ScriptedCursor:
    """Answers each catalog query with the rows of the one key it contains."""

    def __init__(self, rows: dict[str, list[Row]]) -> None:
        self.rows = rows
        self.found: list[Row] = []

    def execute(self, statement: str, parameters: Binds | None = None, /) -> None:
        (key,) = [key for key in self.rows if key in statement]
        self.found = self.rows[key]

    def executemany(self, statement: str, parameters: list[list[Value]], /) -> None:
        raise NotImplementedError

    def fetchall(self) -> list[Row]:
        return self.found

    def __iter__(self) -> Iterator[Row]:
        return iter(self.found)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
        /,
    ) -> None:
        return None


class ScriptedConnection:
    """A connection whose every cursor is the one scripted cursor."""

    def __init__(self, cursor: ScriptedCursor) -> None:
        self.scripted = cursor

    def cursor(self) -> ScriptedCursor:
        return self.scripted

    def commit(self) -> None:
        raise NotImplementedError

    def rollback(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
        /,
    ) -> None:
        return None


def test_an_object_its_types_reading_missed_is_read_alone() -> None:
    ddl = 'CREATE TABLE "SHOP"."KEPT" ("ID" NUMBER)'
    cursor = ScriptedCursor(
        {
            # The handle for the schema's tables returns none of them.
            "DBMS_METADATA.OPEN": [(7,)],
            "FETCH_DDL": [(None,)],
            "DBMS_METADATA.CLOSE": [],
            "GET_DDL": [(ddl,)],
        }
    )
    scripts = ObjectScripts(ScriptedConnection(cursor))
    assert scripts.ddl("TABLE", "KEPT", "SHOP") == ddl
    assert scripts.read == {("TABLE", "SHOP"): {}}


def test_tables_need_their_object_types_and_the_sequences_their_defaults_draw_from() -> None:
    address = ObjectRef(kind=ObjectKind.TYPE, namespace=("SHOP",), name="ADDRESS_T")
    sequence = ObjectRef(kind=ObjectKind.SEQUENCE, namespace=("SHOP",), name="ORDERS_SEQ")
    cursor = ScriptedCursor(
        {
            "FROM all_objects": [("SHOP", "ADDRESS_T", "TYPE"), ("SHOP", "ORDERS_SEQ", "SEQUENCE")],
            "FROM all_source": [("SHOP", "ADDRESS_T", "TYPE", "TYPE address_t AS OBJECT (x INT)")],
            "FROM all_views": [],
            "FROM all_mviews": [],
            "FROM all_sequences": [("SHOP", "ORDERS_SEQ", "sequence minvalue 1")],
            "FROM all_dependencies": [
                ("SHOP", "ORDERS", "TABLE", "SHOP", "ADDRESS_T", "TYPE"),
                ("SHOP", "ORDERS", "TABLE", "SHOP", "STANDARD", "PACKAGE"),  # not ours
                ("SHOP", "OTHER", "TABLE", "SHOP", "ADDRESS_T", "TYPE"),  # not a source table
            ],
            "FROM all_tab_cols": [
                ("SHOP", "ORDERS", '"SHOP"."ORDERS_SEQ".NEXTVAL'),
                ("SHOP", "ORDERS", None),
                ("SHOP", "OTHER", "ORDERS_SEQ.NEXTVAL"),
            ],
        }
    )
    objects, needs = read_objects(cursor, ("SHOP",), frozenset({T}), ":s0")
    assert tuple(item.ref for item in objects) == (address, sequence)
    assert needs == {
        T: (Dependency(object=address), Dependency(object=sequence, inferred=True)),
    }


def limit_of(column_type: str) -> str | None:
    """The limit the adapter gives a text column of ``column_type``, as text."""
    column = Column(name=ColumnName("c"), type=column_type, kind=ColumnKind.TEXT, nullable=True)
    limit = OracleEngine().capabilities().limit(column)
    return None if limit is None else str(limit)


@pytest.mark.parametrize(
    ("column_type", "expected"),
    [
        ("VARCHAR2(45 CHAR)", "45 characters"),
        ("CHAR(2 BYTE)", "2 bytes"),
        ("VARCHAR2(4000 BYTE)", "4000 bytes"),
        ("NVARCHAR2(30)", "30 UTF-16 code units"),
        ("NCHAR(1)", "1 UTF-16 code units"),
        ("CLOB", None),
    ],
)
def test_text_columns_have_the_engines_limits(column_type: str, expected: str | None) -> None:
    assert limit_of(column_type) == expected


def test_excluded_objects_statements_are_left_out() -> None:
    def statement(phase: Phase, name: str, requires: str | None = None) -> Statement:
        return Statement(phase=phase, owner="SHOP", name=name, sql=name, requires=requires)

    schema = Schema(
        schemas=("SHOP",),
        statements=(
            statement(Phase.SCHEMA, "SHOP.KIND"),
            statement(Phase.SCHEMA, "SHOP.SEQ"),
            statement(Phase.TABLE, "SHOP.AUDIT"),
            statement(Phase.INDEX, "SHOP.NOTES_TEXT", "CTXSYS.CONTEXT"),
            statement(Phase.MODULE, "SHOP.KIND"),
            statement(Phase.MODULE, "SHOP.BILLING"),
            statement(Phase.MODULE, "SHOP.BILLING"),
            statement(Phase.MODULE, "SHOP.AUDIT_ROWS"),
            statement(Phase.TRIGGER, "SHOP.AUDIT"),
            statement(Phase.TRIGGER, "SHOP.AUDIT disabled"),
            statement(Phase.TRIGGER, "SHOP.STAMP"),
        ),
        identities=(),
    )

    def ref(kind: ObjectKind, name: str) -> ObjectRef:
        return ObjectRef(kind=kind, namespace=("SHOP",), name=name)

    def kept(*excluded: ObjectRef, omitted: str = "") -> list[tuple[Phase, str]]:
        left = schema.without(frozenset({omitted}), frozenset(excluded))
        return [(s.phase, s.name) for s in left.statements]

    everything = [(s.phase, s.name) for s in schema.statements]
    assert kept() == everything
    assert kept(omitted="CTXSYS.CONTEXT") == [e for e in everything if e[0] is not Phase.INDEX]
    # A package's and a type's body go with it.
    assert kept(ref(ObjectKind.PACKAGE, "BILLING"), ref(ObjectKind.TYPE, "KIND")) == [
        e for e in everything if e[1] not in {"SHOP.BILLING", "SHOP.KIND"}
    ]
    # A trigger is not the table of its name, and what disables it goes with it.
    assert kept(ref(ObjectKind.TRIGGER, "AUDIT")) == [
        e for e in everything if e[0] is not Phase.TRIGGER or e[1] == "SHOP.STAMP"
    ]
    # Nor is a function a trigger, or a table, of its name.
    assert kept(ref(ObjectKind.FUNCTION, "AUDIT")) == everything
    assert kept(ref(ObjectKind.SEQUENCE, "SEQ"))[:2] == [
        (Phase.SCHEMA, "SHOP.KIND"),
        (Phase.TABLE, "SHOP.AUDIT"),
    ]
