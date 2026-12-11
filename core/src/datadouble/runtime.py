# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Running engine software in the vendor's container images.

Working databases, restores for verification and engine tools such as
``pg_dump`` run in containers from the engine vendor's images, so Datadouble
itself needs no engine binaries. A container runtime adapter starts them:
``docker`` for any Docker-compatible daemon, ``kubernetes`` for pods.

Every container sees the paths it is given at the same absolute path as
Datadouble, and runs as Datadouble's own user and group, so files written on
either side can be read and removed by the other. Containers are labelled with
the stage directory they serve, so the core can remove what an interrupted
attempt left behind.

A killed run can leave a server's start in flight: the ``docker`` or
``kubectl`` command it ran outlives it and starts the server a moment later,
possibly after the resumed run has cleared the stage and made it again. So
runtimes name servers with :func:`server_name`, which gives the same name in
every attempt, and replace any container already under that name before
starting their own. The late container and the resumed run's can't both exist,
so they never share a data path.

Runtime adapters register under the ``datadouble.runtimes`` entry point group;
the entry point names a callable that takes the adapter's settings and returns
a :class:`ContainerRuntime`.
"""

import hashlib
import itertools
import os
import re
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue, TypeAdapter, ValidationError

from datadouble.programs import Completed

__all__ = [
    "Completed",
    "Container",
    "ContainerError",
    "ContainerRuntime",
    "Endpoint",
    "RuntimeFactory",
    "Server",
    "absolute",
    "check",
    "identity",
    "log_reason",
    "runtime_failure",
    "server_name",
]


class ContainerError(Exception):
    """A container that could not be run; the message is safe to show and log."""


@dataclass(frozen=True, slots=True)
class Container:
    """A container to run.

    ``secrets`` reach the container's environment through the runtime's secret
    channel, never a command line or a pod spec. ``port`` is the TCP port a
    server listens on; ``ready`` is a command run inside the container that
    succeeds once it accepts connections. An empty ``command`` runs the
    image's own entrypoint, as the span-model server's does.
    """

    image: str
    command: tuple[str, ...]
    owner: Path
    """The stage directory the container serves, for cleanup after an interruption."""
    mounts: tuple[Path, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    secrets: Mapping[str, str] = field(default_factory=dict[str, str])
    port: int | None = None
    ready: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where Datadouble reaches a server's port."""

    host: str
    port: int


class Server(Protocol):
    """A running server container."""

    @property
    def endpoint(self) -> Endpoint:
        """Where Datadouble connects to the server's port."""
        ...

    def execute(self, command: Sequence[str], env: Mapping[str, str] | None = None) -> Completed:
        """Run a command inside the container, as its user, and wait for it."""
        ...


class ContainerRuntime(Protocol):
    """Starts containers from vendor images."""

    def run(self, container: Container) -> Completed:
        """Run a container to completion and remove it."""
        ...

    def serve(self, container: Container) -> AbstractContextManager[Server]:
        """Start a server, wait until ``ready`` succeeds, and stop it cleanly on exit.

        The server is named with :func:`server_name`, and starting it first
        removes any container of that name this process isn't running, such as
        one a killed attempt asked for just before it died. Stopping sends the
        server its normal termination signal and waits, so its files are
        consistent once the block ends.
        """
        ...

    def release(self, owner: Path) -> None:
        """Remove every container labelled with ``owner`` or a directory under it."""
        ...


type RuntimeFactory = Callable[[Mapping[str, JsonValue]], ContainerRuntime]

NO_RUNTIME = (
    "the spec has no `runtime`, so it can't run {what} in a container; give it one"
    " (`runtime: {{docker: {{}}}}` or `{{kubernetes: ...}}`)"
)


class NoRuntime:
    """The runtime of a spec without one, whose engine runs no containers.

    Nothing was ever started, so releasing does nothing; starting anything
    fails with :class:`ContainerError`, naming the image it needed.
    """

    def run(self, container: Container) -> Completed:
        """Fail: there is no runtime to run ``container`` in."""
        raise ContainerError(NO_RUNTIME.format(what=container.image))

    def serve(self, container: Container) -> AbstractContextManager[Server]:
        """Fail: there is no runtime to start ``container`` in."""
        raise ContainerError(NO_RUNTIME.format(what=container.image))

    def release(self, owner: Path) -> None:
        """Nothing to remove."""


def identity() -> str:
    """Datadouble's own ``uid:gid``, which containers run as."""
    return f"{os.getuid()}:{os.getgid()}"


_RUNTIME_STATUSES = frozenset({125, 126, 127})


def runtime_failure(status: int) -> bool:
    """Whether exit ``status`` reports the container runtime failing, not the program.

    ``docker run`` and ``podman run`` exit with 125 when they fail before the
    program starts (an image that cannot be pulled, an option the daemon
    refuses), and with 126 or 127, as a shell does, when the command cannot be
    run or is not found; ``docker exec`` and the ``kubernetes`` runtime's
    ``sh`` wrapper exit with 126 and 127 the same way. That output is the
    runtime's own and holds no data, so engine adapters that redact a failed
    program's output keep it whole (decision 139). A program exiting with one
    of these statuses itself is not told apart; the engines' tools do not.
    """
    return status in _RUNTIME_STATUSES


def check(completed: Completed, what: str) -> Completed:
    """``completed`` if it succeeded; otherwise an error naming ``what`` and its last line.

    Engine adapters whose tools may print data values redact them first and
    use their own check instead.
    """
    if completed.status == 0:
        return completed
    message = f"{what} failed: {completed.last_error()}"
    raise ContainerError(message)


def absolute(paths: Sequence[Path]) -> tuple[Path, ...]:
    """Paths made absolute, as the runtime mounts them."""
    return tuple(path.resolve() for path in paths)


_NAMES: set[str] = set()
_NAMING = threading.Lock()


@contextmanager
def server_name(container: Container, *scope: str) -> Generator[str]:
    """A name for ``container``'s server that every attempt of a run gives it, held for the block.

    The name is made from ``scope`` (anything else that says where the files
    are, such as a Kubernetes claim), the owner and the mounts, so a server
    that a killed attempt started late gets the resumed attempt's name. It
    ends in a number: servers this process runs at the same time on the same
    paths get the next free one, while the first always gets 0. Commands and
    environments are left out, since they may hold values made for each start.
    """
    parts = [*scope, *(str(path) for path in absolute([container.owner, *container.mounts]))]
    digest = hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]
    with _NAMING:
        name = next(
            candidate
            for number in itertools.count()
            if (candidate := f"datadouble-{digest}-{number}") not in _NAMES
        )
        _NAMES.add(name)
    try:
        yield name
    finally:
        with _NAMING:
            _NAMES.discard(name)


LOG_LINES = 50
"""How many of a stopped server's last log lines :func:`log_reason` reads."""
_EXCEPTION = re.compile(r"\b\w*(?:Exception|Error)\b")
_REASON_LENGTH = 300
_STRUCTURED: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])
_ECS_FIELDS = ("message", "error.type", "error.message")


def _readable(line: str) -> str:
    """``line``, or for a log record in Elastic Common Schema its message and error."""
    if not line.startswith("{"):
        return line
    try:
        record = _STRUCTURED.validate_json(line)
    except ValidationError:
        return line
    parts = [value for key in _ECS_FIELDS if isinstance(value := record.get(key), str)]
    return ": ".join(parts) or line


def log_reason(log: str) -> str:
    """The line of a stopped server's log that best says why it stopped.

    That is the first line naming an exception, such as Java's
    ``IllegalStateException`` or Python's ``ValueError``, since a wrapper
    script's last words usually hide it; otherwise the last line. A record
    in Elastic Common Schema, as Elasticsearch logs, is shortened to its
    ``message``, ``error.type`` and ``error.message``, leaving out the stack
    trace. The result is cut to 300 characters. The runtime can't tell a data
    value from other text, so it shows one line and no more.
    """
    lines = [line.strip() for line in log.strip().splitlines() if line.strip()]
    if not lines:
        return "no output"
    reason = _readable(next((line for line in lines if _EXCEPTION.search(line)), lines[-1]))
    return reason if len(reason) <= _REASON_LENGTH else reason[: _REASON_LENGTH - 1] + "…"
