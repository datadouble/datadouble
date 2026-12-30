# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The engine conformance suite.

An adapter's tests provide a ``harness`` fixture returning an
:class:`EngineHarness` and declare ``class TestConformance(EngineConformance)``.
The suite drives the adapter only through Datadouble's own interfaces; the
harness supplies what needs the engine's own language: a spec over the sample
dataset, and a small scratch source the suite may change.
"""

import datetime as dt
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, ExitStack, closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import pytest
from pydantic import BaseModel, JsonValue, TypeAdapter

from datadouble.catalog import CatalogLock, Column, ColumnKind, write_lock
from datadouble.engine import EngineAdapter, Tooling, unmet
from datadouble.images import ImageSummary, unpack
from datadouble.names import ColumnName, ColumnRef, Generation, GroupName, TableName
from datadouble.planner import Plan, PlanError, PlanOptions, merge
from datadouble.programs import start_program
from datadouble.registry import Registry, installed
from datadouble.run import (
    Run,
    RunOptions,
    RunResult,
    SourceExtract,
    Stage,
    StageManifest,
    StageStatus,
    catalogs,
)
from datadouble.spec import (
    ExpressionRule,
    FixedRule,
    FixedValue,
    ImageFormat,
    NullRule,
    Rule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
    Spec,
    Strategy,
    StrictLevel,
    StrictOverrides,
    parse_spec,
    read_spec,
)
from datadouble.storage import filesystem_store
from datadouble.strict import Difference, Severity
from datadouble.subset import AllRows

_BUILD = (Stage.PLAN, Stage.EXTRACT, Stage.LOAD, Stage.TRANSFORM, Stage.PACKAGE, Stage.VERIFY)
_ID = ColumnName("id")


class ScratchSource(Protocol):
    """A small source the suite may change, holding one table ``items(id)``."""

    @property
    def connection(self) -> Mapping[str, JsonValue]:
        """``sources.<name>.connection`` settings for it."""
        ...

    @property
    def items(self) -> TableName:
        """The ``items`` table."""
        ...

    def add_table(self, name: str) -> None:
        """Create another table ``name(id)`` with a primary key."""
        ...

    def add_column(self, column: str) -> None:
        """Add a nullable text column to ``items``."""
        ...

    def insert(self, item_id: int) -> None:
        """Insert a row into ``items`` from another connection, committed at once."""
        ...

    def write(self, item_id: int, texts: Mapping[str, str]) -> None:
        """Insert a row into ``items`` with text in columns :meth:`add_column` added."""
        ...


PAST = "pastthecut"
"""A word the suite puts at the end of long text, which only the whole text holds."""
GONE = "gone"
"""What :attr:`EngineHarness.relabel` writes."""


@dataclass(frozen=True)
class EngineHarness:
    """What the suite needs from an adapter's tests."""

    engine: EngineAdapter
    sample_spec: str
    """A spec over the sample dataset; ``STORE`` stands for a store directory.

    It must plan with the nested strategy if the engine offers it, produce both
    formats, anonymize ``sample_column`` and verify cleanly.
    """
    sample_column: ColumnRef
    """A column the sample spec anonymizes."""
    scratch: Callable[[], AbstractContextManager[ScratchSource]]
    """A fresh scratch source, removed afterwards."""
    runtime: Mapping[str, Mapping[str, JsonValue]]
    """The ``runtime`` every spec in the suite gets, such as ``{"docker": {}}``."""
    snapshot: bool = True
    """Whether the source has point-in-time snapshots; without, each read sees the data then."""
    chunks: bool = False
    """Whether ``transform`` splits tables into chunks of ``transform.chunk_rows``."""
    typed_columns: tuple[ColumnRef, ...] = ()
    """Columns of the sample's copied rows, each a date, timestamp, boolean,
    decimal or float column the sample spec gives no rule, that hold values
    and are in no key or unique index. A ``fixed`` rule fills each one."""
    relabel: ExpressionRule | None = None
    """For the scratch source's ``label``, a rule in the engine's language that
    writes :data:`GONE` where the same row's ``body`` holds :data:`PAST`. None
    for an engine with no expressions."""

    def with_runtime(self, spec: str) -> str:
        """``spec`` with the harness's runtime added."""
        return f"{spec}\nruntime: {json.dumps(self.runtime)}\n"


_RUNTIME: TypeAdapter[dict[str, dict[str, JsonValue]]] = TypeAdapter(
    dict[str, dict[str, JsonValue]]
)


def runtime_for_tests() -> dict[str, dict[str, JsonValue]]:
    """The runtime for test specs: ``DATADOUBLE_TEST_RUNTIME`` (JSON), or local Docker."""
    return _RUNTIME.validate_json(os.environ.get("DATADOUBLE_TEST_RUNTIME", '{"docker": {}}'))


def files_holding(root: Path, value: str) -> list[str]:
    """The files under ``root`` whose bytes hold ``value``, as paths relative to it.

    The value is looked for as UTF-8, as UTF-16 little-endian (how SQL Server
    stores ``nvarchar``) and as UTF-16 big-endian (how Oracle stores a
    ``CLOB`` in a multibyte database). Every file is read whole, including
    logs, temporary files and free space, so a value anonymization replaced
    is found wherever an engine left it. A test should plant values a
    compressing engine can't shorten, such as random strings with no shared
    prefix.
    """
    wanted = (value.encode(), value.encode("utf-16-le"), value.encode("utf-16-be"))
    return sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file() and any(needle in path.read_bytes() for needle in wanted)
    )


class _Builds:
    """Runs against one harness, in one temporary directory."""

    def __init__(self, harness: EngineHarness, root: Path) -> None:
        self.harness = harness
        self.root = root
        self.registry = Registry(
            engines={str(harness.engine.name): lambda: harness.engine},
            stores={"filesystem": filesystem_store},
            runtimes=installed().runtimes,
        )

    def sample(self, extra: str = "") -> Spec:
        text = self.harness.sample_spec.replace("STORE", str(self.root / "store"))
        return parse_spec(self.harness.with_runtime(text + extra))

    def scratch_spec(self, source: ScratchSource, extra: str = "") -> Spec:
        settings = json.dumps(dict(source.connection))
        # Working databases need the sample's server settings, such as a licence acceptance.
        server = json.dumps(self.sample().working.server)
        # The image the sample names is the one a test run has at hand.
        image = json.dumps(self.sample().working.image)
        engine = self.harness.engine.name
        return parse_spec(
            self.harness.with_runtime(
                f"name: scratch\nsources: {{scratch: {{engine: {engine}, connection: {settings},"
                f" server: {server}, image: {image}}}}}\nsubset: {{unselected: all}}\n{extra}"
            )
        )

    def sources_spec(self, sources: Mapping[str, ScratchSource]) -> Spec:
        """A spec reading every scratch source in ``sources``, by name."""
        server = json.dumps(self.sample().working.server)
        engine = self.harness.engine.name
        listed = ", ".join(
            f"{name}: {{engine: {engine}, connection: {json.dumps(dict(source.connection))},"
            f" server: {server}}}"
            for name, source in sources.items()
        )
        return parse_spec(
            self.harness.with_runtime(
                f"name: scratch\nsources: {{{listed}}}\nsubset: {{unselected: all}}\n"
            )
        )

    def lock_all(self, spec: Spec) -> CatalogLock:
        """A lock of every source of ``spec``, merged as planning merges them."""
        with ExitStack() as stack:
            sessions = {
                name: stack.enter_context(self.harness.engine.connect(source.connection))
                for name, source in spec.sources.items()
            }
            return CatalogLock.of(merge(catalogs(sessions)))

    def lock(self, connection: Mapping[str, JsonValue]) -> CatalogLock:
        with self.harness.engine.connect(connection) as session:
            return CatalogLock.of(session.catalog())

    def run(
        self,
        spec: Spec,
        lock: CatalogLock | None,
        work: str,
        *,
        stages: tuple[Stage, ...] = tuple(Stage),
        resume: Generation | None = None,
        options: PlanOptions | None = None,
    ) -> RunResult:
        settings = RunOptions(
            stages=stages, work=self.root / work, resume=resume, plan=options or PlanOptions()
        )
        return Run(spec, lock, self.registry, settings).execute()

    def restored_values(
        self, result: RunResult, summary: ImageSummary, columns: list[ColumnRef], tag: str
    ) -> dict[str, set[str]]:
        """Distinct values of each column, and row counts, from the logical image if any."""
        archive = min(summary.archives, key=lambda a: a.format is not ImageFormat.LOGICAL)
        group = summary.identity.group
        file = Path(result.work) / "package" / group / archive.key.rsplit("/", 1)[1]
        scratch = self.root / f"restore-{tag}-{group}"
        image, manifest = unpack(file, scratch / "archive")
        ((kind, settings),) = self.harness.runtime.items()
        working = self.harness.engine.working(
            scratch,
            Tooling(
                runtime=self.registry.runtime(kind, settings),
                image=self.sample().working.image,
                server=self.sample().working.server,
            ),
            # The full version: the identity names only the major one, and an
            # engine's images may be tagged by more (Oracle's 23.26.3.0).
            _Built.model_validate_json(manifest).working_server_version,
        )
        found: dict[str, set[str]] = {}
        with closing(working), working.restore(image, archive.format, scratch / "db") as restored:
            tables = sorted({column.table for column in columns})
            for table, rows in restored.counts(tables).items():
                found[f"{table} rows"] = {str(rows)}
            for column in columns:
                found[str(column)] = {str(value) for value in restored.text_values(column)}
        return found


def _sizes(archive: Path) -> dict[str, int]:
    """An archive's bytes as stored, and the bytes of the files in it."""
    with tarfile.open(archive, "r:gz") as opened:
        unpacked = sum(member.size for member in opened.getmembers())
    return {"packed": archive.stat().st_size, "unpacked": unpacked}


class _Built(BaseModel):
    """The part of an image's manifest :meth:`_Builds.restored_values` reads."""

    working_server_version: str


def _compared_format(harness: EngineHarness) -> ImageFormat:
    """The one format a test that compares restored values needs: logical if offered.

    Every format holds the same rows, and :meth:`_Builds.restored_values`
    reads the logical one when there is one, so such a test packages and
    verifies only it. ``test_whole_build`` packages and verifies every format.
    """
    formats = harness.engine.capabilities().formats
    return ImageFormat.LOGICAL if ImageFormat.LOGICAL in formats else formats[0]


_FIXED: dict[ColumnKind, FixedValue] = {
    ColumnKind.DATE: "2001-02-03",
    ColumnKind.TIMESTAMP: "2001-02-03 04:05:06",
    ColumnKind.BOOLEAN: True,
    ColumnKind.DECIMAL: 1,
    ColumnKind.FLOAT: 12.5,
}
"""The fixed value the suite writes in a typed column of each kind."""

_TEXTS: dict[ColumnKind, str] = {
    ColumnKind.DATE: "2001-02-03",
    ColumnKind.TIMESTAMP: "2001-02-03 04:05:06",
    ColumnKind.BOOLEAN: "true",
    ColumnKind.DECIMAL: "1",
    ColumnKind.FLOAT: "12.5",
}
"""What a restored copy shows for each fixed value, before :func:`_normal`."""


def _normal(kind: ColumnKind, text: str) -> str:
    """A restored value's text in one form for its kind, whatever the engine wrote.

    Engines write dates and times with a ``T`` or a space, a sign column, a
    fraction or a zone; booleans as ``1``, ``t`` or ``true``; and numbers
    with or without trailing zeros.
    """
    text = text.strip()
    match kind:
        case ColumnKind.BOOLEAN:
            return str(text.lower() in {"1", "t", "true"})
        case ColumnKind.DECIMAL | ColumnKind.FLOAT:
            return str(Decimal(text).normalize())
        case ColumnKind.DATE:
            return text[: len("2001-02-03")]
        case _:
            return text.replace("T", " ")[: len("2001-02-03 04:05:06")]


def _column_of(lock: CatalogLock, column: ColumnRef) -> Column:
    """``column`` as the lock's catalog has it."""
    table = lock.catalog.table(column.table)
    found = None if table is None else table.column(column.column)
    assert found is not None, f"the catalog has no {column}"
    return found


def _kind(lock: CatalogLock, column: ColumnRef) -> ColumnKind:
    kind = _column_of(lock, column).kind
    assert kind in _FIXED, f"{column} is a {kind} column, not one of {sorted(_FIXED)}"
    return kind


def _key(anonymize: Mapping[str, object], column: ColumnRef) -> str:
    """The sample spec's ``anonymize`` key for ``column``'s table, or its last name if none."""
    name = column.table.name.lower()
    return next(
        (key for key in anonymize if key.rsplit(".", 1)[-1].lower() == name), column.table.name
    )


def _names(table: str, name: str, column: ColumnRef) -> bool:
    """Whether a spec's ``anonymize`` entry, written ``table``, ``name``, is ``column``.

    The spec names tables as briefly as it can, so only the last part is compared.
    """
    last = table.rsplit(".", 1)[-1]
    return last.lower() == column.table.name.lower() and name.lower() == column.column.lower()


def _plan(result: RunResult) -> Plan:
    return Plan.model_validate_json((Path(result.work) / "plan" / "plan.json").read_bytes())


def _extract_counts(result: RunResult) -> list[tuple[str, int]]:
    manifest = StageManifest.model_validate_json(
        (Path(result.work) / "extract" / "manifest.json").read_bytes()
    )
    extracted = TypeAdapter(tuple[SourceExtract, ...]).validate_json(
        json.dumps(manifest.outputs["sources"])
    )
    return sorted(
        (str(count.table), count.rows) for read in extracted for count in read.result.counts
    )


class RunningProcess(Protocol):
    """The part of a started program :func:`wait_for_stage` uses."""

    @property
    def returncode(self) -> int | None:
        """The exit status, once the program has exited."""
        ...

    def poll(self) -> int | None:
        """The exit status if the program has exited, else None."""
        ...

    def communicate(self, *, timeout: float | None = None) -> tuple[str | None, str | None]:
        """The program's remaining output, once it has exited."""
        ...


_TAIL_LINES = 20


def _reached(root: Path, stage: str) -> Path | None:
    for generation in root.glob("*"):
        if (generation / stage).exists():
            return generation
    return None


def _output_tail(process: RunningProcess) -> str:
    """The last lines of an exited program's standard output, if it can be read."""
    try:
        # A program it started may still hold the pipe open; don't wait on it.
        output, _ = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        return "(its output could not be read)"
    lines = (output or "").splitlines()[-_TAIL_LINES:]
    return "\n".join(lines) if lines else "(no output)"


def wait_for_stage(root: Path, stage: str, process: RunningProcess) -> Path:
    """The generation under ``root`` that reaches ``stage`` while ``process`` runs.

    The run may reach the stage and finish between two polls, so the stage is
    looked for once more after the process exits.
    """
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline and process.poll() is None:
        if (generation := _reached(root, stage)) is not None:
            return generation
        time.sleep(0.2)
    if (generation := _reached(root, stage)) is not None:
        return generation
    if process.returncode is None:
        message = f"the run never reached {stage} and is still running"
    else:
        message = (
            f"the run never reached {stage}; it exited with status {process.returncode},"
            f" its output ending:\n{_output_tail(process)}"
        )
    raise AssertionError(message)


class EngineConformance:
    """Tests every engine adapter must pass. Subclass it as ``TestConformance``."""

    def test_catalog_references_resolve(self, harness: EngineHarness, tmp_path: Path) -> None:
        """Every key names columns the catalog has, and every reference a table it has."""
        builds = _Builds(harness, tmp_path)
        with harness.engine.connect(builds.sample().working.connection) as session:
            catalog = session.catalog()
        assert catalog.tables
        for table in catalog.tables:
            names = {c.name for c in table.columns}
            assert set(table.primary_key) <= names
            for fk in table.foreign_keys:
                target = catalog.table(fk.target)
                assert target is not None, fk
                assert set(fk.columns) <= names
                assert set(fk.target_columns) <= {c.name for c in target.columns}

    def test_the_image_provides_the_sources_requirements(
        self, harness: EngineHarness, tmp_path: Path
    ) -> None:
        """The sample spec's working image has every add-on the sample source uses.

        Working databases that need no add-ons (``available()`` is None) pass.
        """
        builds = _Builds(harness, tmp_path)
        spec = builds.sample()
        with harness.engine.connect(spec.working.connection) as session:
            version = session.server_version()
            catalog = session.catalog()
        assert version
        ((kind, settings),) = harness.runtime.items()
        tooling = Tooling(
            runtime=builds.registry.runtime(kind, settings),
            image=spec.working.image,
            server=spec.working.server,
        )
        with closing(harness.engine.working(tmp_path / "scratch", tooling, version)) as working:
            available = working.available()
            assert available is None or unmet(catalog.requirements, available) == ()

    def test_snapshot_is_consistent(self, harness: EngineHarness) -> None:
        """Rows committed after the snapshot opens are not seen through it.

        A source without snapshots documents that each read sees the data as
        it is then, so it must see the later row.
        """
        with harness.scratch() as source:
            source.insert(1)
            with (
                harness.engine.connect(source.connection) as session,
                session.snapshot(dt.datetime.now(tz=dt.UTC)) as snapshot,
            ):
                before = {
                    tuple(map(str, r)) for r in snapshot.project(source.items, AllRows(), (_ID,))
                }
                source.insert(2)
                after = {
                    tuple(map(str, r)) for r in snapshot.project(source.items, AllRows(), (_ID,))
                }
            assert before == {("1",)}
            assert after == ({("1",)} if harness.snapshot else {("1",), ("2",)})

    def test_strict_mode(self, harness: EngineHarness, tmp_path: Path) -> None:
        """New tables and columns behave as the strict-mode table says."""
        builds = _Builds(harness, tmp_path)
        with harness.scratch() as source:
            lock = builds.lock(source.connection)
            source.add_table("added")
            source.add_column("extra")
            spec = builds.scratch_spec(source)

            def findings(level: StrictLevel) -> set[tuple[Difference, Severity]]:
                with pytest.raises(PlanError) as caught:
                    builds.run(
                        spec,
                        lock,
                        f"strict-{level}",
                        stages=(Stage.PLAN,),
                        options=PlanOptions(strict=StrictOverrides(data=level)),
                    )
                assert caught.value.strict is not None
                return {(f.difference, f.severity) for f in caught.value.strict.findings}

            assert findings(StrictLevel.COLUMNS) == {
                (Difference.NEW_TABLE, Severity.FAIL),
                (Difference.NEW_COLUMN, Severity.FAIL),
            }
            assert findings(StrictLevel.TABLES) == {
                (Difference.NEW_TABLE, Severity.FAIL),
                (Difference.NEW_COLUMN, Severity.WARN),
            }
            relaxed = builds.run(
                spec,
                lock,
                "strict-off",
                stages=(Stage.PLAN,),
                options=PlanOptions(strict=StrictOverrides(data=StrictLevel.OFF)),
            )
            assert len(relaxed.warnings) == 2
            excluded = builds.scratch_spec(
                source, 'exclude:\n  tables: ["added"]\nstrict:\n  data: tables\n'
            )
            result = builds.run(excluded, lock, "strict-excluded", stages=(Stage.PLAN,))
            assert [w for w in result.warnings if "new-column" in w]
            assert not [w for w in result.warnings if "new-table" in w]

    def test_both_strategies_choose_the_same_rows(
        self, harness: EngineHarness, tmp_path: Path
    ) -> None:
        """Strategies A and B produce identical row sets on the sample data.

        An engine without strategy A runs strategy B alone, which must verify.
        The rows are compared in one format (:func:`_compared_format`).
        """
        builds = _Builds(harness, tmp_path)
        spec = builds.sample()
        lock = builds.lock(spec.working.connection)
        formats = (_compared_format(harness),)
        if not harness.engine.capabilities().nested:
            only = builds.run(
                spec,
                lock,
                "keys",
                stages=_BUILD,
                options=PlanOptions(strategy=Strategy.KEYS, formats=formats),
            )
            assert not only.failed(), only.verification
            assert any(rows for _, rows in _extract_counts(only))
            return
        results = {
            strategy: builds.run(
                spec,
                lock,
                str(strategy),
                stages=_BUILD,
                options=PlanOptions(strategy=strategy, formats=formats),
            )
            for strategy in (Strategy.NESTED, Strategy.KEYS)
        }
        for result in results.values():
            assert not result.failed(), result.verification
        assert _plan(results[Strategy.NESTED]).strategy is Strategy.NESTED
        assert _extract_counts(results[Strategy.NESTED]) == _extract_counts(results[Strategy.KEYS])
        assert any(rows for _, rows in _extract_counts(results[Strategy.NESTED]))
        plan = _plan(results[Strategy.NESTED])
        anonymized = {rule.column for rule in plan.anonymization}
        compared = [
            ColumnRef(table=table.name, column=column.name)
            for table in plan.catalog.tables
            if table.name in plan.groups[0].tables
            for column in table.columns
            if ColumnRef(table=table.name, column=column.name) not in anonymized
        ]
        restored = {
            strategy: builds.restored_values(result, result.images[0], compared, str(strategy))
            for strategy, result in results.items()
        }
        nested, keys = restored[Strategy.NESTED], restored[Strategy.KEYS]
        differing = {
            name: (sorted(nested[name] - keys[name])[:3], sorted(keys[name] - nested[name])[:3])
            for name in nested
            if nested[name] != keys.get(name)
        }
        assert not differing, differing

    def test_whole_build(self, harness: EngineHarness, tmp_path: Path) -> None:
        """The sample spec runs plan through store, verifies, and stores every format."""
        builds = _Builds(harness, tmp_path)
        spec = builds.sample()
        result = builds.run(spec, builds.lock(spec.working.connection), "work")
        failures = [c for r in result.verification for c in r.checks() if not c.passed]
        assert not failures, failures
        assert result.stored
        for summary in result.images:
            formats = harness.engine.capabilities().formats
            assert {a.format for a in summary.archives} == set(formats)
            assert summary.verification.passed
            # The summary names the exact version, and the identity its line.
            assert summary.server_version is not None
            assert summary.server_version.startswith(summary.identity.engine_version)
        # Each archive's size, packed and unpacked, where CI keeps its reports.
        reports = Path(os.environ.get("DATADOUBLE_TEST_REPORTS", str(tmp_path)))
        (reports / f"image-sizes.{harness.engine.name}.json").write_text(
            json.dumps(
                {
                    f"{s.identity.group}/{a.format}": _sizes(
                        Path(result.work) / "package" / s.identity.group / a.key.rsplit("/", 1)[1]
                    )
                    for s in result.images
                    for a in s.archives
                },
                indent=1,
                sort_keys=True,
            ),
            "utf-8",
        )

    def test_chunks_anonymize_like_one_statement(
        self, harness: EngineHarness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Anonymizing a few rows at a time stores the same values as one statement per table.

        A row anonymized twice, or not at all, would differ: a value rule
        finds no replacement for a value it has already replaced. The values
        are compared in one format (:func:`_compared_format`).
        """
        if not harness.chunks:
            pytest.skip("the adapter does not split transform into chunks")
        monkeypatch.setenv("DATADOUBLE_TEST_ANONYMIZATION_KEY", uuid.uuid4().hex)
        builds = _Builds(harness, tmp_path)
        keyed = "secrets:\n  anonymization_key:\n    env: DATADOUBLE_TEST_ANONYMIZATION_KEY\n"
        specs = {
            "whole": builds.sample(f"{keyed}transform:\n  chunk_rows: 1000000\n"),
            "chunked": builds.sample(f"{keyed}transform:\n  chunk_rows: 3\n"),
        }
        lock = builds.lock(specs["whole"].working.connection)
        options = PlanOptions(formats=(_compared_format(harness),))
        results = {
            name: builds.run(spec, lock, name, stages=_BUILD, options=options)
            for name, spec in specs.items()
        }
        for result in results.values():
            assert not result.failed(), result.verification
        plan = _plan(results["chunked"])
        # Only value rules are compared: Datadouble chooses their values, and
        # one applied twice gives a different one. Expressions may use the
        # engine's own functions, such as the time, and a null rule's column
        # may be binary, which not every engine can read back as text.
        compared = sorted(
            {
                rule.column
                for rule in plan.anonymization
                if rule.column.table in plan.groups[0].tables
                and not isinstance(rule.rule, ExpressionRule | NullRule)
            },
            key=str,
        )
        assert compared
        restored = {
            name: builds.restored_values(result, result.images[0], compared, name)
            for name, result in results.items()
        }
        assert restored["whole"] == restored["chunked"]

    def test_fixed_values_fill_a_column(self, harness: EngineHarness, tmp_path: Path) -> None:
        """A ``fixed`` rule gives every row that held a value the same one, of any kind.

        The sample column takes text, and each of the harness's typed columns
        a value of its own kind, which the engine stores as that type. The
        sample column is in no unique index, where the plan would refuse the
        rule; the planner's own tests cover that refusal.
        """
        builds = _Builds(harness, tmp_path)
        sample = builds.sample()
        column = harness.sample_column
        # A whole email in a reserved domain, which the PII scan accepts.
        value = f"nobody-{uuid.uuid4().hex[:8]}@example.com"
        anonymize = {
            table: {
                name: FixedRule(fixed=value) if _names(table, name, column) else rule
                for name, rule in columns.items()
            }
            for table, columns in sample.anonymize.items()
        }
        assert anonymize != sample.anonymize, "the sample spec has no rule for its column"
        lock = builds.lock(sample.working.connection)
        kinds = {typed: _kind(lock, typed) for typed in harness.typed_columns}
        for typed, kind in kinds.items():
            key = _key(anonymize, typed)
            anonymize[key] = {**anonymize.get(key, {}), typed.column: FixedRule(fixed=_FIXED[kind])}
        spec = sample.model_copy(update={"anonymize": anonymize})
        found = _column_of(lock, column)
        assert not found.unique, f"{column} is in a unique index"
        options = PlanOptions(formats=(_compared_format(harness),))
        result = builds.run(spec, lock, "fixed", stages=_BUILD, options=options)
        assert not result.failed(), result.verification
        columns = [column, *kinds]
        restored = builds.restored_values(result, result.images[0], columns, "fixed")
        assert restored[str(column)] == {value}
        for typed, kind in kinds.items():
            held = {_normal(kind, text) for text in restored[str(typed)]}
            assert held == {_normal(kind, _TEXTS[kind])}, f"{typed} holds {held}"

    @pytest.mark.parametrize("scrubbed", [False, True])
    def test_shortened_text_keeps_whole_characters(
        self, harness: EngineHarness, tmp_path: Path, *, scrubbed: bool
    ) -> None:
        """A cut counts characters, and runs after every other rule on its table.

        The characters kept take two, three and four bytes, and the last takes
        two UTF-16 units, so a cut that counts bytes or units fails. The rule
        that cuts comes first in the spec, and :attr:`EngineHarness.relabel`
        looks for a word past the cut: read from cut text, its condition would
        miss the row and leave the real label. Rows are changed one at a time.
        """
        kept = "\N{LATIN SMALL LETTER E WITH ACUTE}\N{HIRAGANA LETTER A}\N{GRINNING FACE}"
        cut = ShortenOptions(characters=len(kept))
        rule = (
            ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=cut)
            if scrubbed
            else ShortenRule(shorten=cut)
        )
        assert (harness.relabel is not None) == harness.engine.capabilities().expressions
        builds = _Builds(harness, tmp_path)
        with harness.scratch() as source:
            for column in ("body", "label"):
                source.add_column(column)
            source.write(1, {"body": f"{kept}{kept} {PAST}", "label": "mine"})
            source.write(2, {"body": "short", "label": "yours"})
            lock = builds.lock(source.connection)
            table = lock.catalog.table(source.items)
            assert table is not None
            named = {column.name.lower(): column.name for column in table.columns}
            body, label = named["body"], named["label"]
            rules: dict[ColumnName, Rule] = {body: rule}
            if harness.relabel is not None:
                rules[label] = harness.relabel
            spec = builds.scratch_spec(source, "transform:\n  chunk_rows: 1\n").model_copy(
                update={"anonymize": {source.items.name: rules}}
            )
            options = PlanOptions(formats=(_compared_format(harness),))
            result = builds.run(spec, lock, "shorten", stages=_BUILD, options=options)
        assert not result.failed(), result.verification
        columns = [ColumnRef(table=source.items, column=column) for column in (body, label)]
        restored = builds.restored_values(result, result.images[0], columns, "shorten")
        texts, labels = (restored[str(column)] for column in columns)
        # Some engines add a column by writing a row that holds it.
        assert texts - {"x"} == {kept, "sho"}
        assert labels - {"x"} == {GONE if harness.relabel is not None else "mine", "yours"}

    def test_physical_images_carry_accounts(self, harness: EngineHarness, tmp_path: Path) -> None:
        """An engine offering ``accounts`` builds and verifies an image with two of them."""
        if harness.engine.capabilities().accounts is None:
            pytest.skip("the adapter does not offer package.accounts")
        builds = _Builds(harness, tmp_path)
        everything, reading = uuid.uuid4().hex, uuid.uuid4().hex
        spec = builds.sample(
            "package:\n  formats: [physical]\n  accounts:\n"
            f"    - {{user: copyadmin, password: {everything}}}\n"
            f"    - {{user: copyreader, password: {reading}, privileges: read}}\n"
        )
        result = builds.run(spec, builds.lock(spec.working.connection), "accounts")
        assert not result.failed(), result.verification
        assert result.images
        assert all(summary.accounts == ("copyadmin", "copyreader") for summary in result.images)

    def test_killed_run_resumes(self, harness: EngineHarness, tmp_path: Path) -> None:
        """A run killed mid-way resumes from its last completed stage.

        Resuming does not depend on the format, so the run packages one.
        """
        builds = _Builds(harness, tmp_path)
        spec = builds.sample()
        spec_path = tmp_path / "sample.yml"
        spec_path.write_text(
            harness.with_runtime(harness.sample_spec.replace("STORE", str(tmp_path / "store"))),
            "utf-8",
        )
        lock = builds.lock(spec.working.connection)
        write_lock(lock, tmp_path / "sample.lock")
        work = tmp_path / "work"
        chosen = _compared_format(harness)
        command = [
            sys.executable,
            "-m",
            "datadouble.cli",
            "run",
            ",".join(Stage),
            "--spec",
            str(spec_path),
            "--work",
            str(work),
            "--format",
            str(chosen),
        ]
        process = start_program(command[0], command[1:])
        try:
            generation = wait_for_stage(work / spec.name, "transform", process)
        finally:
            process.send_signal(signal.SIGKILL)
            process.wait()
        # The command recorded the spec's file in the plan, so the resumed run
        # passes the same layers; otherwise its plan inputs differ.
        result = builds.run(
            spec,
            lock,
            "work",
            resume=Generation(generation.name),
            options=PlanOptions(layers=read_spec(spec_path).layers, formats=(chosen,)),
        )
        status = {(r.stage, r.group): r.status for r in result.stages}
        assert status[(Stage.PLAN, None)] is StageStatus.REUSED
        assert status[(Stage.EXTRACT, None)] is StageStatus.REUSED
        assert not result.failed(), result.verification
        assert result.stored

    def test_several_sources_build_one_image(self, harness: EngineHarness, tmp_path: Path) -> None:
        """Two sources build one image holding both, each read under its own snapshot.

        A database in both fails the plan, naming it. An engine that reads one
        source per spec fails the plan saying so.
        """
        builds = _Builds(harness, tmp_path)
        if not harness.engine.capabilities().several_sources:
            with harness.scratch() as source:
                spec = builds.sources_spec({"first": source, "second": source})
                with pytest.raises(PlanError) as caught:
                    builds.run(spec, None, "refused", stages=(Stage.PLAN,))
            assert any("one source per spec" in p for p in caught.value.problems)
            return
        with harness.scratch() as first, harness.scratch() as second:
            same = builds.sources_spec({"first": first, "second": first})
            with pytest.raises(PlanError) as caught:
                builds.run(same, None, "same", stages=(Stage.PLAN,))
            assert any("is in sources first and second" in p for p in caught.value.problems)
            first.insert(1)
            second.insert(2)
            spec = builds.sources_spec({"first": first, "second": second})
            result = builds.run(spec, builds.lock_all(spec), "work", stages=_BUILD)
        assert not result.failed(), result.verification
        counts = dict(_extract_counts(result))
        assert counts[str(first.items)] == 1
        assert counts[str(second.items)] == 1
        plan = _plan(result)
        assert [s.name for s in plan.sources] == ["first", "second"]
        (image,) = result.images
        ids = [ColumnRef(table=first.items, column=_ID), ColumnRef(table=second.items, column=_ID)]
        restored = builds.restored_values(result, image, ids, "sources")
        assert restored[str(ids[0])] == {"1"}
        assert restored[str(ids[1])] == {"2"}

    def test_groups_share_a_generation_and_agree(
        self, harness: EngineHarness, tmp_path: Path
    ) -> None:
        """Images from one build share a generation and agree on anonymized values."""
        builds = _Builds(harness, tmp_path)
        table = harness.sample_column.table
        # The small image depends on the big one for its references.
        spec = builds.sample(
            "images:\n"
            "  everything:\n"
            "    include:\n"
            '      tables: ["*"]\n'
            '      functions: ["*"]\n'
            '      views: ["*"]\n'
            '      triggers: ["*"]\n'
            '      types: ["*"]\n'
            '      sequences: ["*"]\n'
            '      events: ["*"]\n'
            "  one:\n"
            "    include:\n"
            f'      tables: ["{table}"]\n'
            "    requires: [everything]\n"
        )
        result = builds.run(
            spec,
            builds.lock(spec.working.connection),
            "work",
            stages=_BUILD,
            options=PlanOptions(formats=(_compared_format(harness),)),
        )
        assert not result.failed(), result.verification
        assert {s.identity.generation for s in result.images} == {result.generation}
        values = {
            s.identity.group: builds.restored_values(result, s, [harness.sample_column], "groups")[
                str(harness.sample_column)
            ]
            for s in result.images
        }
        assert values[GroupName("one")]
        assert values[GroupName("one")] == values[GroupName("everything")]
