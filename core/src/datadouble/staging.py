# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Staging in non-production: ``fetch`` and ``activate``.

Staging is a local directory laid out like a store::

    <staging>/<spec>/<group>/<engine>-<version>/
      <directory>/image/          the unpacked image replicate copies from
      <directory>/summary.json
      channels/active.json        the staging channel
      copies.json                 copies made from this line (see replicate)

Each generation's directory has the name it has in the stores, such as
``20261204T151100Z-18.1`` (see :func:`datadouble.images.generation_names`).
Its files keep their fixed names, ``image/`` and ``summary.json``, whatever
file prefix the stores' names carry.

``fetch`` reads the export store's channel and the image summary, and downloads
an image only when its generation is not staged yet. A generation is unpacked
under a temporary name and renamed when complete, under a lock, so ``replicate``
never copies a partial image: a directory counts as staged only when it holds a
summary that names it. Staging keeps the newest generations, so
``activate`` can move the staging channel back to an earlier one; a rollback
holds until a newer generation is fetched.

A spec with ``files`` has two lines per group: the database's and the files'
(decision 149). They travel together: ``fetch`` stages a generation on both or
neither, and ``activate`` moves both channels.
"""

import fcntl
import os
import shutil
import uuid
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from datadouble.channels import Channel, point_channel, read_channel
from datadouble.engine import check_owner
from datadouble.images import (
    SUMMARY,
    ImageSummary,
    digest,
    image_lines,
    line_engine,
    named,
    read_summary,
    unpack,
    warn,
)
from datadouble.names import Generation, GroupName
from datadouble.promote import check_signature
from datadouble.signing import SigningError
from datadouble.spec import FILES, CosignTrust, Fetch, ImageFormat, Spec
from datadouble.storage import FilesystemStore, Store

if TYPE_CHECKING:
    from datadouble.registry import Registry


class StagingError(Exception):
    """A fetch or activation that cannot go ahead."""


class FetchStatus(StrEnum):
    """What ``fetch`` did for one image line."""

    FETCHED = "fetched"
    SKIPPED = "skipped"


class Fetched(BaseModel):
    """The outcome of ``fetch`` for one image line."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    prefix: str
    generation: Generation
    directory: str
    """The generation's directory in the line."""
    status: FetchStatus
    removed: tuple[Generation, ...] = ()
    """Older generations removed from staging to keep it to ``fetch.keep``."""


class Staging:
    """The staging directory of one spec."""

    def __init__(self, settings: Fetch) -> None:
        """Use the staging directory in ``settings``."""
        self.settings = settings
        self.root = settings.staging
        self.store = FilesystemStore(self.root, mode=0o600)
        """Writes the staging channels with ``0600``; the rest of staging follows the umask."""

    def line(self, prefix: str) -> Path:
        """The directory of one image line."""
        return self.root / prefix

    def directories(self, prefix: str) -> dict[Generation, str]:
        """Completely staged generations, oldest first, and their directories.

        A directory counts only if it holds a summary naming it, so a partial
        download or a directory being deleted never does.
        """
        found: dict[Generation, str] = {}
        line = self.line(prefix)
        if not line.is_dir():
            return found
        for path in line.iterdir():
            if path.is_dir() and (path / SUMMARY).is_file():
                try:
                    data = (path / SUMMARY).read_bytes()
                    identity = ImageSummary.model_validate_json(data).identity
                except (OSError, ValidationError):
                    # Such as a generation an older version staged: it is not used,
                    # and it does not stop the line's other generations.
                    warn(f"skipping {path}: its {SUMMARY} is not a readable image summary")
                    continue
                if identity.directory == path.name:
                    found[identity.generation] = path.name
        return dict(sorted(found.items()))

    def staged(self, prefix: str) -> list[Generation]:
        """Completely staged generations, oldest first."""
        return list(self.directories(prefix))

    def place(self, prefix: str, generation: Generation) -> Path:
        """The directory of a staged generation."""
        directory = self.directories(prefix).get(generation)
        if directory is None:
            message = f"{generation} is not staged for {prefix}"
            raise StagingError(message)
        return self.line(prefix) / directory

    def image(self, prefix: str, generation: Generation) -> Path:
        """The unpacked image of a staged generation."""
        return self.place(prefix, generation) / "image"

    def summary(self, prefix: str, generation: Generation) -> ImageSummary:
        """A staged generation's summary."""
        path = self.place(prefix, generation) / SUMMARY
        return ImageSummary.model_validate_json(path.read_bytes())

    def channel(self, prefix: str) -> Channel | None:
        """The staging channel of a line."""
        return read_channel(self.store, prefix, self.settings.staging_channel)

    def point(self, prefix: str, generation: Generation) -> Channel:
        """Move the staging channel of a line."""
        return point_channel(self.store, prefix, self.settings.staging_channel, generation)

    @contextmanager
    def locked(self, *prefixes: str) -> Generator[None]:
        """Hold the lines' locks, in a fixed order, so one operation works on them at once."""
        with ExitStack() as stack:
            for prefix in sorted(set(prefixes)):
                stack.enter_context(self._locked(prefix))
            yield

    @contextmanager
    def _locked(self, prefix: str) -> Generator[None]:
        line = self.line(prefix)
        try:
            line.mkdir(parents=True, exist_ok=True)
            lock = (line / ".lock").open("w")
        except OSError as error:
            message = f"cannot use staging at {line}: {error.strerror}"
            raise StagingError(message) from None
        with lock as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def lines(self, spec: str, group: str) -> list[str]:
        """Image lines with anything staged, for a group."""
        base = self.root / spec / group
        if not base.is_dir():
            return []
        return sorted(f"{spec}/{group}/{path.name}" for path in base.iterdir() if path.is_dir())

    def trim(self, prefix: str, keep: int) -> tuple[Generation, ...]:
        """Remove all but the newest ``keep`` generations, and never the channel's target."""
        channel = self.channel(prefix)
        protected = {channel.generation} if channel else set[Generation]()
        directories = self.directories(prefix)
        staged = list(directories)
        removable = [g for g in staged[: max(len(staged) - keep, 0)] if g not in protected]
        for generation in removable:
            remove_directory(self.line(prefix) / directories[generation])
        for leftover in self.line(prefix).glob("*.partial-*"):
            remove_directory(leftover)
        return tuple(removable)


def remove_directory(path: Path) -> None:
    """Move a directory aside and delete it, so a half-deleted one never looks staged."""
    doomed = path.with_name(f"{path.name}.deleting-{uuid.uuid4().hex[:8]}")
    path.rename(doomed)
    shutil.rmtree(doomed, ignore_errors=True)


def choose_line(prefixes: list[str], engine_version: str | None, where: str) -> str:
    """The configured engine version's line, or the newest."""
    if engine_version is not None:
        prefixes = [p for p in prefixes if p.rsplit("-", 1)[-1] == engine_version]
    if not prefixes:
        version = f" for engine version {engine_version}" if engine_version else ""
        message = f"there are no images{version} in {where}"
        raise StagingError(message)
    return prefixes[-1]


def group_lines(spec: Spec, prefixes: list[str], where: str) -> tuple[str, ...]:
    """A group's lines, which travel together: the database's, then any files line.

    ``fetch.engine_version`` chooses among the database's lines; the files' line is the
    newest.
    """
    version = spec.fetch.engine_version if spec.fetch else None
    database = choose_line([p for p in prefixes if line_engine(p) == spec.engine], version, where)
    if spec.files is None:
        return (database,)
    files = [p for p in prefixes if line_engine(p) == FILES]
    if not files:
        message = f"there are no files images in {where}"
        raise StagingError(message)
    return (database, files[-1])


def _download(
    source: Store, summary: ImageSummary, image_format: ImageFormat, partial: Path
) -> None:
    archive = next((a for a in summary.archives if a.format is image_format), None)
    if archive is None:
        message = f"{summary.identity.summary_key()} has no {image_format} archive"
        raise StagingError(message)
    file = partial / "archive"
    if not source.get_file(archive.key, file):
        message = f"{archive.key} is missing from the export store"
        raise StagingError(message)
    if digest(file) != archive.digest:
        message = f"{archive.key} does not match the hash in its summary"
        raise StagingError(message)
    unpack(file, partial)
    file.unlink()


def fetch(
    spec: Spec, registry: "Registry", *, groups: tuple[GroupName, ...] = ()
) -> tuple[Fetched, ...]:
    """Bring the export channel's image of each group into staging, if it is new.

    A group's lines travel together: every line's channel must name the same
    generation, and it is staged on all of them or none.
    """
    if spec.fetch is None or spec.trust is None:
        message = "the spec needs `fetch` and `trust` sections to fetch images"
        raise StagingError(message)
    engine = registry.engine(spec.engine)
    check_owner(engine)
    settings = spec.fetch
    image_format = settings.format or (
        ImageFormat.PHYSICAL
        if ImageFormat.PHYSICAL in engine.capabilities().formats
        else ImageFormat.LOGICAL
    )
    source = registry.store(*next(iter(settings.source.items())))
    staging = Staging(settings)
    results: list[Fetched] = []
    for group in groups or tuple(spec.images):
        lines = group_lines(spec, image_lines(source, spec.name, group), source.describe())
        named: dict[str, Generation] = {}
        for prefix in lines:
            channel = read_channel(source, prefix, settings.channel)
            if channel is None:
                message = f"channel {settings.channel} of {prefix} has never been promoted to"
                raise StagingError(message)
            named[prefix] = channel.generation
        if len(set(named.values())) > 1:
            message = (
                f"the {settings.channel} channels of {spec.name}/{group} name different"
                f" generations ({', '.join(f'{p}: {g}' for p, g in named.items())});"
                " promote may still be copying, so fetch again later"
            )
            raise StagingError(message)
        generation = named[lines[0]]
        with staging.locked(*lines):
            # Every line that lacks the generation is checked before any is staged.
            missing = {
                prefix: _checked(spec.trust.cosign, source, prefix, generation)
                for prefix in lines
                if generation not in staging.staged(prefix)
            }
            _stage(source, staging, missing, image_format)
            results.extend(_point(staging, lines, generation, missing))
    return tuple(results)


def _point(
    staging: Staging,
    lines: tuple[str, ...],
    generation: Generation,
    missing: dict[str, ImageSummary],
) -> list[Fetched]:
    """Point the staging channels at ``generation``, now staged on every line.

    The lines in ``missing`` were just staged, and lose their oldest generations.
    """
    results: list[Fetched] = []
    for prefix in lines:
        directory = staging.directories(prefix)[generation]
        if prefix in missing:
            staging.point(prefix, generation)
            removed = staging.trim(prefix, staging.settings.keep)
            status = FetchStatus.FETCHED
        else:
            if staging.channel(prefix) is None:
                staging.point(prefix, generation)
            removed, status = (), FetchStatus.SKIPPED
        results.append(
            Fetched(
                prefix=prefix,
                generation=generation,
                directory=directory,
                status=status,
                removed=removed,
            )
        )
    return results


def _checked(
    trust: CosignTrust, source: Store, prefix: str, generation: Generation
) -> ImageSummary:
    """A generation's summary, with its signature checked."""
    summary = read_summary(source, prefix, generation)
    if summary is None:
        message = f"the summary of {prefix}/{generation} is missing"
        raise StagingError(message)
    if summary.identity.prefix() != prefix:
        message = f"the summary of {prefix}/{generation} names another line"
        raise StagingError(message)
    try:
        check_signature(source, summary, trust)
    except SigningError as error:
        message = f"{prefix}/{generation}: {error}"
        raise StagingError(message) from None
    return summary


def _stage(
    source: Store, staging: Staging, missing: dict[str, ImageSummary], image_format: ImageFormat
) -> None:
    """Download and unpack every line's image, then rename them all into place."""
    partials: dict[str, Path] = {}
    try:
        for prefix, summary in missing.items():
            partial = staging.line(prefix) / f"{summary.identity.directory}.partial-{os.getpid()}"
            if partial.exists():
                shutil.rmtree(partial)
            partial.mkdir(parents=True)
            partials[prefix] = partial
            # Files images are physical only (decision 97).
            line_format = ImageFormat.PHYSICAL if line_engine(prefix) == FILES else image_format
            _download(source, summary, line_format, partial)
            (partial / SUMMARY).write_text(summary.model_dump_json(indent=2), "utf-8")
        for prefix, partial in partials.items():
            partial.rename(staging.line(prefix) / missing[prefix].identity.directory)
    except BaseException:
        for partial in partials.values():
            shutil.rmtree(partial, ignore_errors=True)
        raise


def activate(
    spec: Spec, generation: str, *, groups: tuple[GroupName, ...] = ()
) -> tuple[Channel, ...]:
    """Point the staging channels of each group's lines at a staged generation, together.

    ``generation`` is a generation ID or the name of its directory.
    """
    if spec.fetch is None:
        message = "the spec needs a `fetch` section to activate a generation"
        raise StagingError(message)
    staging = Staging(spec.fetch)
    channels: list[Channel] = []
    for group in groups or tuple(spec.images):
        lines = group_lines(spec, staging.lines(spec.name, group), str(staging.root))
        with staging.locked(*lines):
            # A name means the same generation on every line: the database line's
            # directory, or the ID, which the lines share.
            found = named(staging.directories(lines[0]), generation)
            chosen = Generation(generation) if found is None else found
            for prefix in lines:
                directories = staging.directories(prefix)
                if chosen not in directories:
                    message = f"{generation} is not staged for {prefix}; staged: " + (
                        ", ".join(f"{d} ({g})" for g, d in directories.items()) or "none"
                    )
                    raise StagingError(message)
            channels.extend(staging.point(prefix, chosen) for prefix in lines)
    return tuple(channels)
