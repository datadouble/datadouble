# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Running the PostgreSQL programs through a container runtime, with a scripted one."""

import socket
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from datadouble.engine import EngineError
from datadouble.registry import installed
from datadouble.runtime import Completed, Container, Endpoint
from datadouble_postgres import PostgresEngine
from datadouble_postgres.cluster import Cluster, Tools, default_image
from datadouble_postgres.errors import database_error
from datadouble_postgres.working import DatabaseInfo


@dataclass
class ScriptedServer:
    endpoint: Endpoint
    commands: list[list[str]] = field(default_factory=list[list[str]])

    def execute(self, command: Sequence[str], env: Mapping[str, str] | None = None) -> Completed:
        self.commands.append(list(command))
        return Completed(status=0, stdout="done", stderr="")


@dataclass
class ScriptedRuntime:
    """Answers every container with ``reply``; serves on a port nothing listens on."""

    reply: Completed
    ran: list[Container] = field(default_factory=list[Container])

    def run(self, container: Container) -> Completed:
        self.ran.append(container)
        return self.reply

    @contextmanager
    def serve(self, container: Container) -> Generator[ScriptedServer]:
        self.ran.append(container)
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = int(unused.getsockname()[1])
        yield ScriptedServer(Endpoint(host="127.0.0.1", port=port))

    def release(self, owner: Path) -> None:
        raise NotImplementedError


def tools(tmp_path: Path, stdout: str = "", stderr: str = "", status: int = 0) -> Tools:
    runtime = ScriptedRuntime(Completed(status=status, stdout=stdout, stderr=stderr))
    return Tools(runtime, "postgres:18-trixie", tmp_path / "home")


def test_programs_run_as_the_wrapped_user(tmp_path: Path) -> None:
    made = tools(tmp_path, stdout="postgres (PostgreSQL) 18.6 (Debian)")
    assert made.version() == "18.6"
    assert isinstance(made.runtime, ScriptedRuntime)
    (container,) = made.runtime.ran
    assert container.command == ("postgres", "--version")
    assert container.image == "postgres:18-trixie"
    assert container.env["LD_PRELOAD"] == "libnss_wrapper.so"
    passwd = Path(container.env["NSS_WRAPPER_PASSWD"]).read_text("utf-8")
    assert passwd.startswith("datadouble:x:")
    assert (
        (tmp_path / "home" / "pg_hba.conf")
        .read_text("utf-8")
        .startswith("host all all 127.0.0.1/32 trust")
    )
    assert container.mounts == (tmp_path / "home",)


def test_failures_are_redacted(tmp_path: Path) -> None:
    failing = tools(
        tmp_path,
        stderr='ERROR:  bad "secret" value\nDETAIL:  Key (x)=(1)\n',
        status=3,
    )
    with pytest.raises(EngineError) as caught:
        failing.run("pg_dump", [], tmp_path)
    assert str(caught.value) == 'pg_dump exited with status 3: ERROR:  bad "…" value'
    with pytest.raises(EngineError, match="cannot read the PostgreSQL version"):
        tools(tmp_path, stdout="something else").version()


def test_clusters(tmp_path: Path) -> None:
    made = tools(tmp_path)
    cluster = Cluster(made, tmp_path / "db" / "pgdata", tmp_path / "db", [tmp_path / "extract"])
    with pytest.raises(EngineError, match="not running"):
        _ = cluster.server
    with cluster.running():
        assert cluster.execute("pg_restore", ["x"]) == "done"
        assert cluster.local_conninfo("shop") == "host=127.0.0.1 dbname=shop user=postgres"
        with pytest.raises(EngineError, match="connecting to the working database failed"):
            cluster.connect("shop")
    assert isinstance(made.runtime, ScriptedRuntime)
    (served,) = made.runtime.ran
    assert served.port == 5432
    assert served.mounts == (tmp_path / "home", tmp_path / "db", tmp_path / "extract")
    assert set(served.secrets) == {"DATADOUBLE_PASSWORD"}
    assert served.secrets["DATADOUBLE_PASSWORD"] not in " ".join(served.command)


def test_images() -> None:
    assert default_image("16.4") == "postgres:16.4-trixie"


def test_raised_database_errors_hide_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    for sqlstate, context in (
        ("P0001", None),
        ("23505", "PL/pgSQL function f() line 1"),
        ("XX000", 'PL/Python function "f"'),
        ("38000", 'PL/Perl function "f"'),
    ):
        diag = SimpleNamespace(
            sqlstate=sqlstate,
            context=context,
            message_primary='unknown user "a@b.c" for role "app"',
            schema_name=None,
            table_name=None,
            column_name=None,
            constraint_name=None,
        )

        def read(_: object, found: SimpleNamespace = diag) -> SimpleNamespace:
            return found

        monkeypatch.setattr(psycopg.errors.RaiseException, "diag", property(read))
        error = database_error(psycopg.errors.RaiseException(), "loading")
        assert str(error) == (
            f'loading failed: [{sqlstate}] unknown user "…" for role "…"'
            " (a function or trigger raised this error itself)"
        )


def test_database_errors_say_what_they_mean(monkeypatch: pytest.MonkeyPatch) -> None:
    diag = SimpleNamespace(
        sqlstate="428C9",
        context=None,
        message_primary='column "full_name" can only be updated to DEFAULT',
        schema_name=None,
        table_name=None,
        column_name=None,
        constraint_name=None,
    )
    monkeypatch.setattr(psycopg.errors.GeneratedAlways, "diag", property(lambda _: diag))
    error = database_error(psycopg.errors.GeneratedAlways(), "anonymizing public.users")
    assert str(error) == (
        'anonymizing public.users failed: [428C9 generated_always] column "full_name" can'
        " only be updated to DEFAULT (a statement gave a value to a generated column, which the"
        " server computes from other columns; an anonymization rule cannot name one, so"
        " anonymize the columns it is computed from)"
    )
    diag.sqlstate = "XX999"
    assert str(database_error(psycopg.errors.GeneratedAlways(), "x")).startswith(
        "x failed: [XX999] "
    )
    diag.sqlstate = None
    assert str(database_error(psycopg.errors.GeneratedAlways(), "x")) == (
        'x failed: column "full_name" can only be updated to DEFAULT'
    )


def test_database_errors_without_details() -> None:
    error = database_error(psycopg.errors.UniqueViolation(), "loading")
    assert str(error) == "loading failed: UniqueViolation"


def test_the_adapter_is_installed(tmp_path: Path) -> None:
    engine = installed().engine("postgres")
    assert isinstance(engine, PostgresEngine)
    assert engine.name == "postgres"
    capabilities = engine.capabilities()
    assert (capabilities.nested, capabilities.joins_outermost) == (True, False)
    info = DatabaseInfo(
        databases=("billing", "shop"), default="shop", server_version="18.1", partitioned=()
    )
    (tmp_path / "database.json").write_text(info.model_dump_json(), "utf-8")
    plan = engine.server(tmp_path, None)
    assert (plan.image, plan.database, plan.ready[-1]) == (
        "postgres:18.1-trixie",
        "shop",
        "--dbname=shop",
    )
