# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session: its lock, versions, stale flags, inquiries, restarts and drift."""

import dataclasses
import json
import re
import threading
import time
from collections.abc import Generator, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_survey_inquiries import ROWS, Source, inside
from test_survey_render import DEV, QA

from datadouble.classify import Judged
from datadouble.names import ColumnName, SpecName, TableName
from datadouble.spec import FakerKind, FakerRule, NullOptions, NullRule
from datadouble.survey.drift import UNKNOWN
from datadouble.survey.inquiries import InquiryError, Inside, ask
from datadouble.survey.keys import ColumnKey, PathKey, SizeKey, SubjectKey, TableKey
from datadouble.survey.log import EVENTS
from datadouble.survey.model import (
    Actor,
    ActorKind,
    CountFact,
    DecisionAccepted,
    DecisionFlaggedStale,
    DecisionProposed,
    DecisionStatus,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    EventEvidence,
    FactContradicted,
    FactObserved,
    HandlingChoice,
    HookEvidence,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    Method,
    QuestionAsked,
    SessionClosed,
    SessionOpened,
    ShapeFact,
    SizesChoice,
)
from datadouble.survey.render import RenderError
from datadouble.survey.session import (
    ACTOR,
    LOCK,
    Amend,
    Ask,
    BusyError,
    Caller,
    ClosedError,
    Inquire,
    NoSourceError,
    Note,
    NotFoundError,
    Options,
    Propose,
    QueueFullError,
    Refine,
    Reply,
    SessionError,
    StaleVersionError,
    Supersede,
)
from datadouble.survey.state import QuestionStatus, RefusedError, SurveyError

ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))
BEN = Caller(Actor(id="ben", kind=ActorKind.HUMAN))
MAPPER = Caller(
    Actor(id="mapper", kind=ActorKind.AGENT, model="claude-opus", sponsor="ana@example.com")
)

CONTACTS = TableKey(("crm", "contacts"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
NAME = ColumnKey(CONTACTS, ColumnName("name"))
PROFILE = ColumnKey(CONTACTS, ColumnName("profile"))
LEADS = TableKey(("crm", "leads"))
QA_SIZE = SizeKey("qa")

FAKE_EMAIL = HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.EMAIL))
NULLED = HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions()))
KEEP = DispositionChoice(disposition=Disposition.KEEP)

NEW = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2)


@dataclass
class Rows:
    """Inquiries against rows in memory, which a test can change between inquiries."""

    source: Source = field(default_factory=Source)
    gate: threading.Event | None = None
    """Holds every inquiry until it is set."""
    entered: threading.Event = field(default_factory=threading.Event)
    asked: list[SubjectKey] = field(default_factory=list[SubjectKey])

    @contextmanager
    def inside(self, subject: SubjectKey) -> Generator[Inside]:
        self.asked.append(subject)
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(10)
        yield inside(self.source)


@dataclass
class Broken:
    """An inquirer whose source fails in a way no inquiry explains."""

    def inside(self, subject: SubjectKey) -> AbstractContextManager[Inside]:
        message = f"connection to the source lost while asking about {subject}"
        raise ConnectionError(message)


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def notes() -> list[str]:
    return []


@pytest.fixture
def refine(state: Path, notes: list[str]) -> Iterator[Refine]:
    started = Refine.start(state, NEW, Rows(), notes.append)
    yield started
    started.wait_for_inquiries(10)
    started.stop()


def version(refine: Refine, subject: SubjectKey | None) -> int:
    return refine.version(subject)


def propose(
    refine: Refine,
    subject: SubjectKey,
    choice: HandlingChoice | DispositionChoice | SizesChoice,
    caller: Caller = MAPPER,
    rests_on: tuple[int, ...] = (),
) -> int:
    request = Propose(
        subject=subject,
        choice=choice,
        rests_on=rests_on,
        reasoning="the column holds addresses",
        if_version=version(refine, subject),
    )
    return refine.propose(caller, request).event.seq


def note(refine: Refine, subject: SubjectKey | None, reasoning: str = "agreed") -> Note:
    return Note(reasoning=reasoning, if_version=version(refine, subject))


def accept(refine: Refine, decision: int, caller: Caller = ANA) -> None:
    subject = refine.state.decisions[decision].subject
    refine.accept(caller, decision, note(refine, subject))


def observe(refine: Refine, subject: SubjectKey, nulls: int = 0) -> int:
    event = FactObserved(
        actor=ACTOR, subject=subject, fact=ShapeFact(sampled=10, nulls=nulls), reasoning="sampled"
    )
    return refine.survey.append(event).seq


def inquire(refine: Refine, subject: SubjectKey, kind: InquiryKind, **parameters: object) -> int:
    request = Inquire.model_validate(
        {
            "subject": subject,
            "inquiry": kind,
            "reasoning": "to see what it holds",
            "if_version": version(refine, subject),
            **parameters,
        }
    )
    return refine.inquire(ANA, request).event.seq


# Starting and stopping


def test_a_session_starts_a_survey_and_holds_its_directory(state: Path, refine: Refine) -> None:
    assert (state / EVENTS).exists()
    (opened,) = refine.survey.events
    assert isinstance(opened, SessionOpened)
    assert (opened.actor, opened.owner) == (ACTOR, "ana@example.com")
    held = json.loads((state / LOCK).read_text())
    assert held["owner"] == "ana@example.com"
    with pytest.raises(BusyError) as busy:
        Refine.start(state, NEW)
    message = str(busy.value)
    assert "ana@example.com's, started " + held["started"] in message
    assert f"(process {held['pid']})" in message


def test_a_lock_that_cant_be_read_names_the_logs_open_session(state: Path, refine: Refine) -> None:
    (state / LOCK).write_text("not json")
    (opened,) = refine.survey.events
    with pytest.raises(BusyError) as busy:
        Refine.start(state, NEW)
    assert str(busy.value) == (
        f"another refine session is running on {state}: the survey's open session is"
        f" ana@example.com's, opened {opened.at.isoformat().replace('+00:00', 'Z')}; stop it"
        " first, or use another state directory"
    )
    # A log it can't read, or with no open session, leaves only the refusal.
    events = state / EVENTS
    kept = events.read_bytes()
    events.write_bytes(
        kept + b"not json\n" + b'{"type": "fact.observed"}\n' + b'{"type": "session.closed"}\n'
    )
    with pytest.raises(BusyError, match=r"another refine session is running on .*state$"):
        Refine.start(state, NEW)
    events.write_bytes(b"\xff\xfe")
    with pytest.raises(BusyError, match=r"another refine session is running on .*state$"):
        Refine.start(state, NEW)
    events.write_bytes(kept)


def test_a_restart_carries_the_open_session_on(state: Path, notes: list[str]) -> None:
    first = Refine.start(state, NEW, None, notes.append)
    seq = propose(first, EMAIL, FAKE_EMAIL)
    first.stop()
    first.stop()
    again = Refine.start(state, Options(owner="ben"), None, notes.append)
    assert again.state.seq == seq
    assert again.owner.id == "ana@example.com"
    assert not any(isinstance(e, SessionOpened) for e in again.survey.events[1:])
    again.stop()


def test_a_closed_survey_opens_a_new_session(state: Path) -> None:
    first = Refine.start(state, NEW)
    first.close(ANA, note(first, None, "done"))
    first.stop()
    again = Refine.start(state, Options(owner="ben"))
    opened = again.survey.events[-1]
    assert isinstance(opened, SessionOpened)
    assert opened.owner == "ben"
    again.stop()


def test_a_torn_last_line_is_dropped_and_the_session_carries_on(
    state: Path, notes: list[str]
) -> None:
    first = Refine.start(state, NEW)
    seq = propose(first, EMAIL, FAKE_EMAIL)
    first.stop()
    with (state / EVENTS).open("ab") as log:
        log.write(b'{"seq":3,"type":"decision.acc')
    again = Refine.start(state, Options(owner="ana@example.com"), None, notes.append)
    assert again.state.seq == seq
    assert any("dropped an incomplete last line of 29 bytes" in line for line in notes)
    accept(again, seq)
    assert again.state.decisions[seq].status is DecisionStatus.ACCEPTED
    again.stop()


@pytest.mark.parametrize(
    ("options", "error"),
    [
        (Options(owner="ana@example.com"), "holds no survey; to start one, name its pipeline"),
        (Options(owner="Ana Smith", pipeline=SpecName("crm"), table_parts=2), "can't own"),
    ],
)
def test_starting_a_survey_needs_its_pipeline_and_an_owner(
    state: Path, options: Options, error: str
) -> None:
    with pytest.raises(SessionError, match=error):
        Refine.start(state, options)
    assert not (state / EVENTS).exists()


def test_a_survey_must_match_what_the_session_is_told(state: Path) -> None:
    Refine.start(state, NEW).stop()
    told = Options(owner="ana@example.com", pipeline=SpecName("shop"), table_parts=3)
    with pytest.raises(SessionError) as mismatch:
        Refine.start(state, told)
    assert str(mismatch.value).endswith(
        "doesn't match: pipeline shop (the survey's is crm); table name parts 3 (the survey's is 2)"
    )
    Refine.start(state, Options(owner="ana@example.com")).stop()


def test_a_failed_start_releases_the_lock(state: Path) -> None:
    state.mkdir()
    (state / EVENTS).write_text("")
    with pytest.raises(SurveyError, match="no complete header"):
        Refine.start(state, NEW)
    (state / EVENTS).unlink()
    Refine.start(state, NEW).stop()


def test_a_failure_after_opening_closes_the_survey(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        message = "replay found something odd"
        raise SessionError(message)

    monkeypatch.setattr(Refine, "_begin", broken)
    with pytest.raises(SessionError, match="something odd"):
        Refine.start(state, NEW)
    monkeypatch.undo()
    Refine.start(state, NEW).stop()


# Versions


def test_a_stale_write_is_refused_with_what_was_missed(refine: Refine) -> None:
    seen = version(refine, EMAIL)
    first = propose(refine, EMAIL, FAKE_EMAIL)
    request = Propose(subject=EMAIL, choice=NULLED, reasoning="nulls are enough", if_version=seen)
    with pytest.raises(StaleVersionError) as stale:
        refine.propose(ANA, request)
    assert stale.value.subject == EMAIL
    assert stale.value.version == first
    assert [event.seq for event in stale.value.missed] == [first]
    assert str(stale.value) == (
        f"crm.contacts.email is at version {first}, not 0; read the events since and try again"
    )


def test_writes_to_different_subjects_never_conflict(refine: Refine) -> None:
    email, name = version(refine, EMAIL), version(refine, NAME)
    refine.propose(ANA, Propose(subject=EMAIL, choice=FAKE_EMAIL, reasoning="r", if_version=email))
    refine.propose(ANA, Propose(subject=NAME, choice=NULLED, reasoning="r", if_version=name))
    assert version(refine, EMAIL) < version(refine, NAME)


def test_questions_about_the_survey_share_one_version(refine: Refine) -> None:
    opened = version(refine, None)
    assert opened == 1
    asked = refine.ask(ANA, Ask(question="Which sizes?", reasoning="r", if_version=opened))
    propose(refine, EMAIL, FAKE_EMAIL)
    assert version(refine, None) == asked.event.seq
    with pytest.raises(StaleVersionError) as stale:
        refine.ask(ANA, Ask(question="Again?", reasoning="r", if_version=opened))
    assert stale.value.subject is None
    assert [event.seq for event in stale.value.missed] == [asked.event.seq]
    assert "the survey is at version" in str(stale.value)


# Decisions and questions


def test_a_decision_is_proposed_amended_accepted_and_superseded(refine: Refine) -> None:
    seq = propose(refine, EMAIL, FAKE_EMAIL)
    refine.amend(
        MAPPER, seq, Amend(choice=NULLED, reasoning="simpler", if_version=version(refine, EMAIL))
    )
    accept(refine, seq)
    rival = propose(refine, EMAIL, FAKE_EMAIL)
    request = Supersede(
        by=rival, reasoning="fakes keep the format", if_version=version(refine, EMAIL)
    )
    refine.supersede(ANA, seq, request)
    refine.reject(ANA, rival, note(refine, EMAIL, "no"))
    record = refine.state.decisions[seq]
    assert (record.status, record.choice, record.superseded_by) == (
        DecisionStatus.SUPERSEDED,
        NULLED,
        rival,
    )
    assert refine.state.decisions[rival].status is DecisionStatus.REJECTED


def test_unknown_decisions_and_questions_are_not_found(refine: Refine) -> None:
    with pytest.raises(NotFoundError, match="the survey has no such decision"):
        refine.accept(ANA, 99, note(refine, None))
    with pytest.raises(NotFoundError, match="the survey has no such question"):
        refine.answer(ANA, 99, Reply(answer="yes", reasoning="r", if_version=0))


def test_questions_are_answered_or_withdrawn(refine: Refine) -> None:
    asked = refine.ask(
        MAPPER,
        Ask(
            subject=EMAIL,
            question="Do emails go out?",
            to="ana@example.com",
            reasoning="r",
            if_version=0,
        ),
    )
    seq = asked.event.seq
    refine.answer(ANA, seq, Reply(answer="No.", reasoning="r", if_version=version(refine, EMAIL)))
    other = refine.ask(ANA, Ask(question="Sizes?", reasoning="r", if_version=version(refine, None)))
    refine.withdraw(ANA, other.event.seq, note(refine, None, "settled"))
    assert refine.state.questions[seq].answer == "No."
    assert refine.state.questions[other.event.seq].status is QuestionStatus.WITHDRAWN


def test_the_rules_still_refuse_what_they_refuse(refine: Refine) -> None:
    seq = propose(refine, EMAIL, FAKE_EMAIL)
    with pytest.raises(RefusedError, match="agents propose, and people decide"):
        refine.accept(MAPPER, seq, note(refine, EMAIL))
    assert refine.state.decisions[seq].status is DecisionStatus.PROPOSED


# Stale flags


def test_superseding_a_decision_flags_what_rests_on_it(refine: Refine) -> None:
    sized = propose(refine, QA_SIZE, SizesChoice(seeds={"crm.contacts": "id < 100"}), ANA)
    accept(refine, sized)
    kept = propose(refine, CONTACTS, KEEP, MAPPER, rests_on=(sized,))
    accepted = propose(refine, LEADS, KEEP, MAPPER, rests_on=(sized,))
    accept(refine, accepted, BEN)
    rival = propose(refine, QA_SIZE, SizesChoice(seeds={"crm.contacts": "id < 10"}), ANA)
    written = refine.supersede(
        ANA, sized, Supersede(by=rival, reasoning="smaller", if_version=version(refine, QA_SIZE))
    )
    flags = [e for e in written.also if isinstance(e, DecisionFlaggedStale)]
    questions = [e for e in written.also if isinstance(e, QuestionAsked)]
    assert [(f.decision, f.cause) for f in flags] == [(kept, sized), (accepted, sized)]
    assert [(q.to, q.about, q.actor) for q in questions] == [
        ("mapper", (kept, sized), ACTOR),
        ("ben", (accepted, sized), ACTOR),
    ]
    stamp = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC")
    assert stamp.sub("T", questions[0].question) == (
        "The disposition decision on crm.contacts that mapper proposed at T rests on the sizes"
        " decision on size/qa that ana@example.com proposed at T, which is no longer current"
        " (the sizes decision on size/qa that ana@example.com proposed at T replaces it). Does"
        " it still hold? Accept it again to keep it, or propose another and supersede it."
    )
    assert refine.state.decisions[kept].stale == (sized,)
    assert refine.state.decisions[kept].choice == KEEP


def test_a_decision_cant_rest_on_what_no_longer_holds(refine: Refine) -> None:
    fact = observe(refine, EMAIL)
    newer = observe(refine, EMAIL, nulls=3)
    refine.survey.append(FactContradicted(actor=ACTOR, subject=EMAIL, fact=fact, by=newer))
    with pytest.raises(
        RefusedError,
        match=r"fact on crm\.contacts\.email that .* contradicted at .*, so it no longer holds",
    ):
        propose(refine, EMAIL, FAKE_EMAIL, rests_on=(fact,))
    seq = propose(refine, EMAIL, FAKE_EMAIL, rests_on=(newer,))
    accept(refine, seq)
    refine.supersede(ANA, seq, Supersede(reasoning="not needed", if_version=version(refine, EMAIL)))
    with pytest.raises(
        RefusedError, match=r"the handling decision on crm\.contacts\.email that .* was superseded"
    ):
        propose(refine, NAME, NULLED, rests_on=(seq,))
    other = propose(refine, NAME, NULLED)
    with pytest.raises(
        RefusedError, match=r"the handling decision on crm\.contacts\.email that .* was superseded"
    ):
        refine.amend(
            MAPPER,
            other,
            Amend(choice=NULLED, rests_on=(seq,), reasoning="r", if_version=version(refine, NAME)),
        )


def test_a_restart_flags_what_a_crash_left_unflagged(state: Path) -> None:
    first = Refine.start(state, NEW)
    fact = observe(first, EMAIL)
    proposed = propose(first, EMAIL, FAKE_EMAIL, UNKNOWN_CALLER, rests_on=(fact,))
    decided = propose(first, NAME, NULLED, MAPPER)
    accept(first, decided)
    accepted = first.state.decisions[decided]
    session_kept = propose(first, PROFILE, NULLED, MAPPER, rests_on=(decided,))
    first.survey.append(
        DecisionAccepted(actor=ACTOR, subject=PROFILE, decision=session_kept, reasoning="r")
    )
    newer = observe(first, EMAIL, nulls=2)
    # The process stops between writing a change and flagging what rests on it.
    first.survey.append(FactContradicted(actor=ACTOR, subject=EMAIL, fact=fact, by=newer))
    first.survey.append(
        DecisionSuperseded(
            actor=accepted.decided_by or ACTOR, subject=NAME, decision=decided, reasoning="r"
        )
    )
    first.survey.append(
        DecisionFlaggedStale(
            actor=ACTOR, subject=PROFILE, decision=session_kept, cause=decided, reasoning="r"
        )
    )
    first.stop()
    again = Refine.start(state, Options(owner="ana@example.com"))
    asked = [e for e in again.survey.events if isinstance(e, QuestionAsked)]
    assert [(q.about, q.to) for q in asked] == [
        ((proposed, fact), "ana@example.com"),
        ((session_kept, decided), "ana@example.com"),
    ]
    assert again.state.decisions[proposed].stale == (fact,)
    seq = again.state.seq
    again.stop()
    third = Refine.start(state, Options(owner="ana@example.com"))
    assert third.state.seq == seq
    third.stop()


UNKNOWN_CALLER = Caller(UNKNOWN)


# Inquiries


def test_an_inquiry_runs_in_the_background_and_writes_facts(refine: Refine) -> None:
    seq = inquire(refine, PROFILE, InquiryKind.SHAPE)
    assert refine.wait_for_inquiries(10)
    record = refine.state.inquiries[seq]
    assert record.outcome is InquiryOutcome.ANSWERED
    facts = [refine.state.facts[fact] for fact in record.facts]
    assert facts[0].subject == PROFILE
    assert {str(fact.subject) for fact in facts[1:]} >= {"crm.contacts.profile:$.contact.email"}
    written = refine.survey.events[record.facts[0] - 1]
    assert written.evidence == (EventEvidence(event=seq),)
    assert written.actor == ANA.actor
    ended = refine.survey.events[-1]
    assert isinstance(ended, InquiryEnded)
    assert ended.reasoning == f"the shape inquiry answered with {len(facts)} facts"
    answer = refine.answer_of(seq)
    assert answer is not None
    assert answer.inquiry == "shape"


def test_a_newer_different_answer_contradicts_the_older_and_flags_decisions(
    state: Path,
) -> None:
    rows = Rows()
    refine = Refine.start(state, NEW, rows)
    first = inquire(refine, CONTACTS, InquiryKind.COUNT)
    refine.wait_for_inquiries(10)
    (counted,) = refine.state.inquiries[first].facts
    seq = propose(refine, CONTACTS, KEEP, MAPPER, rests_on=(counted,))
    same = inquire(refine, CONTACTS, InquiryKind.COUNT)
    refine.wait_for_inquiries(10)
    assert refine.state.facts[counted].contradicted is None
    (again,) = refine.state.inquiries[same].facts
    rows.source = Source(
        rows={**ROWS, TableName.of("crm", "contacts"): ROWS[TableName.of("crm", "contacts")][:3]}
    )
    later = inquire(refine, CONTACTS, InquiryKind.COUNT)
    refine.wait_for_inquiries(10)
    (recount,) = refine.state.inquiries[later].facts
    contradicted = [e for e in refine.survey.events if isinstance(e, FactContradicted)]
    assert [(e.fact, e.by) for e in contradicted] == [(counted, recount), (again, recount)]
    assert refine.state.decisions[seq].stale == (counted,)
    refine.stop()


def test_examples_never_contradict_each_other(refine: Refine) -> None:
    first = inquire(refine, NAME, InquiryKind.EXAMPLE, judged=Judged.PERSON)
    refine.wait_for_inquiries(10)
    second = inquire(refine, NAME, InquiryKind.EXAMPLE, judged=Judged.PERSON)
    refine.wait_for_inquiries(10)
    assert refine.state.inquiries[first].outcome is InquiryOutcome.ANSWERED
    assert refine.state.inquiries[second].outcome is InquiryOutcome.ANSWERED
    assert not any(isinstance(e, FactContradicted) for e in refine.survey.events)


def test_a_failed_inquiry_says_why_without_a_value(refine: Refine) -> None:
    missing = ColumnKey(CONTACTS, ColumnName("nowhere"))
    seq = inquire(refine, missing, InquiryKind.SHAPE)
    refine.wait_for_inquiries(10)
    record = refine.state.inquiries[seq]
    assert record.outcome is InquiryOutcome.FAILED
    assert record.error == "crm.contacts.nowhere is not a column of the source"


def test_an_unexpected_failure_ends_the_inquiry_as_failed(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raised: list[BaseException | None] = []

    def caught(args: threading.ExceptHookArgs) -> None:
        raised.append(args.exc_value)

    monkeypatch.setattr(threading, "excepthook", caught)
    refine = Refine.start(state, NEW, Broken())
    seq = inquire(refine, EMAIL, InquiryKind.SHAPE)
    refine.wait_for_inquiries(10)
    record = refine.state.inquiries[seq]
    assert record.outcome is InquiryOutcome.FAILED
    assert record.error is not None
    assert "connection" not in record.error
    # Another worker takes the failed one's place.
    refine.inquirer = Rows()
    later = inquire(refine, EMAIL, InquiryKind.SHAPE)
    refine.wait_for_inquiries(10)
    assert refine.state.inquiries[later].outcome is InquiryOutcome.ANSWERED
    deadline = time.monotonic() + 10
    while not raised and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [type(error) for error in raised] == [ConnectionError]
    refine.stop()


def test_inquiries_wait_in_a_bounded_queue(state: Path) -> None:
    rows = Rows(gate=threading.Event())
    options = dataclasses.replace(NEW, workers=2, queue=3)
    before = threading.active_count()
    refine = Refine.start(state, options, rows)
    asked = [inquire(refine, EMAIL, InquiryKind.SHAPE) for _ in range(5)]
    assert threading.active_count() - before == 2
    seq = refine.state.seq
    with pytest.raises(QueueFullError, match=r"5 inquiries are running or waiting.*2 workers"):
        inquire(refine, EMAIL, InquiryKind.SHAPE)
    assert refine.state.seq == seq
    assert rows.gate is not None
    rows.gate.set()
    assert refine.wait_for_inquiries(10)
    assert {refine.state.inquiries[s].outcome for s in asked} == {InquiryOutcome.ANSWERED}
    inquire(refine, EMAIL, InquiryKind.SHAPE)
    refine.stop()
    refine.wait_for_inquiries(10)


def test_a_crash_between_an_answers_facts_and_its_contradictions_is_mended(
    state: Path,
) -> None:
    first = Refine.start(state, NEW, Rows())
    counted = inquire(first, CONTACTS, InquiryKind.COUNT)
    first.wait_for_inquiries(10)
    (old,) = first.state.inquiries[counted].facts
    seq = propose(first, CONTACTS, KEEP, MAPPER, rests_on=(old,))
    recount = first.survey.append(
        InquiryAsked(actor=ANA.actor, subject=CONTACTS, inquiry=InquiryKind.COUNT, reasoning="r")
    ).seq
    fact = first.state.facts[old].fact
    assert isinstance(fact, CountFact)
    # The process dies after writing the answer's fact, before contradicting the older one.
    newer = first.survey.append(
        FactObserved(
            actor=ANA.actor,
            subject=CONTACTS,
            fact=fact.model_copy(update={"rows": fact.rows + 1}),
            evidence=(EventEvidence(event=recount),),
            reasoning="r",
        )
    ).seq
    first.stop()
    again = Refine.start(state, Options(owner="ana@example.com"), Rows())
    assert again.state.facts[old].contradicted is not None
    contradicted = [e for e in again.survey.events if isinstance(e, FactContradicted)]
    assert [(e.fact, e.by) for e in contradicted] == [(old, newer)]
    assert again.state.inquiries[recount].outcome is InquiryOutcome.INTERRUPTED
    assert again.state.decisions[seq].stale == (old,)
    again.stop()


def test_only_the_session_asks_survey_inquiries(state: Path) -> None:
    refine = Refine.start(state, NEW, Rows())
    with pytest.raises(RefusedError, match="only the session asks survey inquiries"):
        inquire(refine, CONTACTS, InquiryKind.SURVEY)
    refine.stop()


def test_a_session_without_a_source_takes_no_inquiries(state: Path) -> None:
    refine = Refine.start(state, NEW)
    with pytest.raises(NoSourceError, match="no source to ask"):
        inquire(refine, EMAIL, InquiryKind.SHAPE)
    refine.stop()


def test_an_inquiry_running_at_a_stop_is_interrupted_at_the_next_start(state: Path) -> None:
    rows = Rows(gate=threading.Event())
    refine = Refine.start(state, NEW, rows)
    seq = inquire(refine, EMAIL, InquiryKind.DISTINCT)
    assert rows.entered.wait(10)
    refine.stop()
    assert rows.gate is not None
    rows.gate.set()
    assert refine.wait_for_inquiries(10)
    again = Refine.start(state, Options(owner="ana@example.com"), Rows())
    ended = again.survey.events[-1]
    assert isinstance(ended, InquiryEnded)
    assert (ended.inquiry, ended.outcome, ended.actor) == (seq, InquiryOutcome.INTERRUPTED, ACTOR)
    assert not again.state.running()
    again.stop()


def test_closing_interrupts_running_inquiries(state: Path) -> None:
    rows = Rows(gate=threading.Event())
    refine = Refine.start(state, NEW, rows)
    seq = inquire(refine, EMAIL, InquiryKind.SHAPE)
    rows.entered.wait(10)
    assert not refine.wait_for_inquiries(0.01)
    closed = refine.close(ANA, note(refine, None, "enough for today"))
    assert isinstance(closed.event, SessionClosed)
    (ended,) = closed.also
    assert isinstance(ended, InquiryEnded)
    assert (ended.inquiry, ended.outcome) == (seq, InquiryOutcome.INTERRUPTED)
    assert rows.gate is not None
    rows.gate.set()
    refine.wait_for_inquiries(10)
    assert refine.survey.events[-1] == closed.event
    refine.stop()


def test_only_a_person_closes_a_session_and_nothing_follows(refine: Refine) -> None:
    with pytest.raises(RefusedError, match="only a person closes one"):
        refine.close(MAPPER, note(refine, None))
    refine.close(ANA, note(refine, None))
    with pytest.raises(ClosedError, match="the session is closed"):
        propose(refine, EMAIL, FAKE_EMAIL)


def test_an_asked_inquiry_runs_the_kind_it_names() -> None:
    def asked(subject: SubjectKey, kind: InquiryKind, **more: object) -> InquiryAsked:
        fields: dict[str, object] = {
            "actor": ANA.actor,
            "subject": subject,
            "inquiry": kind,
            "reasoning": "r",
            "parents": (),
            **more,
        }
        return InquiryAsked.model_construct(None, **fields)

    found = inside()
    assert ask(found, asked(CONTACTS, InquiryKind.COUNT, condition=None)).inquiry == "count"
    rule = FakerRule(faker=FakerKind.EMAIL)
    trial = ask(found, asked(EMAIL, InquiryKind.TRY_RULE, rule=rule, where=None))
    assert trial.inquiry == "try_rule"
    assert ask(found, asked(EMAIL, InquiryKind.REFERENCES)).inquiry == "references"
    assert ask(found, asked(EMAIL, InquiryKind.VERDICT)).inquiry == "verdict"
    failures = [
        (asked(EMAIL, InquiryKind.COUNT, condition=None), "is not a table"),
        (asked(CONTACTS, InquiryKind.SHAPE), "is not a column or a JSON path"),
        (asked(PathKey(PROFILE, "$.a"), InquiryKind.REFERENCES), "is not a column"),
        (asked(EMAIL, InquiryKind.EXAMPLE, judged=None), "needs the kind of value"),
        (asked(EMAIL, InquiryKind.TRY_RULE, rule=None, where=None), "needs the rule"),
    ]
    for event, error in failures:
        with pytest.raises(InquiryError, match=error):
            ask(found, event)


def test_an_inquirys_parameters_fit_its_kind(refine: Refine) -> None:
    with pytest.raises(ValidationError, match="shape inquiries take no condition"):
        inquire(refine, EMAIL, InquiryKind.SHAPE, condition="id > 3")
    with pytest.raises(ValidationError, match="try_rule inquiries need rule"):
        inquire(refine, EMAIL, InquiryKind.TRY_RULE)
    with pytest.raises(RefusedError, match="a count inquiry can't be about a column"):
        inquire(refine, EMAIL, InquiryKind.COUNT)


# Code


# Rendering and drift


def test_render_previews_specs_without_writing_them(state: Path, refine: Refine) -> None:
    assert refine.render({}) == {}
    sized = propose(refine, QA_SIZE, SizesChoice(seeds={"crm.contacts": "id < 100"}), ANA)
    accept(refine, sized)
    hand = "name: crm-qa\nsources: {crm: {engine: mysql}}\n"
    texts = refine.render({"crm-qa.yml": hand})
    assert list(texts) == ["crm-qa.yml"]
    assert texts["crm-qa.yml"].startswith("name: crm-qa\nsources: {crm: {engine: mysql}}\n")
    assert "crm.contacts: id < 100" in texts["crm-qa.yml"]
    assert sorted(path.name for path in state.iterdir()) == [EVENTS, LOCK]
    narrow = propose(refine, SizeKey("dev"), SizesChoice(extends="micro"), ANA)
    accept(refine, narrow)
    with pytest.raises(RenderError):
        refine.render({})


def _specs(directory: Path, **files: str) -> Path:
    directory.mkdir(exist_ok=True)
    for name, text in files.items():
        (directory / f"crm-{name}.yml").write_text(text, encoding="utf-8")
    return directory


def test_a_survey_can_start_from_hand_written_specs(state: Path, tmp_path: Path) -> None:
    specs = _specs(tmp_path / "specs", qa=QA, dev=DEV)
    (specs / "shop-qa.yml").write_text("name: shop-qa\n", encoding="utf-8")
    (specs / "crm-notes.txt").write_text("not a spec\n", encoding="utf-8")
    options = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, specs=specs)
    refine = Refine.start(state, options)
    proposals = [e for e in refine.survey.events if isinstance(e, DecisionProposed)]
    questions = [e for e in refine.survey.events if isinstance(e, QuestionAsked)]
    assert proposals
    # Drift proposes what the files hold; the session proposes a rule its hook could be.
    hooked = [e for e in proposals if any(isinstance(item, HookEvidence) for item in e.evidence)]
    assert [(str(e.subject), e.actor.kind) for e in hooked] == [
        ("crm.users.password_hash", ActorKind.SESSION)
    ]
    assert all(e.actor == UNKNOWN for e in questions + [e for e in proposals if e not in hooked])
    assert {str(e.subject) for e in proposals} >= {"size/qa", "size/dev", "crm.contacts.email"}
    assert all(refine.state.decisions[e.seq].status is DecisionStatus.PROPOSED for e in proposals)
    seq = refine.state.seq
    refine.stop()
    # Opening again proposes nothing already proposed.
    again = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    assert again.state.seq == seq
    (dev,) = [e.seq for e in proposals if e.subject == SizeKey("dev")]
    accept(again, dev)
    again.stop()


def test_a_hand_edit_between_sessions_is_proposed_at_the_next_open(
    state: Path, tmp_path: Path
) -> None:
    specs = _specs(tmp_path / "specs", qa=QA, dev=DEV)
    options = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, specs=specs)
    first = Refine.start(state, options)
    (dev,) = [
        e.seq
        for e in first.survey.events
        if isinstance(e, DecisionProposed) and e.subject == SizeKey("dev")
    ]
    accept(first, dev)
    first.stop()
    _specs(specs, dev=DEV.replace('"id < 50"', '"id < 20"'))
    again = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    edited = again.survey.events[-1]
    assert isinstance(edited, DecisionProposed)
    assert (edited.subject, edited.actor) == (SizeKey("dev"), UNKNOWN)
    assert edited.choice == SizesChoice(extends="qa", seeds={"crm.contacts": "id < 20"})
    assert again.state.decisions[dev].status is DecisionStatus.ACCEPTED
    seq = again.state.seq
    again.stop()
    third = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    assert third.state.seq == seq
    third.stop()


def test_what_a_person_turned_down_isnt_proposed_again(state: Path, tmp_path: Path) -> None:
    specs = _specs(tmp_path / "specs", qa=QA, dev=DEV)
    options = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, specs=specs)
    first = Refine.start(state, options)
    proposed = {e.subject: e.seq for e in first.survey.events if isinstance(e, DecisionProposed)}
    dev, email = proposed[SizeKey("dev")], proposed[EMAIL]
    first.reject(ANA, dev, note(first, SizeKey("dev"), "too big for a laptop"))
    accept(first, email)
    rival = propose(first, EMAIL, NULLED, ANA)
    first.supersede(
        ANA, email, Supersede(by=rival, reasoning="nulls", if_version=version(first, EMAIL))
    )
    accept(first, rival)
    seq = first.state.seq
    first.stop()
    # The files still say what was turned down; nothing has changed.
    again = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    assert again.state.seq == seq
    again.stop()
    # A file that changes is proposed again.
    _specs(specs, dev=DEV.replace('"id < 50"', '"id < 20"'))
    third = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    edited = third.survey.events[-1]
    assert isinstance(edited, DecisionProposed)
    assert edited.subject == SizeKey("dev")
    third.reject(ANA, edited.seq, note(third, SizeKey("dev"), "no"))
    third.stop()
    # And a file changed back to a value turned down before it is a change too.
    _specs(specs, dev=DEV)
    fourth = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    back = fourth.survey.events[-1]
    assert isinstance(back, DecisionProposed)
    assert back.choice == fourth.state.decisions[dev].choice
    fourth.stop()


def test_a_persons_own_turned_down_value_isnt_proposed_by_drift(
    state: Path, tmp_path: Path
) -> None:
    first = Refine.start(state, NEW)
    sized = propose(first, SizeKey("qa"), SizesChoice(seeds={"crm.contacts": "id % 10 = 0"}), ANA)
    first.reject(ANA, sized, note(first, SizeKey("qa"), "not that"))
    first.stop()
    specs = _specs(
        tmp_path / "specs", qa="name: crm-qa\nsubset:\n  seeds:\n    crm.contacts: id % 10 = 0\n"
    )
    again = Refine.start(state, Options(owner="ana@example.com", specs=specs))
    assert not [e for e in again.survey.events if isinstance(e, DecisionProposed) and e.seq > sized]
    again.stop()


def test_a_directory_without_the_pipelines_specs_is_refused(state: Path, tmp_path: Path) -> None:
    empty = _specs(tmp_path / "specs")
    options = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, specs=empty)
    with pytest.raises(SessionError, match=r"has no spec files named crm-<size>\.yml"):
        Refine.start(state, options)
    # The survey never started, so nothing of it was written.
    assert not (state / EVENTS).exists()
    started = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2)
    Refine.start(state, started).stop()


def test_the_same_answer_twice_contradicts_nothing(refine: Refine) -> None:
    rule = FakerRule(faker=FakerKind.EMAIL)
    asked: list[tuple[SubjectKey, InquiryKind, dict[str, object]]] = [
        (EMAIL, InquiryKind.VERDICT, {}),
        (ColumnKey(CONTACTS, ColumnName("account_id")), InquiryKind.REFERENCES, {}),
        (EMAIL, InquiryKind.TRY_RULE, {"rule": rule}),
        (EMAIL, InquiryKind.DISTINCT, {}),
    ]
    for _ in range(2):
        for subject, kind, parameters in asked:
            # One at a time: a running inquiry's facts move its subject's version on.
            inquire(refine, subject, kind, **parameters)
            refine.wait_for_inquiries(10)
    ended = [e for e in refine.survey.events if isinstance(e, InquiryEnded)]
    assert {e.outcome for e in ended} == {InquiryOutcome.ANSWERED}
    assert len(ended) == 8
    assert not any(isinstance(e, FactContradicted) for e in refine.survey.events)


def test_an_inquiry_that_fails_after_the_session_closed_writes_nothing(state: Path) -> None:
    rows = Rows(gate=threading.Event())
    refine = Refine.start(state, NEW, rows)
    inquire(refine, ColumnKey(CONTACTS, ColumnName("nowhere")), InquiryKind.SHAPE)
    rows.entered.wait(10)
    closed = refine.close(ANA, note(refine, None))
    assert rows.gate is not None
    rows.gate.set()
    refine.wait_for_inquiries(10)
    assert refine.survey.events[-1] == closed.event
    refine.stop()
