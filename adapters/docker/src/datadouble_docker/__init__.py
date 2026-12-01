# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Docker replicate adapter for Datadouble.

Spec settings::

    replicate:
      using:
        docker-volume:
          kind: instance            # or volume (the default)
          server_image: postgres:18-trixie@sha256:...   # optional
          host: db-clones.internal  # how consumers reach published ports
          network: ci               # optional

A copy is a volume named ``datadouble-<copy id>``, filled by streaming the
staged image into a short-lived container as a tar archive, so it works the
same against a local or a remote daemon. An instance copy also runs the
engine's server on the volume, with a generated password. A group's files,
when the spec has them, go into a second volume, ``datadouble-<copy id>-files``,
even for an instance copy: they have no server. Everything is done with the
``docker`` command, so ``DOCKER_HOST`` and contexts apply.
"""

import io
import secrets
import tarfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, JsonValue

from datadouble.engine import ServerPlan
from datadouble.images import ImageSummary
from datadouble.programs import locate, run_program
from datadouble.registry import installed
from datadouble.replicate import (
    ClaimState,
    Copy,
    CopyKind,
    Made,
    ReplicateError,
    Replicator,
    StagedImage,
    copy_names,
    files_id,
)
from datadouble.runtime import identity
from datadouble.settings import parse_settings

_READY_SECONDS = 120


class DockerSettings(BaseModel):
    """Settings for the ``docker-volume`` replicate adapter."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    kind: CopyKind = CopyKind.VOLUME
    server_image: str | None = None
    host: str = "localhost"
    """The address consumers use for published ports: the Docker host."""
    network: str | None = None
    """A Docker network instances join; they are reached by name there, too."""


def docker_binary() -> str:
    """The ``docker`` command."""
    found = locate("docker")
    if found is None:
        message = "the docker command was not found"
        raise ReplicateError(message)
    return found


def _docker(
    arguments: list[str],
    action: str,
    *,
    stdin: bytes | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    done = run_program(docker_binary(), arguments, stdin=stdin, env=env)
    if done.status != 0:
        message = f"{action} failed: {done.last_error()}"
        raise ReplicateError(message)
    return done.stdout


def _archive(image: Path) -> bytes:
    """The image directory's contents as an uncompressed tar archive."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for item in sorted(image.iterdir()):
            archive.add(item, arcname=item.name)
    return buffer.getvalue()


def _labels(copy_id: str, summary: ImageSummary) -> list[str]:
    identity = summary.identity
    labels = {
        "datadouble.copy": copy_id,
        "datadouble.spec": identity.spec,
        "datadouble.group": identity.group,
        "datadouble.engine": f"{identity.engine}-{identity.engine_version}",
        "datadouble.generation": identity.generation,
    }
    return [argument for key, value in labels.items() for argument in ("--label", f"{key}={value}")]


class Serves(Protocol):
    """The part of an engine adapter this adapter needs."""

    def server(self, image: Path, server_image: str | None, /) -> ServerPlan:
        """How to serve a copy of ``image``."""
        ...


class DockerReplicator:
    """Volume and instance copies on a Docker daemon."""

    def __init__(self, settings: DockerSettings, engines: Callable[[str], Serves]) -> None:
        """Use ``engines`` to find the engine adapter for an image."""
        self.settings = settings
        self.engines = engines

    @property
    def kind(self) -> CopyKind:
        """Volumes or instances, as configured."""
        return self.settings.kind

    def create(
        self, copy_id: str, image: Path, summary: ImageSummary, files: StagedImage | None = None
    ) -> Made:
        """Fill a volume from the image; for an instance, start the server on it.

        The group's files, if given, fill a second volume, which only Datadouble's user
        owns, in the engine's server image.
        """
        plan = self.engines(summary.identity.engine).server(image, self.settings.server_image)
        name = f"datadouble-{copy_id}"
        labels = _labels(copy_id, summary)
        self._fill(name, labels, image, plan, files=False)
        made = (
            Made(location={"volume": name})
            if self.settings.kind is CopyKind.VOLUME
            else self._start(name, labels, plan)
        )
        if files is None:
            return made
        volume = f"datadouble-{files_id(copy_id)}"
        self._fill(volume, _labels(copy_id, files.summary), files.path, plan, files=True)
        return made.model_copy(update={"files": {"volume": volume}})

    @staticmethod
    def _fill(name: str, labels: list[str], image: Path, plan: ServerPlan, *, files: bool) -> None:
        mount, owner = ("/files", identity()) if files else (plan.mount, plan.owner)
        _docker(["volume", "create", *labels, name], "creating the volume")
        # The archive's files already belong to the serving user (decision 86),
        # and extracting as root keeps that; only the new volume's root is root's.
        fill = f"tar -x -C {mount} && chown {owner} {mount}"
        _docker(
            [
                "run",
                "--rm",
                "--interactive",
                "--user",
                "0:0",
                "--entrypoint",
                "sh",
                "--volume",
                f"{name}:{mount}",
                plan.image,
                "-c",
                fill,
            ],
            "filling the volume",
            stdin=_archive(image),
        )

    def _start(self, name: str, labels: list[str], plan: ServerPlan) -> Made:
        password = secrets.token_hex(16)
        network = ["--network", self.settings.network] if self.settings.network else []
        # The password reaches the container through the docker command's own
        # environment, so it never appears on a command line.
        _docker(
            [
                "run",
                "--detach",
                "--name",
                name,
                *labels,
                *network,
                "--user",
                plan.owner,
                "--volume",
                f"{name}:{plan.mount}",
                "--env",
                "DATADOUBLE_PASSWORD",
                "--publish",
                str(plan.port),
                "--entrypoint",
                plan.command[0],
                plan.image,
                *plan.command[1:],
            ],
            "starting the server",
            env={"DATADOUBLE_PASSWORD": password},
        )
        deadline = time.monotonic() + _READY_SECONDS
        while not self._ready(name, plan):
            if time.monotonic() > deadline:
                message = f"the server in {name} was not ready after {_READY_SECONDS} seconds"
                raise ReplicateError(message)
            time.sleep(1)
        published = _docker(["port", name, f"{plan.port}/tcp"], "reading the port")
        port = int(published.splitlines()[0].rsplit(":", 1)[1])
        return Made(
            location={
                "host": self.settings.host,
                "port": port,
                "database": plan.database,
                "user": plan.user,
                "container": name,
                "volume": name,
            },
            secrets={"password": password},
        )

    @staticmethod
    def _ready(name: str, plan: ServerPlan) -> bool:
        """Whether the server answers; raises if its container has stopped."""
        running = _docker(["inspect", "--format", "{{.State.Running}}", name], "inspecting")
        if running.strip() != "true":
            logs = run_program(docker_binary(), ["logs", "--tail", "5", name])
            lines = (logs.stdout + logs.stderr).strip().splitlines()
            last = lines[-1] if lines else "no output"
            message = f"the server in {name} stopped: {last}"
            raise ReplicateError(message)
        return run_program(docker_binary(), ["exec", name, *plan.ready]).status == 0

    def destroy(self, copy: Copy) -> None:
        """Remove the container, if any, and the volumes."""
        name = f"datadouble-{copy.id}"
        if self.settings.kind is CopyKind.INSTANCE:
            run_program(docker_binary(), ["rm", "--force", "--volumes", name])
        for volume in copy_names(copy):
            run_program(docker_binary(), ["volume", "rm", "--force", f"datadouble-{volume}"])

    def claim_state(self, _copy: Copy, /) -> ClaimState:
        """Claims are recorded by ``claim``."""
        return ClaimState.UNKNOWN


def docker_replicator(settings: Mapping[str, JsonValue]) -> Replicator:
    """The entry point named in ``datadouble.replicators``."""
    registry = installed()
    return DockerReplicator(
        parse_settings(DockerSettings, settings, "docker-volume replicate"), registry.engine
    )
