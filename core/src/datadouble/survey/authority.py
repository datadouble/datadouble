# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Who may decide what in a survey, as its log records it: role grants, agents' grants and locks.

These are events like any other, so they travel with the survey and hold in
every session that opens it. :class:`Authority` is the part of a survey's
:class:`~datadouble.survey.state.State` that keeps them. It checks what the log
alone can tell: that only a person grants, that an agent accepts or locks only
what a grant lets it, and that a lock names a decision that is accepted. What
a caller's token or sign-in gives them is not in the log, so the session
checks the rest (:mod:`datadouble.survey.rights`).
"""

import datetime as dt
import fnmatch
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from datadouble.survey.keys import SubjectKey, parent
from datadouble.survey.model import (
    Actor,
    ActorKind,
    AgentGranted,
    Channel,
    Choice,
    DecisionKind,
    DecisionStatus,
    GrantRevoked,
    LockLifted,
    LockPlaced,
    Role,
    RoleGranted,
    when,
)

if TYPE_CHECKING:
    from datadouble.survey.state import State

ROWS_LAST: Final = dt.timedelta(days=7)
"""The longest an agent may read real rows on one grant."""

type _Change = Callable[[], None]
type AccessEvent = RoleGranted | AgentGranted | GrantRevoked | LockPlaced | LockLifted
"""The events :class:`Authority` keeps."""


class AuthorityError(Exception):
    """An access event the log can't take; the state turns it into a refusal."""


def covers(within: Iterable[str], key: SubjectKey | None) -> bool:
    """Whether a grant that holds ``within`` some scopes holds for ``key``.

    No scopes means the whole survey, and only that holds for the survey as a
    whole (``key`` None). A scope is a subject key or a glob of keys; it holds
    for each subject it matches and for everything inside one, so ``crm.leads``
    holds for the table and its columns, and ``crm.leads.*`` for its columns only.
    """
    scopes = tuple(within)
    if not scopes:
        return True
    current = key
    while current is not None:
        text = str(current)
        if any(fnmatch.fnmatchcase(text, scope) for scope in scopes):
            return True
        current = parent(current)
    return False


@dataclass(slots=True)
class RoleRecord:
    """A role a person holds, in the whole survey or within some subjects."""

    id: int
    holder: str
    role: Role
    within: tuple[str, ...]
    by: Actor
    at: dt.datetime
    revoked: int | None = None
    """The ``grant.revoked`` event that ended it."""

    @property
    def named(self) -> str:
        """The grant in words, for messages: what it gives whom, who gave it, and when."""
        return f"the {self.role} role {self.by.id} granted {self.holder} at {when(self.at)}"


@dataclass(slots=True)
class AgentRecord:
    """What an agent may accept, lock or read, within some subjects."""

    id: int
    agent: str
    accept: tuple[DecisionKind, ...]
    lock: bool
    within: tuple[str, ...]
    by: Actor
    at: dt.datetime
    revoked: int | None = None
    rows_until: dt.datetime | None = None
    """When it stops letting the agent read real rows; None if it never did, or a session has
    closed since."""

    @property
    def named(self) -> str:
        """The grant in words, for messages: which agent, who gave it, and when."""
        return f"the grant {self.by.id} gave agent {self.agent} at {when(self.at)}"


@dataclass(slots=True)
class LockRecord:
    """A lock: on a decision, a subject and what is inside it, or a policy."""

    id: int
    subject: SubjectKey | None
    """The subject the lock covers, with all inside it, or the locked decision's subject."""
    decision: int | None
    policy: str | None
    by: Actor
    reasoning: str
    at: dt.datetime
    lifted: int | None = None
    """The ``lock.lifted`` event that ended it."""

    @property
    def named(self) -> str:
        """The lock in words, for messages: what it holds, who placed it, and when."""
        what = (
            f"policy {self.policy}"
            if self.policy is not None
            else "the survey as a whole"
            if self.subject is None
            else str(self.subject)
        )
        return f"the lock {self.by.id} placed on {what} at {when(self.at)}"

    @property
    def agents(self) -> bool:
        """Whether an agent placed it, so any person who decides there may lift it."""
        return self.by.kind is ActorKind.AGENT


class Authority:
    """The role grants, agents' grants and locks a survey's log holds."""

    def __init__(self) -> None:
        """No grants and no locks."""
        self.roles: dict[int, RoleRecord] = {}
        self.agents: dict[int, AgentRecord] = {}
        self.locks: dict[int, LockRecord] = {}

    # Reading

    def role_at(self, person: str, base: Role, key: SubjectKey | None) -> Role:
        """The strongest role ``person`` holds at ``key``: ``base``, or a live grant's there."""
        best = base
        for record in self.roles.values():
            if (
                record.revoked is None
                and record.holder == person
                and covers(record.within, key)
                and record.role.covers(best)
            ):
                best = record.role
        return best

    def granted(self, holder: str) -> tuple[list[RoleRecord], list[AgentRecord]]:
        """The live role grants and agents' grants that name ``holder``."""
        roles = [r for r in self.roles.values() if r.holder == holder and r.revoked is None]
        agents = [r for r in self.agents.values() if r.agent == holder and r.revoked is None]
        return roles, agents

    def accepting(self, agent: str, key: SubjectKey, choice: Choice) -> AgentRecord | None:
        """The live grant that lets ``agent`` accept ``choice`` on ``key``, if one does."""
        for record in self.agents.values():
            if (
                record.revoked is None
                and record.agent == agent
                and covers(record.within, key)
                and any(kind.covers(choice) for kind in record.accept)
            ):
                return record
        return None

    def locking(self, agent: str, key: SubjectKey | None) -> AgentRecord | None:
        """The live grant that lets ``agent`` place a lock at ``key``, if one does."""
        for record in self.agents.values():
            if (
                record.revoked is None
                and record.agent == agent
                and record.lock
                and covers(record.within, key)
            ):
                return record
        return None

    def reading(self, agent: str, table: SubjectKey, now: dt.datetime) -> AgentRecord | None:
        """The live grant that lets ``agent`` read real rows of ``table`` at ``now``, if any."""
        for record in self.agents.values():
            if (
                record.revoked is None
                and record.agent == agent
                and record.rows_until is not None
                and now < record.rows_until
                and covers(record.within, table)
            ):
                return record
        return None

    def end_rows(self) -> None:
        """End every agent's reading of real rows, as closing a session does."""
        for record in self.agents.values():
            record.rows_until = None

    def live_locks(self) -> list[LockRecord]:
        """Locks not lifted, oldest first."""
        return [record for record in self.locks.values() if record.lifted is None]

    def locks_on(self, state: "State", key: SubjectKey, channel: Channel) -> list[LockRecord]:
        """The live locks that hold a subject's channel as it is, oldest first.

        A subject's lock holds every channel of the subject and of each subject
        inside it. A decision's lock holds its channel while the decision is the
        accepted one there. A policy's lock holds no subject's channel.
        """
        resolved = state.resolve(key)
        found: list[LockRecord] = []
        for record in self.live_locks():
            if record.decision is not None:
                if state.current.get((resolved, channel)) == record.decision:
                    found.append(record)
            elif record.subject is not None and _inside(state, resolved, record.subject):
                found.append(record)
        return found

    def locks_at(self, state: "State", key: SubjectKey) -> list[LockRecord]:
        """The live locks that hold anything of ``key``: its own, and those of what holds it."""
        resolved = state.resolve(key)
        found: list[LockRecord] = []
        for record in self.live_locks():
            if record.subject is None:
                continue
            if record.decision is not None:
                if state.resolve(record.subject) == resolved:
                    found.append(record)
            elif _inside(state, resolved, record.subject):
                found.append(record)
        return found

    # Changing

    def plan(self, event: AccessEvent, state: "State") -> _Change:
        """Check ``event`` against the log, and return the change it makes."""
        if isinstance(event, LockPlaced):
            return self._placed(event, state)
        if isinstance(event, LockLifted):
            return self._lifted(event, state)
        return self._grant(event)

    def _grant(self, event: RoleGranted | AgentGranted | GrantRevoked) -> _Change:
        if event.actor.kind is not ActorKind.HUMAN:
            message = (
                f"only a person grants and revokes roles and agents' rights, not {event.actor.id}"
            )
            raise AuthorityError(message)
        if event.subject is not None:
            message = "a grant is about the survey as a whole, not a subject"
            raise AuthorityError(message)
        if isinstance(event, GrantRevoked):
            return self._revoked(event)
        if isinstance(event, RoleGranted):
            record = RoleRecord(
                event.seq, event.holder, event.role, event.within, event.actor, event.at
            )
            return lambda: self.roles.__setitem__(event.seq, record)
        agent = AgentRecord(
            event.seq,
            event.agent,
            event.accept,
            event.lock,
            event.within,
            event.actor,
            event.at,
            # Capped here too, since a log may come from anywhere.
            rows_until=None
            if event.rows_until is None
            else min(event.rows_until, event.at + ROWS_LAST),
        )
        return lambda: self.agents.__setitem__(event.seq, agent)

    def _revoked(self, event: GrantRevoked) -> _Change:
        granted = self.roles.get(event.grant) or self.agents.get(event.grant)
        if granted is None:
            message = "the survey has no such grant"
            raise AuthorityError(message)
        if granted.revoked is not None:
            message = f"{granted.named} was already revoked"
            raise AuthorityError(message)

        def change() -> None:
            granted.revoked = event.seq

        return change

    def _placed(self, event: LockPlaced, state: "State") -> _Change:
        actor = event.actor
        subject = None if event.subject is None else state.resolve(event.subject)
        if actor.kind not in {ActorKind.HUMAN, ActorKind.AGENT}:
            message = f"a person or an agent places a lock, not {actor.id}"
            raise AuthorityError(message)
        if actor.kind is ActorKind.AGENT and self.locking(actor.id, subject) is None:
            where = "the survey as a whole" if subject is None else str(subject)
            message = f"no grant lets agent {actor.id} lock {where}"
            raise AuthorityError(message)
        if event.decision is not None:
            decision = state.decisions.get(event.decision)
            if decision is None or decision.status is not DecisionStatus.ACCEPTED:
                said = (
                    "the survey has no such decision"
                    if decision is None
                    else f"{decision.named} is {decision.status}"
                )
                message = f"a lock settles an accepted decision, and {said}"
                raise AuthorityError(message)
            if decision.subject != subject:
                message = (
                    f"the lock names {subject}, but {decision.named} is filed under"
                    f" {decision.subject}"
                )
                raise AuthorityError(message)
            held = [lock for lock in self.live_locks() if lock.decision == event.decision]
            if held:
                message = f"{held[0].named} already holds {decision.named}"
                raise AuthorityError(message)
        record = LockRecord(
            event.seq,
            subject,
            event.decision,
            event.policy,
            actor,
            event.reasoning or "",
            event.at,
        )
        return lambda: self.locks.__setitem__(event.seq, record)

    def _lifted(self, event: LockLifted, state: "State") -> _Change:
        record = self.locks.get(event.lock)
        if record is None:
            message = "the survey has no such lock"
            raise AuthorityError(message)
        if record.lifted is not None:
            message = f"{record.named} was already lifted"
            raise AuthorityError(message)
        given = None if event.subject is None else state.resolve(event.subject)
        held = None if record.subject is None else state.resolve(record.subject)
        if given != held:
            message = f"the lift names {given}, but {record.named} holds {held}"
            raise AuthorityError(message)
        actor = event.actor
        if actor.kind not in {ActorKind.HUMAN, ActorKind.AGENT}:
            message = f"a person or an agent lifts a lock, not {actor.id}"
            raise AuthorityError(message)
        if actor.kind is ActorKind.AGENT and actor.id != record.by.id:
            message = f"agent {actor.id} lifts only its own locks"
            raise AuthorityError(message)

        def change() -> None:
            record.lifted = event.seq

        return change


def _inside(state: "State", key: SubjectKey, outer: SubjectKey) -> bool:
    current: SubjectKey | None = key
    target = state.resolve(outer)
    while current is not None:
        if current == target:
            return True
        current = parent(current)
    return False
