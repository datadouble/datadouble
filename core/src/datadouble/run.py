# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Running the build stages, with manifests and resume.

A run belongs to a generation, and keeps its work under
``<work dir>/<spec>/<generation>/``. Every stage writes its artifact and then
a manifest recording a hash of its inputs. Resuming a generation skips each
stage whose recorded input hash still matches, so a killed run picks up where
it stopped and a changed anonymization rule re-runs from ``transform``.

The work directory holds real personal data from ``extract`` until
``transform`` has run: it is production scratch space and never leaves
production. Only verified images reach a store.
"""

import datetime as dt
import errno
import fcntl
import hashlib
import hmac
import json
import os
import shutil
import threading
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue, TypeAdapter

from datadouble import __version__, progress
from datadouble.anonymize import AnonymizeError, Anonymizer, new_key
from datadouble.boundary import require_inside
from datadouble.catalog import Catalog, CatalogLock, ColumnKind
from datadouble.classify import Classifier, ClassifyError, Judge
from datadouble.closure import pulled_rows
from datadouble.engine import (
    Account,
    Accounts,
    EngineAdapter,
    EngineError,
    ExtractResult,
    Mapper,
    RequirementError,
    Snapshot,
    SourceSession,
    TableCount,
    Tooling,
    Transformation,
    WorkingDatabases,
    check_owner,
    group_extract_path,
    unmet,
)
from datadouble.files import detach_tree
from datadouble.images import (
    ImageArchive,
    ImageError,
    ImageIdentity,
    ImageSummary,
    LayoutValues,
    Verification,
    generation_names,
    new_generation,
    pack,
    stored,
    summary_at,
    unpack,
    version_line,
)
from datadouble.names import (
    ColumnName,
    ColumnRef,
    EngineName,
    Generation,
    GroupName,
    SourceName,
    TableName,
)
from datadouble.planner import (
    Plan,
    PlannedGroup,
    PlannedPaths,
    PlannedRule,
    PlanOptions,
    SourceCatalog,
    plan,
)
from datadouble.registry import Registry, RegistryError
from datadouble.runtime import ContainerRuntime, NoRuntime
from datadouble.secrets import resolve_secret
from datadouble.signing import bundle_key, sign
from datadouble.spec import (
    FakerRule,
    FixedRule,
    FormatPreservingRule,
    HashRule,
    ImageFormat,
    PathsRule,
    ScrubRule,
    ShortenRule,
    Spec,
    Strict,
    anonymizes,
)
from datadouble.storage import Store
from datadouble.subset import (
    AnyOf,
    Condition,
    Graph,
    KeyReader,
    KeyTuple,
    ValuesIn,
    key_conditions,
    nested_conditions,
)
from datadouble.verify import (
    FormatReport,
    VerificationReport,
    check_image,
    pii_scan,
    restore_failed,
)
from datadouble.versions import newest


class Stage(StrEnum):
    """The build stages, in pipeline order."""

    PLAN = "plan"
    EXTRACT = "extract"
    LOAD = "load"
    TRANSFORM = "transform"
    PACKAGE = "package"
    VERIFY = "verify"
    STORE = "store"


class RunError(Exception):
    """A run that cannot continue."""


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class RunRecord(_Model):
    """What a generation was started with; read back when resuming."""

    generation: Generation
    spec: str
    created_at: AwareDatetime
    retry_key: str | None = None
    """The CI system's ID for the run that started the generation (``RunOptions.retry_key``)."""


class StageManifest(_Model):
    """A completed stage: what went in, how long it took and what came out."""

    stage: Stage
    group: GroupName | None
    inputs: str
    finished_at: AwareDatetime
    seconds: float
    outputs: dict[str, JsonValue]


class StageStatus(StrEnum):
    """Whether a stage did its work this time."""

    RAN = "ran"
    REUSED = "reused"


class StageRecord(_Model):
    """One stage's part in a run."""

    stage: Stage
    group: GroupName | None
    status: StageStatus
    seconds: float
    engine: EngineName | None = None
    """The engine of a second source, such as ``files``; None for the spec's source."""


class RunResult(_Model):
    """The outcome of a run, returned in the JSON response."""

    generation: Generation
    work: str
    stages: tuple[StageRecord, ...]
    verification: tuple[VerificationReport, ...]
    images: tuple[ImageSummary, ...]
    stored: tuple[str, ...]
    warnings: tuple[str, ...]

    def failed(self) -> bool:
        """Whether any verification failed."""
        return any(not report.passed() for report in self.verification)


class SourceExtract(_Model):
    """What one source's snapshot read, and when it was opened."""

    source: SourceName
    opened_at: AwareDatetime
    """When its snapshot was opened: each source is its own point in time."""
    result: ExtractResult


class RunOptions(_Model):
    """How to run: which stages, where, and overrides over the spec."""

    stages: tuple[Stage, ...]
    work: Path
    resume: Generation | None = None
    retry_key: str | None = None
    """The CI system's ID for this run, the same when it is retried: a retry resumes
    the generation started under the same key, and anything else starts a new one."""
    plan: PlanOptions = PlanOptions()
    within: Path | None = None
    """The generation directory of the run whose spec's second source, such as its
    ``files``, this run builds."""


_JSON = TypeAdapter(JsonValue)
_MANIFEST = "manifest.json"
_PATHS = "paths.json"
"""The extract's file of the values of ``files.paths_from`` for the chosen rows."""
_PATH_LIST: TypeAdapter[list[str]] = TypeAdapter(list[str])
_VALUE_RULES = (
    FakerRule,
    HashRule,
    FormatPreservingRule,
    FixedRule,
    ScrubRule,
    PathsRule,
    ShortenRule,
)


def fingerprint(value: object) -> str:
    """A SHA-256 over a value's canonical JSON form."""
    data = TypeAdapter(object).dump_python(value, mode="json")
    text = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def chunk_keys(catalog: Catalog, rules: tuple[PlannedRule, ...]) -> dict[TableName, ColumnName]:
    """The column each ruled table's updates are split by, for the tables that have one.

    It is the table's primary key, when that is a single integer column that
    is not nullable and that no rule changes. Integers come back from the
    server exactly, so the ranges built from them never hold a row twice. A
    key of several columns could repeat its first column across many rows,
    so a range could hold far more than a chunk. A nullable key (an Oracle
    key that is not enforced) has rows no range holds. A rule that changed
    the column would move rows between ranges already done and ranges still
    to come.
    """
    changed = {(rule.column.table, rule.column.column) for rule in rules}
    keys: dict[TableName, ColumnName] = {}
    for name in dict.fromkeys(rule.column.table for rule in rules):
        table = catalog.table(name)
        if table is None or len(table.primary_key) != 1:
            continue
        key = table.column(table.primary_key[0])
        if (
            key is not None
            and key.kind is ColumnKind.INTEGER
            and not key.nullable
            and (name, key.name) not in changed
        ):
            keys[name] = key.name
    return keys


def value_mapper(anonymizer: Anonymizer, cut: dict[ColumnRef, int] | None = None) -> Mapper:
    """Replacements for value rules; other rules are applied by the engine.

    Replacements are cut to fit their column's limit, and ``cut`` counts, by
    column, the values that were, the last time a column was asked about: a
    ``scrub`` rule that shortens is asked for the whole text first.
    """

    def mapper(rule: PlannedRule, values: Iterable[str]) -> dict[str, str]:
        value_rule = rule.rule
        if not isinstance(value_rule, _VALUE_RULES):
            message = f"{rule.column}: {type(value_rule).__name__} is applied by the engine"
            raise RunError(message)
        unique = isinstance(value_rule, FakerRule) and value_rule.unique
        try:
            found = anonymizer.replacements(
                value_rule, rule.kind, values, unique=unique, limit=rule.limit
            )
        except AnonymizeError as error:
            message = f"{rule.column}: {error}"
            raise AnonymizeError(message) from None
        if cut is not None:
            cut[rule.column] = found.cut
        return found.values

    return mapper


def _now() -> dt.datetime:
    return dt.datetime.now(tz=dt.UTC)


RUN_RECORD = "run.json"
"""The file in a generation's directory recording what it was started with."""
RUN_LOCK = "run.lock"
"""The file a run holds an exclusive ``flock`` on while it executes."""
HEARTBEAT = "heartbeat"
"""The file a run touches every :data:`HEARTBEAT_SECONDS` while it executes."""
HEARTBEAT_SECONDS = 5 * 60
PRUNING = ".pruning-"
"""What ``prune`` adds to a generation directory's name while it removes it."""
NO_LOCKS = frozenset({errno.ENOLCK, errno.EOPNOTSUPP})
"""The errors of a filesystem that cannot lock files, such as NFS mounted ``nolock``."""


@contextmanager
def running(root: Path) -> Generator[bool]:
    """Hold a generation directory's lock, if no other process does; yields whether it did.

    A run holds it while it executes, and ``prune`` takes it before removing the
    directory, so neither removes nor resumes a generation the other is using.
    """
    descriptor = os.open(root / RUN_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


def locked_elsewhere(root: Path) -> bool:
    """Whether another process holds a generation directory's lock; changes nothing.

    A directory without a lock file has never been locked.
    """
    try:
        descriptor = os.open(root / RUN_LOCK, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        return False
    finally:
        os.close(descriptor)


@contextmanager
def beating(root: Path, seconds: float = HEARTBEAT_SECONDS) -> Generator[None]:
    """Touch the generation's heartbeat now and every ``seconds`` until the block ends.

    ``prune`` leaves a generation with a recent heartbeat alone, even where
    locks are not shared between machines.
    """
    heartbeat = root / HEARTBEAT
    heartbeat.touch()
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(seconds):
            with suppress(OSError):
                heartbeat.touch()

    thread = threading.Thread(target=beat, name=f"heartbeat {root.name}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


class _RemovedError(Exception):
    """The generation's directory was removed by ``prune`` before the run started."""


class Run:
    """One generation's work directory and the stages that fill it."""

    def __init__(
        self,
        spec: Spec,
        lock: CatalogLock | None,
        registry: Registry,
        options: RunOptions,
        clock: Callable[[], dt.datetime] = _now,
    ) -> None:
        """Open a new generation or the one being resumed, or join one (``options.within``)."""
        self.spec = spec
        self.lock = lock
        self.registry = registry
        self.options = options
        self.clock = clock
        self.engine: EngineAdapter = registry.engine(spec.engine)
        self.resumed = False
        if options.within is None:
            self.record = self._record()
            self.root = (options.work / spec.name / self.record.generation).resolve()
        else:
            self.record = RunRecord.model_validate_json((options.within / RUN_RECORD).read_bytes())
            self.root = options.within / spec.engine
            self.root.mkdir(exist_ok=True)
        self.records: list[StageRecord] = []
        self.warnings: list[str] = []
        self._sessions: dict[SourceName, SourceSession] | None = None
        self._tooling: Tooling | None = None
        self._exits = ExitStack()
        self._accounts: tuple[Account, ...] | None = None
        self._models: dict[str, Classifier] = {}
        self._servers = ExitStack()
        """The span models' servers, kept from first use until the groups are built."""

    # The generation

    def _retried(self) -> Generation | None:
        """The generation an earlier attempt with this run's retry key started."""
        key = self.options.retry_key
        if key is None:
            return None
        base = self.options.work / self.spec.name
        for path in sorted(base.glob(f"*/{RUN_RECORD}"), reverse=True):
            if PRUNING in path.parent.name:
                continue
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                # prune removed it after the glob found it.
                continue
            record = RunRecord.model_validate_json(data)
            if record.retry_key == key:
                return record.generation
        return None

    def _record(self) -> RunRecord:
        resume = self.options.resume or self._retried()
        if resume is None:
            return self._start()
        path = self.options.work / self.spec.name / resume / RUN_RECORD
        if not path.is_file():
            if self.options.resume is None:
                # prune removed the retried generation: the retry starts afresh.
                return self._start()
            message = f"there is no generation {resume} of {self.spec.name} to resume"
            raise RunError(message)
        self.resumed = True
        return RunRecord.model_validate_json(path.read_bytes())

    def _start(self) -> RunRecord:
        """A new generation."""
        created = self.clock()
        generation = new_generation(int(created.timestamp() * 1000))
        record = RunRecord(
            generation=generation,
            spec=self.spec.name,
            created_at=created,
            retry_key=self.options.retry_key,
        )
        root = self.options.work / self.spec.name / generation
        try:
            root.mkdir(parents=True, exist_ok=False)
            (root / RUN_RECORD).write_text(record.model_dump_json(indent=2), encoding="utf-8")
        except OSError as error:
            message = f"cannot start a generation in {self.options.work}: {error.strerror}"
            raise RunError(message) from None
        return record

    def key(self) -> bytes:
        """The anonymization key: from the spec, or generated once per generation."""
        ref = self.spec.secrets.anonymization_key
        if ref is not None:
            return resolve_secret(ref).encode()
        path = self.root / "key"
        if not path.is_file():
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(new_key())
        return path.read_bytes()

    # Stage bookkeeping

    def _dir(self, stage: Stage, group: GroupName | None = None) -> Path:
        return self.root / stage if group is None else self.root / stage / group

    def manifest(self, stage: Stage, group: GroupName | None = None) -> StageManifest | None:
        """A completed stage's manifest, if there is one."""
        path = self._dir(stage, group) / _MANIFEST
        return StageManifest.model_validate_json(path.read_bytes()) if path.is_file() else None

    def required(self, stage: Stage, group: GroupName | None = None) -> StageManifest:
        """A completed stage's manifest; raises if the stage has not completed."""
        found = self.manifest(stage, group)
        if found is None:
            message = (
                f"stage {stage} has not completed in generation {self.record.generation}; "
                "include it in the stages to run"
            )
            raise RunError(message)
        return found

    def _discard(self, directory: Path) -> None:
        """Clear an earlier attempt's directory.

        It is moved aside first: a process the interrupted attempt started may
        still be writing into it, and must not get in the way of the new attempt.
        """
        if self._tooling is not None:
            self._tooling.runtime.release(directory)
        stale = self.root / ".stale" / f"{directory.name}-{time.time_ns()}"
        stale.parent.mkdir(exist_ok=True)
        directory.rename(stale)
        shutil.rmtree(stale, ignore_errors=True)

    def _wanted(self, stage: Stage) -> bool:
        return stage in self.options.stages

    def _stage(
        self,
        stage: Stage,
        group: GroupName | None,
        inputs: object,
        work: Callable[[Path], dict[str, JsonValue]],
    ) -> StageManifest:
        """Run ``work`` in a fresh directory unless a manifest with these inputs exists."""
        digest = fingerprint(inputs)
        existing = self.manifest(stage, group)
        label = self._label(stage, group)
        if existing is not None and existing.inputs == digest:
            progress.note(f"{label}: reused, its inputs are unchanged")
            self.records.append(
                StageRecord(
                    stage=stage,
                    group=group,
                    status=StageStatus.REUSED,
                    seconds=0.0,
                    engine=self._second(),
                )
            )
            return existing
        if not self._wanted(stage):
            message = (
                f"stage {stage} has to run (its inputs changed or it never ran) but was "
                "not requested; include it in the stages to run"
            )
            raise RunError(message)
        directory = self._dir(stage, group)
        if directory.exists():
            self._discard(directory)
        directory.mkdir(parents=True)
        started = time.monotonic()
        with progress.stage(label):
            outputs = work(directory)
        seconds = round(time.monotonic() - started, 3)
        manifest = StageManifest(
            stage=stage,
            group=group,
            inputs=digest,
            finished_at=self.clock(),
            seconds=seconds,
            outputs=outputs,
        )
        (directory / _MANIFEST).write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        self.records.append(
            StageRecord(
                stage=stage,
                group=group,
                status=StageStatus.RAN,
                seconds=seconds,
                engine=self._second(),
            )
        )
        return manifest

    def _label(self, stage: Stage, group: GroupName | None) -> str:
        """How progress lines name a stage: ``load [orders]``, with a second source's engine."""
        label = str(stage) if group is None else f"{stage} [{group}]"
        second = self._second()
        return label if second is None else f"{label} ({second})"

    def _second(self) -> EngineName | None:
        """The engine, if this run builds a second source."""
        return None if self.options.within is None else self.engine.name

    # Stages

    def tooling(self) -> Tooling:
        """The container runtime engine software runs in, built on first use."""
        if self._tooling is None:
            runtime: ContainerRuntime
            if self.spec.runtime is not None:
                ((kind, settings),) = self.spec.runtime.items()
                runtime = self.registry.runtime(kind, settings)
            elif not self.engine.capabilities().containers:
                # Nothing of the engine's runs in a container; a model server would.
                runtime = NoRuntime()
            else:
                message = (
                    "the spec has no `runtime`; extract and the stages after it run engine "
                    "software in containers (`runtime: {docker: {}}` or `{kubernetes: ...}`)"
                )
                raise RunError(message)
            self._tooling = Tooling(
                runtime=runtime,
                image=self.spec.working.image,
                server=self.spec.working.server,
            )
        return self._tooling

    def sessions(self) -> dict[SourceName, SourceSession]:
        """A connection to every source, in the spec's order, opened on first use."""
        if self._sessions is None:
            require_inside("reading the source", self.registry)
            self._sessions = {
                name: self._exits.enter_context(self.engine.connect(source.connection))
                for name, source in self.spec.sources.items()
            }
        return self._sessions

    def plan(self) -> Plan:
        """Plan against the live catalog, or reuse the generation's plan."""
        path = self._dir(Stage.PLAN) / "plan.json"
        if not self._wanted(Stage.PLAN):
            if not path.is_file() or self.manifest(Stage.PLAN) is None:
                message = f"generation {self.record.generation} has no plan; include plan"
                raise RunError(message)
            return Plan.model_validate_json(path.read_bytes())
        sources = catalogs(self.sessions())
        options = self.options.plan.model_copy(update={"now": self.record.created_at})
        planned = plan(self.spec, sources, self.lock, self.engine.capabilities(), options)
        inputs = {
            "spec": self.spec,
            "sources": [(s.name, s.catalog.fingerprint(), s.server_version) for s in sources],
            "lock": None if self.lock is None else self.lock.fingerprint,
            "options": options,
            "models": planned.models,
        }

        def work(directory: Path) -> dict[str, JsonValue]:
            (directory / "plan.json").write_text(planned.model_dump_json(indent=2), "utf-8")
            return {"strategy": planned.strategy.value, "tables": len(planned.extracted())}

        self._stage(Stage.PLAN, None, inputs, work)
        self.warnings.extend(planned.warnings)
        return Plan.model_validate_json(path.read_bytes())

    def extract(self, planned: Plan) -> tuple[SourceExtract, ...]:
        """Read the chosen rows of every source, each under its own snapshot.

        The snapshots are opened one after another before anything is read,
        so they are as close together as the sources allow.
        """
        inputs = {
            "tables": planned.tables,
            "edges": planned.edges,
            "strategy": planned.strategy,
            "as_of": planned.as_of,
            "excludes": planned.excludes,
            "catalog": planned.catalog_fingerprint,
            "pulled": [(g.name, g.tables, g.pulled) for g in planned.groups if g.standalone],
            "sources": planned.sources,
            "followed": None
            if self.options.within is None
            else fingerprint((self.options.within / Stage.EXTRACT / _MANIFEST).read_bytes()),
        }

        def work(directory: Path) -> dict[str, JsonValue]:
            graph = planned.graph()
            sessions = self.sessions()
            with ExitStack() as stack:
                snapshots: dict[SourceName, Snapshot] = {}
                opened: dict[SourceName, dt.datetime] = {}
                for source in planned.sources:
                    snapshots[source.name] = stack.enter_context(
                        sessions[source.name].snapshot(planned.as_of)
                    )
                    opened[source.name] = self.clock()
                reader = _Routed(planned, snapshots)
                selections = (
                    nested_conditions(graph)
                    if planned.strategy == "nested"
                    else key_conditions(graph, reader)
                )
                selections = self._followed(planned, selections)
                results: list[JsonValue] = []
                for source in planned.sources:
                    result = snapshots[source.name].extract(
                        planned.of_source(source.name),
                        selections,
                        directory / "data" / source.name,
                        self.tooling(),
                    )
                    read = SourceExtract(
                        source=source.name, opened_at=opened[source.name], result=result
                    )
                    results.append(_JSON.validate_python(read.model_dump(mode="json")))
                self._pull(planned, graph, reader, selections, directory)
                unmatched = 0
                if planned.paths_from is not None:
                    paths, unmatched = self._paths(
                        planned, planned.paths_from, graph, reader, selections
                    )
                    (directory / _PATHS).write_text(json.dumps(paths), "utf-8")
            return {"sources": results, "unmatched_paths": unmatched}

        manifest = self._stage(Stage.EXTRACT, None, inputs, work)
        unmatched = manifest.outputs.get("unmatched_paths")
        if unmatched:
            self.warnings.append(
                f"files.paths_from: {unmatched} value(s) did not match the pattern, so their"
                " files were not copied; check `match`"
            )
        return _load(tuple[SourceExtract, ...], manifest.outputs["sources"])

    def _pull(
        self,
        planned: Plan,
        graph: Graph,
        reader: "_Routed",
        selections: dict[TableName, Condition],
        directory: Path,
    ) -> None:
        """Read, under each source's snapshot, the rows standalone groups pull in.

        Each standalone group's pulled-in tables, and its own tables that gain
        rows they reference, are extracted again with only the rows its image
        holds, each by the source it belongs to, into that source's group
        extract (:func:`~datadouble.engine.group_extract_path`); ``load``
        takes them from there.
        """
        keyed: Mapping[TableName, Condition] | None = None
        for group in planned.groups:
            if not group.standalone or not group.pulled:
                continue
            if keyed is None:
                # Nested conditions refer to other tables' selections, which a
                # projection cannot see; the keys strategy's stand alone. Under
                # the nested strategy this reads every table's keys once more,
                # the cost that strategy otherwise avoids, and only when a
                # standalone group pulls something in.
                # A followed spec's rows (``_followed``) join them, as they
                # joined the shared selections.
                keyed = (
                    self._followed(planned, key_conditions(graph, reader))
                    if planned.strategy == "nested"
                    else selections
                )
            conditions = pulled_rows(
                planned.edges, frozenset(group.tables), group.rows(), keyed, reader
            )
            for source in planned.sources:
                own = planned.of_source(source.name)
                tables = tuple(r for r in own.tables if r.table in conditions)
                if not tables:
                    continue
                target = group_extract_path(directory / "data" / source.name, group.name)
                part = own.model_copy(update={"tables": tables})
                reader.snapshots[source.name].extract(part, conditions, target, self.tooling())

    @staticmethod
    def _paths(
        planned: Plan,
        wanted: PlannedPaths,
        graph: Graph,
        snapshot: KeyReader,
        selections: Mapping[TableName, Condition],
    ) -> tuple[list[str], int]:
        """The paths the chosen rows name, and how many values the pattern did not match.

        The rows are read through the snapshot.
        """
        # A nested condition refers to other tables' selections, which a projection
        # cannot see; the keys strategy's conditions stand alone.
        keyed = key_conditions(graph, snapshot) if planned.strategy == "nested" else selections
        rows = snapshot.project(wanted.table, keyed[wanted.table], wanted.columns)
        paths: set[str] = set()
        unmatched = 0
        for row in rows:
            path = wanted.path(row)
            if path is not None:
                paths.add(path)
            elif all(value is not None for value in row):
                unmatched += 1
        return sorted(paths), unmatched

    def _followed(
        self, planned: Plan, selections: dict[TableName, Condition]
    ) -> dict[TableName, Condition]:
        """A second source's selections, with the rows the parent's ``paths_from`` names.

        Each of the second source's tables also gets the rows whose key is one
        of the paths; the adapter keeps those that are its own.
        """
        if self.options.within is None:
            return selections
        file = self.options.within / Stage.EXTRACT / _PATHS
        if not file.is_file():
            return selections
        paths = frozenset((path,) for path in _PATH_LIST.validate_json(file.read_bytes()))
        followed = dict(selections)
        # The plan's catalog holds exactly the extracted tables.
        for table in planned.catalog.tables:
            followed[table.name] = AnyOf(
                (selections[table.name], ValuesIn(table.primary_key, paths))
            )
        return followed

    def load(self, working: WorkingDatabases, planned: Plan, group: PlannedGroup) -> None:
        """Build the group's working database."""
        inputs = {
            "extract": fingerprint(self.required(Stage.EXTRACT)),
            "group": group,
            "hooks": self.spec.hooks.before_load,
        }

        def work(directory: Path) -> dict[str, JsonValue]:
            counts = working.load(
                planned,
                group,
                tuple(self._dir(Stage.EXTRACT) / "data" / s.name for s in planned.sources),
                directory / "db",
                self.spec.hooks.before_load,
            )
            return {"counts": _counts(counts)}

        self._stage(Stage.LOAD, group.name, inputs, work)

    def transform(
        self, working: WorkingDatabases, planned: Plan, group: PlannedGroup, key: bytes
    ) -> None:
        """Anonymize a copy of the group's working database."""
        members = set(group.packaged())
        rules = tuple(rule for rule in planned.anonymization if rule.column.table in members)
        anonymizer = Anonymizer(key, planned.locales, partial(self.model, planned))
        key_id = hmac.new(key, b"datadouble key id", hashlib.sha256).hexdigest()[:16]
        inputs = {
            "load": fingerprint(self.required(Stage.LOAD, group.name)),
            "rules": rules,
            "hooks": self.spec.hooks.after_transform,
            "key": key_id,
            "locales": planned.locales,
            # The models scrub uses, by what they run, never a key.
            "models": [(m.name, m.kind, m.model) for m in planned.models],
        }
        cut: dict[ColumnRef, int] = {}
        transformation = Transformation(
            rules,
            value_mapper(anonymizer, cut),
            self.spec.hooks.after_transform,
            keys=chunk_keys(planned.catalog, rules),
            chunk_rows=self.spec.transform.chunk_rows,
        )

        def work(directory: Path) -> dict[str, JsonValue]:
            counts = working.transform(
                group,
                self._dir(Stage.LOAD, group.name) / "db",
                directory / "db",
                transformation,
            )
            return {
                "counts": _counts(counts),
                "rules": {str(r.column): fingerprint(r.rule) for r in rules if anonymizes(r.rule)},
                # Apart from the rules, so nobody takes a shortened column for an anonymized one.
                "shortened": {
                    str(r.column): r.rule.shorten.characters
                    for r in rules
                    if isinstance(r.rule, ShortenRule)
                },
                "rewrites": [str(c) for c in planned.rewrites if c.table in members],
                "cut": {str(column): count for column, count in cut.items() if count},
            }

        manifest = self._stage(Stage.TRANSFORM, group.name, inputs, work)
        limits = {str(rule.column): rule.limit for rule in rules}
        self.warnings.extend(
            f"{column}: {count} replacement(s) did not fit the column's {limits[column]},"
            " so the transform cut them short; widen the column at the source to keep"
            " them whole"
            for column, count in _load(dict[str, int], manifest.outputs.get("cut", {})).items()
        )

    def model(self, planned: Plan, name: str) -> Classifier:
        """The span model ``name`` from the plan, started on first use and kept for the run.

        Its server runs in the spec's runtime, so one build starts it once
        whatever number of groups and columns use it. A model that can't
        start fails the run: scrub never leaves names it was asked to find.
        """
        found = self._models.get(name)
        if found is not None:
            return found
        entry = next((m for m in planned.models if m.name == name), None)
        if entry is None:
            message = f"the plan lists no model {name!r}; plan again"
            raise ClassifyError(message)
        try:
            factory = self.registry.classifier(entry.kind)
        except RegistryError as error:
            raise ClassifyError(str(error)) from None
        progress.step(f"starting model {entry.name} ({entry.model})")
        started = self._servers.enter_context(
            factory(entry, self.tooling().runtime, self.root / "model")
        )
        if isinstance(started, Judge):
            message = (
                f"model {entry.name!r} judges whole tables and can't mark names in text;"
                " give the scrub rule the model of a span model, such as one of kind builtin"
            )
            raise ClassifyError(message)
        self._models[name] = started
        return started

    def stop_models(self) -> None:
        """Stop the span models' servers this run started."""
        self._servers.close()
        self._models.clear()

    def identity(self, group: PlannedGroup, line: str, server_version: str) -> ImageIdentity:
        """The identity of the group's image in this generation.

        Its directory and file prefix are rendered from the spec's ``layout`` once,
        here, and recorded in the identity; every later write uses the recorded
        names. The directory gets a suffix if another generation in a store's line
        already has its name. A generation already stored under another name, as
        when a resumed run finds a different server version, is refused rather
        than stored twice.
        """
        prefix = f"{self.spec.name}/{group.name}/{self.engine.name}-{line}"
        taken = {
            directory: generation
            for store in self.stores()
            for generation, directory in stored(store, prefix).items()
        }
        generation = self.record.generation
        values = LayoutValues(
            spec=self.spec.name,
            group=group.name,
            engine=self.engine.name,
            line=line,
            version=server_version,
            generation=generation,
        )
        directory, file_prefix = generation_names(self.spec.layout, values, taken)
        earlier = sorted(d for d, g in taken.items() if g == generation and d != directory)
        if earlier:
            message = (
                f"generation {generation} is already stored as {prefix}/{earlier[0]}, but the"
                f" working server is now {server_version}; start a new generation rather"
                " than resuming this one"
            )
            raise RunError(message)
        return ImageIdentity(
            spec=self.spec.name,
            group=group.name,
            engine=self.engine.name,
            engine_version=line,
            generation=generation,
            directory=directory,
            file_prefix=file_prefix,
        )

    def package(
        self,
        working: WorkingDatabases,
        planned: Plan,
        group: PlannedGroup,
        context: "_Context",
    ) -> None:
        """Package every requested format of the group's image."""
        extracts = context.extract
        version = working.server_version()
        line = version_line(version, self.engine.capabilities().version_line)
        accounts = self.accounts()
        inputs = {
            "transform": fingerprint(self.required(Stage.TRANSFORM, group.name)),
            "formats": planned.formats,
            "version": version,
            "line": line,
            # Keyed, so a changed password packages again without the inputs revealing it.
            "accounts": [_account_digest(context.key, account) for account in accounts],
        }

        def work(directory: Path) -> dict[str, JsonValue]:
            transformed = self.required(Stage.TRANSFORM, group.name)
            # The stores are listed only when the group is packaged, so a resumed
            # generation keeps the directory it was given.
            identity = self.identity(group, line, version)
            build = {
                "identity": identity,
                "datadouble": __version__,
                "sources": {
                    read.source: {
                        "server_version": read.result.server_version,
                        "snapshot": read.result.snapshot,
                        "snapshots": read.result.snapshots,
                        "snapshot_at": read.opened_at,
                        "snapshot_seconds": read.result.snapshot_seconds,
                    }
                    for read in extracts
                },
                "between_sources": planned.between_sources,
                "spec_layers": planned.spec_layers,
                "working_server_version": version,
                "requirements": planned.catalog.requirements,
                "omitted": planned.omitted,
                "as_of": planned.as_of,
                "strategy": planned.strategy,
                "strict": planned.strict,
                "excludes": planned.excludes,
                "seeds": planned.seeds,
                "unselected": planned.unselected,
                "accounts": [
                    {"user": account.user, "privileges": account.privileges} for account in accounts
                ],
                "group": group,
                "transform": transformed.outputs,
                "stages": {r.stage.value: r.status.value for r in self.records},
            }
            manifest = json.dumps(
                TypeAdapter(object).dump_python(build, mode="json"), indent=2, sort_keys=True
            ).encode()
            archives: list[JsonValue] = []
            for image_format in planned.formats:
                files = directory / str(image_format)
                files.mkdir()
                progress.step(f"packaging the {image_format} format")
                working.package(self._dir(Stage.TRANSFORM, group.name) / "db", image_format, files)
                if accounts and image_format is ImageFormat.PHYSICAL:
                    progress.step(f"adding {len(accounts)} account(s) to the physical format")
                    # The server adding them writes the files in place; links
                    # would carry those writes into the transformed database.
                    problem = detach_tree(files)
                    if problem:
                        message = f"cannot copy the image before adding accounts: {problem}"
                        raise RunError(message)
                    _adding_accounts(working).add_accounts(files, accounts)
                archive = directory / identity.archive_key(image_format).rsplit("/", 1)[1]
                progress.step(f"archiving the {image_format} format")
                found = pack(files, manifest, archive)
                shutil.rmtree(files)
                entry = ImageArchive(
                    format=image_format, key=identity.archive_key(image_format), digest=found
                )
                archives.append(_JSON.validate_python(entry.model_dump(mode="json")))
            return {
                "identity": _JSON.validate_python(identity.model_dump(mode="json")),
                "archives": archives,
                "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
                "server_version": version,
            }

        self._stage(Stage.PACKAGE, group.name, inputs, work)

    def verify(
        self, working: WorkingDatabases, planned: Plan, group: PlannedGroup
    ) -> VerificationReport:
        """Restore every format and check it, scanning the first for personal data."""
        packaged = self.required(Stage.PACKAGE, group.name)
        transformed = self.required(Stage.TRANSFORM, group.name)
        inputs = {
            "package": fingerprint(packaged),
            "edges": planned.edges,
            "pii_allow": planned.pii_allow,
            "locales": planned.locales,
            "assertions": planned.assertions,
        }
        expected = _load(tuple[TableCount, ...], transformed.outputs["counts"])

        def work(directory: Path) -> dict[str, JsonValue]:
            reports: list[FormatReport] = []
            # Every format holds the same rows, so one scan covers the image
            # (decision 170): the first format that restores is scanned.
            scanned = False
            for archive in _load(tuple[ImageArchive, ...], packaged.outputs["archives"]):
                file = self._dir(Stage.PACKAGE, group.name) / archive.key.rsplit("/", 1)[1]
                scratch = directory / str(archive.format)
                try:
                    progress.step(f"unpacking the {archive.format} archive")
                    image, _ = unpack(file, scratch / "archive")
                    progress.step(f"restoring the {archive.format} format")
                    with working.restore(image, archive.format, scratch / "restored") as restored:
                        checked = check_image(planned, group, archive.format, restored, expected)
                        if not scanned:
                            scan = pii_scan(planned, group, restored)
                            checked = checked.model_copy(
                                update={"checks": (*checked.checks, *scan)}
                            )
                            scanned = True
                        reports.append(checked)
                except (EngineError, ImageError, OSError) as error:
                    reports.append(restore_failed(archive.format, str(error)))
                shutil.rmtree(scratch, ignore_errors=True)
            report = VerificationReport(
                group=group.name, locales=planned.locales, formats=tuple(reports)
            )
            return {"report": _JSON.validate_python(report.model_dump(mode="json"))}

        manifest = self._stage(Stage.VERIFY, group.name, inputs, work)
        return _load(VerificationReport, manifest.outputs["report"])

    def summary(
        self, planned: Plan, group: PlannedGroup, report: VerificationReport
    ) -> ImageSummary:
        """The image summary for the group's image."""
        packaged = self.required(Stage.PACKAGE, group.name)
        checks = report.checks()
        return ImageSummary(
            identity=_load(ImageIdentity, packaged.outputs["identity"]),
            built_at=packaged.finished_at,
            archives=_load(tuple[ImageArchive, ...], packaged.outputs["archives"]),
            manifest_sha256=str(packaged.outputs["manifest_sha256"]),
            strict=Strict.lowest() if planned.strict is None else planned.strict.strict,
            server_version=str(packaged.outputs["server_version"]),
            accounts=tuple(account.user for account in self.spec.package.accounts),
            verification=Verification(
                passed=report.passed(),
                locales=report.locales,
                checks=len(checks),
                failed=sum(not check.passed for check in checks),
            ),
        )

    def accounts(self) -> tuple[Account, ...]:
        """``package.accounts``, with their passwords resolved once, on first use."""
        if self._accounts is None:
            self._accounts = tuple(
                Account(
                    user=account.user,
                    password=account.password
                    if isinstance(account.password, str)
                    else resolve_secret(account.password),
                    privileges=account.privileges,
                )
                for account in self.spec.package.accounts
            )
        return self._accounts

    def stores(self) -> list[Store]:
        """The spec's stores."""
        return [
            self.registry.store(kind, settings)
            for entry in self.spec.store
            for kind, settings in entry.items()
        ]

    def store(
        self, group: PlannedGroup, summary: ImageSummary, report: VerificationReport
    ) -> list[str]:
        """Write a verified image, its summary and its verification report to every store."""
        stores = self.stores()
        if not stores:
            message = "the spec lists no stores"
            raise RunError(message)
        inputs = {
            "verify": fingerprint(self.required(Stage.VERIFY, group.name)),
            "stores": self.spec.store,
            # How to sign, never the key: a key reference names where the key lives.
            "signing": self.spec.signing,
        }

        def work(_directory: Path) -> dict[str, JsonValue]:
            written: list[JsonValue] = []
            signed, bundle = summary, None
            if self.spec.signing is not None:
                bundle = sign(summary, self.spec.signing.cosign)
                signed = summary.model_copy(update={"signature": bundle_key(summary)})
            # Another build may have taken the name since packaging chose it, such
            # as one started in the same second on another machine.
            for store in stores:
                there = summary_at(store, summary.identity.summary_key())
                if there is not None and there.identity.generation != summary.identity.generation:
                    message = (
                        f"{store.describe()} already holds generation"
                        f" {there.identity.generation} in {summary.identity.location()};"
                        " start a new generation"
                    )
                    raise RunError(message)
            for store in stores:
                for archive in summary.archives:
                    name = archive.key.rsplit("/", 1)[1]
                    progress.step(f"writing the {archive.format} archive to {store.describe()}")
                    store.put_file(archive.key, self._dir(Stage.PACKAGE, group.name) / name)
                store.put_bytes(
                    summary.identity.report_key(), report.model_dump_json(indent=2).encode()
                )
                if bundle is not None:
                    store.put_bytes(bundle_key(summary), bundle)
                # The summary goes last: its presence means the image is complete.
                store.put_bytes(
                    summary.identity.summary_key(), signed.model_dump_json(indent=2).encode()
                )
                written.append(f"{store.describe()}/{summary.identity.summary_key()}")
            return {"stored": written}

        manifest = self._stage(Stage.STORE, group.name, inputs, work)
        return _load(list[str], manifest.outputs["stored"])

    # The whole run

    def execute(self) -> RunResult:
        """Run the requested stages, reusing completed ones.

        A spec with ``files`` builds them as a second source in the same
        generation: their extract follows the source's, and their groups' images
        come after the source's. One process at a time runs a generation.
        """
        try:
            return self._alone()
        except _RemovedError:
            if self.options.resume is not None or not self.resumed:
                message = (
                    f"generation {self.record.generation} of {self.spec.name} was removed by prune"
                )
                raise RunError(message) from None
        # prune removed the generation this retry found, after it found it: start afresh.
        self.record = self._start()
        self.root = (self.options.work / self.spec.name / self.record.generation).resolve()
        self.resumed = False
        return self.execute()

    def _alone(self) -> RunResult:
        """Execute under the generation's lock and heartbeat, unless another process runs it."""
        generation = f"generation {self.record.generation} of {self.spec.name}"
        with ExitStack() as held:
            try:
                alone = held.enter_context(running(self.root))
            except FileNotFoundError:
                raise _RemovedError from None
            except OSError as error:
                if error.errno not in NO_LOCKS:
                    raise
                message = (
                    f"cannot lock {generation} in {self.options.work}: its filesystem does not"
                    f" support file locks ({error.strerror}); mount the work volume with locking,"
                    " such as NFS without nolock"
                )
                raise RunError(message) from None
            if not (self.root / RUN_RECORD).is_file():
                raise _RemovedError
            if not alone:
                message = f"{generation} is already running"
                raise RunError(message)
            held.enter_context(beating(self.root))
            return self._report()

    def _report(self) -> RunResult:
        stages = f"stages {','.join(self.options.stages)}"
        detail = f"resumed, {stages}" if self.resumed else stages
        with progress.stage(
            f"{self.spec.name} generation {self.record.generation}", detail
        ) as ending:
            result = self._execute()
            if result.failed():
                ending.outcome = "failure"
            elif result.warnings:
                ending.outcome = "warning"
            else:
                ending.outcome = "success"
            return result

    def _execute(self) -> RunResult:
        with self._exits:
            # An unresolvable password fails the run before it reads anything.
            self.accounts()
            files = self._files()
            if files is not None:
                self._exits.enter_context(files.exits)
            planned = self.plan()
            files_planned = files.plan() if files is not None else None
            outputs = _Outputs()
            if self._needs(Stage.EXTRACT):
                with ExitStack() as opened:
                    opened.callback(self.stop_models)
                    builds: list[tuple[Run, _Context]] = [(self, self.extracted(planned))]
                    opened.callback(builds[0][1].working.close)
                    if files is not None and files_planned is not None:
                        opened.callback(files.stop_models)
                        builds.append((files, files.extracted(files_planned)))
                        opened.callback(builds[1][1].working.close)
                    for run, context in builds:
                        for group in context.planned.groups:
                            run.build(context, group, outputs)
                if self.resumed:
                    # The interrupted attempt may have started a server after this one
                    # released its stage; every server of this run has stopped by now.
                    self.tooling().runtime.release(self.root)
            records = [*self.records, *(files.records if files is not None else [])]
            warnings = [*self.warnings, *(files.warnings if files is not None else [])]
            return RunResult(
                generation=self.record.generation,
                work=str(self.root),
                stages=tuple(records),
                verification=tuple(outputs.reports),
                images=tuple(outputs.summaries),
                stored=tuple(outputs.stored),
                warnings=tuple(warnings),
            )

    def _files(self) -> "Run | None":
        """The run of the spec's ``files``, if it has them."""
        spec = self.spec.files_spec()
        if spec is None:
            return None
        # The spec's strict mode and formats are its source's; the files' have their own.
        options = self.options.model_copy(
            update={"plan": PlanOptions(layers=self.options.plan.layers), "within": self.root}
        )
        return Run(spec, None, self.registry, options, self.clock)

    @property
    def exits(self) -> ExitStack:
        """What closes this run's connections."""
        return self._exits

    def extracted(self, planned: Plan) -> "_Context":
        """Extract, and open the working databases the groups are built in."""
        check_owner(self.engine)
        scratch = self.root / "scratch"
        # Check the image before reading the snapshot, which can take hours.
        checked = bool(planned.catalog.requirements) and self._wanted(Stage.EXTRACT)
        if checked:
            version = newest(tuple(source.server_version for source in planned.sources))
            checking = self.engine.working(scratch, self.tooling(), version)
            try:
                _require(checking, planned)
            finally:
                checking.close()
        extracted = self.extract(planned)
        # The sources share a version line (the plan checks), so the newest reads them all.
        version = newest(tuple(read.result.server_version for read in extracted))
        working = self.engine.working(scratch, self.tooling(), version)
        if planned.catalog.requirements and not checked:
            _require(working, planned)
        return _Context(
            working=working,
            planned=planned,
            extract=extracted,
            key=self.key() if self._needs(Stage.TRANSFORM) else b"",
        )

    def _needs(self, stage: Stage) -> bool:
        """Whether ``stage`` or a later one was requested."""
        order = list(Stage)
        return any(self._wanted(s) for s in order[order.index(stage) :])

    def build(self, context: "_Context", group: PlannedGroup, outputs: "_Outputs") -> None:
        """Build, check and store one group's image."""
        working, planned = context.working, context.planned
        if self._needs(Stage.LOAD):
            self.load(working, planned, group)
        if self._needs(Stage.TRANSFORM):
            self.transform(working, planned, group, context.key)
        if self._needs(Stage.PACKAGE):
            self.package(working, planned, group, context)
        if self._needs(Stage.VERIFY):
            report = self.verify(working, planned, group)
            outputs.reports.append(report)
            summary = self.summary(planned, group, report)
            outputs.summaries.append(summary)
            # Only verified images are stored; a failed one makes the run fail.
            if self._wanted(Stage.STORE) and report.passed():
                outputs.stored.extend(self.store(group, summary, report))


@dataclass(frozen=True, slots=True)
class _Context:
    working: WorkingDatabases
    planned: Plan
    extract: tuple[SourceExtract, ...]
    key: bytes


@dataclass(slots=True)
class _Outputs:
    reports: list[VerificationReport] = field(default_factory=list[VerificationReport])
    summaries: list[ImageSummary] = field(default_factory=list[ImageSummary])
    stored: list[str] = field(default_factory=list[str])


def catalogs(sessions: Mapping[SourceName, SourceSession]) -> tuple[SourceCatalog, ...]:
    """Every source's live catalog and server version, in the spec's order."""
    several = len(sessions) > 1
    return tuple(
        SourceCatalog(
            name=name,
            catalog=session.catalog(),
            server_version=session.server_version(),
            # Only several sources can collide on a database without tables.
            namespaces=session.namespaces() if several else (),
        )
        for name, session in sessions.items()
    )


@dataclass(frozen=True, slots=True)
class _Routed:
    """Reads each table's keys through the snapshot of the source that holds it."""

    planned: Plan
    snapshots: Mapping[SourceName, Snapshot]

    def project(
        self, table: TableName, condition: Condition, columns: tuple[ColumnName, ...]
    ) -> Iterable[KeyTuple]:
        return self.snapshots[self.planned.source_of(table)].project(table, condition, columns)


def _counts(counts: tuple[TableCount, ...]) -> list[JsonValue]:
    return [_JSON.validate_python(count.model_dump(mode="json")) for count in counts]


def _load[T](kind: type[T], value: JsonValue) -> T:
    """Read a manifest field back into its model, through JSON so enums parse."""
    return TypeAdapter(kind).validate_json(json.dumps(value))


def _require(working: WorkingDatabases, planned: Plan) -> None:
    """Fail unless the working image provides every requirement the copies keep."""
    available = working.available()
    if available is None:
        return
    problems = tuple(
        (source.name, problem)
        for source in planned.sources
        for problem in unmet(source.requirements, available)
    )
    if problems:
        raise RequirementError(problems)


def _account_digest(key: bytes, account: Account) -> str:
    """An HMAC of the account under the run's anonymization key, for the package inputs."""
    text = json.dumps([account.user, account.password, account.privileges.value])
    return hmac.new(key, b"datadouble account\0" + text.encode(), hashlib.sha256).hexdigest()


def _adding_accounts(working: WorkingDatabases) -> Accounts:
    """``working``, as working databases that can add accounts (planning checked)."""
    if not isinstance(working, Accounts):
        message = "these working databases cannot give images accounts"
        raise EngineError(message)
    return working
