# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Who may decide what: deciders, roles within some subjects, agents' grants, and locks."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError
from test_survey_access import Clock, Json, Session
from test_survey_serve import served
from test_survey_session import (
    ANA,
    BEN,
    CONTACTS,
    EMAIL,
    FAKE_EMAIL,
    KEEP,
    LEADS,
    MAPPER,
    NEW,
    NULLED,
    Rows,
    accept,
    note,
    propose,
)

from datadouble.names import ColumnName
from datadouble.survey.access import TokenAuth, Tokens
from datadouble.survey.authority import covers
from datadouble.survey.keys import ColumnKey, PatternKey, SubjectKey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    AgentGranted,
    Channel,
    DecisionAccepted,
    DecisionKind,
    Disposition,
    DispositionChoice,
    GrantRevoked,
    HandlingChoice,
    KeyContext,
    LockLifted,
    LockPlaced,
    Method,
    QuestionAsked,
    Role,
    RoleGranted,
    SizesChoice,
)
from datadouble.survey.rights import (
    DECIDERS,
    OWNERS,
    ForbiddenError,
    LockedError,
    role_at,
)
from datadouble.survey.serve import application, state_document
from datadouble.survey.session import (
    AddSize,
    Amend,
    Ask,
    Caller,
    Choose,
    Decide,
    GrantAgent,
    GrantRole,
    Lock,
    Note,
    NotFoundError,
    Propose,
    Refine,
    RemoveSize,
    Reply,
    Supersede,
)
from datadouble.survey.state import RefusedError

LEAD_EMAIL = ColumnKey(LEADS, ColumnName("email"))
FALSE_ALARM = HandlingChoice(method=Method.FALSE_ALARM)
CON = Caller(Actor(id="con", kind=ActorKind.HUMAN), Role.CONTRIBUTOR)
"""A person whose token makes them a contributor."""
DEE = Caller(Actor(id="dee", kind=ActorKind.HUMAN), Role.DECIDER)
"""A person whose token makes them a decider everywhere."""
CLERK = Caller(MAPPER.actor, Role.CONTRIBUTOR)
"""An agent, as its token gives it."""


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows())
    yield started
    started.stop()


_OBJECT = TypeAdapter(dict[str, object])


def as_text(value: object) -> str:
    assert isinstance(value, str)
    return value


def as_object(value: object) -> dict[str, object]:
    return _OBJECT.validate_python(value)


def survey_note(refine: Refine, reasoning: str = "agreed") -> Note:
    return note(refine, None, reasoning)


def grant_role(refine: Refine, holder: str, role: Role, *within: str) -> int:
    request = GrantRole(
        holder=holder, role=role, within=within, reasoning="r", if_version=refine.version(None)
    )
    return refine.grant_role(ANA, request).event.seq


def grant_agent(
    refine: Refine, *accept: str, lock: bool = False, within: tuple[str, ...] = ()
) -> int:
    request = _parsed(
        GrantAgent,
        {
            "agent": "mapper",
            "accept": list(accept),
            "lock": lock,
            "within": list(within),
            "reasoning": "trusted for these",
            "if_version": refine.version(None),
        },
    )
    return refine.grant_agent(ANA, request).event.seq


def lock(
    refine: Refine,
    caller: Caller,
    *,
    decision: int | None = None,
    subject: SubjectKey | None = None,
    policy: str | None = None,
) -> int:
    where = subject
    if decision is not None and decision in refine.state.decisions:
        where = refine.state.decisions[decision].subject
    request = Lock(
        decision=decision,
        subject=subject,
        policy=policy,
        reasoning="settled with the team",
        if_version=refine.version(where),
    )
    return refine.lock(caller, request).event.seq


def _parsed[M: BaseModel](kind: type[M], body: dict[str, object]) -> M:
    """``body`` read as the API reads a request's JSON."""
    return kind.model_validate_json(json.dumps(body, default=str), context=KeyContext(2))


# Scopes


def test_a_scope_holds_for_what_it_matches_and_all_inside() -> None:
    assert covers((), EMAIL)
    assert covers((), None)
    assert not covers(("crm.contacts",), None)
    assert covers(("crm.contacts",), EMAIL)
    assert covers(("crm.contacts",), CONTACTS)
    assert covers(("crm.contacts.*",), EMAIL)
    assert not covers(("crm.contacts.*",), CONTACTS)
    assert covers(("crm.*",), LEAD_EMAIL)
    assert not covers(("crm.leads",), EMAIL)


def test_a_decision_kind_names_a_channel_and_perhaps_a_method() -> None:
    parsed = _parsed(
        GrantAgent,
        {
            "agent": "mapper",
            "accept": ["handling/false_alarm", "disposition/exclude", "relations"],
            "reasoning": "r",
            "if_version": 0,
        },
    )
    assert [str(kind) for kind in parsed.accept] == [
        "handling/false_alarm",
        "disposition/exclude",
        "relations",
    ]
    false_alarm, exclude, relations = parsed.accept
    assert false_alarm.covers(FALSE_ALARM)
    assert not false_alarm.covers(FAKE_EMAIL)
    assert not false_alarm.covers(KEEP)
    assert exclude.covers(DispositionChoice(disposition=Disposition.EXCLUDE))
    assert not exclude.covers(KEEP)
    assert (
        DecisionKind(Channel.SIZES).covers(DispositionChoice(disposition=Disposition.KEEP)) is False
    )
    assert relations == DecisionKind(Channel.RELATIONS)
    assert _parsed(
        GrantAgent, {"agent": "a", "accept": [false_alarm], "reasoning": "r", "if_version": 0}
    ).accept == (false_alarm,)
    for wrong in ("handling/keep", "sizes/qa", "nothing", 3):
        with pytest.raises(ValidationError):
            _parsed(
                GrantAgent, {"agent": "a", "accept": [wrong], "reasoning": "r", "if_version": 0}
            )


def test_roles_rank() -> None:
    assert Role.OWNER.covers(Role.DECIDER)
    assert Role.DECIDER.covers(Role.CONTRIBUTOR)
    assert not Role.DECIDER.covers(Role.OWNER)
    assert not Role.CONTRIBUTOR.covers(Role.DECIDER)


# Deciders and scoped roles


def test_a_decider_decides_and_a_contributor_doesnt(refine: Refine) -> None:
    seq = propose(refine, EMAIL, FAKE_EMAIL)
    with pytest.raises(ForbiddenError, match=r"con is a contributor at crm\.contacts\.email"):
        refine.accept(CON, seq, note(refine, EMAIL))
    accept(refine, seq, DEE)
    assert refine.state.decisions[seq].reviewed
    other = propose(refine, LEAD_EMAIL, FAKE_EMAIL)
    refine.reject(DEE, other, note(refine, LEAD_EMAIL))
    refine.supersede(DEE, seq, Supersede(reasoning="r", if_version=refine.version(EMAIL)))


def test_a_role_holds_only_within_its_subjects_and_until_revoked(refine: Refine) -> None:
    grant = grant_role(refine, "con", Role.DECIDER, "crm.contacts")
    here = propose(refine, EMAIL, FAKE_EMAIL)
    there = propose(refine, LEAD_EMAIL, FAKE_EMAIL)
    accept(refine, here, CON)
    with pytest.raises(ForbiddenError, match=r"at crm\.leads\.email"):
        accept(refine, there, CON)
    with pytest.raises(ForbiddenError, match="only an owner may grant roles"):
        refine.grant_role(
            CON,
            GrantRole(holder="x", role=Role.OWNER, reasoning="r", if_version=refine.version(None)),
        )
    refine.revoke_grant(ANA, grant, survey_note(refine))
    later = propose(refine, CONTACTS, KEEP)
    with pytest.raises(ForbiddenError):
        accept(refine, later, CON)
    with pytest.raises(RefusedError, match="was already revoked"):
        refine.revoke_grant(ANA, grant, survey_note(refine))
    with pytest.raises(NotFoundError, match="the survey has no such grant"):
        refine.revoke_grant(ANA, here, survey_note(refine))


def test_a_role_grant_adds_and_never_takes_away(refine: Refine) -> None:
    grant_role(refine, "dee", Role.CONTRIBUTOR)
    grant_role(refine, "mapper", Role.OWNER)
    state = refine.state
    assert role_at(state, DEE, None) is Role.DECIDER
    assert role_at(state, CLERK, None) is Role.CONTRIBUTOR
    grant_role(refine, "con", Role.OWNER)
    assert role_at(state, CON, EMAIL) is Role.OWNER
    assert role_at(state, CON, None) is Role.OWNER


def test_questions_to_deciders_take_a_decider_to_answer(refine: Refine) -> None:
    grant_role(refine, "con", Role.DECIDER, "crm.leads")
    asked = refine.ask(
        CLERK,
        Ask(question="Keep it?", subject=EMAIL, to=DECIDERS, reasoning="r", if_version=0),
    ).event.seq
    to_owners = refine.ask(
        CLERK,
        Ask(question="Close?", to=OWNERS, reasoning="r", if_version=refine.version(None)),
    ).event.seq

    def reply(caller: Caller, question: int) -> None:
        subject = refine.state.questions[question].subject
        refine.answer(
            caller,
            question,
            Reply(answer="Yes.", reasoning="r", if_version=refine.version(subject)),
        )

    with pytest.raises(ForbiddenError, match="only a decider may answer the question"):
        reply(CON, asked)
    with pytest.raises(ForbiddenError, match="only a person answers for them"):
        reply(CLERK, asked)
    with pytest.raises(ForbiddenError, match="only an owner may answer"):
        reply(DEE, to_owners)
    reply(DEE, asked)
    reply(ANA, to_owners)
    plain = refine.ask(
        ANA, Ask(question="Why?", to="con", reasoning="r", if_version=refine.version(None))
    ).event.seq
    reply(CLERK, plain)


# Agents' grants


def test_an_agent_accepts_the_kinds_an_owner_grants_and_its_acceptances_stay_unreviewed(
    refine: Refine,
) -> None:
    alarm = propose(refine, EMAIL, FALSE_ALARM, ANA)
    with pytest.raises(ForbiddenError, match="agents propose, and people decide"):
        accept(refine, alarm, CLERK)
    grant = grant_agent(refine, "handling/false_alarm", within=("crm.contacts",))
    accept(refine, alarm, CLERK)
    record = refine.state.decisions[alarm]
    assert record.decided_by == MAPPER.actor
    assert not record.reviewed
    assert refine.state.unresolved().unreviewed == 1
    faked = propose(refine, LEAD_EMAIL, FAKE_EMAIL)
    with pytest.raises(ForbiddenError):
        accept(refine, faked, CLERK)
    elsewhere = propose(refine, LEAD_EMAIL, FALSE_ALARM, ANA)
    with pytest.raises(ForbiddenError):
        accept(refine, elsewhere, CLERK)
    with pytest.raises(ForbiddenError, match="may not reject"):
        refine.reject(CLERK, elsewhere, note(refine, LEAD_EMAIL))
    # A person accepting it again reviews it.
    accept(refine, alarm, ANA)
    assert refine.state.decisions[alarm].reviewed
    refine.revoke_grant(ANA, grant, survey_note(refine))
    again = propose(refine, ColumnKey(CONTACTS, ColumnName("phone")), FALSE_ALARM, ANA)
    with pytest.raises(ForbiddenError):
        accept(refine, again, CLERK)


def test_the_log_refuses_what_no_grant_allows(refine: Refine) -> None:
    state = refine.state
    seq = propose(refine, EMAIL, FALSE_ALARM, ANA)
    nxt = state.seq + 1
    with pytest.raises(RefusedError, match="unless an owner lets an agent accept"):
        state.check(
            DecisionAccepted(
                seq=nxt, actor=MAPPER.actor, subject=EMAIL, decision=seq, reasoning="r"
            )
        )
    with pytest.raises(RefusedError, match="only a person grants"):
        state.check(RoleGranted(seq=nxt, actor=MAPPER.actor, holder="x", role=Role.OWNER))
    with pytest.raises(RefusedError, match="about the survey as a whole"):
        state.check(
            RoleGranted(seq=nxt, actor=ANA.actor, subject=EMAIL, holder="x", role=Role.OWNER)
        )
    with pytest.raises(RefusedError, match="the survey has no such grant"):
        state.check(GrantRevoked(seq=nxt, actor=ANA.actor, grant=seq))
    with pytest.raises(RefusedError, match="no grant lets agent mapper lock"):
        state.check(LockPlaced(seq=nxt, actor=MAPPER.actor, subject=EMAIL, reasoning="r"))
    unknown = Actor(id="someone", kind=ActorKind.UNKNOWN)
    with pytest.raises(RefusedError, match="a person or an agent places a lock"):
        state.check(LockPlaced(seq=nxt, actor=unknown, subject=EMAIL, reasoning="r"))
    with pytest.raises(RefusedError, match="a lock settles an accepted decision"):
        state.check(
            LockPlaced(seq=nxt, actor=ANA.actor, subject=EMAIL, decision=seq, reasoning="r")
        )
    with pytest.raises(RefusedError, match="the survey has no such lock"):
        state.check(LockLifted(seq=nxt, actor=ANA.actor, lock=seq))
    with pytest.raises(ValidationError, match="a lock says why"):
        LockPlaced(actor=ANA.actor, subject=EMAIL)
    with pytest.raises(ValidationError, match="names the policy alone"):
        LockPlaced(actor=ANA.actor, subject=EMAIL, policy="p", reasoning="r")
    with pytest.raises(ValidationError, match="names a decision and its subject"):
        LockPlaced(actor=ANA.actor, decision=seq, reasoning="r")
    with pytest.raises(ValidationError, match="names kinds it may accept"):
        AgentGranted(actor=ANA.actor, agent="a")


# Locks


def test_a_lock_turns_others_proposals_into_questions_to_the_locker(refine: Refine) -> None:
    seq = propose(refine, EMAIL, FAKE_EMAIL)
    accept(refine, seq, DEE)
    locked = lock(refine, DEE, decision=seq)
    assert refine.state.authority.locks[locked].decision == seq
    written = refine.propose(
        CLERK,
        Propose(
            subject=EMAIL, choice=NULLED, reasoning="null it", if_version=refine.version(EMAIL)
        ),
    )
    asked = written.event
    assert isinstance(asked, QuestionAsked)
    assert asked.to == "dee"
    assert asked.about == (seq,)
    assert asked.question.startswith("The lock dee placed on crm.contacts.email at")
    assert '"method":"null"' in asked.question
    assert asked.reasoning == "null it"
    # The locker, and an owner, still propose.
    own = refine.propose(
        DEE, Propose(subject=EMAIL, choice=NULLED, reasoning="r", if_version=refine.version(EMAIL))
    )
    assert own.event.type == "decision.proposed"
    # Others can't change what the lock holds; the locker and owners can.
    grant_role(refine, "con", Role.DECIDER)
    with pytest.raises(LockedError, match=r"the lock dee placed on crm.contacts.email at"):
        refine.supersede(CON, seq, Supersede(reasoning="r", if_version=refine.version(EMAIL)))
    with pytest.raises(LockedError):
        refine.amend(
            CON,
            own.event.seq,
            Amend(choice=FAKE_EMAIL, reasoning="r", if_version=refine.version(EMAIL)),
        )
    refine.supersede(ANA, seq, Supersede(reasoning="r", if_version=refine.version(EMAIL)))
    # The lock held the decision while it was current; now nothing holds the channel.
    assert refine.state.authority.locks_on(refine.state, EMAIL, Channel.HANDLING) == []
    accept(refine, own.event.seq, CON)


def test_a_subjects_lock_holds_everything_inside_it(refine: Refine) -> None:
    held = lock(refine, DEE, subject=CONTACTS)
    seq = propose(refine, EMAIL, FAKE_EMAIL, DEE)
    with pytest.raises(LockedError):
        accept(refine, seq, Caller(BEN.actor, Role.DECIDER))
    accept(refine, seq, DEE)
    assert [record.id for record in refine.state.authority.locks_at(refine.state, EMAIL)] == [held]
    # Rejecting a proposal changes nothing the lock holds.
    other = propose(refine, CONTACTS, KEEP, DEE)
    refine.reject(Caller(BEN.actor, Role.DECIDER), other, note(refine, CONTACTS))
    with pytest.raises(ForbiddenError, match="who placed it, or an owner may lift the lock"):
        refine.lift(Caller(BEN.actor, Role.DECIDER), held, note(refine, CONTACTS))
    refine.lift(ANA, held, note(refine, CONTACTS))
    with pytest.raises(RefusedError, match="was already lifted"):
        refine.lift(ANA, held, note(refine, CONTACTS))
    with pytest.raises(NotFoundError, match="the survey has no such lock"):
        refine.lift(ANA, seq, note(refine, CONTACTS))
    assert refine.state.authority.locks_at(refine.state, EMAIL) == []


def test_who_may_place_a_lock(refine: Refine) -> None:
    seq = propose(refine, EMAIL, FAKE_EMAIL)
    accept(refine, seq, ANA)
    with pytest.raises(ForbiddenError, match="only a decider may place a lock"):
        lock(refine, CON, decision=seq)
    with pytest.raises(ForbiddenError, match="no grant lets agent mapper lock"):
        lock(refine, CLERK, subject=CONTACTS)
    lock(refine, ANA, decision=seq)
    with pytest.raises(RefusedError, match="already holds the"):
        lock(refine, ANA, decision=seq)
    with pytest.raises(RefusedError, match=r"is about crm\.contacts\.email, not crm\.leads"):
        lock(refine, ANA, decision=seq, subject=LEADS)
    for wrong in ({}, {"policy": "p", "subject": "crm.contacts"}):
        with pytest.raises(ValidationError, match="only one of them"):
            _parsed(Lock, {**wrong, "reasoning": "r", "if_version": 0})
    policy = lock(refine, DEE, policy="handling/emails")
    record = refine.state.authority.locks[policy]
    assert (record.subject, record.policy) == (None, "handling/emails")
    assert refine.state.authority.locks_on(refine.state, LEAD_EMAIL, Channel.HANDLING) == []


def test_an_agents_lock_is_marked_and_any_decider_lifts_it(refine: Refine) -> None:
    grant_agent(refine, lock=True, within=("crm.leads",))
    held = lock(refine, CLERK, subject=LEADS)
    record = refine.state.authority.locks[held]
    assert record.agents
    with pytest.raises(ForbiddenError, match=r"no grant lets agent mapper lock crm\.contacts"):
        lock(refine, CLERK, subject=CONTACTS)
    with pytest.raises(ForbiddenError, match="or a person who decides there"):
        refine.lift(CON, held, note(refine, LEADS))
    state = refine.state
    with pytest.raises(RefusedError, match="lifts only its own locks"):
        state.check(
            LockLifted(
                seq=state.seq + 1,
                actor=Actor(id="other", kind=ActorKind.AGENT, model="m", sponsor="ana"),
                subject=LEADS,
                lock=held,
            )
        )
    with pytest.raises(RefusedError, match="a person or an agent lifts a lock"):
        state.check(
            LockLifted(
                seq=state.seq + 1,
                actor=Actor(id="someone", kind=ActorKind.UNKNOWN),
                subject=LEADS,
                lock=held,
            )
        )
    with pytest.raises(RefusedError, match=", but the lock"):
        state.check(LockLifted(seq=state.seq + 1, actor=ANA.actor, subject=CONTACTS, lock=held))
    refine.lift(DEE, held, note(refine, LEADS))
    again = lock(refine, CLERK, subject=LEADS)
    refine.lift(CLERK, again, note(refine, LEADS))


def test_grants_and_locks_survive_the_session(tmp_path: Path) -> None:
    first = Refine.start(tmp_path / "state", NEW, Rows())
    seq = propose(first, EMAIL, FAKE_EMAIL)
    accept(first, seq, ANA)
    grant_role(first, "con", Role.DECIDER, "crm.leads")
    grant_agent(first, "handling", lock=True)
    held = lock(first, ANA, decision=seq)
    first.stop()
    again = Refine.start(tmp_path / "state", NEW, Rows())
    try:
        authority = again.state.authority
        assert [r.holder for r in authority.roles.values()] == ["con"]
        assert [r.agent for r in authority.agents.values()] == ["mapper"]
        assert authority.locks[held].decision == seq
        document = state_document(again.state, "sha256:x")
        assert b'"access"' in document
        assert b'"holder": "con"' in document
    finally:
        again.stop()


# Through the API


@pytest.fixture
def session(refine: Refine) -> Iterator[Session]:
    clock = Clock()
    tokens, secret = Tokens.open(refine.directory, refine.owner, clock=clock)
    assert secret is not None
    with served(application(refine, TokenAuth(tokens))) as http:
        yield Session(http, tokens, secret, clock)


def _person(session: Session, holder: str, role: str = "contributor") -> str:
    return as_text(session.issue(holder=holder, kind="human", role=role)["token"])


def _survey_version(session: Session) -> int:
    found = session.call("GET", "/survey", session.owner).json()
    version = found["version"]
    assert isinstance(version, int)
    return version


def test_access_through_the_api(session: Session) -> None:
    con = _person(session, "con")
    dee = _person(session, "dee", "decider")
    agent = as_text(session.issue(holder="mapper", kind="agent", model="claude-opus-5-5")["token"])
    assert session.issue(422, holder="mapper2", kind="agent", model="m", role="decider")
    # Only an owner grants.
    refused = session.write(
        "/grants/roles", con, _survey_version(session), 403, holder="con", role="decider"
    )
    assert refused["error"] == "forbidden"
    granted = session.write(
        "/grants/roles",
        session.owner,
        _survey_version(session),
        201,
        holder="con",
        role="decider",
        within=["crm.contacts"],
    )
    role_grant = as_object(granted["event"])["seq"]
    session.write(
        "/grants/agents",
        session.owner,
        _survey_version(session),
        201,
        agent="mapper",
        accept=["handling/false_alarm"],
    )
    me = session.call("GET", "/me", con).json()
    assert me["role"] == "contributor"
    assert [r["within"] for r in me["granted"]["roles"]] == [["crm.contacts"]]
    agent_me = session.call("GET", "/me", agent).json()
    assert agent_me["granted"]["agents"][0]["accept"] == ["handling/false_alarm"]
    # The contributor decides within crm.contacts; the agent accepts a false alarm.
    proposed = session.write(
        "/decisions",
        agent,
        0,
        subject="crm.contacts.email",
        choice={"channel": "handling", "method": "false_alarm"},
    )
    seq = as_object(proposed["event"])["seq"]
    version = proposed["version"]
    assert isinstance(version, int)
    accepted = session.write(f"/decisions/{seq}/accept", agent, version)
    assert as_object(accepted["event"])["actor"] == {
        "id": "mapper",
        "kind": "agent",
        "model": "claude-opus-5-5",
        "sponsor": "ana@example.com",
    }
    version = accepted["version"]
    assert isinstance(version, int)
    locked = session.write("/locks", dee, version, 201, decision=seq)
    lock_id = as_object(locked["event"])["seq"]
    version = locked["version"]
    assert isinstance(version, int)
    refused = session.write(f"/decisions/{seq}/supersede", con, version, 423)
    assert refused["error"] == "locked"
    asked = session.write(
        "/decisions",
        con,
        version,
        subject="crm.contacts.email",
        choice={"channel": "handling", "method": "null", "rule": {"null": {}}},
    )
    assert as_object(asked["event"])["type"] == "question.asked"
    subject = session.call("GET", "/subjects/crm.contacts.email", con).json()
    assert subject["locks"] == [lock_id]
    access = session.call("GET", "/access", con).json()
    assert [r["id"] for r in access["roles"]] == [role_grant]
    assert access["locks"][0]["by"]["id"] == "dee"
    version = asked["version"]
    assert isinstance(version, int)
    session.write(f"/locks/{lock_id}/lift", dee, version)
    session.write(
        f"/grants/{role_grant}/revoke", session.owner, _survey_version(session), reasoning="done"
    )
    assert session.call("GET", "/access", con).json()["roles"][0]["revoked"] is not None


def test_an_owners_role_grant_opens_the_owners_endpoints(session: Session) -> None:
    con = _person(session, "con")
    assert session.call("GET", "/tokens", con).status_code == 403
    session.write(
        "/grants/roles", session.owner, _survey_version(session), 201, holder="con", role="owner"
    )
    assert session.call("GET", "/tokens", con).status_code == 200
    assert session.call("GET", "/me", con).json()["role"] == "owner"


def test_a_pattern_subject_can_be_locked(refine: Refine) -> None:
    pattern = PatternKey("tmp_*")
    seq = propose(refine, pattern, DispositionChoice(disposition=Disposition.EXCLUDE), ANA)
    accept(refine, seq, ANA)
    lock(refine, ANA, decision=seq)
    assert refine.state.authority.locks_on(refine.state, pattern, Channel.DISPOSITION)


def test_which_locks_hold_a_subject(refine: Refine) -> None:
    seq = propose(refine, LEAD_EMAIL, FAKE_EMAIL)
    accept(refine, seq, ANA)
    on_decision = lock(refine, ANA, decision=seq)
    on_leads = lock(refine, ANA, subject=LEADS)
    lock(refine, ANA, policy="handling/emails")
    state = refine.state
    assert [r.id for r in state.authority.locks_at(state, EMAIL)] == []
    assert [r.id for r in state.authority.locks_at(state, LEAD_EMAIL)] == [on_decision, on_leads]
    assert [r.id for r in state.authority.locks_on(state, EMAIL, Channel.HANDLING)] == []
    with pytest.raises(RefusedError, match=r", but the .* decision on"):
        state.check(
            LockPlaced(
                seq=state.seq + 1, actor=ANA.actor, subject=EMAIL, decision=seq, reasoning="r"
            )
        )


def test_a_channels_kind_covers_every_decision_on_it() -> None:
    assert DecisionKind(Channel.SIZES).covers(SizesChoice(seeds={"crm.contacts": "id < 10"}))


def test_deciders_change_confirm_and_undo_where_they_decide(refine: Refine) -> None:
    def choose(caller: Caller, choice: HandlingChoice) -> int:
        request = Choose(subject=EMAIL, choice=choice, if_version=refine.version(EMAIL))
        return refine.choose(caller, request).event.seq

    with pytest.raises(ForbiddenError, match="only a decider may change a decision"):
        choose(CON, FALSE_ALARM)
    with pytest.raises(ForbiddenError, match="only a decider may confirm a decision"):
        refine.confirm(CON, propose(refine, EMAIL, FAKE_EMAIL), Decide(if_version=0))
    grant = grant_role(refine, "con", Role.DECIDER, "crm.contacts")
    made = choose(CON, FALSE_ALARM)
    (change, why) = refine.changes(CON)[0]
    assert (change.id, why) == (made, None)
    refine.revoke_grant(ANA, grant, survey_note(refine))
    (_, why) = refine.changes(CON)[0]
    assert why is not None
    assert "only a decider may undo a change" in why
    with pytest.raises(ForbiddenError, match="only a decider may undo a change"):
        refine.undo(CON, made, Decide(if_version=refine.version(EMAIL)))
    refine.add_size(ANA, AddSize(name="qa", if_version=0))
    with pytest.raises(ForbiddenError, match="only a decider may supersede"):
        refine.remove_size(CON, RemoveSize(name="qa", if_version=refine.version(None)))
    # A lock binds a change, and an undo, as it binds any other write there.
    grant_role(refine, "con", Role.DECIDER, "crm.contacts")
    lock(refine, DEE, subject=CONTACTS)
    with pytest.raises(LockedError):
        choose(CON, NULLED)
    with pytest.raises(LockedError):
        refine.undo(CON, made, Decide(if_version=refine.version(EMAIL)))


# What the web view shows when the session refuses

BARE = re.compile(
    r"\b(?:decision|fact|event|change|question|lock|grant|inquiry)s? #?\d+\b|(?:^|\s)\d+ is not\b",
    re.IGNORECASE,
)
"""A record named by its number in the log, which a person reading the web view can't place."""

EMAIL_KEY, NAME_KEY = "crm.contacts.email", "crm.contacts.name"
FAKE: dict[str, object] = {"channel": "handling", "method": "fake", "rule": {"faker": "email"}}
NULL: dict[str, object] = {"channel": "handling", "method": "null", "rule": {"null": {}}}


@dataclass
class Asking:
    """Writes through the API, at the version each subject is at, and reads its refusals."""

    session: Session

    def version(self, key: str | None) -> int:
        if key is None:
            return _survey_version(self.session)
        found = self.session.call("GET", f"/subjects/{key}", self.session.owner)
        return int(found.json()["version"]) if found.status_code == 200 else 0

    def write(self, path: str, token: str, key: str | None, **body: object) -> int:
        status = 201 if path in {"/locks", "/grants/roles", "/grants/agents"} else 200
        written = self.session.write(path, token, self.version(key), status, **body)
        return int(str(as_object(written["event"])["seq"]))

    def refused(
        self, path: str, token: str, key: str | None, status: int, said: str, **body: object
    ) -> None:
        """Refuse ``path`` with ``status``, saying ``said`` and naming no record by number."""
        found = self.session.write(path, token, self.version(key), status, **body)
        message = as_text(found["message"])
        assert BARE.search(message) is None, message
        assert said in message, message


@pytest.fixture
def asking(session: Session) -> Asking:
    return Asking(session)


def test_a_record_the_survey_lacks_is_not_found_by_number(session: Session) -> None:
    for path, said in [
        ("/decisions/999/accept", "decision"),
        ("/questions/999/answer", "question"),
        ("/questions/999/withdraw", "question"),
        ("/locks/999/lift", "lock"),
        ("/grants/999/revoke", "grant"),
        ("/inquiries/999", "inquiry"),
    ]:
        if path.startswith("/inquiries"):
            found = session.call("GET", path, session.owner)
        else:
            body: Json = {
                "if_version": 0,
                "reasoning": "r",
                **({"answer": "x"} if "answer" in path else {}),
            }
            found = session.call("POST", path, session.owner, body)
        assert found.status_code == 404, found.text
        assert found.json()["message"] == f"the survey has no such {said}"
    found = session.call(
        "POST", "/changes/999/undo", session.owner, {"if_version": 0, "reasoning": "r"}
    )
    assert found.json()["message"] == "that is not a change a person made in this session"


def test_refusals_about_decisions_locks_and_grants_name_them_in_words(
    session: Session, asking: Asking
) -> None:
    dee = _person(session, "dee", "decider")
    ben = _person(session, "ben", "decider")
    con = _person(session, "con")
    email, name, refused, write = EMAIL_KEY, NAME_KEY, asking.refused, asking.write
    proposal: dict[str, object] = {"subject": email, "choice": FAKE, "reasoning": "r"}
    first = write("/decisions", dee, email, **proposal)
    refused("/decisions", dee, email, 422, "already proposes this", **proposal)
    write(f"/decisions/{first}/accept", dee, email)
    named = f"the handling decision on {email} that dee proposed at "
    refused(f"/decisions/{first}/accept", dee, email, 422, named)
    refused(f"/decisions/{first}/reject", dee, email, 422, "only a proposed decision")
    refused(f"/decisions/{first}/amend", dee, email, 422, "amended", choice=NULL)
    refused(f"/decisions/{first}/confirm", dee, email, 422, "no confirmation")
    refused("/changes", dee, email, 422, "already gives", subject=email, choice=FAKE)
    refused(f"/decisions/{first}/accept", con, email, 403, "only a decider may accept")
    refused("/locks", dee, None, 422, f"is about {email}, not {name}", decision=first, subject=name)
    other = write("/decisions", dee, name, subject=name, choice=NULL, reasoning="r")
    refused("/locks", dee, name, 422, "is proposed", decision=other)
    lock = write("/locks", dee, email, decision=first)
    refused("/locks", dee, email, 422, "the lock dee placed on", decision=first)
    refused(f"/decisions/{first}/supersede", ben, email, 423, "the lock dee placed on")
    refused(f"/locks/{lock}/lift", ben, email, 403, "only dee, who placed it")
    write(f"/locks/{lock}/lift", dee, email)
    refused(f"/locks/{lock}/lift", dee, email, 422, "was already lifted")
    grant = write("/grants/roles", session.owner, None, holder="con", role="decider")
    write(f"/grants/{grant}/revoke", session.owner, None)
    revoked = "the decider role ana@example.com granted con at"
    refused(f"/grants/{grant}/revoke", session.owner, None, 422, revoked)
    agent = write("/grants/agents", session.owner, None, agent="mapper", lock=True)
    write(f"/grants/{agent}/revoke", session.owner, None)
    revoked = "the grant ana@example.com gave agent mapper at"
    refused(f"/grants/{agent}/revoke", session.owner, None, 422, revoked)


def test_refusals_about_questions_and_changes_name_them_in_words(
    session: Session, asking: Asking
) -> None:
    dee = _person(session, "dee", "decider")
    con = _person(session, "con")
    email, name, refused, write = EMAIL_KEY, NAME_KEY, asking.refused, asking.write
    asked = write("/questions", con, email, subject=email, question="Why?")
    write(f"/questions/{asked}/withdraw", con, email)
    refused(f"/questions/{asked}/answer", con, email, 422, "is withdrawn", answer="x")
    to = write("/questions", con, email, subject=email, question="Which?", to="role/decider")
    refused(f"/questions/{to}/answer", con, email, 403, "the question con asked", answer="x")
    first = write("/changes", dee, email, subject=email, choice=FAKE)
    write("/changes", session.owner, email, subject=email, choice=NULL)
    rests = {"subject": name, "choice": NULL, "rests_on": [first]}
    refused("/decisions", dee, name, 422, "was superseded", **rests)
    listed = session.call("GET", "/changes?everyone=1", session.owner).json()["changes"]
    assert [BARE.search(each.get("why_not") or "") for each in listed] == [None, None]
    refused(f"/changes/{first}/undo", session.owner, email, 422, "a later change on")
