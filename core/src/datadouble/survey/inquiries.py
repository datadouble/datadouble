# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Inquiries: questions about a source's data, answered only in fixed shapes.

A driver outside the privacy boundary never sees a real value, but deciding
how to copy and anonymize a source needs facts about its data. An inquiry is
how a driver asks for one. It runs inside the boundary, against a source's
read-only profiling session, and its answer becomes one or more facts in the
survey (:func:`events`).

Each kind of inquiry (:class:`~datadouble.survey.model.InquiryKind`) has a
function here and an answer type, and :func:`ask` runs the one an
``inquiry.asked`` event names:

- :func:`count`: how many rows of a table match a condition.
- :func:`shape`: what a column or JSON path holds, as classes, lengths and nulls.
- :func:`distinct`: how many distinct values, and how skewed, never which.
- :func:`verdict`: what the judge model says a column or path holds.
- :func:`example`: a synthetic example the judge writes to explain a verdict.
- :func:`try_rule`: what a proposed anonymization rule does to sampled values.
- :func:`references`: which other columns a column's values match, and how well.

A ``survey`` inquiry is not asked here: only a refine session's judge pass
(:mod:`datadouble.survey.judging`) asks one, and its answer is the facts it
writes, with no answer type of its own.

No value read from the source can reach an answer, by construction: the
answer types hold only counts, enums, keys, the driver's own conditions and
rules, model names and the judge's synthetic examples. The work reuses
the survey's profiling: its sampling and classes, the judge, the anonymizer and the PII
scan. Errors are value-free too: an engine's own message can quote a row, so
an :class:`InquiryError` says only what was being done.
"""

import datetime as dt
import json
import re
import uuid
from collections import Counter
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from datadouble.anonymize import AnonymizeError, Anonymizer, Models, ValueRule, new_key
from datadouble.catalog import Catalog, Column, ColumnKind, Limit, Table
from datadouble.classify import (
    Brief,
    BriefColumn,
    ClassifyError,
    Explainer,
    Judge,
    Judged,
    Judgement,
    Row,
)
from datadouble.engine import EngineError, Inquiring, ProfileTimeoutError, SampleRow, Selection
from datadouble.locales import Detector, packs
from datadouble.names import ColumnName, TableName
from datadouble.pii import ColumnScan, Detectors
from datadouble.planner import Capabilities
from datadouble.spec import (
    ExpressionRule,
    FakerRule,
    FormatPreservingRule,
    HashRule,
    Locale,
    NullRule,
    PathsRule,
    ScrubRule,
)
from datadouble.survey.examples import too_close
from datadouble.survey.keys import (
    ColumnKey,
    PathKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
    normal_path,
)
from datadouble.survey.model import (
    Actor,
    Condition,
    CountFact,
    DistinctFact,
    Evidence,
    ExampleFact,
    Fact,
    FactObserved,
    InquiryAsked,
    InquiryKind,
    Reasoning,
    ReferenceFact,
    RuleError,
    RuleTrialFact,
    ShapeFact,
    Subject,
    TriedRule,
    VerdictFact,
)
from datadouble.survey.profiling import (
    Parents,
    Scalar,
    json_paths,
    merged,
    normal_paths,
    slices,
)
from datadouble.survey.profiling import (
    shape as shape_of,
)

_PATHS = 200
EXAMPLE_TRIES = 3
"""Calls to the judge an ``example`` inquiry makes at most, while its examples are too close."""
"""JSON paths a shape reports at most, the most often seen first, as profiling keeps."""


class InquiryError(Exception):
    """An inquiry that can't be answered.

    The message names the subject and what was being done, never an engine's
    own words, which can quote a value from a row.
    """


@dataclass
class Inside:
    """What inquiries run against, inside the privacy boundary.

    ``profile`` is a source's read-only, time-limited profiling session and
    ``catalog`` its tables. ``judge`` and ``model`` are the judge model and
    its name, for ``verdict`` and ``example``. ``models`` starts the span
    models a ``scrub`` rule names, and ``key`` is the anonymization key rules
    are tried with: a fresh random one, so nothing a trial makes matches a
    build's output.
    """

    profile: Inquiring
    catalog: Catalog
    capabilities: Capabilities
    judge: Judge | None = None
    model: str | None = None
    locales: tuple[Locale, ...] = (Locale.US,)
    models: Models | None = None
    rows: int = 200
    """Rows an inquiry samples, and values a reference check reads."""
    frequencies: int = 20
    """How many of the most common values' counts a ``distinct`` answer gives."""
    judge_characters: int = 500
    """Characters of each value the judge reads, as the survey's profiling cuts them."""
    judge_call_characters: int = 100_000
    """Characters of rows in one call to the judge."""
    judge_calls: int = 1
    """Calls a ``verdict`` makes at most, each with different rows."""
    key: bytes = field(default_factory=new_key)
    as_of: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.UTC))
    """The time ``:as_of`` stands for in conditions and expressions."""
    _estimates: dict[TableName, int | None] | None = field(default=None, init=False, repr=False)

    def estimate(self, table: TableName) -> int | None:
        """The engine's row estimate for ``table``, read once for every table."""
        if self._estimates is None:
            with _engine(f"reading the statistics of {table}"):
                self._estimates = {s.table: s.rows for s in self.profile.stats()}
        return self._estimates.get(table)


@contextmanager
def _engine(action: str) -> Generator[None]:
    """Turn an engine's failure into an :class:`InquiryError` that quotes nothing it said."""
    try:
        yield
    except ProfileTimeoutError:
        message = f"{action} ran past the time limit"
        raise InquiryError(message) from None
    except EngineError:
        message = f"the source refused {action}; check the names, condition and expression"
        raise InquiryError(message) from None


# Answers


class _Answer(BaseModel):
    """An answer; each kind's ``facts`` gives the facts it holds, and their subjects."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class CountAnswer(_Answer):
    """How many rows of a table match a condition."""

    inquiry: Literal["count"] = "count"
    subject: Subject
    fact: CountFact

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """The count."""
        return ((self.subject, self.fact),)


class PathShape(_Answer):
    """The shape of one JSON path inside a column."""

    subject: Subject
    fact: ShapeFact


class ShapeAnswer(_Answer):
    """What a column or JSON path holds, and the shape of each JSON path inside it."""

    inquiry: Literal["shape"] = "shape"
    subject: Subject
    fact: ShapeFact
    paths: tuple[PathShape, ...] = ()
    """The JSON paths found inside the subject, the most often seen first."""

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """The subject's shape, then each path's."""
        return ((self.subject, self.fact), *((p.subject, p.fact) for p in self.paths))


class DistinctAnswer(_Answer):
    """How many distinct values a column or JSON path holds, and how often the commonest occur."""

    inquiry: Literal["distinct"] = "distinct"
    subject: Subject
    fact: DistinctFact

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """The counts."""
        return ((self.subject, self.fact),)


class Judgment(_Answer):
    """The judge's verdict on one column or JSON path."""

    subject: Subject
    fact: VerdictFact


class VerdictAnswer(_Answer):
    """The judge's verdicts on a column and its JSON paths, or on one path."""

    inquiry: Literal["verdict"] = "verdict"
    subject: Subject
    verdicts: tuple[Judgment, ...]
    calls: Annotated[int, Field(ge=0)]
    """Calls made to the judge."""
    unreadable: Annotated[int, Field(ge=0)] = 0
    """Calls whose answer couldn't be read, so gave no verdicts."""

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """Each verdict."""
        return tuple((v.subject, v.fact) for v in self.verdicts)


class ExampleAnswer(_Answer):
    """A synthetic example the judge wrote, or none when its answer couldn't be read."""

    inquiry: Literal["example"] = "example"
    subject: Subject
    fact: ExampleFact | None
    rejected: Annotated[int, Field(ge=0)] = 0
    """Examples dropped first for being too close to a sampled value."""

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """The example, if the judge wrote one."""
        return () if self.fact is None else ((self.subject, self.fact),)


class TrialAnswer(_Answer):
    """What a rule did to sampled values of a column or JSON path."""

    inquiry: Literal["try_rule"] = "try_rule"
    subject: Subject
    fact: RuleTrialFact

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """The trial."""
        return ((self.subject, self.fact),)


class ReferencesAnswer(_Answer):
    """How well a column's sampled values match each candidate column's."""

    inquiry: Literal["references"] = "references"
    subject: Subject
    references: tuple[ReferenceFact, ...]
    unchecked: Annotated[int, Field(ge=0)] = 0
    """Candidates the engine couldn't check, such as tables in different databases."""

    def facts(self) -> tuple[tuple[SubjectKey, Fact], ...]:
        """Each candidate that was checked."""
        return tuple((self.subject, r) for r in self.references)


type Answer = Annotated[
    CountAnswer
    | ShapeAnswer
    | DistinctAnswer
    | VerdictAnswer
    | ExampleAnswer
    | TrialAnswer
    | ReferencesAnswer,
    Field(discriminator="inquiry"),
]
"""Any inquiry's answer."""

ANSWER: TypeAdapter[Answer] = TypeAdapter(Answer)
"""Writes answers as JSON; ``ANSWER.json_schema(mode="serialization")`` is their schema."""


def events(
    answer: Answer,
    actor: Actor,
    *,
    reasoning: Reasoning | None = None,
    evidence: tuple[Evidence, ...] = (),
) -> tuple[FactObserved, ...]:
    """The ``fact.observed`` events that record ``answer``, for the survey's log to append."""
    return tuple(
        FactObserved(
            actor=actor, subject=subject, fact=fact, reasoning=reasoning, evidence=evidence
        )
        for subject, fact in answer.facts()
    )


# Finding subjects in the catalog


def find_table(catalog: Catalog, key: TableKey) -> Table | None:
    """The catalog's table ``key`` names, matching its parts from the right, as a spec does.

    A survey names tables the way its pipeline's specs do, so a survey of a
    MySQL source whose URL names the database calls ``shop.users`` just
    ``users``. A table whose whole name is the key wins; otherwise a key that
    fits more than one table is refused, naming them.
    """
    exact = catalog.table(TableName.of(*key.parts))
    if exact is not None:
        return exact
    found = [table for table in catalog.tables if table.name.parts[-len(key.parts) :] == key.parts]
    if len(found) > 1:
        names = ", ".join(str(table.name) for table in found)
        message = f"{key} is ambiguous: it matches {names}"
        raise InquiryError(message)
    return found[0] if found else None


def _named_table(catalog: Catalog, key: TableKey) -> TableName | None:
    try:
        found = find_table(catalog, key)
    except InquiryError:
        return None
    return None if found is None else found.name


def _table(inside: Inside, key: TableKey) -> Table:
    found = find_table(inside.catalog, key)
    if found is None:
        message = f"{key} is not a table of the source"
        raise InquiryError(message)
    return found


def _column(inside: Inside, key: ColumnKey) -> tuple[Table, Column]:
    table = _table(inside, key.table)
    column = table.column(key.column)
    if column is None:
        message = f"{key} is not a column of the source"
        raise InquiryError(message)
    return table, column


def _target(
    inside: Inside, key: ColumnKey | PathKey
) -> tuple[Table, Column, ColumnKey, str | None]:
    """The table and column a column or path key names, the column's key, and the path."""
    if isinstance(key, PathKey):
        return (*_column(inside, key.column), key.column, key.path)
    return (*_column(inside, key), key, None)


def _sample(inside: Inside, table: Table, column: Column) -> list[str | None]:
    """One column's sampled values as text, nulls included, as profiling samples them."""
    with _engine(f"sampling {table.name}.{column.name}"):
        taken = inside.profile.sample(
            table.name, (column.name,), inside.rows, inside.estimate(table.name)
        )
    return [row[0] for row in taken.rows]


# count


def count(inside: Inside, subject: TableKey, condition: Condition | None = None) -> CountAnswer:
    """How many rows of a table match ``condition``, SQL a driver wrote, or every row.

    The condition runs in the engine's read-only session, with ``:as_of``
    bound, as a spec's seeds are.
    """
    table = _table(inside, subject)
    with _engine(f"counting {table.name}"):
        rows = inside.profile.count(table.name, condition, inside.as_of)
    return CountAnswer(subject=subject, fact=CountFact(rows=rows, condition=condition))


# shape


def _shape(leaves: Sequence[Scalar]) -> ShapeFact:
    """The shape of some values, as the survey's profiling counts it; never a length."""
    return ShapeFact(**shape_of(leaves).model_dump())


def shape(inside: Inside, subject: ColumnKey | PathKey) -> ShapeAnswer:
    """What a column or JSON path holds, and the shape of each JSON path inside it.

    A column's values are classed as the survey's profiling classes them; a JSON
    column's documents give a shape for every path, so a path that holds an
    array in some rows and a string in others shows as two paths, one ending
    in ``[*]``. A path's shape counts its leaves.
    """
    table, column, column_key, path = _target(inside, subject)
    values = _sample(inside, table, column)
    present = [v for v in values if v is not None]
    paths = normal_paths(present) if column.kind in {ColumnKind.TEXT, ColumnKind.JSON} else {}
    if path is None:
        fact = _shape(values)
        inside_of = list(paths)[:_PATHS]
    else:
        fact = _shape(paths.get(path, []))
        inside_of = [p for p in paths if p.startswith((f"{path}.", f"{path}["))][:_PATHS]
    return ShapeAnswer(
        subject=subject,
        fact=fact,
        paths=tuple(
            PathShape(subject=PathKey(column_key, p), fact=_shape(paths[p])) for p in inside_of
        ),
    )


# distinct


def distinct(inside: Inside, subject: ColumnKey | PathKey) -> DistinctAnswer:
    """How many distinct non-null values a column or JSON path holds, and the commonest's counts."""
    table, column, _, path = _target(inside, subject)
    values = [v for v in _sample(inside, table, column) if v is not None]
    leaves: Sequence[Scalar] = values if path is None else normal_paths(values).get(path, [])
    counted = Counter(json.dumps(leaf) for leaf in leaves if leaf is not None)
    fact = DistinctFact(
        sampled=sum(counted.values()),
        distinct=len(counted),
        frequencies=tuple(sorted(counted.values(), reverse=True)[: inside.frequencies]),
    )
    return DistinctAnswer(subject=subject, fact=fact)


# verdict and example


@dataclass(frozen=True, slots=True)
class _Judging:
    """What the judge reads about a column, and the column's own sampled values, uncut."""

    brief: Brief
    rows: list[Row]
    normal: dict[str, str]
    """Each JSON path's normal form, by the name the judge knows it by."""
    own: list[str | None]


def _judging(inside: Inside, table: Table, column: Column) -> _Judging:
    """What the judge reads: the column's schema and paths, and rows of the whole table.

    The rows give context; only the subject's column is asked about. Values
    are cut as the survey's profiling cuts them.
    """
    if column.kind is ColumnKind.BINARY:
        message = f"{table.name}.{column.name} holds binary data, which the judge doesn't read"
        raise InquiryError(message)
    columns = tuple(c for c in table.columns if c.kind is not ColumnKind.BINARY)
    names = tuple(c.name for c in columns)
    with _engine(f"sampling {table.name}"):
        taken = inside.profile.sample(table.name, names, inside.rows, inside.estimate(table.name))
    size = inside.judge_characters
    rows: list[Row] = [
        {str(c): None if v is None else v[:size] for c, v in zip(names, row, strict=True)}
        for row in taken.rows
    ]
    own = [row[names.index(column.name)] for row in taken.rows]
    shown = [p.path for p in json_paths([v for v in own if v is not None])]
    normal: dict[str, str] = {}
    for name in shown:
        try:
            normal[name] = normal_path(name)
        except SubjectKeyError:
            continue
    brief = Brief(
        table=str(table.name),
        columns=(
            BriefColumn(
                name=column.name, type=column.type, nullable=column.nullable, paths=tuple(normal)
            ),
        ),
        primary_key=tuple(str(k) for k in table.primary_key),
    )
    return _Judging(brief, rows, normal, own)


def _normalized(answer: Judgement, normal: dict[str, str]) -> Judgement:
    """A call's verdicts with each path in its normal form, so two names for one path merge.

    Verdicts on paths the judge wasn't asked about are dropped.
    """
    verdicts = [
        replace(v, path=None if v.path is None else normal[v.path])
        for v in answer.verdicts
        if v.path is None or v.path in normal
    ]
    return replace(answer, verdicts=verdicts)


def _judge(inside: Inside) -> tuple[Judge, str]:
    if inside.judge is None or inside.model is None:
        message = "no judge model is configured, so verdicts and examples can't be asked for"
        raise InquiryError(message)
    return inside.judge, inside.model


def verdict(inside: Inside, subject: ColumnKey | PathKey) -> VerdictAnswer:
    """The judge's verdict on a column and each of its JSON paths, or on one path.

    The judge reads the column's schema and paths and sampled rows of its
    whole table, in up to ``judge_calls`` calls, and the calls' verdicts are
    merged as the survey's profiling merges them.
    """
    judge, model = _judge(inside)
    table, column, column_key, path = _target(inside, subject)
    judging = _judging(inside, table, column)
    brief, rows, normal = judging.brief, judging.rows, judging.normal
    answers: list[Judgement] = []
    unreadable = 0
    chunks = slices(rows, inside.judge_call_characters, inside.judge_calls) if rows else []
    for chunk in chunks:
        try:
            answer = judge.judge(brief, chunk, {})
        except ClassifyError as error:
            message = f"judging {subject} failed: {error}"
            raise InquiryError(message) from None
        if answer.unreadable:
            unreadable += 1
        else:
            answers.append(_normalized(answer, normal))
    found: list[Judgment] = []
    for (_, found_path), merged_verdict in sorted(
        merged(answers).items(), key=lambda item: item[0][1] or ""
    ):
        key: ColumnKey | PathKey = (
            column_key if found_path is None else PathKey(column_key, found_path)
        )
        if path is not None and key != subject:
            continue
        fact = VerdictFact(
            kind=merged_verdict.kind,
            confidence=merged_verdict.confidence,
            agreed=merged_verdict.agreed,
            calls=merged_verdict.calls,
            model=model,
        )
        found.append(Judgment(subject=key, fact=fact))
    return VerdictAnswer(
        subject=subject, verdicts=tuple(found), calls=len(chunks), unreadable=unreadable
    )


def _sampled(own: Sequence[str | None], path: str | None) -> list[str]:
    """A column's sampled values, or the values at one of its JSON paths, as text."""
    present = [value for value in own if value is not None]
    if path is None:
        return present
    leaves = normal_paths(present).get(path, [])
    return [
        leaf if isinstance(leaf, str) else json.dumps(leaf) for leaf in leaves if leaf is not None
    ]


def example(inside: Inside, subject: ColumnKey | PathKey, kind: Judged) -> ExampleAnswer:
    """A synthetic example of what a column or JSON path holds, explaining a verdict of ``kind``.

    The judge reads the same rows as for a verdict and is told to invent
    every part of its example and to copy nothing from them. Before the
    example leaves, it is compared with every value sampled from the subject
    (:func:`~datadouble.survey.examples.too_close`). One too close to a
    sampled value is dropped and the judge asked again, up to
    :data:`EXAMPLE_TRIES` calls in all; the fact counts what was compared and
    dropped, never what. When every try is too close, the inquiry fails.
    """
    judge, model = _judge(inside)
    if not isinstance(judge, Explainer):
        message = f"the judge model {model} can't write examples"
        raise InquiryError(message)
    table, column, _, path = _target(inside, subject)
    judging = _judging(inside, table, column)
    sampled = _sampled(judging.own, path)
    rows = judging.rows
    chunk = slices(rows, inside.judge_call_characters, 1)[0] if rows else []
    for rejected in range(EXAMPLE_TRIES):
        try:
            written = judge.example(judging.brief, chunk, column.name, path, kind)
        except ClassifyError as error:
            message = f"asking for an example of {subject} failed: {error}"
            raise InquiryError(message) from None
        if written is None:
            return ExampleAnswer(subject=subject, fact=None, rejected=rejected)
        if not too_close(kind, written, sampled):
            fact = ExampleFact(
                kind=kind, example=written, model=model, checked=len(sampled), rejected=rejected
            )
            return ExampleAnswer(subject=subject, fact=fact, rejected=rejected)
    message = (
        f"the judge wrote {EXAMPLE_TRIES} examples of {subject}, and each was too close to one"
        f" of the {len(sampled)} values sampled from it, so none was kept"
    )
    raise InquiryError(message)


# try_rule

_REASONS = (
    ("unique replacement", RuleError.NOT_UNIQUE),
    ("holds an object", RuleError.HOLDS_OBJECT),
    ("holds an array", RuleError.HOLDS_ARRAY),
    ("same member twice", RuleError.DUPLICATE_MEMBER),
    ("locale pack has no", RuleError.NO_FAKES),
    ("model", RuleError.NO_MODEL),
)
"""Why the anonymizer failed, from its message; the message itself, built from the
rule, never goes into an answer."""

_INTEGER = re.compile(r"^[+-]?\d+$")
_DECIMAL = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_FLOAT = re.compile(r"^([+-]?(inf|infinity)|nan)$", re.IGNORECASE)
_BOOLEAN = frozenset({"0", "1", "true", "false", "t", "f", "yes", "no", "y", "n", "on", "off"})
_ZERO_DATE = "0000-00-00"
_FOREVER = frozenset({"infinity", "-infinity"})

_BMP = 0xFFFF


def rule_error(error: AnonymizeError) -> RuleError:
    """Why a rule failed on a value, as one of the reasons a trial counts, quoting nothing."""
    text = str(error)
    return next((reason for found, reason in _REASONS if found in text), RuleError.OTHER)


def _parses(read: Callable[[str], object], text: str) -> bool:
    try:
        read(text)
    except ValueError:
        return False
    return True


def _dated(read: Callable[[str], object], text: str) -> bool:
    """Whether a date or timestamp column takes ``text``.

    An ISO date or time, MySQL's zero date or PostgreSQL's infinities.
    """
    return text.startswith(_ZERO_DATE) or text in _FOREVER or _parses(read, text)


_TYPES: dict[ColumnKind, Callable[[str], bool]] = {
    ColumnKind.INTEGER: lambda t: bool(_INTEGER.match(t)),
    ColumnKind.DECIMAL: lambda t: bool(_DECIMAL.match(t)),
    ColumnKind.FLOAT: lambda t: bool(_DECIMAL.match(t) or _FLOAT.match(t)),
    ColumnKind.BOOLEAN: lambda t: t.strip().lower() in _BOOLEAN,
    ColumnKind.DATE: lambda t: _dated(dt.date.fromisoformat, t),
    ColumnKind.TIMESTAMP: lambda t: _dated(dt.datetime.fromisoformat, t),
    ColumnKind.TIME: lambda t: _parses(dt.time.fromisoformat, t),
    ColumnKind.JSON: lambda t: _parses(json.loads, t),
    ColumnKind.UUID: lambda t: _parses(uuid.UUID, t),
}
"""What text each kind of column can hold, as its engine reads text; kinds not listed
(text, binary, arrays and the engine's own types) aren't checked. Each check takes what
any supported engine takes, so it can miss text one engine refuses but never counts text
an engine takes."""


def _fits(column: Column, output: str | None) -> bool:
    if output is None:
        return column.nullable
    check = _TYPES.get(column.kind)
    return check is None or check(output)


def _bmp(text: str) -> bool:
    return all(ord(char) <= _BMP for char in text)


def _codec(name: str) -> Callable[[str], bool]:
    def stores(text: str) -> bool:
        try:
            text.encode(name)
        except UnicodeEncodeError:
            return False
        return True

    return stores


_cp1252 = _codec("cp1252")
_LATIN1_EXTRA = frozenset("\x81\x8d\x8f\x90\x9d")
"""The five characters MySQL's latin1 stores that Windows-1252 leaves undefined."""


def _latin1(text: str) -> bool:
    """Whether MySQL's latin1 stores ``text``: Windows-1252, with its five gaps filled."""
    return all(char in _LATIN1_EXTRA or _cp1252(char) for char in text)


_CHARSETS: dict[str, Callable[[str], bool]] = {
    # MySQL, in its lower case. Its latin1 is Windows-1252, and its utf8 is utf8mb3.
    "latin1": _latin1,
    "ascii": _codec("ascii"),
    "utf8mb3": _bmp,
    "utf8": _bmp,
    "ucs2": _bmp,
    # PostgreSQL, in its upper case: a database's encoding.
    "LATIN1": _codec("latin-1"),
    "LATIN9": _codec("iso8859-15"),
    "WIN1252": _codec("cp1252"),
}
"""Character sets that can't store every character, as engines name them, and what each can
store. Names are matched exactly, since MySQL's ``utf8`` holds less than PostgreSQL's ``UTF8``.
Others aren't checked."""


def _originals(
    inside: Inside, table: Table, column: Column, where: str | None, expression: str | None
) -> list[SampleRow]:
    """The rows a rule is tried on: the column's value, and the expression's when it has one."""
    if where is None and expression is None:
        return [(value,) for value in _sample(inside, table, column)]
    selection = Selection(as_of=inside.as_of, where=where, expression=expression)
    return list(inside.profile.matching(table.name, column.name, inside.rows, selection))


type TriedValueRule = FakerRule | HashRule | NullRule | FormatPreservingRule | ScrubRule | PathsRule
"""A rule the anonymizer applies value by value, or ``null``."""


def replaced(
    anonymizer: Anonymizer,
    rule: TriedValueRule,
    path: str | None,
    kind: ColumnKind,
    value: str | None,
) -> str | None:
    """What ``rule`` makes of one value, as a build would; nulls stay null.

    On a JSON ``path``, the rule runs as a ``paths`` rule on the column.
    """
    if value is None:
        return None
    applied: ValueRule
    if path is not None:
        applied = PathsRule(paths={path: rule})
    elif isinstance(rule, NullRule):
        return None
    else:
        applied = rule
    return anonymizer.replacements(applied, kind, [value], unique=False, limit=None).values[value]


@dataclass
class _Outputs:
    """What a trial's outputs show, as counts."""

    tried: int = 0
    changed: int = 0
    errors: Counter[RuleError] = field(default_factory=Counter[RuleError])
    outputs: list[str | None] = field(default_factory=list[str | None])


def _apply(
    inside: Inside, target: tuple[Table, Column, str | None], rule: TriedRule, where: str | None
) -> _Outputs:
    """Run ``rule`` on the rows it is tried on, counting the values it fails on."""
    table, column, path = target
    found = _Outputs()
    expression = rule.expression if isinstance(rule, ExpressionRule) else None
    try:
        with _engine(f"reading {table.name}.{column.name}"):
            rows = _originals(inside, table, column, where, expression)
    except InquiryError:
        found.errors[RuleError.ENGINE] += 1
        return found
    anonymizer = Anonymizer(inside.key, inside.locales, inside.models)
    unique: dict[str, str] | RuleError | None = None
    if isinstance(rule, FakerRule) and rule.unique:
        unique = unique_replacements(anonymizer, rule, column.kind, rows)
    for row in rows:
        found.tried += 1
        original = row[0]
        if isinstance(rule, ExpressionRule):
            output = row[1]
        elif isinstance(unique, RuleError):
            if original is not None:
                found.errors[unique] += 1
                continue
            output = None
        elif unique is not None:
            output = None if original is None else unique[original]
        else:
            try:
                output = replaced(anonymizer, rule, path, column.kind, original)
            except AnonymizeError as error:
                found.errors[rule_error(error)] += 1
                continue
        found.changed += output != original
        found.outputs.append(output)
    return found


def unique_replacements(
    anonymizer: Anonymizer, rule: FakerRule, kind: ColumnKind, rows: Sequence[SampleRow]
) -> dict[str, str] | RuleError:
    """A unique rule's replacements for every distinct value, made at once as a build makes them.

    Or why that failed: a build fails the whole column when it can't find enough fakes.
    """
    values = [row[0] for row in rows if row[0] is not None]
    try:
        return anonymizer.replacements(rule, kind, values, unique=True, limit=None).values
    except AnonymizeError as error:
        return rule_error(error)


def try_rule(
    inside: Inside,
    subject: ColumnKey | PathKey,
    rule: TriedRule,
    where: Condition | None = None,
) -> TrialAnswer:
    """Apply ``rule`` to sampled values, without a build; count the problems a build would hit.

    The subject is a column or a JSON path. Value rules run in the
    anonymizer as a build runs them, with a fresh key; on a JSON path, the
    rule runs as a ``paths`` rule on the column. An
    ``expression`` rule runs in the engine's read-only session, over the
    same rows. With ``where``, only rows that match it are tried. The answer
    counts the values the rule failed on, by why; what the PII scan still
    finds in the output; outputs longer than the column holds; outputs its
    type can't hold; and outputs with characters its character set can't
    store.
    """
    table, column, _, path = _target(inside, subject)
    if isinstance(rule, ExpressionRule) and (path is not None or rule.where is not None):
        message = (
            "an expression rule replaces a whole column, with its condition given once, as where"
        )
        raise InquiryError(message)
    if isinstance(rule, FakerRule) and rule.unique and path is not None:
        message = "unique applies to whole columns, not to values in JSON"
        raise InquiryError(message)
    outputs = _apply(inside, (table, column, path), rule, where)
    scan = ColumnScan(Detectors(packs(inside.locales)), str(table.name), column.name, {})
    present = [o for o in outputs.outputs if o is not None]
    for output in present:
        scan.add(output)
    left: Counter[Detector] = Counter()
    for (_, detector), hits in scan.findings().items():
        left[detector] += hits
    limit: Limit | None = inside.capabilities.limit(column)
    with _engine(f"reading the character sets of {table.name}"):
        charset = inside.profile.charsets(table.name).get(column.name)
    stores = _CHARSETS.get(charset or "")
    fact = RuleTrialFact(
        rule=rule,
        where=where,
        tried=outputs.tried,
        changed=outputs.changed,
        errors=dict(sorted(outputs.errors.items())),
        left=dict(sorted(left.items())),
        limit=limit,
        too_long=sum(1 for o in present if limit is not None and not limit.fits(o)),
        wrong_type=sum(1 for o in outputs.outputs if not _fits(column, o)),
        charset=charset if stores is not None else None,
        unstorable=0 if stores is None else sum(1 for o in present if not stores(o)),
    )
    return TrialAnswer(subject=subject, fact=fact)


# references


def _candidates(
    inside: Inside, table: Table, column: Column, parents: Sequence[ColumnKey]
) -> list[tuple[TableName, ColumnName, bool]]:
    """The columns to check, and whether the schema declares each reference.

    Without ``parents``, the declared references and the tables the column's
    name suggests, as the survey's profiling finds them.
    """
    declared = {
        (fk.target, fk.target_columns[0])
        for fk in table.foreign_keys
        if fk.columns == (column.name,)
    }
    if parents:
        found: list[tuple[TableName, ColumnName, bool]] = []
        for key in parents:
            parent, target = _column(inside, key)
            found.append((parent.name, target.name, (parent.name, target.name) in declared))
        return found
    named = Parents(inside.catalog.tables).of(table, column)
    return [(p, k, True) for p, k in sorted(declared)] + [
        (p, k, False) for p, k in named if (p, k) not in declared
    ]


def references(
    inside: Inside, subject: ColumnKey, parents: Sequence[ColumnKey] = ()
) -> ReferencesAnswer:
    """How many of a column's sampled distinct values each candidate column holds.

    The candidates are ``parents`` when given; otherwise the column's declared
    references and the tables its name suggests, such as ``customers.id`` for
    ``customer_id``.
    """
    table, column = _column(inside, subject)
    found: list[ReferenceFact] = []
    unchecked = 0
    for parent, key, declared in _candidates(inside, table, column, parents):
        # The survey names the parent with as many parts as the column's table, which must
        # still name that one table; one it can't name stays unchecked.
        named = TableKey(parent.parts[-len(subject.table.parts) :])
        if _named_table(inside.catalog, named) != parent:
            unchecked += 1
            continue
        with _engine(f"checking {subject} against {parent}.{key}"):
            measured = inside.profile.matched(table.name, column.name, parent, key, inside.rows)
        if measured is None:
            unchecked += 1
            continue
        checked, matched = measured
        found.append(
            ReferenceFact(
                parent=ColumnKey(named, key),
                checked=checked,
                matched=matched,
                declared=declared,
            )
        )
    return ReferencesAnswer(subject=subject, references=tuple(found), unchecked=unchecked)


# Running an asked inquiry


def _not(subject: SubjectKey, what: str) -> InquiryError:
    return InquiryError(f"a {subject} is not {what}")


def _a_table(subject: SubjectKey) -> TableKey:
    if isinstance(subject, TableKey):
        return subject
    raise _not(subject, "a table")


def _a_column(subject: SubjectKey) -> ColumnKey:
    if isinstance(subject, ColumnKey):
        return subject
    raise _not(subject, "a column")


def _a_value(subject: SubjectKey) -> ColumnKey | PathKey:
    if isinstance(subject, ColumnKey | PathKey):
        return subject
    raise _not(subject, "a column or a JSON path")


def _judged(asked: InquiryAsked) -> Judged:
    if asked.judged is None:
        message = "an example inquiry needs the kind of value to invent, judged"
        raise InquiryError(message)
    return asked.judged


def _rule(asked: InquiryAsked) -> TriedRule:
    if asked.rule is None:
        message = "a try_rule inquiry needs the rule to try"
        raise InquiryError(message)
    return asked.rule


_ASKED: dict[InquiryKind, Callable[[Inside, InquiryAsked], Answer]] = {
    InquiryKind.COUNT: lambda inside, asked: count(
        inside, _a_table(asked.subject), asked.condition
    ),
    InquiryKind.SHAPE: lambda inside, asked: shape(inside, _a_value(asked.subject)),
    InquiryKind.DISTINCT: lambda inside, asked: distinct(inside, _a_value(asked.subject)),
    InquiryKind.VERDICT: lambda inside, asked: verdict(inside, _a_value(asked.subject)),
    InquiryKind.EXAMPLE: lambda inside, asked: example(
        inside, _a_value(asked.subject), _judged(asked)
    ),
    InquiryKind.TRY_RULE: lambda inside, asked: try_rule(
        inside, _a_value(asked.subject), _rule(asked), asked.where
    ),
    InquiryKind.REFERENCES: lambda inside, asked: references(
        inside, _a_column(asked.subject), asked.parents
    ),
}


def ask(inside: Inside, asked: InquiryAsked) -> Answer:
    """Run the inquiry an ``inquiry.asked`` event names, with its parameters.

    A ``survey`` inquiry isn't one of them: a session's judge pass runs it itself.
    """
    found = _ASKED.get(asked.inquiry)
    if found is None:
        message = f"only a session asks {asked.inquiry} inquiries, in its judge pass"
        raise InquiryError(message)
    return found(inside, asked)
