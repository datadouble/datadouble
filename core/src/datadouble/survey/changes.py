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
- a confirmation: ``decision.unconfirmed``;
- a batch, a person's acceptance of what waits inside a scope: the undo of
  each acceptance, confirmation and keep in it, all at once;
- an addition of a code base: ``code.removed``, and its uses contradicted;
- a removal of a code base: ``code.added`` at the revision it left, with the
  uses it had observed again.

A change can't be undone once it has been, nor while a later change on the
same subject and channel, or the same code base, stands: that one is undone
first. A batch is undone whole or not at all. Accepting a
decision that was already accepted, to reaffirm it or review a session's
acceptance, can't be undone.
"""

import dataclasses
import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from datadouble.survey.keys import CodeKey, SizeKey, SubjectKey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Batch,
    Channel,
    CodeAdded,
    CodeRemoved,
    CodeUseFact,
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
    FactObserved,
    SizesChoice,
    when,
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
    ADD_CODE = "add_code"
    """Added a code base, with the uses a scan of it found."""
    REMOVE_CODE = "remove_code"
    BATCH = "batch"
    """Accepted proposals, confirmed decisions and kept undecided subjects inside a scope."""


_BEFORE = {
    ChangeKind.ACCEPT: "proposed",
    ChangeKind.REJECT: "proposed",
    ChangeKind.SUPERSEDE: "accepted",
    ChangeKind.CONFIRM: "adopted",
    ChangeKind.ADD_CODE: "absent",
    ChangeKind.REMOVE_CODE: "present",
    ChangeKind.BATCH: "waiting",
}


@dataclass(frozen=True, slots=True)
class Change:
    """One change a person made in the open session."""

    id: int
    """The sequence number of its first event."""
    kind: ChangeKind
    actor: Actor
    at: dt.datetime
    decision: int | None
    """The decision it acted on: for a change, the new one; None for a code base's change."""
    replaced: int | None
    """For a change, the decision it superseded, if the subject had one."""
    events: tuple[int, ...]
    undone: int | None = None
    """The first event of its undo, once it is undone."""
    again: bool = False
    """For an acceptance, whether the decision was already accepted before it."""
    code: CodeKey | None = None
    """For a code base's change, the code base at the revision it added or removed."""
    unreviewed: bool = False
    """For a confirmation, whether it confirmed a decision a session or an agent accepted."""
    batch: Batch | None = None
    """For a batch, what it covered."""
    items: tuple["Change", ...] = ()
    """For a batch, the change it made to each subject: an acceptance, confirmation or change."""

    @property
    def before(self) -> str:
        """What the decision, or the subject, was before the change."""
        if self.kind is ChangeKind.CHANGE:
            return "unresolved" if self.replaced is None else "accepted"
        if self.again:
            return "accepted"
        if self.unreviewed:
            return "unreviewed"
        return _BEFORE[self.kind]


def _batch(event: Event) -> Batch | None:
    """The batch an event was part of; None for any other event."""
    if isinstance(event, DecisionProposed | DecisionAccepted | DecisionConfirmed):
        return event.batch
    return None


def _undoes(event: Event) -> int | None:
    """The change an undo's event undoes; None for any other event."""
    if isinstance(
        event,
        DecisionAccepted
        | DecisionSuperseded
        | DecisionUnconfirmed
        | DecisionReopened
        | CodeAdded
        | CodeRemoved,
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
            batch = _batch(event)
            if undoes is not None:
                undone.setdefault(undoes, event.seq)
            elif batch is not None:
                made = _batched(state, event, batch, events, index)
            else:
                made = _one(state, event, events, index, accepted)
        if made is None:
            if isinstance(event, DecisionAccepted):
                accepted.add(event.decision)
            continue
        found.append(made)
        index += len(made.events) - 1
        for each in made.items or (made,):
            if each.kind in {ChangeKind.ACCEPT, ChangeKind.CHANGE}:
                accepted.add(_decided(each))
    return [dataclasses.replace(change, undone=undone.get(change.id)) for change in found]


def _batched(
    state: State, event: Event, batch: Batch, events: Sequence[Event], after: int
) -> Change:
    """A batch: ``event`` and the events after it that name the same batch, by the same person.

    A batch's events are written together, so they follow one another
    directly. A keep is a proposal followed by its acceptance.
    """
    written = [event]
    for found in events[after:]:
        if found.actor != event.actor or _batch(found) != batch:
            break
        written.append(found)
    items: list[Change] = []
    for each in written:
        at, actor = each.at, each.actor
        match each:
            case DecisionProposed():
                pair = (each.seq, each.seq + 1)
                items.append(Change(each.seq, ChangeKind.CHANGE, actor, at, each.seq, None, pair))
            case DecisionConfirmed():
                items.append(_confirmation(state, each))
            case DecisionAccepted() if not items or items[-1].decision != each.decision:
                kind = ChangeKind.ACCEPT
                items.append(Change(each.seq, kind, actor, at, each.decision, None, (each.seq,)))
            case _:
                pass
    seqs = tuple(each.seq for each in written)
    return Change(
        event.seq,
        ChangeKind.BATCH,
        event.actor,
        event.at,
        None,
        None,
        seqs,
        batch=batch,
        items=tuple(items),
    )


def _one(
    state: State, event: Event, events: Sequence[Event], after: int, accepted: set[int]
) -> Change | None:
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
            return _confirmation(state, event)
        case CodeAdded(subject=CodeKey() as code) | CodeRemoved(subject=CodeKey() as code):
            return _coded(event, code, events, after)
        case _:
            return None
    return Change(event.seq, kind, actor, at, event.decision, None, (event.seq,))


def _confirmation(state: State, event: DecisionConfirmed) -> Change:
    """A confirmation, of a decision adopted from a starting spec or one no person accepted."""
    unreviewed = not state.decisions[event.decision].adopted
    kind, seq = ChangeKind.CONFIRM, event.seq
    return Change(
        seq, kind, event.actor, event.at, event.decision, None, (seq,), unreviewed=unreviewed
    )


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


def _coded(
    event: CodeAdded | CodeRemoved, key: CodeKey, events: Sequence[Event], after: int
) -> Change:
    """A code base's addition with the uses its scan found, or its removal."""
    written = [event.seq]
    if isinstance(event, CodeAdded):
        for found in events[after:]:
            if not (
                isinstance(found, FactObserved)
                and isinstance(found.fact, CodeUseFact)
                and found.fact.code == key
                and found.actor == event.actor
            ):
                break
            written.append(found.seq)
        kind = ChangeKind.ADD_CODE
    else:
        kind = ChangeKind.REMOVE_CODE
    return Change(event.seq, kind, event.actor, event.at, None, None, tuple(written), code=key)


def extending(state: State, name: str) -> list[str]:
    """The sizes whose accepted decision extends size ``name``."""
    return [
        str(record.subject)
        for record in state.accepted(Channel.SIZES)
        if isinstance(record.choice, SizesChoice) and record.choice.extends == name
    ]


def slot(state: State, change: Change) -> tuple[SubjectKey, Channel | None]:
    """The subject and channel a change is about, by the subject's current name.

    A code base's change is about the code base at the revision it added or
    removed, on no channel.
    """
    if change.code is not None:
        return change.code, None
    record = state.decisions[_decided(change)]
    return record.subject, record.channel


def _decided(change: Change) -> int:
    """The decision a change acted on; only a code base's change has none, and asks for none."""
    return change.id if change.decision is None else change.decision


def _same(state: State, one: Change, other: Change) -> bool:
    """Whether two changes are on one subject and channel, or one code base.

    A batch is on every subject and channel its items are.
    """
    if one.items or other.items:
        return any(
            _same(state, mine, theirs)
            for mine in one.items or (one,)
            for theirs in other.items or (other,)
        )
    if one.code is not None or other.code is not None:
        return one.code is not None and other.code is not None and one.code.name == other.code.name
    return slot(state, one) == slot(state, other)


def why_not(state: State, change: Change, found: Sequence[Change]) -> str | None:
    """Why ``change`` can't be undone now, in plain words, or None when it can.

    ``found`` is every change of the session, as :func:`changes` gives them. The
    words name who and when rather than event or decision numbers, which a
    person reading them can't use; the change's own fields carry the numbers.
    """
    if change.undone is not None:
        return "it was already undone"
    if change.kind is ChangeKind.ACCEPT and change.again:
        return (
            "it accepted a decision that was already accepted, which can't be undone;"
            " change the decision instead"
        )
    for later in found:
        if later.id > change.id and later.undone is None and _same(state, change, later):
            mine = next(each for each in change.items or (change,) if _same(state, each, later))
            subject, channel = slot(state, mine)
            where = (
                f"code base {subject.name}"
                if isinstance(subject, CodeKey)
                else f"{subject} {channel}"
            )
            return (
                f"a later change on {where}, by {later.actor.id} at {when(later.at)},"
                " came after it; undo that first"
            )
    if change.code is not None:
        return _code_drifted(state, change, change.code)
    for each in change.items:
        problem = _decision_drifted(state, each)
        if problem is not None:
            return f"on {slot(state, each)[0]}, {problem}"
    return None if change.items else _decision_drifted(state, change)


def _decision_drifted(state: State, change: Change) -> str | None:
    """Why a decision's change can't be undone as the survey stands, or None."""
    where = slot(state, change)
    record = state.decisions[_decided(change)]
    held = state.current.get((where[0], record.channel))
    problem = _drifted(change, record, held)
    if problem is not None:
        return f"since then, the decision it made {problem}"
    if change.kind in {ChangeKind.CHANGE, ChangeKind.ACCEPT} and change.replaced is None:
        subject = record.subject
        if isinstance(subject, SizeKey) and (sizes := extending(state, subject.name)):
            return f"{', '.join(sizes)} extends {subject}; remove or change it first"
    return None


def _code_drifted(state: State, change: Change, code: CodeKey) -> str | None:
    """Why a code base's change can't be undone as the survey stands, or None."""
    current = state.code.get(code.name)
    if change.kind is ChangeKind.ADD_CODE and current is None:
        return f"code base {code.name} is no longer in the survey"
    if change.kind is ChangeKind.REMOVE_CODE and current is not None:
        return f"code base {code.name} is in the survey again, at {current}"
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
    if kind is ChangeKind.CONFIRM and not record.confirmed:
        return "was accepted again"
    if kind is ChangeKind.SUPERSEDE and held is not None:
        return "was replaced by a newer one"
    return None


type Undoing = DecisionSuperseded | DecisionAccepted | DecisionReopened | DecisionUnconfirmed
"""An event an undo writes for a decision's change."""


def undoing(
    state: State, change: Change, actor: Actor, reasoning: str | None, undoes: int | None = None
) -> list[Undoing]:
    """The events that undo a decision's ``change``, which :func:`why_not` allows, as ``actor``.

    A batch's undo undoes each of its items, every event naming the batch.
    ``undoes`` is the change the events name, when it isn't ``change`` itself.
    A code base's change is undone by the session, which scans and records its uses.
    """
    if change.items:
        return [
            event
            for each in change.items
            for event in undoing(state, each, actor, reasoning, change.id)
        ]
    record = state.decisions[_decided(change)]
    subject, decision = record.subject, record.id
    seq = change.id if undoes is None else undoes
    match change.kind:
        case ChangeKind.ACCEPT | ChangeKind.REJECT:
            # An acceptance of a proposal, like a rejection, leaves it proposed again.
            return [
                DecisionReopened(
                    actor=actor, subject=subject, decision=decision, undoes=seq, reasoning=reasoning
                )
            ]
        case ChangeKind.CHANGE:
            written: list[Undoing] = [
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
