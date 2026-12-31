# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The survey's events: who did what to which subject, and why.

Every line of ``events.jsonl`` after the header is one event. An event has an
envelope every type shares (its sequence number, time, actor, subject,
reasoning, evidence and the hash of the line before it) and a payload of its
own. Facts, decisions and questions are named by the sequence number of the
event that created them, so ``rests_on: [12, 40]`` points at fact 12 and
decision 40 without saying which is which.

No field in this module holds a value read from the source. Facts hold
counts, classes, verdicts and code uses; the only free text is what an actor
wrote (reasoning, questions, answers, conditions and expressions, which
drivers write without seeing values) and examples a judge model wrote to be
synthetic. ``tests/test_survey_keys.py`` lists every text field and fails
when one is added, so a new one gets a reviewer's look.
"""

import datetime as dt
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    PlainValidator,
    ValidationInfo,
    field_validator,
    model_validator,
)

from datadouble.catalog import ColumnKind, Limit
from datadouble.classify import REASON_LENGTH, Judged, Kind
from datadouble.locales import Detector
from datadouble.names import ColumnName, FileDigest, SpecName, check_name
from datadouble.spec import (
    ExpressionRule,
    FakerRule,
    FixedRule,
    FormatPreservingRule,
    HashRule,
    NullRule,
    OnMissing,
    ScrubRule,
    ShortenRule,
)
from datadouble.survey.keys import (
    CodeKey,
    ColumnKey,
    PathKey,
    PatternKey,
    PolicyKey,
    SizeKey,
    SourceKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
    column_key,
    parse_key,
    table_key,
)
from datadouble.survey.profiling import Signal, ValueClass
from datadouble.survey.roots import CoreRole, Seeding

FORMAT_VERSION: Literal[1] = 1
"""The format this release writes, and the only one it reads."""

_SUBJECT_TYPES = (
    SourceKey,
    TableKey,
    ColumnKey,
    PathKey,
    SizeKey,
    CodeKey,
    PatternKey,
    PolicyKey,
)


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


@dataclass(frozen=True, slots=True)
class KeyContext:
    """What reading a subject key needs: how many parts a table's name has.

    Pass it as the validation context when reading events from JSON, as in
    ``EVENT.validate_json(line, context=KeyContext(2))``.
    """

    table_parts: int


def _table_parts(info: ValidationInfo) -> int:
    context: object = info.context
    if isinstance(context, KeyContext):
        return context.table_parts
    message = "a subject key is read with a KeyContext as the validation context"
    raise SubjectKeyError(message)


def _subject(value: object, info: ValidationInfo) -> SubjectKey:
    if isinstance(value, _SUBJECT_TYPES):
        return value
    if isinstance(value, str):
        return parse_key(value, _table_parts(info))
    message = f"a subject key is a string, not {type(value).__name__}"
    raise SubjectKeyError(message)


def _column(value: object) -> ColumnKey:
    if isinstance(value, ColumnKey):
        return value
    if isinstance(value, str):
        return column_key(value)
    message = f"a column key is a string, not {type(value).__name__}"
    raise SubjectKeyError(message)


def _table(value: object) -> TableKey:
    if isinstance(value, TableKey):
        return value
    if isinstance(value, str):
        return table_key(value)
    message = f"a table key is a string, not {type(value).__name__}"
    raise SubjectKeyError(message)


def _code(value: object) -> CodeKey:
    if isinstance(value, CodeKey):
        return value
    if isinstance(value, str):
        key = parse_key(value, 1)
        if isinstance(key, CodeKey):
            return key
    message = f"{value!r} is not a code key such as code/web-app@4f2a1c"
    raise SubjectKeyError(message)


def _size_name(value: str) -> str:
    return check_name("size", value)


Subject = Annotated[SubjectKey, PlainValidator(_subject), PlainSerializer(str, return_type=str)]
"""Any subject key, written as a string."""

ColumnRef = Annotated[ColumnKey, PlainValidator(_column), PlainSerializer(str, return_type=str)]
"""A column key, written as a string."""

TableRef = Annotated[TableKey, PlainValidator(_table), PlainSerializer(str, return_type=str)]
"""A table key, written as a string."""

CodeRef = Annotated[CodeKey, PlainValidator(_code), PlainSerializer(str, return_type=str)]
"""A code base key, written as a string."""

SizeName = Annotated[str, AfterValidator(_size_name)]
"""The name of a size, such as ``qa``: lowercase letters, digits, ``-`` and ``_``."""

Seq = Annotated[int, Field(ge=1)]
"""A sequence number: an event's, and so the fact, decision or question it created."""

Digest = Annotated[FileDigest, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
"""``sha256:`` and the hex digest of a line's bytes."""

Reasoning = Annotated[str, Field(min_length=1, max_length=8000)]
"""Why an actor did something, in its own words."""

Reason = Annotated[str, Field(min_length=1, max_length=REASON_LENGTH)]
"""A judge's one sentence on why it gave a verdict."""

Text = Annotated[str, Field(min_length=1, max_length=8000)]
"""A question or an answer, in an actor's own words."""

Condition = Annotated[str, Field(min_length=1, max_length=4000)]
"""A condition in the engine's own query language, written by an actor."""

TablePattern = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^\S+$")]

"""A table name or a glob, as a spec's seeds name tables."""

FollowEdge = Annotated[str, Field(min_length=1, max_length=1000, pattern=r"^[^\r\n]+$")]
"""A child edge as ``subset.follow.down`` writes it: ``parent -> child.column``."""

ReferenceEdge = Annotated[str, Field(min_length=1, max_length=1000, pattern=r"^[^\r\n]+$")]
"""A reference as ``subset.edges`` writes it: ``child.column -> parent``."""

ModelName = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:/@+-]{1,200}$")]
"""A model's name, as the machine's model list gives it."""

ActorId = Annotated[
    str, Field(pattern=r"^[a-z0-9][a-z0-9._@+-]{0,99}(/[a-z0-9][a-z0-9._@+-]{0,99})?$")
]
"""Who acted: a person's login or address, an agent's name, or ``session/<name>``."""

CodePath = Annotated[str, Field(min_length=1, max_length=1000, pattern=r"^[^\r\n]+$")]
"""A file's path inside a code base."""

DeclaredType = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")]
"""A column's type as the engine's catalog spells it, such as ``varchar(255)``."""

Synthetic = Annotated[str, Field(min_length=1, max_length=2000)]
"""An example a judge model wrote to look like a column's values, free of personal data."""

CharsetName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
"""A character set's name as the engine's catalog gives it, such as ``latin1``."""

Location = Annotated[str, Field(min_length=1, max_length=1000, pattern=r"^[^\r\n]+$")]
"""Where a code base lives, such as its repository's URL."""

SpecFile = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^/\\\r\n]+$")]
"""A spec file's name, without its directory, such as ``crm-qa.yml``."""

HookStatement = Annotated[str, Field(min_length=1, max_length=8000)]
"""One statement of an ``after_transform`` hook, as the spec writes it."""

GitRef = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._/@^~+-]+$")]
"""A branch, tag or commit, such as ``main``, ``v2.1`` or ``4f2a1c``."""

CodePattern = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^!?[^\s!][^\r\n]*$")]
"""A directory or glob in a code base to scan, such as ``app/``, or one to skip, ``!spec/``."""

EnvName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]
"""The name of an environment variable, such as ``WEB_APP_TOKEN``."""

Revision = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
"""A code base's revision, as its key writes it."""

KeyGlob = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f\x7f]+$")]
"""A glob over subject keys, such as ``crm.*.email``, as a policy's selector writes it."""

NameGlob = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")]
"""A glob over column names, such as ``*_email``, as a policy's selector writes it."""

POLICY_PREFIX = "policy/"
"""How a policy's actor id starts: ``policy/`` and the policy's name."""


# Actors


class ActorKind(StrEnum):
    """What kind of actor wrote an event.

    - ``human``: a person, who may accept and reject decisions and close sessions.
    - ``agent``: a program, usually a language model, acting for a person (its sponsor).
    - ``session``: the session process itself, named ``session/<name>``.
    - ``unknown``: someone the survey can't name, such as whoever edited a
      spec by hand. Drift proposes its differences as this actor.
    - ``policy``: a policy a person accepted, named ``policy/<name>``, deciding
      the subjects it matches. The session writes its events.
    """

    HUMAN = "human"
    AGENT = "agent"
    SESSION = "session"
    UNKNOWN = "unknown"
    POLICY = "policy"


class Actor(_Model):
    """Who wrote an event."""

    id: ActorId
    kind: ActorKind
    model: ModelName | None = None
    """The model an agent runs on, or that a session's judge used."""
    sponsor: ActorId | None = None
    """The person an agent acts for, who answers for what it does."""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        session = self.id.startswith("session/")
        if session != (self.kind is ActorKind.SESSION):
            message = "an actor's id starts with session/ exactly when its kind is session"
            raise ValueError(message)
        if self.id.startswith(POLICY_PREFIX) != (self.kind is ActorKind.POLICY):
            message = "an actor's id starts with policy/ exactly when its kind is policy"
            raise ValueError(message)
        if self.kind in {ActorKind.HUMAN, ActorKind.UNKNOWN, ActorKind.POLICY} and (
            self.model or self.sponsor
        ):
            message = f"a {self.kind} actor has no model and no sponsor"
            raise ValueError(message)
        if self.kind is ActorKind.AGENT and not (self.model and self.sponsor):
            message = "an agent names its model and its sponsor, the person it acts for"
            raise ValueError(message)
        return self


class Role(StrEnum):
    """What a person may do in a survey, from least to most.

    - ``contributor``: read, propose and amend, ask and answer, run inquiries
      and add code.
    - ``decider``: also accept, reject and supersede decisions, answer
      questions addressed to deciders, and place locks.
    - ``owner``: everything, including changing a locked decision, granting
      roles and agents' rights, closing the session and issuing tokens.

    A role holds in the whole survey, or within some subjects only
    (:class:`RoleGranted`).
    """

    CONTRIBUTOR = "contributor"
    DECIDER = "decider"
    OWNER = "owner"

    def covers(self, needed: "Role") -> bool:
        """Whether this role may do what ``needed`` may."""
        order = list(Role)
        return order.index(self) >= order.index(needed)


Scope = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^\S+$")]
"""Subjects a grant holds within: a subject key, or a glob of keys such as ``crm.leads.*``.
It covers each subject it matches and everything inside one."""

PolicyRef = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._/-]{0,199}$")]
"""A policy's id, as a lock names it."""


# Evidence


class EventEvidence(_Model):
    """Another event in this survey, such as the fact a decision cites."""

    event: Seq


class CodeEvidence(_Model):
    """A place in a repository at a commit, which whoever cites it read.

    The survey needn't have recorded the repository, and can't check the place.
    """

    code: CodeRef
    path: CodePath
    line: Annotated[int, Field(ge=1)] | None = None


class ScanEvidence(_Model):
    """A PII scan finding: what the scan's detector matched, and how often, never the value.

    The kind is one of the survey's signals, or any other of the scan's detectors,
    such as ``personal-name``.
    """

    scan: Annotated[Signal | Detector, Field(union_mode="left_to_right")]
    found: Annotated[int, Field(ge=1)] | None = None
    """How many values the detector matched; none when it isn't known, as
    when drift reads an allowed finding from a spec."""


class HookEvidence(_Model):
    """A statement of an ``after_transform`` hook that a handling decision replaces.

    While the decision is accepted, rendering takes the statement out of its
    hook, and the hook out of the spec when no statement is left.
    """

    hook: HookStatement


type Evidence = Annotated[
    EventEvidence | CodeEvidence | ScanEvidence | HookEvidence, Field(union_mode="left_to_right")
]


# Facts


class CodeUse(StrEnum):
    """How code uses a table, column or JSON path."""

    READ = "read"
    WRITE = "write"
    FILTER = "filter"
    JOIN = "join"


Count = Annotated[int, Field(ge=0)]
Share = Annotated[float, Field(ge=0, le=1)]


class CountFact(_Model):
    """How many rows match a condition, or every row without one."""

    fact: Literal["count"] = "count"
    rows: Count
    condition: Condition | None = None
    estimated: bool = False
    """Whether ``rows`` comes from the engine's statistics rather than a count."""


class VolumeFact(_Model):
    """A table's size on the source."""

    fact: Literal["volume"] = "volume"
    rows: Count | None = None
    bytes: Count | None = None
    written: dt.datetime | None = None
    """The engine's last-write time, where it keeps one."""


class StructureFact(_Model):
    """A column's type, as the catalog gives it."""

    fact: Literal["structure"] = "structure"
    kind: ColumnKind
    type: DeclaredType
    nullable: bool


class ShapeFact(_Model):
    """What a column or JSON path holds, as counts of classes and lengths."""

    fact: Literal["shape"] = "shape"
    sampled: Count
    """Values read, nulls included."""
    nulls: Count
    classes: dict[ValueClass, Count] = Field(default_factory=dict[ValueClass, Count])
    signals: dict[Signal, Count] = Field(default_factory=dict[Signal, Count])
    """Values the PII scan's detectors matched."""
    shortest: Count | None = None
    """The shortest non-null value's length in characters."""
    longest: Count | None = None
    prose: Count = 0
    """Values that read as free text."""
    blank: Count = 0
    """Values that aren't null and are empty or only spaces; 0 in a survey from before 0.5."""
    topped_up: Count = 0
    """Non-empty values a second sample of the column found, counted nowhere else here."""


class DistinctFact(_Model):
    """How many distinct values there are, and how skewed, never which."""

    fact: Literal["distinct"] = "distinct"
    sampled: Count
    distinct: Count
    frequencies: tuple[Count, ...] = ()
    """How often the most common values occur, most common first."""


class VerdictFact(_Model):
    """A judge model's verdict on a column or JSON path."""

    fact: Literal["verdict"] = "verdict"
    kind: Judged
    confidence: Share
    agreed: Count
    """Calls that gave this kind."""
    calls: Count
    model: ModelName
    reason: Reason | None = None
    """Why, in one sentence of the judge's own words. The session drops a reason that
    contains a value the judge read, so it may be left out."""
    usage: bool = False
    """Whether the judge also weighed an asker's note on how the application uses it."""


class LabelFact(_Model):
    """What a span model found in a column or JSON path, as counts and scores."""

    fact: Literal["label"] = "label"
    kind: Kind
    checked: Count
    hits: Count
    max_score: Share
    mean_score: Share
    model: ModelName


class ExampleFact(_Model):
    """A synthetic example a judge model wrote to explain a verdict."""

    fact: Literal["example"] = "example"
    kind: Judged
    example: Synthetic
    model: ModelName
    checked: Count = 0
    """Values sampled from the subject that the example was compared with, and passed."""
    rejected: Count = 0
    """Examples the judge wrote before this one that were too close to a sampled value."""


class ReferenceFact(_Model):
    """How well the subject column's values match another column's, on a sample."""

    fact: Literal["reference"] = "reference"
    parent: ColumnRef
    checked: Count
    matched: Count
    declared: bool = False
    """Whether the schema declares the reference."""
    composite: bool = False
    """Whether the declared reference has several columns, of which the subject is the first.

    A copy takes the parents of the rows it copies through such a reference,
    but can't follow it down from a parent to its children.
    """


class Tie(StrEnum):
    """What a child row is to the parent row its column refers to.

    A copy follows a reference down only to rows that are part of the parent.
    """

    PART = "part"
    """Part of it: an order's items."""
    RECORD = "record"
    """A record about it: an audit row, a log line, an old version."""
    MENTION = "mention"
    """It belongs to something else, and names the parent: who last edited it."""
    NONE = "none"
    """The column doesn't refer to the parent, whatever its values match."""


class TieFact(_Model):
    """What the subject column's rows are to the rows it refers to, from names or a judge."""

    fact: Literal["tie"] = "tie"
    parent: ColumnRef
    tie: Tie
    model: ModelName | None = None
    """The judge model that said so; None when the names alone did."""
    reason: Reason | None = None
    """Why, in the judge's words. It saw names, types and counts, never a value."""


class TimeFact(_Model):
    """The column that best says when a table's rows were written, and why it was chosen.

    Profiling chooses a date or time column whose name doesn't suggest
    personal data, such as ``dob``: one that leads an index first, then one
    whose name says when a row was written, such as ``created_at``.
    """

    fact: Literal["time"] = "time"
    column: ColumnName
    indexed: bool = False
    """Whether the column leads an index, so a window's rows are counted, not estimated."""
    named: bool = False
    """Whether its name says when a row was written or changed."""
    newest: dt.datetime | None = None
    """The newest value, to the day."""


class Down(_Model):
    """A child edge a copy follows down: from a parent table to a child table's column."""

    parent: TableRef
    child: ColumnRef


class CoreFact(_Model):
    """Where a table ranks as a core table, which the rest of the database descends from."""

    fact: Literal["core"] = "core"
    role: CoreRole
    rank: Annotated[int, Field(ge=1)] | None = None
    """1 for the best candidate; none for a lookup."""
    tables: Count = 0
    """Tables that descend from it through child edges."""
    rows: Count = 0
    """Rows of the table and of every table that descends from it; a lookup's own rows."""
    share: Share = 0
    """``rows`` as a share of every kept table's rows."""
    referenced_by: Count = 0
    """Tables that reference a lookup."""
    down: tuple[Down, ...] = ()
    """The child edges a size seeded from the table follows down."""
    busiest: ColumnRef | None = None
    """The column of its largest time-stamped child that references it."""
    attached: tuple[TableRef, ...] = ()
    """Tables outside its tree that refer into it through references a copy doesn't follow down:
    ones it can't, and ones whose rows are only records about the tree or mentions of it."""
    mentions: Annotated[tuple[Down, ...], Field(exclude_if=lambda value: not value)] = ()
    """References from tables the copy keeps that only mention a row of the tree. A size clears
    one whose parent it doesn't copy, so a mention brings no more of the tree back."""


class SeedFact(_Model):
    """Roughly how big a copy seeded from a core table is, for one way and one time window."""

    fact: Literal["seed"] = "seed"
    seeding: Seeding
    table: TableRef
    """The seeded table: the core table, or its busiest child."""
    column: ColumnName
    """The seeded table's time column."""
    days: Annotated[int, Field(ge=1)]
    condition: Condition
    """The seed's condition, as the spec writes it."""
    selected: Count
    """The core table's rows the seed selects."""
    rows: Count
    bytes: Count
    estimated: bool = False
    """Whether ``selected`` was estimated rather than counted."""


class LongColumn(_Model):
    """A column of long text in a table that looks like a log."""

    column: ColumnName
    characters: Count
    """The average length of the sampled values, rounded to two digits: no one row's length."""
    saving: Count = 0
    """Roughly the bytes a copy saves when it keeps only the first characters."""
    documents: bool = False
    """Whether it holds JSON documents, which can't be cut short and stay JSON."""


class LogFact(_Model):
    """Why a table looks like a log whose long text fills it, and what shortening saves.

    Every field is a name from the catalog, a count or an estimate from the
    sampled lengths, never a value. No sign is enough by itself: long text
    fills the table, and at least two of the others hold.
    """

    fact: Literal["log"] = "log"
    rows: Count
    bytes: Count
    """The table's size: the engine's figure, or an estimate from the sample."""
    sampled: Count
    share: Share
    """The long columns' share of the table's bytes."""
    kept: Annotated[int, Field(ge=1)]
    """The characters each shortened value would keep."""
    columns: tuple[LongColumn, ...]
    named: bool = False
    """Whether its name says it is a log, such as ``request_log`` or ``page_versions``."""
    time: ColumnName | None = None
    """Its time column, when that leads an index."""
    referenced_by: tuple[TableRef, ...] = ()
    """Other tables that refer to it."""
    judged: bool | None = None
    """Whether the judge read it as a log; None when no judge said."""


class CodeUseFact(_Model):
    """A place where code uses the subject."""

    fact: Literal["code_use"] = "code_use"
    code: CodeRef
    path: CodePath
    line: Annotated[int, Field(ge=1)] | None = None
    use: CodeUse


class RuleError(StrEnum):
    """Why a rule failed on a value when it was tried, a fixed list so no message carries one.

    - ``holds_object``, ``holds_array``: a JSON path found an object or an
      array where its rule replaces a single value.
    - ``duplicate_member``: a JSON document names the same member twice.
    - ``no_fakes``: the locale pack has no fakes of the rule's kind.
    - ``no_model``: a ``scrub`` rule needs a span model that isn't there or failed.
    - ``not_unique``: a ``unique`` rule gave two values the same replacement.
    - ``engine``: the engine refused the expression or the condition, or ran
      past the time limit.
    - ``other``: any other failure.
    """

    HOLDS_OBJECT = "holds_object"
    HOLDS_ARRAY = "holds_array"
    DUPLICATE_MEMBER = "duplicate_member"
    NO_FAKES = "no_fakes"
    NO_MODEL = "no_model"
    NOT_UNIQUE = "not_unique"
    ENGINE = "engine"
    OTHER = "other"


type TriedRule = Annotated[
    FakerRule
    | HashRule
    | NullRule
    | FormatPreservingRule
    | FixedRule
    | ExpressionRule
    | ScrubRule
    | ShortenRule,
    Field(union_mode="left_to_right"),
]
"""A rule as a handling decision gives it."""


class RuleTrialFact(_Model):
    """What a rule did to sampled values when it was tried, without a build.

    Every field is a count, a fixed kind or the rule itself: never a value,
    before or after the rule.
    """

    fact: Literal["rule_trial"] = "rule_trial"
    rule: TriedRule
    where: Condition | None = None
    """The rule was tried only on rows that match this condition."""
    tried: Count
    """Values the rule ran on, nulls included."""
    changed: Count
    """Values the rule changed."""
    errors: dict[RuleError, Count] = Field(default_factory=dict[RuleError, Count])
    """Values the rule failed on, by why; ``engine`` counts the query that failed."""
    left: dict[Detector, Count] = Field(default_factory=dict[Detector, Count])
    """What the PII scan still finds in the rule's output, by detector."""
    limit: Limit | None = None
    """The most the column holds, as its engine counts it; none when it has no limit."""
    too_long: Count = 0
    """Outputs longer than the limit: a build cuts them, or fails for a JSON document. Only
    the count: an output's own length is a figure an expression rule could make of a value."""
    wrong_type: Count = 0
    """Outputs the column's type can't hold, such as text in a number column or null
    in a column that takes none."""
    charset: CharsetName | None = None
    """The column's character set, when the engine has one that can't hold every character."""
    unstorable: Count = 0
    """Outputs with a character that ``charset`` can't store."""


type Fact = Annotated[
    CountFact
    | VolumeFact
    | StructureFact
    | ShapeFact
    | DistinctFact
    | VerdictFact
    | LabelFact
    | ExampleFact
    | ReferenceFact
    | TieFact
    | CodeUseFact
    | RuleTrialFact
    | TimeFact
    | CoreFact
    | SeedFact
    | LogFact,
    Field(discriminator="fact"),
]


# Decisions


class Channel(StrEnum):
    """The kinds of decision a subject can have, one current decision each."""

    SIZES = "sizes"
    DISPOSITION = "disposition"
    HANDLING = "handling"
    RELATIONS = "relations"
    POLICY = "policy"
    TIME = "time"


class Disposition(StrEnum):
    """What a spec does with a table."""

    KEEP = "keep"
    STRUCTURE_ONLY = "structure_only"
    EXCLUDE = "exclude"


class Method(StrEnum):
    """How a column or JSON path is handled.

    The first seven are anonymization strategies, each with the spec's rule
    for it. ``keep_real`` keeps real values on purpose; ``public_data`` keeps
    real values that are public, such as the names a product lists, and its
    decision's reasoning says why; ``false_alarm`` says a finding was wrong and there
    is nothing to anonymize. ``shorten`` has a rule too, but only makes the copy
    smaller: the start of the real text stays, so it handles no personal data. Text
    that needs both is ``scrub``, whose rule can hold a ``shorten``.
    """

    FAKE = "fake"
    HASH = "hash"
    SCRUB = "scrub"
    NULL = "null"
    FORMAT_PRESERVING = "format_preserving"
    FIXED = "fixed"
    EXPRESSION = "expression"
    KEEP_REAL = "keep_real"
    PUBLIC_DATA = "public_data"
    FALSE_ALARM = "false_alarm"
    SHORTEN = "shorten"


KEEPS_REAL = frozenset({Method.KEEP_REAL, Method.PUBLIC_DATA, Method.FALSE_ALARM, Method.SHORTEN})
"""The methods that copy real values, or part of them. Ask this, not whether a handling has
a rule, wherever a rule counts as the column's privacy."""

_RULES: dict[Method, type[BaseModel]] = {
    Method.FAKE: FakerRule,
    Method.HASH: HashRule,
    Method.SCRUB: ScrubRule,
    Method.NULL: NullRule,
    Method.FORMAT_PRESERVING: FormatPreservingRule,
    Method.FIXED: FixedRule,
    Method.EXPRESSION: ExpressionRule,
    Method.SHORTEN: ShortenRule,
}


class SizesChoice(_Model):
    """A size's seeds, and the size it narrows, if any."""

    channel: Literal["sizes"] = "sizes"
    extends: SizeName | None = None
    seeds: dict[TablePattern, Condition] = Field(default_factory=dict[TablePattern, Condition])
    follow: tuple[FollowEdge, ...] | None = None
    """The child edges the size follows down, as ``subset.follow.down`` writes them. An
    empty one says it follows none; without it, the spec file's own ``subset.follow`` stays as
    written."""
    on_missing: Annotated[
        dict[ReferenceEdge, OnMissing] | None, Field(exclude_if=lambda value: value is None)
    ] = None
    """What becomes of a reference whose parent the size doesn't copy, by reference, as
    ``subset.edges`` writes one: ``child.column -> parent``. An empty one says there are none;
    without it, the spec file's own ``subset.edges`` stays as written."""


class DispositionChoice(_Model):
    """Whether a table is copied, copied without rows, or left out."""

    channel: Literal["disposition"] = "disposition"
    disposition: Disposition


class HandlingChoice(_Model):
    """How a column or JSON path is anonymized or shortened, or why its real values stay."""

    channel: Literal["handling"] = "handling"
    method: Method
    rule: Annotated[
        FakerRule
        | HashRule
        | NullRule
        | FormatPreservingRule
        | FixedRule
        | ExpressionRule
        | ScrubRule
        | ShortenRule
        | None,
        Field(union_mode="left_to_right"),
    ] = None
    """The spec's rule for the strategy; none for the methods that keep whole real values."""
    where: Condition | None = None
    """Only rows that match this condition are handled so; for ``expression`` only."""

    @model_validator(mode="after")
    def _rule_fits_method(self) -> Self:
        if self.where is not None and self.method is not Method.EXPRESSION:
            message = (
                f"{self.method} takes no where: a spec can limit only an expression to some rows"
            )
            raise ValueError(message)
        wanted = _RULES.get(self.method)
        if wanted is None and self.rule is not None:
            message = f"{self.method} takes no rule"
            raise ValueError(message)
        if wanted is not None and not isinstance(self.rule, wanted):
            message = f"{self.method} takes a {wanted.__name__}"
            raise ValueError(message)
        if isinstance(self.rule, FixedRule) and self.rule.fixed is None:
            message = "fixed: null is the null method; write that instead"
            raise ValueError(message)
        if isinstance(self.rule, ExpressionRule) and self.rule.where is not None:
            message = "write an expression's condition once, in the handling's where"
            raise ValueError(message)
        return self


def when(at: dt.datetime) -> str:
    """A time as messages give it, in UTC to the minute, so a person can tell events apart."""
    return at.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


def public_reason(choice: object, reasoning: str | None) -> str | None:
    """Why a ``public_data`` handling's values are public: its reasoning, on one line.

    None for any other choice, and for public data whose reasoning is missing
    or only whitespace, which no event may carry.
    """
    if not isinstance(choice, HandlingChoice) or choice.method is not Method.PUBLIC_DATA:
        return None
    return " ".join((reasoning or "").split()) or None


PUBLIC_DATA_NEEDS_REASONING = (
    "public_data keeps real values because they are public, so its reasoning must say why they are"
)


def _explained(choice: object, reasoning: str | None) -> None:
    """Refuse public data whose reasoning doesn't say why its values are public."""
    public = isinstance(choice, HandlingChoice) and choice.method is Method.PUBLIC_DATA
    if public and public_reason(choice, reasoning) is None:
        raise ValueError(PUBLIC_DATA_NEEDS_REASONING)


class RelationParent(_Model):
    """One of the columns a polymorphic column references, and the child rows that do."""

    parent: ColumnRef
    when: Condition
    """The reference holds only for child rows that match this condition."""


class RelationsChoice(_Model):
    """The column the subject column references, several for a polymorphic one, or none.

    Several are given as ``parents``, each with the condition that picks its
    child rows, and then ``parent`` and ``when`` are left out.
    """

    channel: Literal["relations"] = "relations"
    parent: ColumnRef | None = None
    """The referenced column; none, without ``parents``, decides that the subject references
    nothing."""
    when: Condition | None = None
    """The reference holds only for child rows that match this condition."""
    parents: Annotated[tuple[RelationParent, ...], Field(exclude_if=lambda value: not value)] = ()
    """The columns a polymorphic column references: two or more, kept in the order of their keys.

    Written only when there are some, so a choice with one parent or none reads as it always has.
    """

    @field_validator("parents")
    @classmethod
    def _ordered(cls, value: tuple[RelationParent, ...]) -> tuple[RelationParent, ...]:
        """One order, so two choices that name the same parents are equal."""
        return tuple(sorted(value, key=lambda each: str(each.parent)))

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if not self.parents:
            return self
        if self.parent is not None or self.when is not None:
            message = "a relations decision gives parent and when, or parents, not both"
            raise ValueError(message)
        if len(self.parents) == 1:
            message = "parents holds two or more: give a single one as parent and when"
            raise ValueError(message)
        if len({each.parent for each in self.parents}) < len(self.parents):
            message = "parents names a column twice: join its conditions with OR"
            raise ValueError(message)
        return self

    @property
    def references(self) -> tuple[tuple[ColumnKey, str | None], ...]:
        """Every column the subject references, each with its condition, if it has one."""
        if self.parents:
            return tuple((each.parent, each.when) for each in self.parents)
        return () if self.parent is None else ((self.parent, self.when),)


class TimeChoice(_Model):
    """The table's time column, which seeds and estimates by time use; none says it has none."""

    channel: Literal["time"] = "time"
    column: ColumnName | None = None


class Selector(_Model):
    """Which subjects a policy decides: every condition it gives must hold.

    ``subjects`` are globs over subject keys and ``columns`` globs over
    column names; a subject matches when any one of a list's globs matches
    it. ``verdicts`` are kinds a judge model may give: a subject matches
    when its latest verdict that still holds is one of them.
    """

    subjects: tuple[KeyGlob, ...] = ()
    columns: tuple[NameGlob, ...] = ()
    verdicts: tuple[Judged, ...] = ()

    @model_validator(mode="after")
    def _selects(self) -> Self:
        if not (self.subjects or self.columns or self.verdicts):
            message = "a selector names subjects, columns or verdicts; an empty one selects all"
            raise ValueError(message)
        return self


class PolicyChoice(_Model):
    """A policy: a rule stated once, which subjects it selects, and what it decides for them."""

    channel: Literal["policy"] = "policy"
    statement: Annotated[str, Field(min_length=1, max_length=2000)]
    """The rule in plain words, such as "Professionals' names stay real"."""
    selector: Selector
    decides: Annotated[HandlingChoice | DispositionChoice, Field(discriminator="channel")]
    """The decision it makes for each subject it selects: a handling or a disposition."""

    @model_validator(mode="after")
    def _selects_what_it_decides(self) -> Self:
        if isinstance(self.decides, DispositionChoice) and (
            self.selector.columns or self.selector.verdicts
        ):
            message = (
                "a policy that decides tables' disposition selects them by key only; columns"
                " and verdicts select columns"
            )
            raise ValueError(message)
        if isinstance(self.decides, HandlingChoice) and self.decides.where is not None:
            message = "a policy's handling takes no where: it decides whole columns"
            raise ValueError(message)
        return self


type Choice = Annotated[
    SizesChoice | DispositionChoice | HandlingChoice | RelationsChoice | PolicyChoice | TimeChoice,
    Field(discriminator="channel"),
]


@dataclass(frozen=True, slots=True)
class DecisionKind:
    """A kind of decision an owner may let an agent accept, such as ``handling/false_alarm``.

    It names a channel, and for ``handling`` a method or for ``disposition`` a
    disposition; a bare channel, such as ``relations``, covers every decision on it.
    """

    channel: Channel
    variant: Method | Disposition | None = None

    def __str__(self) -> str:
        """The kind as written."""
        return str(self.channel) if self.variant is None else f"{self.channel}/{self.variant}"

    def covers(self, choice: "Choice") -> bool:
        """Whether a decision that chooses ``choice`` is of this kind."""
        if choice.channel != self.channel:
            return False
        match choice:
            case HandlingChoice():
                return self.variant in (None, choice.method)
            case DispositionChoice():
                return self.variant in (None, choice.disposition)
            case _:
                return True


_VARIANTS: dict[Channel, type[Method] | type[Disposition]] = {
    Channel.HANDLING: Method,
    Channel.DISPOSITION: Disposition,
}


def _decision_kind(value: object) -> DecisionKind:
    if isinstance(value, DecisionKind):
        return value
    # Anything but a string fails as an unknown channel does, with the same message.
    channel, slash, variant = (value if isinstance(value, str) else "").partition("/")
    try:
        found = Channel(channel)
        if not slash:
            return DecisionKind(found)
        return DecisionKind(found, _VARIANTS[found](variant))
    except (KeyError, ValueError):
        message = (
            f"{value!r} is not a decision kind: a channel (sizes, disposition, handling,"
            " relations or time), or handling/METHOD or disposition/DISPOSITION, such as"
            " handling/false_alarm"
        )
        raise ValueError(message) from None


KindRef = Annotated[
    DecisionKind, PlainValidator(_decision_kind), PlainSerializer(str, return_type=str)
]
"""A decision kind, written as a string such as ``handling/false_alarm``."""


class DecisionStatus(StrEnum):
    """Where a decision stands."""

    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class InquiryKind(StrEnum):
    """The kinds of inquiry; :mod:`datadouble.survey.inquiries` has a function for each."""

    COUNT = "count"
    SHAPE = "shape"
    DISTINCT = "distinct"
    VERDICT = "verdict"
    EXAMPLE = "example"
    TRY_RULE = "try_rule"
    REFERENCES = "references"
    SURVEY = "survey"
    """What ``datadouble survey`` finds in one table; only a session asks it, in its judge pass."""
    CONNECTIONS = "connections"
    """What one table refers to, and what its rows are to each parent; only a session asks it,
    in its judge pass."""


class InquiryOutcome(StrEnum):
    """How an inquiry ended.

    - ``answered``: its answer's facts are in the log, before the event that ends it.
    - ``failed``: it couldn't be answered; the event says why, quoting no value.
    - ``interrupted``: its session stopped before it finished, or closed while it ran.
      Nothing runs it again by itself.
    """

    ANSWERED = "answered"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class SessionMode(StrEnum):
    """Which command opened a session."""

    SURVEY = "survey"
    REFINE = "refine"


class ClientReport(StrEnum):
    """How an agent's client says the person using it approved its reading real rows.

    It is only what the client reported. The session can't check it.
    """

    ASKED = "asked"
    """The client says it asked them, and they said yes."""
    OPTION = "option"
    """The client says its MCP server was started with the option that allows it."""


class PreviewRules(StrEnum):
    """Which rules a row preview applies (``GET /preview/{table}``)."""

    NONE = "none"
    """No masking: every value as the source holds it."""
    SPEC = "spec"
    """The accepted decisions, as the spec stands."""
    PROPOSALS = "proposals"
    """The accepted decisions, with each open proposal accepted on top."""


# Events


class _Event(_Model):
    seq: Annotated[int, Field(ge=0)] = 0
    """The event's place in the log, from 1; the log sets it when it writes the event."""
    at: AwareDatetime = Field(default_factory=lambda: dt.datetime.now(dt.UTC))
    actor: Actor
    evidence: tuple[Evidence, ...] = ()
    prev: Digest = FileDigest("")
    """The hash of the line before this one; the log sets it when it writes the event."""


class _Free(_Event):
    subject: Subject | None = None
    reasoning: Reasoning | None = None


class _About(_Event):
    subject: Subject
    reasoning: Reasoning | None = None


class _Reasoned(_Event):
    subject: Subject
    reasoning: Reasoning


class FactObserved(_About):
    """Something was found out about a subject."""

    type: Literal["fact.observed"] = "fact.observed"
    fact: Fact


class FactContradicted(_About):
    """A fact no longer holds, perhaps because a newer fact says otherwise."""

    type: Literal["fact.contradicted"] = "fact.contradicted"
    fact: Seq
    by: Seq | None = None
    """The newer fact that contradicts it, if one does."""


class FactRemapped(_About):
    """A fact belongs to another subject, the event's ``subject``."""

    type: Literal["fact.remapped"] = "fact.remapped"
    fact: Seq


class SubjectRenamed(_About):
    """A subject has a new name, the event's ``subject``; the old one becomes an alias.

    Everything filed under the old name, and under names inside it (a renamed
    table's columns and JSON paths), moves to the new one, and events that
    use the old name later are filed under the new one.
    """

    type: Literal["subject.renamed"] = "subject.renamed"
    old: Subject


class Batch(_Model):
    """The batch a person's acceptance, confirmation or keep was part of.

    A person accepts, or confirms, everything waiting inside a table, a
    schema or a database at once (``POST /accept``). The session writes one
    event per subject, as a single acceptance would, and each names the batch,
    so a subject's history says a person accepted the pass over its scope
    rather than read the subject on its own.
    """

    first: Seq
    """The sequence number of the batch's first event, which names the batch."""
    scope: Annotated[str, Field(min_length=1, max_length=500)]
    """The scope as the person gave it: a database, schema or table key, or a glob of keys."""
    filter: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    """The web view's name filter that narrowed the batch, if one did."""


class DecisionProposed(_About):
    """An actor proposes a decision on a subject's channel.

    A proposal sent on its own gives its reasoning; one a person's change
    writes may leave it out.
    """

    type: Literal["decision.proposed"] = "decision.proposed"
    choice: Choice
    rests_on: tuple[Seq, ...] = ()
    """The facts and decisions the choice depends on."""
    batch: Batch | None = None
    """The batch that kept an undecided subject as a build keeps it, if one did."""

    @model_validator(mode="after")
    def _public_data_says_why(self) -> Self:
        _explained(self.choice, self.reasoning)
        return self


class DecisionSupported(_About):
    """Another actor proposes what an open proposal already proposes, so supports it.

    A proposal identical to an open one on the same subject and channel is
    written as this, not as a second proposal.
    """

    type: Literal["decision.supported"] = "decision.supported"
    decision: Seq


class DecisionAmended(_Reasoned):
    """A proposed decision's choice changes before anyone accepts or rejects it."""

    type: Literal["decision.amended"] = "decision.amended"
    decision: Seq
    choice: Choice
    rests_on: tuple[Seq, ...] = ()

    @model_validator(mode="after")
    def _public_data_says_why(self) -> Self:
        _explained(self.choice, self.reasoning)
        return self


class DecisionAccepted(_About):
    """A person, or a session, accepts a decision.

    Accepting an accepted decision again reaffirms it when it is stale, and
    marks it reviewed when a person accepts one a session accepted. Only an
    undo accepts a superseded decision, which reinstates it as it was.
    """

    type: Literal["decision.accepted"] = "decision.accepted"
    decision: Seq
    undoes: Seq | None = None
    """The change this acceptance undoes, if an undo wrote it."""
    batch: Batch | None = None
    """The batch this acceptance was part of, if it was."""


class DecisionRejected(_Reasoned):
    """A person, or a session, rejects a proposed decision."""

    type: Literal["decision.rejected"] = "decision.rejected"
    decision: Seq


class DecisionSuperseded(_About):
    """An accepted decision stops being current, perhaps for a newer one."""

    type: Literal["decision.superseded"] = "decision.superseded"
    decision: Seq
    by: Seq | None = None
    undoes: Seq | None = None
    """The change this undoes, if an undo wrote it."""


class DecisionConfirmed(_About):
    """A person confirms an accepted decision they didn't accept: it looks right.

    The decision is one adopted from a starting spec, or one a session or an
    agent accepted. A confirmation changes nothing in the spec, only who has
    looked: the decision counts as reviewed.
    """

    type: Literal["decision.confirmed"] = "decision.confirmed"
    decision: Seq
    batch: Batch | None = None
    """The batch this confirmation was part of, if it was."""


class DecisionUnconfirmed(_About):
    """An undo takes back a confirmation: the decision reads as adopted, or unreviewed, again."""

    type: Literal["decision.unconfirmed"] = "decision.unconfirmed"
    decision: Seq
    undoes: Seq
    """The confirmation this undoes."""


class DecisionReopened(_About):
    """An undo takes back a rejection or an acceptance: the decision is proposed again."""

    type: Literal["decision.reopened"] = "decision.reopened"
    decision: Seq
    undoes: Seq
    """The rejection or acceptance this undoes."""


class DecisionFlaggedStale(_Reasoned):
    """Something a decision rests on changed, so its decider should look at it again."""

    type: Literal["decision.flagged_stale"] = "decision.flagged_stale"
    decision: Seq
    cause: Seq
    """The fact or decision in ``rests_on`` that changed."""


class QuestionAsked(_Free):
    """An actor asks a question, about a subject or about the survey as a whole."""

    type: Literal["question.asked"] = "question.asked"
    question: Text
    to: ActorId | None = None
    """Who should answer; anyone may."""
    about: tuple[Seq, ...] = ()
    """Facts, decisions and questions the question is about."""
    choices: tuple[Choice, ...] = ()
    """The decisions it offers to choose between, if it offers any: a person
    who decides its subject's channel answers it."""


class QuestionAnswered(_Free):
    """An open question gets its answer."""

    type: Literal["question.answered"] = "question.answered"
    question: Seq
    answer: Text


class QuestionWithdrawn(_Free):
    """An open question no longer needs an answer."""

    type: Literal["question.withdrawn"] = "question.withdrawn"
    question: Seq


class Pinning(StrEnum):
    """What a code base's revision is.

    - ``commit``: the commit its ref named when it was scanned.
    - ``files``: a hash of the files scanned, for a directory that isn't a git
      checkout, which has no revision of its own.
    """

    COMMIT = "commit"
    FILES = "files"


class CodeAdded(_About):
    """A code base that uses the source joined the survey, at the subject's revision.

    Sessions up to version 0.4 scanned code bases. Newer ones read these
    events in an older survey and write none (decision 426).
    """

    type: Literal["code.added"] = "code.added"
    location: Location | None = None
    """A git URL, or a directory on the session's server."""
    ref: GitRef | None = None
    """The branch, tag or commit a scan reads; none for a directory, or the default branch."""
    paths: tuple[CodePattern, ...] = ()
    """The directories to scan, and with ``!`` those to skip; none scans everything."""
    credentials: EnvName | None = None
    """The environment variable on the session's server that holds a token for a git URL."""
    pinned: Pinning | None = None
    """What the revision is; none for a code base an agent added at a revision it read."""
    undoes: Seq | None = None
    """The removal this puts back, if an undo wrote it."""


class CodeUpdated(_About):
    """A code base moved to a new revision, the subject's, in an older survey."""

    type: Literal["code.updated"] = "code.updated"
    previous: Revision
    """The revision it moves from."""


class CodeRemoved(_About):
    """A code base left an older survey; the subject is its last revision."""

    type: Literal["code.removed"] = "code.removed"
    undoes: Seq | None = None
    """The addition this takes back, if an undo wrote it."""


_INQUIRY_PARAMETERS: dict[InquiryKind, frozenset[str]] = {
    InquiryKind.COUNT: frozenset({"condition"}),
    InquiryKind.SHAPE: frozenset(),
    InquiryKind.DISTINCT: frozenset(),
    InquiryKind.VERDICT: frozenset({"usage"}),
    InquiryKind.EXAMPLE: frozenset({"judged"}),
    InquiryKind.TRY_RULE: frozenset({"rule", "where"}),
    InquiryKind.REFERENCES: frozenset({"parents"}),
    InquiryKind.SURVEY: frozenset({"columns"}),
    InquiryKind.CONNECTIONS: frozenset({"columns"}),
}
_REQUIRED_PARAMETERS: dict[InquiryKind, frozenset[str]] = {
    InquiryKind.EXAMPLE: frozenset({"judged"}),
    InquiryKind.TRY_RULE: frozenset({"rule"}),
}


class InquiryAsked(_Reasoned):
    """An actor asks an inquiry about the subject; its id is this event's sequence number.

    The parameters a kind takes: ``condition`` for ``count``; ``judged``, the
    kind of value to invent, for ``example``; perhaps ``usage``, how the
    application uses the subject, for ``verdict``; ``rule`` and perhaps ``where``
    for ``try_rule``; perhaps ``parents``, the columns to check, for
    ``references``; and perhaps ``columns``, those a judge pass judges, for
    ``survey``, or whose accepted references it weighs, for ``connections``.
    Both otherwise cover the whole table.
    """

    type: Literal["inquiry.asked"] = "inquiry.asked"
    inquiry: InquiryKind
    condition: Condition | None = None
    judged: Judged | None = None
    rule: TriedRule | None = None
    where: Condition | None = None
    parents: tuple[ColumnRef, ...] = ()
    columns: tuple[ColumnRef, ...] = ()
    usage: Text | None = None

    @model_validator(mode="after")
    def _parameters_fit_the_kind(self) -> Self:
        given = {
            name
            for name in (
                "condition",
                "judged",
                "rule",
                "where",
                "parents",
                "columns",
                "usage",
            )
            if getattr(self, name) not in (None, ())
        }
        extra = given - _INQUIRY_PARAMETERS[self.inquiry]
        if extra:
            message = f"{self.inquiry} inquiries take no {', '.join(sorted(extra))}"
            raise ValueError(message)
        missing = _REQUIRED_PARAMETERS.get(self.inquiry, frozenset()) - given
        if missing:
            message = f"{self.inquiry} inquiries need {', '.join(sorted(missing))}"
            raise ValueError(message)
        return self


class InquiryEnded(_About):
    """An inquiry ended: answered, failed or interrupted. It carries the inquiry's subject."""

    type: Literal["inquiry.ended"] = "inquiry.ended"
    inquiry: Seq
    outcome: InquiryOutcome
    facts: tuple[Seq, ...] = ()
    """The facts the answer gave, written before this event."""
    error: Text | None = None
    """Why a failed inquiry failed, in Datadouble's words, which quote no value."""

    @model_validator(mode="after")
    def _fits_the_outcome(self) -> Self:
        if (self.error is not None) != (self.outcome is InquiryOutcome.FAILED):
            message = "an inquiry that failed says why, and only one that failed does"
            raise ValueError(message)
        if self.facts and self.outcome is not InquiryOutcome.ANSWERED:
            message = "only an answered inquiry has facts"
            raise ValueError(message)
        return self


class SessionOpened(_Free):
    """A session opens; its actor writes this event."""

    type: Literal["session.opened"] = "session.opened"
    mode: SessionMode
    owner: ActorId
    """The person who started it."""


class SessionClosed(_Free):
    """A session closes. A person closes it, or a ``survey`` session closes itself."""

    type: Literal["session.closed"] = "session.closed"


class SpecRendered(_Free):
    """A spec was rendered from the survey's accepted decisions."""

    type: Literal["spec.rendered"] = "spec.rendered"
    spec: SpecName
    digest: Digest
    """The rendered file's hash."""


class SpecAdopted(_Free):
    """A spec file a new survey started from, whose settings its owner accepted as decisions."""

    type: Literal["spec.adopted"] = "spec.adopted"
    file: SpecFile
    digest: Digest
    """The file's hash, as it was when the survey adopted it."""


class Budget(_Model):
    """How much an actor's inquiries may use in any hour; a limit left out is no limit."""

    inquiries: Count | None = None
    """Inquiries asked."""
    rows: Count | None = None
    """Rows read from the source."""
    judge_calls: Count | None = None
    """Calls to the judge model."""


class BudgetSet(_Free):
    """A person sets an actor's budget, or the default budget of every person and agent.

    ``holder`` is the actor whose budget it is; none sets the default, which
    applies to every person and agent without a budget of their own. With no
    ``budget``, the holder's budget goes: the holder falls back to the
    default, and the default to no limit.
    """

    type: Literal["budget.set"] = "budget.set"
    holder: ActorId | None = None
    budget: Budget | None = None

    @model_validator(mode="after")
    def _about_the_survey(self) -> Self:
        if self.subject is not None:
            message = "a budget is about an actor, not a subject"
            raise ValueError(message)
        return self


class RoleGranted(_Free):
    """An owner gives a person a role, in the whole survey or within some subjects.

    The grant's id is this event's sequence number. A role only adds to what
    the person's token or sign-in gives: a contributor made a decider within
    ``crm.leads`` decides there and contributes elsewhere.
    """

    type: Literal["role.granted"] = "role.granted"
    holder: ActorId
    """The person, by the actor id their token or sign-in gives them."""
    role: Role
    within: tuple[Scope, ...] = ()
    """The subjects it holds within; none means the whole survey."""


class AgentGranted(_Free):
    """An owner lets an agent do more than propose, within some subjects.

    It may accept some kinds of decision, place locks, or read real rows until a
    time the owner chose. What the agent accepts or locks is marked as an agent's: its acceptances
    stay unreviewed by a person, and any person who decides there may lift its
    locks.
    """

    type: Literal["agent.granted"] = "agent.granted"
    agent: ActorId
    """The agent, by the name its token gives it."""
    accept: tuple[KindRef, ...] = ()
    """The kinds of decision it may accept."""
    lock: bool = False
    """Whether it may place locks."""
    rows_until: AwareDatetime | None = None
    """When it stops being able to read real rows of those tables; None if it never could."""
    within: tuple[Scope, ...] = ()
    """The subjects it holds within; none means the whole survey."""

    @model_validator(mode="after")
    def _grants_something(self) -> Self:
        if not self.accept and not self.lock and self.rows_until is None:
            message = (
                "an agent's grant names kinds it may accept, lets it lock, or lets it read"
                " real rows until a time"
            )
            raise ValueError(message)
        return self


class PreviewViewed(_About):
    """A person saw real rows of the subject table in a row preview.

    It records the rule mode and how many rows were shown, never a value. Only
    a person views, and only a table is previewed. It leaves the table's
    version as it was, so a preview never makes anyone's write stale.
    """

    type: Literal["preview.viewed"] = "preview.viewed"
    rules: PreviewRules
    rows: Count


class RowsRead(_About):
    """An agent was sent real rows of the subject table (decision 428).

    It records which columns and how many rows, and never a value. It leaves
    the table's version as it was.
    """

    type: Literal["rows.read"] = "rows.read"
    columns: tuple[ColumnName, ...]
    rows: Count
    grant: Seq
    """The owner's grant that let it."""
    client_reported: ClientReport
    """What the agent's client said of its user's approval, unchecked."""


class GrantRevoked(_Free):
    """An owner revokes a role or an agent's grant."""

    type: Literal["grant.revoked"] = "grant.revoked"
    grant: Seq


class LockPlaced(_Free):
    """A decision, a subject and everything inside it, or a policy, is settled.

    Changing what a lock covers takes its locker or an owner; anyone else's
    proposal there becomes a question to the locker. The lock's id is this
    event's sequence number. A decision's lock names the decision and its
    subject; a subject's names the subject alone; a policy's names the policy
    and no subject.
    """

    type: Literal["lock.placed"] = "lock.placed"
    decision: Seq | None = None
    policy: PolicyRef | None = None

    @model_validator(mode="after")
    def _one_scope(self) -> Self:
        if self.reasoning is None:
            message = "a lock says why the decision is settled"
            raise ValueError(message)
        if self.policy is not None and (self.subject is not None or self.decision is not None):
            message = "a policy's lock names the policy alone, with no subject or decision"
            raise ValueError(message)
        if self.policy is None and self.subject is None:
            message = "a lock names a decision and its subject, a subject, or a policy"
            raise ValueError(message)
        return self


class LockLifted(_Free):
    """A lock no longer holds."""

    type: Literal["lock.lifted"] = "lock.lifted"
    lock: Seq


type Event = Annotated[
    FactObserved
    | FactContradicted
    | FactRemapped
    | SubjectRenamed
    | DecisionProposed
    | DecisionSupported
    | DecisionAmended
    | DecisionAccepted
    | DecisionRejected
    | DecisionSuperseded
    | DecisionFlaggedStale
    | DecisionConfirmed
    | DecisionUnconfirmed
    | DecisionReopened
    | QuestionAsked
    | QuestionAnswered
    | QuestionWithdrawn
    | CodeAdded
    | CodeUpdated
    | CodeRemoved
    | InquiryAsked
    | InquiryEnded
    | SessionOpened
    | SessionClosed
    | SpecRendered
    | SpecAdopted
    | BudgetSet
    | PreviewViewed
    | RowsRead
    | RoleGranted
    | AgentGranted
    | GrantRevoked
    | LockPlaced
    | LockLifted,
    Field(discriminator="type"),
]
"""Any event."""


class Header(_Model):
    """The log's first line: which format it is in, and how to read its keys."""

    format_version: Literal[1]
    pipeline: SpecName
    """The pipeline the survey describes; its specs are named from it."""
    table_parts: Annotated[int, Field(ge=1, le=8)]
    """How many parts a table's name has for this source's engine."""
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _pipeline_name(self) -> Self:
        check_name("pipeline", self.pipeline)
        return self
