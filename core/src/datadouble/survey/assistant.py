# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The refine session's assistant: a request in plain words, planned as API calls.

A person types what they want, such as "fake the name columns as names",
and the session asks the judge model it already runs inside the boundary to
turn that into a plan: the same API calls the web view's buttons make. The
assistant only plans. It writes nothing and runs nothing. The browser shows
the plan, and only once the person confirms it does the browser send each
call itself, with the person's own sign-in, so their role, locks, grants and
budget apply to every step.

- **What the model reads.** :func:`brief` builds the model's question from
  the survey's state alone: subject keys, decisions, and facts, which hold
  counts, shapes, verdicts and judge-invented examples, never a real value.
- **What comes back.** :func:`planned` keeps only the calls in
  :data:`CALLS`, checks each body against the endpoint's own request model,
  and says which subject's version the browser sends with it. Anything else
  the model writes is dropped and counted.
- **What it costs.** Each request spends one of the caller's judge calls
  (:mod:`datadouble.survey.budgets`).
"""

import dataclasses
import enum
import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Final, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from datadouble.classify import ClassifyError, Judged
from datadouble.spec import FakerKind, ScrubKind
from datadouble.survey import rights, seeding
from datadouble.survey.budgets import Spend
from datadouble.survey.changes import Change, changes, slot
from datadouble.survey.keys import (
    ColumnKey,
    PathKey,
    PatternKey,
    SizeKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
)
from datadouble.survey.model import (
    Channel,
    DecisionStatus,
    Disposition,
    KeyContext,
    Role,
    Subject,
    VerdictFact,
)
from datadouble.survey.session import (
    AddPattern,
    AddSize,
    Ask,
    Caller,
    Choose,
    Decide,
    Inquire,
    Note,
    Propose,
    Refine,
    RemovePattern,
    RemoveSize,
    Reply,
    SessionError,
)
from datadouble.survey.state import QuestionStatus, State

REQUEST_LENGTH: Final = 2000
"""The longest request a person may type, in characters."""

TABLES_SHOWN: Final = 500
"""The most table keys, and columns of the subject in view, the model reads."""

CHANGES_SHOWN: Final = 20
"""The most of the caller's own changes the model reads, newest first."""

MENTIONED_SHOWN: Final = 20
"""The most subjects named in the request whose decisions the model reads."""

STEPS_KEPT: Final = 100
"""The most steps a plan keeps; the rest are dropped."""

_REPLY_LENGTH = 4000
_SAYS_LENGTH = 300
_QUOTED_LENGTH = 300
"""The most of the request a step's filled-in reasoning quotes."""

_UNREADABLE = (
    "The assistant's answer couldn't be read, so there is nothing to do. Ask again, perhaps in"
    " other words."
)


@runtime_checkable
class Planner(Protocol):
    """A generative model that answers a question with JSON, through a schema.

    Only a judge model inside the privacy boundary plans, since it is the
    one the session already trusts with the survey.
    """

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        """The model's answer to ``question`` under the system ``prompt``, as parsed JSON.

        None, or anything else :func:`planned` can't read, for an answer that isn't JSON.
        Raises :class:`~datadouble.classify.ClassifyError` when the model can't be reached.
        """
        ...


class NoPlannerError(SessionError):
    """The session has no judge model that can plan."""


class PlanFailedError(SessionError):
    """The judge model failed while planning; the message quotes neither request nor answer."""


class Assist(BaseModel):
    """``POST /assistant``: what the person asked, and the subject they have in view."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    request: Annotated[str, Field(min_length=1, max_length=REQUEST_LENGTH)]
    subject: Subject | None = None


class _Of(enum.Enum):
    """Where a call's version comes from: its body, or what the id in its path names."""

    BODY = "the body's subject, size or pattern"
    DECISION = "the decision's subject"
    CHANGE = "the change's subject"
    QUESTION = "the question's subject"


@dataclasses.dataclass(frozen=True, slots=True)
class Call:
    """One API call the assistant may plan: its path, its body's model, and its version's."""

    path: re.Pattern[str]
    body: type[BaseModel]
    of: _Of


CALLS: Final[tuple[Call, ...]] = (
    Call(re.compile(r"decisions"), Propose, _Of.BODY),
    Call(re.compile(r"decisions/(\d+)/(?:accept|confirm)"), Decide, _Of.DECISION),
    Call(re.compile(r"decisions/(\d+)/reject"), Note, _Of.DECISION),
    Call(re.compile(r"changes"), Choose, _Of.BODY),
    Call(re.compile(r"changes/(\d+)/undo"), Decide, _Of.CHANGE),
    Call(re.compile(r"inquiries"), Inquire, _Of.BODY),
    Call(re.compile(r"questions"), Ask, _Of.BODY),
    Call(re.compile(r"questions/(\d+)/answer"), Reply, _Of.QUESTION),
    Call(re.compile(r"patterns"), AddPattern, _Of.BODY),
    Call(re.compile(r"patterns/remove"), RemovePattern, _Of.BODY),
    Call(re.compile(r"sizes"), AddSize, _Of.BODY),
    Call(re.compile(r"sizes/remove"), RemoveSize, _Of.BODY),
)
"""The calls a plan may hold, all ``POST``, by their path relative to the session's address."""


def _names(values: Sequence[str]) -> str:
    return ", ".join(values)


PROMPT = f"""\
You help a person refine a survey of a database: the record of which tables a
copy of the database keeps, and how each column's personal data is
anonymized. The person writes a request in plain words. You answer with a
short reply and, when the request asks for something to be written or looked
at, a plan: the API calls that would do it. You never run them. The person
reads the plan and confirms it, and then their browser sends each call with
their own sign-in, so the session checks their role, locks and budget at
every step.

You see only the survey's state: subject keys, decisions, open questions, and
facts that hold counts, shapes, verdicts and invented examples. You never see
a real value from the database. Never write one either: put no guessed value
in a condition, a fixed value, a question or a reason.

Each step is an object with "method" (always POST), "path", "body" and
"says". "path" is one of the paths below, with no leading slash, and with the
id of a decision, change or question from the survey in place of {{id}}.
"says" tells the person what the step does, in a few plain words. Leave
"if_version" out of every body: the browser adds it. Give each body a
"reasoning": why, in one sentence, from the person's request.

Paths and their bodies:
- decisions: propose a decision. subject, choice, optional rests_on (ids of
  the facts or decisions it rests on).
- changes: give a subject a new decision at once, in place of its current
  one. subject, choice, optional rests_on. It takes a decider; for a
  contributor, propose with decisions instead.
- decisions/{{id}}/accept, decisions/{{id}}/reject, decisions/{{id}}/confirm:
  accept or reject a proposed decision, or confirm one adopted from a
  starting spec. reasoning only.
- changes/{{id}}/undo: undo one of the person's own changes. reasoning only.
- inquiries: ask the session to look at the data inside the boundary.
  subject, inquiry, and the kind's parameters: count (optional condition),
  shape, distinct and references (none), verdict (optional usage: what the
  application does with the column), example (judged, the kind
  of value to invent: one of {_names([k.value for k in Judged])}), try_rule
  (rule, optional where). An example shows what a column holds without
  showing a real value; use the kind of the subject's verdict.
- questions: ask a question. question, optional subject, optional to (an
  actor id, role/decider or role/owner).
- questions/{{id}}/answer: answer an open question. answer.
- patterns: add a table pattern. glob, disposition (exclude or
  structure_only). patterns/remove: glob.
- sizes: add a size. name, optional extends, optional seeds (a table name or
  glob, to the condition its seed rows match), optional follow (child edges,
  each "parent -> child.column"). sizes/remove: name. To seed a size from a
  core table, take a window from core_tables.ways: its name, and its choice's
  extends, seeds and follow. A window with no estimate ("rows" null) can still
  be proposed; say it is not estimated.

A choice is one of:
- {{"channel": "handling", "method": METHOD, "rule": RULE}} for a column or a
  JSON path. The methods and their rules:
  fake: {{"faker": KIND}}, KIND one of {_names([k.value for k in FakerKind])};
    add "unique": true when every value must differ.
  hash: {{"hash": {{}}}}. null: {{"null": {{}}}}.
  format_preserving: {{"format_preserving": {{}}}}.
  fixed: {{"fixed": VALUE}}, one invented value for every row.
  expression: {{"expression": SQL}}, and perhaps "where" on the choice.
  scrub: {{"scrub": [KIND, ...]}}, KIND from {_names([k.value for k in ScrubKind])};
    add "shorten": {{"characters": N}} to also keep only the first N characters.
  shorten: {{"shorten": {{"characters": N}}}}. It makes a copy smaller and hides
    nothing: the start of the real text stays. Never use it for personal data.
  keep_real, public_data and false_alarm: no rule. For public_data, the
  "reasoning" says why the values are public, since the spec keeps it.
- {{"channel": "disposition", "disposition": one of
  {_names([d.value for d in Disposition])}}} for a table.
- {{"channel": "relations", "parent": COLUMN_KEY or null}} for a column that
  references another. When it references one of several tables, give
  {{"channel": "relations", "parents": [{{"parent": COLUMN_KEY, "when": SQL}}, ...]}}
  instead, each with the condition its rows match.
- {{"channel": "time", "column": COLUMN or null}} for a table: the column
  that says when its rows were written, which seeds by time use.

To do as another subject does, copy its choice from the decisions you are
shown. If the request needs nothing written, or these calls can't do it,
say so in the reply and give no steps. Keep the reply to a few sentences.
"""
"""The system prompt of every plan."""


def schema() -> dict[str, JsonValue]:
    """The JSON schema of the model's answer: a reply, and the steps of its plan.

    A body is any object, which a strict schema can't say, so the schema isn't strict.
    """
    step: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "method": {"type": "string", "enum": ["POST"]},
            "path": {"type": "string"},
            "body": {"type": "object"},
            "says": {"type": "string"},
        },
        "required": ["method", "path", "body", "says"],
    }
    return {
        "type": "object",
        "properties": {
            "reply": {"type": "string"},
            "steps": {"type": "array", "items": step},
        },
        "required": ["reply", "steps"],
    }


# What the model reads


def _json(model: BaseModel) -> JsonValue:
    found: JsonValue = json.loads(model.model_dump_json(exclude_none=True))
    return found


def _kind(key: SubjectKey) -> str:
    return type(key).__name__.removesuffix("Key").lower()


def _table_of(key: SubjectKey) -> TableKey | None:
    match key:
        case TableKey():
            return key
        case ColumnKey():
            return key.table
        case PathKey():
            return key.column.table
        case _:
            return None


def _live(state: State, key: SubjectKey) -> list[JsonValue]:
    """The subject's proposed and accepted decisions, as their choices."""
    record = state.subject(key)
    if record is None:
        return []
    found: list[JsonValue] = []
    for seq in record.decisions:
        decision = state.decisions[seq]
        if decision.status not in {DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED}:
            continue
        found.append(
            {
                "id": decision.id,
                "status": str(decision.status),
                "current": state.current.get((record.key, decision.channel)) == seq,
                "stale": bool(decision.stale),
                "choice": _json(decision.choice),
            }
        )
    return found


def _verdict(state: State, key: SubjectKey) -> str | None:
    """The kind the subject's latest standing verdict gives, if it has one."""
    record = state.subject(key)
    found: str | None = None
    for seq in [] if record is None else record.facts:
        fact = state.facts[seq]
        if fact.contradicted is None and isinstance(fact.fact, VerdictFact):
            found = str(fact.fact.kind)
    return found


def _handling(state: State, key: SubjectKey) -> JsonValue:
    found = state.decision(key, Channel.HANDLING)
    return None if found is None else _json(found.choice)


def _in_view(state: State, key: SubjectKey) -> JsonValue:
    """The subject the person has in view: its decisions, facts, questions and columns."""
    record = state.subject(key)
    facts: list[JsonValue] = []
    questions: list[JsonValue] = []
    if record is not None:
        for seq in record.facts:
            fact = state.facts[seq]
            if fact.contradicted is None:
                facts.append({"id": fact.id, "fact": _json(fact.fact)})
        for seq in record.questions:
            question = state.questions[seq]
            if question.status is QuestionStatus.OPEN:
                questions.append(
                    {
                        "id": question.id,
                        "question": question.question,
                        "to": question.to,
                        "asked_by": question.asked_by.id,
                    }
                )
    shown: dict[str, JsonValue] = {
        "key": str(key),
        "kind": _kind(key),
        "decisions": _live(state, key),
        "facts": facts,
        "questions": questions,
    }
    if isinstance(key, TableKey):
        columns = sorted(
            {c for c in state.subjects if isinstance(c, ColumnKey) and c.table == key}, key=str
        )
        shown["columns"] = [
            {
                "key": str(column),
                "handling": _handling(state, column),
                "verdict": _verdict(state, column),
            }
            for column in columns[:TABLES_SHOWN]
        ]
        shown["columns_left_out"] = max(len(columns) - TABLES_SHOWN, 0)
    return shown


def _named(key: SubjectKey) -> set[str]:
    """How a request might name a subject: its key, and a column as ``table.column`` too."""
    names = {str(key)}
    if isinstance(key, ColumnKey):
        names.add(f"{key.table.parts[-1]}.{key.column}")
    return names


def _mentioned(state: State, request: str, shown: SubjectKey | None) -> list[JsonValue]:
    """Subjects the request names that have live decisions, with them, so they can be copied."""
    found: list[JsonValue] = []
    for record in state.walk():
        if record.key == shown or not any(name in request for name in _named(record.key)):
            continue
        decisions = _live(state, record.key)
        if decisions:
            found.append({"key": str(record.key), "decisions": decisions})
        if len(found) == MENTIONED_SHOWN:
            break
    return found


def _change(state: State, change: Change) -> JsonValue:
    subject, channel = slot(state, change)
    decision = None if change.decision is None else state.decisions[change.decision]
    return {
        "id": change.id,
        "kind": str(change.kind),
        "subject": str(subject),
        "channel": str(channel),
        "choice": None if decision is None else _json(decision.choice),
        "undone": change.undone is not None,
    }


def brief(state: State, caller: Caller, role: Role, asked: Assist, found: Sequence[Change]) -> str:
    """What the model reads: the request, and the survey's state as JSON, with no real value.

    It holds the pipeline, who asks and their ``role`` at the subject in
    view, that subject, the decisions of subjects the request names, the
    caller's own changes among the session's changes ``found``, the sizes
    and table patterns, and the survey's table keys.
    """
    subject, request = asked.subject, asked.request
    tables = sorted({t for key in state.subjects if (t := _table_of(key)) is not None}, key=str)
    sizes = sorted(str(key) for key, _ in state.current if isinstance(key, SizeKey))
    patterns = sorted(str(key) for key, _ in state.current if isinstance(key, PatternKey))
    own = [change for change in reversed(found) if change.actor.id == caller.actor.id]
    question: dict[str, JsonValue] = {
        "pipeline": state.header.pipeline,
        "table_parts": state.header.table_parts,
        "asked_by": {"actor": caller.actor.id, "role": str(role)},
        "subject_in_view": None if subject is None else _in_view(state, subject),
        "named_in_request": _mentioned(state, request, subject),
        "your_changes": [_change(state, change) for change in own[:CHANGES_SHOWN]],
        "sizes": list[JsonValue](sizes),
        "core_tables": seeding.as_json(state),
        "patterns": list[JsonValue](patterns),
        "tables": [str(table) for table in tables[:TABLES_SHOWN]],
        "tables_left_out": max(len(tables) - TABLES_SHOWN, 0),
        "request": request,
    }
    return json.dumps(question, ensure_ascii=False)


# What comes back


@dataclasses.dataclass(frozen=True, slots=True)
class Step:
    """One call of a plan, as the browser sends it once the person confirms."""

    path: str
    body: dict[str, JsonValue]
    """The body without ``if_version``, which the browser fills in."""
    says: str
    version_of: str | None
    """The subject whose version the browser sends; None for the survey's."""

    def json(self) -> JsonValue:
        """The step in ``POST /assistant``'s answer."""
        return {
            "method": "POST",
            "path": self.path,
            "body": self.body,
            "says": self.says,
            "version_of": self.version_of,
        }


@dataclasses.dataclass(frozen=True, slots=True)
class Plan:
    """What the model replied, the steps it planned that hold, and how many were dropped."""

    reply: str
    steps: tuple[Step, ...] = ()
    dropped: int = 0

    def json(self, model: str) -> JsonValue:
        """``POST /assistant``'s answer."""
        return {
            "model": model,
            "reply": self.reply,
            "steps": [step.json() for step in self.steps],
            "dropped": self.dropped,
        }


_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])
_LIST: TypeAdapter[list[JsonValue]] = TypeAdapter(list[JsonValue])


def _object(raw: object) -> dict[str, JsonValue] | None:
    try:
        return _OBJECT.validate_python(raw, strict=True)
    except ValidationError:
        return None


def _reasoned(body: dict[str, JsonValue], request: str) -> dict[str, JsonValue]:
    """``body``, with a reason quoting the request when the model gave none."""
    given = body.get("reasoning")
    if isinstance(given, str) and given.strip():
        return body
    line = " ".join(request.split())
    if len(line) > _QUOTED_LENGTH:
        line = f"{line[: _QUOTED_LENGTH - 3].rstrip()}..."
    return {**body, "reasoning": f'Asked the assistant: "{line}"'}


def _version_of(
    state: State, call: Call, number: int | None, checked: BaseModel, found: Sequence[Change]
) -> tuple[bool, SubjectKey | None]:
    """Whether the step's id names something, and the subject whose version it sends.

    Raises :class:`~datadouble.survey.keys.SubjectKeyError` for a glob that is no pattern.
    """
    match checked:
        case Propose() | Choose() | Inquire() | Ask():
            return True, checked.subject
        case AddSize() | RemoveSize():
            return True, SizeKey(checked.name)
        case AddPattern() | RemovePattern():
            return True, PatternKey(checked.glob)
        case _:
            pass
    if call.of is _Of.CHANGE:
        change = next((each for each in found if each.id == number), None)
        return change is not None, None if change is None else slot(state, change)[0]
    if call.of is _Of.QUESTION:
        question = state.questions.get(number or 0)
        return question is not None, None if question is None else question.subject
    decision = state.decisions.get(number or 0)
    return decision is not None, None if decision is None else decision.subject


def _step(raw: JsonValue, request: str, state: State, found: Sequence[Change]) -> Step | None:
    """One step of the model's plan, checked; None for one that isn't a call it may plan."""
    step = _object(raw)
    if step is None or step.get("method") != "POST":
        return None
    path, body, says = step.get("path"), _object(step.get("body")), step.get("says")
    if not isinstance(path, str) or body is None:
        return None
    path = path.removeprefix("/")
    matched = next(((c, m) for c in CALLS if (m := c.path.fullmatch(path)) is not None), None)
    if matched is None:
        return None
    call, match = matched
    number = int(match.group(1)) if match.groups() else None
    kept = _reasoned({k: v for k, v in body.items() if k != "if_version"}, request)
    try:
        checked = call.body.model_validate_json(
            json.dumps({**kept, "if_version": 0}), context=KeyContext(state.header.table_parts)
        )
        known, subject = _version_of(state, call, number, checked, found)
    except (ValidationError, SubjectKeyError):
        return None
    if not known:
        return None
    said = says.strip()[:_SAYS_LENGTH] if isinstance(says, str) and says.strip() else f"POST {path}"
    return Step(path, kept, said, None if subject is None else str(subject))


def planned(answer: object, request: str, state: State, found: Sequence[Change]) -> Plan:
    """The model's ``answer``, read: its reply, and the steps that are calls it may plan.

    Each step's body is checked against its endpoint's request model, with a
    stand-in ``if_version``. A step with another method or path, a body that
    doesn't fit, or an id the survey doesn't have is dropped and counted.
    """
    read = _object(answer)
    reply = None if read is None else read.get("reply")
    try:
        raw = _LIST.validate_python(None if read is None else read.get("steps"), strict=True)
    except ValidationError:
        return Plan(_UNREADABLE)
    if not isinstance(reply, str):
        return Plan(_UNREADABLE)
    steps = [s for each in raw[:STEPS_KEPT] if (s := _step(each, request, state, found))]
    return Plan(reply.strip()[:_REPLY_LENGTH], tuple(steps), len(raw) - len(steps))


def _planner(refine: Refine) -> tuple[Planner, str]:
    planner, model = refine.planner, refine.planner_model
    if planner is None or model is None:
        message = (
            "this session has no judge model that can plan: start it with a spec whose"
            " survey.model names a generative model of kind openai or"
            " anthropic"
        )
        raise NoPlannerError(message)
    return planner, model


def assist(refine: Refine, caller: Caller, asked: Assist) -> JsonValue:
    """``POST /assistant``: plan ``asked`` with the session's judge model; write nothing.

    The call spends one of the caller's judge calls, and is refused with
    :class:`~datadouble.survey.budgets.OverBudgetError` once those, or any
    other limit of the caller's budget, are used up.
    """
    planner, model = _planner(refine)
    actor = caller.actor.id
    with refine.reading() as state:
        role = rights.role_at(state, caller, asked.subject)
        question = brief(state, caller, role, asked, changes(state, refine.survey.events))
    over = refine.ledger.over(actor, refine.budget_of(actor))
    if over is not None:
        raise over
    refine.ledger.charge(actor, Spend.JUDGE_CALLS)
    try:
        answer = planner.plan(PROMPT, question, schema())
    except ClassifyError as error:
        message = f"the judge model {model} failed while planning; ask again later"
        raise PlanFailedError(message) from error
    with refine.reading() as state:
        plan = planned(answer, asked.request, state, changes(state, refine.survey.events))
    return plan.json(model)
