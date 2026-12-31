# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The survey's current state, built by applying its events in order.

The state is never stored. Opening a survey replays its log into a fresh
:class:`State`, and each new event is applied after it is written, so the
state is always exactly what the log says. :meth:`State.check` refuses an
event the state can't take, such as accepting a decision that was rejected,
before it is written; replay checks every event again, so a log edited by
hand can't put the state somewhere the rules don't allow.
"""

import datetime as dt
import fnmatch
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from datadouble.resolve import ends_with
from datadouble.spec import (
    ExpressionRule,
    FakerRule,
    ScrubRule,
    ShortenOptions,
    anonymizes,
    shortens,
)
from datadouble.survey.authority import Authority, AuthorityError
from datadouble.survey.keys import (
    CodeKey,
    ColumnKey,
    PathKey,
    PatternKey,
    PolicyKey,
    SizeKey,
    SubjectKey,
    TableKey,
    parent,
    rebase,
    with_parent,
)
from datadouble.survey.model import (
    POLICY_PREFIX,
    Actor,
    ActorId,
    ActorKind,
    AgentGranted,
    Budget,
    BudgetSet,
    Channel,
    Choice,
    CodeAdded,
    CodeRemoved,
    CodeUpdated,
    CodeUseFact,
    DecisionAccepted,
    DecisionAmended,
    DecisionConfirmed,
    DecisionFlaggedStale,
    DecisionProposed,
    DecisionRejected,
    DecisionReopened,
    DecisionStatus,
    DecisionSuperseded,
    DecisionSupported,
    DecisionUnconfirmed,
    Disposition,
    DispositionChoice,
    Event,
    EventEvidence,
    Evidence,
    Fact,
    FactContradicted,
    FactObserved,
    FactRemapped,
    GrantRevoked,
    HandlingChoice,
    Header,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    LockLifted,
    LockPlaced,
    Method,
    PolicyChoice,
    PreviewViewed,
    QuestionAnswered,
    QuestionAsked,
    QuestionWithdrawn,
    RoleGranted,
    RowsRead,
    SessionClosed,
    SessionMode,
    SessionOpened,
    SpecAdopted,
    SpecRendered,
    SubjectRenamed,
    when,
)

if TYPE_CHECKING:
    from datadouble.names import SpecName


class SurveyError(Exception):
    """A survey that can't be read, or an event it can't take."""


class RefusedError(SurveyError):
    """An event the survey's state does not allow, such as accepting a rejected decision."""


class QuestionStatus(StrEnum):
    """Where a question stands."""

    OPEN = "open"
    ANSWERED = "answered"
    WITHDRAWN = "withdrawn"


@dataclass(slots=True)
class FactRecord:
    """A fact, and whether it still holds."""

    id: int
    subject: SubjectKey
    fact: Fact
    actor: Actor
    at: dt.datetime
    contradicted: int | None = None
    """The ``fact.contradicted`` event that says it no longer holds."""

    @property
    def named(self) -> str:
        """The fact in words, for messages: what it is about, who observed it, and when."""
        return (
            f"the {self.fact.fact} fact on {self.subject} that {self.actor.id} observed at"
            f" {when(self.at)}"
        )


class Review(StrEnum):
    """Whether a person has looked at an accepted decision.

    - ``reviewed``: a person accepted it in a session, or confirmed it, or a
      policy a person accepted made it.
    - ``adopted``: its owner accepted it from a starting spec, and nobody has
      confirmed it in a session.
    - ``unreviewed``: a session, or an agent an owner's grant lets accept it, accepted
      it, and no person has accepted or confirmed it since.
    """

    REVIEWED = "reviewed"
    ADOPTED = "adopted"
    UNREVIEWED = "unreviewed"


@dataclass(slots=True)
class DecisionRecord:
    """A decision and where it stands."""

    id: int
    subject: SubjectKey
    choice: Choice
    proposed_by: Actor
    reasoning: str | None
    rests_on: tuple[int, ...]
    evidence: tuple[Evidence, ...]
    version: int
    """The sequence number of the last event about the decision."""
    at: dt.datetime
    """When it was proposed."""
    status: DecisionStatus = DecisionStatus.PROPOSED
    decided_by: Actor | None = None
    """Who accepted or rejected it."""
    superseded_by: int | None = None
    stale: tuple[int, ...] = ()
    """The facts and decisions it rests on that changed since it was last accepted."""
    adopted: bool = False
    """Whether its acceptance cites a starting spec's ``spec.adopted`` event."""
    confirmed: bool = False
    """Whether a person confirmed it in a session: adopted, or accepted by a session or agent."""
    supporters: tuple[Actor, ...] = ()
    """Who else proposed the same choice while it was open, in order."""
    batched: bool = False
    """Whether a person's batch, rather than a person reading it, accepted or confirmed it."""

    @property
    def channel(self) -> Channel:
        """The channel the decision is on."""
        return Channel(self.choice.channel)

    @property
    def named(self) -> str:
        """The decision in words, for messages: subject, channel, who proposed it, and when.

        One adopted from a starting spec says so, since nobody proposed it in a session.
        """
        if self.adopted:
            return f"the {self.channel} decision on {self.subject} from the starting spec"
        return (
            f"the {self.channel} decision on {self.subject} that {self.proposed_by.id} proposed"
            f" at {when(self.at)}"
        )

    @property
    def review(self) -> Review | None:
        """Whether a person has looked at it, for an accepted decision; None for any other."""
        if self.status is not DecisionStatus.ACCEPTED or self.decided_by is None:
            return None
        if self.decided_by.kind is ActorKind.POLICY:
            return Review.REVIEWED
        if self.decided_by.kind is not ActorKind.HUMAN:
            return Review.REVIEWED if self.confirmed else Review.UNREVIEWED
        if self.adopted and not self.confirmed:
            return Review.ADOPTED
        return Review.REVIEWED

    @property
    def reviewed(self) -> bool:
        """Whether a person accepted it in a session, or confirmed it.

        A decision a policy made counts as reviewed, since a person accepted the policy.
        """
        return self.review is Review.REVIEWED

    @property
    def vouched(self) -> bool:
        """Whether somebody stands behind its acceptance, and not the survey alone.

        A person does, through a spec or a policy too, and so does an agent
        somebody let decide.
        """
        return (
            self.adopted
            or self.confirmed
            or self.policy is not None
            or (self.decided_by is not None and self.decided_by.kind is not ActorKind.SESSION)
        )

    @property
    def policy(self) -> PolicyKey | None:
        """The policy that decided it, if one did."""
        return policy_of(self.decided_by)

    @property
    def binding(self) -> bool:
        """Whether a policy must leave it alone: a person proposed or decided it.

        A decision a person confirmed is theirs too. A keep for what a spec's
        silence says, ``keep_real`` or ``keep``, is not binding when drift or
        adoption proposed it, or a batch made it a person's, even though a
        person accepted it: a policy may decide what nobody wrote a rule for.
        Neither is such a ``shorten``: it says how much text to keep, and
        nothing about the personal data in it.
        """
        return self._personal and not (
            self._silent and (self.choice in _SILENCE or shortening(self.choice))
        )

    @property
    def _personal(self) -> bool:
        """Whether a person proposed, decided or confirmed it."""
        return self.confirmed or ActorKind.HUMAN in {
            self.proposed_by.kind,
            None if self.decided_by is None else self.decided_by.kind,
        }

    @property
    def _silent(self) -> bool:
        """Whether a spec file or a batch gave it, rather than somebody looking at the subject."""
        return self.proposed_by.kind is ActorKind.UNKNOWN or self.batched

    def binds(self, choice: Choice) -> bool:
        """Whether a policy that decides ``choice`` must leave it alone.

        A ``shorten`` that a person agreed with gives way only to a rule that
        anonymizes: a policy that keeps real values has no reason to undo it.
        """
        return self.binding or (self._personal and shortening(self.choice) and not protects(choice))


@dataclass(slots=True)
class QuestionRecord:
    """A question and its answer, if it has one."""

    id: int
    subject: SubjectKey | None
    question: str
    asked_by: Actor
    to: str | None
    about: tuple[int, ...]
    at: dt.datetime
    status: QuestionStatus = QuestionStatus.OPEN
    answer: str | None = None
    choices: tuple[Choice, ...] = ()

    @property
    def named(self) -> str:
        """The question in words, for messages: who asked it, about what, and when."""
        about = "" if self.subject is None else f" about {self.subject}"
        return f"the question {self.asked_by.id} asked{about} at {when(self.at)}"


@dataclass(slots=True)
class InquiryRecord:
    """An inquiry: what was asked, and how it ended, if it has."""

    id: int
    subject: SubjectKey
    asked: InquiryAsked
    outcome: InquiryOutcome | None = None
    """None while it runs."""
    ended: int | None = None
    """The ``inquiry.ended`` event."""
    facts: tuple[int, ...] = ()
    error: str | None = None

    @property
    def kind(self) -> InquiryKind:
        """The kind of inquiry."""
        return self.asked.inquiry

    @property
    def named(self) -> str:
        """The inquiry in words, for messages: its kind, subject, who asked it, and when."""
        return (
            f"the {self.kind} inquiry on {self.subject} that {self.asked.actor.id} asked at"
            f" {when(self.asked.at)}"
        )


@dataclass(slots=True)
class SubjectRecord:
    """Everything filed under one subject, by sequence number."""

    key: SubjectKey
    events: list[int] = field(default_factory=list[int])
    facts: list[int] = field(default_factory=list[int])
    decisions: list[int] = field(default_factory=list[int])
    questions: list[int] = field(default_factory=list[int])
    inquiries: list[int] = field(default_factory=list[int])
    aliases: list[SubjectKey] = field(default_factory=list[SubjectKey])
    """Names the subject had before, oldest first."""

    @property
    def version(self) -> int:
        """The sequence number of the subject's last event."""
        return self.events[-1]


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """The open session."""

    opened: int
    actor: Actor
    mode: SessionMode
    owner: str
    at: dt.datetime


@dataclass(frozen=True, slots=True)
class Unresolved:
    """What still needs someone's attention."""

    proposed: int
    """Decisions proposed and neither accepted nor rejected."""
    stale: int
    """Live decisions flagged stale."""
    questions: int
    """Open questions."""
    unreviewed: int
    """Accepted decisions a session accepted and no person has since."""
    adopted: int
    """Decisions adopted from a starting spec that no person has confirmed."""


_SUBJECTS: dict[Channel, tuple[type, ...]] = {
    Channel.SIZES: (SizeKey,),
    Channel.DISPOSITION: (TableKey, PatternKey),
    Channel.HANDLING: (ColumnKey, PathKey),
    Channel.RELATIONS: (ColumnKey,),
    Channel.POLICY: (PolicyKey,),
    Channel.TIME: (TableKey,),
}

_FACT_SUBJECTS: dict[str, tuple[type, ...]] = {
    "count": (TableKey,),
    "volume": (TableKey,),
    "structure": (ColumnKey,),
    "shape": (ColumnKey, PathKey),
    "distinct": (ColumnKey, PathKey),
    "verdict": (ColumnKey, PathKey),
    "label": (ColumnKey, PathKey),
    "example": (ColumnKey, PathKey),
    "reference": (ColumnKey,),
    "code_use": (TableKey, ColumnKey, PathKey),
    "rule_trial": (ColumnKey, PathKey),
    "time": (TableKey,),
    "core": (TableKey,),
    "tie": (ColumnKey,),
    "seed": (TableKey,),
    "log": (TableKey,),
}

_INQUIRY_SUBJECTS: dict[InquiryKind, tuple[type, ...]] = {
    InquiryKind.COUNT: (TableKey,),
    InquiryKind.SHAPE: (ColumnKey, PathKey),
    InquiryKind.DISTINCT: (ColumnKey, PathKey),
    InquiryKind.VERDICT: (ColumnKey, PathKey),
    InquiryKind.EXAMPLE: (ColumnKey, PathKey),
    InquiryKind.TRY_RULE: (ColumnKey, PathKey),
    InquiryKind.REFERENCES: (ColumnKey,),
    InquiryKind.SURVEY: (TableKey,),
    InquiryKind.CONNECTIONS: (TableKey,),
}

_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})
_CONFIRMABLE = frozenset({ActorKind.SESSION, ActorKind.UNKNOWN, ActorKind.AGENT})
"""Who accepts decisions that stay unreviewed until a person accepts or confirms them."""

_SILENCE: tuple[Choice, ...] = (
    HandlingChoice(method=Method.KEEP_REAL),
    DispositionChoice(disposition=Disposition.KEEP),
)
"""What a spec says about a column or table it doesn't name."""


def shortening(choice: Choice) -> bool:
    """Whether a choice only shortens a column, and so keeps real text."""
    return isinstance(choice, HandlingChoice) and choice.method is Method.SHORTEN


def protects(choice: Choice) -> bool:
    """Whether a choice gives its subject a rule that anonymizes."""
    return (
        isinstance(choice, HandlingChoice) and choice.rule is not None and anonymizes(choice.rule)
    )


def carries(decides: Choice, choice: Choice) -> bool:
    """Whether ``choice`` is what a policy decides: its own choice, or its scrub with a cut kept."""
    if choice == decides:
        return True
    return (
        isinstance(decides, HandlingChoice)
        and isinstance(choice, HandlingChoice)
        and isinstance(decides.rule, ScrubRule)
        and isinstance(choice.rule, ScrubRule)
        and decides.rule.shorten is None
        and with_cut(decides, decides.rule, choice.rule.shorten) == choice
    )


def with_cut(choice: HandlingChoice, rule: ScrubRule, cut: ShortenOptions | None) -> HandlingChoice:
    """``choice``, whose rule is ``rule``, also making ``cut``."""
    return choice.model_copy(update={"rule": rule.model_copy(update={"shorten": cut})})


type _Change = Callable[[], None]


def _unchanged() -> None:
    """The change an event that records only that it happened makes: none."""


def policy_of(actor: Actor | None) -> PolicyKey | None:
    """The policy an actor is, if it is one."""
    if actor is None or actor.kind is not ActorKind.POLICY:
        return None
    return PolicyKey(actor.id.removeprefix(POLICY_PREFIX))


def policy_actor(key: PolicyKey) -> Actor:
    """The actor a policy decides as, ``policy/<name>``."""
    return Actor(id=str(key), kind=ActorKind.POLICY)


_POLICY_EVENTS = (DecisionProposed, DecisionAccepted, DecisionSuperseded)
"""What a policy's actor may write: its decisions, and the ones they replace."""


def _noun(key: SubjectKey) -> str:
    return type(key).__name__.removesuffix("Key").lower()


def within(key: SubjectKey, outer: SubjectKey) -> bool:
    """Whether ``key`` is ``outer`` or sits inside it, as a column sits in its table."""
    current: SubjectKey | None = key
    while current is not None:
        if current == outer:
            return True
        current = parent(current)
    return False


def resolve_key(key: SubjectKey, aliases: Mapping[SubjectKey, SubjectKey]) -> SubjectKey:
    """The subject's current name under ``aliases``: renames of it and of what holds it."""
    target = aliases.get(key)
    if target is not None:
        return target
    outer = parent(key)
    if outer is None:
        return key
    moved = resolve_key(outer, aliases)
    if moved == outer:
        return key
    rebuilt = with_parent(key, moved)
    return aliases.get(rebuilt, rebuilt)


@dataclass(frozen=True, slots=True)
class Coverage:
    """A table pattern's accepted disposition, which a table it matches takes."""

    pattern: PatternKey
    disposition: Disposition
    """``exclude`` or ``structure_only``."""
    decision: int
    """The pattern's accepted decision."""


_STRENGTH = (Disposition.EXCLUDE, Disposition.STRUCTURE_ONLY)
"""What a pattern can give a table, strongest first: a build excludes a table both match."""


def matches(pattern: PatternKey, table: TableKey, *, case_sensitive: bool) -> bool:
    """Whether a table pattern matches a table, part by part from the right, as a build does."""

    def fold(text: str) -> str:
        return text if case_sensitive else text.casefold()

    def same(piece: str, part: str) -> bool:
        return fnmatch.fnmatchcase(fold(part), fold(piece))

    return ends_with(table.parts, pattern.glob.split("."), same)


class State:
    """What a survey's log says now: facts, decisions, questions and who did what."""

    def __init__(self, header: Header) -> None:
        """An empty state for a survey with ``header``."""
        self.header = header
        self.seq = 0
        """The sequence number of the last event applied."""
        self.subjects: dict[SubjectKey, SubjectRecord] = {}
        self.facts: dict[int, FactRecord] = {}
        self.decisions: dict[int, DecisionRecord] = {}
        self.questions: dict[int, QuestionRecord] = {}
        self.inquiries: dict[int, InquiryRecord] = {}
        self.current: dict[tuple[SubjectKey, Channel], int] = {}
        """The accepted decision on each subject's channel."""
        self.code: dict[str, str] = {}
        """Each code base's current revision."""
        self.revisions: set[CodeKey] = set()
        """Every code base revision the survey has known."""
        self.session: SessionRecord | None = None
        self.rendered: dict[SpecName, SpecRendered] = {}
        """The last rendering of each spec."""
        self.adopted: dict[str, SpecAdopted] = {}
        """The spec files a new survey started from, by name, whose settings it accepted."""
        self.budgets: dict[ActorId | None, Budget] = {}
        """Each actor's budget, and under None the default of every person and agent."""
        self._adoptions: set[int] = set()
        """The sequence numbers of the ``spec.adopted`` events."""
        self.authority = Authority()
        """Role grants, agents' grants and locks."""
        self._aliases: dict[SubjectKey, SubjectKey] = {}

    # Reading

    def resolve(self, key: SubjectKey) -> SubjectKey:
        """The subject's current name, following renames of it and of what holds it."""
        return resolve_key(key, self._aliases)

    @property
    def aliases(self) -> Mapping[SubjectKey, SubjectKey]:
        """Each old name a rename left, and the current name it resolves to."""
        return dict(self._aliases)

    def subject(self, key: SubjectKey) -> SubjectRecord | None:
        """What is filed under ``key``, by its current name; None if nothing is."""
        return self.subjects.get(self.resolve(key))

    def decision(self, subject: SubjectKey, channel: Channel) -> DecisionRecord | None:
        """The accepted decision on a subject's channel, if there is one."""
        found = self.current.get((self.resolve(subject), channel))
        return None if found is None else self.decisions[found]

    def accepted(self, channel: Channel) -> list[DecisionRecord]:
        """Every accepted decision on ``channel``, in subject order."""
        found = [self.decisions[seq] for (_, on), seq in self.current.items() if on is channel]
        return sorted(found, key=lambda record: str(record.subject))

    def covering(self, table: TableKey, *, case_sensitive: bool) -> Coverage | None:
        """The table pattern whose accepted disposition ``table`` takes, if any.

        A table a spec's ``exclude.tables`` or ``structure_only`` covers only through
        a pattern has no decision of its own: it takes the pattern's, as a
        build does. Where several match, ``exclude`` wins, then the earliest
        decision. ``case_sensitive`` is the spec's setting of that name.
        """
        found: list[Coverage] = []
        resolved = self.resolve(table)
        # A table's alias resolves to a table: only another table can rename one.
        current = resolved if isinstance(resolved, TableKey) else table
        for record in self.accepted(Channel.DISPOSITION):
            subject, choice = record.subject, record.choice
            if (
                isinstance(subject, PatternKey)
                and isinstance(choice, DispositionChoice)
                and choice.disposition in _STRENGTH
                and matches(subject, current, case_sensitive=case_sensitive)
            ):
                found.append(Coverage(subject, choice.disposition, record.id))
        found.sort(key=lambda each: (_STRENGTH.index(each.disposition), each.decision))
        return found[0] if found else None

    def proposed(self) -> list[DecisionRecord]:
        """Decisions waiting to be accepted or rejected, oldest first."""
        return [
            record for record in self.decisions.values() if record.status is DecisionStatus.PROPOSED
        ]

    def stale(self) -> list[DecisionRecord]:
        """Live decisions flagged stale, oldest first."""
        return [
            record for record in self.decisions.values() if record.stale and record.status in _LIVE
        ]

    def open_questions(self) -> list[QuestionRecord]:
        """Questions with no answer, oldest first."""
        return [
            record for record in self.questions.values() if record.status is QuestionStatus.OPEN
        ]

    def running(self) -> list[InquiryRecord]:
        """Inquiries asked and not yet ended, oldest first."""
        return [record for record in self.inquiries.values() if record.outcome is None]

    def dependents(self, seq: int) -> list[DecisionRecord]:
        """Live decisions that rest on the fact or decision ``seq``."""
        return [
            record
            for record in self.decisions.values()
            if seq in record.rests_on and record.status in _LIVE
        ]

    def unresolved(self) -> Unresolved:
        """Counts of what still needs attention."""
        decisions = self.decisions.values()
        return Unresolved(
            proposed=sum(1 for record in decisions if record.status is DecisionStatus.PROPOSED),
            stale=len(self.stale()),
            questions=len(self.open_questions()),
            unreviewed=sum(1 for record in decisions if record.review is Review.UNREVIEWED),
            adopted=sum(1 for record in decisions if record.review is Review.ADOPTED),
        )

    # Changing

    def check(self, event: Event) -> None:
        """Refuse ``event`` if the state can't take it; change nothing."""
        self._plan(event)

    def apply(self, event: Event) -> None:
        """Apply ``event``, after checking it."""
        self._plan(event)()

    def _plan(self, event: Event) -> _Change:
        """Check ``event`` and return the change it makes, without making it."""
        if event.seq != self.seq + 1:
            message = f"event {event.seq} follows event {self.seq}; expected {self.seq + 1}"
            raise RefusedError(message)
        if not isinstance(event, SessionOpened | SessionClosed):
            self._require_session(event)
        if event.actor.kind is ActorKind.POLICY and not isinstance(event, _POLICY_EVENTS):
            message = f"a policy only proposes, accepts and supersedes decisions, not {event.type}"
            raise RefusedError(message)
        self._check_evidence(event)
        undoes = (
            event.undoes
            if isinstance(
                event,
                DecisionAccepted
                | DecisionSuperseded
                | DecisionUnconfirmed
                | DecisionReopened
                | CodeAdded
                | CodeRemoved,
            )
            else None
        )
        if undoes is not None and undoes >= event.seq:
            message = "it undoes a change that isn't before it in the log"
            raise RefusedError(message)
        change = self._dispatch(event)
        subject = None if event.subject is None else self.resolve(event.subject)

        def applied() -> None:
            change()
            self.seq = event.seq
            if subject is not None and not isinstance(
                event, SubjectRenamed | PreviewViewed | RowsRead
            ):
                self._touch(self.resolve(subject), event.seq)

        return applied

    def _dispatch(self, event: Event) -> _Change:
        match event:
            case FactObserved():
                change = self._fact_observed(event)
            case FactContradicted():
                change = self._fact_contradicted(event)
            case FactRemapped():
                change = self._fact_remapped(event)
            case SubjectRenamed():
                change = self._renamed(event)
            case QuestionAsked() | QuestionAnswered() | QuestionWithdrawn():
                change = self._question(event)
            case CodeAdded() | CodeUpdated() | CodeRemoved():
                change = self._code(event)
            case InquiryAsked() | InquiryEnded():
                change = self._inquiry(event)
            case SessionOpened() | SessionClosed():
                change = self._session(event)
            case (
                SpecRendered()
                | SpecAdopted()
                | BudgetSet()
                | PreviewViewed()
                | RowsRead()
                | RoleGranted()
                | AgentGranted()
                | GrantRevoked()
                | LockPlaced()
                | LockLifted()
            ):
                change = self._setting(event)
            case _:
                change = self._decide(event)
        return change

    def _budget(self, event: BudgetSet) -> _Change:
        if event.actor.kind is not ActorKind.HUMAN:
            message = f"only a person sets a budget, not {event.actor.id}"
            raise RefusedError(message)
        holder, budget = event.holder, event.budget

        def change() -> None:
            if budget is None:
                self.budgets.pop(holder, None)
            else:
                self.budgets[holder] = budget

        return change

    def _setting(
        self,
        event: SpecRendered
        | SpecAdopted
        | BudgetSet
        | PreviewViewed
        | RowsRead
        | RoleGranted
        | AgentGranted
        | GrantRevoked
        | LockPlaced
        | LockLifted,
    ) -> _Change:
        """A spec rendered or adopted, a budget set, real rows viewed, or a grant or a lock."""
        if isinstance(event, RoleGranted | AgentGranted | GrantRevoked | LockPlaced | LockLifted):
            return self._kept(event)
        if isinstance(event, BudgetSet):
            return self._budget(event)
        if isinstance(event, PreviewViewed | RowsRead):
            return self._viewed(event)
        return self._spec(event)

    @staticmethod
    def _viewed(event: PreviewViewed | RowsRead) -> _Change:
        if not isinstance(event.subject, TableKey):
            message = f"only a table has rows to read, not {event.subject}"
            raise RefusedError(message)
        if isinstance(event, RowsRead):
            if event.actor.kind is not ActorKind.AGENT:
                message = f"only an agent reads rows on a grant, not {event.actor.id}"
                raise RefusedError(message)
        elif event.actor.kind is not ActorKind.HUMAN:
            message = f"only a person views real rows, not {event.actor.id}"
            raise RefusedError(message)
        return _unchanged

    def _kept(
        self, event: RoleGranted | AgentGranted | GrantRevoked | LockPlaced | LockLifted
    ) -> _Change:
        """A grant or a lock, which the authority keeps."""
        try:
            return self.authority.plan(event, self)
        except AuthorityError as error:
            raise RefusedError(str(error)) from None

    def _spec(self, event: SpecRendered | SpecAdopted) -> _Change:
        if isinstance(event, SpecRendered):
            rendered = event

            def change() -> None:
                self.rendered[rendered.spec] = rendered

            return change
        if event.actor.kind is not ActorKind.HUMAN:
            message = f"only a person adopts a spec, not {event.actor.id}"
            raise RefusedError(message)
        adopted = event

        def adopt() -> None:
            self.adopted[adopted.file] = adopted
            self._adoptions.add(adopted.seq)

        return adopt

    def _decide(
        self,
        event: DecisionProposed
        | DecisionSupported
        | DecisionAmended
        | DecisionAccepted
        | DecisionRejected
        | DecisionSuperseded
        | DecisionFlaggedStale
        | DecisionConfirmed
        | DecisionUnconfirmed
        | DecisionReopened,
    ) -> _Change:
        match event:
            case DecisionProposed():
                change = self._proposed(event)
            case DecisionSupported():
                change = self._supported(event)
            case DecisionAmended():
                change = self._amended(event)
            case DecisionAccepted():
                change = self._accepted(event)
            case DecisionRejected():
                change = self._rejected(event)
            case DecisionSuperseded():
                change = self._superseded(event)
            case DecisionFlaggedStale():
                change = self._flagged(event)
            case DecisionConfirmed() | DecisionUnconfirmed():
                change = self._confirmed(event)
            case _:
                change = self._reopened(event)
        return change

    def _touch(self, key: SubjectKey, seq: int) -> SubjectRecord:
        record = self.subjects.get(key)
        if record is None:
            record = self.subjects[key] = SubjectRecord(key)
        if not record.events or record.events[-1] != seq:
            record.events.append(seq)
        return record

    def _require_session(self, event: Event) -> None:
        if self.session is None:
            message = f"a {event.type} event comes while no session is open"
            raise RefusedError(message)

    def _check_evidence(self, event: Event) -> None:
        for item in event.evidence:
            if isinstance(item, EventEvidence) and item.event > self.seq:
                message = "the evidence cites an event that isn't in the log yet"
                raise RefusedError(message)

    def _check_code(self, code: CodeKey) -> None:
        if code not in self.revisions:
            message = f"it cites {code}, a code base revision the survey doesn't know"
            raise RefusedError(message)

    def _subject_of(self, event: Event, expected: SubjectKey | None, what: str) -> None:
        given = None if event.subject is None else self.resolve(event.subject)
        if given != expected:
            message = f"it names {given}, but {what} is filed under {expected}"
            raise RefusedError(message)

    # Facts

    def _fact(self, seq: int) -> FactRecord:
        record = self.facts.get(seq)
        if record is None:
            message = "the survey has no such fact"
            raise RefusedError(message)
        return record

    def _fact_observed(self, event: FactObserved) -> _Change:
        subject = self.resolve(event.subject)
        allowed = _FACT_SUBJECTS[event.fact.fact]
        if not isinstance(subject, allowed):
            message = f"a {event.fact.fact} fact can't be about a {_noun(subject)}"
            raise RefusedError(message)
        if isinstance(event.fact, CodeUseFact):
            self._check_code(event.fact.code)

        def change() -> None:
            self.facts[event.seq] = FactRecord(
                event.seq, subject, event.fact, event.actor, event.at
            )
            self._touch(subject, event.seq).facts.append(event.seq)

        return change

    def _fact_contradicted(self, event: FactContradicted) -> _Change:
        record = self._fact(event.fact)
        self._subject_of(event, record.subject, record.named)
        if record.contradicted is not None:
            message = f"{record.named} was already contradicted"
            raise RefusedError(message)
        if event.by is not None:
            self._fact(event.by)

        def change() -> None:
            record.contradicted = event.seq

        return change

    def _fact_remapped(self, event: FactRemapped) -> _Change:
        record = self._fact(event.fact)
        target = self.resolve(event.subject)
        if target == record.subject:
            message = f"{record.named} is already filed under {target}"
            raise RefusedError(message)
        if not isinstance(target, _FACT_SUBJECTS[record.fact.fact]):
            message = f"a {record.fact.fact} fact can't be about a {_noun(target)}"
            raise RefusedError(message)

        def change() -> None:
            old = self.subjects[record.subject]
            old.facts.remove(record.id)
            old.events.append(event.seq)
            record.subject = target
            moved = self._touch(target, event.seq)
            moved.facts.append(record.id)
            moved.facts.sort()

        return change

    # Renames

    def _renamed(self, event: SubjectRenamed) -> _Change:
        old, new = event.old, event.subject
        if type(old) is not type(new) or isinstance(old, CodeKey):
            message = (
                f"{old} can't be renamed {new}; a rename keeps a subject's"
                " kind, and a code base moves to a new revision with code.updated"
            )
            raise RefusedError(message)
        if self.resolve(old) != old:
            message = f"{old} was renamed {self.resolve(old)}; rename that"
            raise RefusedError(message)
        # An old name at or under the new one stops being an alias: the name is reused.
        kept = {key: value for key, value in self._aliases.items() if not within(key, new)}
        if resolve_key(new, kept) != new or any(within(key, new) for key in self.subjects):
            message = f"{new} already has history, so nothing can be renamed to it"
            raise RefusedError(message)

        def change() -> None:
            self._aliases = {
                **{rebase(key, old, new): rebase(value, old, new) for key, value in kept.items()},
                **{key: rebase(value, old, new) for key, value in kept.items()},
                old: new,
            }
            for key in [key for key in self.subjects if within(key, old)]:
                self._move(key, rebase(key, old, new))
            record = self._touch(new, event.seq)
            if old not in record.aliases:
                record.aliases.append(old)

        return change

    def _move(self, old: SubjectKey, new: SubjectKey) -> None:
        record = self.subjects.pop(old)
        record.key = new
        record.aliases.append(old)
        self.subjects[new] = record
        for seq in record.facts:
            self.facts[seq].subject = new
        for seq in record.decisions:
            self.decisions[seq].subject = new
        for seq in record.questions:
            self.questions[seq].subject = new
        for seq in record.inquiries:
            self.inquiries[seq].subject = new
        for channel in Channel:
            current = self.current.pop((old, channel), None)
            if current is not None:
                self.current[new, channel] = current

    # Decisions

    def _decision(self, event: Event, seq: int) -> DecisionRecord:
        record = self.decisions.get(seq)
        if record is None:
            message = "the survey has no such decision"
            raise RefusedError(message)
        self._subject_of(event, record.subject, record.named)
        return record

    def _check_choice(self, subject: SubjectKey, choice: Choice) -> None:
        channel = Channel(choice.channel)
        if not isinstance(subject, _SUBJECTS[channel]):
            message = f"a {channel} decision can't be about a {_noun(subject)}"
            raise RefusedError(message)
        if isinstance(choice, HandlingChoice) and isinstance(subject, PathKey):
            if isinstance(choice.rule, ExpressionRule):
                message = "an expression rewrites a column, not a JSON path"
                raise RefusedError(message)
            if isinstance(choice.rule, FakerRule) and choice.rule.unique:
                message = "unique applies to whole columns, not JSON paths"
                raise RefusedError(message)
            if shortens(choice.rule):
                message = "shorten applies to whole columns, not JSON paths"
                raise RefusedError(message)

    def _check_rests_on(self, rests_on: tuple[int, ...]) -> None:
        for seq in rests_on:
            if seq not in self.facts and seq not in self.decisions:
                message = (
                    "it rests on something that is neither a fact nor a decision in the survey"
                )
                raise RefusedError(message)

    def _check_decider(self, event: Event, verb: str, record: DecisionRecord | None = None) -> None:
        actor = event.actor
        if (
            record is not None
            and actor.kind is ActorKind.AGENT
            and self.authority.accepting(actor.id, record.subject, record.choice) is not None
        ):
            return
        if actor.kind in {ActorKind.AGENT, ActorKind.UNKNOWN}:
            message = (
                f"{actor.kind} {actor.id} can't {verb} a decision;"
                " agents and unknown actors propose, and people decide, unless an owner"
                " lets an agent accept the decision's kind"
            )
            raise RefusedError(message)

    def _proposed(self, event: DecisionProposed) -> _Change:
        subject = self.resolve(event.subject)
        self._check_choice(subject, event.choice)
        self._check_rests_on(event.rests_on)
        if event.actor.kind is ActorKind.POLICY:
            self._check_policy(event, event.choice, event.rests_on)

        def change() -> None:
            self.decisions[event.seq] = DecisionRecord(
                id=event.seq,
                subject=subject,
                choice=event.choice,
                proposed_by=event.actor,
                reasoning=event.reasoning,
                rests_on=event.rests_on,
                evidence=event.evidence,
                version=event.seq,
                at=event.at,
            )
            self._touch(subject, event.seq).decisions.append(event.seq)

        return change

    def _supported(self, event: DecisionSupported) -> _Change:
        record = self._decision(event, event.decision)
        if record.status is not DecisionStatus.PROPOSED:
            message = (
                f"{record.named} is {record.status}; only a proposed decision can be supported"
            )
            raise RefusedError(message)
        if event.actor == record.proposed_by or event.actor in record.supporters:
            message = f"{event.actor.id} already proposes {record.named}"
            raise RefusedError(message)

        def change() -> None:
            record.supporters = (*record.supporters, event.actor)
            record.version = event.seq

        return change

    def _amended(self, event: DecisionAmended) -> _Change:
        record = self._decision(event, event.decision)
        if record.status is not DecisionStatus.PROPOSED:
            message = f"{record.named} is {record.status}; only a proposed decision can be amended"
            raise RefusedError(message)
        if event.choice.channel != record.choice.channel:
            message = f"{record.named} is on {record.channel}, not {event.choice.channel}"
            raise RefusedError(message)
        self._check_choice(record.subject, event.choice)
        self._check_rests_on(event.rests_on)

        def change() -> None:
            record.choice = event.choice
            record.rests_on = event.rests_on
            record.evidence = event.evidence
            record.reasoning = event.reasoning
            record.stale = ()
            record.version = event.seq

        return change

    def _check_policy(self, event: Event, choice: Choice, rests_on: tuple[int, ...]) -> None:
        """A policy's decision rests on the policy's current decision, and makes its choice.

        A ``scrub`` it decides can keep the cut its column already had.
        """
        key = policy_of(event.actor)
        current = None if key is None else self.current.get((key, Channel.POLICY))
        policy = None if current is None else self.decisions[current].choice
        if not (
            current in rests_on
            and isinstance(policy, PolicyChoice)
            and carries(policy.decides, choice)
        ):
            message = (
                f"{event.actor.id} decides only what its accepted policy"
                " decides, resting on that policy"
            )
            raise RefusedError(message)

    def _check_accepter(self, event: DecisionAccepted, record: DecisionRecord) -> None:
        """Refuse a policy's acceptance by anyone but a person, and a policy's of anything else."""
        if event.actor.kind is not ActorKind.HUMAN and record.channel is Channel.POLICY:
            message = "only a person accepts a policy"
            raise RefusedError(message)
        if event.actor.kind is ActorKind.POLICY:
            if record.proposed_by != event.actor or record.status is not DecisionStatus.PROPOSED:
                message = "a policy accepts only what it proposed"
                raise RefusedError(message)
            self._check_policy(event, record.choice, record.rests_on)

    def _accepted(self, event: DecisionAccepted) -> _Change:
        record = self._decision(event, event.decision)
        self._check_decider(event, "accept", record)
        self._check_accepter(event, record)
        slot = (record.subject, record.channel)
        reinstated = record.status is DecisionStatus.SUPERSEDED
        if reinstated != (event.undoes is not None):
            message = (
                f"only an undo accepts a superseded decision, and an undo"
                f" accepts nothing else; {record.named} is {record.status}"
            )
            raise RefusedError(message)
        if record.status in {DecisionStatus.PROPOSED, DecisionStatus.SUPERSEDED}:
            holder = self.current.get(slot)
            if holder is not None:
                message = (
                    f"{record.subject} already has a {record.channel}:"
                    f" {self.decisions[holder].named}. A person replaces it by accepting or"
                    " making a change; anyone else supersedes it first"
                )
                raise RefusedError(message)
        elif record.status is not DecisionStatus.ACCEPTED or not (
            record.stale
            or (event.actor.kind is ActorKind.HUMAN and record.review is Review.UNREVIEWED)
        ):
            message = (
                f"{record.named} is already accepted; accepting it"
                " again needs it stale, or a person reviewing a session's acceptance (a"
                " person confirms an adopted decision instead)"
                if record.status is DecisionStatus.ACCEPTED
                else f"{record.named} is {record.status}; it can't be accepted"
            )
            raise RefusedError(message)
        adopted = any(
            isinstance(item, EventEvidence) and item.event in self._adoptions
            for item in event.evidence
        )

        def change() -> None:
            record.status = DecisionStatus.ACCEPTED
            record.version = event.seq
            self.current[slot] = record.id
            if reinstated:
                # An undo puts the decision back as it was: who accepted it, and how.
                record.superseded_by = None
                return
            record.decided_by = event.actor
            record.stale = ()
            record.adopted = adopted
            record.confirmed = False
            record.batched = event.batch is not None

        return change

    def _rejected(self, event: DecisionRejected) -> _Change:
        record = self._decision(event, event.decision)
        self._check_decider(event, "reject")
        if record.status is not DecisionStatus.PROPOSED:
            message = f"{record.named} is {record.status}; only a proposed decision can be rejected"
            raise RefusedError(message)

        def change() -> None:
            record.status = DecisionStatus.REJECTED
            record.decided_by = event.actor
            record.stale = ()
            record.version = event.seq

        return change

    def _superseded(self, event: DecisionSuperseded) -> _Change:
        record = self._decision(event, event.decision)
        self._check_decider(event, "supersede")
        if event.actor.kind is ActorKind.POLICY and record.binding:
            message = f"{record.named} is a person's; a policy never replaces it"
            raise RefusedError(message)
        if record.status is not DecisionStatus.ACCEPTED:
            message = (
                f"{record.named} is {record.status}; only an accepted decision can be superseded"
            )
            raise RefusedError(message)
        if event.by is not None:
            successor = self.decisions.get(event.by)
            if (
                successor is None
                or successor.id == record.id
                or successor.subject != record.subject
                or successor.channel is not record.channel
                or successor.status not in _LIVE
            ):
                message = (
                    f"the decision meant to replace {record.named} is not a live decision on"
                    f" {record.subject} {record.channel}"
                )
                raise RefusedError(message)

        def change() -> None:
            record.status = DecisionStatus.SUPERSEDED
            record.superseded_by = event.by
            record.stale = ()
            record.version = event.seq
            del self.current[record.subject, record.channel]

        return change

    def _check_person(self, event: Event, verb: str) -> None:
        if event.actor.kind is not ActorKind.HUMAN:
            message = f"only a person can {verb} a decision, not {event.actor.id}"
            raise RefusedError(message)

    def _confirmed(self, event: DecisionConfirmed | DecisionUnconfirmed) -> _Change:
        record = self._decision(event, event.decision)
        confirming = isinstance(event, DecisionConfirmed)
        self._check_person(event, "confirm" if confirming else "unconfirm")
        if record.status is not DecisionStatus.ACCEPTED or not (
            record.adopted
            or (record.decided_by is not None and record.decided_by.kind in _CONFIRMABLE)
        ):
            message = (
                f"{record.named} is not an accepted decision adopted from a starting spec, or"
                " one a session or an agent accepted, so it has no confirmation"
            )
            raise RefusedError(message)
        if record.confirmed == confirming:
            said = "already confirmed" if confirming else "not confirmed"
            message = f"{record.named} is {said}"
            raise RefusedError(message)

        def change() -> None:
            record.confirmed = confirming
            record.batched = isinstance(event, DecisionConfirmed) and event.batch is not None
            record.version = event.seq

        return change

    def _reopened(self, event: DecisionReopened) -> _Change:
        record = self._decision(event, event.decision)
        self._check_person(event, "reopen")
        if record.status not in {DecisionStatus.REJECTED, DecisionStatus.ACCEPTED}:
            message = (
                f"{record.named} is {record.status}; only a rejected or accepted decision can"
                " be reopened"
            )
            raise RefusedError(message)
        accepted = record.status is DecisionStatus.ACCEPTED

        def change() -> None:
            if accepted:
                # An undone acceptance: the decision is a proposal again, and nothing is current.
                del self.current[record.subject, record.channel]
                record.stale = ()
                record.adopted = record.confirmed = record.batched = False
            record.status = DecisionStatus.PROPOSED
            record.decided_by = None
            record.version = event.seq

        return change

    def _flagged(self, event: DecisionFlaggedStale) -> _Change:
        record = self._decision(event, event.decision)
        if record.status not in _LIVE:
            message = f"{record.named} is {record.status}; only a live decision can be stale"
            raise RefusedError(message)
        if event.cause not in record.rests_on or event.cause in record.stale:
            message = (
                f"{record.named} doesn't rest on what changed, or is already stale because of it"
            )
            raise RefusedError(message)

        def change() -> None:
            record.stale = (*record.stale, event.cause)
            record.version = event.seq

        return change

    # Questions

    def _question(self, event: QuestionAsked | QuestionAnswered | QuestionWithdrawn) -> _Change:
        if isinstance(event, QuestionAsked):
            for seq in event.about:
                if not (seq in self.facts or seq in self.decisions or seq in self.questions):
                    message = (
                        "the question asks about something that is not a fact, decision or"
                        " question in the survey"
                    )
                    raise RefusedError(message)
            subject = None if event.subject is None else self.resolve(event.subject)

            def asked() -> None:
                self.questions[event.seq] = QuestionRecord(
                    event.seq,
                    subject,
                    event.question,
                    event.actor,
                    event.to,
                    event.about,
                    event.at,
                    choices=event.choices,
                )
                if subject is not None:
                    self._touch(subject, event.seq).questions.append(event.seq)

            return asked
        record = self.questions.get(event.question)
        if record is None:
            message = "the survey has no such question"
            raise RefusedError(message)
        self._subject_of(event, record.subject, record.named)
        if record.status is not QuestionStatus.OPEN:
            message = f"{record.named} is {record.status}, not open"
            raise RefusedError(message)

        def closed() -> None:
            if isinstance(event, QuestionAnswered):
                record.status = QuestionStatus.ANSWERED
                record.answer = event.answer
            else:
                record.status = QuestionStatus.WITHDRAWN

        return closed

    # Inquiries

    def _inquiry(self, event: InquiryAsked | InquiryEnded) -> _Change:
        if isinstance(event, InquiryAsked):
            subject = self.resolve(event.subject)
            if not isinstance(subject, _INQUIRY_SUBJECTS[event.inquiry]):
                message = f"a {event.inquiry} inquiry can't be about a {_noun(subject)}"
                raise RefusedError(message)

            def asked() -> None:
                self.inquiries[event.seq] = InquiryRecord(event.seq, subject, event)
                self._touch(subject, event.seq).inquiries.append(event.seq)

            return asked
        record = self.inquiries.get(event.inquiry)
        if record is None:
            message = "the survey has no such inquiry"
            raise RefusedError(message)
        self._subject_of(event, record.subject, record.named)
        if record.outcome is not None:
            message = f"{record.named} already ended, {record.outcome}"
            raise RefusedError(message)
        for seq in event.facts:
            fact = self._fact(seq)
            if seq < record.id:
                message = f"{fact.named} came before {record.named}"
                raise RefusedError(message)

        def ended() -> None:
            record.outcome = event.outcome
            record.ended = event.seq
            record.facts = event.facts
            record.error = event.error

        return ended

    # Code bases, which sessions up to version 0.4 scanned (decision 426)

    def _code(self, event: CodeAdded | CodeUpdated | CodeRemoved) -> _Change:
        key = event.subject
        if not isinstance(key, CodeKey):
            message = f"{event.type} is about a code base, not {key}"
            raise RefusedError(message)
        known = self.code.get(key.name)
        if isinstance(event, CodeAdded) and known is not None:
            message = f"code base {key.name} is already in the survey, at {known}"
            raise RefusedError(message)
        if isinstance(event, CodeUpdated) and (known != event.previous or key.revision == known):
            message = (
                f"code base {key.name} is at {known}, so it can't move from "
                f"{event.previous} to {key.revision}"
            )
            raise RefusedError(message)
        if isinstance(event, CodeRemoved):
            if known != key.revision:
                at = "not in the survey" if known is None else f"at {known}"
                message = f"code base {key.name} is {at}, not at {key.revision}"
                raise RefusedError(message)

            def removed() -> None:
                del self.code[key.name]

            return removed

        def change() -> None:
            self.code[key.name] = key.revision
            self.revisions.add(key)

        return change

    # Sessions

    def _session(self, event: SessionOpened | SessionClosed) -> _Change:
        if isinstance(event, SessionOpened):
            if self.session is not None:
                message = (
                    f"a session is already open, opened by"
                    f" {self.session.owner} at {when(self.session.at)}"
                )
                raise RefusedError(message)
            if event.actor.kind is not ActorKind.SESSION:
                message = f"a session opens itself; {event.actor.id} is not a session"
                raise RefusedError(message)
            record = SessionRecord(event.seq, event.actor, event.mode, event.owner, event.at)
            return lambda: setattr(self, "session", record)
        session = self.session
        if session is None:
            message = "no session is open to close"
            raise RefusedError(message)
        if not (
            event.actor.kind is ActorKind.HUMAN
            or (session.mode is SessionMode.SURVEY and event.actor == session.actor)
        ):
            message = "only a person closes a session, or a survey session itself"
            raise RefusedError(message)
        running = self.running()
        if running:
            message = (
                f"{running[0].named} is still running; end every inquiry before the session closes"
            )
            raise RefusedError(message)

        def closed() -> None:
            self.session = None
            self.authority.end_rows()

        return closed

    def walk(self) -> Iterator[SubjectRecord]:
        """Every subject with history, in key order."""
        for key in sorted(self.subjects, key=str):
            yield self.subjects[key]
