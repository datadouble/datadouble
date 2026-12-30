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

Each inquiry names the columns it judges. The pass is the session's own
work, so a restarted session carries it on by itself: a column an answered
``survey`` inquiry judged is done, and every other column of a kept table
that keeps real values, or has no handling at all, is judged. Once every
such column is done, the pass does nothing. A table that fails ends its
inquiry as failed and the pass moves on; the next start tries it again.

The survey can change under a finished pass. A person keeps a table a
removed pattern had excluded, or a column's handling goes back to keeping
real values. So once the pass is done, every event written makes it look
again, and it judges the columns that now need it, and only those. It
reads the sources' catalogs once, as a session's sources don't change while
it runs; a restart reads them again, and the hooks with them, so a column a
changed hook no longer rewrites is judged then.

A pass can run all night, so a judge model that goes away for a while
doesn't end it. A table whose call fails goes to the back of the line and
is tried again, up to three times. When calls for several tables in a row
fail, the model is taken to be down: the pass waits, longer each time up to
ten minutes, and carries on once a call succeeds, without counting the wait
against any table.

Before it judges anything, the first run records a ``reference`` fact for
each foreign key the catalog declares and the survey doesn't hold yet, so
the web view can draw them. It guesses no undeclared ones: that takes a
query per candidate column, which ``datadouble survey`` or a ``references``
inquiry runs.

The pass spends the budget of ``session/survey``, which the owner can set
like any actor's (:mod:`datadouble.survey.budgets`): each table's inquiry,
the rows it samples and the judge calls it makes. When the budget is used
up, the pass waits until it frees up, or until the owner raises it, and
carries on.
"""

import threading
import time
import traceback
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import JsonValue

from datadouble import progress
from datadouble.catalog import Catalog, Table
from datadouble.classify import Judge, ModelEntry
from datadouble.engine import EngineError, Profile, Profiling, TableStats
from datadouble.names import ColumnName, SourceName, TableName
from datadouble.planner import SourceCatalog, merge
from datadouble.registry import Registry, RegistryError
from datadouble.survey import profiling
from datadouble.survey import source as sourcing
from datadouble.survey.adopt import declared_references, table_keys
from datadouble.survey.budgets import MeteredProfile, Spend, charging, metered_judge
from datadouble.survey.first import Answering, Recorder
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.model import (
    Channel,
    Disposition,
    DispositionChoice,
    FactObserved,
    HandlingChoice,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    Method,
    ReferenceFact,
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

DECLARED: Final = "the source's catalog declares this foreign key"
"""Why the pass records a declared reference."""

_ERRORS = 20
"""How many errors the report lists, the latest."""
FAILED: Final = (
    "the survey of the table failed; the session's own output, inside the boundary, says why"
)
"""A table's error when its survey failed. Engines' and models' messages can quote a value."""
UNJUDGED: Final = "the judge model gave the table no verdicts; the next start tries it again"
"""A table's error when the judge read it and found nothing to say."""
JUDGE_FAILED: Final = (
    "the judge model's calls for the table failed three times; the next start tries it again"
)
"""A table's error when its own calls kept failing while the model answered others."""
NO_CATALOG: Final = (
    "the pass couldn't read the source's catalog; it tries again when the session restarts"
)
"""The pass's error when it couldn't read what to judge."""
BROKEN: Final = (
    "the pass failed before it judged anything; the session's own output, inside the"
    " boundary, says why, and the pass tries again when the session restarts"
)
"""The pass's error when something unexpected ended it."""
WAITING: Final = "waiting for the judge"
"""The pass's state while it waits for the judge model to come back."""
OVER_BUDGET: Final = "waiting for its budget"
"""The pass's state while ``session/survey``'s budget is used up."""
BACKOFF: Final = (60.0, 120.0, 240.0, 480.0, 600.0)
"""Seconds the pass waits for a judge model that seems down, the first time, the second..."""
_TRIES = 3
"""Calls a table gets while the model answers other tables."""
_DOWN = 3
"""Tables whose calls fail in a row, with none succeeding, before the model counts as down."""
_POLL = 1.0
"""Seconds between checks that the session is still running, while the pass waits."""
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


def _judged(state: State, key: TableKey, table: Table) -> frozenset[ColumnName]:
    """The columns of a table that an answered ``survey`` inquiry judged.

    An inquiry that names no columns judged the whole table.
    """
    record = state.subject(key)
    found: set[ColumnName] = set()
    for seq in () if record is None else record.inquiries:
        inquiry = state.inquiries[seq]
        if inquiry.kind is InquiryKind.SURVEY and inquiry.outcome is InquiryOutcome.ANSWERED:
            named = inquiry.asked.columns
            found.update(
                (ref.column for ref in named) if named else (c.name for c in table.columns)
            )
    return frozenset(found)


def _defaults(
    state: State, key: TableKey, table: Table, rewritten: Collection[ColumnKey]
) -> frozenset[ColumnName]:
    """The columns of a kept table that keep real values, or have no handling yet.

    A column keeps real values when the spec says nothing of it, and keeps the
    start of them when the spec only shortens it. A column a
    hook declares it rewrites is handled by the hook, so it isn't one.
    """
    found: set[ColumnName] = set()
    for column in table.columns:
        subject = ColumnKey(key, column.name)
        current = state.decision(subject, Channel.HANDLING)
        if subject not in rewritten and (
            current is None
            or (
                isinstance(current.choice, HandlingChoice)
                and current.choice.method in {Method.KEEP_REAL, Method.SHORTEN}
            )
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
        self.backoff: tuple[float, ...] = BACKOFF
        """Seconds to wait for a judge model that seems down, the first time, the second..."""
        self._failing: set[TableKey] = set()
        """Tables whose last call failed since a call last succeeded."""
        self._outages = 0
        self._until = 0.0
        """When the pass may call the judge again, on the monotonic clock."""
        self._tries: dict[TableKey, int] = {}
        self._asked: dict[TableKey, int] = {}
        """Each table's running inquiry, kept while it waits for another turn."""
        self._stats_lock = threading.Lock()
        self._stats: dict[SourceName, Mapping[TableName, TableStats]] = {}
        self._keys: dict[TableName, TableKey] = {}
        self._charge = charging(refine.ledger, SURVEY_ACTOR.id)
        self._over_budget = False
        self._tried: dict[TableKey, frozenset[ColumnName]] = {}
        """The columns of each table this process has judged, or tried to."""
        self._found: Sequence[SourceCatalog] | None = None
        """The sources' catalogs, read once by the first run."""
        self._profiler: profiling.TableProfiler | None = None
        self._again = False
        """Whether an event came since the pass last looked for columns to judge."""
        self._looking = False
        """Whether a run is under way, which looks again before it ends."""

    def start(self) -> threading.Thread:
        """Start the pass in the background; the thread it runs in, which ends with the pass.

        Once it is done, every event the session writes starts another run
        in a thread of its own, which judges the columns that need it now.
        """
        with self._lock:
            self._looking = True
        thread = threading.Thread(target=self._main, name="judge-pass", daemon=True)
        thread.start()
        return thread

    def _woken(self) -> None:
        """Look again, in a new run, or in the one under way once it is done."""
        if self._stopping():
            return
        with self._lock:
            self._again = True
            if self._looking:
                return
            self._looking = True
        threading.Thread(target=self._main, name="judge-pass", daemon=True).start()

    def report(self) -> JsonValue:
        """How far the pass has got: its state, tables and columns judged, and its errors.

        The state is ``starting``; ``running``, or ``waiting for the judge``
        while the judge model seems down, or ``waiting for its budget`` while
        ``session/survey``'s budget is used up; ``done`` once every table has been
        tried; ``stopped`` when the session stopped first; or ``failed`` when
        the pass couldn't go on, which the next start tries again.
        """
        with self._lock:
            state = self._state
            if state == "running" and self._over_budget:
                state = OVER_BUDGET
            elif state == "running" and time.monotonic() < self._until:
                state = WAITING
            return {
                "state": state,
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

    def _main(self) -> None:
        first = subscribe = self._found is None
        while True:
            # The pool holds whatever the pass raises, so an unexpected failure ends it here.
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="judge-pass") as one:
                error = one.submit(self._plan, first=first).exception()
            if error is not None:
                trace = "".join(traceback.format_exception(error))
                self.log(f"the judge pass failed:\n{trace}")
                self._error(BROKEN)
                self._finish("failed")
            with self._lock:
                again = self._again and self._state == "done"
                self._again = False
                self._looking = again
            if not again:
                break
            first = False
        if subscribe and self._state == "done":
            self.refine.subscribe(self._woken)

    def _plan(self, *, first: bool) -> None:
        found = self._found
        if found is None:
            try:
                found = self._found = sourcing.sources(self.spec, self.registry)
            except (EngineError, RegistryError, SurveyError) as error:
                self.log(f"the judge pass couldn't read the catalog: {error}")
                self._error(NO_CATALOG)
                self._finish("failed")
                return
        targets = self._targets(found, first=first)
        if first:
            self._record_declared(merge(found))
        if not targets:
            if first:
                self._finish("done")
            return
        profiler = self._profiler_for(found)
        # A slot of the model is left for the verdicts and examples people ask for.
        concurrency = 1 if self.model is None else self.model[1].concurrency
        width = min(max(concurrency - 1, 1), len(targets))
        judge = (
            "with no judge model, so only the detectors run"
            if self.model is None
            else f"with {self.model[1].name}"
        )
        with self._lock:
            self._state = "running"
        more = "" if first else " more"
        self.log(f"the judge pass judges {len(targets)}{more} tables, {width} at a time, {judge}")
        with ThreadPoolExecutor(max_workers=width, thread_name_prefix="judge-pass") as pool:
            running: dict[Future[bool], _Target] = {
                pool.submit(self._one, profiler, target): target for target in targets
            }
            while running:
                finished, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    target = running.pop(future)
                    failure = future.exception()
                    if failure is not None:
                        # Only inside the boundary: an engine's or a model's message can quote
                        # a value.
                        trace = "".join(traceback.format_exception(failure))
                        self.log(f"the judge pass failed on {target.key}:\n{trace}")
                    elif future.result():
                        # The table waits for another turn, at the back of the line.
                        running[pool.submit(self._one, profiler, target)] = target
        self._finish("stopped" if self._stopping() else "done")

    def _record_declared(self, catalog: Catalog) -> None:
        """Record the declared foreign keys the survey doesn't hold, all of them at once."""
        with self.refine.reading() as state:
            held = {
                (state.resolve(record.subject), state.resolve(record.fact.parent))
                for record in state.facts.values()
                if record.contradicted is None
                and isinstance(record.fact, ReferenceFact)
                and record.fact.declared
            }
            missing = [
                (subject, fact)
                for subject, fact in declared_references(catalog, self._keys)
                if (state.resolve(subject), state.resolve(fact.parent)) not in held
            ]
        if not missing or self._stopping():
            return
        try:
            with self.refine.batched():
                for subject, fact in missing:
                    self.refine.record(
                        FactObserved(
                            actor=SURVEY_ACTOR, subject=subject, fact=fact, reasoning=DECLARED
                        )
                    )
        except ClosedError:
            return
        self.log(f"recorded {len(missing)} foreign keys the source declares")

    def _profiler_for(self, found: Sequence[SourceCatalog]) -> profiling.TableProfiler:
        """The profiler every run uses, made by the first that judges a table."""
        if self._profiler is None:
            json_text = self.registry.engine(self.spec.engine).capabilities().json_text
            model = (
                None
                if self.model is None
                else (metered_judge(self.model[0], self._charge), self.model[1])
            )
            self._profiler = profiling.TableProfiler(
                self.spec, found, self.options, json_text=json_text, model=model
            )
        return self._profiler

    def _targets(self, found: Sequence[SourceCatalog], *, first: bool) -> list[_Target]:
        """The kept tables with columns to judge, each with only those columns.

        The first run counts the tables already judged as done; a later one
        counts only what it adds.
        """
        catalog = merge(found)
        rewritten = self.refine.rewritten()
        with self.refine.reading() as state:
            self._keys, _ = table_keys(catalog, state.header.table_parts)
            targets: list[_Target] = []
            done = 0
            for table in catalog.tables:
                key = self._keys.get(table.name)
                current = None if key is None else state.decision(key, Channel.DISPOSITION)
                if key is None or current is None or current.choice != _KEEP:
                    continue
                # A table pattern's exclude or structure_only takes it out all the same.
                if state.covering(key, case_sensitive=self.refine.case_sensitive) is not None:
                    continue
                judged = _judged(state, key, table) | self._tried.get(key, frozenset())
                columns = _defaults(state, key, table, rewritten) - judged
                if columns:
                    targets.append(_Target(key, table, columns))
                    self._tried[key] = judged | columns
                elif first and judged:
                    done += 1
                    with self._lock:
                        self._columns += len(table.columns)
                        self._columns_judged += len(table.columns)
        with self._lock:
            self._tables += done + len(targets)
            self._judged += done
            self._columns += sum(len(target.table.columns) for target in targets)
        return targets

    # Judging

    def _stopping(self) -> bool:
        return self.refine.closed or self.refine.stopped

    def _one(self, profiler: profiling.TableProfiler, target: _Target) -> bool:
        """Take one turn at a table, as its ``survey`` inquiry; True when it needs another.

        A failure ends the inquiry as failed and goes on to the pool.
        """
        if self._stopping():
            return False
        try:
            self._wait_for_budget()
        except ClosedError:
            return False
        asked = self._asked.get(target.key)
        if asked is None and not self._still_kept(target):
            return False
        if asked is None:
            self._charge(Spend.INQUIRIES, 1)
            try:
                asked = self.refine.record(
                    InquiryAsked(
                        actor=SURVEY_ACTOR,
                        subject=target.key,
                        inquiry=InquiryKind.SURVEY,
                        columns=tuple(
                            ColumnKey(target.key, column) for column in sorted(target.columns)
                        ),
                        reasoning=ASKED,
                    )
                ).seq
            except ClosedError:
                return False
            self._asked[target.key] = asked
        ended = False
        again = False
        try:
            again = self._turn(profiler, target, asked)
            ended = True
        except ClosedError:
            ended = True
        finally:
            if not ended:
                self._end(asked, target, FAILED)
        return again

    def _still_kept(self, target: _Target) -> bool:
        """Whether a table is still kept as its turn comes; if not, it drops out of the count.

        A pattern added while the pass runs can take out a table it planned
        to judge, and the pass spends nothing on it.
        """
        with self.refine.reading() as state:
            current = state.decision(target.key, Channel.DISPOSITION)
            covered = state.covering(target.key, case_sensitive=self.refine.case_sensitive)
        if current is not None and current.choice == _KEEP and covered is None:
            return True
        with self._lock:
            self._tables -= 1
            self._columns -= len(target.table.columns)
        return False

    def _turn(self, profiler: profiling.TableProfiler, target: _Target, asked: int) -> bool:
        self._wait_for_judge()
        profiled = self._profile(profiler, target)
        try:
            judged = profiler.judge(profiled)
        except profiling.JudgeCallError:
            self._note_skipped(profiler)
            return self._call_failed(asked, target)
        self._note_skipped(profiler)
        self._call_worked()
        if judged is None:
            self._end(asked, target, UNJUDGED)
        else:
            self._record(profiler, target, asked, judged)
        return False

    def _wait_for_budget(self) -> None:
        """Wait while the pass's budget is used up; raise ClosedError if the session stops."""
        said = False
        while True:
            over = self.refine.ledger.over(SURVEY_ACTOR.id, self.refine.budget_of(SURVEY_ACTOR.id))
            with self._lock:
                self._over_budget = over is not None
            if over is None:
                return
            if self._stopping():
                raise ClosedError
            if not said:
                self.log(f"the judge pass waits for its budget: {over}")
                said = True
            time.sleep(_POLL)

    def _wait_for_judge(self) -> None:
        """Wait while the judge model seems down; raise ClosedError if the session stops."""
        while True:
            with self._lock:
                remaining = self._until - time.monotonic()
            if remaining <= 0:
                return
            if self._stopping():
                raise ClosedError
            time.sleep(min(remaining, _POLL))

    def _call_failed(self, asked: int, target: _Target) -> bool:
        """Count a table's failed call; True when it gets another turn."""
        with self._lock:
            self._failing.add(target.key)
            down = len(self._failing) >= _DOWN
            delay = self.backoff[min(self._outages, len(self.backoff) - 1)]
            if down:
                self._outages += 1
                self._until = time.monotonic() + delay
                tries = 0
            else:
                tries = self._tries[target.key] = self._tries.get(target.key, 0) + 1
            failing = len(self._failing)
        if down:
            self.log(
                f"the judge model failed for {failing} tables in a row; the judge pass waits"
                f" {progress.duration(delay)} for it"
            )
            return True
        if tries < _TRIES:
            return True
        self._end(asked, target, JUDGE_FAILED)
        return False

    def _call_worked(self) -> None:
        with self._lock:
            self._failing.clear()
            self._outages = 0
            self._until = 0.0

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
                metered = MeteredProfile(reading, self._charge)
                return profiler.profile(metered, table, stats.get(table.name), ruled)

    def _stats_of(self, name: SourceName, reading: Profile) -> Mapping[TableName, TableStats]:
        """Every table's statistics on one source, read once for the whole pass."""
        with self._stats_lock:
            found = self._stats.get(name)
            if found is None:
                try:
                    found = {stats.table: stats for stats in reading.stats()}
                except EngineError:
                    self.log(f"the judge pass couldn't read the statistics of source {name}")
                    found = {}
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
        recorder.set_types = self.registry.engine(self.spec.engine).capabilities().set_types
        with self.refine.batched():
            recorder.table(profiled, {}, only=target.columns)
            recorder.long_text(profiled, only=target.columns)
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

    def _error(self, message: str) -> None:
        """Note an error in the report, once, keeping the latest."""
        with self._lock:
            self._errors = list(dict.fromkeys([*self._errors, message]))[-_ERRORS:]

    def _finish(self, state: str) -> None:
        with self._lock:
            self._state = state
            judged, tables, failed = self._judged, self._tables, self._failed
        said = {"done": "is done", "stopped": "stopped", "failed": "failed"}[state]
        self.log(f"the judge pass {said}: {judged} of {tables} tables judged, {failed} failed")
