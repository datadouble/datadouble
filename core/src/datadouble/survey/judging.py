# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's judge pass: what ``datadouble survey`` finds, one table at a time.

A survey that started from its pipeline's spec files (:mod:`datadouble.survey.adopt`)
holds every column, and keeps real values in each one no spec gives a rule.
Nothing has looked at those columns yet. Right after the session starts
serving, its judge pass does, in the background, for every table the survey
keeps that has such columns: it profiles the table as ``datadouble survey``
does, runs the PII detectors over the sample, and has the judge model read it.

Each table is a ``survey`` inquiry, asked and answered by ``session/survey``.
Its facts cite the inquiry, and where the evidence finds something keeping
real values doesn't protect, the pass proposes the rule ``datadouble survey``
would choose, resting on the facts, without accepting it. The column is then
unresolved until a person decides. Where it finds nothing, it writes the
facts and proposes nothing.

The pass is the session's own work, so a restarted session carries it on by
itself: a table whose ``survey`` inquiry was answered is done, and every
other kept table is judged again. Once every table is done, the pass does
nothing. A table that fails ends its inquiry as failed and the pass moves on;
the next start tries it again. When the judge model fails for several tables
in a row, the pass stops until the session starts again.
"""

import threading
import traceback
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import JsonValue

from datadouble.catalog import Table
from datadouble.classify import Judge, ModelEntry
from datadouble.engine import EngineError, Profile, Profiling, TableStats
from datadouble.names import ColumnName, SourceName, TableName
from datadouble.planner import SourceCatalog, merge
from datadouble.registry import Registry, RegistryError
from datadouble.survey import profiling
from datadouble.survey import source as sourcing
from datadouble.survey.adopt import table_keys
from datadouble.survey.first import Answering, Recorder
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.model import (
    Channel,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    Method,
)
from datadouble.survey.session import SURVEY_ACTOR, ClosedError, Refine
from datadouble.survey.state import State, SurveyError

if TYPE_CHECKING:
    from datadouble.spec import Spec

ASKED: Final = (
    "the survey started from the pipeline's spec files, which give some columns no rule; the"
    " session profiles the table and has the judge read it, as datadouble survey does"
)
"""Why the session asks each table's ``survey`` inquiry."""

_ERRORS = 20
"""How many errors the report lists, the latest."""
FAILED: Final = (
    "the survey of the table failed; the session's own output, inside the boundary, says why"
)
"""A table's error when its survey failed. Engines' and models' messages can quote a value."""
UNJUDGED: Final = "the judge model gave the table no verdicts; the next start tries it again"
"""A table's error when the judge read it and found nothing to say."""
HALTED: Final = (
    "the judge model failed for several tables in a row, so the pass stopped; it carries on"
    " when the session starts again"
)
"""The pass's error when the judge stopped."""
NO_CATALOG: Final = (
    "the pass couldn't read the source's catalog; it tries again when the session restarts"
)
"""The pass's error when it couldn't start."""
_KEEP = DispositionChoice(disposition=Disposition.KEEP)


@dataclass(frozen=True, slots=True)
class _Target:
    """A table the pass judges, and the columns in it that keep real values by default."""

    key: TableKey
    table: Table
    columns: frozenset[ColumnName]


def wanted(state: State) -> bool:
    """Whether a survey has a judge pass: whether it started from its spec files."""
    return bool(state.adopted)


def _done(state: State, key: TableKey) -> bool:
    record = state.subject(key)
    return record is not None and any(
        state.inquiries[seq].kind is InquiryKind.SURVEY
        and state.inquiries[seq].outcome is InquiryOutcome.ANSWERED
        for seq in record.inquiries
    )


def _defaults(state: State, key: TableKey, table: Table) -> frozenset[ColumnName]:
    """The columns of a kept table that keep real values, as the spec's silence says."""
    found: set[ColumnName] = set()
    for column in table.columns:
        current = state.decision(ColumnKey(key, column.name), Channel.HANDLING)
        if (
            current is not None
            and isinstance(current.choice, HandlingChoice)
            and current.choice.method is Method.KEEP_REAL
        ):
            found.add(column.name)
    return frozenset(found)


class JudgePass:
    """A refine session's judge pass; :meth:`start` runs it in the background.

    It reads the sources the session's inquiries read, and has the session's
    judge read the tables. ``entry`` is the judge's entry in the machine's
    model list, whose ``concurrency`` says how many tables the pass judges
    at once; without a judge, the pass profiles one table at a time and runs
    only the detectors. :meth:`report` says how far it has got.
    """

    def __init__(
        self,
        refine: Refine,
        source: sourcing.SpecSource,
        *,
        entry: ModelEntry | None,
        options: profiling.Options,
        log: Callable[[str], None] = lambda _: None,
    ) -> None:
        """A pass over ``refine``'s survey, on the sources of ``source``'s spec."""
        self.refine = refine
        self.spec: Spec = source.spec
        self.registry: Registry = source.registry
        self.model: tuple[Judge, ModelEntry] | None = (
            None if source.judge is None or entry is None else (source.judge, entry)
        )
        self.options = options
        self.log = log
        self._lock = threading.Lock()
        self._state = "starting"
        self._tables = 0
        self._judged = 0
        self._failed = 0
        self._columns = 0
        self._columns_judged = 0
        self._errors: list[str] = []
        self._skipped = 0
        self._halted = False
        self._stats: dict[SourceName, Mapping[TableName, TableStats]] = {}
        self._keys: dict[TableName, TableKey] = {}

    def start(self) -> threading.Thread:
        """Start the pass in the background; the thread it runs in, which ends with the pass."""
        thread = threading.Thread(target=self._plan, name="judge-pass", daemon=True)
        thread.start()
        return thread

    def report(self) -> JsonValue:
        """How far the pass has got: its state, tables and columns judged, and its errors.

        The state is ``starting``, ``running``, ``done`` once every table has
        been tried, or ``stopped`` when it stopped before that.
        """
        with self._lock:
            return {
                "state": self._state,
                "tables": self._tables,
                "judged": self._judged,
                "failed": self._failed,
                "columns": self._columns,
                "columns_judged": self._columns_judged,
                "model": None if self.model is None else self.model[1].name,
                "skipped": self._skipped,
                "errors": list(self._errors),
            }

    # Planning

    def _plan(self) -> None:
        found: tuple[SourceCatalog, ...] | None = None
        try:
            found = sourcing.sources(self.spec, self.registry)
        except (EngineError, RegistryError, SurveyError) as error:
            self.log(f"the judge pass couldn't read the catalog: {error}")
        finally:
            # Whatever stopped the read, the report says the pass stopped.
            if found is None:
                self._error(NO_CATALOG)
                self._finish(stopped=True)
        if found is not None:
            self._judge_all(found)

    def _judge_all(self, found: Sequence[SourceCatalog]) -> None:
        targets = self._targets(found)
        if not targets:
            self._finish(stopped=False)
            return
        json_text = self.registry.engine(self.spec.engine).capabilities().json_text
        profiler = profiling.TableProfiler(
            self.spec, found, self.options, json_text=json_text, model=self.model
        )
        width = min(1 if self.model is None else self.model[1].concurrency, len(targets))
        judge = (
            "with no judge model, so only the detectors run"
            if self.model is None
            else f"with {self.model[1].name}"
        )
        with self._lock:
            self._state = "running"
        self.log(f"the judge pass judges {len(targets)} tables, {width} at a time, {judge}")
        with ThreadPoolExecutor(max_workers=width, thread_name_prefix="judge-pass") as pool:
            running = {pool.submit(self._one, profiler, target): target for target in targets}
            for future in as_completed(running):
                error = future.exception()
                if error is not None:
                    # Only inside the boundary: an engine's or a model's message can quote a value.
                    trace = "".join(traceback.format_exception(error))
                    self.log(f"the judge pass failed on {running[future].key}:\n{trace}")
        self._finish(stopped=self._stopping())

    def _targets(self, found: Sequence[SourceCatalog]) -> list[_Target]:
        catalog = merge(found)
        with self.refine.reading() as state:
            self._keys, _ = table_keys(catalog, state.header.table_parts)
            targets: list[_Target] = []
            done = 0
            for table in catalog.tables:
                key = self._keys.get(table.name)
                current = None if key is None else state.decision(key, Channel.DISPOSITION)
                if key is None or current is None or current.choice != _KEEP:
                    continue
                if _done(state, key):
                    done += 1
                    with self._lock:
                        self._columns += len(table.columns)
                        self._columns_judged += len(table.columns)
                    continue
                columns = _defaults(state, key, table)
                if columns:
                    targets.append(_Target(key, table, columns))
        with self._lock:
            self._tables = done + len(targets)
            self._judged = done
            self._columns += sum(len(target.table.columns) for target in targets)
        return targets

    # Judging

    def _stopping(self) -> bool:
        with self._lock:
            halted = self._halted
        return halted or self.refine.closed or self.refine.stopped

    def _one(self, profiler: profiling.TableProfiler, target: _Target) -> None:
        """Judge one table, as one ``survey`` inquiry; a failure ends it and goes to the pool."""
        if self._stopping():
            return
        try:
            asked = self.refine.record(
                InquiryAsked(
                    actor=SURVEY_ACTOR,
                    subject=target.key,
                    inquiry=InquiryKind.SURVEY,
                    reasoning=ASKED,
                )
            ).seq
        except ClosedError:
            return
        ended = False
        try:
            profiled = profiler.judge(self._profile(profiler, target))
            self._note_skipped(profiler)
            if self.model is not None and not profiler.judging:
                # The judge stopped, perhaps while another table failed: this one waits too.
                self._end(asked, target, UNJUDGED)
                self._halt()
            elif profiled is None:
                self._end(asked, target, UNJUDGED)
            else:
                self._record(profiler, target, asked, profiled)
            ended = True
        except ClosedError:
            ended = True
        finally:
            if not ended:
                self._end(asked, target, FAILED)

    def _profile(
        self, profiler: profiling.TableProfiler, target: _Target
    ) -> profiling.TableProfile:
        """Read one table on a connection of its own, closed before the judge reads."""
        table = target.table
        ruled = [column.name for column in table.columns if column.name not in target.columns]
        name = profiler.source_of(table.name)
        engine = self.registry.engine(self.spec.engine)
        with engine.connect(self.spec.sources[name].connection) as session:
            if not isinstance(session, Profiling):
                message = f"{self.spec.engine} sources can't be profiled"
                raise profiling.ProfilingError(message)
            with session.profile(self.options.timeout) as reading:
                stats = self._stats_of(name, reading)
                return profiler.profile(reading, table, stats.get(table.name), ruled)

    def _stats_of(self, name: SourceName, reading: Profile) -> Mapping[TableName, TableStats]:
        """Every table's statistics on one source, read once for the whole pass."""
        with self._lock:
            found = self._stats.get(name)
        if found is None:
            try:
                found = {stats.table: stats for stats in reading.stats()}
            except EngineError:
                self.log(f"the judge pass couldn't read the statistics of source {name}")
                found = {}
            with self._lock:
                self._stats[name] = found
        return found

    def _record(
        self,
        profiler: profiling.TableProfiler,
        target: _Target,
        asked: int,
        profiled: profiling.TableProfile,
    ) -> None:
        gaps, suggestions = profiler.findings(profiled)
        model = None if self.model is None else self.model[1].model
        answering = Answering(asked, lambda table: self._keys[table.name])
        recorder = Recorder(self.refine, profiler.catalog, self.refine.owner.id, model, answering)
        with self.refine.batched():
            recorder.table(profiled, {}, only=target.columns)
            recorder.handling(gaps, suggestions)
            self.refine.record(
                InquiryEnded(
                    actor=SURVEY_ACTOR,
                    subject=target.key,
                    inquiry=asked,
                    outcome=InquiryOutcome.ANSWERED,
                    facts=tuple(recorder.written),
                    reasoning=(
                        f"the survey of the table answered with {recorder.facts} facts,"
                        f" {recorder.decisions} proposals and {recorder.questions} questions"
                    ),
                )
            )
        with self._lock:
            self._judged += 1
            self._columns_judged += len(target.table.columns)

    def _end(self, asked: int, target: _Target, error: str) -> None:
        """End a table's inquiry as failed, if it is still running, and count it."""
        with self._lock:
            self._failed += 1
        self._error(f"{target.key}: {error}")
        try:
            with self.refine.reading() as state:
                if state.inquiries[asked].outcome is not None:
                    return
                self.refine.record(
                    InquiryEnded(
                        actor=SURVEY_ACTOR,
                        subject=target.key,
                        inquiry=asked,
                        outcome=InquiryOutcome.FAILED,
                        error=error,
                        reasoning="the survey of the table failed",
                    )
                )
        except ClosedError:
            return

    def _note_skipped(self, profiler: profiling.TableProfiler) -> None:
        """Count the queries profiling skipped, and say why only inside the boundary."""
        skipped = profiler.skipped
        with self._lock:
            new = skipped[self._skipped :]
            self._skipped = len(skipped)
        for note in new:
            self.log(f"the judge pass: {note}")

    def _halt(self) -> None:
        with self._lock:
            self._halted = True
        self._error(HALTED)

    def _error(self, message: str) -> None:
        """Note an error in the report, once: several workers may find the judge stopped."""
        with self._lock:
            self._errors = list(dict.fromkeys([*self._errors, message]))[-_ERRORS:]

    def _finish(self, *, stopped: bool) -> None:
        with self._lock:
            self._state = "stopped" if stopped else "done"
            judged, tables, failed = self._judged, self._tables, self._failed
        self.log(
            f"the judge pass {'stopped' if stopped else 'is done'}: {judged} of {tables} tables"
            f" judged, {failed} failed"
        )
