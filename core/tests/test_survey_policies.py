# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Policies: a rule a person accepts once, which decides every subject it selects."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from test_survey_serve import served
from test_survey_session import ANA, MAPPER, NEW, Rows, accept, note, version

from datadouble.catalog import ColumnKind
from datadouble.classify import Judged
from datadouble.names import ColumnName
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
)
from datadouble.survey.drift import UNKNOWN
from datadouble.survey.keys import (
    ColumnKey,
    PathKey,
    PolicyKey,
    SizeKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
    parse_key,
)
from datadouble.survey.log import EVENTS, Survey, replay
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    Choice,
    DecisionAccepted,
    DecisionProposed,
    DecisionStatus,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    EventEvidence,
    FactObserved,
    HandlingChoice,
    Method,
    PolicyChoice,
    QuestionAsked,
    Selector,
    ShapeFact,
    SizesChoice,
    StructureFact,
    VerdictFact,
    VolumeFact,
)
from datadouble.survey.policy import candidates, held, preview, selects, verdict
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import ACTOR, Caller, Propose, Refine, Supersede
from datadouble.survey.state import RefusedError, SurveyError, policy_actor

CONTACTS = TableKey(("crm", "contacts"))
STAFF = TableKey(("crm", "staff"))
TEMP = TableKey(("crm", "temp_log"))
FIRST = ColumnKey(CONTACTS, ColumnName("first_name"))
LAST = ColumnKey(CONTACTS, ColumnName("last_name"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
STAFF_NAME = ColumnKey(STAFF, ColumnName("full_name"))
PAYLOAD = ColumnKey(CONTACTS, ColumnName("payload"))
PAYLOAD_NAME = PathKey(PAYLOAD, "$.name")
NAMES = PolicyKey("staff-names")
SCRATCH = PolicyKey("scratch")

KEEP_REAL = HandlingChoice(method=Method.KEEP_REAL)
FAKE_NAME = HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.NAME))
EXCLUDE = DispositionChoice(disposition=Disposition.EXCLUDE)
SESSION = Caller(ACTOR)


def keep_staff_names(**selector: object) -> PolicyChoice:
    return PolicyChoice.model_validate(
        {
            "channel": "policy",
            "statement": "Staff names stay real: they are public on the company site.",
            "selector": selector or {"columns": ("*_name",)},
            "decides": KEEP_REAL,
        }
    )


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows())
    yield started
    started.stop()


def column(refine: Refine, key: ColumnKey) -> int:
    fact = StructureFact(kind=ColumnKind.TEXT, type="text", nullable=True)
    return refine.record(FactObserved(actor=ACTOR, subject=key, fact=fact)).seq


def judged(refine: Refine, key: SubjectKey, kind: Judged) -> int:
    fact = VerdictFact(kind=kind, confidence=0.9, agreed=3, calls=3, model="judge")
    return refine.record(FactObserved(actor=ACTOR, subject=key, fact=fact), contradict=True).seq


def propose(refine: Refine, subject: SubjectKey, choice: Choice, caller: Caller = MAPPER) -> int:
    request = Propose(
        subject=subject,
        choice=choice,
        reasoning="one rule for all of them",
        if_version=version(refine, subject),
    )
    return refine.propose(caller, request).event.seq


def adopt(refine: Refine, key: PolicyKey, choice: PolicyChoice) -> int:
    """Propose a policy as an agent, and accept it as a person."""
    decision = propose(refine, key, choice)
    accept(refine, decision)
    return decision


@contextmanager
def api(refine: Refine) -> Generator[httpx.Client]:
    with served(application(refine, AsOwner(refine))) as client:
        yield client


def current(refine: Refine, key: SubjectKey, channel: Channel = Channel.HANDLING) -> int | None:
    found = refine.state.decision(key, channel)
    return None if found is None else found.id


# Keys and choices


def test_a_policy_key_names_the_policy() -> None:
    assert str(NAMES) == "policy/staff-names"
    assert parse_key("policy/staff-names", 2) == NAMES
    with pytest.raises(SubjectKeyError):
        parse_key("policy/Staff Names", 2)


def test_a_policy_selects_something_and_decides_what_it_can_select() -> None:
    with pytest.raises(ValidationError, match="empty one selects all"):
        PolicyChoice.model_validate_json(
            '{"statement":"x","selector":{},"decides":{"channel":"handling","method":"null"}}'
        )
    with pytest.raises(ValidationError, match="by key only"):
        PolicyChoice.model_validate_json(
            '{"statement":"x","selector":{"columns":["id"]},'
            '"decides":{"channel":"disposition","disposition":"exclude"}}'
        )
    with pytest.raises(ValidationError, match="takes no where"):
        PolicyChoice.model_validate_json(
            '{"statement":"x","selector":{"columns":["id"]},"decides":{"channel":"handling",'
            '"method":"expression","rule":{"expression":"1"},"where":"id > 1"}}'
        )


def test_a_policy_actor_is_named_for_its_policy() -> None:
    assert policy_actor(NAMES) == Actor(id="policy/staff-names", kind=ActorKind.POLICY)
    with pytest.raises(ValidationError, match="policy/ exactly when"):
        Actor(id="policy/x", kind=ActorKind.HUMAN)
    with pytest.raises(ValidationError, match="policy/ exactly when"):
        Actor(id="x", kind=ActorKind.POLICY)
    with pytest.raises(ValidationError, match="no model"):
        Actor(id="policy/x", kind=ActorKind.POLICY, model="m")


# Accepting a policy


def test_accepting_a_policy_decides_every_subject_it_selects(refine: Refine) -> None:
    for key in (FIRST, LAST, EMAIL, STAFF_NAME):
        column(refine, key)
    mine = propose(refine, LAST, FAKE_NAME, caller=ANA)
    decision = propose(refine, NAMES, keep_staff_names())
    # Only a person accepts a policy.
    with pytest.raises(RefusedError, match="agents propose, and people decide"):
        refine.accept(MAPPER, decision, note(refine, NAMES))
    with pytest.raises(RefusedError, match="only a person accepts a policy"):
        refine.accept(SESSION, decision, note(refine, NAMES))
    written = refine.accept(ANA, decision, note(refine, NAMES))
    state = refine.state
    for key in (FIRST, STAFF_NAME):
        record = state.decision(key, Channel.HANDLING)
        assert record is not None
        assert record.choice == KEEP_REAL
        assert record.decided_by == policy_actor(NAMES)
        assert record.policy == NAMES
        assert record.reviewed
        assert record.rests_on == (decision,)
        assert record.evidence == (EventEvidence(event=decision),)
        assert (record.reasoning or "").startswith("Staff names stay real")
    # A person's own proposal keeps the column out of the policy's hands.
    assert current(refine, LAST) is None
    assert state.decisions[mine].status is DecisionStatus.PROPOSED
    assert current(refine, EMAIL) is None
    assert [type(e) for e in written.also] == [DecisionProposed, DecisionAccepted] * 2
    assert state.unresolved().unreviewed == 0


def test_a_policy_decides_subjects_that_come_to_match_it(refine: Refine) -> None:
    adopt(refine, NAMES, keep_staff_names(columns=("*name*",), verdicts=(Judged.PERSON,)))
    column(refine, FIRST)
    assert current(refine, FIRST) is None
    assert (
        preview(
            refine.state, refine.state.decisions[refine.policies()[0][0].id], case_sensitive=False
        ).matches
        == ()
    )
    verdict = judged(refine, FIRST, Judged.PERSON)
    record = refine.state.decision(FIRST, Channel.HANDLING)
    assert record is not None
    assert record.rests_on[1:] == (verdict,)
    # The same verdict again changes nothing; a newer one decides again on its ground.
    first = record.id
    judged(refine, FIRST, Judged.PERSON)
    assert current(refine, FIRST) == first
    again = VerdictFact(kind=Judged.PERSON, confidence=0.7, agreed=2, calls=3, model="judge")
    newer = refine.record(FactObserved(actor=ACTOR, subject=FIRST, fact=again), contradict=True)
    record = refine.state.decision(FIRST, Channel.HANDLING)
    assert record is not None
    assert record.id != first
    assert record.rests_on[1:] == (newer.seq,)
    assert refine.state.decisions[first].status is DecisionStatus.SUPERSEDED
    # A verdict that no longer fits leaves the decision for a person, flagged stale.
    judged(refine, FIRST, Judged.EMAIL)
    assert refine.state.decisions[record.id].stale


def test_a_policy_decides_tables_by_their_keys(refine: Refine) -> None:
    column(refine, ColumnKey(TEMP, ColumnName("id")))
    column(refine, EMAIL)
    choice = PolicyChoice(
        statement="Scratch tables hold nothing a copy needs.",
        selector=Selector(subjects=("crm.temp_*",)),
        decides=EXCLUDE,
    )
    adopt(refine, SCRATCH, choice)
    assert current(refine, TEMP, Channel.DISPOSITION) is not None
    assert current(refine, CONTACTS, Channel.DISPOSITION) is None
    later = TableKey(("crm", "temp_2027"))
    column(refine, ColumnKey(later, ColumnName("id")))
    assert current(refine, later, Channel.DISPOSITION) is not None
    # A fact about the table itself, such as its volume, counts as well.
    counted = TableKey(("crm", "temp_counts"))
    refine.record(FactObserved(actor=ACTOR, subject=counted, fact=VolumeFact(rows=10)))
    assert current(refine, counted, Channel.DISPOSITION) is not None
    nested = TableKey(("crm", "temp_docs"))
    inside = PathKey(ColumnKey(nested, ColumnName("body")), "$.title")
    refine.record(FactObserved(actor=ACTOR, subject=inside, fact=ShapeFact(sampled=1, nulls=0)))
    assert current(refine, nested, Channel.DISPOSITION) is not None


def test_a_policy_leaves_json_paths_its_rule_cant_decide(refine: Refine) -> None:
    column(refine, PAYLOAD)
    refine.record(
        FactObserved(
            actor=ACTOR,
            subject=PAYLOAD_NAME,
            fact=VerdictFact(kind=Judged.PERSON, confidence=1, agreed=1, calls=1, model="judge"),
        )
    )
    choice = PolicyChoice(
        statement="Payloads are rewritten whole.",
        selector=Selector(subjects=("crm.contacts.payload*",)),
        decides=HandlingChoice(method=Method.EXPRESSION, rule=ExpressionRule(expression="'{}'")),
    )
    unique = PolicyChoice(
        statement="Names are unique fakes.",
        selector=Selector(columns=("payload",)),
        decides=HandlingChoice(
            method=Method.FAKE, rule=FakerRule(faker=FakerKind.NAME, unique=True)
        ),
    )
    state = refine.state
    shorter = PolicyChoice(
        statement="Payloads keep their start.",
        selector=Selector(columns=("payload",)),
        decides=HandlingChoice(
            method=Method.SHORTEN, rule=ShortenRule(shorten=ShortenOptions(characters=80))
        ),
    )
    for each in (choice, unique, shorter):
        assert selects(state, each, PAYLOAD, case_sensitive=False) is not None
        assert selects(state, each, PAYLOAD_NAME, case_sensitive=False) is None
    kept = keep_staff_names(columns=("PAYLOAD",))
    assert selects(state, kept, PAYLOAD_NAME, case_sensitive=False) is not None
    assert selects(state, kept, PAYLOAD_NAME, case_sensitive=True) is None
    assert selects(state, kept, CONTACTS, case_sensitive=False) is None
    assert (
        selects(state, keep_staff_names(subjects=("x.*",)), PAYLOAD, case_sensitive=False) is None
    )
    assert list(candidates(state, choice)) == [PAYLOAD, PAYLOAD_NAME]


def test_a_policy_gives_a_column_or_its_paths_a_rule_never_both(refine: Refine) -> None:
    column(refine, PAYLOAD)
    judged(refine, PAYLOAD_NAME, Judged.PERSON)
    both = PolicyChoice(
        statement="Payload names are fakes.",
        selector=Selector(subjects=("crm.contacts.payload*",)),
        decides=FAKE_NAME,
    )
    assert list(candidates(refine.state, both)) == [PAYLOAD, PAYLOAD_NAME]
    adopt(refine, PolicyKey("payload-names"), both)
    # The column takes the rule first; its path is left alone, as a spec can't hold both.
    assert current(refine, PAYLOAD) is not None
    assert current(refine, PAYLOAD_NAME) is None


def test_a_policy_decides_over_what_a_specs_silence_kept(refine: Refine) -> None:
    for key in (FIRST, LAST):
        column(refine, key)
    survey = refine.survey
    owner = ANA.actor
    for key, choice in ((FIRST, KEEP_REAL), (LAST, FAKE_NAME)):
        seq = survey.append(
            DecisionProposed(actor=UNKNOWN, subject=key, choice=choice, reasoning="the spec")
        ).seq
        survey.append(DecisionAccepted(actor=owner, subject=key, decision=seq, reasoning="ok"))
    fakes = PolicyChoice(
        statement="Every name is faked.", selector=Selector(columns=("*_name",)), decides=FAKE_NAME
    )
    adopt(refine, NAMES, fakes)
    first = refine.state.decision(FIRST, Channel.HANDLING)
    last = refine.state.decision(LAST, Channel.HANDLING)
    assert first is not None
    assert first.policy == NAMES
    assert last is not None
    assert last.policy is None


def cut_to(characters: int) -> HandlingChoice:
    rule = ShortenRule(shorten=ShortenOptions(characters=characters))
    return HandlingChoice(method=Method.SHORTEN, rule=rule)


def scrub(characters: int | None = None) -> HandlingChoice:
    cut = None if characters is None else ShortenOptions(characters=characters)
    rule = ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=cut)
    return HandlingChoice(method=Method.SCRUB, rule=rule)


def from_the_spec(refine: Refine, key: SubjectKey, choice: Choice) -> int:
    """A decision the owner adopted from a spec file."""
    survey = refine.survey
    seq = survey.append(
        DecisionProposed(actor=UNKNOWN, subject=key, choice=choice, reasoning="the spec")
    ).seq
    survey.append(DecisionAccepted(actor=ANA.actor, subject=key, decision=seq, reasoning="ok"))
    return seq


def people(decides: HandlingChoice, *kinds: Judged) -> PolicyChoice:
    return PolicyChoice(
        statement="People are protected",
        selector=Selector(verdicts=kinds or (Judged.PERSON,)),
        decides=decides,
    )


def handled(refine: Refine, key: SubjectKey) -> tuple[Choice, PolicyKey | None] | None:
    found = refine.state.decision(key, Channel.HANDLING)
    return None if found is None else (found.choice, found.policy)


@pytest.mark.parametrize(
    ("decides", "becomes"),
    [
        # A scrub keeps the cut the spec asked for; any other rule replaces it.
        (scrub(), scrub(80)),
        (scrub(20), scrub(20)),
        (FAKE_NAME, FAKE_NAME),
    ],
)
def test_a_policy_that_anonymizes_decides_over_a_specs_cut(
    refine: Refine, decides: HandlingChoice, becomes: HandlingChoice
) -> None:
    column(refine, FIRST)
    judged(refine, FIRST, Judged.PERSON)
    from_the_spec(refine, FIRST, cut_to(80))
    adopt(refine, NAMES, people(decides))
    assert handled(refine, FIRST) == (becomes, NAMES)
    record = refine.state.decision(FIRST, Channel.HANDLING)
    assert record is not None
    said = record.reasoning or ""
    assert said.endswith("; it keeps the length the text was cut to") is (becomes == scrub(80))
    # A new verdict has the policy decide again, and the cut stays.
    judged(refine, FIRST, Judged.PERSON)
    assert handled(refine, FIRST) == (becomes, NAMES)
    # The log says enough to come to the same decision again.
    replayed = replay(refine.survey.path).state.decision(FIRST, Channel.HANDLING)
    assert replayed is not None
    assert replayed.choice == becomes


def test_a_replaced_policy_keeps_a_cut_it_carried_and_no_cut_of_its_own(refine: Refine) -> None:
    for key in (FIRST, LAST):
        column(refine, key)
        judged(refine, key, Judged.PERSON)
    from_the_spec(refine, FIRST, cut_to(80))
    adopt(refine, NAMES, people(scrub()))
    assert handled(refine, FIRST) == (scrub(80), NAMES)
    assert handled(refine, LAST) == (scrub(), NAMES)
    wider = HandlingChoice(
        method=Method.SCRUB, rule=ScrubRule(scrub=(ScrubKind.EMAIL, ScrubKind.PHONE_NUMBER))
    )
    adopt(refine, NAMES, people(wider))
    kept = refine.state.decision(FIRST, Channel.HANDLING)
    assert kept is not None
    assert isinstance(kept.choice, HandlingChoice)
    assert isinstance(kept.choice.rule, ScrubRule)
    assert kept.choice.rule.scrub == (ScrubKind.EMAIL, ScrubKind.PHONE_NUMBER)
    assert kept.choice.rule.shorten == ShortenOptions(characters=80)
    assert handled(refine, LAST) == (wider, NAMES)


def test_a_scrub_policy_carries_only_a_cut(refine: Refine) -> None:
    column(refine, FIRST)
    judged(refine, FIRST, Judged.PERSON)
    from_the_spec(refine, FIRST, KEEP_REAL)
    adopt(refine, NAMES, people(scrub()))
    assert handled(refine, FIRST) == (scrub(), NAMES)


def test_a_policys_own_cut_goes_with_the_policy(refine: Refine) -> None:
    column(refine, FIRST)
    judged(refine, FIRST, Judged.PERSON)
    adopt(refine, NAMES, people(scrub(20)))
    adopt(refine, NAMES, people(scrub()))
    assert handled(refine, FIRST) == (scrub(), NAMES)


def test_only_a_rule_that_anonymizes_replaces_a_cut_somebody_agreed_with(refine: Refine) -> None:
    for key in (FIRST, LAST):
        column(refine, key)
        judged(refine, key, Judged.PERSON)
    from_the_spec(refine, FIRST, cut_to(80))
    # A person looked at this one column, so it is their word.
    accept(refine, propose(refine, LAST, cut_to(80), ANA))
    adopt(refine, SCRATCH, people(KEEP_REAL))
    assert handled(refine, FIRST) == (cut_to(80), None)
    adopt(refine, NAMES, people(FAKE_NAME))
    assert handled(refine, FIRST) == (FAKE_NAME, NAMES)
    assert handled(refine, LAST) == (cut_to(80), None)


def test_a_policy_that_only_shortens_never_holds_off_one_that_anonymizes(refine: Refine) -> None:
    column(refine, FIRST)
    judged(refine, FIRST, Judged.PERSON)
    shortens = PolicyChoice(
        statement="Names are short", selector=Selector(columns=("*_name",)), decides=cut_to(80)
    )
    adopt(refine, SCRATCH, shortens)
    assert handled(refine, FIRST) == (cut_to(80), SCRATCH)
    adopt(refine, NAMES, people(FAKE_NAME))
    assert handled(refine, FIRST) == (FAKE_NAME, NAMES)
    # The first policy doesn't take it back when it next looks.
    judged(refine, FIRST, Judged.PERSON)
    assert handled(refine, FIRST) == (FAKE_NAME, NAMES)


@pytest.mark.parametrize("decides", [FAKE_NAME, KEEP_REAL])
def test_a_policy_for_a_json_path_replaces_a_cut_on_its_column(
    refine: Refine, decides: HandlingChoice
) -> None:
    column(refine, PAYLOAD)
    judged(refine, PAYLOAD_NAME, Judged.PERSON)
    cut = from_the_spec(refine, PAYLOAD, cut_to(80))
    adopt(refine, NAMES, people(decides))
    assert handled(refine, PAYLOAD_NAME) == (decides, NAMES)
    if decides == KEEP_REAL:
        assert handled(refine, PAYLOAD) == (cut_to(80), None)
    else:
        assert handled(refine, PAYLOAD) is None
        assert refine.state.decisions[cut].status is DecisionStatus.SUPERSEDED


def test_a_policy_for_a_json_path_leaves_a_persons_own_cut(refine: Refine) -> None:
    column(refine, PAYLOAD)
    judged(refine, PAYLOAD_NAME, Judged.PERSON)
    accept(refine, propose(refine, PAYLOAD, cut_to(80), ANA))
    adopt(refine, NAMES, people(FAKE_NAME))
    assert handled(refine, PAYLOAD) == (cut_to(80), None)
    assert handled(refine, PAYLOAD_NAME) is None


# Changing a policy


def test_superseding_a_policy_flags_its_decisions_and_asks_once(refine: Refine) -> None:
    for key in (FIRST, STAFF_NAME):
        column(refine, key)
    old = adopt(refine, NAMES, keep_staff_names())
    made = [current(refine, key) for key in (FIRST, STAFF_NAME)]
    newer = propose(refine, NAMES, keep_staff_names(columns=("full_name",)))
    request = Supersede(reasoning="narrower", if_version=version(refine, NAMES), by=newer)
    written = refine.supersede(ANA, old, request)
    state = refine.state
    assert all(state.decisions[seq].stale == (old,) for seq in made if seq is not None)
    asked = [e for e in written.also if isinstance(e, QuestionAsked)]
    assert len(asked) == 1
    assert asked[0].subject == NAMES
    assert asked[0].about == (old,)
    assert asked[0].to == ANA.actor.id
    # Accepting the replacement decides again what it selects; the rest wait for a person.
    accept(refine, newer)
    record = state.decision(STAFF_NAME, Channel.HANDLING)
    assert record is not None
    assert record.rests_on == (newer,)
    assert not record.stale
    assert state.decisions[made[0] or 0].stale == (old,)
    # A restart asks nothing twice.
    asked_before = len(state.questions)
    refine.stop()
    again = Refine.start(refine.directory, NEW, Rows())
    try:
        assert len(again.state.questions) == asked_before
    finally:
        again.stop()


def test_a_policy_never_takes_a_subject_another_current_policy_decided(refine: Refine) -> None:
    column(refine, FIRST)
    first = adopt(refine, NAMES, keep_staff_names())
    other = PolicyChoice(
        statement="Names are faked.",
        selector=Selector(columns=("first_*",)),
        decides=FAKE_NAME,
    )
    fakes = PolicyKey("fake-names")
    second = adopt(refine, fakes, other)
    record = refine.state.decision(FIRST, Channel.HANDLING)
    assert record is not None
    assert record.policy == NAMES
    found = preview(refine.state, refine.state.decisions[second], case_sensitive=False)
    assert found.held == (FIRST,)
    # Once the first policy goes, the second takes the subject when a fact next comes.
    refine.supersede(ANA, first, Supersede(reasoning="gone", if_version=version(refine, NAMES)))
    column(refine, FIRST)
    record = refine.state.decision(FIRST, Channel.HANDLING)
    assert record is not None
    assert record.policy == fakes
    assert record.choice == FAKE_NAME


def test_a_restart_finishes_what_a_policy_started(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW, Rows())
    column(refine, FIRST)
    decision = adopt(refine, NAMES, keep_staff_names(subjects=("crm.staff.*",)))
    refine.stop()
    # A process that stopped between a policy's proposal and its acceptance.
    with Survey.open(tmp_path / "state" / EVENTS) as survey:
        survey.append(
            FactObserved(
                actor=ACTOR,
                subject=STAFF_NAME,
                fact=StructureFact(kind=ColumnKind.TEXT, type="text", nullable=True),
            )
        )
        survey.append(
            DecisionProposed(
                actor=policy_actor(NAMES),
                subject=STAFF_NAME,
                choice=KEEP_REAL,
                rests_on=(decision,),
                reasoning="Staff names stay real.",
            )
        )
        pending = survey.state.seq
    again = Refine.start(tmp_path / "state", NEW, Rows())
    try:
        assert current(again, STAFF_NAME) == pending
        assert current(again, FIRST) is None
    finally:
        again.stop()


# The rules the log keeps


def test_a_policy_actor_writes_only_what_its_policy_decides(refine: Refine) -> None:
    column(refine, FIRST)
    column(refine, EMAIL)
    decision = adopt(refine, NAMES, keep_staff_names())
    actor = policy_actor(NAMES)
    survey = refine.survey
    with pytest.raises(RefusedError, match="only proposes, accepts and supersedes"):
        survey.append(QuestionAsked(actor=actor, question="why?"))
    with pytest.raises(RefusedError, match="decides only what its accepted policy decides"):
        survey.append(
            DecisionProposed(
                actor=actor, subject=EMAIL, choice=FAKE_NAME, rests_on=(decision,), reasoning="x"
            )
        )
    with pytest.raises(RefusedError, match="decides only what its accepted policy decides"):
        survey.append(
            DecisionProposed(
                actor=policy_actor(SCRATCH),
                subject=EMAIL,
                choice=KEEP_REAL,
                rests_on=(decision,),
                reasoning="x",
            )
        )
    theirs = propose(refine, EMAIL, KEEP_REAL)
    with pytest.raises(RefusedError, match="accepts only what it proposed"):
        survey.append(DecisionAccepted(actor=actor, subject=EMAIL, decision=theirs, reasoning="x"))
    accept(refine, theirs)
    with pytest.raises(RefusedError, match="a person's; a policy never replaces it"):
        survey.append(
            DecisionSuperseded(actor=actor, subject=EMAIL, decision=theirs, reasoning="x")
        )
    fakes = PolicyChoice(
        statement="faked", selector=Selector(columns=("email",)), decides=FAKE_NAME
    )
    assert held(refine.state, EMAIL, fakes, NAMES) is not None
    assert held(refine.state, STAFF_NAME, fakes) is None


def test_policies_list_what_they_select(refine: Refine) -> None:
    for key in (FIRST, LAST):
        column(refine, key)
    propose(refine, LAST, FAKE_NAME, caller=ANA)
    proposed = propose(refine, NAMES, keep_staff_names())
    ((record, found),) = refine.policies()
    assert record.id == proposed
    assert found.matches == (FIRST,)
    assert found.held == (LAST,)
    assert found.decided == ()
    accept(refine, proposed)
    ((_, found),) = refine.policies()
    assert found.decided == (FIRST,)
    made = refine.state.decisions[current(refine, FIRST) or 0]
    with pytest.raises(SurveyError, match="is not a policy"):
        preview(refine.state, made, case_sensitive=False)
    with api(refine) as client:
        body = client.get("/policies").json()
    (listed,) = body["policies"]
    assert listed["subject"] == "policy/staff-names"
    assert listed["matches"] == ["crm.contacts.first_name"]
    assert listed["held"] == ["crm.contacts.last_name"]
    assert listed["decided"] == ["crm.contacts.first_name"]


def test_a_policys_decisions_render_with_a_comment_naming_it(refine: Refine) -> None:
    column(refine, FIRST)
    size = propose(refine, SizeKey("qa"), SizesChoice(seeds={"crm.contacts": "id < 10"}))
    accept(refine, size)
    adopt(refine, NAMES, keep_staff_names())
    decided = current(refine, FIRST)
    (text,) = refine.render({}).values()
    assert (
        f"# crm.contacts.first_name keeps real values: Staff names stay real: they are public"
        f" on the company site. (decision {decided}, by policy/staff-names)"
    ) in text


def test_a_subject_without_history_has_no_verdict(refine: Refine) -> None:
    assert verdict(refine.state, ColumnKey(CONTACTS, ColumnName("nowhere"))) is None


def test_accepting_a_policy_in_place_of_the_current_one_enacts_it(refine: Refine) -> None:
    for key in (FIRST, STAFF_NAME):
        column(refine, key)
    adopt(refine, NAMES, keep_staff_names())
    every = PolicyChoice(
        statement="Every name is faked.", selector=Selector(columns=("*_name",)), decides=FAKE_NAME
    )
    accept(refine, propose(refine, NAMES, every))
    policy = current(refine, NAMES, Channel.POLICY)
    staff = refine.state.decision(STAFF_NAME, Channel.HANDLING)
    assert staff is not None
    assert (staff.choice, staff.rests_on[:1]) == (FAKE_NAME, (policy,))
    assert refine.state.decisions[policy or 0].reasoning == "one rule for all of them"
