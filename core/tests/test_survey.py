# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import datetime as dt
import io
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from datadouble import progress
from datadouble.catalog import ColumnKind
from datadouble.classify import Judged
from datadouble.names import ColumnName, FileDigest, SpecName
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    HashOptions,
    HashRule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
)
from datadouble.survey.keys import CodeKey, ColumnKey, PathKey, SizeKey, SubjectKey, TableKey
from datadouble.survey.log import (
    EVENTS,
    BrokenLogError,
    FormatVersionError,
    LogLockedError,
    Survey,
    digest,
    encode,
    replay,
)
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    Choice,
    CodeAdded,
    CodeEvidence,
    CodeRemoved,
    CodeUpdated,
    CodeUse,
    CodeUseFact,
    CountFact,
    DecisionAccepted,
    DecisionAmended,
    DecisionFlaggedStale,
    DecisionProposed,
    DecisionRejected,
    DecisionStatus,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    Event,
    EventEvidence,
    FactContradicted,
    FactObserved,
    FactRemapped,
    HandlingChoice,
    Header,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    Method,
    QuestionAnswered,
    QuestionAsked,
    QuestionWithdrawn,
    RelationsChoice,
    ScanEvidence,
    SessionClosed,
    SessionMode,
    SessionOpened,
    ShapeFact,
    SizesChoice,
    SpecRendered,
    StructureFact,
    SubjectRenamed,
    VerdictFact,
    VolumeFact,
    when,
)
from datadouble.survey.profiling import Signal
from datadouble.survey.state import QuestionStatus, RefusedError, State, SurveyError

ANA = Actor(id="ana@example.com", kind=ActorKind.HUMAN)
BEN = Actor(id="ben", kind=ActorKind.HUMAN)
MAPPER = Actor(id="mapper", kind=ActorKind.AGENT, model="claude-opus", sponsor="ana@example.com")
REFINE = Actor(id="session/refine", kind=ActorKind.SESSION)
SURVEYOR = Actor(id="session/survey", kind=ActorKind.SESSION)

CONTACTS = TableKey(("crm", "contacts"))
PEOPLE = TableKey(("crm", "people"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
LEADS = TableKey(("crm", "leads"))
PAYLOAD = ColumnKey(LEADS, ColumnName("payload"))
PHONE = PathKey(PAYLOAD, "$.consumer.phone")
WEB = CodeKey("web-app", "4f2a1c")

FAKE_EMAIL = HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.EMAIL))
HASHED = HandlingChoice(method=Method.HASH, rule=HashRule(hash=HashOptions()))


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / EVENTS


@pytest.fixture
def survey(path: Path) -> Iterator[Survey]:
    with Survey.create(path, SpecName("crm"), 2) as created:
        created.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        yield created


def observe(survey: Survey, subject: SubjectKey, rows: int = 10) -> int:
    fact = ShapeFact(sampled=rows, nulls=0) if not isinstance(subject, TableKey) else None
    event = FactObserved(
        actor=REFINE, subject=subject, fact=fact or CountFact(rows=rows), reasoning="counted"
    )
    return survey.append(event).seq


def propose(
    survey: Survey,
    subject: SubjectKey,
    choice: Choice,
    rests_on: tuple[int, ...] = (),
    actor: Actor = MAPPER,
) -> int:
    event = DecisionProposed(
        actor=actor, subject=subject, choice=choice, rests_on=rests_on, reasoning="looks right"
    )
    return survey.append(event).seq


def accept(survey: Survey, subject: SubjectKey, decision: int, actor: Actor = ANA) -> Event:
    return survey.append(
        DecisionAccepted(actor=actor, subject=subject, decision=decision, reasoning="agreed")
    )


# Writing and replaying


def test_inquiries_are_asked_and_ended_once(survey: Survey) -> None:
    early = observe(survey, LEADS)
    asked = survey.append(
        InquiryAsked(actor=MAPPER, subject=EMAIL, inquiry=InquiryKind.SHAPE, reasoning="what is it")
    ).seq
    record = survey.state.inquiries[asked]
    assert (record.kind, record.outcome) == (InquiryKind.SHAPE, None)
    assert survey.state.running() == [record]
    with pytest.raises(RefusedError, match=r"inquiry on .* is still running"):
        survey.append(SessionClosed(actor=ANA))
    with pytest.raises(RefusedError, match="the survey has no such inquiry"):
        survey.append(
            InquiryEnded(
                actor=REFINE, subject=EMAIL, inquiry=99, outcome=InquiryOutcome.INTERRUPTED
            )
        )
    fact = observe(survey, EMAIL)
    with pytest.raises(RefusedError, match=r"fact on .* came before the .* inquiry on"):
        survey.append(
            InquiryEnded(
                actor=REFINE,
                subject=EMAIL,
                inquiry=asked,
                outcome=InquiryOutcome.ANSWERED,
                facts=(early,),
            )
        )
    survey.append(
        InquiryEnded(
            actor=REFINE,
            subject=EMAIL,
            inquiry=asked,
            outcome=InquiryOutcome.ANSWERED,
            facts=(fact,),
        )
    )
    assert (record.outcome, record.facts) == (InquiryOutcome.ANSWERED, (fact,))
    with pytest.raises(RefusedError, match="already ended, answered"):
        survey.append(
            InquiryEnded(
                actor=REFINE, subject=EMAIL, inquiry=asked, outcome=InquiryOutcome.FAILED, error="x"
            )
        )
    survey.append(SessionClosed(actor=ANA))


def test_an_inquirys_parameters_and_ending_fit_together() -> None:
    def asked(kind: InquiryKind, **more: object) -> None:
        InquiryAsked.model_validate(
            {"actor": MAPPER, "subject": EMAIL, "inquiry": kind, "reasoning": "r", **more}
        )

    asked(InquiryKind.COUNT, condition="id > 1")
    with pytest.raises(ValueError, match="distinct inquiries take no judged, parents"):
        asked(InquiryKind.DISTINCT, judged=Judged.PERSON, parents=(EMAIL,))
    with pytest.raises(ValueError, match="example inquiries need judged"):
        asked(InquiryKind.EXAMPLE)
    with pytest.raises(ValueError, match="only one that failed does"):
        InquiryEnded(actor=REFINE, subject=EMAIL, inquiry=3, outcome=InquiryOutcome.FAILED)
    with pytest.raises(ValueError, match="only an answered inquiry has facts"):
        InquiryEnded(
            actor=REFINE,
            subject=EMAIL,
            inquiry=3,
            outcome=InquiryOutcome.INTERRUPTED,
            facts=(4,),
        )


def test_a_renamed_tables_inquiries_move_with_it(survey: Survey) -> None:
    asked = survey.append(
        InquiryAsked(actor=MAPPER, subject=EMAIL, inquiry=InquiryKind.SHAPE, reasoning="r")
    ).seq
    survey.append(SubjectRenamed(actor=ANA, subject=PEOPLE, old=CONTACTS, reasoning="renamed"))
    moved = ColumnKey(PEOPLE, ColumnName("email"))
    assert survey.state.inquiries[asked].subject == moved
    record = survey.state.subject(EMAIL)
    assert record is not None
    assert record.inquiries == [asked]


def test_a_survey_replays_to_the_state_it_was_left_in(survey: Survey, path: Path) -> None:
    survey.append(CodeAdded(actor=ANA, subject=WEB, location="https://git.example.com/web-app"))
    fact = observe(survey, EMAIL)
    survey.append(
        FactObserved(
            actor=REFINE,
            subject=EMAIL,
            fact=CodeUseFact(code=WEB, path="app/models/contact.rb", line=4, use=CodeUse.READ),
        )
    )
    decision = propose(survey, EMAIL, FAKE_EMAIL, rests_on=(fact,))
    accept(survey, EMAIL, decision)
    survey.append(QuestionAsked(actor=MAPPER, subject=LEADS, question="Is this table live?"))
    survey.close()
    with Survey.open(path) as reopened:
        assert reopened.dropped is None
        assert reopened.events == survey.events
        record = reopened.state.decision(EMAIL, Channel.HANDLING)
        assert record is not None
        assert record.choice == FAKE_EMAIL
        assert record.reviewed
        assert reopened.state.unresolved().questions == 1
        keys = [subject.key for subject in reopened.state.walk()]
        assert keys == sorted(reopened.state.subjects, key=str)
        next_event = observe(reopened, LEADS)
        assert next_event == len(survey.events) + 1


def test_each_line_carries_the_hash_of_the_one_before(survey: Survey, path: Path) -> None:
    observe(survey, EMAIL)
    lines = path.read_bytes().splitlines()
    assert len(lines) == 3
    assert survey.events[0].prev == digest(lines[0])
    assert survey.events[1].prev == digest(lines[1])
    assert [event.seq for event in survey.events] == [1, 2]
    assert survey.since(1) == survey.events[1:]
    assert survey.since(-3) == survey.events


def test_the_log_stamps_sequence_time_and_hash(survey: Survey) -> None:
    before = dt.datetime.now(dt.UTC)
    written = survey.append(
        FactObserved(actor=REFINE, subject=CONTACTS, fact=CountFact(rows=1), seq=99)
    )
    assert written.seq == 2
    assert written.at >= before
    assert written.prev == digest(encode(survey.events[0]))


def test_a_refused_event_writes_nothing(survey: Survey, path: Path) -> None:
    size = path.stat().st_size
    with pytest.raises(RefusedError, match="the survey has no such decision"):
        survey.append(DecisionAccepted(actor=ANA, subject=EMAIL, decision=9, reasoning="x"))
    assert path.stat().st_size == size
    assert survey.state.seq == 1


def test_a_failed_write_leaves_the_log_as_it_was(
    survey: Survey, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = path.stat().st_size

    def broken(_descriptor: int) -> None:
        raise OSError(5, "disk on fire")

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(OSError, match="disk on fire"):
        observe(survey, EMAIL)
    monkeypatch.undo()
    assert path.stat().st_size == size
    assert survey.state.seq == 1
    observe(survey, EMAIL)
    assert replay(path).state.seq == 2


def test_a_batch_syncs_once_at_its_end(
    survey: Survey, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    sync = os.fsync

    def counted(descriptor: int) -> None:
        synced.append(descriptor)
        sync(descriptor)

    monkeypatch.setattr(os, "fsync", counted)
    with survey.batched():
        observe(survey, EMAIL)
        with survey.batched():
            observe(survey, EMAIL)
        assert synced == []
    assert len(synced) == 1
    assert replay(path).state.seq == 3


def test_a_batch_that_cant_sync_leaves_the_log_torn(
    survey: Survey, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_descriptor: int) -> None:
        raise OSError(5, "disk on fire")

    def batch() -> None:
        with survey.batched():
            observe(survey, EMAIL)
            monkeypatch.setattr(os, "fsync", broken)

    with pytest.raises(OSError, match="disk on fire"):
        batch()
    monkeypatch.undo()
    with pytest.raises(SurveyError, match="disk on fire"):
        observe(survey, EMAIL)


def test_a_survey_started_in_memory_reaches_the_disk_whole_at_its_commit(tmp_path: Path) -> None:
    path = tmp_path / EVENTS
    survey = Survey.start(path, SpecName("crm"), 2)
    survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
    observe(survey, EMAIL)
    assert not path.exists()
    assert survey.snapshot().count(b"\n") == 3
    survey.commit()
    survey.commit()
    observe(survey, EMAIL)
    survey.close()
    assert replay(path).state.seq == 3


def test_a_survey_never_committed_leaves_nothing(tmp_path: Path) -> None:
    path = tmp_path / EVENTS
    survey = Survey.start(path, SpecName("crm"), 2)
    survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
    survey.close()
    assert list(tmp_path.iterdir()) == []


def test_a_commit_leaves_a_log_that_appeared_meanwhile_alone(tmp_path: Path) -> None:
    path = tmp_path / EVENTS
    survey = Survey.start(path, SpecName("crm"), 2)
    path.write_bytes(b"someone else's")
    with pytest.raises(SurveyError, match="appeared while the survey was starting"):
        survey.commit()
    assert path.read_bytes() == b"someone else's"


@pytest.mark.usefixtures("survey")
def test_a_survey_with_no_file_writes_nothing(path: Path) -> None:
    unwritten = Survey(path.with_name("other.jsonl"), None, replay(path))
    with pytest.raises(SurveyError, match="was never written"):
        observe(unwritten, EMAIL)


def _short_writes() -> Callable[[int, bytes], int]:
    """An ``os.write`` that writes five bytes, then fails as a full disk does."""
    write = os.write
    calls: list[int] = []

    def short(descriptor: int, data: bytes) -> int:
        calls.append(len(data))
        if len(calls) == 1:
            return write(descriptor, bytes(data[:5]))
        raise OSError(28, "no space left")

    return short


def test_a_write_cut_short_leaves_the_log_as_it_was(
    survey: Survey, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = path.stat().st_size
    monkeypatch.setattr(os, "write", _short_writes())
    with pytest.raises(OSError, match="no space left"):
        observe(survey, EMAIL)
    monkeypatch.undo()
    assert path.stat().st_size == size
    assert observe(survey, EMAIL) == 2
    assert replay(path).state.seq == 2


def test_a_failed_write_that_cannot_be_undone_stops_the_survey(
    survey: Survey, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = path.stat().st_size

    def stuck(_descriptor: int, _length: int) -> None:
        raise OSError(5, "read-only file system")

    monkeypatch.setattr(os, "write", _short_writes())
    monkeypatch.setattr(os, "ftruncate", stuck)
    with pytest.raises(OSError, match="no space left"):
        observe(survey, EMAIL)
    monkeypatch.undo()
    assert path.stat().st_size == size + 5
    with pytest.raises(SurveyError, match=r"part of a failed write \(\[Errno 28\] no space left"):
        observe(survey, EMAIL)
    assert path.stat().st_size == size + 5
    survey.close()
    with Survey.open(path) as reopened:
        assert reopened.dropped is not None
        assert path.stat().st_size == size
        assert observe(reopened, EMAIL) == 2


def test_one_process_at_a_time_has_a_log_open(survey: Survey, path: Path) -> None:
    with pytest.raises(LogLockedError, match="is open in another process"):
        Survey.open(path)
    survey.close()
    with Survey.open(path) as reopened:
        assert reopened.state.seq == 1


# Integrity


def test_a_torn_last_line_is_dropped_with_a_note(survey: Survey, path: Path) -> None:
    stream = io.StringIO()
    observe(survey, EMAIL)
    survey.close()
    whole = path.read_bytes()
    with path.open("ab") as handle:
        handle.write(b'{"seq": 3, "type": "fact.obs')
    assert replay(path).dropped is not None
    assert path.stat().st_size > len(whole)
    with progress.reporting(progress.Reporter(stream)), Survey.open(path) as reopened:
        assert reopened.dropped == (
            f"survey log {path}: dropped an incomplete last line of 28 bytes after event 2;"
            " it was never acknowledged"
        )
        assert path.read_bytes() == whole
        assert observe(reopened, EMAIL) == 3
    assert replay(path).state.seq == 3
    assert "dropped an incomplete last line" in stream.getvalue()


def test_a_changed_line_breaks_the_chain_at_the_next(survey: Survey, path: Path) -> None:
    observe(survey, EMAIL, rows=10)
    observe(survey, EMAIL, rows=11)
    survey.close()
    path.write_bytes(path.read_bytes().replace(b'"sampled":10', b'"sampled":12'))
    with pytest.raises(BrokenLogError, match="broken at event 3: its prev hash") as caught:
        replay(path)
    assert caught.value.seq == 3


def test_a_missing_line_breaks_the_sequence(survey: Survey, path: Path) -> None:
    observe(survey, EMAIL)
    observe(survey, EMAIL)
    survey.close()
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([lines[0], lines[1], lines[3]]))
    with pytest.raises(BrokenLogError, match="event 2: the line has sequence number 3"):
        replay(path)


def test_an_unreadable_line_before_the_end_refuses_the_log(survey: Survey, path: Path) -> None:
    observe(survey, EMAIL)
    survey.close()
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([lines[0], b"{not json\n", lines[2]]))
    with pytest.raises(BrokenLogError, match=r"broken at event 1: .*Invalid JSON"):
        Survey.open(path)


def write_log(path: Path, header: Header, events: list[Event]) -> None:
    """Write a log by hand, with a sound chain, whatever the events say."""
    lines = [encode(header)]
    for seq, event in enumerate(events, start=1):
        stamped = event.model_copy(update={"seq": seq, "prev": digest(lines[-1])})
        lines.append(encode(stamped))
    path.write_bytes(b"".join(line + b"\n" for line in lines))


HEADER = Header(
    format_version=1,
    pipeline=SpecName("crm"),
    table_parts=2,
    created_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
)


def test_an_event_the_rules_refuse_refuses_the_log(path: Path) -> None:
    write_log(
        path,
        HEADER,
        [
            SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id),
            DecisionAccepted(actor=ANA, subject=EMAIL, decision=1, reasoning="x"),
        ],
    )
    with pytest.raises(BrokenLogError, match="broken at event 2: the survey has no such decision"):
        replay(path)


@pytest.mark.parametrize(
    ("header", "error", "message"),
    [
        (b'{"format_version": 2, "pipeline": "crm"}', FormatVersionError, "format version 2;"),
        (b'{"pipeline": "crm"}', FormatVersionError, "format version None;"),
        (b'{"format_version": "1"}', FormatVersionError, "format version '1';"),
        (b"[1]", BrokenLogError, "broken at its header: the header is not a JSON object"),
        (
            b'{"format_version": 1}',
            BrokenLogError,
            "broken at its header: pipeline: Field required",
        ),
    ],
)
def test_the_header_names_a_format_this_release_reads(
    path: Path, header: bytes, error: type[SurveyError], message: str
) -> None:
    path.write_bytes(header + b"\n")
    with pytest.raises(error, match=message):
        replay(path)


def test_a_log_with_no_complete_header_is_refused(path: Path) -> None:
    path.write_bytes(b'{"format_version": 1, "pipel')
    with pytest.raises(SurveyError, match="has no complete header"):
        Survey.open(path)


@pytest.mark.usefixtures("survey")
def test_a_survey_is_never_created_over_another(path: Path) -> None:
    with pytest.raises(FileExistsError):
        Survey.create(path, SpecName("crm"), 2)


def test_the_state_takes_events_in_order_only() -> None:
    state = State(HEADER)
    with pytest.raises(RefusedError, match="event 2 follows event 0; expected 1"):
        state.apply(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id, seq=2))


# Sessions


def test_events_need_an_open_session(path: Path) -> None:
    with Survey.create(path, SpecName("crm"), 2) as survey:
        with pytest.raises(RefusedError, match=r"a fact.observed event comes while no session"):
            observe(survey, EMAIL)
        with pytest.raises(RefusedError, match="no session is open to close"):
            survey.append(SessionClosed(actor=ANA))
        with pytest.raises(RefusedError, match=r"a session opens itself; ana@example.com"):
            survey.append(SessionOpened(actor=ANA, mode=SessionMode.REFINE, owner=ANA.id))


def test_only_one_session_is_open_at_once(survey: Survey) -> None:
    opened = when(survey.events[0].at)
    with pytest.raises(RefusedError, match=re.escape(f"opened by ana@example.com at {opened}")):
        survey.append(SessionOpened(actor=SURVEYOR, mode=SessionMode.SURVEY, owner=BEN.id))


def test_a_person_closes_a_session(survey: Survey) -> None:
    for actor in (MAPPER, REFINE):
        with pytest.raises(RefusedError, match="only a person closes a session"):
            survey.append(SessionClosed(actor=actor))
    survey.append(SessionClosed(actor=BEN, reasoning="done for today"))
    assert survey.state.session is None


def test_a_survey_session_closes_itself(path: Path) -> None:
    with Survey.create(path, SpecName("crm"), 2) as survey:
        survey.append(SessionOpened(actor=SURVEYOR, mode=SessionMode.SURVEY, owner=ANA.id))
        survey.append(SessionClosed(actor=SURVEYOR))
        assert survey.state.session is None


# Facts


def test_facts_fit_their_subjects(survey: Survey) -> None:
    survey.append(FactObserved(actor=REFINE, subject=CONTACTS, fact=VolumeFact(rows=5, bytes=None)))
    survey.append(
        FactObserved(
            actor=REFINE,
            subject=EMAIL,
            fact=StructureFact(kind=ColumnKind.TEXT, type="varchar(255)", nullable=True),
        )
    )
    with pytest.raises(RefusedError, match="a structure fact can't be about a table"):
        survey.append(
            FactObserved(
                actor=REFINE,
                subject=CONTACTS,
                fact=StructureFact(kind=ColumnKind.TEXT, type="text", nullable=True),
            )
        )
    with pytest.raises(RefusedError, match="a count fact can't be about a path"):
        survey.append(FactObserved(actor=REFINE, subject=PHONE, fact=CountFact(rows=1)))
    with pytest.raises(RefusedError, match="code/web-app@4f2a1c, a code base revision"):
        survey.append(
            FactObserved(
                actor=REFINE,
                subject=EMAIL,
                fact=CodeUseFact(code=WEB, path="a.rb", use=CodeUse.WRITE),
            )
        )


def test_a_contradicted_fact_stays_in_the_history(survey: Survey) -> None:
    old = observe(survey, EMAIL, rows=10)
    new = observe(survey, EMAIL, rows=20)
    survey.append(FactContradicted(actor=REFINE, subject=EMAIL, fact=old, by=new))
    assert survey.state.facts[old].contradicted == 4
    record = survey.state.subject(EMAIL)
    assert record is not None
    assert record.facts == [old, new]
    assert record.version == 4
    with pytest.raises(RefusedError, match=r"fact on .* was already contradicted"):
        survey.append(FactContradicted(actor=REFINE, subject=EMAIL, fact=old))
    with pytest.raises(RefusedError, match="the survey has no such fact"):
        survey.append(FactContradicted(actor=REFINE, subject=EMAIL, fact=new, by=1))
    with pytest.raises(RefusedError, match=r"names crm.contacts, but the .* fact on"):
        survey.append(FactContradicted(actor=REFINE, subject=CONTACTS, fact=new))
    survey.append(FactContradicted(actor=ANA, subject=EMAIL, fact=new, reasoning="stale data"))
    assert survey.state.facts[new].contradicted == 5


def test_a_fact_can_move_to_another_subject(survey: Survey) -> None:
    other = ColumnKey(CONTACTS, ColumnName("email2"))
    fact = observe(survey, EMAIL)
    moved = survey.append(FactRemapped(actor=ANA, subject=other, fact=fact)).seq
    assert survey.state.facts[fact].subject == other
    old = survey.state.subject(EMAIL)
    new = survey.state.subject(other)
    assert old is not None
    assert new is not None
    assert old.facts == []
    assert old.version == moved
    assert new.facts == [fact]
    assert new.version == moved
    with pytest.raises(RefusedError, match=r"is already filed under crm.contacts.email2"):
        survey.append(FactRemapped(actor=ANA, subject=other, fact=fact))
    with pytest.raises(RefusedError, match="a shape fact can't be about a table"):
        survey.append(FactRemapped(actor=ANA, subject=CONTACTS, fact=fact))


# Renames


def test_a_renamed_table_keeps_its_history(survey: Survey) -> None:
    table_fact = observe(survey, CONTACTS)
    column_fact = observe(survey, EMAIL)
    decision = propose(survey, EMAIL, FAKE_EMAIL, rests_on=(column_fact,))
    accept(survey, EMAIL, decision)
    question = survey.append(QuestionAsked(actor=ANA, subject=EMAIL, question="Why?")).seq
    renamed = survey.append(
        SubjectRenamed(actor=ANA, subject=PEOPLE, old=CONTACTS, reasoning="renamed in v2")
    ).seq
    moved = ColumnKey(PEOPLE, ColumnName("email"))
    state = survey.state
    assert state.resolve(CONTACTS) == PEOPLE
    assert state.resolve(EMAIL) == moved
    assert state.subject(EMAIL) is state.subject(moved)
    assert CONTACTS not in state.subjects
    people = state.subject(PEOPLE)
    assert people is not None
    assert people.aliases == [CONTACTS]
    assert people.facts == [table_fact]
    assert people.version == renamed
    column = state.subject(moved)
    assert column is not None
    assert column.aliases == [EMAIL]
    assert state.facts[column_fact].subject == moved
    assert state.questions[question].subject == moved
    current = state.decision(EMAIL, Channel.HANDLING)
    assert current is not None
    assert current.subject == moved
    later = observe(survey, EMAIL)
    assert column.facts == [column_fact, later]


def test_renames_compose(survey: Survey) -> None:
    observe(survey, EMAIL)
    mail = ColumnKey(CONTACTS, ColumnName("mail"))
    survey.append(SubjectRenamed(actor=ANA, subject=mail, old=EMAIL))
    survey.append(SubjectRenamed(actor=ANA, subject=PEOPLE, old=CONTACTS))
    final = ColumnKey(PEOPLE, ColumnName("mail"))
    state = survey.state
    assert state.resolve(EMAIL) == final
    assert state.resolve(mail) == final
    assert state.resolve(ColumnKey(PEOPLE, ColumnName("email"))) == final
    assert state.resolve(PathKey(EMAIL, "$.x")) == PathKey(final, "$.x")
    assert state.resolve(ColumnKey(CONTACTS, ColumnName("name"))) == ColumnKey(
        PEOPLE, ColumnName("name")
    )
    record = state.subject(final)
    assert record is not None
    assert record.aliases == [EMAIL, mail]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (CONTACTS, EMAIL, "a rename keeps a subject's kind"),
        (WEB, CodeKey("web-app", "9"), "code.updated"),
        (EMAIL, ColumnKey(LEADS, ColumnName("payload")), "already has history"),
        (EMAIL, PAYLOAD, "already has history"),
        (CONTACTS, LEADS, "already has history"),
    ],
)
def test_renames_that_would_lose_history_are_refused(
    survey: Survey, old: SubjectKey, new: SubjectKey, message: str
) -> None:
    observe(survey, PAYLOAD)
    with pytest.raises(RefusedError, match=message):
        survey.append(SubjectRenamed(actor=ANA, subject=new, old=old))


def test_an_old_name_is_not_renamed_again(survey: Survey) -> None:
    survey.append(SubjectRenamed(actor=ANA, subject=PEOPLE, old=CONTACTS))
    with pytest.raises(RefusedError, match=r"crm.contacts was renamed crm.people; rename that"):
        survey.append(SubjectRenamed(actor=ANA, subject=LEADS, old=CONTACTS))


def test_a_name_that_is_only_an_alias_can_be_used_again(survey: Survey) -> None:
    fact = observe(survey, EMAIL)
    survey.append(SubjectRenamed(actor=ANA, subject=PEOPLE, old=CONTACTS))
    survey.append(SubjectRenamed(actor=ANA, subject=CONTACTS, old=PEOPLE))
    state = survey.state
    assert state.resolve(CONTACTS) == CONTACTS
    assert state.resolve(PEOPLE) == CONTACTS
    assert state.resolve(EMAIL) == EMAIL
    assert state.facts[fact].subject == EMAIL
    record = state.subject(CONTACTS)
    assert record is not None
    assert record.aliases == [CONTACTS, PEOPLE]
    assert state.aliases == {PEOPLE: CONTACTS}


def test_reusing_a_name_drops_the_aliases_under_it(survey: Survey) -> None:
    old = TableKey(("crm", "old"))
    moved = ColumnKey(LEADS, ColumnName("z"))
    observe(survey, ColumnKey(PEOPLE, ColumnName("x")))
    old_x = observe(survey, ColumnKey(old, ColumnName("x")))
    survey.append(SubjectRenamed(actor=ANA, subject=moved, old=ColumnKey(PEOPLE, ColumnName("x"))))
    survey.append(SubjectRenamed(actor=ANA, subject=PEOPLE, old=old))
    state = survey.state
    assert state.resolve(ColumnKey(old, ColumnName("x"))) == ColumnKey(PEOPLE, ColumnName("x"))
    assert state.facts[old_x].subject == ColumnKey(PEOPLE, ColumnName("x"))
    assert observe(survey, ColumnKey(old, ColumnName("x"))) in (
        state.subjects[ColumnKey(PEOPLE, ColumnName("x"))].facts
    )
    assert state.resolve(moved) == moved


# Decisions


def test_a_decision_goes_from_proposed_to_accepted_to_superseded(survey: Survey) -> None:
    fact = observe(survey, EMAIL)
    first = propose(survey, EMAIL, HASHED, rests_on=(fact,))
    state = survey.state
    assert [record.id for record in state.proposed()] == [first]
    survey.append(
        DecisionAmended(
            actor=MAPPER,
            subject=EMAIL,
            decision=first,
            choice=FAKE_EMAIL,
            rests_on=(fact,),
            reasoning="a fake keeps the shape",
        )
    )
    accept(survey, EMAIL, first, actor=REFINE)
    record = state.decisions[first]
    assert record.status is DecisionStatus.ACCEPTED
    assert record.choice == FAKE_EMAIL
    assert not record.reviewed
    assert state.unresolved().unreviewed == 1
    with pytest.raises(
        RefusedError, match="is already accepted; accepting it again needs it stale"
    ):
        accept(survey, EMAIL, first, actor=REFINE)
    accept(survey, EMAIL, first, actor=BEN)
    assert state.decisions[first].reviewed
    assert state.unresolved().unreviewed == 0
    second = propose(survey, EMAIL, HASHED, rests_on=(first,))
    with pytest.raises(
        RefusedError, match=r"crm.contacts.email already has a handling: .* supersedes it first"
    ):
        accept(survey, EMAIL, second)
    survey.append(
        DecisionSuperseded(
            actor=ANA, subject=EMAIL, decision=first, by=second, reasoning="hash joins"
        )
    )
    replaced = state.decisions[first]
    assert replaced.status is DecisionStatus.SUPERSEDED
    assert replaced.superseded_by == second
    assert state.decision(EMAIL, Channel.HANDLING) is None
    accept(survey, EMAIL, second)
    assert [decision.id for decision in state.accepted(Channel.HANDLING)] == [second]
    assert state.accepted(Channel.SIZES) == []
    assert state.decisions[second].reviewed
    assert state.unresolved().proposed == 0


def test_stale_flags_follow_what_a_decision_rests_on(survey: Survey) -> None:
    fact = observe(survey, EMAIL)
    decision = propose(survey, EMAIL, FAKE_EMAIL, rests_on=(fact,))
    accept(survey, EMAIL, decision)
    newer = observe(survey, EMAIL)
    survey.append(FactContradicted(actor=REFINE, subject=EMAIL, fact=fact, by=newer))
    assert [record.id for record in survey.state.dependents(fact)] == [decision]
    with pytest.raises(
        RefusedError, match="is already accepted; accepting it again needs it stale"
    ):
        accept(survey, EMAIL, decision)
    survey.append(
        DecisionFlaggedStale(
            actor=REFINE, subject=EMAIL, decision=decision, cause=fact, reasoning="contradicted"
        )
    )
    assert survey.state.unresolved().stale == 1
    assert [record.id for record in survey.state.stale()] == [decision]
    with pytest.raises(RefusedError, match="already stale because of it"):
        survey.append(
            DecisionFlaggedStale(
                actor=REFINE, subject=EMAIL, decision=decision, cause=fact, reasoning="again"
            )
        )
    with pytest.raises(RefusedError, match="doesn't rest on what changed"):
        survey.append(
            DecisionFlaggedStale(
                actor=REFINE, subject=EMAIL, decision=decision, cause=newer, reasoning="no"
            )
        )
    accept(survey, EMAIL, decision)
    assert survey.state.decisions[decision].stale == ()
    assert survey.state.unresolved().stale == 0


def test_a_rejected_decision_is_done(survey: Survey) -> None:
    decision = propose(survey, CONTACTS, DispositionChoice(disposition=Disposition.EXCLUDE))
    survey.append(DecisionRejected(actor=BEN, subject=CONTACTS, decision=decision, reasoning="no"))
    record = survey.state.decisions[decision]
    assert record.status is DecisionStatus.REJECTED
    assert record.decided_by == BEN
    for event, message in (
        (
            DecisionAccepted(actor=ANA, subject=CONTACTS, decision=decision, reasoning="x"),
            "is rejected; it can't be accepted",
        ),
        (
            DecisionRejected(actor=ANA, subject=CONTACTS, decision=decision, reasoning="x"),
            "only a proposed decision can be rejected",
        ),
        (
            DecisionSuperseded(actor=ANA, subject=CONTACTS, decision=decision, reasoning="x"),
            "only an accepted decision can be superseded",
        ),
        (
            DecisionAmended(
                actor=ANA,
                subject=CONTACTS,
                decision=decision,
                choice=DispositionChoice(disposition=Disposition.KEEP),
                reasoning="x",
            ),
            "only a proposed decision can be amended",
        ),
        (
            DecisionFlaggedStale(
                actor=ANA, subject=CONTACTS, decision=decision, cause=1, reasoning="x"
            ),
            "only a live decision can be stale",
        ),
    ):
        with pytest.raises(RefusedError, match=message):
            survey.append(event)


def test_agents_propose_and_people_decide(survey: Survey) -> None:
    decision = propose(survey, EMAIL, FAKE_EMAIL)
    for event, verb in (
        (DecisionAccepted(actor=MAPPER, subject=EMAIL, decision=decision, reasoning="x"), "accept"),
        (DecisionRejected(actor=MAPPER, subject=EMAIL, decision=decision, reasoning="x"), "reject"),
        (
            DecisionSuperseded(actor=MAPPER, subject=EMAIL, decision=decision, reasoning="x"),
            "supersede",
        ),
    ):
        with pytest.raises(RefusedError, match=f"agent mapper can't {verb} a decision"):
            survey.append(event)


def test_an_unknown_actor_only_proposes(survey: Survey) -> None:
    someone = Actor(id="unknown", kind=ActorKind.UNKNOWN)
    decision = propose(survey, EMAIL, FAKE_EMAIL, actor=someone)
    with pytest.raises(RefusedError, match="unknown unknown can't accept a decision"):
        accept(survey, EMAIL, decision, actor=someone)
    accept(survey, EMAIL, decision)


@pytest.mark.parametrize(
    ("subject", "choice", "message"),
    [
        (
            EMAIL,
            DispositionChoice(disposition=Disposition.KEEP),
            "a disposition decision can't be about a column",
        ),
        (CONTACTS, FAKE_EMAIL, "a handling decision can't be about a table"),
        (CONTACTS, SizesChoice(), "a sizes decision can't be about a table"),
        (PHONE, RelationsChoice(), "a relations decision can't be about a path"),
        (
            PHONE,
            HandlingChoice(method=Method.EXPRESSION, rule=ExpressionRule(expression="'x'")),
            "an expression rewrites a column",
        ),
        (
            PHONE,
            HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.EMAIL, unique=True)),
            "unique applies to whole columns",
        ),
        (
            PHONE,
            HandlingChoice(
                method=Method.SHORTEN, rule=ShortenRule(shorten=ShortenOptions(characters=9))
            ),
            "shorten applies to whole columns",
        ),
        (
            PHONE,
            HandlingChoice(
                method=Method.SCRUB,
                rule=ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=ShortenOptions(characters=9)),
            ),
            "shorten applies to whole columns",
        ),
    ],
)
def test_choices_fit_their_subjects(
    survey: Survey, subject: SubjectKey, choice: Choice, message: str
) -> None:
    with pytest.raises(RefusedError, match=message):
        propose(survey, subject, choice)


def test_every_channel_takes_a_decision(survey: Survey) -> None:
    propose(survey, SizeKey("qa"), SizesChoice(extends="dev", seeds={"contacts": "id < 100"}))
    propose(survey, CONTACTS, DispositionChoice(disposition=Disposition.STRUCTURE_ONLY))
    propose(survey, PHONE, HandlingChoice(method=Method.FALSE_ALARM))
    propose(survey, EMAIL, RelationsChoice(parent=PAYLOAD, when="kind = 'lead'"))
    assert len(survey.state.proposed()) == 4


def test_decisions_rest_on_facts_and_decisions_only(survey: Survey) -> None:
    question = survey.append(QuestionAsked(actor=ANA, question="Anything?")).seq
    with pytest.raises(RefusedError, match="rests on something that is neither a fact nor"):
        propose(survey, EMAIL, FAKE_EMAIL, rests_on=(question,))


def test_amendments_stay_on_their_channel_and_subject(survey: Survey) -> None:
    decision = propose(survey, EMAIL, FAKE_EMAIL)
    with pytest.raises(RefusedError, match="is on handling, not relations"):
        survey.append(
            DecisionAmended(
                actor=ANA, subject=EMAIL, decision=decision, choice=RelationsChoice(), reasoning="x"
            )
        )
    with pytest.raises(RefusedError, match=r"names crm.leads, but the .* decision on"):
        survey.append(DecisionAccepted(actor=ANA, subject=LEADS, decision=decision, reasoning="x"))


def test_a_decision_is_superseded_only_by_a_live_rival(survey: Survey) -> None:
    first = propose(survey, EMAIL, FAKE_EMAIL)
    accept(survey, EMAIL, first)
    other = propose(survey, EMAIL, RelationsChoice())
    for by in (first, other, 99):
        with pytest.raises(RefusedError, match=r"is not a live decision on crm.contacts.email"):
            survey.append(
                DecisionSuperseded(actor=ANA, subject=EMAIL, decision=first, by=by, reasoning="x")
            )
    survey.append(DecisionSuperseded(actor=ANA, subject=EMAIL, decision=first, reasoning="gone"))
    assert survey.state.decisions[first].superseded_by is None


# Questions, code, evidence and renders


def test_questions_are_answered_or_withdrawn(survey: Survey) -> None:
    fact = observe(survey, EMAIL)
    asked = survey.append(
        QuestionAsked(actor=MAPPER, subject=EMAIL, question="Real?", to=ANA.id, about=(fact,))
    ).seq
    other = survey.append(QuestionAsked(actor=MAPPER, question="Sizes?")).seq
    assert [record.id for record in survey.state.open_questions()] == [asked, other]
    survey.append(QuestionAnswered(actor=ANA, subject=EMAIL, question=asked, answer="Fake."))
    survey.append(QuestionWithdrawn(actor=MAPPER, question=other))
    record = survey.state.questions[asked]
    assert record.status is QuestionStatus.ANSWERED
    assert record.answer == "Fake."
    assert survey.state.questions[other].status is QuestionStatus.WITHDRAWN
    with pytest.raises(RefusedError, match=r"question .* is withdrawn, not open"):
        survey.append(QuestionAnswered(actor=ANA, question=other, answer="x"))
    with pytest.raises(RefusedError, match="the survey has no such question"):
        survey.append(QuestionWithdrawn(actor=ANA, question=7))
    with pytest.raises(RefusedError, match="asks about something that is not a fact"):
        survey.append(QuestionAsked(actor=ANA, question="?", about=(70,)))


def test_code_bases_move_from_revision_to_revision(survey: Survey) -> None:
    survey.append(CodeAdded(actor=ANA, subject=WEB))
    newer = CodeKey("web-app", "9b3e77")
    survey.append(CodeUpdated(actor=ANA, subject=newer, previous="4f2a1c"))
    assert survey.state.code == {"web-app": "9b3e77"}
    assert survey.state.revisions == {WEB, newer}
    for event, message in (
        (CodeAdded(actor=ANA, subject=newer), "already in the survey, at 9b3e77"),
        (CodeUpdated(actor=ANA, subject=newer, previous="9b3e77"), "can't move from 9b3e77"),
        (CodeUpdated(actor=ANA, subject=WEB, previous="1111"), "can't move from 1111"),
        (CodeAdded(actor=ANA, subject=CONTACTS), "is about a code base, not crm.contacts"),
        (CodeRemoved(actor=ANA, subject=WEB), "at 9b3e77, not at 4f2a1c"),
        (CodeRemoved(actor=ANA, subject=CodeKey("jobs", "1")), "is not in the survey, not at 1"),
    ):
        with pytest.raises(RefusedError, match=message):
            survey.append(event)
    survey.append(CodeRemoved(actor=ANA, subject=newer))
    assert survey.state.code == {}


def test_evidence_points_at_what_the_survey_knows(survey: Survey) -> None:
    fact = observe(survey, EMAIL)
    survey.append(CodeAdded(actor=ANA, subject=WEB))
    propose(survey, EMAIL, HandlingChoice(method=Method.FALSE_ALARM), rests_on=(fact,))
    survey.append(
        DecisionProposed(
            actor=MAPPER,
            subject=CONTACTS,
            choice=DispositionChoice(disposition=Disposition.KEEP),
            reasoning="used everywhere",
            evidence=(
                EventEvidence(event=fact),
                CodeEvidence(code=WEB, path="app/models/contact.rb", line=3),
                ScanEvidence(scan=Signal.EMAIL, found=2),
            ),
        )
    )
    assert len(survey.state.decisions[survey.state.seq].evidence) == 3
    with pytest.raises(RefusedError, match="cites an event that isn't in the log yet"):
        survey.append(QuestionAsked(actor=ANA, question="?", evidence=(EventEvidence(event=90),)))
    # An agent cites code it read itself, which the survey never heard of.
    evidence = (CodeEvidence(code=CodeKey("other", "1"), path="x"),)
    survey.append(QuestionAsked(actor=ANA, question="?", evidence=evidence))


def test_renders_are_recorded_per_spec(survey: Survey) -> None:
    digest_ = FileDigest("sha256:" + "0" * 64)
    survey.append(SpecRendered(actor=REFINE, spec=SpecName("crm-qa"), digest=digest_))
    assert survey.state.rendered[SpecName("crm-qa")].digest == digest_


def test_verdicts_are_facts(survey: Survey) -> None:
    survey.append(
        FactObserved(
            actor=REFINE,
            subject=PHONE,
            fact=VerdictFact(
                kind=Judged.PHONE_NUMBER, confidence=0.9, agreed=3, calls=3, model="judge"
            ),
        )
    )
    record = survey.state.subject(PHONE)
    assert record is not None
    assert record.facts == [2]


# Replay speed


def test_replay_of_tens_of_thousands_of_events_takes_about_a_second(path: Path) -> None:
    events: list[Event] = [SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id)]
    columns = [
        ColumnKey(TableKey(("crm", f"table_{table}")), ColumnName(f"column_{column}"))
        for table in range(300)
        for column in range(10)
    ]
    for column in columns:
        seq = len(events) + 2
        events.extend(
            [
                FactObserved(
                    actor=REFINE,
                    subject=column,
                    fact=ShapeFact(sampled=100, nulls=3, shortest=1, longest=40),
                    reasoning="profiled",
                ),
                FactObserved(
                    actor=REFINE,
                    subject=column,
                    fact=VerdictFact(
                        kind=Judged.NONE, confidence=0.8, agreed=2, calls=3, model="judge"
                    ),
                ),
                FactObserved(
                    actor=REFINE,
                    subject=column,
                    fact=StructureFact(kind=ColumnKind.TEXT, type="varchar(64)", nullable=True),
                ),
                DecisionProposed(
                    actor=MAPPER,
                    subject=column,
                    choice=FAKE_EMAIL,
                    rests_on=(seq - 1, seq),
                    reasoning="names an email address",
                    evidence=(EventEvidence(event=seq),),
                ),
                DecisionAmended(
                    actor=MAPPER,
                    subject=column,
                    decision=seq + 2,
                    choice=HASHED,
                    rests_on=(seq - 1, seq),
                    reasoning="a hash keeps joins",
                ),
                DecisionAccepted(actor=ANA, subject=column, decision=seq + 2, reasoning="agreed"),
                QuestionAsked(actor=MAPPER, subject=column, question="Is it used?"),
                QuestionAnswered(actor=ANA, subject=column, question=seq + 5, answer="Yes."),
                FactContradicted(actor=REFINE, subject=column, fact=seq - 1, by=seq),
                DecisionFlaggedStale(
                    actor=REFINE,
                    subject=column,
                    decision=seq + 2,
                    cause=seq - 1,
                    reasoning="changed",
                ),
            ]
        )
    write_log(path, HEADER, events)
    started = time.perf_counter()
    done = replay(path)
    took = time.perf_counter() - started
    assert done.state.seq == len(events) == 30001
    assert len(done.state.subjects) == 3000
    assert done.state.unresolved().stale == 3000
    # About a second on a laptop; the bound leaves room for a slow CI runner.
    assert took < 10, f"replaying {len(events)} events took {took:.1f}s"
