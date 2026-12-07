# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The MySQL adapter's pieces that need no server."""

import datetime as dt
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

import pymysql
import pytest

from datadouble.catalog import Column, ColumnKind
from datadouble.engine import EngineError
from datadouble.names import ColumnName, TableName
from datadouble.registry import installed
from datadouble.runtime import Completed, Container, Server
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
from datadouble_mysql import MysqlEngine, parse_url
from datadouble_mysql.errors import (
    MEANINGS,
    TEMPLATES,
    database_error,
    genuine,
    redact,
    tool_error,
)
from datadouble_mysql.introspect import kind_of, require_view_usage
from datadouble_mysql.render import Renderer, native, quote
from datadouble_mysql.server import MysqlServer, Tools, create_user, default_image
from datadouble_mysql.source import field
from datadouble_mysql.working import (
    DatabaseInfo,
    create_database,
    placeholder,
    without_definers,
)

AS_OF = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
C = ColumnName
T = TableName.of("shop", "orders")


def test_conditions() -> None:
    renderer = Renderer(AS_OF)
    assert renderer.condition(AllRows()) == "TRUE"
    assert renderer.condition(NoRows()) == "FALSE"
    assert renderer.condition(ValuesIn((C("id"),), frozenset())) == "FALSE"
    assert renderer.condition(ValuesIn((C("id"),), frozenset({(2,), (1,)}))) == (
        "`id` IN (%(p0)s, %(p1)s)"
    )
    assert renderer.condition(ValuesIn((C("a"), C("b")), frozenset({(1, "x")}))) == (
        "(`a`, `b`) IN ((%(p2)s, %(p3)s))"
    )
    assert renderer.condition(AnyNull((C("a"), C("b")))) == "(`a` IS NULL OR `b` IS NULL)"
    assert renderer.condition(AnyOf((AllRows(), AllOf((NoRows(), Predicate("x > 1")))))) == (
        "(TRUE OR (FALSE AND (x > 1)))"
    )
    assert renderer.params["as_of"] == AS_OF


def test_nested_selections() -> None:
    parent = TableName.of("shop", "customer")
    renderer = Renderer(AS_OF, {parent: Predicate("id < :as_of")})
    query = renderer.select(
        T,
        (C("id"),),
        SelectedBy((C("customer_id"),), parent, (C("id"),), where="kind = 'x'"),
        distinct=True,
    )
    assert query.text == (
        "WITH `dd_selected_0` AS (SELECT * FROM `shop`.`customer` WHERE (id < %(as_of)s)) "
        "SELECT DISTINCT `id` FROM `shop`.`orders` WHERE "
        "`customer_id` IN (SELECT `id` FROM `dd_selected_0` WHERE (kind = 'x'))"
    )
    inline = Renderer(AS_OF).condition(
        SelectedBy((C("a"), C("b")), parent, (C("x"), C("y")), source_condition=AllRows())
    )
    assert inline == "(`a`, `b`) IN (SELECT `x`, `y` FROM `shop`.`customer` WHERE TRUE)"
    with pytest.raises(EngineError, match="no selection"):
        Renderer(AS_OF).condition(SelectedBy((C("a"),), parent, (C("x"),)))


def test_quoting() -> None:
    assert quote("we`ird") == "`we``ird`"
    assert native("x LIKE '50%' AND t < :as_of AND y::int = 1") == (
        "x LIKE '50%%' AND t < %(as_of)s AND y::int = 1"
    )


def test_errors() -> None:
    assert redact("Duplicate entry 'alice@example.com' for key `email`") == (
        "Duplicate entry '…' for key `email`"
    )
    error = pymysql.err.IntegrityError(1062, "Duplicate entry 'x' for key 'p'")
    assert str(database_error(error, "loading")) == (
        "loading failed: [1062 ER_DUP_ENTRY] Duplicate entry '…' for key 'p'"
        " (a row repeats the value of a unique key)"
    )
    assert str(database_error(pymysql.err.InterfaceError(), "loading")) == (
        "loading failed: InterfaceError"
    )
    message = tool_error("mysql", 1, "mysql: [Warning] insecure\nERROR 1 'secret'\n")
    assert str(message) == "mysql exited with status 1: ERROR 1 '…'"
    assert str(tool_error("mysql", 2, "")) == "mysql exited with status 2: no output"


def test_redaction() -> None:
    # Data values are hidden, in every shape listed.
    hidden = {
        "Duplicate entry 'alice@example.com' for key 'users.email'": (
            "Duplicate entry '…' for key 'users.email'"
        ),
        "Duplicate entry 'O'Brien-1' for key 'PRIMARY'": "Duplicate entry '…' for key 'PRIMARY'",
        "Incorrect integer value: 'abc' for column 'age' at row 1": (
            "Incorrect integer value: '…' for column 'age' at row 1"
        ),
        "Incorrect DATE value: '2026-13-01'": "Incorrect DATE value: '…'",
        "Truncated incorrect DOUBLE value: '1x'": "Truncated incorrect DOUBLE value: '…'",
        "Variable 'sql_mode' can't be set to the value of 'NOPE'": (
            "Variable '…' can't be set to the value of '…'"
        ),
        "You have an error in your SQL syntax; check the manual near"
        " 'INSERT INTO t VALUES (' SECRET', 2)' at line 1": (
            "You have an error in your SQL syntax; check the manual near '…' at line 1"
        ),
        "Invalid utf8mb4 character string: 'F09F'": "Invalid utf8mb4 character string: '…'",
        "Cannot convert string 'x\\xF0' from binary to utf8mb4": (
            "Cannot convert string '…' from binary to utf8mb4"
        ),
    }
    for message, redacted in hidden.items():
        assert redact(message) == redacted
    # Object names are kept.
    for message in (
        "Table 'shop.orders' doesn't exist",
        "Unknown column 'nope' in 'field list'",
        "Access denied for user 'app'@'%' to database 'shop'",
        "Data too long for column 'name' at row 1",
        "Check constraint 'orders_chk_1' is violated.",
    ):
        assert redact(message) == message
    # A quoted string nothing classifies is hidden, as before, with its introducer.
    assert redact("Can't connect to MySQL server on 'db' (111)") == (
        "Can't connect to MySQL server on '…' (111)"
    )
    assert redact("x = _utf8mb4'secret' or N'more'") == "x = _utf8mb4'…' or N'…'"
    # An option file line split by a password: a variable is not an object.
    assert redact("mysqldump: [ERROR] unknown variable 'foo=secret'.") == (
        "mysqldump: [ERROR] unknown variable '…'."
    )
    # A user-raised message (SIGNAL) hides every quoted string.
    signal = pymysql.err.OperationalError(1644, "unknown user 'a@b.c' for table 'users'")
    assert str(database_error(signal, "loading")) == (
        "loading failed: [1644 ER_SIGNAL_EXCEPTION] unknown user '…' for table '…'"
        " (a trigger or stored routine raised this error itself, with SIGNAL)"
    )
    # A trigger can SIGNAL with any number, a real one included: only the
    # server's own text for that number keeps names.
    # The number's meaning is still given: it is the number's, whoever chose it.
    for errno, label in ((5001, "5001"), (1062, "1062 ER_DUP_ENTRY")):
        custom = pymysql.err.OperationalError(errno, "unknown user 'x' for table 'users'")
        assert str(database_error(custom, "loading")).startswith(
            f"loading failed: [{label}] unknown user '…' for table '…'"
        )
    duplicate = pymysql.err.IntegrityError(1062, "Duplicate entry 'a@b.c' for key 'users.email'")
    assert str(database_error(duplicate, "loading")) == (
        "loading failed: [1062 ER_DUP_ENTRY] Duplicate entry '…' for key 'users.email'"
        " (a row repeats the value of a unique key)"
    )
    unknown = pymysql.err.OperationalError(1054, "Unknown column 'nope' in 'field list'")
    assert str(database_error(unknown, "loading")) == (
        "loading failed: [1054 ER_BAD_FIELD_ERROR] Unknown column 'nope' in 'field list'"
        " (no column has that name)"
    )
    genuine = tool_error("mysql", 1, "ERROR 1146 (42S02) at line 3: Table 'shop.t' doesn't exist")
    assert str(genuine) == (
        "mysql exited with status 1: ERROR 1146 (42S02) at line 3: Table 'shop.t' doesn't exist"
        " (ER_NO_SUCH_TABLE: no table has that name)"
    )
    signalled = tool_error("mysql", 1, "ERROR 1062 (23000) at line 1: no user 'x' in table 'u'")
    assert str(signalled) == (
        "mysql exited with status 1: ERROR 1062 (23000) at line 1: no user '…' in table '…'"
        " (ER_DUP_ENTRY: a row repeats the value of a unique key)"
    )
    for errno, message in (
        (1064, "You have an error in your SQL syntax; unknown user 'SECRET' near 'x' at line 1"),
        (1452, "Cannot add or update a child row: a foreign key constraint fails (table 'SECRET')"),
    ):
        forged = pymysql.err.OperationalError(errno, message)
        assert "SECRET" not in str(database_error(forged, "loading"))
    syntax = pymysql.err.ProgrammingError(
        1064,
        "You have an error in your SQL syntax; check the manual that corresponds to your MySQL"
        " server version for the right syntax to use near 'x' at line 1",
    )
    assert "near '…' at line 1 (the server" in str(database_error(syntax, "loading"))
    child = pymysql.err.IntegrityError(
        1452,
        "Cannot add or update a child row: a foreign key constraint fails"
        " (`shop`.`orders`, CONSTRAINT `fk` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`))",
    )
    assert "`fk`" in str(database_error(child, "loading"))
    continued = tool_error(
        "mysql",
        1,
        "ERROR 1054 (42S22) at line 1: Unknown column 'a' in 'field list'\nuser 'SECRET'\n",
    )
    assert "SECRET" not in str(continued)
    assert "'a'" not in str(continued)
    dumped = tool_error(
        "mysqldump",
        2,
        "mysqldump: Got error: 1054: unknown user 'SECRET' when using LOCK TABLES\n",
    )
    assert "SECRET" not in str(dumped)
    locked = tool_error(
        "mysqldump",
        2,
        "mysqldump: Got error: 1146: Table 'd.t' doesn't exist when using LOCK TABLES\n",
    )
    assert str(locked) == (
        "mysqldump exited with status 2:"
        " mysqldump: Got error: 1146: Table 'd.t' doesn't exist when using LOCK TABLES"
        " (ER_NO_SUCH_TABLE: no table has that name)"
    )
    two = tool_error(
        "mysql",
        1,
        "ERROR 1146 (42S02) at line 1: Table 'shop.t' doesn't exist\n"
        "ERROR 1049 (42000): Unknown database 'shop'\n",
    )
    assert "'shop.t'" in str(two)
    assert "'shop'" in str(two)
    classed = tool_error("mysql", 1, "ERROR 5001 (45001) at line 1: Table 'x' doesn't exist")
    assert "'x'" not in str(classed)
    raised = tool_error("mysql", 1, "ERROR 1644 (45000) at line 1: no user 'a@b.c' in table 'u'")
    assert (
        str(raised)
        == "mysql exited with status 1: ERROR 1644 (45000) at line 1: no user '…' in table '…'"
        " (ER_SIGNAL_EXCEPTION: a trigger or stored routine raised this error itself, with SIGNAL)"
    )


# The server's own text for every template, as messages_to_clients.txt words it.
_SAMPLES = {
    1030: "Got error 28 - 'No space left on device' from storage engine",
    1036: "Table 'orders' is read only",
    1044: "Access denied for user 'app'@'%' to database 'shop'",
    1045: "Access denied for user 'app'@'10.0.0.5' (using password: YES)",
    1048: "Column 'email' cannot be null",
    1049: "Unknown database 'shop'",
    1050: "Table 'orders' already exists",
    1051: "Unknown table 'shop.orders'",
    1052: "Column 'id' in field list is ambiguous",
    1054: "Unknown column 'nope' in 'field list'",
    1060: "Duplicate column name 'email'",
    1061: "Duplicate key name 'idx_email'",
    1062: "Duplicate entry 'a@b.c' for key 'users.email'",
    1064: (
        "You have an error in your SQL syntax; check the manual that corresponds to your MySQL"
        " server version for the right syntax to use near 'x' at line 1"
    ),
    1068: "Multiple primary key defined",
    1075: (
        "Incorrect table definition; there can be only one auto column and it must be defined"
        " as a key"
    ),
    1091: "Can't DROP 'idx_email'; check that column/key exists",
    1093: "You can't specify target table 'orders' for update in FROM clause",
    1109: "Unknown table 'o' in MULTI DELETE",
    1114: "The table 'orders' is full",
    1136: "Column count doesn't match value count at row 1",
    1142: "UPDATE command denied to user 'app'@'%' for table 'orders'",
    1143: "SELECT command denied to user 'app'@'%' for column 'email' in table 'users'",
    1146: "Table 'shop.orders' doesn't exist",
    1205: "Lock wait timeout exceeded; try restarting transaction",
    1213: "Deadlock found when trying to get lock; try restarting transaction",
    1215: "Cannot add foreign key constraint",
    1227: (
        "Access denied; you need (at least one of) the SUPER, SET_USER_ID privilege(s) for this"
        " operation"
    ),
    1231: "Variable 'sql_mode' can't be set to the value of 'NOPE'",
    1264: "Out of range value for column 'qty' at row 1",
    1265: "Data truncated for column 'status' at row 1",
    1288: "The target table v_orders of the UPDATE is not updatable",
    1292: "Truncated incorrect DOUBLE value: '1x'",
    1300: "Invalid utf8mb4 character string: 'F09F'",
    1305: "FUNCTION shop.mask_email does not exist",
    1347: "'shop.v_orders' is not BASE TABLE",
    1356: (
        "View 'shop.v_orders' references invalid table(s) or column(s) or function(s) or"
        " definer/invoker of view lack rights to use them"
    ),
    1364: "Field 'email' doesn't have a default value",
    1366: "Incorrect integer value: 'abc' for column 'age' at row 1",
    1406: "Data too long for column 'name' at row 1",
    1449: "The user specified as a definer ('root'@'%') does not exist",
    1451: (
        "Cannot delete or update a parent row: a foreign key constraint fails"
        " (`shop`.`orders`, CONSTRAINT `fk` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`))"
    ),
    1452: (
        "Cannot add or update a child row: a foreign key constraint fails"
        " (`shop`.`orders`, CONSTRAINT `fk` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`))"
    ),
    1471: "The target table v_orders of the INSERT is not insertable-into",
    1525: "Incorrect DATE value: '2026-13-01'",
    1822: (
        "Failed to add the foreign key constraint. Missing index for constraint 'fk_user' in"
        " the referenced table 'users'"
    ),
    1824: "Failed to open the referenced table 'users'",
    2006: "MySQL server has gone away",
    2013: "Lost connection to MySQL server during query (timed out)",
    3102: "Expression of generated column 'total' contains a disallowed function.",
    3104: "Cannot define foreign key with ON UPDATE SET NULL clause on a generated column.",
    3105: "The value specified for generated column 'full_name' in table 'users' is not allowed.",
    3106: "'Defining a generated column as primary key' is not supported for generated columns.",
    3107: "Generated column 'code' cannot refer to auto-increment column.",
    3108: "Column 'first_name' has a generated column dependency.",
    3730: (
        "Cannot drop table 'users' referenced by a foreign key constraint 'fk_user' on table"
        " 'orders'."
    ),
    3780: (
        "Referencing column 'user_id' and referenced column 'id' in foreign key constraint"
        " 'fk_user' are incompatible."
    ),
    3819: "Check constraint 'orders_chk_1' is violated.",
    3854: "Cannot convert string 'x\\xF0' from binary to utf8mb4",
}


@pytest.mark.parametrize("code", sorted(_SAMPLES))
def test_every_template_matches_the_servers_text(code: int) -> None:
    sample = _SAMPLES[code]
    assert genuine(code, sample)
    meaning = MEANINGS[code]
    error = database_error(pymysql.err.OperationalError(code, sample), "loading")
    # The server's own text is redacted as a message nobody raised: names stay.
    assert str(error) == (
        f"loading failed: [{code} {meaning.name}] {redact(sample)} ({meaning.text})"
    )


def test_templates_and_meanings_cover_each_other() -> None:
    assert set(_SAMPLES) == set(TEMPLATES)
    assert set(TEMPLATES) <= set(MEANINGS)
    assert all(meaning.name and meaning.text for meaning in MEANINGS.values())


def test_generated_columns_and_schema_errors_keep_their_names() -> None:
    generated = pymysql.err.OperationalError(3105, _SAMPLES[3105])
    assert str(
        database_error(generated, "anonymizing shop.users with the rules for full_name")
    ) == (
        "anonymizing shop.users with the rules for full_name failed:"
        " [3105 ER_NON_DEFAULT_VALUE_FOR_GENERATED_COLUMN] The value specified for generated"
        " column 'full_name' in table 'users' is not allowed. (a statement gave a value to a"
        " generated column, which the server computes from other columns; an anonymization"
        " rule cannot name one, so anonymize the columns it is computed from)"
    )
    for code in (1060, 1061, 1091, 1364, 3780):
        assert "…" not in redact(_SAMPLES[code]), code
    # A message whose number has no template, from a statement in which no user
    # code ran, keeps the names it gives and still hides anything else quoted.
    unknown = pymysql.err.OperationalError(4000, "Column 'c' of table 't' broke on 'secret'")
    assert str(database_error(unknown, "anonymizing", unraised=True)) == (
        "anonymizing failed: [4000] Column 'c' of table 't' broke on '…'"
    )
    assert str(database_error(unknown, "anonymizing")) == (
        "anonymizing failed: [4000] Column '…' of table '…' broke on '…'"
    )
    # A raised value-shaped message still hides its value with unraised.
    forged = pymysql.err.OperationalError(1062, "Duplicate entry 'a@b.c' for key 'k'")
    assert "a@b.c" not in str(database_error(forged, "anonymizing", unraised=True))
    # Errors with no template are hidden whole when anything could have raised them.
    lost = pymysql.err.OperationalError(2013, "Lost connection to MySQL server ('secret')")
    assert "secret" not in str(database_error(lost, "loading"))
    # A runtime failure's own output is not explained as a server error.
    assert "(ER_" not in str(
        tool_error("mysql", 125, "ERROR 1146 (42S02): Table 't' doesn't exist")
    )
    assert str(tool_error("mysql", 1, "ERROR 4000 (HY000): odd")) == (
        "mysql exited with status 1: ERROR 4000 (HY000): odd"
    )


def test_runtime_errors_kept() -> None:
    pulled = tool_error("mysqldump", 125, 'Unable to find image "mysql:8.4.6" locally\n')
    assert str(pulled) == (
        'mysqldump exited with status 125: Unable to find image "mysql:8.4.6" locally'
    )
    assert "'mysqld'" in str(tool_error("mysqld", 126, "cannot run 'mysqld': permission denied"))
    assert str(tool_error("mysql", 1, "ERROR 1062 'secret'")) == (
        "mysql exited with status 1: ERROR 1062 '…'"
    )


def test_fields() -> None:
    assert field(None) == b"\\N"
    assert field(b"plain") == b"plain"
    assert field("tab\there") == b"tab\\there"
    assert field(b"back\\slash\nline") == b"back\\\\slash\\nline"
    assert field(12) == b"12"


def test_urls() -> None:
    assert parse_url("mysql://u%40x:p%2Fw@db.internal/shop") == (
        {"host": "db.internal", "port": "3306", "user": "u@x", "password": "p/w"},
        "shop",
    )
    assert parse_url("mysql://u@db.internal:3307")[1] is None
    for bad in ("postgres://h/db", "mysql:///db"):
        with pytest.raises(EngineError, match="mysql url must look like"):
            parse_url(bad)
    for broken, password in (("se%0Acret", "se\ncret"), ("se%0Dcret", "se\rcret")):
        with pytest.raises(EngineError, match="url's password holds a line break") as caught:
            parse_url(f"mysql://u:{broken}@db.internal/shop")
        assert password not in str(caught.value)
        assert "cret" not in str(caught.value)


def test_kinds_and_placeholders() -> None:
    assert kind_of("INT") is ColumnKind.INTEGER
    assert kind_of("enum") is ColumnKind.OTHER
    assert (
        placeholder(T, Column(name=C("n"), type="varchar(5)", kind=ColumnKind.TEXT, nullable=False))
        == "''"
    )
    with pytest.raises(EngineError, match="no placeholder for g"):
        placeholder(T, Column(name=C("g"), type="point", kind=ColumnKind.OTHER, nullable=False))


def test_default_databases_keep_their_character_sets() -> None:
    script = (
        "USE `shop`;\n"
        "CREATE DATABASE /*!32312 IF NOT EXISTS*/ `shop_eu` /*!40100 CHARACTER SET latin1 */;\n"
        "CREATE DATABASE /*!32312 IF NOT EXISTS*/ `shop` /*!40100 CHARACTER SET utf8mb4 */;\n"
    )
    assert create_database(script, "shop") == (
        "CREATE DATABASE /*!32312 IF NOT EXISTS*/ `shop` /*!40100 CHARACTER SET utf8mb4 */"
    )
    assert create_database("", "shop") == "CREATE DATABASE IF NOT EXISTS `shop`"


def test_dumps_lose_their_definers() -> None:
    dump = "CREATE DEFINER=`root`@`%` VIEW v AS SELECT 1;\nCREATE DEFINER=`a`@`b` TRIGGER t"
    assert without_definers(dump) == "CREATE VIEW v AS SELECT 1;\nCREATE TRIGGER t"


@dataclass
class ScriptedRuntime:
    """Answers every container with ``reply``."""

    reply: Completed

    def run(self, container: Container) -> Completed:
        return self.reply

    def serve(self, container: Container) -> AbstractContextManager[Server]:
        raise NotImplementedError

    def release(self, owner: Path) -> None:
        raise NotImplementedError


def tools(stdout: str = "", stderr: str = "", status: int = 0) -> Tools:
    return Tools(ScriptedRuntime(Completed(status, stdout, stderr)), "mysql:8.4.13")


def test_tools(tmp_path: Path) -> None:
    reply = "/usr/sbin/mysqld  Ver 8.4.13 for Linux on x86_64 (MySQL Community Server - GPL)\n"
    assert tools(stdout=reply).version(tmp_path) == "8.4.13"
    with pytest.raises(EngineError, match="cannot read the MySQL version"):
        tools(stdout="nothing").version(tmp_path)
    with pytest.raises(EngineError, match="mysqld exited with status 3: boom"):
        tools(stderr="boom", status=3).version(tmp_path)
    server = MysqlServer(tools(), tmp_path / "db" / "mysql", tmp_path / "db")
    with pytest.raises(EngineError, match="not running"):
        _ = server.server
    assert default_image("8.4.13") == "mysql:8.4.13"
    script = create_user("x")
    assert "'x'@'%%' IDENTIFIED BY '%s'" in script
    assert '"$DATADOUBLE_PASSWORD"' in script


def test_connections_name_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DD_NO_DATABASE", "mysql://u@db.internal")
    with (
        pytest.raises(EngineError, match="name a database in the mysql url"),
        MysqlEngine().connect({"url": {"env": "DD_NO_DATABASE"}}),
    ):
        pass


def test_engine(tmp_path: Path) -> None:
    engine = installed().engine("mysql")
    assert isinstance(engine, MysqlEngine)
    capabilities = engine.capabilities()
    assert (capabilities.nested, capabilities.hooks, capabilities.expressions) == (True, True, True)
    assert capabilities.version_line == 2  # 8.0 and 8.4 are separate lines
    (tmp_path / "database.json").write_text(
        DatabaseInfo(
            databases=("billing", "shop"), default="shop", server_version="8.4.13"
        ).model_dump_json(),
        "utf-8",
    )
    plan = engine.server(tmp_path, None)
    assert (plan.image, plan.port, plan.database, plan.user, plan.owner) == (
        "mysql:8.4.13",
        3306,
        "shop",
        "datadouble",
        "999:999",
    )
    assert engine.server(tmp_path, "mirror/mysql:8").image == "mirror/mysql:8"


def test_servers_older_than_8_0_13_are_refused() -> None:
    require_view_usage(("8.4.13", 1))
    for row in (("5.7.44", 0), None):
        with pytest.raises(EngineError, match=r"needs MySQL 8\.0\.13 or later"):
            require_view_usage(row)


def limit_of(column_type: str) -> str | None:
    """The limit the adapter gives a text column of ``column_type``, as text."""
    column = Column(name=ColumnName("c"), type=column_type, kind=ColumnKind.TEXT, nullable=True)
    limit = MysqlEngine().capabilities().limit(column)
    return None if limit is None else str(limit)


@pytest.mark.parametrize(
    ("column_type", "expected"),
    [
        ("varchar(255)", "255 characters"),
        ("char(2)", "2 characters"),
        ("tinytext", "255 bytes"),
        ("text", "65535 bytes"),
        ("mediumtext", "16777215 bytes"),
        ("longtext", None),
    ],
)
def test_text_columns_have_the_engines_limits(column_type: str, expected: str | None) -> None:
    assert limit_of(column_type) == expected
