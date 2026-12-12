# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What a caller may do to a subject: their role there, the agents' grants, and the locks.

A caller comes with a role, the one their token or sign-in gives them. The
survey's role grants add to it, within the subjects they name, so a
contributor may decide within ``crm.leads`` and only propose elsewhere
(:meth:`~datadouble.survey.authority.Authority.role_at`). A refine session
checks every write against these rules before it writes the event; the log's
replay checks what the log alone can tell (:mod:`datadouble.survey.authority`).
"""

from typing import Protocol

from datadouble.survey.authority import LockRecord
from datadouble.survey.keys import SubjectKey
from datadouble.survey.model import Actor, ActorKind, Channel, Role
from datadouble.survey.state import DecisionRecord, QuestionRecord, RefusedError, State

DECIDERS = "role/decider"
"""Whom a question asks when it asks whoever decides its subject, rather than one person."""

OWNERS = "role/owner"
"""Whom a question asks when it asks the survey's owners."""

_ADDRESSED = {DECIDERS: Role.DECIDER, OWNERS: Role.OWNER}


class Acting(Protocol):
    """Who writes: an actor, and the role their token or sign-in gives them."""

    @property
    def actor(self) -> Actor:
        """Who they are."""
        ...

    @property
    def role(self) -> Role:
        """Their role, before the survey's role grants add to it."""
        ...


class ForbiddenError(RefusedError):
    """A write the caller's role, or an agent's grants, don't allow."""


class LockedError(RefusedError):
    """A change to what a lock holds, by someone who is not its locker or an owner."""

    def __init__(self, lock: LockRecord, message: str) -> None:
        """A change ``lock`` refuses."""
        self.lock = lock
        super().__init__(message)


def role_at(state: State, caller: Acting, key: SubjectKey | None) -> Role:
    """The role ``caller`` holds at ``key``, where ``None`` is the survey as a whole.

    Role grants name people, so an agent holds its token's role everywhere.
    """
    if caller.actor.kind is not ActorKind.HUMAN:
        return caller.role
    return state.authority.role_at(caller.actor.id, caller.role, key)


def _where(key: SubjectKey | None) -> str:
    return "the survey as a whole" if key is None else str(key)


def require(state: State, caller: Acting, key: SubjectKey | None, needed: Role, doing: str) -> None:
    """Refuse with :class:`ForbiddenError` unless ``caller`` holds ``needed`` at ``key``."""
    held = role_at(state, caller, key)
    if not held.covers(needed):
        article = "an" if needed is Role.OWNER else "a"
        message = (
            f"{caller.actor.id} is a {held} at {_where(key)}, and only {article} {needed} may"
            f" {doing} there"
        )
        raise ForbiddenError(message)


def decide(state: State, caller: Acting, record: DecisionRecord, verb: str) -> None:
    """Refuse a person who doesn't decide at the decision's subject, or an agent with no grant.

    An agent accepts only the kinds an owner's grant names, within its
    subjects; it never rejects or supersedes.
    """
    if caller.actor.kind is ActorKind.AGENT:
        if verb == "accept" and state.authority.accepting(
            caller.actor.id, record.subject, record.choice
        ):
            return
        message = (
            f"agent {caller.actor.id} may not {verb} decision {record.id}: agents propose, and"
            " people decide, unless an owner lets an agent accept the decision's kind there"
        )
        raise ForbiddenError(message)
    require(state, caller, record.subject, Role.DECIDER, f"{verb} a decision")


def holding(state: State, caller: Acting, key: SubjectKey, channel: Channel) -> LockRecord | None:
    """The first lock that keeps ``caller`` from changing ``key``'s ``channel``, if one does.

    A lock binds everyone but its locker and the owners there.
    """
    for lock in state.authority.locks_on(state, key, channel):
        if lock.by.id == caller.actor.id or role_at(state, caller, key) is Role.OWNER:
            continue
        return lock
    return None


def unlocked(state: State, caller: Acting, key: SubjectKey, channel: Channel, doing: str) -> None:
    """Refuse with :class:`LockedError` if a lock keeps ``caller`` from changing the channel."""
    lock = holding(state, caller, key, channel)
    if lock is not None:
        message = (
            f"lock {lock.id}, placed by {lock.by.id}, holds {key}'s {channel} as it is"
            f" ({lock.reasoning}); only its locker or an owner may {doing} there. Propose the"
            " change instead, and it goes to the locker as a question"
        )
        raise LockedError(lock, message)


def answer(state: State, caller: Acting, question: QuestionRecord) -> None:
    """Refuse an answer to a question addressed to deciders or owners from someone who isn't."""
    needed = _ADDRESSED.get(question.to or "")
    if needed is None:
        return
    if caller.actor.kind is not ActorKind.HUMAN:
        message = f"question {question.id} asks the {needed}s, and only a person answers for them"
        raise ForbiddenError(message)
    require(state, caller, question.subject, needed, f"answer question {question.id}")


def place(state: State, caller: Acting, key: SubjectKey | None) -> None:
    """Refuse a lock at ``key`` from someone who doesn't decide there, or an agent with no grant."""
    if caller.actor.kind is ActorKind.AGENT:
        if state.authority.locking(caller.actor.id, key) is None:
            message = f"no grant lets agent {caller.actor.id} lock {_where(key)}"
            raise ForbiddenError(message)
        return
    require(state, caller, key, Role.DECIDER, "place a lock")


def lift(state: State, caller: Acting, lock: LockRecord) -> None:
    """Refuse to lift ``lock`` unless ``caller`` placed it or is an owner where it holds.

    Any person who decides where an agent's lock holds may lift it too.
    """
    if lock.by.id == caller.actor.id:
        return
    key = lock.subject
    held = role_at(state, caller, key)
    if held is Role.OWNER:
        return
    if lock.agents and caller.actor.kind is ActorKind.HUMAN and held.covers(Role.DECIDER):
        return
    message = f"lock {lock.id} was placed by {lock.by.id}; only they or an owner may lift it" + (
        ", or a person who decides there, since an agent placed it" if lock.agents else ""
    )
    raise ForbiddenError(message)
