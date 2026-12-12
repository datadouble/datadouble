# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A session's changes: what people decided in it, and how each is undone.

A **change** is one request in which a person decided something: a change
of a subject's decision (a proposal accepted at once, superseding the
decision it replaces), an acceptance, a rejection, a supersession and a
confirmation. They are read from the log, so a session that restarts still
knows them. Each is named by the sequence number of its first event.

Undo never removes events. It writes new ones that put back what was there,
each carrying ``undoes``, the change's number:

- a change: the new decision superseded, and the one it replaced, if any,
  accepted again, as it was;
- an acceptance of a proposal: the decision superseded, leaving the subject
  unresolved;
- a rejection: ``decision.reopened``, which makes the decision a proposal again;
- a supersession: the decision accepted again, as it was;
- a confirmation: ``decision.unconfirmed``.

A change can't be undone once it has been, nor while a later change on the
same subject and channel stands: that one is undone first. Accepting a
decision that was already accepted, to reaffirm it or review a session's
acceptance, can't be undone.
"""

import dataclasses
import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from datadouble.survey.keys import SizeKey, SubjectKey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    DecisionAccepted,
    DecisionConfirmed,
    DecisionProposed,
    DecisionRejected,
    DecisionReopened,
    DecisionStatus,
    DecisionSuperseded,
    DecisionUnconfirmed,
    Event,
    EventEvidence,
    SizesChoice,
)
from datadouble.survey.state import DecisionRecord, State


class ChangeKind(StrEnum):
    """What a person did in one change."""

    CHANGE = "change"
    """Gave a subject a new decision, accepted at once, in place of its current one, if any."""
    ACCEPT = "accept"
    REJECT = "reject"
    SUPERSEDE = "supersede"
    CONFIRM = "confirm"


_BEFORE = {
    ChangeKind.ACCEPT: "proposed",
    ChangeKind.REJECT: "proposed",
    ChangeKind.SUPERSEDE: "accepted",
    ChangeKind.CONFIRM: "adopted",
}


@dataclass(frozen=True, slots=True)
class Change:
    """One change a person made in the open session."""

    id: int
    """The sequence number of its first event."""
    kind: ChangeKind
    actor: Actor
    at: dt.datetime
    decision: int
    """The decision it acted on: for a change, the new one."""
    replaced: int | None
    """For a change, the decision it superseded, if the subject had one."""
    events: tuple[int, ...]
    undone: int | None = None
    """The first event of its undo, once it is undone."""
    again: bool = False
    """For an acceptance, whether the decision was already accepted before it."""

    @property
    def before(self) -> str:
        """What the decision, or the subject, was before the change."""
        if self.kind is ChangeKind.CHANGE:
            return "unresolved" if self.replaced is None else "accepted"
        if self.again:
            return "accepted"
        return _BEFORE[self.kind]


def _undoes(event: Event) -> int | None:
    """The change an undo's event undoes; None for any other event."""
    if isinstance(
        event, DecisionAccepted | DecisionSuperseded | DecisionUnconfirmed | DecisionReopened
    ):
        return event.undoes
    return None


def changes(state: State, events: Sequence[Event]) -> list[Change]:
    """Every change people made in the open session, oldest first; none when no session is open.

    ``events`` is the whole log, in order. Acceptances that adopt a starting
    spec are how the session started, not a change.
    """
    session = state.session
    if session is None:
        return []
    adoptions = {adopted.seq for adopted in state.adopted.values()}
    found: list[Change] = []
    undone: dict[int, int] = {}
    accepted: set[int] = set()
    index = 0
    while index < len(events):
        event = events[index]
        index += 1
        made = None
        if (
            event.seq > session.opened
            and event.actor.kind is ActorKind.HUMAN
            and not any(
                isinstance(item, EventEvidence) and item.event in adoptions
                for item in event.evidence
            )
        ):
            undoes = _undoes(event)
            if undoes is None:
                made = _one(event, events, index, accepted)
            else:
                undone.setdefault(undoes, event.seq)
        if made is None:
            if isinstance(event, DecisionAccepted):
                accepted.add(event.decision)
            continue
        found.append(made)
        index += len(made.events) - 1
        if made.kind in {ChangeKind.ACCEPT, ChangeKind.CHANGE}:
            accepted.add(made.decision)
    return [dataclasses.replace(change, undone=undone.get(change.id)) for change in found]


def _one(event: Event, events: Sequence[Event], after: int, accepted: set[int]) -> Change | None:
    """The change ``event`` starts, reading the events after it for a change's others."""
    at, actor = event.at, event.actor
    match event:
        case DecisionProposed():
            return _changed(event, events, after)
        case DecisionAccepted():
            again = event.decision in accepted
            kind = ChangeKind.ACCEPT
            return Change(
                event.seq, kind, actor, at, event.decision, None, (event.seq,), None, again
            )
        case DecisionRejected():
            kind = ChangeKind.REJECT
        case DecisionSuperseded():
            kind = ChangeKind.SUPERSEDE
        case DecisionConfirmed():
            kind = ChangeKind.CONFIRM
        case _:
            return None
    return Change(event.seq, kind, actor, at, event.decision, None, (event.seq,))


def _changed(proposed: DecisionProposed, events: Sequence[Event], after: int) -> Change | None:
    """A change, if the proposal's own request superseded and accepted at once; else None.

    A change's events are written together, so they follow the proposal directly.
    """
    seq, actor = proposed.seq, proposed.actor
    following = list(events[after : after + 2])
    replaced = None
    first = following[0] if following else None
    if isinstance(first, DecisionSuperseded) and first.by == seq and first.actor == actor:
        replaced = first.decision
        following = following[1:]
    accepted = following[0] if following else None
    if not (
        isinstance(accepted, DecisionAccepted)
        and accepted.decision == seq
        and accepted.actor == actor
        and accepted.undoes is None
    ):
        return None
    written = tuple(range(seq, accepted.seq + 1))
    return Change(seq, ChangeKind.CHANGE, actor, proposed.at, seq, replaced, written)


def extending(state: State, name: str) -> list[str]:
    """The sizes whose accepted decision extends size ``name``."""
    return [
        str(record.subject)
        for record in state.accepted(Channel.SIZES)
        if isinstance(record.choice, SizesChoice) and record.choice.extends == name
    ]


def slot(state: State, change: Change) -> tuple[SubjectKey, Channel]:
    """The subject and channel a change is about, by the subject's current name."""
    record = state.decisions[change.decision]
    return record.subject, record.channel


def why_not(state: State, change: Change, found: Sequence[Change]) -> str | None:
    """Why ``change`` can't be undone now, or None when it can.

    ``found`` is every change of the session, as :func:`changes` gives them.
    """
    if change.undone is not None:
        return f"event {change.undone} already undid it"
    if change.kind is ChangeKind.ACCEPT and change.again:
        return (
            "it accepted a decision that was already accepted, which can't be undone;"
            " change the decision instead"
        )
    where = slot(state, change)
    for later in found:
        if later.id > change.id and later.undone is None and slot(state, later) == where:
            subject, channel = where
            return f"change {later.id} came after it on {subject} {channel}; undo that first"
    record = state.decisions[change.decision]
    held = state.current.get(where)
    problem = _drifted(change, record, held)
    if problem is not None:
        return f"since then, decision {record.id} {problem}"
    if change.kind in {ChangeKind.CHANGE, ChangeKind.ACCEPT} and change.replaced is None:
        subject = record.subject
        if isinstance(subject, SizeKey) and (sizes := extending(state, subject.name)):
            return f"{', '.join(sizes)} extends {subject}; remove or change it first"
    return None


def _drifted(change: Change, record: DecisionRecord, held: int | None) -> str | None:
    """How the decision moved on from what the change left, if it did.

    Only an undo takes back a rejection, a supersession or a confirmation, so
    what else can move a decision on is a session's own event, such as a judge
    pass's supersession.
    """
    kind = change.kind
    if kind in {ChangeKind.CHANGE, ChangeKind.ACCEPT}:
        return None if held == record.id else f"is {record.status}, not current"
    if kind is ChangeKind.CONFIRM and record.status is not DecisionStatus.ACCEPTED:
        return f"is {record.status}"
    if kind is ChangeKind.SUPERSEDE and held is not None:
        return f"was replaced: decision {held} is current"
    return None


def undoing(
    state: State, change: Change, actor: Actor, reasoning: str | None
) -> list[DecisionSuperseded | DecisionAccepted | DecisionReopened | DecisionUnconfirmed]:
    """The events that undo ``change``, which :func:`why_not` allows, written as ``actor``."""
    record = state.decisions[change.decision]
    subject, seq, decision = record.subject, change.id, record.id
    match change.kind:
        case ChangeKind.CHANGE | ChangeKind.ACCEPT:
            written: list[
                DecisionSuperseded | DecisionAccepted | DecisionReopened | DecisionUnconfirmed
            ] = [
                DecisionSuperseded(
                    actor=actor, subject=subject, decision=decision, undoes=seq, reasoning=reasoning
                )
            ]
            if change.replaced is not None:
                written.append(
                    DecisionAccepted(
                        actor=actor,
                        subject=subject,
                        decision=change.replaced,
                        undoes=seq,
                        reasoning=reasoning,
                    )
                )
            return written
        case ChangeKind.REJECT:
            return [
                DecisionReopened(
                    actor=actor, subject=subject, decision=decision, undoes=seq, reasoning=reasoning
                )
            ]
        case ChangeKind.SUPERSEDE:
            return [
                DecisionAccepted(
                    actor=actor, subject=subject, decision=decision, undoes=seq, reasoning=reasoning
                )
            ]
        case _:
            return [
                DecisionUnconfirmed(
                    actor=actor, subject=subject, decision=decision, undoes=seq, reasoning=reasoning
                )
            ]
