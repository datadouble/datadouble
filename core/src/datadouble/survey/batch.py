# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A batch: what a person accepts inside a table, schema or database at once.

After a survey of a large database most subjects wait for nothing but a
click: a proposal to accept, or a decision the session or an agent accepted
that no person has looked at. :func:`plan` works out, for a scope, what one
**Accept…** would do:

- **proposals** to accept, whoever proposed them, one per subject and channel;
- **unreviewed** decisions to confirm: accepted by the session or an agent,
  which a confirmation makes a person's without changing the spec, and
  undecided tables and columns a build keeps as they are, which become a
  person's keep;
- what it **skips**, and why: subjects with an open question or a stale
  decision, subjects the caller doesn't decide, proposals a lock holds or
  that would replace a decision, and columns that need a handling chosen.

A scope is a database, schema or table key, or a glob of keys, and holds
every subject it names and everything inside them. Like the schema tree, a
batch sees only what the view shows: the name filter, the statuses shown,
and what changed since the session opened or the last pull. Its
:attr:`Plan.digest` names what it would write, so a write can refuse once
that is no longer what the person previewed. A database, and a glob
that reaches more than one schema, is a **database scope**, which a person
accepts only after typing the database's name (``confirm``).
"""

import fnmatch
import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from datadouble.classify import CLEARED
from datadouble.survey import rights
from datadouble.survey.keys import GLOB, ColumnKey, DataKey, PathKey, SubjectKey, TableKey, parent
from datadouble.survey.model import (
    KEEPS_REAL,
    ActorKind,
    Channel,
    Choice,
    DecisionKind,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    Method,
    Role,
    VerdictFact,
)
from datadouble.survey.state import (
    DecisionRecord,
    QuestionStatus,
    RefusedError,
    Review,
    State,
    shortening,
)

_WITHOUT_ROWS = frozenset({Disposition.EXCLUDE, Disposition.STRUCTURE_ONLY})

_SCHEMAS = 3
"""How many parts a table's name needs before it has a schema: database, schema and table."""


class Level(StrEnum):
    """How much a scope covers, which says whether a person types a name to accept it."""

    DATABASE = "database"
    SCHEMA = "schema"
    TABLE = "table"


class Action(StrEnum):
    """What a batch does to one subject's channel."""

    ACCEPT = "accept"
    """Accept an open proposal."""
    CONFIRM = "confirm"
    """Confirm a decision the session or an agent accepted."""
    KEEP = "keep"
    """Decide what a build does with an undecided table or column: keep it, or its real values."""


class Skip(StrEnum):
    """Why a batch leaves a subject, or one of its channels, alone."""

    QUESTION = "question"
    STALE = "stale"
    NO_GRANT = "no_grant"
    LOCKED = "locked"
    DECIDED = "decided"
    """A proposal that would replace the channel's current decision."""
    COMPETING = "competing"
    """More than one open proposal on one channel."""
    NEEDS_REASON = "needs_reason"
    REFUSED = "refused"
    """A proposal the session would refuse to accept, such as a keep a table pattern overrides."""
    NEEDS_HANDLING = "needs_handling"
    """An undecided column the judge read as personal, or that nobody judged."""


@dataclass(frozen=True, slots=True)
class Item:
    """One thing a batch does: an acceptance, a confirmation or a keep."""

    subject: SubjectKey
    action: Action
    choice: Choice
    decision: int | None
    """The decision it accepts or confirms; None for a keep, which makes a new one."""
    rests_on: tuple[int, ...] = ()
    """For a keep of a column's real values, the verdict it rests on."""

    @property
    def kind(self) -> str:
        """The decision's kind, such as ``handling/hash``, as an agent's grant names kinds."""
        channel = Channel(self.choice.channel)
        match self.choice:
            case HandlingChoice():
                return str(DecisionKind(channel, self.choice.method))
            case DispositionChoice():
                return str(DecisionKind(channel, self.choice.disposition))
            case _:
                return str(DecisionKind(channel))

    @property
    def keeps_real(self) -> bool:
        """Whether the decision copies a column's real values."""
        return isinstance(self.choice, HandlingChoice) and self.choice.method in KEEPS_REAL


@dataclass(frozen=True, slots=True)
class Skipped:
    """A subject, or one channel of it, a batch leaves alone, and why."""

    subject: SubjectKey
    why: Skip
    reason: str


@dataclass(slots=True)
class Plan:
    """What a batch over a scope would do, as of event ``seq``."""

    scope: str
    filter: str | None
    level: Level
    name: str | None
    """The name a person types to accept a database scope; None for any other scope."""
    seq: int
    proposals: list[Item] = field(default_factory=list[Item])
    unreviewed: list[Item] = field(default_factory=list[Item])
    skipped: list[Skipped] = field(default_factory=list[Skipped])

    @property
    def digest(self) -> str:
        """What the batch would write, in short: one subject, action and decision after another.

        A write compares it with the preview's, so it never writes what the
        person didn't see, even when nothing it writes changed version.
        """
        named = [
            [side, str(item.subject), item.action, item.kind, item.decision]
            for side, items in (("proposals", self.proposals), ("unreviewed", self.unreviewed))
            for item in items
        ]
        return hashlib.sha256(json.dumps(named).encode()).hexdigest()[:16]


type Check = Callable[[SubjectKey, Choice], None]
"""The session's own check of a choice on a subject, which raises :class:`RefusedError`."""


@dataclass(frozen=True, slots=True)
class Asked:
    """What a batch is asked to cover, and by whom."""

    scope: str
    filter: str | None
    caller: rights.Acting
    reasoning: str | None
    case_sensitive: bool
    rewritten: frozenset[ColumnKey]
    """The columns a hook declares it rewrites, which so need no handling."""
    check: Check
    show: frozenset[str] | None = None
    """The statuses the view shows, as the schema tree names them; None shows every one."""
    since: int | None = None
    """Only subjects that changed after this event, when the view asks for that."""


def _namespaces(table: TableKey) -> Iterator[TableKey]:
    """The namespaces a table sits in, innermost first: its schema, then its database."""
    for size in range(len(table.parts) - 1, 0, -1):
        yield TableKey(table.parts[:size])


def _table_of(key: DataKey) -> TableKey:
    match key:
        case ColumnKey():
            return key.table
        case PathKey():
            return key.column.table
        case _:
            return key


def _chain(key: SubjectKey) -> Iterator[SubjectKey]:
    """``key``, what it sits in, and the namespaces of its table, innermost first."""
    current: SubjectKey | None = key
    while current is not None:
        yield current
        if isinstance(current, TableKey):
            yield from _namespaces(current)
        current = parent(current)


def inside(key: SubjectKey, scope: str) -> bool:
    """Whether a scope holds ``key``: it names the key or something the key sits in."""
    glob = bool(GLOB.intersection(scope))
    return any(
        str(each) == scope or (glob and fnmatch.fnmatchcase(str(each), scope))
        for each in _chain(key)
    )


def _cuts(text: str) -> list[int]:
    return [0, *(index + 1 for index, character in enumerate(text) if character in ".:")]


def name_matches(wanted: str, key: str) -> bool:
    """Whether the web view's name filter matches a key, as the schema tree matches it.

    A filter without ``*`` or ``?`` matches any key that holds it; one with
    them must match a whole key, or the end of one from a part boundary.
    Case doesn't matter.
    """
    text = wanted.strip().lower()
    if not text:
        return True
    folded = key.lower()
    if "*" not in text and "?" not in text:
        return text in folded
    pattern = text.replace("[", "[[]")
    return any(fnmatch.fnmatchcase(folded[start:], pattern) for start in _cuts(folded))


def _subjects(state: State) -> list[DataKey]:
    """Every table, column and JSON path the schema tree shows, with tables only columns name."""
    found: set[DataKey] = set()
    for record in state.walk():
        key: SubjectKey | None = record.key
        while isinstance(key, TableKey | ColumnKey | PathKey):
            found.add(key)
            key = parent(key)
    return sorted(found, key=str)


def _level(state: State, scope: str, tables: set[TableKey]) -> tuple[Level, str | None]:
    """How much a scope covers, and the name a database scope needs typed."""
    parts = state.header.table_parts
    exact = next(
        (
            len(each.parts)
            for table in tables
            for each in (table, *_namespaces(table))
            if str(each) == scope
        ),
        None,
    )
    schemas = {table.parts[:-1] for table in tables}
    glob = exact is None and bool(GLOB.intersection(scope))
    # Without schemas, a glob over more than one table is as wide as its database.
    wide = (
        (exact == 1 and parts > 1)
        or len(schemas) > 1
        or (glob and parts < _SCHEMAS and len(tables) > 1)
    )
    if not wide:
        level = Level.TABLE if exact == parts or not (glob or exact) else Level.SCHEMA
        return level, None
    if parts == 1:
        return Level.DATABASE, str(state.header.pipeline)
    databases = sorted({str(TableKey(table.parts[:1])) for table in tables})
    if len(databases) > 1:
        message = (
            f"{scope} reaches more than one database ({', '.join(databases)}); a batch accepts"
            " within one database, so narrow it"
        )
        raise RefusedError(message)
    return Level.DATABASE, databases[0]


def plan(state: State, asked: Asked) -> Plan:
    """What a batch over ``asked.scope`` would do now, and what it would skip."""
    subjects = [key for key in _subjects(state) if inside(key, asked.scope)]
    tables = {_table_of(key) for key in subjects}
    level, name = _level(state, asked.scope, tables)
    found = Plan(asked.scope, asked.filter, level, name, state.seq)
    paths = {key.column for key in subjects if isinstance(key, PathKey)}
    for key in subjects:
        if (asked.filter is None or name_matches(asked.filter, str(key))) and _changed(
            state, asked, key
        ):
            _plan_subject(state, asked, key, paths, found)
    return found


def _changed(state: State, asked: Asked, key: SubjectKey) -> bool:
    """Whether the subject changed when the view asks, as the schema tree's filter reads it."""
    if asked.since is None:
        return True
    record = state.subject(key)
    return record is not None and record.version > asked.since


def _status(*, question: bool, stale: bool, proposed: bool, unreviewed: bool) -> str | None:
    """The subject's status in the schema tree, among those a batch acts on; None for others."""
    for status, applies in (
        ("question", question),
        ("stale", stale),
        ("proposed", proposed),
        ("unreviewed", unreviewed),
    ):
        if applies:
            return status
    return None


def _open(state: State, key: SubjectKey) -> tuple[list[DecisionRecord], bool, bool]:
    """A subject's live decisions, and whether it has an open question or a stale decision."""
    record = state.subject(key)
    if record is None:
        return [], False, False
    live = [
        decision
        for seq in record.decisions
        if (decision := state.decisions[seq]).status
        in {DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED}
    ]
    question = any(state.questions[seq].status is QuestionStatus.OPEN for seq in record.questions)
    return live, question, any(decision.stale for decision in live)


def _plan_subject(
    state: State, asked: Asked, key: DataKey, paths: set[ColumnKey], found: Plan
) -> None:
    live, question, stale = _open(state, key)
    proposed: dict[Channel, list[DecisionRecord]] = {}
    for decision in live:
        if decision.status is DecisionStatus.PROPOSED:
            proposed.setdefault(decision.channel, []).append(decision)
    # A decision a proposal would change waits for that proposal, not a confirmation.
    unreviewed = [
        decision
        for decision in live
        if decision.review is Review.UNREVIEWED and decision.channel not in proposed
    ]
    kept = _kept(state, asked, key, paths, proposed)
    waits = _status(
        question=question,
        stale=stale,
        proposed=bool(proposed),
        unreviewed=bool(unreviewed) or kept is not None,
    )
    # What waits inside an excluded table reads as excluded, as the schema tree shows it.
    status = "excluded" if _excluded(state, asked, _table_of(key)) else waits
    if waits is None or (asked.show is not None and status not in asked.show):
        return
    skip = _skip(state, asked, key, question=question, stale=stale)
    if skip is not None:
        found.skipped.append(skip)
        return
    for decisions in proposed.values():
        _plan_proposal(state, asked, key, decisions, found)
    _plan_confirmations(state, key, unreviewed, found)
    if isinstance(kept, Skipped):
        found.skipped.append(kept)
    elif kept is not None:
        _plan_keep(state, asked, kept, found)


def _plan_confirmations(
    state: State, key: DataKey, unreviewed: list[DecisionRecord], found: Plan
) -> None:
    for decision in unreviewed:
        refused = _unprotected(state, key, decision.choice)
        if refused is not None:
            found.skipped.append(refused)
        else:
            found.unreviewed.append(Item(key, Action.CONFIRM, decision.choice, decision.id))


def _skip(
    state: State, asked: Asked, key: SubjectKey, *, question: bool, stale: bool
) -> Skipped | None:
    """Why a batch leaves a whole subject alone, or None when it looks at it."""
    if question:
        return Skipped(key, Skip.QUESTION, "it has an open question; answer it first")
    if stale:
        return Skipped(
            key, Skip.STALE, "a decision on it rests on something that changed; look at it again"
        )
    # An agent only previews a batch, for a person who decides; a person needs to decide here.
    caller = asked.caller
    if caller.actor.kind is ActorKind.HUMAN and not rights.role_at(state, caller, key).covers(
        Role.DECIDER
    ):
        return Skipped(key, Skip.NO_GRANT, f"{caller.actor.id} doesn't decide here")
    return None


def _plan_proposal(
    state: State, asked: Asked, key: SubjectKey, decisions: list[DecisionRecord], found: Plan
) -> None:
    channel = decisions[0].channel
    if len(decisions) > 1:
        reason = f"{len(decisions)} proposals compete for its {channel}; pick one on its own"
        found.skipped.append(Skipped(key, Skip.COMPETING, reason))
        return
    (decision,) = decisions
    current = state.decision(key, channel)
    if current is not None:
        reason = f"the proposal would replace its accepted {channel} decision; decide it on its own"
        found.skipped.append(Skipped(key, Skip.DECIDED, reason))
        return
    refused = (
        _unprotected(state, key, decision.choice)
        or _refused(state, asked, key, decision.choice)
        or _nested(found, key, decision.choice)
    )
    if refused is not None:
        found.skipped.append(refused)
        return
    found.proposals.append(Item(key, Action.ACCEPT, decision.choice, decision.id))


def _unprotected(state: State, key: SubjectKey, choice: Choice) -> Skipped | None:
    """Why a batch leaves a ``shorten`` alone, unless the judge cleared its column.

    Shortened text is real text. A person who accepts everything at once saw no
    warning about this one column, so it waits as an undecided column would. A
    JSON path inside it that may need a rule goes first: a column takes a cut
    or rules for its paths, never both.
    """
    if not shortening(choice):
        return None
    inside = _path_to_protect(state, key)
    if inside is not None:
        path, needs = inside
        reason = f"shortening it would leave no room for a rule at {path}, and {needs}"
        return Skipped(key, Skip.NEEDS_HANDLING, f"{reason}; decide it on its own")
    judged = _judged(state, key)
    if judged is not None and judged[0] in CLEARED:
        return None
    why = (
        "nobody has judged it"
        if judged is None
        else f"the judge read it as {judged[0].replace('_', ' ')}"
    )
    reason = f"shortening it keeps real text, and {why}; decide it on its own"
    return Skipped(key, Skip.NEEDS_HANDLING, reason)


def _path_to_protect(state: State, column: SubjectKey) -> tuple[str, str] | None:
    """A JSON path inside ``column`` that has a rule or may need one, and why."""
    paths = [key for key in state.subjects if isinstance(key, PathKey) and key.column == column]
    for key in sorted(paths, key=str):
        live, _, _ = _open(state, key)
        if any(_ruled(decision.choice) for decision in live):
            return key.path, "it has one, or a suggestion of one"
        judged = _judged(state, key)
        # A person who keeps the path's real values has answered what the judge asked.
        kept = state.decision(key, Channel.HANDLING)
        if judged is not None and judged[0] not in CLEARED and not (kept and kept.reviewed):
            return key.path, f"the judge read it as {judged[0].replace('_', ' ')}"
    return None


def _ruled(choice: Choice) -> bool:
    return isinstance(choice, HandlingChoice) and choice.rule is not None


def _inside(one: SubjectKey, other: SubjectKey) -> bool:
    """Whether either key is a JSON path inside the other, a column."""
    return (isinstance(one, PathKey) and one.column == other) or (
        isinstance(other, PathKey) and other.column == one
    )


def _nested(found: Plan, key: SubjectKey, choice: Choice) -> Skipped | None:
    """Why a rule can't join the batch: a rule for its column, or one of its paths, is in it.

    The session checks each item against the decisions already made; this
    checks it against the batch's own, since a spec gives a column a rule or
    rules for its paths, never both.
    """
    if not _ruled(choice):
        return None
    for item in found.proposals:
        if _ruled(item.choice) and _inside(key, item.subject):
            reason = (
                f"the batch also gives {item.subject} a rule, and a column takes a rule for"
                " all of it or rules for its paths, never both; decide it on its own"
            )
            return Skipped(key, Skip.REFUSED, reason)
    return None


def _refused(state: State, asked: Asked, key: SubjectKey, choice: Choice) -> Skipped | None:
    """Why the session would refuse a person's decision of ``choice`` on ``key``, if it would."""
    channel = Channel(choice.channel)
    lock = rights.holding(state, asked.caller, key, channel)
    if lock is not None:
        reason = f"{lock.named} holds its {channel} as it is"
        return Skipped(key, Skip.LOCKED, reason)
    public = isinstance(choice, HandlingChoice) and choice.method is Method.PUBLIC_DATA
    if public and not (asked.reasoning or "").strip():
        reason = "accepting public_data needs a reason that says why its values are public"
        return Skipped(key, Skip.NEEDS_REASON, reason)
    try:
        asked.check(key, choice)
    except RefusedError as error:
        return Skipped(key, Skip.REFUSED, str(error))
    return None


def _plan_keep(state: State, asked: Asked, kept: Item, found: Plan) -> None:
    refused = _refused(state, asked, kept.subject, kept.choice)
    if refused is not None:
        found.skipped.append(refused)
        return
    found.unreviewed.append(kept)


def _kept(
    state: State,
    asked: Asked,
    key: DataKey,
    paths: set[ColumnKey],
    proposed: Mapping[Channel, list[DecisionRecord]],
) -> Item | Skipped | None:
    """What a build does with an undecided subject, as a keep a person can confirm.

    A table with no disposition is kept. A column or JSON path of a kept table
    with no handling keeps its real values, which a person confirms in one step
    only when the judge found nothing personal in it, and the keep rests on
    that verdict; otherwise it is skipped, since it needs a handling chosen.
    None when the subject is decided, a proposal waits on it, or nothing needs
    deciding.
    """
    if isinstance(key, TableKey):
        if (
            Channel.DISPOSITION in proposed
            or state.decision(key, Channel.DISPOSITION) is not None
            or state.covering(key, case_sensitive=asked.case_sensitive) is not None
        ):
            return None
        return Item(key, Action.KEEP, DispositionChoice(disposition=Disposition.KEEP), None)
    if not _needs_handling(state, asked, key, paths) or Channel.HANDLING in proposed:
        return None
    judged = _judged(state, key)
    if judged is not None and judged[0] in CLEARED:
        return Item(key, Action.KEEP, HandlingChoice(method=Method.KEEP_REAL), None, (judged[1],))
    reason = (
        "nobody has judged it; choose a handling"
        if judged is None
        else f"the judge read it as {judged[0].replace('_', ' ')}; choose a handling"
    )
    return Skipped(key, Skip.NEEDS_HANDLING, reason)


def _needs_handling(
    state: State, asked: Asked, key: ColumnKey | PathKey, paths: set[ColumnKey]
) -> bool:
    """Whether a column or JSON path waits for a handling of its own."""
    column = key.column if isinstance(key, PathKey) else key
    if _disposition(state, asked, column.table) in _WITHOUT_ROWS or column in asked.rewritten:
        return False
    if state.decision(key, Channel.HANDLING) is not None:
        return False
    if isinstance(key, PathKey):
        whole = state.decision(column, Channel.HANDLING)
        # Shortening a column says nothing about the personal data at its paths.
        return whole is None or (
            isinstance(whole.choice, HandlingChoice) and whole.choice.method is Method.SHORTEN
        )
    return column not in paths


def _excluded(state: State, asked: Asked, table: TableKey) -> bool:
    """Whether a build leaves the table out: its own decision or a table pattern excludes it.

    The schema tree shows such a table, and everything in it, as excluded,
    whatever waits there, so a view that hides excluded tables leaves them
    out of its batch too.
    """
    record = state.decision(table, Channel.DISPOSITION)
    own = record is not None and record.choice == DispositionChoice(disposition=Disposition.EXCLUDE)
    covered = state.covering(table, case_sensitive=asked.case_sensitive)
    return own or (covered is not None and covered.disposition is Disposition.EXCLUDE)


def _disposition(state: State, asked: Asked, table: TableKey) -> Disposition | None:
    record = state.decision(table, Channel.DISPOSITION)
    if record is not None and isinstance(record.choice, DispositionChoice):
        return record.choice.disposition
    covered = state.covering(table, case_sensitive=asked.case_sensitive)
    return None if covered is None else covered.disposition


def _judged(state: State, key: SubjectKey) -> tuple[str, int] | None:
    """The kind the subject's newest verdict that still holds gives it, and that verdict."""
    record = state.subject(key)
    kinds = [
        (str(fact.fact.kind), seq)
        for seq in sorted(() if record is None else record.facts)
        if (fact := state.facts[seq]).contradicted is None and isinstance(fact.fact, VerdictFact)
    ]
    return kinds[-1] if kinds else None
