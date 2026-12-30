# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Redis adapter's parts that need no server."""

import io
from collections.abc import Iterator, MutableMapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

import pytest
from redis.exceptions import ResponseError

from datadouble.catalog import ColumnKind
from datadouble.engine import EngineError, Transformation
from datadouble.names import ColumnName, ColumnRef, TableName
from datadouble.planner import PlannedRule
from datadouble.programs import Completed
from datadouble.runtime import Container, Server
from datadouble.settings import parse_settings, remote_keys
from datadouble.spec import ScrubKind, ScrubRule, ShortenOptions, ShortenRule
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
from datadouble_redis import RedisConnection, RedisEngine, engine
from datadouble_redis.driver import (
    Call,
    Client,
    binary,
    failure,
    items,
    number,
    raw,
    redacted,
    text,
    texts,
)
from datadouble_redis.keys import (
    KEY,
    Literals,
    Pattern,
    Row,
    glob,
    matches,
    needed,
    place,
    projected,
)
from datadouble_redis.server import RedisServer, Tools, default_image, start_command
from datadouble_redis.source import (
    Layout,
    database_of,
    key_row,
    namespace,
    read_records,
    server_version,
    write_record,
)
from datadouble_redis.working import Keyspace, anonymize, fill, server_databases

USER = ColumnName("user_id")


def test_keys_are_placed_in_patterns() -> None:
    session = Pattern.parse("session:{}")
    assert place("session:abc:Q9", [session], ":").values == ("abc:Q9",)
    inferred = place("user:42:sessions", [session], ":")
    assert (inferred.pattern, inferred.values, inferred.inferred) == (
        "user:{}:sessions",
        ("42",),
        True,
    )
    assert inferred.key(":") == "42"
    uuid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    assert place(f"cart:{uuid}", [], ":").pattern == "cart:{}"
    assert place("blob:deadbeefcafe", [], ":").pattern == "blob:{}"
    assert place("user:a.b@example.com", [], ":").pattern == "user:{}"
    assert place("config", [], ":").pattern == "config"
    assert place("config", [], ":").key(":") == ""
    with pytest.raises(EngineError, match=r"no \{\} placeholder"):
        Pattern.parse("session:*")


def test_too_many_literals_fail_without_naming_them() -> None:
    literals = Literals(":")
    for name in ("alice", "bob", "carol"):
        literals.add(place(f"user:{name}", [], ":"))
    literals.add(place("session:x", [Pattern.parse("session:{}")], ":"))
    literals.check()
    for number_ in range(20):
        literals.add(place(f"user:name{chr(97 + number_)}x", [], ":"))
    with pytest.raises(EngineError, match="segment 2 after 'user'") as raised:
        literals.check()
    assert "alice" not in str(raised.value)
    first = Literals(":")
    for number_ in range(70):
        first.add(place(f"kind{chr(97 + number_ % 26)}{chr(97 + number_ // 26)}", [], ":"))
    with pytest.raises(EngineError, match="the first segment"):
        first.check()


def test_globs_escape_glob_characters() -> None:
    assert glob("user:{}:sessions") == "user:*:sessions"
    assert glob("odd[1]*?:{}") == r"odd\[1\]\*\?:*"


def test_conditions_are_evaluated_against_keys() -> None:
    row = {KEY: ["42"], USER: ["7"], ColumnName("members"): ["a", "b"]}
    chosen = ValuesIn((USER,), frozenset({("7",)}))
    assert matches(AllRows(), row)
    assert not matches(NoRows(), row)
    assert matches(Predicate("4*"), row)
    assert not matches(Predicate("5*"), {})
    assert matches(chosen, row)
    assert matches(ValuesIn((ColumnName("members"),), frozenset({("b",)})), row)
    assert matches(AnyNull((ColumnName("missing"),)), row)
    assert not matches(AnyNull((USER,)), row)
    assert matches(AnyOf((NoRows(), chosen)), row)
    assert not matches(AllOf((AllRows(), NoRows())), row)
    with pytest.raises(EngineError, match="strategy B"):
        matches(SelectedBy((USER,), TableName.of("db0", "user:{}"), (KEY,)), row)
    assert needed(AnyOf((Predicate("1*"), AllOf((chosen, AnyNull((USER,))))))) == {KEY, USER}
    assert needed(AllRows()) == set()
    assert projected([row, {KEY: ["43"]}], (KEY, USER)) == {("42", "7"), ("43", None)}


def test_replies_and_errors() -> None:
    assert text(b"caf\xc3\xa9") == "café"
    assert raw(text(b"\xff")) == b"\xff"
    assert text(7) == "7"
    assert number(b"12") == 12
    assert number(3) == 3
    assert items((b"a",)) == [b"a"]
    assert texts([b"a", b"b"]) == ["a", "b"]
    with pytest.raises(EngineError, match="array reply"):
        items(b"a")
    coded = failure(ResponseError("WRONGTYPE alice@example.com is a hash"), "reading")
    assert str(coded) == "reading failed: ResponseError (WRONGTYPE)"
    plain = failure(ResponseError("user script: alice@example.com"), "anonymizing")
    assert str(plain) == "anonymizing failed: ResponseError"
    assert binary(b"x") == b"x"
    assert binary(7) == b"7"
    leaky = "ERR alice@example.com"
    with (
        pytest.raises(EngineError, match=r"^saving failed: ResponseError \(ERR\)$"),
        redacted("saving"),
    ):
        raise ResponseError(leaky)
    with redacted("nothing"):
        pass


def test_extract_records_round_trip(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    write_record(buffer, b"user:1", b"\x00dump")
    write_record(buffer, b"user:2", b"")
    path = tmp_path / "00000.keys"
    path.write_bytes(buffer.getvalue())
    assert list(read_records(path)) == [(b"user:1", b"\x00dump"), (b"user:2", b"")]
    path.write_bytes(buffer.getvalue()[:-3])
    with pytest.raises(EngineError, match="truncated"):
        list(read_records(path))
    path.write_bytes(buffer.getvalue() + b"\x00")
    with pytest.raises(EngineError, match="truncated"):
        list(read_records(path))


def test_names_settings_and_servers() -> None:
    assert namespace(3) == "db3"
    assert database_of(TableName.of("db12", "user:{}")) == 12
    assert fill("user:{}:sessions", "42", ":") == "user:42:sessions"
    assert fill("pair:{}:{}", "1:2:3", ":") == "pair:1:2:3"
    with pytest.raises(EngineError, match="needs 2 values"):
        fill("pair:{}:{}", "1", ":")
    connection = parse_settings(
        RedisConnection,
        {"url": {"env": "X"}, "databases": [2, 0, 2], "patterns": ["s:{}"]},
        "redis connection",
    )
    assert connection.layout().databases == (0, 2)
    with pytest.raises(EngineError, match="placeholder"):
        parse_settings(RedisConnection, {"url": {"env": "X"}, "patterns": ["s:*"]}, "c").layout()
    assert server_databases(connection.layout()) == 16
    assert default_image("8.10.3") == "redis:8.10.3"
    assert '--save ""' in start_command("/d", 16, persist=False)
    assert "--loadmodule" in start_command("/d", 16, persist=False)
    assert "--save" not in start_command("/d", 16, persist=True)
    engine = RedisEngine()
    assert (engine.name, engine.owner) == ("redis", "999:999")
    assert engine.capabilities().nested is False
    assert engine.capabilities().version_line == 2  # each minor writes its own RDB version


@dataclass
class _Failing:
    """A container runtime whose containers fail."""

    def run(self, container: Container) -> Completed:
        return Completed(1, "", f"no {container.image}")

    def serve(self, container: Container) -> AbstractContextManager[Server]:
        raise NotImplementedError

    def release(self, owner: Path) -> None:
        raise NotImplementedError


def test_tools_and_servers_report_failures(tmp_path: Path) -> None:
    tools = Tools(_Failing(), "redis:0")
    with pytest.raises(EngineError, match="cannot read the Redis version: 'no redis:0'"):
        tools.version(tmp_path)
    with pytest.raises(EngineError, match="not running"):
        _ = RedisServer(tools, tmp_path, tmp_path, 16).server
    assert engine().name == "redis"
    # Key patterns are on the source, so `ci init` never mounts them.
    assert remote_keys(engine) == (("connection", "patterns"),)


@dataclass
class _Silent:
    """A connection to a server whose INFO leaves out its version."""

    response_callbacks: MutableMapping[str, object]

    def execute_command(self, *arguments: object) -> object:
        return b"# Server\r\nredis_mode:standalone\r\n"

    def execute(self, *, raise_on_error: bool = True) -> list[object]:
        raise NotImplementedError

    def pipeline(self, *, transaction: bool = True) -> "_Silent":
        raise NotImplementedError

    def close(self) -> None:
        pass


def test_a_server_must_report_its_version() -> None:
    with pytest.raises(EngineError, match="did not report its version"):
        server_version(Client(_Silent({})))


class _Scripted(Client):
    """A client that keeps the commands it is given."""

    def __init__(self) -> None:
        super().__init__(_Silent({}))
        self.sent: list[Call] = []

    def commands(self, calls: Sequence[Call]) -> list[object]:
        self.sent.extend(calls)
        return []


class _Keys(Keyspace):
    """One table's keys, of one kind."""

    def __init__(self, kind: str, row: Row) -> None:
        self.held = kind, row
        self.scripted = _Scripted()
        self.layout = Layout(databases=(0,), separator=":", patterns=())

    def client(self, table: TableName) -> Client:
        return self.scripted

    def rows(self, table: TableName) -> Iterator[tuple[bytes, str, Row]]:
        kind, row = self.held
        yield b"recent", kind, row


@pytest.mark.parametrize("scrubbed", [False, True])
@pytest.mark.parametrize("kind", ["list", "set", "zset"])
def test_members_of_a_set_are_never_cut(kind: str, *, scrubbed: bool) -> None:
    """Two members cut to the same text would become one, and a row would lose data."""
    errors = ["error: disk full on a", "error: disk full on b"]
    cut = ShortenOptions(characters=5)
    rule = PlannedRule(
        column=ColumnRef(TableName.of("db0", "recent"), ColumnName("members")),
        kind=ColumnKind.TEXT,
        type=kind,
        rule=ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=cut)
        if scrubbed
        else ShortenRule(shorten=cut),
    )
    keys = _Keys(kind, {ColumnName("members"): errors})
    transformation = Transformation((rule,), lambda _r, values: {v: v[:5] for v in values}, ())
    if kind == "list":
        anonymize(keys, rule, transformation)
        assert keys.scripted.sent == [
            ("DEL", b"recent"),
            ("RPUSH", b"recent", b"error", b"error"),
        ]
        return
    assert kind in RedisEngine().capabilities().set_types
    with pytest.raises(EngineError, match="a key holds a set") as caught:
        anonymize(keys, rule, transformation)
    assert "disk" not in str(caught.value)
    assert keys.scripted.sent == []


def test_keys_gone_since_listing_have_only_their_name() -> None:
    assert key_row("gone", "none", None) == {ColumnName("_key"): ["gone"]}
