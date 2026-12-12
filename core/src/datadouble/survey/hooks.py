# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A pipeline's hooks, as a refine session reads them from its spec files.

Hooks are SQL a spec runs during a build (see :class:`datadouble.spec.Hooks`).
A survey doesn't own them: rendering carries them over from the spec files
as written. But an ``after_transform`` hook rewrites copied rows, and the
build trusts the columns it declares under ``rewrites`` to be the ones it
rewrites. So when a session starts, it reads every hook of the pipeline's
spec files and checks each ``after_transform`` hook's declaration against
what its SQL does:

- ``matches``: every column its statements write is declared;
- ``writes_undeclared``: some statement writes a column it doesn't declare;
- ``unanalyzed``: a statement the parser can't read, such as dynamic SQL or a
  procedure call, so what the hook writes can't be told. The session's judge
  model, if it has one, reads such a hook, and its answer is a suggestion,
  kept only while the session runs.

A hook statement that sets one column of one table to a constant, and does
nothing else, is a rule written as a hook. The session proposes the rule:
``null`` or ``fixed`` for every row, or an ``expression`` with the
statement's ``WHERE`` for some.
The proposal cites the statement as :class:`~datadouble.survey.model.HookEvidence`,
and while it is accepted, rendering takes the statement out of its hook.
"""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from pydantic import JsonValue, ValidationError

from datadouble.spec import ExpressionRule, FixedRule, Hook, NullOptions, NullRule, TransformHook
from datadouble.survey import sql
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.model import HandlingChoice, Method
from datadouble.survey.render import SpecFileError, lookup, read_document

BEFORE_LOAD: Final = "before_load"
AFTER_TRANSFORM: Final = "after_transform"
STAGES: Final = (BEFORE_LOAD, AFTER_TRANSFORM)
"""The hook points, in the order a build runs them."""


class HookCheck(StrEnum):
    """How an ``after_transform`` hook's declared ``rewrites`` compare with what its SQL writes."""

    MATCHES = "matches"
    WRITES_UNDECLARED = "writes_undeclared"
    UNANALYZED = "unanalyzed"


type Columns = Callable[[sql.Name, str], ColumnKey | None]
"""The survey's column for a table name as SQL writes it and a column name, if it has the table."""


@dataclass(frozen=True, slots=True)
class Proposal:
    """A hook statement that sets a column to a constant, and the rule that does the same."""

    statement: str
    column: ColumnKey
    choice: HandlingChoice


@dataclass(frozen=True, slots=True)
class HookEntry:
    """One hook of one spec file, and what the session found in it."""

    file: str
    stage: str
    number: int
    """Its place among its file's hooks at its stage, from 1: the order they run in."""
    name: str | None
    sql: str
    rewrites: tuple[str, ...] = ()
    """The columns it declares it rewrites, as written."""
    check: HookCheck | None = None
    """None for a ``before_load`` hook, which runs before any row is copied."""
    writes: tuple[str, ...] = ()
    """The columns its statements write, as ``table.column`` the way they name them."""
    undeclared: tuple[str, ...] = ()
    """Columns it writes and doesn't declare."""
    unwritten: tuple[str, ...] = ()
    """Columns it declares that no statement it could read writes."""
    unanalyzed: tuple[str, ...] = ()
    """Statements the parser couldn't read."""
    columns: tuple[ColumnKey, ...] = ()
    """The survey's columns it declares or is found to write."""
    rewritten: tuple[ColumnKey, ...] = ()
    """The survey's columns it declares it rewrites: the judge pass leaves them alone."""
    proposals: tuple[Proposal, ...] = field(default=())

    @property
    def label(self) -> str:
        """How a person reads that the hook handles a column, such as ``rewritten by hook 2``."""
        named = f" ({self.name})" if self.name else ""
        return f"rewritten by hook {self.number}{named} of {self.file}"


def _text(name: sql.Name, column: str) -> str:
    return ".".join((*name, column))


def _split(text: str) -> tuple[sql.Name, str]:
    *table, column = text.split(".")
    return tuple(table), column


def _same(one: tuple[sql.Name, str], other: tuple[sql.Name, str]) -> bool:
    """Whether two columns are the same, their tables' names matching from the right."""
    (first, column), (second, other_column) = one, other
    if column.casefold() != other_column.casefold():
        return False
    width = min(len(first), len(second))
    folded = [
        tuple(part.casefold() for part in name[len(name) - width :]) for name in (first, second)
    ]
    return width > 0 and folded[0] == folded[1]


def constant_choice(found: sql.Constant) -> HandlingChoice:
    """The rule that does what a constant update does.

    ``null`` for ``NULL`` in every row; ``fixed`` for any other value in every
    row; an ``expression`` with the statement's condition for some rows.
    """
    if found.where is None and found.value is None:
        return HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions()))
    if found.where is None:
        return HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed=found.value))
    return HandlingChoice(
        method=Method.EXPRESSION, rule=ExpressionRule(expression=found.literal), where=found.where
    )


def read_hooks(
    files: Mapping[str, str], dialect: str | None, columns: Columns
) -> tuple[HookEntry, ...]:
    """Every hook of the spec files, in file order and then the order each stage runs them."""
    found: list[HookEntry] = []
    for file, text in sorted(files.items()):
        try:
            document = read_document(text, file)
        except SpecFileError:
            continue
        for stage in STAGES:
            items = lookup(document, ("hooks", stage))
            for number, item in enumerate(items if isinstance(items, list) else [], start=1):
                written = json.dumps(item)
                try:
                    hook = (
                        TransformHook.model_validate_json(written)
                        if stage == AFTER_TRANSFORM
                        else None
                    )
                    plain = Hook.model_validate_json(written) if hook is None else hook
                except ValidationError:
                    continue
                entry = HookEntry(file, stage, number, plain.name, plain.sql)
                found.append(entry if hook is None else _checked(entry, hook, dialect, columns))
    return tuple(found)


def _checked(
    entry: HookEntry, hook: TransformHook, dialect: str | None, columns: Columns
) -> HookEntry:
    declared = [_split(text) for text in hook.rewrites]
    written: list[tuple[sql.Name, str]] = []
    unanalyzed: list[str] = []
    proposals: list[Proposal] = []
    statements = sql.statements(hook.sql, dialect)
    for statement in statements if statements is not None else ():
        writes = sql.writes(statement.tree)
        if writes is None:
            unanalyzed.append(statement.text)
            continue
        written.extend((item.table, item.column) for item in writes)
        constant = sql.constant(statement.tree, dialect)
        column = None if constant is None else columns(constant.table, constant.column)
        if constant is not None and column is not None:
            proposals.append(Proposal(statement.text, column, constant_choice(constant)))
    if statements is None:
        unanalyzed.append(hook.sql)
    written = list(dict.fromkeys(written))
    undeclared = [one for one in written if not any(_same(one, other) for other in declared)]
    unwritten = [one for one in declared if not any(_same(one, other) for other in written)]
    check = HookCheck.MATCHES
    if undeclared:
        check = HookCheck.WRITES_UNDECLARED
    elif unanalyzed:
        check = HookCheck.UNANALYZED
    keys = [columns(table, column) for table, column in (*declared, *written)]
    rewritten = [columns(table, column) for table, column in declared]
    return HookEntry(
        entry.file,
        entry.stage,
        entry.number,
        entry.name,
        entry.sql,
        rewrites=hook.rewrites,
        check=check,
        writes=tuple(_text(*one) for one in written),
        undeclared=tuple(_text(*one) for one in undeclared),
        unwritten=() if unanalyzed else tuple(_text(*one) for one in unwritten),
        unanalyzed=tuple(unanalyzed),
        columns=tuple(dict.fromkeys(key for key in keys if key is not None)),
        rewritten=tuple(dict.fromkeys(key for key in rewritten if key is not None)),
        proposals=tuple(proposals),
    )


def suspects(script: str, tables: Sequence[TableKey]) -> list[TableKey]:
    """The tables whose names appear in ``script`` as words: what a judge is asked about."""
    words = {word.casefold() for word in re.findall(r"[A-Za-z_][A-Za-z0-9_$]*", script)}
    return [table for table in tables if table.parts[-1].casefold() in words]


def entry_json(entry: HookEntry) -> JsonValue:
    """A hook as ``GET /hooks`` gives it."""
    return {
        "file": entry.file,
        "stage": entry.stage,
        "number": entry.number,
        "name": entry.name,
        "sql": entry.sql,
        "rewrites": list(entry.rewrites),
        "check": None if entry.check is None else str(entry.check),
        "writes": list(entry.writes),
        "undeclared": list(entry.undeclared),
        "unwritten": list(entry.unwritten),
        "unanalyzed": list(entry.unanalyzed),
        "columns": [str(key) for key in entry.columns],
        "rewritten": [str(key) for key in entry.rewritten],
    }


def rewritten_json(entry: HookEntry) -> JsonValue:
    """A hook that rewrites a subject, as the subject's ``rewritten_by`` gives it."""
    return {
        "file": entry.file,
        "stage": entry.stage,
        "number": entry.number,
        "name": entry.name,
        "label": entry.label,
    }
