# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``prune``: retention for stores and staging.

For each image line, ``prune`` keeps the newest ``prune.keep`` generations
(``fetch.keep`` in staging), anything built within ``prune.keep_days``, and
whatever any channel points at. With ``prune.keep_older_servers`` false, it
also removes every generation an older server built than built the line's
newest generation, even one ``keep`` or ``keep_days`` would keep.
Of a group's engine versions, only the newest ``prune.keep_versions`` of each
engine keep their generations (a spec with ``files`` has a files line beside
the database's); older versions keep only their channels' targets, and their
unclaimed pool copies are removed and their announcements withdrawn. A
channel's target is never removed. ``--dry-run`` reports what would go. In the
export stores, each group's index is rewritten to match what is left, or
removed when nothing is.

In the work directory, the spec's newest ``prune.keep`` generation
directories stay, with any started within ``prune.keep_days`` and any a run
is using. A failed generation counts like any other, so the newest failures
stay to be resumed or read. Only directories that are plainly generations,
named by a generation ID and holding the spec's run record, are removed.
"""

import datetime as dt
import os
import re
import shutil
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, assert_never

from pydantic import BaseModel, ConfigDict, ValidationError

from datadouble.announce import AnnounceError, withdraw
from datadouble.channels import Channel
from datadouble.images import (
    SUMMARY,
    current_lines,
    image_lines,
    index_key,
    outdated,
    stored,
    summaries,
    write_index,
)
from datadouble.names import Generation
from datadouble.replicate import Copy, CopyState, Line, Options, Replication
from datadouble.run import (
    HEARTBEAT,
    NO_LOCKS,
    PRUNING,
    RUN_RECORD,
    RunRecord,
    locked_elsewhere,
    running,
)
from datadouble.spec import Retention, Spec
from datadouble.staging import Staging, remove_directory
from datadouble.storage import Store

if TYPE_CHECKING:
    from datadouble.registry import Registry


class PruneError(Exception):
    """Retention that cannot be applied as asked."""


class PruneTarget(StrEnum):
    """Where to prune."""

    STORE = "store"
    """The build's stores (production)."""
    EXPORT = "export"
    """The export stores ``promote`` writes to (production)."""
    STAGING = "staging"
    """Staging (non-production)."""
    WORK = "work"
    """Old generations' work directories (production)."""


class Pruned(BaseModel):
    """One generation removed (or that would be, on a dry run)."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    location: str
    prefix: str
    generation: Generation
    directory: str | None = None
    """The generation's directory in the line; None for a work directory, named by its ID."""
    bytes: int

    @property
    def name(self) -> str:
        """How people know the generation: ``<directory> (<id>)``, or the ID alone."""
        return f"{self.directory} ({self.generation})" if self.directory else self.generation


class PruneResult(BaseModel):
    """What ``prune`` removed, or would remove."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    dry_run: bool
    removed: tuple[Pruned, ...]
    copies_removed: tuple[str, ...] = ()
    withdrawn: tuple[str, ...] = ()
    """Announcements of the removed copies that were withdrawn."""

    @property
    def bytes(self) -> int:
        """Space recovered."""
        return sum(item.bytes for item in self.removed)


def _protected(channels: list[Channel]) -> set[Generation]:
    return {channel.generation for channel in channels}


def _store_channels(store: Store, prefix: str) -> list[Channel]:
    return [
        Channel.model_validate_json(data)
        for key in store.list(f"{prefix}/channels/")
        if (data := store.get_bytes(key)) is not None
    ]


@dataclass(frozen=True)
class _Rules:
    keep: int
    cutoff: dt.datetime
    current_version: bool
    protected: set[Generation]
    outdated: set[Generation] = field(default_factory=set[Generation])
    """Generations an older server built than the newest's, removed whatever their age."""


def _doomed(
    known: list[Generation], built: Callable[[Generation], dt.datetime | None], rules: _Rules
) -> list[Generation]:
    """The generations retention removes, oldest first."""
    newest = set(known[-rules.keep :]) if rules.current_version else set[Generation]()
    removable: list[Generation] = []
    for generation in known:
        when = built(generation)
        recent = rules.current_version and when is not None and when >= rules.cutoff
        kept = (generation in newest or recent) and generation not in rules.outdated
        if not kept and generation not in rules.protected:
            removable.append(generation)
    return removable


def _prune_store(
    spec: Spec, store: Store, retention: Retention, cutoff: dt.datetime, *, dry_run: bool
) -> list[Pruned]:
    removed: list[Pruned] = []
    for group in spec.images:
        lines = image_lines(store, spec.name, group)
        current = current_lines(lines, retention.keep_versions)
        for prefix in lines:
            directories = stored(store, prefix)
            found = summaries(store, prefix)
            known = {g: found.get(g) for g in directories}
            built = {g: s.built_at for g, s in known.items() if s is not None}
            versions = {g: s.server_version for g, s in known.items() if s is not None}
            doomed = _doomed(
                list(known),
                built.get,
                _Rules(
                    keep=retention.keep,
                    cutoff=cutoff,
                    current_version=prefix in current,
                    protected=_protected(_store_channels(store, prefix)),
                    outdated=set() if retention.keep_older_servers else outdated(versions),
                ),
            )
            for generation in doomed:
                summary = known[generation]
                size = sum(a.digest.size for a in summary.archives) if summary else 0
                directory = directories[generation]
                removed.append(
                    Pruned(
                        location=store.describe(),
                        prefix=prefix,
                        generation=generation,
                        directory=directory,
                        bytes=size,
                    )
                )
                if not dry_run:
                    # The summary goes last, so a prune that stops part way still
                    # finds the generation, and the next one finishes it.
                    keys = store.list(f"{prefix}/{directory}/")
                    last = [k for k in keys if k.endswith(SUMMARY)]
                    for key in [k for k in keys if k not in last] + last:
                        store.delete(key)
    return removed


def _reindex(spec: Spec, store: Store) -> None:
    """Rewrite each group's index in an export store to match what is left, or remove it."""
    for group in spec.images:
        if image_lines(store, spec.name, group):
            write_index(store, spec.name, group)
        else:
            store.delete(index_key(spec.name, group))


def _size(root: Path) -> int:
    return sum(item.stat().st_size for item in root.rglob("*") if item.is_file())


def _prune_staging(
    spec: Spec,
    registry: "Registry",
    retention: Retention,
    retired: Callable[[Copy], None],
    *,
    dry_run: bool,
) -> tuple[list[Pruned], list[Copy]]:
    if spec.fetch is None:
        message = "the spec needs a `fetch` section to prune staging"
        raise PruneError(message)
    staging = Staging(spec.fetch)
    removed: list[Pruned] = []
    copies_removed: list[Copy] = []
    for group in spec.images:
        lines = staging.lines(spec.name, group)
        current = current_lines(lines, retention.keep_versions)
        for prefix in lines:
            with staging.locked(prefix):
                channel = staging.channel(prefix)
                directories = staging.directories(prefix)
                versions = {
                    g: staging.summary(prefix, g).server_version
                    for g in directories
                    if not retention.keep_older_servers
                }
                doomed = _doomed(
                    list(directories),
                    lambda _generation: None,
                    _Rules(
                        keep=spec.fetch.keep,
                        cutoff=dt.datetime.max.replace(tzinfo=dt.UTC),
                        current_version=prefix in current,
                        protected=_protected([channel] if channel else []),
                        outdated=outdated(versions),
                    ),
                )
                for generation in doomed:
                    path = staging.line(prefix) / directories[generation]
                    removed.append(
                        Pruned(
                            location=str(staging.root),
                            prefix=prefix,
                            generation=generation,
                            directory=directories[generation],
                            bytes=_size(path),
                        )
                    )
                    if not dry_run:
                        remove_directory(path)
                if prefix not in current and spec.replicate is not None:
                    copies_removed.extend(
                        _retire_pool(
                            Replication(spec, registry, Options(retired=retired)),
                            staging,
                            prefix,
                            dry_run=dry_run,
                        )
                    )
    return removed, copies_removed


_GENERATION = re.compile(r"[0-9a-f]{16}")
DEFAULT_WORK = Path(".datadouble")
"""The work directory ``run`` uses when it is given none."""
HEARTBEAT_WINDOW = dt.timedelta(hours=1)
"""How recent a generation's heartbeat keeps it from ``prune``: twelve of a run's beats,
so a run's generation is safe even where locks are not shared between machines."""


def _started(spec: Spec, path: Path) -> dt.datetime | None:
    """When the generation in ``path`` started, or None unless it is plainly one of the spec's."""
    if path.is_symlink() or not _GENERATION.fullmatch(path.name):
        return None
    try:
        record = RunRecord.model_validate_json((path / RUN_RECORD).read_bytes())
    except (OSError, ValidationError):
        return None
    if record.generation != path.name or record.spec != spec.name:
        return None
    return record.created_at


def _tree_size(root: Path) -> int:
    """The bytes of the files under ``root``, without following links.

    A file that goes while it counts, as another prune removes it, counts nothing.
    """
    total = 0
    for directory, _, names in os.walk(root):
        for name in names:
            with suppress(FileNotFoundError):
                total += (Path(directory) / name).lstat().st_size
    return total


def _remove_tree(path: Path) -> str | None:
    """Remove ``path``; None, or the first failure, naming the file."""
    failures: list[str] = []

    def failed(_function: Callable[..., object], _name: str, error: BaseException) -> None:
        # What is already gone, as another prune removes it too, is no failure.
        if not failures and not isinstance(error, FileNotFoundError):
            failures.append(str(error))

    shutil.rmtree(path, onexc=failed)
    return failures[0] if failures else None


def _work_directories(spec: Spec, base: Path) -> tuple[dict[Generation, dt.datetime], list[Path]]:
    """The spec's generation directories, with when each started, and what earlier prunes left."""
    started: dict[Generation, dt.datetime] = {}
    leftovers: list[Path] = []
    if not base.is_dir():
        return started, leftovers
    for path in sorted(base.iterdir()):
        stem, marked, _ = path.name.partition(PRUNING)
        if marked and _GENERATION.fullmatch(stem) and path.is_dir() and not path.is_symlink():
            leftovers.append(path)
        elif (when := _started(spec, path)) is not None:
            started[Generation(path.name)] = when
    return started, leftovers


def _pruned(base: Path, path: Path) -> Pruned:
    return Pruned(
        location=str(base),
        prefix=base.name,
        generation=Generation(path.name.partition(PRUNING)[0]),
        bytes=_tree_size(path),
    )


def _beating(path: Path, now: dt.datetime) -> bool:
    """Whether the generation's heartbeat is recent: a run may be using it."""
    try:
        touched = (path / HEARTBEAT).stat().st_mtime
    except FileNotFoundError:
        return False
    return dt.datetime.fromtimestamp(touched, tz=dt.UTC) > now - HEARTBEAT_WINDOW


def _set_aside(base: Path, generation: Generation, *, dry_run: bool) -> Path | None:
    """Unless a run holds the generation, move it aside (unless ``dry_run``); where it is.

    It is moved under its lock, so no run resumes it once it is going. A dry
    run only probes the lock, and writes nothing. None if a run holds it.
    """
    path = base / generation
    if dry_run:
        return None if locked_elsewhere(path) else path
    with running(path) as held:
        if not held:
            return None
        aside = path.with_name(f"{generation}{PRUNING}{uuid.uuid4().hex[:8]}")
        path.rename(aside)
        return aside


def _remove_trees(paths: list[Path]) -> list[tuple[str, str]]:
    """Remove each directory; the generation and first failure of each that could not be."""
    return [
        (path.name.partition(PRUNING)[0], failure)
        for path in paths
        if (failure := _remove_tree(path)) is not None
    ]


def prune_work(
    spec: Spec,
    registry: "Registry",
    work: Path,
    *,
    dry_run: bool = False,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(tz=dt.UTC),
) -> PruneResult:
    """Remove old generations' directories from the build's work directory ``work``."""
    base = work / spec.name
    started, leftovers = _work_directories(spec, base)
    doomed = _doomed(
        list(started),
        started.get,
        _Rules(
            keep=spec.prune.keep,
            cutoff=clock() - dt.timedelta(days=spec.prune.keep_days),
            current_version=True,
            protected=set(),
        ),
    )
    # What an earlier prune could not finish removing goes first.
    removed = [_pruned(base, path) for path in leftovers]
    failures: list[str] = []
    now = clock()
    for generation in doomed:
        if _beating(base / generation, now):
            continue
        try:
            place = _set_aside(base, generation, dry_run=dry_run)
        except OSError as error:
            if error.errno in NO_LOCKS:
                message = (
                    f"prune cannot lock {base / generation}: the work directory's filesystem"
                    f" does not support file locks ({error.strerror}), so prune cannot tell"
                    " whether a run is using it; mount the work volume with locking. Prune"
                    " removed nothing"
                )
                raise PruneError(message) from None
            failures.append(f"{base / generation}: {error.strerror}")
            continue
        if place is not None:
            removed.append(_pruned(base, place))
            leftovers.append(place)
    if not dry_run:
        for stem, failure in _remove_trees(leftovers):
            failures.append(failure)
            removed = [p for p in removed if p.generation != stem]
    if failures:
        _unremoved(registry.engine(spec.engine).owner, failures, removed)
    return PruneResult(dry_run=dry_run, removed=tuple(removed))


def _unremoved(owner: str, failures: list[str], removed: list[Pruned]) -> NoReturn:
    gone = ", ".join(f"{p.prefix}/{p.name}" for p in removed) or "nothing"
    message = (
        f"prune could not remove all of the work directory: {'; '.join(failures)}."
        f" A build's files belong to the user it runs as ({owner}); run prune as that"
        f" user, or remove what is left by hand. Prune removed {gone}"
    )
    raise PruneError(message)


def _retire_pool(work: Replication, staging: Staging, prefix: str, *, dry_run: bool) -> list[Copy]:
    line = Line(staging, prefix)
    copies = line.load()
    unclaimed = [c for c in copies if not c.claimed or c.state is CopyState.CREATING]
    if not dry_run:
        for copy in unclaimed:
            work.remove(line, copies, copy)
    return unclaimed


def _prune_and_withdraw(
    spec: Spec, registry: "Registry", retention: Retention, *, dry_run: bool
) -> PruneResult:
    """Prune staging, then withdraw the announcements of the copies it retired."""
    retired: list[Copy] = []
    try:
        staged, copies = _prune_staging(spec, registry, retention, retired.append, dry_run=dry_run)
    except BaseException as error:
        # The copies destroyed before the failure are withdrawn all the same.
        try:
            withdraw(spec, registry, tuple(retired))
        except AnnounceError as left:
            error.add_note(str(left))
        raise
    # Like release, the copies are gone before their announcements are withdrawn, and
    # what cannot be withdrawn fails prune once, naming it, after everything else.
    try:
        withdrawn = withdraw(spec, registry, tuple(retired))
    except AnnounceError as error:
        # The pruning itself is done, so say what it was.
        gone = [f"{p.prefix}/{p.name}" for p in staged]
        gone.extend(f"copy {copy.id}" for copy in copies)
        error.add_note(f"prune removed {', '.join(gone) or 'nothing else'}")
        raise
    return PruneResult(
        dry_run=dry_run,
        removed=tuple(staged),
        copies_removed=tuple(copy.id for copy in copies),
        withdrawn=withdrawn,
    )


def prune(
    spec: Spec,
    registry: "Registry",
    target: PruneTarget,
    *,
    dry_run: bool = False,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(tz=dt.UTC),
) -> PruneResult:
    """Apply retention to one kind of place; ``work`` prunes the default work directory."""
    retention = spec.prune
    cutoff = clock() - dt.timedelta(days=retention.keep_days)
    match target:
        case PruneTarget.WORK:
            return prune_work(spec, registry, DEFAULT_WORK, dry_run=dry_run, clock=clock)
        case PruneTarget.STORE | PruneTarget.EXPORT:
            entries = (
                spec.store
                if target is PruneTarget.STORE
                else (spec.promote.to if spec.promote else ())
            )
            if not entries:
                message = f"the spec configures no {target} stores"
                raise PruneError(message)
            removed: list[Pruned] = []
            for entry in entries:
                for kind, settings in entry.items():
                    store = registry.store(kind, settings)
                    removed.extend(_prune_store(spec, store, retention, cutoff, dry_run=dry_run))
                    if target is PruneTarget.EXPORT and not dry_run:
                        _reindex(spec, store)
            return PruneResult(dry_run=dry_run, removed=tuple(removed))
        case PruneTarget.STAGING:
            return _prune_and_withdraw(spec, registry, retention, dry_run=dry_run)
        case _:
            assert_never(target)
