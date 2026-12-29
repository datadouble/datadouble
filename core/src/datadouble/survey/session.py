# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session: one process holding one pipeline's survey, and every change to it.

:class:`Refine` is the session without its HTTP API (:mod:`datadouble.survey.serve`
adds that). It keeps the survey's log open in a state directory, holds the
directory's lock so no second session opens on it, and makes every write the
API offers: each takes the caller's reasoning and the version of the subject
the caller last saw, and returns the event it wrote.

- **Versions.** A subject's version is the sequence number of its last event.
  A write whose ``if_version`` isn't its subject's version is refused with
  :class:`StaleVersionError`, which carries the events the caller missed.
  Writes about the survey as a whole, such as a question with no subject or
  closing the session, use the version of the last such event.
- **Stale flags.** When a fact a live decision rests on is contradicted, or a
  decision it rests on is superseded, the session flags the decision stale
  and asks its decider to look again. The decision itself doesn't change.
- **Inquiries** run in the background, at most ``workers`` at once. An
  answer's facts are written as they arrive, a newer answer to the same
  question contradicts the older fact when they differ, and an
  ``inquiry.ended`` event closes each inquiry. One still running when the
  process stops is ended as ``interrupted`` when the next session starts.
- **Restart.** Starting on a state directory whose survey has an open session
  carries that session on: the log is replayed, a torn last line is dropped,
  and nothing is asked again by itself.
- **Claims and budgets.** A driver can claim a subject while it works on it
  (:mod:`datadouble.survey.claims`), and each actor's inquiries spend a
  budget the owner sets (:mod:`datadouble.survey.budgets`). Claims and what
  each actor spent live in memory only; budgets are events.
- **Moving a survey in and out.** A session can start from a committed
  survey (:attr:`Options.survey`), whose log seeds the state directory, and
  :meth:`Refine.pull` hands out the log as written, for ``refine pull``.
- **Policies.** When a person accepts a policy, the session decides every
  subject it selects that no person decided, as the policy's own actor, and
  goes on deciding subjects that come to match it (:mod:`datadouble.survey.policy`).
- **Batches.** A person accepts what waits inside a table, schema or
  database at once (:meth:`Refine.accept_batch`, :mod:`datadouble.survey.batch`):
  one event per subject, each naming the batch, and one change to undo.
"""

import dataclasses
import datetime as dt
import fcntl
import getpass
import itertools
import json
import os
import queue
import sys
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import IO, TYPE_CHECKING, Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator

from datadouble.catalog import Catalog
from datadouble.classify import ClassifyError, HookReader, Judged
from datadouble.names import ColumnName, SpecName
from datadouble.survey import batch as batching
from datadouble.survey import code as coding
from datadouble.survey import patterns, rights, seeding, sql
from datadouble.survey import policy as policing
from datadouble.survey.adopt import Start, adopt, catalog_facts, table_keys
from datadouble.survey.authority import LockRecord
from datadouble.survey.budgets import Ledger, Spend, charging, metered
from datadouble.survey.changes import (
    Change,
    ChangeKind,
    changes,
    extending,
    slot,
    undoing,
    why_not,
)
from datadouble.survey.claims import Claim, Claims
from datadouble.survey.drift import drift
from datadouble.survey.hooks import AFTER_TRANSFORM, HookCheck, HookEntry, read_hooks, suspects
from datadouble.survey.inquiries import Answer, InquiryError, Inside, ask, events
from datadouble.survey.keys import (
    CodeKey,
    ColumnKey,
    PathKey,
    PatternKey,
    PolicyKey,
    SizeKey,
    SubjectKey,
    TableKey,
)
from datadouble.survey.log import EVENTS, Survey, seed
from datadouble.survey.model import (
    PUBLIC_DATA_NEEDS_REASONING,
    Actor,
    ActorId,
    ActorKind,
    AgentGranted,
    Batch,
    Budget,
    BudgetSet,
    Channel,
    Choice,
    CodeAdded,
    CodePath,
    CodePattern,
    CodeRef,
    CodeRemoved,
    CodeUpdated,
    CodeUse,
    CodeUseFact,
    ColumnRef,
    Condition,
    CoreFact,
    CountFact,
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
    Disposition,
    DispositionChoice,
    DistinctFact,
    EnvName,
    Event,
    EventEvidence,
    Evidence,
    Fact,
    FactContradicted,
    FactObserved,
    FollowEdge,
    GitRef,
    GrantRevoked,
    HandlingChoice,
    HookEvidence,
    InquiryAsked,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    KindRef,
    LabelFact,
    Location,
    LockLifted,
    LockPlaced,
    Method,
    PolicyRef,
    PreviewRules,
    PreviewViewed,
    QuestionAnswered,
    QuestionAsked,
    QuestionWithdrawn,
    Reasoning,
    ReferenceFact,
    Role,
    RoleGranted,
    RuleTrialFact,
    Scope,
    SeedFact,
    Seq,
    SessionClosed,
    SessionMode,
    SessionOpened,
    ShapeFact,
    SizeName,
    SizesChoice,
    Subject,
    SubjectRenamed,
    TablePattern,
    Text,
    TimeFact,
    TriedRule,
    VerdictFact,
    public_reason,
    when,
)
from datadouble.survey.render import render, spec_file
from datadouble.survey.state import (
    DecisionRecord,
    FactRecord,
    QuestionStatus,
    RefusedError,
    State,
    SurveyError,
    matches,
    policy_actor,
)

if TYPE_CHECKING:
    from datadouble.survey.assistant import Planner

LOCK = "session.lock"
"""The lock file in a state directory, naming the session that holds it."""

ACTOR = Actor(id="session/refine", kind=ActorKind.SESSION)
"""Who a refine session writes as: the events it writes itself, such as stale flags."""

SURVEY_ACTOR = Actor(id="session/survey", kind=ActorKind.SESSION)
"""Who a survey session writes as: its facts, decisions and questions, and its close."""

_ACTORS = {SessionMode.REFINE: ACTOR, SessionMode.SURVEY: SURVEY_ACTOR}


def _in_words(choice: DispositionChoice | HandlingChoice) -> str:
    """A disposition or handling choice in a word or two, such as ``keep real``."""
    word = choice.disposition if isinstance(choice, DispositionChoice) else choice.method
    return str(word).replace("_", " ")


_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})

_INTERRUPTED = "the session stopped before the inquiry finished; ask it again to rerun it"
_UNEXPECTED = (
    "the inquiry failed unexpectedly; the session's own output, inside the boundary, says why"
)


class SessionError(SurveyError):
    """A session that can't start, or a write it can't make."""


class BusyError(SessionError):
    """Another session holds the state directory."""


class SurveyedError(SessionError):
    """A survey started on a state directory that already holds one: a survey runs once."""

    def __init__(self, directory: Path) -> None:
        """A survey refused for ``directory``."""
        super().__init__(
            f"{directory} already holds a survey; a survey runs once for a pipeline, and"
            " refine serve carries it on"
        )


def _check_first(directory: Path, options: "Options") -> None:
    """Refuse a survey on a directory that holds one; under the lock, so two can't both run."""
    if options.mode is SessionMode.SURVEY and (directory / EVENTS).exists():
        raise SurveyedError(directory)


def incomplete(directory: Path, error: BaseException) -> str:
    """Why a survey failed after it started writing, and what to do: start it again."""
    return (
        f"{error}; the survey stopped before it finished, and a survey runs once, so delete"
        f" {directory} and run survey again"
    )


class StaleVersionError(SessionError):
    """A write whose ``if_version`` is not its subject's version."""

    def __init__(
        self, subject: SubjectKey | None, version: int, given: int, missed: Sequence[Event]
    ) -> None:
        """A write that expected ``given`` where the subject is at ``version``."""
        self.subject = subject
        self.version = version
        self.missed = missed
        what = "the survey" if subject is None else str(subject)
        super().__init__(
            f"{what} is at version {version}, not {given}; read the events since and try again"
        )


class NotFoundError(SessionError):
    """A decision, question, inquiry or subject the survey doesn't have."""


class ClosedError(SessionError):
    """A write after the session closed."""


class NoSourceError(SessionError):
    """An inquiry asked of a session that has no source to ask."""


class SourceUnreachableError(SessionError):
    """A preview of a source that can't be connected to."""


class QueueFullError(SessionError):
    """An inquiry asked while as many are running or waiting as the session takes."""


class Inquirer(Protocol):
    """Where a session's inquiries run: a source's read-only profiling session, inside."""

    def inside(self, subject: SubjectKey) -> AbstractContextManager[Inside]:
        """What an inquiry about ``subject`` runs against, for as long as it runs."""
        ...


class Background(Protocol):
    """Work the session does by itself in the background, such as its judge pass."""

    def report(self) -> JsonValue:
        """How far the work has got, for ``GET /survey``."""
        ...


@dataclass(frozen=True, slots=True)
class Caller:
    """Who makes a request, and the role their token or sign-in gives them.

    The API's authorization hook says who. The survey's role grants add to
    ``role`` within the subjects they name (:mod:`datadouble.survey.rights`).
    """

    actor: Actor
    role: Role = Role.OWNER


@dataclass(frozen=True, slots=True)
class Written:
    """What a write wrote: its own event, and what the session wrote because of it."""

    event: Event
    also: tuple[Event, ...] = ()


@dataclass(frozen=True, slots=True)
class Options:
    """How a session starts."""

    owner: str
    """The person who starts it, as an actor id."""
    pipeline: SpecName | None = None
    """The pipeline, needed to start a survey; it must match an existing survey's."""
    table_parts: int | None = None
    """How many parts a table's name has, needed to start a survey."""
    specs: Path | None = None
    """The directory of the pipeline's spec files, which drift compares with the survey."""
    listen: str = ""
    """Where the session listens, for the lock file."""
    survey: Path | None = None
    """A committed survey's directory, such as ``crm.survey``, to start the state directory
    from (``refine open``)."""
    workers: int = 2
    """Inquiries that run at once."""
    queue: int = 100
    """Inquiries that may wait for a worker; past that, asking another is refused."""
    mode: SessionMode = SessionMode.REFINE
    """Which command opens the session: ``refine``, or ``survey``, which closes itself."""
    catalog: Callable[[], Catalog] | None = None
    """Reads the live catalog of the sources the session's spec names. A new survey with
    spec files reads it, records every table and column, and adopts what the specs say."""
    case_sensitive: bool = False
    """Whether the spec matches table and column names case-sensitively."""
    dialect: str | None = None
    """The SQL dialect the source's engine speaks, as sqlglot names it, such as ``postgres``;
    None for sqlglot's own. Hooks and code bases are read in it."""


@dataclass(frozen=True, slots=True)
class ReadingKey:
    """Which hook a reading is of: its file, its stage and its number there."""

    file: str
    stage: str
    number: int


@dataclass(frozen=True, slots=True)
class Reading:
    """What the judge model made of a hook the parser couldn't read: a suggestion, not a fact."""

    state: str
    """``reading``, ``read`` or ``failed``."""
    columns: tuple[ColumnKey, ...] = ()
    """The columns the model says the hook writes."""
    model: str | None = None


@dataclass(frozen=True, slots=True)
class Rescanned:
    """A rescan that found the code base at the revision it was already at, so wrote nothing."""

    key: CodeKey
    version: int


@dataclass(frozen=True, slots=True)
class Pull:
    """The last time someone pulled the survey out of the session."""

    at: dt.datetime
    seq: int
    """The last event the pull took."""
    by: str
    """Who pulled it, as an actor id."""


@dataclass(frozen=True, slots=True)
class Holder:
    """The session that holds a state directory's lock."""

    owner: str
    started: str
    pid: int | None = None
    listen: str = ""


class SessionLock:
    """A state directory's lock: one session at a time, released when its process ends."""

    def __init__(self, path: Path, handle: IO[str], holder: Holder) -> None:
        """Wrap a held lock; use :meth:`acquire`."""
        self.path = path
        self.holder = holder
        self._handle = handle

    @classmethod
    def acquire(cls, directory: Path, holder: Holder) -> Self:
        """Take the lock of ``directory``, or say which session holds it.

        The lock is an advisory lock on an open file, so the operating system
        releases it when the process ends, however it ends.
        """
        path = directory / LOCK
        handle = path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            text = handle.read()
            handle.close()
            raise BusyError(_busy(directory, text)) from None
        held = cls(path, handle, holder)
        held.record(holder)
        return held

    def record(self, holder: Holder) -> None:
        """Write who holds the lock into it, for a second session to report."""
        self.holder = holder
        self._handle.seek(0)
        self._handle.truncate()
        found = {
            "owner": holder.owner,
            "started": holder.started,
            "pid": holder.pid,
            "listen": holder.listen,
        }
        self._handle.write(json.dumps(found) + "\n")
        self._handle.flush()

    def release(self) -> None:
        """Release the lock."""
        self._handle.close()


def _busy(directory: Path, text: str) -> str:
    """Which session holds ``directory``, from its lock file, or else from the survey's log.

    The lock file is empty for a moment after its holder takes the lock, and
    may be damaged; the log's open session then says whose it is.
    """
    try:
        found = json.loads(text)
        held = Holder(
            owner=str(found["owner"]),
            started=str(found["started"]),
            pid=found.get("pid"),
            listen=str(found.get("listen") or ""),
        )
    except (ValueError, KeyError, TypeError):
        opened = _open_session(directory / EVENTS)
        if opened is None:
            return f"another refine session is running on {directory}"
        owner, at = opened
        return (
            f"another refine session is running on {directory}: the survey's open session"
            f" is {owner}'s, opened {at}; stop it first, or use another state directory"
        )
    where = f" on {held.listen}" if held.listen else ""
    return (
        f"another refine session is running on {directory}: {held.owner}'s, started"
        f" {held.started}{where} (process {held.pid}); stop it first, or use another"
        " state directory"
    )


def _open_session(path: Path) -> tuple[str, str] | None:
    """The owner and opening time of the session a survey's log holds open, if one is.

    It reads the lines as they are, without checking the chain, to name a
    holder; the session that opens the survey checks it.
    """
    opened: tuple[str, str] | None = None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    for line in lines:
        try:
            event = json.loads(line)
            kind = event["type"]
            if kind == "session.opened":
                opened = (str(event["owner"]), str(event["at"]))
            elif kind == "session.closed":
                opened = None
        except (ValueError, KeyError, TypeError):
            continue
    return opened


type _Question = tuple[str, object, object]
"""A fact's kind and the two things that say which question of that kind it answers."""


def _question_of(fact: Fact) -> _Question | None:
    """What question a fact answers, so a newer answer can contradict it; None if none can."""
    asks: tuple[object, object]
    match fact:
        case CountFact():
            asks = (fact.condition, None)
        case ShapeFact() | DistinctFact() | TimeFact() | CoreFact():
            asks = (None, None)
        case VerdictFact() | LabelFact():
            asks = (fact.model, None)
        case ReferenceFact():
            asks = (str(fact.parent), None)
        case RuleTrialFact():
            asks = (fact.rule.model_dump_json(), fact.where)
        case SeedFact():
            asks = (fact.seeding, fact.days)
        case _:
            return None
    return (fact.fact, asks[0], asks[1])


_RANKED_FACTS = frozenset({"volume", "reference", "time"})
"""The facts the ranking of core tables reads."""
_RANKED_CHANNELS = frozenset({Channel.RELATIONS, Channel.TIME, Channel.DISPOSITION})
"""The decisions it reads."""


# Requests: what each write takes. The API reads them from JSON bodies.


class _Request(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class Note(_Request):
    """What every write takes: why, and the version of its subject the caller last saw."""

    reasoning: Reasoning
    if_version: Annotated[int, Field(ge=0)]
    """The subject's version as the caller last saw it; 0 for a subject with no history."""


class Decide(_Request):
    """What a person's decision takes: perhaps why, and the version of its subject they saw.

    A reason is optional, except for the handling methods in :data:`REASONED`.
    """

    reasoning: Reasoning | None = None
    if_version: Annotated[int, Field(ge=0)]


class Choose(Decide):
    """A subject's new decision, proposed and accepted at once in place of its current one."""

    subject: Subject
    choice: Choice
    rests_on: tuple[Seq, ...] = ()
    evidence: tuple[Evidence, ...] = ()


class AddSize(Decide):
    """A new size: its seeds, and the size it extends, if any. ``if_version`` is the size's."""

    name: SizeName
    extends: SizeName | None = None
    seeds: dict[TablePattern, Condition] = Field(default_factory=dict[TablePattern, Condition])
    follow: tuple[FollowEdge, ...] | None = None
    """The child edges the size follows down, as ``subset.follow.down`` writes them."""


class RemoveSize(Decide):
    """A size to remove. ``if_version`` is the size's."""

    name: SizeName


Glob = Annotated[str, Field(min_length=1, max_length=500)]
"""A table pattern's glob, as a spec's ``exclude.tables`` or ``structure_only`` writes it."""


class AddPattern(Decide):
    """A new table pattern, and what it does to the tables it matches."""

    glob: Glob
    disposition: Disposition


class RemovePattern(Decide):
    """A table pattern to remove. ``if_version`` is the pattern's."""

    glob: Glob


REASONED: frozenset[Method] = frozenset({Method.PUBLIC_DATA})
"""Handling methods a person gives a reason for, whatever the request: the reason is part of
what makes the method safe to choose. A public data decision's reasoning is why its values
are public, which rendering writes into the spec."""


def _upper(words: str) -> str:
    """``words`` with its first letter a capital, to start a sentence."""
    return words[:1].upper() + words[1:]


def _check_reason(choice: Choice, reasoning: str | None) -> None:
    """Refuse a request with no reasoning, or only whitespace, for a method that needs one."""
    if (reasoning or "").strip():
        return
    if isinstance(choice, HandlingChoice) and choice.method in REASONED:
        message = (
            PUBLIC_DATA_NEEDS_REASONING
            if choice.method is Method.PUBLIC_DATA
            else f"a {choice.method} handling needs a reason: say why it is safe"
        )
        raise RefusedError(message)


def _ruled(record: DecisionRecord) -> bool:
    """Whether a handling decision renders as a rule, not a note that keeps real values."""
    return isinstance(record.choice, HandlingChoice) and record.choice.rule is not None


def _same_choice(current: DecisionRecord, choice: Choice, reasoning: str | None) -> bool:
    """Whether a change would give a subject what ``current`` already does.

    Public data changes with its reasoning alone, since that is why its values are public.
    """
    return current.choice == choice and public_reason(choice, reasoning) == public_reason(
        current.choice, current.reasoning
    )


type ViewStatus = Literal[
    "question", "stale", "proposed", "unresolved", "unreviewed", "accepted", "adopted", "excluded"
]
"""A status the schema tree can show, as the web view names it."""

type Changed = Literal["all", "session", "pull"]
"""The web view's "changed since" filter: any time, since the session opened, or the last pull."""


class AcceptBatch(_Request):
    """A batch: accept the proposals, confirm the unreviewed decisions, or both, inside a scope.

    ``scope`` is a database, schema or table key, or a glob of keys;
    ``filter`` is the web view's name filter, ``show`` the statuses it shows
    and ``changed`` its "changed since" filter, which narrow it as they narrow
    the schema tree. ``dry_run`` only says what the batch would do. A database
    scope needs ``confirm`` set to the database's name. ``digest`` is the
    preview's: the batch is refused if what it would write is no longer what
    the preview showed.
    """

    scope: Annotated[str, Field(min_length=1, max_length=500)]
    filter: Annotated[str, Field(max_length=500)] | None = None
    proposals: bool = False
    unreviewed: bool = False
    reasoning: Reasoning | None = None
    dry_run: bool = False
    confirm: Annotated[str, Field(max_length=500)] | None = None
    show: tuple[ViewStatus, ...] | None = None
    changed: Changed = "all"
    digest: Annotated[str, Field(max_length=64)] | None = None

    @property
    def narrowed(self) -> str | None:
        """The name filter, or None when it is empty."""
        return (self.filter or "").strip() or None


@dataclass(frozen=True, slots=True)
class Batched:
    """What a batch would do, and what it wrote unless it was a dry run."""

    plan: batching.Plan
    written: Written | None


class Propose(Note):
    """A decision to propose."""

    subject: Subject
    choice: Choice
    rests_on: tuple[Seq, ...] = ()
    evidence: tuple[Evidence, ...] = ()


class Amend(Note):
    """A proposed decision's new choice."""

    choice: Choice
    rests_on: tuple[Seq, ...] = ()
    evidence: tuple[Evidence, ...] = ()


class Supersede(Note):
    """An accepted decision to stop, perhaps for a newer one."""

    by: Seq | None = None


class Ask(Note):
    """A question, about a subject or, with none, the survey as a whole."""

    subject: Subject | None = None
    question: Text
    to: ActorId | None = None
    about: tuple[Seq, ...] = ()


class Reply(Note):
    """A question's answer."""

    answer: Text


class Inquire(Note):
    """An inquiry to run, with the parameters its kind takes."""

    subject: Subject
    inquiry: InquiryKind
    condition: Condition | None = None
    judged: Judged | None = None
    rule: TriedRule | None = None
    where: Condition | None = None
    parents: tuple[ColumnRef, ...] = ()


class CodeUseFound(_Request):
    """A place where a code base uses a table, column or JSON path."""

    subject: Subject
    path: CodePath
    line: Annotated[int, Field(ge=1)] | None = None
    use: CodeUse


class SetBudget(Note):
    """An actor's budget, or the default of every person and agent with none of their own."""

    holder: ActorId | None = None
    """Whose budget it is; none for the default."""
    budget: Budget | None = None
    """The limits; none removes the holder's budget."""


class ClaimSubject(_Request):
    """A subject to claim, or to claim again to renew the claim."""

    subject: Subject
    note: Text | None = None
    """What the claimant is doing, in their own words."""


class ReleaseClaim(_Request):
    """A claimed subject to release."""

    subject: Subject


CodeName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")]
"""A code base's name, as its key writes it, such as ``web-app``."""


class AddCode(Note):
    """A code base to scan: its name, where it lives, and how to read it.

    ``if_version`` is the version of the key the scan gives it, 0 unless the
    survey had the code base at that revision before.
    """

    name: CodeName
    location: Location
    ref: GitRef | None = None
    paths: tuple[CodePattern, ...] = ()
    credentials: EnvName | None = None


class RecordUses(Note):
    """Uses a driver found in a code base, at its current revision, the subject."""

    subject: CodeRef
    uses: tuple[CodeUseFound, ...] = Field(min_length=1)


def _reading_key(entry: HookEntry) -> ReadingKey:
    return ReadingKey(entry.file, entry.stage, entry.number)


@dataclass(frozen=True, slots=True)
class _Names:
    """The survey's tables and columns, to find the ones a hook or a query names."""

    tables: tuple[TableKey, ...]
    known: Mapping[tuple[TableKey, str], ColumnKey]
    """Each column the survey has, by its table and its folded name."""
    case_sensitive: bool

    @classmethod
    def of(cls, state: State, *, case_sensitive: bool) -> "_Names":
        tables: dict[TableKey, None] = {}
        known: dict[tuple[TableKey, str], ColumnKey] = {}
        for key in state.subjects:
            if isinstance(key, TableKey):
                tables[key] = None
            elif isinstance(key, ColumnKey):
                tables[key.table] = None
                name = key.column if case_sensitive else key.column.casefold()
                known[key.table, name] = key
        return cls(tuple(tables), known, case_sensitive)

    def _fold(self, text: str) -> str:
        return text if self.case_sensitive else text.casefold()

    def table(self, name: sql.Name) -> TableKey | None:
        """The one table whose name ends with ``name``, part by part; None for none or several."""
        wanted = tuple(self._fold(part) for part in name)
        found = [
            table
            for table in self.tables
            if len(table.parts) >= len(wanted)
            and tuple(self._fold(part) for part in table.parts[len(table.parts) - len(wanted) :])
            == wanted
        ]
        return found[0] if len(found) == 1 else None

    def column(self, name: sql.Name, column: str) -> ColumnKey | None:
        """The column ``column`` of the table ``name``, spelled as the survey has it, if it can."""
        table = self.table(name)
        if table is None:
            return None
        return self.known.get((table, self._fold(column)), ColumnKey(table, ColumnName(column)))

    def columns_of(self, table: TableKey) -> list[ColumnKey]:
        """The columns the survey has in ``table``."""
        return [key for (owner, _), key in self.known.items() if owner == table]

    def subject(self, reference: sql.Reference) -> SubjectKey | None:
        """The table or column a statement uses, when the survey has it and it is one only."""
        tables = [table for name in reference.tables if (table := self.table(name)) is not None]
        if reference.column is None:
            return tables[0] if len(tables) == 1 else None
        name = self._fold(reference.column)
        holders = [self.known[table, name] for table in tables if (table, name) in self.known]
        return holders[0] if len(holders) == 1 else None


class GrantRole(Note):
    """A role to give a person, in the whole survey or within some subjects."""

    holder: ActorId
    role: Role
    within: tuple[Scope, ...] = ()


class GrantAgent(Note):
    """Kinds of decision an agent may accept, and whether it may lock, within some subjects."""

    agent: ActorId
    accept: tuple[KindRef, ...] = ()
    lock: bool = False
    within: tuple[Scope, ...] = ()


class Lock(Note):
    """A lock to place: on an accepted decision, on a subject and all inside it, or on a policy."""

    decision: Seq | None = None
    subject: Subject | None = None
    policy: PolicyRef | None = None

    @model_validator(mode="after")
    def _one_scope(self) -> Self:
        if (self.policy is None) == (self.decision is None and self.subject is None):
            message = "a lock names a decision, a subject, or a policy, and only one of them"
            raise ValueError(message)
        return self


def operator() -> str:
    """The operating-system user running Datadouble: who owns a session by default."""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return f"uid {os.getuid()}"


def owner_id(name: str) -> str:
    """``name`` as a session's owner, or a SessionError that says what an owner is.

    Commands that open a session check their owner with this before any
    slow work, so a survey with an owner that can't own a session fails
    before it profiles a table, not hours later when it opens the session.
    """
    try:
        return Actor(id=name, kind=ActorKind.HUMAN).id
    except ValidationError:
        message = (
            f"{name!r} can't own a session: an owner is a person's login or address,"
            " in lowercase letters, digits and . _ @ + -; pass --owner to name one"
        )
        raise SessionError(message) from None


def pipeline_files(directory: Path, pipeline: str) -> dict[str, str]:
    """The texts of a pipeline's spec files in ``directory``, by name: ``<pipeline>-*``."""
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(directory.iterdir())
        if path.name.startswith(f"{pipeline}-")
        and path.suffix in {".yml", ".yaml", ".json"}
        and path.is_file()
    }


def spec_files(directory: Path, survey: Survey) -> dict[str, str]:
    """The texts of the survey's pipeline's spec files in ``directory``, by name.

    They are the files named ``<pipeline>-*``, in YAML or JSON. A directory
    with none of them is refused, since drift would then propose nothing.
    """
    pipeline = survey.state.header.pipeline
    found = pipeline_files(directory, pipeline)
    if not found:
        message = f"{directory} has no spec files named {pipeline}-<size>.yml"
        raise SessionError(message)
    return found


_TAKES = {
    Disposition.EXCLUDE: "exclude",
    Disposition.STRUCTURE_ONLY: "copy without rows",
}
"""What a table pattern's disposition does to the tables it matches, as a verb."""


def _kept_by_choice(record: DecisionRecord | None) -> bool:
    """Whether a person, or an agent they granted it, decided to keep a table with rows.

    A keep adopted from a spec, or one the session itself accepted, isn't one.
    """
    return (
        record is not None
        and not record.adopted
        and record.decided_by is not None
        and record.decided_by.kind in {ActorKind.HUMAN, ActorKind.AGENT}
        and record.choice == DispositionChoice(disposition=Disposition.KEEP)
    )


@dataclass(slots=True)
class _Disposing:
    """The session's questions about tables a removed table pattern left with no disposition."""

    asked: set[tuple[TableKey, int]] = field(default_factory=set[tuple[TableKey, int]])
    """Each table asked about, with the pattern decision whose removal left it."""
    open: dict[int, TableKey] = field(default_factory=dict[int, TableKey])
    """Each such question still open, by its number."""


def _no_policies() -> tuple[tuple[int, ...], set[int]]:
    """A new session's current policies, and the policies it asked about: none."""
    return (), set()


class Refine:
    """A refine session: a survey held open in a state directory, and its writes.

    Use :meth:`start`. Every method is safe to call from any thread.
    """

    table_sources: Mapping[TableKey, str] = MappingProxyType({})
    """The source that holds each table, once the session has read its sources' catalogs."""

    def __init__(
        self,
        held: tuple[Path, Survey, SessionLock],
        inquirer: Inquirer | None,
        options: Options,
        log: Callable[[str], None],
    ) -> None:
        """Wrap a state directory, its open survey and its lock; use :meth:`start`."""
        self.directory, self.survey, self._lock = held
        self.inquirer = inquirer
        self.log = log
        self.closed = False
        self.stopped = False
        self.last_pull: Pull | None = None
        """The last pull of the survey, kept in memory only: a restart forgets it."""
        self._mutex = threading.RLock()
        self._owner = options.owner
        self.mode = options.mode
        self.actor = _ACTORS[options.mode]
        self._workers = max(options.workers, 1)
        self._queue = max(options.queue, 0)
        self._waiting: queue.SimpleQueue[tuple[Inquirer, InquiryAsked] | None] = queue.SimpleQueue()
        self._pending = 0
        """Inquiries this process has queued or is running."""
        self._idle = threading.Condition(self._mutex)
        self._pool: list[threading.Thread] = []
        self._listeners: list[Callable[[], None]] = []
        self._answers: dict[int, Answer] = {}
        self._loose = 0
        self._flagged: set[tuple[int, int]] = set()
        self._asked: set[tuple[int, int]] = set()
        self._catalog = options.catalog
        self.case_sensitive = options.case_sensitive
        """Whether the spec matches names case-sensitively, as its table patterns do."""
        self.background: Background | None = None
        """The session's own work in the background, such as its judge pass, if it has any."""
        self.ledger = Ledger()
        """What each actor's inquiries used in the last hour, in memory only."""
        self.claims = Claims()
        """Who is working on which subject, in memory only."""
        self.real_preview = False
        """Whether the owner may preview a table's real rows (``--allow-real-preview``)."""
        self.variables: Mapping[str, tuple[str, ...]] = {}
        """Each source's connection variables, by the source's name, never their values."""
        self.restart_help: str | None = None
        """The deployment's own steps to restart the session, in Markdown, if it gave them."""
        self.dialect = options.dialect
        self.hooks: tuple[HookEntry, ...] = ()
        """The hooks of the pipeline's spec files, checked when the session started."""
        self._readings: dict[ReadingKey, Reading] = {}
        self.planner: Planner | None = None
        """The judge model that plans the assistant's requests, if it can (``POST /assistant``)."""
        self.planner_model: str | None = None
        """The name of the model :attr:`planner` runs."""
        # The current decision of each policy, and the superseded policies the session asked about.
        self._policies, self._asked_policies = _no_policies()
        self._disposing = _Disposing()
        for event in self.survey.events:
            self._remember(event)

    @property
    def state(self) -> State:
        """The survey's state. Read it inside :meth:`reading`."""
        return self.survey.state

    @property
    def owner(self) -> Actor:
        """The person whose session this is."""
        session = self.state.session
        owner = session.owner if session is not None else self._owner
        return Actor(id=owner, kind=ActorKind.HUMAN)

    @classmethod
    def start(
        cls,
        directory: Path,
        options: Options,
        inquirer: Inquirer | None = None,
        log: Callable[[str], None] = lambda _: None,
    ) -> Self:
        """Take ``directory``'s lock, open or start its survey, and open or resume a session.

        A directory with no survey starts one, which needs ``pipeline`` and
        ``table_parts``. With ``specs``, drift then proposes every owned
        setting of the pipeline's spec files that the survey doesn't hold, as
        the unknown actor, and proposes nothing that is already proposed. A
        survey whose session is still open, because its process stopped
        without closing it, carries that session on.

        A ``survey`` session runs once: it refuses a directory that already
        holds a survey, checked under the lock. If it fails once it has
        started the survey, the error says to delete the directory and run
        again.
        """
        owner = owner_id(options.owner)
        directory.mkdir(parents=True, exist_ok=True)
        started = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        holder = Holder(owner=owner, started=started, pid=os.getpid(), listen=options.listen)
        lock = SessionLock.acquire(directory, holder)
        try:
            _check_first(directory, options)
            if options.survey is not None:
                said = seed(options.survey / EVENTS, directory / EVENTS)
                if said is not None:
                    log(said)
            survey = _open_survey(directory / EVENTS, options)
            try:
                refine = cls((directory, survey, lock), inquirer, options, log)
                files = {} if options.specs is None else spec_files(options.specs, survey)
                refine._begin(owner, files)
            except BaseException as error:
                survey.close()
                if options.mode is SessionMode.SURVEY and isinstance(error, Exception):
                    raise SessionError(incomplete(directory, error)) from error
                raise
        except BaseException:
            lock.release()
            raise
        return refine

    def _begin(self, owner: str, specs: Mapping[str, str]) -> None:
        with self._mutex:
            if self.survey.dropped is not None:
                self.log(self.survey.dropped)
            # A survey with no events yet starts from its spec files, if the session can read
            # the source's catalog; the catalog is read before anything is written.
            catalog = (
                self._catalog()
                if self._catalog is not None and specs and self.state.seq == 0
                else None
            )
            session = self.state.session
            if session is not None and session.mode is not self.mode:
                message = (
                    f"the survey in {self.directory} has an open {session.mode} session, which"
                    f" stopped before it finished; a {self.mode} session can't carry it on"
                )
                raise SessionError(message)
            if session is None:
                opened = SessionOpened(
                    actor=self.actor,
                    mode=self.mode,
                    owner=owner,
                    reasoning=f"{owner} started a {self.mode} session",
                )
                self._append(opened)
            self._resume()
            if catalog is not None:
                try:
                    self._adopt(owner, catalog, specs)
                except Exception as error:
                    message = (
                        f"{error}; the survey didn't start and nothing of it was written, so"
                        " serving the state directory again starts it over"
                    )
                    raise SessionError(message) from error
            else:
                for found in drift(self.state, specs):
                    self._append(found)
            self._check_hooks(specs)
            # A new survey reaches the disk only now, whole: a process that stopped before
            # this point left nothing, and the next one starts the survey over.
            self.survey.commit()

    def _resume(self) -> None:
        """Finish what a stopped process left: its inquiries, stale flags and policies."""
        for record in self.state.running():
            # A crash may have come between an answer's facts and their contradictions.
            for seq in self._facts_of(record.id):
                self._contradict_older(seq, self.state.facts[seq].fact)
            self._append(
                InquiryEnded(
                    actor=self.actor,
                    subject=record.subject,
                    inquiry=record.id,
                    outcome=InquiryOutcome.INTERRUPTED,
                    reasoning=_INTERRUPTED,
                )
            )
        for cause in self._changed():
            self._flag(cause)
        # A crash may have come partway through a policy's decisions.
        for decision in self._policies:
            self._enact(decision)

    def _adopt(self, owner: str, catalog: Catalog, specs: Mapping[str, str]) -> None:
        """Record the catalog, then take what the spec files say as the owner's decisions."""
        keys, notes = table_keys(catalog, self.state.header.table_parts)
        for note in notes:
            self.log(note)
        for fact in catalog_facts(catalog, keys):
            self._append(fact)
        drifted = [self._append(found) for found in drift(self.state, specs)]
        start = Start(catalog, keys, specs, owner, case_sensitive=self.case_sensitive)
        adopted = adopt(self.state, self._append, start, drifted)
        self.log(
            f"started the survey from {len(specs)} spec files and the catalog's"
            f" {len(keys)} tables: {owner} accepted {adopted.decisions} decisions as the specs"
            f" make them, and {adopted.proposals} proposals wait for a person"
        )

    # Hooks

    def _check_hooks(self, specs: Mapping[str, str]) -> None:
        """Read the spec files' hooks, and propose a rule for each that is one written as a hook.

        A statement is proposed once: not again when any decision, whatever
        became of it, already cites it for the column.
        """
        self.hooks = read_hooks(specs, self.dialect, self._names().column)
        cited = {
            (record.subject, item.hook)
            for record in self.state.decisions.values()
            for item in record.evidence
            if isinstance(item, HookEvidence)
        }
        for entry in self.hooks:
            for proposal in entry.proposals:
                if (proposal.column, proposal.statement) in cited:
                    continue
                cited.add((proposal.column, proposal.statement))
                what = f"hook {entry.number}" + (f" ({entry.name})" if entry.name else "")
                self._append(
                    DecisionProposed(
                        actor=self.actor,
                        subject=proposal.column,
                        choice=proposal.choice,
                        evidence=(HookEvidence(hook=proposal.statement),),
                        reasoning=(
                            f"{what} of {entry.file} only sets {proposal.column.column} to one"
                            " value. A rule does the same, and a rule shows with the spec's"
                            " other rules, where people and the PII scan can see it. Accepting"
                            " this replaces the hook's statement with the rule"
                        ),
                    )
                )

    def _names(self) -> "_Names":
        return _Names.of(self.state, case_sensitive=self.case_sensitive)

    def rewritten(self) -> dict[ColumnKey, tuple[HookEntry, ...]]:
        """Each column a hook declares it rewrites, and the hooks that do, in the order they run.

        Such a column is handled, by the hook: the judge pass doesn't judge it.
        """
        found: dict[ColumnKey, list[HookEntry]] = {}
        for entry in self.hooks:
            for column in entry.rewritten:
                found.setdefault(column, []).append(entry)
        return {column: tuple(entries) for column, entries in found.items()}

    def readings(self) -> dict[ReadingKey, Reading]:
        """What the judge model made of each hook the parser couldn't read, so far."""
        with self._mutex:
            return dict(self._readings)

    def source_of(self, key: SubjectKey) -> str | None:
        """The name of the source that holds a table, or None for another subject or if unknown."""
        if not isinstance(key, TableKey):
            return None
        # A spec with one source holds every table there, so it needs no catalog for that.
        only = next(iter(self.variables)) if len(self.variables) == 1 else None
        return self.table_sources.get(key, only)

    def read_hooks(self, reader: HookReader, model: str | None) -> None:
        """Have the judge model read each ``after_transform`` hook the parser couldn't.

        It runs in the caller's thread, one hook at a time, and asks only
        about the columns of tables whose names the hook's SQL holds. Its
        answers are suggestions, kept in memory, never facts.
        """
        with self._mutex:
            names = self._names()
            wanted = [
                entry
                for entry in self.hooks
                if entry.stage == AFTER_TRANSFORM and entry.check is HookCheck.UNANALYZED
            ]
            for entry in wanted:
                self._readings[_reading_key(entry)] = Reading("reading")
        for entry in wanted:
            key = _reading_key(entry)
            columns = {
                f"{'.'.join(column.table.parts)}.{column.column}": column
                for table in suspects(entry.sql, names.tables)
                for column in names.columns_of(table)
            }
            try:
                answer = reader.hook_writes(entry.sql, sorted(columns)) if columns else ()
            except ClassifyError:
                answer = None
            if self.stopped:
                return
            with self._mutex:
                self._readings[key] = (
                    Reading("failed", model=model)
                    if answer is None
                    else Reading(
                        "read", tuple(columns[name] for name in answer if name in columns), model
                    )
                )

    def _check_hook_evidence(self, subject: SubjectKey, evidence: Sequence[Evidence]) -> None:
        """Refuse evidence citing a hook statement that isn't a constant update of ``subject``."""
        cited = [item.hook for item in evidence if isinstance(item, HookEvidence)]
        if not cited:
            return
        found = {
            (proposal.column, proposal.statement)
            for entry in self.hooks
            for proposal in entry.proposals
        }
        resolved = self.state.resolve(subject)
        for statement in cited:
            if (resolved, statement) not in found:
                message = (
                    "hook evidence cites a statement the decision replaces, so it must be a"
                    f" statement of one of the spec files' hooks that sets {resolved} to one"
                    " value and does nothing else, as GET /hooks lists them"
                )
                raise RefusedError(message)

    def _facts_of(self, inquiry: int) -> list[int]:
        """The facts written as the answer to ``inquiry``, which name it as their evidence."""
        cited = EventEvidence(event=inquiry)
        return [
            event.seq
            for event in self.survey.since(inquiry)
            if isinstance(event, FactObserved) and cited in event.evidence
        ]

    def _changed(self) -> list[int]:
        """Facts that were contradicted and decisions that were superseded, in log order."""
        facts = [seq for seq, record in self.state.facts.items() if record.contradicted]
        decisions = [
            seq
            for seq, record in self.state.decisions.items()
            if record.status is DecisionStatus.SUPERSEDED
        ]
        return sorted(facts + decisions)

    # Reading

    @contextmanager
    def reading(self) -> Generator[State]:
        """Hold the state still while reading it."""
        with self._mutex:
            yield self.state

    def since(self, seq: int, limit: int | None = None) -> list[Event]:
        """The events after ``seq``, at most ``limit`` of them."""
        with self._mutex:
            found = self.survey.since(seq)
        return found if limit is None else found[:limit]

    def event(self, seq: int) -> Event:
        """The event with sequence number ``seq``, which the log holds."""
        with self._mutex:
            return self.survey.events[seq - 1]

    def version(self, subject: SubjectKey | None) -> int:
        """A subject's version, or the survey-wide version for None."""
        with self._mutex:
            if subject is None:
                return self._loose
            record = self.state.subject(subject)
            return 0 if record is None else record.version

    def answer_of(self, inquiry: int) -> Answer | None:
        """An inquiry's whole answer, while this process still has it."""
        with self._mutex:
            return self._answers.get(inquiry)

    def render(self, files: Mapping[str, str]) -> dict[str, str]:
        """Every spec's file name and text, rendered into ``files``' texts; writes nothing."""
        with self._mutex:
            rendered = render(self.state)
        return {
            spec_file(name): spec.text(files.get(spec_file(name)))
            for name, spec in rendered.items()
            if not spec.open or spec_file(name) in files
        }

    def pull(self, caller: Caller, *, record: bool = False) -> bytes:
        """The log as written so far, byte for byte; with ``record``, it counts as the last pull."""
        with self._mutex:
            data = self.survey.snapshot()
            if record:
                at = dt.datetime.now(dt.UTC)
                self.last_pull = Pull(at=at, seq=self.state.seq, by=caller.actor.id)
                self._notify()
        return data

    def budget_of(self, actor: str) -> Budget | None:
        """The budget an actor's inquiries spend: its own, else for a person or agent the default.

        A session's own actors, named ``session/<name>``, have only a budget of their own.
        """
        with self._mutex:
            budgets = self.state.budgets
            own = budgets.get(actor)
            if own is not None or actor.startswith("session/"):
                return own
            return budgets.get(None)

    def policies(self) -> list[tuple[DecisionRecord, policing.Preview]]:
        """Every live policy decision, and what it selects and decides now."""
        with self._mutex:
            return [
                (record, policing.preview(self.state, record, case_sensitive=self.case_sensitive))
                for record in self.state.decisions.values()
                if record.channel is Channel.POLICY and record.status in _LIVE
            ]

    def subscribe(self, wake: Callable[[], None]) -> Callable[[], None]:
        """Call ``wake`` after every event written, and when the session stops; returns undo."""
        with self._mutex:
            self._listeners.append(wake)

        def undo() -> None:
            with self._mutex:
                self._listeners.remove(wake)

        return undo

    # Writing

    def propose(self, caller: Caller, request: Propose) -> Written:
        """Propose a decision on one of a subject's channels.

        A proposal where a lock holds the channel, from anyone but its locker
        or an owner, is written as a question to the locker instead. One that
        proposes exactly what an open proposal on the subject's channel does
        supports that proposal instead of making a second one.
        """
        with self._mutex:
            _check_reason(request.choice, request.reasoning)
            self._check_ground(request.rests_on)
            self._check_hook_evidence(request.subject, request.evidence)
            channel = Channel(request.choice.channel)
            lock = rights.holding(self.state, caller, request.subject, channel)
            if lock is not None:
                return self._to_locker(caller, request, lock)
            same = self._same_proposal(request.subject, request.choice)
            if same is not None:
                return self._support(caller, same, request)
            event = DecisionProposed(
                actor=caller.actor,
                subject=request.subject,
                choice=request.choice,
                rests_on=request.rests_on,
                evidence=request.evidence,
                reasoning=request.reasoning,
            )
            return self._write(request.subject, request.if_version, event)

    def _same_proposal(self, subject: SubjectKey, choice: Choice) -> DecisionRecord | None:
        """The open proposal on the subject's channel that makes exactly ``choice``, if any."""
        record = self.state.subject(subject)
        for seq in () if record is None else record.decisions:
            found = self.state.decisions[seq]
            if found.status is DecisionStatus.PROPOSED and found.choice == choice:
                return found
        return None

    def _support(self, caller: Caller, record: DecisionRecord, request: Propose) -> Written:
        if caller.actor == record.proposed_by or caller.actor in record.supporters:
            message = (
                f"{record.named} already proposes this, and {caller.actor.id} proposed it too;"
                " amend it to change it"
            )
            raise RefusedError(message)
        event = DecisionSupported(
            actor=caller.actor,
            subject=record.subject,
            decision=record.id,
            evidence=request.evidence,
            reasoning=request.reasoning,
        )
        return self._write(request.subject, request.if_version, event)

    def amend(self, caller: Caller, decision: int, request: Amend) -> Written:
        """Change a proposed decision's choice before anyone accepts or rejects it."""
        with self._mutex:
            record = self._decision(decision)
            self._unlocked(caller, record, "amend a decision")
            _check_reason(request.choice, request.reasoning)
            self._check_ground(request.rests_on)
            self._check_hook_evidence(record.subject, request.evidence)
            event = DecisionAmended(
                actor=caller.actor,
                subject=record.subject,
                decision=decision,
                choice=request.choice,
                rests_on=request.rests_on,
                evidence=request.evidence,
                reasoning=request.reasoning,
            )
            return self._write(record.subject, request.if_version, event)

    def accept(self, caller: Caller, decision: int, request: Decide | Note) -> Written:
        """Accept a proposed decision, reaffirm a stale one, or review a session's acceptance.

        A person who accepts a proposal for a subject that already has a
        decision on its channel means to replace that decision: the session
        changes the subject to the proposal's choice, as a change does, with
        the proposal's reasoning and grounds, and that closes the proposal.
        """
        with self._mutex:
            record = self._decision(decision)
            _check_reason(record.choice, request.reasoning)
            rights.decide(self.state, caller, record, "accept")
            if record.status is DecisionStatus.PROPOSED:
                self._unlocked(caller, record, "accept a decision")
                current = self.state.decision(record.subject, record.channel)
                if current is not None and caller.actor.kind is ActorKind.HUMAN:
                    self._writable()
                    self._check_version(record.subject, request.if_version)
                    # The proposal's reasoning stays the decision's, as an acceptance keeps it.
                    reasoning = (
                        record.reasoning
                        or request.reasoning
                        or f"accepted {record.proposed_by.id}'s proposal"
                    )
                    replacing = Decide(reasoning=reasoning, if_version=request.if_version)
                    grounds = (record.rests_on, record.evidence)
                    return self._choose(
                        caller, record.subject, record.choice, replacing, grounds=grounds
                    )
            self._check_choice(record.subject, record.choice)
            event = DecisionAccepted(
                actor=caller.actor,
                subject=record.subject,
                decision=decision,
                reasoning=request.reasoning,
            )
            return self._write(record.subject, request.if_version, event)

    def _check_choice(self, subject: SubjectKey, choice: Choice) -> None:
        """Refuse a choice the spec couldn't render beside the subject's other decisions."""
        self._check_disposition(subject, choice)
        self._check_nesting(subject, choice)

    def nesting(self, subject: SubjectKey, choice: Choice) -> str | None:
        """Why the session would refuse ``choice`` beside rules for a column or its paths."""
        with self._mutex:
            try:
                self._check_nesting(subject, choice)
            except RefusedError as error:
                return str(error)
            return None

    def _check_nesting(self, subject: SubjectKey, choice: Choice) -> None:
        """Refuse a rule for all of a column beside rules for JSON paths inside it.

        A spec gives a column one rule or rules for its paths, never both, so
        a person removes one kind before choosing the other. A rule that keeps
        real values renders as a note, and stands beside either.
        """
        if not isinstance(choice, HandlingChoice) or choice.rule is None:
            return
        key = self.state.resolve(subject)
        if isinstance(key, ColumnKey):
            inside = [
                record.subject.path
                for record in self.state.accepted(Channel.HANDLING)
                if isinstance(record.subject, PathKey)
                and self.state.resolve(record.subject.column) == key
                and _ruled(record)
            ]
            if inside:
                others = "" if len(inside) == 1 else f" and {len(inside) - 1} more"
                message = (
                    f"{key} can't have a rule for all of it while its JSON paths have rules"
                    f" ({inside[0]}{others}): keep the paths' rules and leave the column as it"
                    " is, or set those paths to keep real first"
                )
                raise RefusedError(message)
        if isinstance(key, PathKey):
            whole = self.state.decision(key.column, Channel.HANDLING)
            if whole is not None and _ruled(whole):
                message = (
                    f"{key} can't have a rule while {key.column} has one for all of it"
                    f" ({whole.named}): set the column to keep real first, or change the"
                    " column's rule instead"
                )
                raise RefusedError(message)

    def _check_disposition(self, subject: SubjectKey, choice: Choice) -> None:
        """Refuse a disposition that puts a table kept with rows under a pattern that takes it out.

        A build excludes every table an ``exclude.tables`` or ``structure_only``
        pattern matches, whatever its own decision says, so a table a person
        decided to keep with rows and such a pattern can't both stand. Either
        way round, the newer one is refused, naming the other.
        """
        if not isinstance(choice, DispositionChoice):
            return
        if isinstance(subject, PatternKey) and choice.disposition is not Disposition.KEEP:
            kept = [
                str(table)
                for table in patterns.tables(self.state)
                if matches(subject, table, case_sensitive=self.case_sensitive)
                and _kept_by_choice(self.state.decision(table, Channel.DISPOSITION))
            ]
            if kept:
                message = (
                    f"{subject} would {_TAKES[choice.disposition]} tables a person decided to"
                    f" keep with rows: {', '.join(kept)}; narrow the pattern, or change those"
                    " decisions first"
                )
                raise RefusedError(message)
        if isinstance(subject, TableKey) and choice.disposition is Disposition.KEEP:
            covered = self.state.covering(subject, case_sensitive=self.case_sensitive)
            if covered is not None:
                message = (
                    f"table pattern {covered.pattern} would {_TAKES[covered.disposition]}"
                    f" {subject}, so it can't be kept with rows; narrow or remove the pattern"
                    " first"
                )
                raise RefusedError(message)

    def confirm(self, caller: Caller, decision: int, request: Decide) -> Written:
        """Confirm a decision adopted from a starting spec, or one a session or agent accepted."""
        with self._mutex:
            record = self._decision(decision)
            rights.require(self.state, caller, record.subject, Role.DECIDER, "confirm a decision")
            event = DecisionConfirmed(
                actor=caller.actor,
                subject=record.subject,
                decision=decision,
                reasoning=request.reasoning,
            )
            return self._write(record.subject, request.if_version, event)

    def accept_batch(self, caller: Caller, request: AcceptBatch) -> Batched:
        """Accept what waits inside a scope at once, or with ``dry_run`` say what that would do.

        Only a person accepts a batch; anyone may preview one. Each subject
        gets the event a single acceptance or confirmation would write, by the
        person, naming the batch, so the batch is one change to undo.
        """
        with self._mutex:
            asked = batching.Asked(
                scope=request.scope,
                filter=request.narrowed,
                caller=caller,
                reasoning=request.reasoning,
                case_sensitive=self.case_sensitive,
                rewritten=frozenset(self.rewritten()),
                check=self._check_choice,
                show=None if request.show is None else frozenset(request.show),
                since=self._since(request.changed),
            )
            planned = batching.plan(self.state, asked)
            if request.dry_run:
                return Batched(planned, None)
            self._writable()
            items = self._batch_items(caller, request, planned)
            batch = Batch(first=self.state.seq + 1, scope=request.scope, filter=request.narrowed)
            before = len(self.survey.events)
            with self.batched():
                for item in items:
                    self._batch_item(caller, item, batch, request.reasoning)
            written = Written(self.survey.events[before], tuple(self.survey.events[before + 1 :]))
            return Batched(planned, written)

    def _since(self, changed: Changed) -> int | None:
        """The event the "changed since" filter counts from; None for any time."""
        match changed:
            case "session":
                session = self.state.session
                return self.state.seq if session is None else session.opened
            case "pull":
                return 0 if self.last_pull is None else self.last_pull.seq
            case _:
                return None

    def _batch_items(
        self, caller: Caller, request: AcceptBatch, planned: batching.Plan
    ) -> list[batching.Item]:
        """What a batch writes, once it is sure the caller may write it."""
        if caller.actor.kind is not ActorKind.HUMAN:
            message = (
                f"{caller.actor.id} may only preview a batch (dry_run); agents propose, and"
                " people accept"
            )
            raise rights.ForbiddenError(message)
        if planned.name is not None and request.confirm != planned.name:
            message = (
                f"{request.scope} covers a whole database; type its name, {planned.name}, as"
                " confirm to accept it"
            )
            raise RefusedError(message)
        items = [
            *(planned.proposals if request.proposals else ()),
            *(planned.unreviewed if request.unreviewed else ()),
        ]
        if not items:
            wanted = " or ".join(
                word
                for word, given in (
                    ("proposals", request.proposals),
                    ("unreviewed decisions", request.unreviewed),
                )
                if given
            )
            message = (
                f"nothing inside {request.scope} waits as {wanted} a batch accepts"
                if wanted
                else "say what to accept: proposals, unreviewed decisions, or both"
            )
            raise RefusedError(message)
        if request.digest is not None and request.digest != planned.digest:
            message = (
                f"what a batch would write in {request.scope} is no longer what your preview"
                " showed; something changed since, so preview the batch again"
            )
            raise RefusedError(message)
        return items

    def _batch_item(
        self, caller: Caller, item: batching.Item, batch: Batch, reasoning: str | None
    ) -> None:
        """Write one subject's part of a batch, as the person."""
        actor, subject = caller.actor, item.subject
        if item.decision is None:
            proposed = self._append(
                DecisionProposed(
                    actor=actor,
                    subject=subject,
                    choice=item.choice,
                    rests_on=item.rests_on,
                    reasoning=reasoning,
                    batch=batch,
                )
            )
            decision = proposed.seq
        elif item.action is batching.Action.CONFIRM:
            self._append(
                DecisionConfirmed(
                    actor=actor,
                    subject=subject,
                    decision=item.decision,
                    reasoning=reasoning,
                    batch=batch,
                )
            )
            return
        else:
            decision = item.decision
        self._append(
            DecisionAccepted(
                actor=actor, subject=subject, decision=decision, reasoning=reasoning, batch=batch
            )
        )

    def choose(self, caller: Caller, request: Choose) -> Written:
        """Give a subject a new decision, accepted at once in place of its current one, if any.

        One request writes the proposal, the current decision's supersession
        and the acceptance, so the subject is never without a decision between
        them. Decisions that rest on the one replaced are flagged stale.

        A handling rule that a hook statement's proposal also gives cites the
        statement, so rendering takes it out of its hook, as accepting the
        proposal does. Giving a column the rule it has again, citing such a
        statement, records that the rule replaces it.
        """
        with self._mutex:
            self._writable()
            self._check_version(request.subject, request.if_version)
            self._check_ground(request.rests_on)
            evidence = self._hooked(request.subject, request.choice, request.evidence)
            request = request.model_copy(update={"evidence": evidence})
            return self._choose(caller, request.subject, request.choice, request)

    def _hooked(
        self, subject: SubjectKey, choice: Choice, evidence: tuple[Evidence, ...]
    ) -> tuple[Evidence, ...]:
        """``evidence``, with the hook statements open proposals of ``choice`` cite.

        A hook statement the caller cites must be one that sets ``subject`` to
        what ``choice`` does.
        """
        key = self.state.resolve(subject)
        statements = {
            proposal.statement
            for entry in self.hooks
            for proposal in entry.proposals
            if self.state.resolve(proposal.column) == key and proposal.choice == choice
        }
        for item in evidence:
            if isinstance(item, HookEvidence) and item.hook not in statements:
                message = f"no hook statement gives {key} that rule, so the rule can't replace one"
                raise RefusedError(message)
        found = self.state.subject(key)
        opened = [
            item
            for seq in (() if found is None else sorted(found.decisions))
            if (record := self.state.decisions[seq]).status is DecisionStatus.PROPOSED
            and record.choice == choice
            for item in record.evidence
            if isinstance(item, HookEvidence)
        ]
        return tuple(dict.fromkeys((*evidence, *opened)))

    def _choose(
        self,
        caller: Caller,
        subject: SubjectKey,
        choice: Choice,
        request: Decide,
        grounds: tuple[tuple[int, ...], tuple[Evidence, ...]] = ((), ()),
    ) -> Written:
        if caller.actor.kind is not ActorKind.HUMAN:
            message = (
                f"{caller.actor.id} can't change a decision; agents propose, and people decide"
            )
            raise RefusedError(message)
        _check_reason(choice, request.reasoning)
        channel = Channel(choice.channel)
        key = self.state.resolve(subject)
        rights.require(self.state, caller, key, Role.DECIDER, "change a decision")
        rights.unlocked(self.state, caller, key, channel, "change a decision")
        self._check_choice(key, choice)
        current = self.state.decision(subject, channel)
        rests_on, evidence = (
            (request.rests_on, request.evidence) if isinstance(request, Choose) else grounds
        )
        # Giving a column its rule again, citing a hook statement, records that it replaces it.
        replaces = current is not None and any(
            isinstance(item, HookEvidence) and item not in current.evidence for item in evidence
        )
        if (
            current is not None
            and not replaces
            and _same_choice(current, choice, request.reasoning)
        ):
            message = (
                f"{current.named} already gives {self.state.resolve(subject)} that {channel};"
                " accept it again instead if it is stale"
            )
            raise RefusedError(message)
        reasoning = request.reasoning
        before = len(self.survey.events)
        with self.batched():
            proposed = self._append(
                DecisionProposed(
                    actor=caller.actor,
                    subject=subject,
                    choice=choice,
                    rests_on=rests_on,
                    evidence=evidence,
                    reasoning=reasoning,
                )
            )
            if current is not None:
                self._append(
                    DecisionSuperseded(
                        actor=caller.actor,
                        subject=subject,
                        decision=current.id,
                        by=proposed.seq,
                        reasoning=reasoning,
                    )
                )
            self._append(
                DecisionAccepted(
                    actor=caller.actor, subject=subject, decision=proposed.seq, reasoning=reasoning
                )
            )
            if current is not None:
                self._flag(current.id)
            if proposed.seq in self._policies:
                self._enact(proposed.seq)
        return Written(proposed, tuple(self.survey.events[before + 1 :]))

    def add_size(self, caller: Caller, request: AddSize) -> Written:
        """Add a size, perhaps extending another; a size the survey has is changed instead."""
        key = SizeKey(request.name)
        with self._mutex:
            self._writable()
            self._check_version(key, request.if_version)
            if self.state.decision(key, Channel.SIZES) is not None:
                message = f"the survey already has {key}; change its decision instead"
                raise RefusedError(message)
            extends = request.extends
            if extends is not None and self.state.decision(SizeKey(extends), Channel.SIZES) is None:
                message = f"{key} can't extend size/{extends}, which the survey doesn't have"
                raise RefusedError(message)
            choice = SizesChoice(extends=extends, seeds=request.seeds, follow=request.follow)
            return self._choose(caller, key, choice, request)

    def remove_size(self, caller: Caller, request: RemoveSize) -> Written:
        """Remove a size: supersede its decision. A size another extends can't be removed."""
        key = SizeKey(request.name)
        with self._mutex:
            record = self._current(key, Channel.SIZES)
            sizes = extending(self.state, request.name)
            if sizes:
                message = f"{', '.join(sizes)} extends {key}; remove or change it first"
                raise RefusedError(message)
            return self._remove(caller, record, request)

    def add_pattern(self, caller: Caller, request: AddPattern) -> Written:
        """Add a table pattern that excludes the tables it matches, or copies them without rows."""
        key = PatternKey(request.glob)
        with self._mutex:
            self._writable()
            self._check_version(key, request.if_version)
            if request.disposition is Disposition.KEEP:
                message = (
                    "a table pattern excludes tables or copies them without rows; one that keeps"
                    " them is no pattern at all"
                )
                raise RefusedError(message)
            if self.state.decision(key, Channel.DISPOSITION) is not None:
                message = f"the survey already has {key}; change its decision instead"
                raise RefusedError(message)
            choice = DispositionChoice(disposition=request.disposition)
            return self._choose(caller, key, choice, request)

    def remove_pattern(self, caller: Caller, request: RemovePattern) -> Written:
        """Remove a table pattern: supersede its decision, so no spec lists it."""
        key = PatternKey(request.glob)
        with self._mutex:
            return self._remove(caller, self._current(key, Channel.DISPOSITION), request)

    def _current(self, key: SubjectKey, channel: Channel) -> DecisionRecord:
        record = self.state.decision(key, channel)
        if record is None:
            message = f"{key} has no accepted decision to remove"
            raise NotFoundError(message)
        return record

    def _remove(self, caller: Caller, record: DecisionRecord, request: Decide) -> Written:
        rights.decide(self.state, caller, record, "supersede")
        self._unlocked(caller, record, "supersede a decision")
        event = DecisionSuperseded(
            actor=caller.actor,
            subject=record.subject,
            decision=record.id,
            reasoning=request.reasoning,
        )
        return self._write(record.subject, request.if_version, event)

    def changes(self, caller: Caller, *, everyone: bool = False) -> list[tuple[Change, str | None]]:
        """The caller's changes in the open session, or everyone's, newest first.

        Each comes with why the caller can't undo it now, or None when they can.
        """
        with self._mutex:
            found = changes(self.state, self.survey.events)
            return [
                (change, self._why_not(caller, change, found))
                for change in reversed(found)
                if everyone or change.actor.id == caller.actor.id
            ]

    def _why_not(self, caller: Caller, change: Change, found: list[Change]) -> str | None:
        if caller.actor.id not in {change.actor.id, self.owner.id}:
            return f"only {change.actor.id}, who made it, or the session's owner can undo it"
        try:
            self._may_undo(caller, change)
        except RefusedError as error:
            return str(error)
        return why_not(self.state, change, found)

    def _may_undo(self, caller: Caller, change: Change) -> None:
        """Refuse an undo by someone who no longer decides there, or whom a lock binds.

        The session's owner undoes anyone's change; its maker undoes it while
        they still decide at its subject, or at each subject of a batch.
        """
        for item in change.items:
            self._may_undo(caller, item)
        if change.items:
            return
        subject, channel = slot(self.state, change)
        if channel is None:
            rights.require(self.state, caller, None, Role.OWNER, "undo a code base's change")
            return
        if caller.actor.id != self.owner.id:
            rights.require(self.state, caller, subject, Role.DECIDER, "undo a change")
        rights.unlocked(self.state, caller, subject, channel, "undo a change")

    def _check_undone(self, events: Sequence[Event]) -> None:
        """Refuse an undo that would accept again a decision the session would refuse now."""
        for back in events:
            if isinstance(back, DecisionAccepted):
                record = self.state.decisions[back.decision]
                try:
                    self._check_choice(record.subject, record.choice)
                except RefusedError as error:
                    message = f"the change can't be undone: {error}"
                    raise RefusedError(message) from error

    def undo(self, caller: Caller, seq: int, request: Decide) -> Written:
        """Undo change ``seq``: write the events that put back what it replaced.

        Only the person who made the change, while they decide there, or the
        session's owner, can undo it, and only while no later change on its
        subject and channel stands and no lock binds the caller there. A
        batch is about many subjects, so its undo checks no ``if_version``:
        it is refused instead when anything in it moved on.
        """
        with self._mutex:
            self._writable()
            found = changes(self.state, self.survey.events)
            change = next((each for each in found if each.id == seq), None)
            if change is None:
                message = "that is not a change a person made in this session"
                raise NotFoundError(message)
            if caller.actor.id not in {change.actor.id, self.owner.id}:
                message = (
                    f"only {change.actor.id}, who made the change, or the session's owner"
                    " can undo it"
                )
                raise rights.ForbiddenError(message)
            self._may_undo(caller, change)
            if not change.items:
                subject, _ = slot(self.state, change)
                self._check_version(subject, request.if_version)
            reason = why_not(self.state, change, found)
            if reason is not None:
                message = f"the change can't be undone: {reason}"
                raise RefusedError(message)
            if change.code is not None:
                return self._undo_code(caller, change, change.code, request.reasoning)
            self._check_undone(undoing(self.state, change, caller.actor, request.reasoning))
            before = len(self.survey.events)
            current = set(self.state.current.values())
            with self.batched():
                written = [
                    self._append(event)
                    for event in undoing(self.state, change, caller.actor, request.reasoning)
                ]
                # Once all are written, so a decision accepted again counts as current. An
                # acceptance undone leaves its decision proposed, no longer current.
                for event in written:
                    if isinstance(event, DecisionSuperseded | DecisionReopened) and (
                        event.decision in current
                    ):
                        self._flag(event.decision)
            return Written(self.survey.events[before], tuple(self.survey.events[before + 1 :]))

    def _undo_code(
        self, caller: Caller, change: Change, code: CodeKey, reasoning: str | None
    ) -> Written:
        """Take back a code base's addition, or put back the code base a removal took out.

        A code base put back is at the revision it left, with the uses its
        removal contradicted observed again; a rescan moves it on.
        """
        before = len(self.survey.events)
        with self.batched():
            if change.kind is ChangeKind.ADD_CODE:
                current = self._base(code.name)
                self._append(
                    CodeRemoved(
                        actor=caller.actor, subject=current, undoes=change.id, reasoning=reasoning
                    )
                )
                self._retire(
                    code.name,
                    [],
                    f"undoing {change.actor.id}'s change at {when(change.at)} took code base out",
                )
                coding.forget(self._cache(code.name))
            else:
                self._append(self._readded(caller, change, code, reasoning))
                for record in self._removed_uses(change.id):
                    self._append(
                        FactObserved(
                            actor=caller.actor,
                            subject=record.subject,
                            fact=record.fact,
                            reasoning=reasoning,
                        )
                    )
        return Written(self.survey.events[before], tuple(self.survey.events[before + 1 :]))

    def _readded(
        self, caller: Caller, change: Change, code: CodeKey, reasoning: str | None
    ) -> CodeAdded:
        """The code base a removal took out, added again where and as it was read."""
        added = next(
            event
            for event in reversed(self.survey.events[: change.id])
            if isinstance(event, CodeAdded)
            and isinstance(event.subject, CodeKey)
            and event.subject.name == code.name
        )
        return CodeAdded(
            actor=caller.actor,
            subject=code,
            location=added.location,
            ref=added.ref,
            paths=added.paths,
            credentials=added.credentials,
            pinned=added.pinned,
            undoes=change.id,
            reasoning=reasoning,
        )

    def _removed_uses(self, removal: int) -> list[FactRecord]:
        """The uses a code base's removal, event ``removal``, contradicted right after it."""
        after = itertools.takewhile(
            lambda event: isinstance(event, FactContradicted) and event.actor == self.actor,
            self.survey.events[removal:],
        )
        return [
            self.state.facts[event.fact] for event in after if isinstance(event, FactContradicted)
        ]

    def reject(self, caller: Caller, decision: int, request: Note) -> Written:
        """Reject a proposed decision."""
        with self._mutex:
            record = self._decision(decision)
            rights.decide(self.state, caller, record, "reject")
            event = DecisionRejected(
                actor=caller.actor,
                subject=record.subject,
                decision=decision,
                reasoning=request.reasoning,
            )
            return self._write(record.subject, request.if_version, event)

    def supersede(self, caller: Caller, decision: int, request: Supersede) -> Written:
        """Stop an accepted decision being current, perhaps for a newer one.

        Decisions that rest on it are flagged stale, and their deciders asked.
        """
        with self._mutex:
            record = self._decision(decision)
            rights.decide(self.state, caller, record, "supersede")
            self._unlocked(caller, record, "supersede a decision")
            event = DecisionSuperseded(
                actor=caller.actor,
                subject=record.subject,
                decision=decision,
                by=request.by,
                reasoning=request.reasoning,
            )
            return self._write(record.subject, request.if_version, event)

    def ask(self, caller: Caller, request: Ask) -> Written:
        """Ask a question, about a subject or the survey as a whole."""
        event = QuestionAsked(
            actor=caller.actor,
            subject=request.subject,
            question=request.question,
            to=request.to,
            about=request.about,
            reasoning=request.reasoning,
        )
        return self._write(request.subject, request.if_version, event)

    def answer(self, caller: Caller, question: int, request: Reply) -> Written:
        """Answer an open question; one addressed to deciders or owners needs one to answer it."""
        with self._mutex:
            subject = self._question(question)
            rights.answer(self.state, caller, self.state.questions[question])
            event = QuestionAnswered(
                actor=caller.actor,
                subject=subject,
                question=question,
                answer=request.answer,
                reasoning=request.reasoning,
            )
            return self._write(subject, request.if_version, event)

    def withdraw(self, caller: Caller, question: int, request: Note) -> Written:
        """Withdraw an open question that no longer needs an answer."""
        with self._mutex:
            subject = self._question(question)
            event = QuestionWithdrawn(
                actor=caller.actor, subject=subject, question=question, reasoning=request.reasoning
            )
            return self._write(subject, request.if_version, event)

    def inquire(self, caller: Caller, request: Inquire) -> Written:
        """Ask an inquiry. It runs in the background; the log says how it ends."""
        if request.inquiry is InquiryKind.SURVEY:
            message = "only the session asks survey inquiries, in its judge pass"
            raise RefusedError(message)
        inquirer = self.inquirer
        if inquirer is None:
            message = (
                "this session has no source to ask; start it with one of the pipeline's specs"
                " to run inquiries"
            )
            raise NoSourceError(message)
        event = InquiryAsked(
            actor=caller.actor,
            subject=request.subject,
            reasoning=request.reasoning,
            inquiry=request.inquiry,
            condition=request.condition,
            judged=request.judged,
            rule=request.rule,
            where=request.where,
            parents=request.parents,
        )
        with self._mutex:
            # Checked and charged under the session's lock, so two asks can't both slip under.
            refused = self.ledger.over(caller.actor.id, self.budget_of(caller.actor.id))
            if refused is not None:
                raise refused
            if self._pending >= self._workers + self._queue:
                message = (
                    f"{self._pending} inquiries are running or waiting, as many as this session"
                    f" takes ({self._workers} workers and a queue of {self._queue}); ask again"
                    " once some have ended"
                )
                raise QueueFullError(message)
            written = self._write(request.subject, request.if_version, event)
            self.ledger.charge(caller.actor.id, Spend.INQUIRIES)
            asked = self.state.inquiries[written.event.seq].asked
            self._pending += 1
            self._fill()
            self._waiting.put((inquirer, asked))
        return written

    def viewed(self, caller: Caller, table: TableKey, rules: PreviewRules, rows: int) -> Event:
        """Record that ``caller`` saw ``rows`` real rows of ``table``, previewed with ``rules``."""
        with self._mutex:
            self._writable()
            return self._append(
                PreviewViewed(actor=caller.actor, subject=table, rules=rules, rows=rows)
            )

    # Code bases

    def _cache(self, name: str) -> Path:
        """Where the bare clone of a code base at a git URL is kept between scans."""
        return self.directory / "code" / f"{name}.git"

    def _scan(self, name: str, where: coding.Where) -> tuple[coding.Snapshot, list[coding.Found]]:
        """A code base's files at the revision its ref names now, and the SQL uses in them.

        It reads git and the files outside the session's lock, so other
        requests go on while it runs.
        """
        found = coding.snapshot(where, self._cache(name))
        return found, coding.references(found.files, self.dialect)

    def add_code(self, caller: Caller, request: AddCode) -> Written:
        """Scan a code base at a git URL or a directory on the server, and add it with its uses."""
        where = coding.Where(request.location, request.ref, request.paths, request.credentials)
        with self._mutex:
            self._writable()
            rights.require(self.state, caller, None, Role.OWNER, "add a code base")
            self._absent(request.name)
            coding.check(where)
        snapshot, found = self._scan(request.name, where)
        with self._mutex:
            self._absent(request.name)
            key = CodeKey(request.name, snapshot.revision)
            self._writable()
            self._check_version(key, request.if_version)
            added = self._append(
                CodeAdded(
                    actor=caller.actor,
                    subject=key,
                    location=request.location,
                    ref=request.ref,
                    paths=request.paths,
                    credentials=request.credentials,
                    pinned=snapshot.pinned,
                    reasoning=request.reasoning,
                )
            )
            uses = self._record_uses(caller, key, self._found(found), request.reasoning)
            return Written(added, uses)

    def _absent(self, name: str) -> None:
        current = self.state.code.get(name)
        if current is not None:
            message = f"code base {name} is already in the survey, at {current}; rescan it instead"
            raise RefusedError(message)

    def _base(self, name: str) -> CodeKey:
        record = self.state.bases.get(name)
        if record is None:
            message = f"{name} is not a code base in the survey"
            raise NotFoundError(message)
        return record.key

    def rescan_code(self, caller: Caller, name: str, request: Note) -> Written | Rescanned:
        """Scan a code base again at the newest commit its ref names, and move it there.

        Uses the new revision still has stay; the code base's other uses no
        longer hold and are contradicted, which flags decisions resting on
        them stale. At the same revision, nothing is written.
        """
        with self._mutex:
            self._writable()
            rights.require(self.state, caller, None, Role.CONTRIBUTOR, "rescan a code base")
            key = self._base(name)
            added = self.state.bases[name].added
            if added.location is None:
                message = (
                    f"code base {name} was added at a revision an agent read, with no location"
                    " to scan; remove it and add it again by its git URL or path"
                )
                raise RefusedError(message)
            where = coding.Where(added.location, added.ref, added.paths, added.credentials)
        snapshot, found = self._scan(name, where)
        with self._mutex:
            current = self._base(name)
            self._writable()
            self._check_version(current, request.if_version)
            if snapshot.revision == current.revision:
                return Rescanned(current, self.version(current))
            new = CodeKey(name, snapshot.revision)
            moved = self._append(
                CodeUpdated(
                    actor=caller.actor,
                    subject=new,
                    previous=key.revision,
                    reasoning=request.reasoning,
                )
            )
            before = len(self.survey.events)
            uses = self._found(found)
            kept = self._retire(name, uses, f"code base {name} moved to {new.revision}")
            fresh = [use for use in uses if (use[0], use[1].path, use[1].reference.use) not in kept]
            self._record_uses(caller, new, fresh, request.reasoning)
            return Written(moved, tuple(self.survey.events[before:]))

    def remove_code(self, caller: Caller, name: str, request: Note) -> Written:
        """Take a code base out of the survey: its uses no longer hold, and its clone goes."""
        with self._mutex:
            self._writable()
            rights.require(self.state, caller, None, Role.OWNER, "remove a code base")
            key = self._base(name)
            self._check_version(key, request.if_version)
            removed = self._append(
                CodeRemoved(actor=caller.actor, subject=key, reasoning=request.reasoning)
            )
            before = len(self.survey.events)
            self._retire(name, [], f"code base {name} left the survey")
            coding.forget(self._cache(name))
            return Written(removed, tuple(self.survey.events[before:]))

    def record_code_uses(self, caller: Caller, request: RecordUses) -> Written:
        """Record uses a driver found in a code base, at its current revision."""
        code = request.subject
        with self._mutex:
            rights.require(self.state, caller, None, Role.CONTRIBUTOR, "record code uses")
            current = self._base(code.name)
            if current != code:
                message = (
                    f"code base {code.name} is at {current.revision}, not {code.revision}; record"
                    " the uses you find at that revision"
                )
                raise RefusedError(message)
            for use in request.uses:
                if not self.state.takes_fact(use.subject, "code_use"):
                    message = f"a code use is about a table, column or JSON path, not {use.subject}"
                    raise RefusedError(message)
            self._writable()
            self._check_version(code, request.if_version)
            facts = [
                FactObserved(
                    actor=caller.actor,
                    subject=use.subject,
                    fact=CodeUseFact(code=code, path=use.path, line=use.line, use=use.use),
                    reasoning=request.reasoning,
                )
                for use in request.uses
            ]
            first, *rest = [self._append(fact) for fact in facts]
            return Written(first, tuple(rest))

    def _found(self, found: Sequence[coding.Found]) -> list[tuple[SubjectKey, coding.Found]]:
        """Each use a scan found, on the survey's table or column, once each; others dropped."""
        names = self._names()
        seen: set[tuple[SubjectKey, str, int, CodeUse]] = set()
        uses: list[tuple[SubjectKey, coding.Found]] = []
        for item in found:
            subject = names.subject(item.reference)
            if subject is None:
                continue
            mark = (subject, item.path, item.line, item.reference.use)
            if mark not in seen:
                seen.add(mark)
                uses.append((subject, item))
        return uses

    def _record_uses(
        self,
        caller: Caller,
        code: CodeKey,
        uses: Sequence[tuple[SubjectKey, coding.Found]],
        reasoning: str,
    ) -> tuple[Event, ...]:
        return tuple(
            self._append(
                FactObserved(
                    actor=caller.actor,
                    subject=subject,
                    fact=CodeUseFact(
                        code=code, path=item.path, line=item.line, use=item.reference.use
                    ),
                    reasoning=reasoning,
                )
            )
            for subject, item in uses
        )

    def _retire(
        self, name: str, uses: Sequence[tuple[SubjectKey, coding.Found]], why: str
    ) -> set[tuple[SubjectKey, str, CodeUse]]:
        """Contradict the code base's live uses that ``uses`` doesn't hold; return those it does."""
        again = {(subject, item.path, item.reference.use) for subject, item in uses}
        kept: set[tuple[SubjectKey, str, CodeUse]] = set()
        live: list[tuple[FactRecord, CodeUseFact]] = [
            (record, fact)
            for record in self.state.facts.values()
            if isinstance(fact := record.fact, CodeUseFact)
            and fact.code.name == name
            and record.contradicted is None
        ]
        for record, fact in live:
            mark = (record.subject, fact.path, fact.use)
            if mark in again:
                kept.add(mark)
                continue
            self._append(
                FactContradicted(
                    actor=self.actor, subject=record.subject, fact=record.id, reasoning=why
                )
            )
            self._flag(record.id)
        return kept

    def set_budget(self, caller: Caller, request: SetBudget) -> Written:
        """Set an actor's budget, or the default; a survey-wide write, so a person's."""
        event = BudgetSet(
            actor=caller.actor,
            holder=request.holder,
            budget=request.budget,
            reasoning=request.reasoning,
        )
        return self._write(None, request.if_version, event)

    def claim(self, caller: Caller, request: ClaimSubject) -> Claim:
        """Claim a subject for the caller, or renew their claim; see :mod:`.claims`."""
        with self._mutex:
            self._writable()
            key = self.state.resolve(request.subject)
            claim = self.claims.claim(caller.actor, key, request.note)
            self._notify()
            return claim

    def release(self, caller: Caller, request: ReleaseClaim, *, anyone: bool = False) -> Claim:
        """Release the caller's claim on a subject, or with ``anyone``, whoever's it is."""
        with self._mutex:
            try:
                released = self.claims.release(
                    caller.actor, self.state.resolve(request.subject), anyone=anyone
                )
            except LookupError as error:
                raise NotFoundError(str(error)) from None
            self._notify()
            return released

    def grant_role(self, caller: Caller, request: GrantRole) -> Written:
        """Give a person a role, in the whole survey or within some subjects; owners only."""
        with self._mutex:
            rights.require(self.state, caller, None, Role.OWNER, "grant roles")
            event = RoleGranted(
                actor=caller.actor,
                holder=request.holder,
                role=request.role,
                within=request.within,
                reasoning=request.reasoning,
            )
            return self._write(None, request.if_version, event)

    def grant_agent(self, caller: Caller, request: GrantAgent) -> Written:
        """Let an agent accept some kinds of decision, or lock, in some subjects; owners only."""
        with self._mutex:
            rights.require(self.state, caller, None, Role.OWNER, "grant agents rights")
            event = AgentGranted(
                actor=caller.actor,
                agent=request.agent,
                accept=request.accept,
                lock=request.lock,
                within=request.within,
                reasoning=request.reasoning,
            )
            return self._write(None, request.if_version, event)

    def revoke_grant(self, caller: Caller, grant: int, request: Note) -> Written:
        """Revoke a role or an agent's grant; owners only."""
        with self._mutex:
            rights.require(self.state, caller, None, Role.OWNER, "revoke grants")
            authority = self.state.authority
            if grant not in authority.roles and grant not in authority.agents:
                message = "the survey has no such grant"
                raise NotFoundError(message)
            event = GrantRevoked(actor=caller.actor, grant=grant, reasoning=request.reasoning)
            return self._write(None, request.if_version, event)

    def lock(self, caller: Caller, request: Lock) -> Written:
        """Lock an accepted decision, a subject and all inside it, or a policy.

        Deciders and owners lock where they decide, and agents where an
        owner's grant lets them.
        """
        with self._mutex:
            subject = request.subject
            if request.decision is not None:
                record = self._decision(request.decision)
                if subject is not None and self.state.resolve(subject) != record.subject:
                    message = f"{record.named} is about {record.subject}, not {subject}"
                    raise RefusedError(message)
                subject = record.subject
            rights.place(self.state, caller, subject)
            event = LockPlaced(
                actor=caller.actor,
                subject=subject,
                decision=request.decision,
                policy=request.policy,
                reasoning=request.reasoning,
            )
            return self._write(subject, request.if_version, event)

    def lift(self, caller: Caller, lock: int, request: Note) -> Written:
        """Lift a lock: its locker, an owner, or for an agent's lock, a person who decides there."""
        with self._mutex:
            record = self.state.authority.locks.get(lock)
            if record is None:
                message = "the survey has no such lock"
                raise NotFoundError(message)
            rights.lift(self.state, caller, record)
            event = LockLifted(
                actor=caller.actor, subject=record.subject, lock=lock, reasoning=request.reasoning
            )
            return self._write(record.subject, request.if_version, event)

    def close(self, caller: Caller, request: Note) -> Written:
        """Close the session: end running inquiries as interrupted, then write who closed it."""
        with self._mutex:
            self._writable()
            self._check_version(None, request.if_version)
            if caller.actor.kind is not ActorKind.HUMAN:
                message = f"{caller.actor.id} can't close the session; only a person closes one"
                raise RefusedError(message)
            ended = [
                self._append(
                    InquiryEnded(
                        actor=self.actor,
                        subject=record.subject,
                        inquiry=record.id,
                        outcome=InquiryOutcome.INTERRUPTED,
                        reasoning="the session closed while the inquiry ran",
                    )
                )
                for record in self.state.running()
            ]
            closed = self._append(SessionClosed(actor=caller.actor, reasoning=request.reasoning))
            self.closed = True
            return Written(closed, tuple(ended))

    def record(self, event: Event, *, contradict: bool = False) -> Event:
        """Write an event the session makes as itself, such as a survey's facts and decisions.

        A refine session also writes as ``session/survey``, in its judge pass.
        With ``contradict``, a fact contradicts older facts that answer the
        same question differently, as an inquiry's answer does.
        """
        with self._mutex:
            self._writable()
            if event.actor not in (self.actor, SURVEY_ACTOR) or (
                self.mode is SessionMode.SURVEY and event.actor != self.actor
            ):
                message = (
                    f"a {self.mode} session records only its own events, not {event.actor.id}'s"
                )
                raise RefusedError(message)
            written = self._append(event)
            if contradict and isinstance(written, FactObserved):
                self._contradict_older(written.seq, written.fact)
            return written

    @contextmanager
    def batched(self) -> Generator[None]:
        """Hold the session while many events are written, and sync them to disk once.

        Nobody reads the survey until the batch is written and synced.
        """
        with self._mutex, self.survey.batched():
            yield

    def finish(self, reasoning: str) -> Event:
        """Close a survey session as itself, once its work is written."""
        with self._mutex:
            self._writable()
            if self.mode is not SessionMode.SURVEY:
                message = "only a survey session closes itself; a person closes a refine session"
                raise RefusedError(message)
            closed = self._append(SessionClosed(actor=self.actor, reasoning=reasoning))
            self.closed = True
            return closed

    def stop(self) -> None:
        """Stop serving: wake every watcher, and release the survey and the lock.

        Inquiries still running are left in the log as running; the next
        session on the directory ends them as interrupted.
        """
        with self._mutex:
            if self.stopped:
                return
            self.stopped = True
            for _ in self._pool:
                self._waiting.put(None)
            self._notify()
            self.survey.close()
            self._lock.release()

    def listening(self, url: str) -> None:
        """Record where the session listens, now that it does, in its lock."""
        with self._mutex:
            self._lock.record(dataclasses.replace(self._lock.holder, listen=url))

    def wait_for_inquiries(self, timeout: float | None = None) -> bool:
        """Wait until no inquiry is running in this process; False if ``timeout`` passed first."""
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    # Inside writes

    def _writable(self) -> None:
        if self.closed or self.stopped:
            message = "the session is closed; start a new one to make changes"
            raise ClosedError(message)

    def _check_version(self, subject: SubjectKey | None, given: int) -> None:
        current = self.version(subject)
        if given == current:
            return
        if subject is None:
            missed: list[Event] = [e for e in self.survey.since(given) if e.subject is None]
        else:
            record = self.state.subject(subject)
            seqs = [] if record is None else [s for s in record.events if s > given]
            missed = [self.survey.events[seq - 1] for seq in seqs]
        raise StaleVersionError(
            None if subject is None else self.state.resolve(subject), current, given, missed
        )

    def _write(self, subject: SubjectKey | None, if_version: int, event: Event) -> Written:
        with self._mutex:
            self._writable()
            self._check_version(subject, if_version)
            before = len(self.survey.events)
            written = self._append(event)
            match written:
                case DecisionSuperseded():
                    self._flag(written.decision)
                case DecisionAccepted() if written.decision in self._policies:
                    self._enact(written.decision)
                case _:
                    pass
            return Written(written, tuple(self.survey.events[before + 1 :]))

    def _append(self, event: Event) -> Event:
        written = self.survey.append(event)
        self._remember(written)
        if written.subject is not None:
            # A claimant's own writes about a subject keep their claim on it alive.
            self.claims.touch(written.actor, self.state.resolve(written.subject))
        self._notify()
        if isinstance(written, FactObserved):
            self._police(written.subject)
        if isinstance(written, DecisionAccepted) and self._disposing.open:
            self._disposed()
        if isinstance(written, DecisionAccepted | DecisionConfirmed):
            self._settled(written)
        if self.mode is not SessionMode.SURVEY and self._ranks(written):
            self._rank(written)
        return written

    def _ranks(self, event: Event) -> bool:
        """Whether ``event`` changes what the ranking of core tables reads."""
        match event:
            case FactObserved() | FactContradicted():
                seq = event.seq if isinstance(event, FactObserved) else event.fact
                return self.state.facts[seq].fact.fact in _RANKED_FACTS
            case DecisionAccepted() | DecisionSuperseded():
                return self.state.decisions[event.decision].channel in _RANKED_CHANNELS
            case SubjectRenamed():
                return isinstance(event.subject, TableKey | ColumnKey)
            case _:
                return False

    def _rank(self, cause: Event) -> None:
        """Rank the core tables again, and write each ``core`` fact that changed.

        A changed fact contradicts the one before it, which flags the sizes
        proposed from it stale, as any contradicted fact does.
        """
        found = seeding.changed(self.state, case_sensitive=self.case_sensitive)
        for key, fact in sorted(found.items()):
            written = self._append(
                FactObserved(
                    actor=self.actor,
                    subject=key,
                    fact=fact,
                    evidence=(EventEvidence(event=cause.seq),),
                    reasoning=(
                        "the session ranked the core tables again, because what the ranking"
                        " reads changed"
                    ),
                )
            )
            self._contradict_older(written.seq, fact)

    def _remember(self, event: Event) -> None:
        if event.subject is None:
            self._loose = event.seq
        match event:
            case DecisionFlaggedStale():
                self._flagged.add((event.decision, event.cause))
            case QuestionAsked(about=(decision, cause)) if event.actor.kind is ActorKind.SESSION:
                self._asked.add((decision, cause))
            case QuestionAsked(about=(cause,), subject=PolicyKey()) if (
                event.actor.kind is ActorKind.SESSION
            ):
                self._asked_policies.add(cause)
            case QuestionAsked(about=(cause,), subject=TableKey() as table) if (
                event.actor.kind is ActorKind.SESSION
            ):
                self._disposing.asked.add((table, cause))
                self._disposing.open[event.seq] = table
            case QuestionAnswered() | QuestionWithdrawn():
                self._disposing.open.pop(event.question, None)
            case DecisionAccepted(subject=PolicyKey()) | DecisionSuperseded(subject=PolicyKey()):
                current = self.state.current.items()
                self._policies = tuple(seq for (_, on), seq in current if on is Channel.POLICY)
            case _:
                pass

    def _notify(self) -> None:
        for wake in list(self._listeners):
            wake()

    def _decision(self, seq: int) -> DecisionRecord:
        record = self.state.decisions.get(seq)
        if record is None:
            message = "the survey has no such decision"
            raise NotFoundError(message)
        return record

    def _question(self, seq: int) -> SubjectKey | None:
        record = self.state.questions.get(seq)
        if record is None:
            message = "the survey has no such question"
            raise NotFoundError(message)
        return record.subject

    def _contradicted(self, fact: FactRecord, seq: int) -> str:
        """A fact that no longer holds, in words: the fact, and who contradicted it when.

        ``seq`` is the ``fact.contradicted`` event.
        """
        by = self.survey.events[seq - 1]
        return f"{fact.named}, which {by.actor.id} contradicted at {when(by.at)}"

    def _check_ground(self, rests_on: tuple[int, ...]) -> None:
        """Refuse to rest a decision on a fact that no longer holds, or a decision gone."""
        for seq in rests_on:
            fact = self.state.facts.get(seq)
            if fact is not None and fact.contradicted is not None:
                message = (
                    f"{self._contradicted(fact, fact.contradicted)}, so it no longer holds; rest"
                    " the decision on what replaced it"
                )
                raise RefusedError(message)
            decision = self.state.decisions.get(seq)
            if decision is not None and decision.status is DecisionStatus.SUPERSEDED:
                message = f"{decision.named} was superseded; rest the decision on what replaced it"
                raise RefusedError(message)

    def _unlocked(self, caller: Caller, record: DecisionRecord, doing: str) -> None:
        rights.unlocked(self.state, caller, record.subject, record.channel, doing)

    def _to_locker(self, caller: Caller, request: Propose, lock: LockRecord) -> Written:
        """Keep a proposal a lock holds back as a question to the locker, and write that."""
        subject = self.state.resolve(request.subject)
        channel = Channel(request.choice.channel)
        current = self.state.current.get((subject, channel))
        choice = request.choice.model_dump_json(exclude_none=True)
        event = QuestionAsked(
            actor=caller.actor,
            subject=request.subject,
            to=lock.by.id,
            about=(*(() if current is None else (current,)), *request.rests_on),
            question=(
                f"{_upper(lock.named)} holds {subject}'s {channel} as it is"
                f" ({lock.reasoning})."
                f" {caller.actor.id} proposes this instead: {choice}. Change it?"
            ),
            reasoning=request.reasoning,
            evidence=request.evidence,
        )
        return self._write(request.subject, request.if_version, event)

    # Stale flags

    def _decider(self, record: DecisionRecord) -> str:
        actor = record.decided_by if record.decided_by is not None else record.proposed_by
        if actor.kind in {ActorKind.HUMAN, ActorKind.AGENT}:
            return actor.id
        return self.owner.id

    def _flag(self, cause: int) -> None:
        """Flag every live decision that rests on ``cause`` stale, and ask its decider.

        The decisions a policy made are asked about once, on the policy, rather
        than one question each.
        """
        fact = self.state.facts.get(cause)
        record = self.state.decisions.get(cause)
        if fact is not None and fact.contradicted is not None:
            how = self._contradicted(fact, fact.contradicted)
        else:
            gone = self.state.decisions[cause]
            how = f"{gone.named}, which is no longer current"
            if gone.superseded_by is not None:
                how += f" ({self.state.decisions[gone.superseded_by].named} replaces it)"
        dependents = self.state.dependents(cause)
        for dependent in dependents:
            pair = (dependent.id, cause)
            if pair not in self._flagged:
                self._append(
                    DecisionFlaggedStale(
                        actor=self.actor,
                        subject=dependent.subject,
                        decision=dependent.id,
                        cause=cause,
                        reasoning=f"the decision rests on {how}",
                    )
                )
            if dependent.policy is not None:
                if record is not None:
                    continue
                # A fact a policy's decision rests on changed: the policy decides again if
                # the subject still fits it, and only otherwise is anyone asked.
                self._police(dependent.subject)
                if self.state.decisions[dependent.id].status is DecisionStatus.SUPERSEDED:
                    continue
            if pair not in self._asked:
                self._append(
                    QuestionAsked(
                        actor=self.actor,
                        subject=dependent.subject,
                        to=self._decider(dependent),
                        about=pair,
                        question=(
                            f"{_upper(dependent.named)} rests on {how}. Does it still hold?"
                            " Accept it again to keep it, or propose another and supersede it."
                        ),
                        reasoning="a decision's ground changed, so its decider should look again",
                    )
                )
        made = [d for d in dependents if d.policy is not None]
        if made and record is not None and cause not in self._asked_policies:
            self._ask_policy(record, how, len(made))
        self._ask_disposition(record)

    def _ask_disposition(self, record: DecisionRecord | None) -> None:
        """Ask about each table a removed table pattern leaves with no disposition at all.

        Such a table was covered only through the pattern, so without one
        a build would copy it whole, which nobody chose.
        """
        # A pattern no longer current: superseded, or proposed again by an undo.
        if record is None or record.status not in {
            DecisionStatus.SUPERSEDED,
            DecisionStatus.PROPOSED,
        }:
            return
        pattern = record.subject
        if not isinstance(pattern, PatternKey):
            return
        for table in patterns.tables(self.state):
            if (
                (table, record.id) in self._disposing.asked
                or not matches(pattern, table, case_sensitive=self.case_sensitive)
                or self.state.decision(table, Channel.DISPOSITION) is not None
                or self.state.covering(table, case_sensitive=self.case_sensitive) is not None
            ):
                continue
            self._append(
                QuestionAsked(
                    actor=self.actor,
                    subject=table,
                    to=self._decider(record),
                    about=(record.id,),
                    question=(
                        f"Table pattern {pattern} no longer covers {table}, which has no"
                        " disposition of its own. Keep it, exclude it, or copy it without"
                        " rows? Accept a disposition for it."
                    ),
                    reasoning="a table pattern was removed, so a table it covered is undecided",
                )
            )

    def _disposed(self) -> None:
        """Answer each question about an undecided table that has a disposition now."""
        for question, table in list(self._disposing.open.items()):
            held = self.state.decision(table, Channel.DISPOSITION)
            covered = self.state.covering(table, case_sensitive=self.case_sensitive)
            if held is not None:
                answer = f"{held.named} decides its disposition"
            elif covered is not None:
                answer = f"table pattern {covered.pattern} covers it, with {covered.disposition}"
            else:
                continue
            self._append(
                QuestionAnswered(
                    actor=self.actor,
                    subject=table,
                    question=question,
                    answer=answer,
                    reasoning="the table has a disposition now",
                )
            )

    def _settled(self, event: DecisionAccepted | DecisionConfirmed) -> None:
        """Settle what a person's decision on a subject's channel leaves open.

        A person who accepts or confirms a decision has decided the channel,
        so every other proposal on it is closed: the session rejects each one,
        saying whether the person decided the same or otherwise. The survey
        also asks about a table's disposition, or a column's or JSON path's
        handling, when it can't settle it, and a spec that gives a subject two
        rules asks which it should have; the session answers those questions,
        naming the decision. A rule for all of a column answers them for the
        JSON paths inside it too, since it replaces their rules. An undo
        settles nothing, and other questions people or agents asked stay open.
        """
        if event.actor.kind is not ActorKind.HUMAN or getattr(event, "undoes", None) is not None:
            return
        record = self.state.decisions[event.decision]
        subject = self.state.resolve(record.subject)
        self._close_proposals(event.actor, record, subject)
        channel = Channel.DISPOSITION if isinstance(subject, TableKey) else Channel.HANDLING
        choice = record.choice
        if (
            record.channel is not channel
            or not isinstance(subject, TableKey | ColumnKey | PathKey)
            or not isinstance(choice, DispositionChoice | HandlingChoice)
        ):
            return
        what = f"{_in_words(choice)} ({record.named})"
        settles = [(subject, f"{event.actor.id} decided its {channel}: {what}")]
        if isinstance(subject, ColumnKey) and isinstance(choice, HandlingChoice) and choice.rule:
            whole = f"{event.actor.id} decided all of {subject}: {what}"
            settles += [
                (key, whole)
                for key in sorted(self.state.subjects, key=str)
                if isinstance(key, PathKey) and self.state.resolve(key.column) == subject
            ]
        for key, answer in settles:
            found = self.state.subject(key)
            for seq in () if found is None else sorted(found.questions):
                question = self.state.questions[seq]
                if question.status is not QuestionStatus.OPEN or not (
                    question.asked_by == SURVEY_ACTOR
                    or any(offered.channel == channel for offered in question.choices)
                ):
                    continue
                self._append(
                    QuestionAnswered(
                        actor=self.actor,
                        subject=key,
                        question=seq,
                        answer=answer,
                        reasoning="a person decided what the question asked",
                    )
                )

    def _close_proposals(self, person: Actor, record: DecisionRecord, subject: SubjectKey) -> None:
        """Reject the other open proposals on the channel ``person`` decided with ``record``."""
        found = self.state.subject(subject)
        for seq in () if found is None else sorted(found.decisions):
            proposal = self.state.decisions[seq]
            if (
                seq == record.id
                or proposal.status is not DecisionStatus.PROPOSED
                or proposal.channel is not record.channel
            ):
                continue
            how = "the same" if proposal.choice == record.choice else "otherwise"
            self._append(
                DecisionRejected(
                    actor=self.actor,
                    subject=subject,
                    decision=seq,
                    reasoning=f"{person.id} decided {how} ({record.named})",
                )
            )

    def _ask_policy(self, record: DecisionRecord, how: str, count: int) -> None:
        """Ask once about the decisions a policy made, when the policy they rest on changed."""
        self._append(
            QuestionAsked(
                actor=self.actor,
                subject=record.subject,
                to=self._decider(record),
                about=(record.id,),
                question=(
                    f"{count} decisions a policy made rest on {how}, and are flagged stale."
                    " Accept the policy's replacement to decide them again, or accept or"
                    " supersede each."
                ),
                reasoning="a policy changed, so the decisions it made should be looked at again",
            )
        )

    # Policies

    def _police(self, subject: SubjectKey) -> None:
        """Let each current policy decide ``subject``, which a new fact may make it select."""
        key = self.state.resolve(subject)
        if not self._policies or not isinstance(key, TableKey | ColumnKey | PathKey):
            return
        for decision in self._policies:
            record = self.state.decisions[decision]
            _, choice = policing.rule_of(record)
            target = policing.table_of(key) if choice.decides.channel == "disposition" else key
            found = policing.selects(self.state, choice, target, case_sensitive=self.case_sensitive)
            if found is not None:
                self._decide_by(record, found)

    def _enact(self, decision: int) -> None:
        """Decide every subject the policy decision ``decision`` selects that no person decided."""
        record = self.state.decisions[decision]
        _, choice = policing.rule_of(record)
        for key in list(policing.candidates(self.state, choice)):
            found = policing.selects(self.state, choice, key, case_sensitive=self.case_sensitive)
            if found is not None:
                self._decide_by(record, found)

    def _decide_by(self, policy: DecisionRecord, found: policing.Match) -> None:
        """Make the policy's decision about the subject it selected, as the policy.

        A subject a person proposed or made a decision for on the channel
        keeps it, and so does one another current policy decided. A decision
        this policy already made stands until something it rests on changes.
        """
        rule, choice = policing.rule_of(policy)
        key, channel = found.subject, policing.channel_of(choice)
        if policing.held(self.state, key, channel, rule) is not None:
            return
        try:
            # A spec gives a column a rule or rules for its paths, never both.
            self._check_nesting(key, choice.decides)
        except RefusedError:
            return
        actor = policy_actor(rule)
        rests_on = (policy.id, *found.grounds)
        current_id = self.state.current.get((key, channel))
        current = None if current_id is None else self.state.decisions[current_id]
        if (
            current is not None
            and current.choice == choice.decides
            and current.rests_on[:1] == (policy.id,)
            and not current.stale
        ):
            return
        filed = self.state.subjects.get(key)
        pending = next(
            (
                self.state.decisions[seq]
                for seq in (filed.decisions if filed is not None else ())
                if self.state.decisions[seq].status is DecisionStatus.PROPOSED
                and self.state.decisions[seq].proposed_by == actor
                and self.state.decisions[seq].rests_on == rests_on
            ),
            None,
        )
        proposed = (
            pending.id
            if pending is not None
            else self._append(
                DecisionProposed(
                    actor=actor,
                    subject=key,
                    choice=choice.decides,
                    rests_on=rests_on,
                    evidence=(EventEvidence(event=policy.id),),
                    reasoning=choice.statement,
                )
            ).seq
        )
        accepted_by = "a person" if policy.decided_by is None else policy.decided_by.id
        if current is not None:
            self._append(
                DecisionSuperseded(
                    actor=actor,
                    subject=key,
                    decision=current.id,
                    by=proposed,
                    reasoning=f"{rule} decides {key} now",
                )
            )
            self._flag(current.id)
        self._append(
            DecisionAccepted(
                actor=actor,
                subject=key,
                decision=proposed,
                reasoning=(
                    f"{rule} selects {key}, and {accepted_by} accepted the policy ({policy.named})"
                ),
            )
        )

    # Inquiries

    def _work(self) -> None:
        """Run queued inquiries, one at a time, until the session stops."""
        while (item := self._waiting.get()) is not None:
            inquirer, asked = item
            try:
                self._run(inquirer, asked)
            finally:
                with self._idle:
                    self._pending -= 1
                    self._idle.notify_all()
                    if sys.exc_info()[0] is not None:
                        # The inquiry failed in a way nobody explained: the exception ends
                        # this worker, so another takes its place.
                        self._pool.remove(threading.current_thread())
                        self._fill()

    def _fill(self) -> None:
        """Start workers until there are as many as the session runs."""
        while len(self._pool) < self._workers and not self.stopped:
            worker = threading.Thread(target=self._work, name="inquiries", daemon=True)
            self._pool.append(worker)
            worker.start()

    def _run(self, inquirer: Inquirer, asked: InquiryAsked) -> None:
        with self._mutex:
            if not self._live(asked):
                return
        ended = False
        try:
            try:
                with inquirer.inside(asked.subject) as inside:
                    charge = charging(self.ledger, asked.actor.id)
                    answer = ask(metered(inside, charge), asked)
            except InquiryError as error:
                self._end(asked, InquiryOutcome.FAILED, str(error))
            else:
                self._answered(asked, answer)
            ended = True
        finally:
            if not ended:
                self._end(asked, InquiryOutcome.FAILED, _UNEXPECTED)

    def _live(self, asked: InquiryAsked) -> bool:
        record = self.state.inquiries.get(asked.seq)
        return not self.stopped and record is not None and record.outcome is None

    def _end(self, asked: InquiryAsked, outcome: InquiryOutcome, error: str | None) -> None:
        with self._mutex:
            if not self._live(asked):
                return
            record = self.state.inquiries[asked.seq]
            self._append(
                InquiryEnded(
                    actor=self.actor,
                    subject=record.subject,
                    inquiry=asked.seq,
                    outcome=outcome,
                    error=error,
                    reasoning=f"the {asked.inquiry} inquiry {outcome}",
                )
            )

    def _answered(self, asked: InquiryAsked, answer: Answer) -> None:
        with self._mutex:
            if not self._live(asked):
                return
            evidence = (EventEvidence(event=asked.seq),)
            facts: list[int] = []
            for event in events(answer, asked.actor, reasoning=asked.reasoning, evidence=evidence):
                seq = self._append(event).seq
                facts.append(seq)
                self._contradict_older(seq, event.fact)
            record = self.state.inquiries[asked.seq]
            self._append(
                InquiryEnded(
                    actor=self.actor,
                    subject=record.subject,
                    inquiry=asked.seq,
                    outcome=InquiryOutcome.ANSWERED,
                    facts=tuple(facts),
                    reasoning=f"the {asked.inquiry} inquiry answered with {len(facts)} facts",
                )
            )
            self._answers[asked.seq] = answer

    def _contradict_older(self, newer: int, fact: Fact) -> None:
        question = _question_of(fact)
        if question is None:
            return
        record = self.state.subjects[self.state.facts[newer].subject]
        for seq in list(record.facts):
            older = self.state.facts[seq]
            if (
                seq != newer
                and older.contradicted is None
                and _question_of(older.fact) == question
                and older.fact != fact
            ):
                self._append(
                    FactContradicted(
                        actor=self.actor,
                        subject=older.subject,
                        fact=seq,
                        by=newer,
                        reasoning=(
                            f"{self.state.facts[newer].named} answers the same question differently"
                        ),
                    )
                )
                self._flag(seq)


def _open_survey(path: Path, options: Options) -> Survey:
    """Open the survey at ``path``, or start one."""
    if not path.exists():
        if options.pipeline is None or options.table_parts is None:
            message = (
                f"{path.parent} holds no survey; to start one, name its pipeline and how many"
                " parts its tables' names have"
            )
            raise SessionError(message)
        return Survey.start(path, options.pipeline, options.table_parts)
    survey = Survey.open(path)
    header = survey.state.header
    mismatched = [
        f"{what} {given} (the survey's is {theirs})"
        for what, given, theirs in (
            ("pipeline", options.pipeline, header.pipeline),
            ("table name parts", options.table_parts, header.table_parts),
        )
        if given is not None and given != theirs
    ]
    if mismatched:
        survey.close()
        message = f"the survey in {path.parent} doesn't match: " + "; ".join(mismatched)
        raise SessionError(message)
    return survey


def json_of(event: Event) -> JsonValue:
    """An event as the log writes it, as JSON data."""
    data: JsonValue = json.loads(event.model_dump_json(exclude_none=True))
    return data
