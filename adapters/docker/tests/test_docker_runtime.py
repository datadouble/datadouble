# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Docker container runtime, against the Docker-in-Docker daemon.

The test runner and the daemon share the volume temporary files live on, at
the same path, as a production work directory must be shared with its daemon.
"""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

import datadouble_docker.runtime as docker_module
from datadouble.programs import Completed, locate, run_program
from datadouble.runtime import Container, ContainerError, ContainerRuntime, server_name
from datadouble_docker.runtime import DockerRuntime, DockerRuntimeSettings, docker_runtime

pytestmark = pytest.mark.integration

IMAGE = "postgres:18-trixie@sha256:e3d24f6906d0760bf4da0dae872415391ededefad23fd471c47dc53b0ddf3c42"
LOOP = "trap 'exit 0' INT TERM; touch /tmp/ready; while :; do sleep 0.2; done"


def runtime(**settings: str | int) -> ContainerRuntime:
    address = os.environ.get("DATADOUBLE_TEST_DOCKER_ADDRESS", "127.0.0.1")
    return docker_runtime({"publish": "0.0.0.0", "address": address, **settings})  # noqa: S104 - published inside the test daemon only


def server(tmp_path: Path, script: str = LOOP) -> Container:
    return Container(
        image=IMAGE,
        command=("sh", "-c", script),
        owner=tmp_path / "stage",
        port=5432,
        ready=("test", "-f", "/tmp/ready"),  # noqa: S108 - a path inside the container
    )


def test_jobs_share_files_and_receive_secrets(tmp_path: Path) -> None:
    shared = tmp_path / "shared, with a comma"
    shared.mkdir()
    done = runtime(network="bridge").run(
        Container(
            image=IMAGE,
            command=("sh", "-c", f'id -u; echo "$TOKEN $MODE" > "{shared}/out"'),
            owner=tmp_path / "stage",
            mounts=(shared,),
            env={"MODE": "plain"},
            secrets={"TOKEN": "s3cret"},
        )
    )
    assert done.status == 0, done.stderr
    assert done.stdout.strip() == str(os.getuid())
    written = shared / "out"
    assert written.read_text("utf-8") == "s3cret plain\n"
    assert written.stat().st_uid == os.getuid()
    failed = runtime().run(
        Container(image=IMAGE, command=("sh", "-c", "echo no >&2; exit 3"), owner=tmp_path)
    )
    assert (failed.status, failed.stderr.strip()) == (3, "no")


def test_missing_mounts_are_refused_not_created(tmp_path: Path) -> None:
    missing = tmp_path / "cleared"
    refused = runtime().run(
        Container(image=IMAGE, command=("true",), owner=tmp_path, mounts=(missing,))
    )
    assert refused.status != 0
    assert "does not exist" in refused.stderr
    assert not missing.exists()


def test_servers_publish_execute_and_stop(tmp_path: Path) -> None:
    with runtime().serve(server(tmp_path)) as running:
        assert running.endpoint.port > 0
        assert running.endpoint.host == os.environ.get(
            "DATADOUBLE_TEST_DOCKER_ADDRESS", "127.0.0.1"
        )
        done = running.execute(["sh", "-c", 'echo "$WORD"'], {"WORD": "inside"})
        assert done.stdout.strip() == "inside"


def test_server_failures(tmp_path: Path) -> None:
    with (
        pytest.raises(ContainerError, match="stopped while starting: going away"),
        runtime().serve(server(tmp_path, "echo going away; exit 3")),
    ):
        pass
    never = server(tmp_path, "trap 'exit 0' INT TERM; while :; do sleep 0.2; done")
    with (
        pytest.raises(ContainerError, match="was not ready after 1 seconds"),
        runtime(ready_seconds=1).serve(never),
    ):
        pass
    unclean = server(
        tmp_path, "trap 'echo bye; exit 4' INT TERM; touch /tmp/ready; while :; do sleep 0.2; done"
    )
    with pytest.raises(ContainerError, match="exited with status 4: bye"), runtime().serve(unclean):
        pass
    portless = Container(image=IMAGE, command=("true",), owner=tmp_path)
    with pytest.raises(ContainerError, match="needs a port"), runtime().serve(portless):
        pass
    with (
        pytest.raises(ContainerError, match=r"starting postgres:18.*failed"),
        runtime().serve(Container(image=IMAGE, command=("/nonexistent",), owner=tmp_path, port=1)),
    ):
        pass


def test_server_logs_name_the_exception(tmp_path: Path) -> None:
    script = "echo starting; echo 'java.lang.IllegalStateException: locked' >&2; echo died; exit 1"
    with (
        pytest.raises(
            ContainerError, match=r"stopped while starting: .*IllegalStateException: locked"
        ),
        runtime().serve(server(tmp_path, script)),
    ):
        pass


def docker(*arguments: str) -> Completed:
    binary = locate("docker")
    assert binary is not None
    return run_program(binary, arguments)


def start_late(name: str) -> str:
    """Start what a killed attempt asked for just before it died: a container under ``name``."""
    started = docker("run", "--detach", "--name", name, "--entrypoint", "sleep", IMAGE, "60")
    assert started.status == 0, started.stderr
    return started.stdout.strip()


def test_a_killed_attempts_late_server_is_replaced(tmp_path: Path) -> None:
    """A container a killed attempt started under the server's name is removed first."""
    serving = server(tmp_path)
    with server_name(serving) as name:
        pass
    late = start_late(name)
    with runtime().serve(serving) as running:
        assert running.execute(["true"]).status == 0
        assert docker("inspect", "--format", "{{.Id}}", name).stdout.strip() != late
        assert docker("inspect", late).status != 0
    assert docker("inspect", name).status != 0


def test_a_late_server_appearing_while_starting_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The killed attempt's container may appear between the removal and the start."""
    serving = server(tmp_path)
    with server_name(serving) as name:
        pass
    appearances = [1]

    def racing(
        binary: str, arguments: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> Completed:
        done = run_program(binary, arguments, env=env)
        if list(arguments) == ["rm", "--force", name] and appearances:
            appearances.pop()
            start_late(name)
        return done

    monkeypatch.setattr(docker_module, "run_program", racing)
    with runtime().serve(serving) as running:
        assert running.execute(["true"]).status == 0
    # Docker may still be making the late container after the first removal,
    # so it can take the name again: the runtime keeps removing it.
    appearances[:] = [1, 1, 1]
    with runtime().serve(serving) as running:
        assert running.execute(["true"]).status == 0
    # A container that holds the name past the deadline is someone else's.
    monkeypatch.setattr(docker_module, "LATE_SECONDS", 0)
    appearances[:] = [1]
    with (
        pytest.raises(ContainerError, match="was still in use after 0 seconds"),
        runtime().serve(serving),
    ):
        pass
    assert docker("inspect", name).status != 0


def test_release_removes_leftovers(tmp_path: Path) -> None:
    docker = runtime()
    assert isinstance(docker, DockerRuntime)
    other = docker.serve(server(tmp_path / "elsewhere"))
    other.__enter__()
    left = docker.serve(server(tmp_path / "load"))
    left.__enter__()
    docker.release(tmp_path / "load")
    with pytest.raises(ContainerError, match="stopping the server failed"):
        left.__exit__(None, None, None)
    other.__exit__(None, None, None)


def test_missing_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ContainerError, match="docker command was not found"):
        DockerRuntime(DockerRuntimeSettings()).run(server(tmp_path))
