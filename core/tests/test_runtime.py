# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import json
import os
from pathlib import Path

import pytest

from datadouble.registry import Registry, RegistryError
from datadouble.runtime import (
    Completed,
    Container,
    ContainerError,
    absolute,
    check,
    identity,
    log_reason,
    runtime_failure,
    server_name,
)
from fake_engine import FakeRuntime


def test_check() -> None:
    done = Completed(status=0, stdout="ok", stderr="")
    assert check(done, "x") is done
    with pytest.raises(ContainerError, match="dumping failed: last"):
        check(Completed(status=1, stdout="", stderr="first\nlast\n"), "dumping")
    with pytest.raises(ContainerError, match="dumping failed: status 3"):
        check(Completed(status=3, stdout="", stderr=""), "dumping")


def test_runtime_failure() -> None:
    assert [status for status in range(256) if runtime_failure(status)] == [125, 126, 127]


def test_paths_and_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert absolute([Path("a")]) == (tmp_path.resolve() / "a",)
    assert identity() == f"{os.getuid()}:{os.getgid()}"


def test_registry_runtimes() -> None:
    runtime = FakeRuntime()
    registry = Registry(engines={}, stores={}, runtimes={"fake": lambda _settings: runtime})
    assert registry.runtime("fake", {}) is runtime
    with pytest.raises(RegistryError, match=r"no container runtime named 'docker'.*fake"):
        registry.runtime("docker", {})
    with pytest.raises(RegistryError, match=r"\(installed: none\)"):
        Registry(engines={}, stores={}).runtime("docker", {})


def test_server_names_are_the_same_in_every_attempt(tmp_path: Path) -> None:
    """A killed attempt's late server gets the resumed attempt's name, so the two can't coexist."""
    stage = tmp_path / "transform"
    first = Container(image="a", command=("x",), owner=stage, mounts=(stage / "data",))
    # Commands and environments may hold values made for each start.
    again = Container(
        image="b", command=("y",), owner=stage, mounts=(stage / "data",), env={"K": "v"}
    )
    with server_name(first) as name:
        pass
    assert name.startswith("datadouble-")
    assert name.endswith("-0")
    with server_name(again) as same:
        assert same == name
        # Another server on the same paths, at the same time, gets the next number.
        with server_name(first) as second, server_name(first) as third:
            assert (second, third) == (name[:-1] + "1", name[:-1] + "2")
        with server_name(first) as reused:
            assert reused == name[:-1] + "1"
    elsewhere = Container(image="a", command=("x",), owner=stage, mounts=(stage / "other",))
    with server_name(elsewhere) as other, server_name(first, "claim") as scoped:
        assert len({name, other, scoped}) == 3


def test_log_reasons() -> None:
    assert log_reason("") == "no output"
    assert log_reason("starting\n  \ngoing away\n") == "going away"
    log = (
        "[INFO] starting\n"
        "java.lang.IllegalStateException: failed to obtain node locks\n"
        "\tat org.example.Node.lock(Node.java:1)\n"
        "Caused by: java.io.IOException: locked\n"
        "ERROR: the node died while starting, exit code: 1\n"
    )
    assert log_reason(log) == "java.lang.IllegalStateException: failed to obtain node locks"
    assert log_reason("ValueError: no model\n") == "ValueError: no model"
    # Words that only contain the suffix are not exceptions.
    assert log_reason("ExceptionsHelper loaded\nERROR: died\n") == "ERROR: died"
    # Elasticsearch's own records, in Elastic Common Schema, lose their stack traces.
    record = {
        "log.level": "ERROR",
        "message": "fatal exception while booting Elasticsearch",
        "error.type": "java.lang.IllegalStateException",
        "error.message": "failed to obtain node locks, tried [/work/data]",
        "error.stack_trace": "java.lang.IllegalStateException: ...\\n\\tat " + "x" * 400,
    }
    log = (
        '{"message": "loaded module [x]"}\n' + json.dumps(record) + "\nERROR: died, exit code: 1\n"
    )
    assert log_reason(log) == (
        "fatal exception while booting Elasticsearch: java.lang.IllegalStateException:"
        " failed to obtain node locks, tried [/work/data]"
    )
    # Other JSON is shown as it is.
    assert log_reason('{"msg": "DBException in initAndListen"}') == (
        '{"msg": "DBException in initAndListen"}'
    )
    assert log_reason('{"Error": [}') == '{"Error": [}'
    long = log_reason("RuntimeError: " + "x" * 400)
    assert len(long) == 300
    assert long.endswith("…")
