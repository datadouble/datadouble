# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's judge pass over the columns the spec it started from gives no rule."""

import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict

import pytest
from pydantic import TypeAdapter
from test_judge import ANSWERS, FakeJudge
from test_survey_profiling import ProfilingEngine, ScriptedProfile, crm, script
from test_survey_serve import get, items, served, text

from datadouble.catalog import Table
from datadouble.classify import Brief, ClassifyError, Judgement, ModelEntry, Row
from datadouble.engine import EngineError, Profile, TableStats
from datadouble.names import ColumnName, SpecName
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.spec import ImageFormat, Spec, load_spec
from datadouble.survey import judging, patterns, profiling
from datadouble.survey import source as sourcing
from datadouble.survey.first import Recorder
from datadouble.survey.keys import ColumnKey, PatternKey, TableKey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    EventEvidence,
    FactObserved,
    HandlingChoice,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    Method,
    ReferenceFact,
    ShapeFact,
    StructureFact,
    VerdictFact,
)
from datadouble.survey.profiling import Gap, Suggestions
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import (
    SURVEY_ACTOR,
    AddPattern,
    Caller,
    Choose,
    ClosedError,
    Options,
    Refine,
    RemovePattern,
)
from datadouble.survey.state import RefusedError
from fake_engine import FakeEngine
from fakes import FakeSource

QA = """\
name: crm-qa
sources:
  app:
    engine: fake
exclude:
  tables:
    - crm.audit_log
structure_only:
  - crm.sessions
anonymize:
  crm.contacts:
    email:
      faker: email
"""

ENTRY = ModelEntry(name="llm", kind="judge", model="example/llm", concurrency=3)
CONTACTS = TableKey(("crm", "contacts"))


def contacts(column: str) -> ColumnKey:
    return ColumnKey(CONTACTS, ColumnName(column))


@dataclass
class Setup:
    """A survey started from crm-qa.yml, and what its judge pass reads."""

    refine: Refine
    spec: Spec
    registry: Registry
    engine: FakeEngine
    notes: list[str]

    def judge_pass(
        self, judge: FakeJudge | None, entry: ModelEntry | None = ENTRY
    ) -> judging.JudgePass:
        source = sourcing.SpecSource(self.spec, self.registry, 9, judge, "example/llm")
        options = profiling.Options(work=self.refine.directory, windows=(), models=())
        found = judging.JudgePass(
            self.refine, source, entry=entry, options=options, log=self.notes.append
        )
        found.backoff = (0.01, 0.02)
        found.quiet = judging.Quiet(0)
        self.refine.background = found
        return found


def engine_of() -> ProfilingEngine:
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    return ProfilingEngine(
        catalog=crm(), source=FakeSource(rows={}), script=script(), capabilities_=capabilities
    )


def start(state: Path, specs: Path, engine: FakeEngine) -> Setup:
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    spec = load_spec(specs / "crm-qa.yml")
    notes: list[str] = []
    options = Options(
        owner="ana",
        pipeline=SpecName("crm"),
        table_parts=2,
        specs=specs,
        catalog=lambda: sourcing.read_catalog(spec, registry),
    )
    refine = Refine.start(state, options, None, notes.append)
    return Setup(refine, spec, registry, engine, notes)


@pytest.fixture
def specs(tmp_path: Path) -> Path:
    directory = tmp_path / "specs"
    directory.mkdir()
    (directory / "crm-qa.yml").write_text(QA, encoding="utf-8")
    return directory


@pytest.fixture
def setup(tmp_path: Path, specs: Path) -> Iterator[Setup]:
    found = start(tmp_path / "state", specs, engine_of())
    try:
        yield found
    finally:
        found.refine.stop()


class Report(TypedDict):
    state: str
    tables: int
    judged: int
    failed: int
    columns: int
    columns_judged: int
    references: int
    references_found: int
    model: str | None
    skipped: int
    errors: list[str]


REPORT = TypeAdapter(Report)


def run(judge_pass: judging.JudgePass) -> Report:
    judge_pass.start().join(timeout=60)
    return REPORT.validate_python(judge_pass.report())


def ended(refine: Refine) -> dict[str, InquiryOutcome]:
    return {
        str(record.subject): outcome
        for record in refine.state.inquiries.values()
        if record.kind is InquiryKind.SURVEY and (outcome := record.outcome) is not None
    }


def test_a_new_survey_has_a_judge_pass(setup: Setup) -> None:
    assert judging.wanted(setup.refine.state, case_sensitive=True)


def test_the_pass_judges_each_kept_table_and_proposes_on_top(setup: Setup) -> None:
    judge = FakeJudge(answers=ANSWERS)
    judge_pass = setup.judge_pass(judge)
    assert judge_pass.report() == {
        "state": "starting",
        "tables": 0,
        "judged": 0,
        "failed": 0,
        "columns": 0,
        "columns_judged": 0,
        "references": 0,
        "references_found": 0,
        "model": "llm",
        "skipped": 0,
        "errors": [],
    }
    report = run(judge_pass)
    state = setup.refine.state
    outcomes = ended(setup.refine)
    assert report["state"] == "done"
    assert report["judged"] == report["tables"] == len(outcomes)
    assert report["columns_judged"] == report["columns"]
    assert set(outcomes.values()) == {InquiryOutcome.ANSWERED}
    # Neither the excluded table nor the one copied without rows is judged.
    assert "crm.contacts" in outcomes
    assert "crm.audit_log" not in outcomes
    assert "crm.sessions" not in outcomes
    # The judge reads the whole table, as datadouble survey's does, for context.
    (brief,) = [b for b in judge.briefs if b.table == "crm.contacts"]
    assert "email" in {column.name for column in brief.columns}
    # Facts cite the inquiry; a column the spec gives a rule gets no new facts.
    inquiry = next(
        e
        for e in setup.refine.survey.events
        if isinstance(e, InquiryAsked) and e.subject == CONTACTS
    )
    cited = [
        e
        for e in setup.refine.survey.events
        if isinstance(e, FactObserved) and EventEvidence(event=inquiry.seq) in e.evidence
    ]
    assert cited
    assert all(e.actor == SURVEY_ACTOR for e in cited)
    assert not any(e.subject == contacts("email") for e in cited)
    assert not any(isinstance(e.fact, StructureFact) for e in cited)
    verdicts = [e for e in cited if isinstance(e.fact, VerdictFact)]
    assert any(e.subject == contacts("first_name") for e in verdicts)
    (end,) = [
        e
        for e in setup.refine.survey.events
        if isinstance(e, InquiryEnded) and e.inquiry == inquiry.seq
    ]
    assert set(end.facts) == {e.seq for e in cited}
    # A proposal sits on top of the adopted default, resting on the facts.
    name_decision = [
        record
        for record in state.decisions.values()
        if record.subject == contacts("first_name") and record.status is DecisionStatus.PROPOSED
    ]
    (proposed,) = name_decision
    assert proposed.proposed_by == SURVEY_ACTOR
    assert isinstance(proposed.choice, HandlingChoice)
    assert proposed.choice.method is not Method.KEEP_REAL
    assert proposed.rests_on
    current = state.decision(contacts("first_name"), Channel.HANDLING)
    assert current is not None
    assert current.choice == HandlingChoice(method=Method.KEEP_REAL)
    assert any(note.startswith("the judge pass judges ") for note in setup.notes)
    assert any(note.startswith("the judge pass is done: ") for note in setup.notes)


def test_tables_already_judged_are_skipped_and_a_finished_pass_does_nothing(
    tmp_path: Path, specs: Path
) -> None:
    state = tmp_path / "state"
    first = start(state, specs, engine_of())
    report = run(first.judge_pass(FakeJudge(answers=ANSWERS)))
    first.refine.stop()
    again = start(state, specs, engine_of())
    try:
        seq = again.refine.state.seq
        judge = FakeJudge(answers=ANSWERS)
        second = run(again.judge_pass(judge))
        assert judge.calls == []
        assert second["state"] == "done"
        assert (second["tables"], second["judged"]) == (report["tables"], report["tables"])
        assert second["columns_judged"] == second["columns"]
        assert again.refine.state.seq == seq
    finally:
        again.refine.stop()


def references(refine: Refine) -> list[tuple[str, str, bool]]:
    return [
        (str(e.subject), str(e.fact.parent), e.fact.declared)
        for e in refine.survey.events
        if isinstance(e, FactObserved) and isinstance(e.fact, ReferenceFact)
    ]


def test_the_pass_records_the_foreign_keys_the_source_declares(setup: Setup) -> None:
    assert references(setup.refine) == []
    run(setup.judge_pass(None))
    assert ("crm.activities.id", "crm.contacts.id", True) in references(setup.refine)
    assert any("foreign keys the source declares" in note for note in setup.notes)


def test_a_survey_judged_before_it_recorded_foreign_keys_gets_them_once(
    tmp_path: Path, specs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nothing(*_: object) -> None:
        pass

    state = tmp_path / "state"
    with monkeypatch.context() as older:
        older.setattr(judging.JudgePass, "_record_declared", nothing)
        first = start(state, specs, engine_of())
        run(first.judge_pass(None))
        assert not any(declared for _, _, declared in references(first.refine))
        first.refine.stop()
    found: list[list[tuple[str, str, bool]]] = []
    for _ in range(2):
        again = start(state, specs, engine_of())
        try:
            run(again.judge_pass(None))
            found.append(references(again.refine))
        finally:
            again.refine.stop()
    assert found[0]
    assert found[1] == found[0]


def test_a_session_that_closes_first_records_no_foreign_keys(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closing(*_: object, **__: object) -> None:
        raise ClosedError

    monkeypatch.setattr(setup.refine, "record", closing)
    run(setup.judge_pass(None))
    assert references(setup.refine) == []


def test_a_failed_table_is_tried_again_on_the_next_start(tmp_path: Path, specs: Path) -> None:
    state = tmp_path / "state"
    first = start(state, specs, engine_of())
    report = run(
        first.judge_pass(FakeJudge(answers=ANSWERS, unreadable=frozenset({"crm.contacts"})))
    )
    assert report["state"] == "done"
    assert report["failed"] == 1
    assert report["errors"] == [
        "crm.contacts: the judge model gave the table no verdicts; the next start tries it again"
    ]
    assert ended(first.refine)["crm.contacts"] is InquiryOutcome.FAILED
    first.refine.stop()
    again = start(state, specs, engine_of())
    try:
        judge = FakeJudge(answers=ANSWERS)
        second = run(again.judge_pass(judge))
        assert [table for table, _, _ in judge.calls] == ["crm.contacts"]
        assert (second["failed"], second["judged"]) == (0, second["tables"])
    finally:
        again.refine.stop()


def test_a_crash_in_one_table_does_not_stop_the_pass(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = profiling.TableProfiler.profile

    def crashing(
        self: profiling.TableProfiler,
        reading: Profile,
        table: Table,
        stats: TableStats | None,
        ruled: Iterable[ColumnName],
    ) -> profiling.TableProfile:
        if str(table.name) == "crm.accounts":
            message = "a bug, quoting pat@example.com"
            raise RuntimeError(message)
        return real(self, reading, table, stats, ruled)

    monkeypatch.setattr(profiling.TableProfiler, "profile", crashing)
    report = run(setup.judge_pass(FakeJudge(answers=ANSWERS)))
    assert report["state"] == "done"
    assert report["failed"] == 1
    assert report["judged"] == report["tables"] - 1
    # The error says nothing of what the engine or code said; the output inside the boundary does.
    (error,) = report["errors"]
    assert "pat@example.com" not in error
    assert error.startswith("crm.accounts: the survey of the table failed")
    assert any("pat@example.com" in note for note in setup.notes)
    end = [
        e
        for e in setup.refine.survey.events
        if isinstance(e, InquiryEnded) and e.outcome is InquiryOutcome.FAILED
    ]
    assert [e.error for e in end] == [
        "the survey of the table failed; the session's own output, inside the boundary, says why"
    ]


@dataclass
class Outage(FakeJudge):
    """A judge whose first calls fail, as a model server that goes away for a while does."""

    failures: int = 0

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        with self.lock:
            down = self.failures > 0
            self.failures -= 1
        if down:
            message = "the model went away"
            raise ClassifyError(message)
        return super().judge(brief, rows, more)


def test_the_pass_waits_out_a_judge_outage_and_carries_on(setup: Setup) -> None:
    judge = Outage(answers=ANSWERS, failures=12)
    report = run(setup.judge_pass(judge, ModelEntry(name="llm", kind="judge", model="m")))
    # Every table is judged once the model is back; none was thrown away while it was down.
    assert report["state"] == "done"
    assert report["failed"] == 0
    assert report["judged"] == report["tables"]
    assert set(ended(setup.refine).values()) == {InquiryOutcome.ANSWERED}
    waits = [note for note in setup.notes if "the judge pass waits" in note]
    assert waits
    assert waits[0].startswith("the judge model failed for 3 tables in a row")


def test_a_table_whose_own_calls_fail_ends_after_three_tries(setup: Setup) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_on=frozenset({"crm.contacts"}))
    report = run(setup.judge_pass(judge, ModelEntry(name="llm", kind="judge", model="m")))
    assert report["state"] == "done"
    assert report["failed"] == 1
    assert report["errors"] == [f"crm.contacts: {judging.JUDGE_FAILED}"]
    assert judge.failed == ["crm.contacts"] * 3
    assert report["judged"] == report["tables"] - 1
    # The inquiry it began on its first turn is the one that ends.
    contacts_inquiries = [
        r
        for r in setup.refine.state.inquiries.values()
        if r.subject == CONTACTS and r.kind is InquiryKind.SURVEY
    ]
    assert [r.outcome for r in contacts_inquiries] == [InquiryOutcome.FAILED]


def test_a_pass_waiting_for_the_judge_says_so_and_stops_with_the_session(setup: Setup) -> None:
    judge = Outage(answers=ANSWERS, failures=1_000_000)
    judge_pass = setup.judge_pass(judge, ModelEntry(name="llm", kind="judge", model="m"))
    judge_pass.backoff = (30.0,)
    thread = judge_pass.start()
    deadline = time.monotonic() + 30
    while REPORT.validate_python(judge_pass.report())["state"] != judging.WAITING:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    setup.refine.stop()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert REPORT.validate_python(judge_pass.report())["state"] == "stopped"


def test_a_turn_waiting_for_the_judge_ends_when_the_session_stops(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test above may stop the session before any turn waits. This one stops it during a wait.
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        setup.refine.stop()

    monkeypatch.setattr(judging, "time", SimpleNamespace(monotonic=time.monotonic, sleep=sleep))
    judge = Outage(answers=ANSWERS, failures=1_000_000)
    judge_pass = setup.judge_pass(judge, ModelEntry(name="llm", kind="judge", model="m"))
    judge_pass.backoff = (30.0,)
    assert run(judge_pass)["state"] == "stopped"
    assert waited


def test_without_a_judge_the_detectors_still_run(setup: Setup) -> None:
    report = run(setup.judge_pass(None, None))
    assert report["state"] == "done"
    assert report["model"] is None
    assert report["judged"] == report["tables"]
    assert any("with no judge model, so only the detectors run" in n for n in setup.notes)
    shapes = [
        e
        for e in setup.refine.survey.events
        if isinstance(e, FactObserved) and isinstance(e.fact, ShapeFact)
    ]
    assert shapes
    assert not any(
        isinstance(e, FactObserved) and isinstance(e.fact, VerdictFact)
        for e in setup.refine.survey.events
    )


def test_a_catalog_that_cant_be_read_stops_the_pass(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_: object) -> object:
        message = "no route"
        raise EngineError(message)

    monkeypatch.setattr(sourcing, "sources", unreadable)
    report = run(setup.judge_pass(None, None))
    assert report["state"] == "failed"
    assert report["errors"] == [judging.NO_CATALOG]


def test_a_pass_that_breaks_before_judging_says_it_failed(
    tmp_path: Path, specs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> list[object]:
        message = "a bug"
        raise RuntimeError(message)

    setup = start(tmp_path / "state", specs, engine_of())
    try:
        with monkeypatch.context() as patched:
            patched.setattr(judging.JudgePass, "_targets", broken)
            report = run(setup.judge_pass(None, None))
        assert report["state"] == "failed"
        assert report["errors"] == [judging.BROKEN]
        assert any("RuntimeError: a bug" in note for note in setup.notes)
    finally:
        setup.refine.stop()
    # The next start tries again, and gets through.
    again = start(tmp_path / "state", specs, engine_of())
    try:
        assert run(again.judge_pass(None, None))["state"] == "done"
    finally:
        again.refine.stop()


def test_a_closed_session_stops_the_pass(setup: Setup) -> None:
    judge_pass = setup.judge_pass(FakeJudge(answers=ANSWERS))
    setup.refine.stop()
    report = run(judge_pass)
    assert report["state"] == "stopped"
    assert report["judged"] == 0


def test_statistics_that_cant_be_read_leave_the_tables_unestimated(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: object) -> tuple[()]:
        message = "no statistics"
        raise EngineError(message)

    monkeypatch.setattr(ScriptedProfile, "stats", broken)
    report = run(setup.judge_pass(None, None))
    assert report["state"] == "done"
    assert report["judged"] == report["tables"]
    assert "the judge pass couldn't read the statistics of source app" in setup.notes


def test_several_tables_are_judged_at_once_leaving_a_slot_for_people(setup: Setup) -> None:
    judge = FakeJudge(answers=ANSWERS, delay=0.2)
    report = run(setup.judge_pass(judge))
    assert report["state"] == "done"
    # The model takes three calls at once; the pass makes two, leaving one for inquiries.
    assert judge.peak == ENTRY.concurrency - 1


def test_a_survey_with_no_tables_has_no_pass(tmp_path: Path) -> None:
    plain = Options(owner="ana", pipeline=SpecName("crm"), table_parts=2)
    refine = Refine.start(tmp_path / "state", plain, None)
    try:
        assert not judging.wanted(refine.state, case_sensitive=True)
    finally:
        refine.stop()


def test_a_table_whose_columns_all_have_rules_is_not_judged(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    ruled = QA + '  crm.blobs:\n    data:\n      "null": {}\n'
    (specs / "crm-qa.yml").write_text(ruled, encoding="utf-8")
    setup = start(tmp_path / "state", specs, engine_of())
    try:
        judge = FakeJudge(answers=ANSWERS)
        run(setup.judge_pass(judge))
        assert "crm.blobs" not in ended(setup.refine)
        assert "crm.blobs" not in {table for table, _, _ in judge.calls}
    finally:
        setup.refine.stop()


def test_a_source_that_cant_be_profiled_fails_each_table(tmp_path: Path, specs: Path) -> None:
    engine = FakeEngine(catalog=crm(), source=FakeSource(rows={}))
    setup = start(tmp_path / "state", specs, engine)
    try:
        report = run(setup.judge_pass(None, None))
        assert report["state"] == "done"
        assert report["failed"] == report["tables"]
        assert any("fake sources can't be profiled" in note for note in setup.notes)
    finally:
        setup.refine.stop()


def test_a_session_that_closes_mid_table_ends_the_pass_quietly(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closing(*_: object) -> profiling.TableProfile:
        raise ClosedError

    monkeypatch.setattr(profiling.TableProfiler, "profile", closing)
    judge_pass = setup.judge_pass(None, None)
    report = run(judge_pass)
    assert report["failed"] == 0
    assert report["judged"] == 0


def test_a_session_that_stops_while_a_table_fails_ends_it_quietly(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    refine = setup.refine

    def stopping(*_: object) -> profiling.TableProfile:
        refine.stop()
        message = "a bug"
        raise RuntimeError(message)

    monkeypatch.setattr(profiling.TableProfiler, "profile", stopping)
    report = run(setup.judge_pass(None, None))
    assert report["state"] == "stopped"
    assert report["failed"] == 1
    assert not any(
        isinstance(e, InquiryEnded) and e.outcome is InquiryOutcome.FAILED
        for e in refine.survey.events
    )


def test_a_table_whose_answer_was_written_is_not_ended_twice(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded = vars(judging.JudgePass)["_record"]

    def failing_after(*given: object) -> None:
        recorded(*given)
        message = "the batch couldn't be synced"
        raise OSError(message)

    monkeypatch.setattr(judging.JudgePass, "_record", failing_after)
    report = run(setup.judge_pass(None, None))
    assert report["failed"] == report["tables"]
    assert not any(
        isinstance(e, InquiryEnded) and e.outcome is InquiryOutcome.FAILED
        for e in setup.refine.survey.events
    )


def test_a_table_cut_off_while_writing_its_answer_writes_no_fact_twice(
    tmp_path: Path, specs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    first = start(state, specs, engine_of())
    try:
        with monkeypatch.context() as patched:

            def cut_off(*_: object) -> None:
                message = "killed after the facts"
                raise RuntimeError(message)

            patched.setattr(Recorder, "handling", cut_off)
            report = run(first.judge_pass(FakeJudge(answers=ANSWERS)))
        assert report["failed"] == report["tables"]
    finally:
        first.refine.stop()
    again = start(state, specs, engine_of())
    try:
        report = run(again.judge_pass(FakeJudge(answers=ANSWERS)))
        assert report["judged"] == report["tables"]
        held = [
            (str(record.subject), record.fact.model_dump_json())
            for record in again.refine.state.facts.values()
            if record.actor == SURVEY_ACTOR and record.contradicted is None
        ]
        assert len(held) == len(set(held))
        # The answer lists only the facts its turn wrote; it rests on the older ones too.
        answered = [
            e
            for e in again.refine.survey.events
            if isinstance(e, InquiryEnded)
            and e.outcome is InquiryOutcome.ANSWERED
            and again.refine.state.inquiries[e.inquiry].kind is InquiryKind.SURVEY
        ]
        assert answered
        assert all(not e.facts for e in answered)
    finally:
        again.refine.stop()


def test_a_recorder_answering_twice_adds_nothing_the_first_wrote(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    handling = Recorder.handling
    counts: list[tuple[int, int]] = []

    def twice(recorder: Recorder, gaps: Sequence[Gap], suggestions: Suggestions) -> None:
        handling(recorder, gaps, suggestions)
        first = (recorder.decisions, recorder.questions)
        handling(recorder, gaps, suggestions)
        counts.append((first[0], recorder.decisions))
        counts.append((first[1], recorder.questions))

    monkeypatch.setattr(Recorder, "handling", twice)
    run(setup.judge_pass(FakeJudge(answers=ANSWERS)))
    assert counts
    assert all(before == after for before, after in counts)


def test_a_session_that_closes_as_a_table_starts_ends_the_pass_quietly(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge_pass = setup.judge_pass(None, None)

    # The session closes between the pass's check and its first write.
    def going(_: judging.JudgePass) -> bool:
        return False

    monkeypatch.setattr(judging.JudgePass, "_stopping", going)
    setup.refine.stop()
    report = run(judge_pass)
    assert (report["judged"], report["failed"]) == (0, 0)
    assert not any(isinstance(e, InquiryAsked) for e in setup.refine.survey.events)


HOOKED = """\
hooks:
  after_transform:
    - name: names from ids
      sql: UPDATE crm.contacts SET first_name = concat('name-', id)
      rewrites: [crm.contacts.first_name]
"""


def test_a_column_a_hook_rewrites_is_handled_by_it_and_not_judged(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "crm-qa.yml").write_text(QA + HOOKED, encoding="utf-8")
    setup = start(tmp_path / "state", specs, engine_of())
    try:
        (hook,) = setup.refine.rewritten()[contacts("first_name")]
        assert hook.label == "rewritten by hook 1 (names from ids) of crm-qa.yml"
        report = run(setup.judge_pass(FakeJudge(answers=ANSWERS)))
        assert report["state"] == "done"
        assert "crm.contacts" in ended(setup.refine)
        # The pass writes no fact and proposes nothing for the column the hook rewrites.
        about = [
            e
            for e in setup.refine.survey.events
            if e.subject == contacts("first_name") and e.actor == SURVEY_ACTOR
        ]
        assert about == []
        with served(application(setup.refine, AsOwner(setup.refine))) as client:
            detail = get(client, "/subjects/crm.contacts.first_name")
            assert detail["rewritten_by"] == [
                {
                    "file": "crm-qa.yml",
                    "stage": "after_transform",
                    "number": 1,
                    "name": "names from ids",
                    "label": "rewritten by hook 1 (names from ids) of crm-qa.yml",
                }
            ]
            listed = items(get(client, "/subjects?under=crm.contacts")["subjects"])
            by_key = {text(row["key"]): row["rewritten_by"] for row in listed}
            assert by_key["crm.contacts.phone"] == []
            assert by_key["crm.contacts.first_name"] == detail["rewritten_by"]
            assert by_key["crm.contacts"] == []
    finally:
        setup.refine.stop()


def _until(judge_pass: judging.JudgePass, judged: int) -> Report:
    """The pass's report once it has judged ``judged`` tables and is done, waiting for it."""
    deadline = time.monotonic() + 60
    while True:
        report = REPORT.validate_python(judge_pass.report())
        if (report["judged"] >= judged and report["state"] == "done") or (
            time.monotonic() > deadline
        ):
            return report
        time.sleep(0.01)


def test_a_finished_pass_judges_what_the_survey_comes_to_keep(setup: Setup) -> None:
    judge_pass = setup.judge_pass(FakeJudge(answers=ANSWERS))
    first = run(judge_pass)
    assert first["state"] == "done"
    sessions = TableKey(("crm", "sessions"))
    assert "crm.sessions" not in ended(setup.refine)
    # A person keeps the table the spec copied without rows: its columns, which
    # have no handling yet, are judged, and nothing judged before is again.
    ana = Caller(Actor(id="ana", kind=ActorKind.HUMAN))
    setup.refine.choose(
        ana,
        Choose(
            subject=sessions,
            choice=DispositionChoice(disposition=Disposition.KEEP),
            reasoning="tests need its rows",
            if_version=setup.refine.version(sessions),
        ),
    )
    report = _until(judge_pass, first["judged"] + 1)
    assert report["judged"] == report["tables"] == first["tables"] + 1
    outcomes = ended(setup.refine)
    assert outcomes["crm.sessions"] is InquiryOutcome.ANSWERED
    asked = [
        e
        for e in setup.refine.survey.events
        if isinstance(e, InquiryAsked) and e.inquiry is InquiryKind.SURVEY
    ]
    assert [str(e.subject) for e in asked].count("crm.contacts") == 1
    (again,) = [e for e in asked if e.subject == sessions]
    assert [str(column) for column in again.columns] == ["crm.sessions.id", "crm.sessions.token"]
    assert any(note.startswith("the judge pass judges 1 more tables") for note in setup.notes)
    # More events with nothing new to judge start nothing.
    setup.refine.choose(
        ana,
        Choose(
            subject=sessions,
            choice=DispositionChoice(disposition=Disposition.STRUCTURE_ONLY),
            reasoning="rows after all are not needed",
            if_version=setup.refine.version(sessions),
        ),
    )
    assert _until(judge_pass, report["judged"])["tables"] == report["tables"]


def test_a_pattern_covered_table_is_never_judged_and_a_kept_one_never_covered(
    setup: Setup,
) -> None:
    refine = setup.refine
    ana = Caller(Actor(id="ana", kind=ActorKind.HUMAN))

    def pattern(glob: str, disposition: Disposition) -> None:
        refine.add_pattern(
            ana,
            AddPattern(
                glob=glob,
                disposition=disposition,
                reasoning="r",
                if_version=refine.version(PatternKey(glob)),
            ),
        )

    # The specs kept crm.contacts by their silence, which a pattern may still take out:
    # then the pass spends nothing on it.
    pattern("crm.contact*", Disposition.EXCLUDE)
    judge_pass = setup.judge_pass(FakeJudge(answers=ANSWERS))
    first = run(judge_pass)
    assert "crm.contacts" not in ended(refine)
    # A person can't keep a table with rows under a pattern that takes it out...
    sessions = TableKey(("crm", "sessions"))
    pattern("crm.sess*", Disposition.STRUCTURE_ONLY)
    keep = Choose(
        subject=sessions,
        choice=DispositionChoice(disposition=Disposition.KEEP),
        reasoning="tests need its rows",
        if_version=refine.version(sessions),
    )
    with pytest.raises(
        RefusedError, match=r"pattern/crm\.sess\* would copy without rows crm\.sessions"
    ):
        refine.choose(ana, keep)
    # ...so once the pattern goes and the person keeps it, the pass judges it.
    refine.remove_pattern(
        ana,
        RemovePattern(
            glob="crm.sess*",
            reasoning="after all",
            if_version=refine.version(PatternKey("crm.sess*")),
        ),
    )
    refine.choose(ana, keep.model_copy(update={"if_version": refine.version(sessions)}))
    assert _until(judge_pass, first["judged"] + 1)["tables"] == first["tables"] + 1
    assert ended(refine)["crm.sessions"] is InquiryOutcome.ANSWERED
    # Every table whose copy holds rows was judged; only the one a pattern takes out wasn't.
    state = refine.state
    copied = {
        str(table)
        for table in patterns.tables(state)
        if state.covering(table, case_sensitive=refine.case_sensitive) is None
        and (record := state.decision(table, Channel.DISPOSITION)) is not None
        and record.choice == KEPT
    }
    assert "crm.sessions" in copied
    assert "crm.contacts" not in copied
    assert copied <= set(ended(refine))
    # And a pattern can't then be added over the table the person kept.
    with pytest.raises(
        RefusedError, match=r"tables a person decided to keep with rows: crm\.sessions"
    ):
        pattern("crm.s*", Disposition.EXCLUDE)


KEPT = DispositionChoice(disposition=Disposition.KEEP)


@dataclass
class ExcludingJudge(FakeJudge):
    """A judge that, on its first call, has a person exclude every other table by pattern."""

    refine: Refine | None = None

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        refine = self.refine
        if refine is not None:
            self.refine = None
            pattern = PatternKey("crm.*")
            refine.add_pattern(
                Caller(Actor(id="ana", kind=ActorKind.HUMAN)),
                AddPattern(
                    glob="crm.*",
                    disposition=Disposition.EXCLUDE,
                    reasoning="none of it is needed",
                    if_version=refine.version(pattern),
                ),
            )
        return super().judge(brief, rows, more)


def test_a_pattern_added_while_the_pass_runs_spares_the_tables_it_takes_out(
    setup: Setup,
) -> None:
    judge = ExcludingJudge(answers=ANSWERS, refine=setup.refine)
    one_at_a_time = ModelEntry(name="llm", kind="judge", model="example/llm", concurrency=1)
    report = run(setup.judge_pass(judge, one_at_a_time))
    # Only the table under way when the pattern came is judged; the rest cost nothing.
    assert len({brief.table for brief in judge.briefs}) == 1
    assert len(ended(setup.refine)) == 1
    assert report["state"] == "done"
    assert report["tables"] == report["judged"] == 1
    assert report["columns"] == report["columns_judged"]
