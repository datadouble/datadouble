# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Reading SQL a person wrote: a hook's statements, and the queries in a code base.

A refine session reads SQL in two places. A spec's hooks are SQL the build
runs, and the session checks the columns they say they rewrite against the
columns their statements write. A code base holds the queries an application
runs, and the session records which tables and columns they use. Both read
the SQL with `sqlglot <https://github.com/tobymao/sqlglot>`_ in the source's
dialect (decision 220).

The parser reads ordinary statements. What it can't read, such as a
procedure call, dynamic SQL or a block of procedural code, it reads as a
command, and this module says it can't tell what such a statement does,
never that it does nothing. A statement that calls a function the parser
doesn't know is treated the same way, since that function may write
anything.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import Token, TokenType

from datadouble.survey.model import CodeUse

# The parser warns, on its own logger, each time it reads a statement as a command. This
# module says so itself, in its results.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

type Name = tuple[str, ...]
"""A table's name as a statement writes it, part by part, such as ``("public", "orders")``."""

type Value = str | int | float | bool | None
"""A literal's value."""

_STATEMENT_ARGS: Final = frozenset({"this", "expressions", "where"})
"""What a constant update may have: its table, its one assignment and its condition."""


@dataclass(frozen=True, slots=True)
class Statement:
    """One statement of a script, as written, and what the parser read in it."""

    text: str
    line: int
    """The line of the script it starts on, from 1."""
    tree: exp.Expr | None
    """None when the parser can't read the statement, or reads it only as a command."""


@dataclass(frozen=True, slots=True)
class Written:
    """A column a statement writes: its table, as the statement names it, and its name."""

    table: Name
    column: str


@dataclass(frozen=True, slots=True)
class Constant:
    """``UPDATE table SET column = <literal>``, perhaps with a ``WHERE``, and nothing else."""

    table: Name
    column: str
    value: Value
    literal: str
    """The literal as SQL, such as ``'active'``."""
    where: str | None


@dataclass(frozen=True, slots=True)
class Reference:
    """A table or column a statement uses, and how.

    ``tables`` is the one table a use is in, or, for a column the statement
    doesn't qualify, every table it reads, any of which may hold it.
    """

    tables: tuple[Name, ...]
    column: str | None
    use: CodeUse


def dialect_of(name: str | None) -> Dialect:
    """The sqlglot dialect named ``name``, such as ``postgres``; its own for None."""
    return Dialect.get_or_raise(name)


def statements(sql: str, dialect: str | None) -> tuple[Statement, ...] | None:
    """The statements of a script, split at its semicolons; None if it can't be read at all.

    The split follows the dialect's tokens, so a semicolon inside a string or
    a dollar-quoted body doesn't split a statement.
    """
    reader = dialect_of(dialect)
    try:
        tokens = reader.tokenize(sql)
    except SqlglotError:
        return None
    groups: list[list[Token]] = [[]]
    for token in tokens:
        if token.token_type is TokenType.SEMICOLON:
            groups.append([])
        else:
            groups[-1].append(token)
    return tuple(
        _statement(reader, sql[group[0].start : group[-1].end + 1], group[0].line)
        for group in groups
        if group
    )


def _statement(reader: Dialect, text: str, line: int) -> Statement:
    try:
        trees = reader.parse(text)
    except SqlglotError:
        return Statement(text, line, None)
    tree = trees[0] if len(trees) == 1 else None
    if tree is None or isinstance(tree, exp.Command) or any(tree.find_all(exp.Anonymous)):
        return Statement(text, line, None)
    return Statement(text, line, tree)


def _name(table: exp.Table) -> Name:
    return tuple(part.name for part in table.parts)


def _tables(tree: exp.Expr) -> dict[str, Name]:
    """Every table a statement names, by the name or alias its columns qualify it with."""
    ctes = {cte.alias_or_name.casefold() for cte in tree.find_all(exp.CTE)}
    found: dict[str, Name] = {}
    for table in tree.find_all(exp.Table):
        if not table.name or table.name.casefold() in ctes:
            continue
        name = _name(table)
        found.setdefault(table.alias_or_name.casefold(), name)
        found.setdefault(name[-1].casefold(), name)
    return found


def writes(tree: exp.Expr | None) -> tuple[Written, ...] | None:
    """The columns a statement rewrites in rows already there; None when it can't be told.

    An ``UPDATE`` rewrites the columns it sets. ``INSERT`` adds rows and
    ``DELETE`` removes them, so neither rewrites a column, unless an insert
    updates the rows it conflicts with, which can't be told. A ``MERGE`` can't
    be told either. Anything else, such as a ``SELECT`` or a ``CREATE INDEX``,
    rewrites nothing.
    """
    match tree:
        case None | exp.Merge():
            return None
        case exp.Insert():
            return None if tree.args.get("conflict") is not None else ()
        case exp.Update():
            return _set(tree)
        case _:
            return ()


def _set(update: exp.Update) -> tuple[Written, ...] | None:
    target = update.this
    default = _name(target) if isinstance(target, exp.Table) else None
    tables = _tables(update)
    found: list[Written] = []
    for assignment in update.expressions:
        if not isinstance(assignment, exp.EQ) or not isinstance(assignment.this, exp.Column):
            return None
        column: exp.Column = assignment.this
        qualifier = column.table.casefold()
        table = tables.get(qualifier) if qualifier else default
        if table is None:
            return None
        found.append(Written(table, column.name))
    return tuple(dict.fromkeys(found))


def constant(tree: exp.Expr | None, dialect: str | None) -> Constant | None:
    """The constant a statement sets one column of one table to, if that is all it does."""
    assignment = _single(tree)
    if not isinstance(tree, exp.Update) or assignment is None:
        return None
    column: exp.Column = assignment.this
    target: exp.Table = tree.this
    found = _literal(assignment.expression)
    if found is None or column.table.casefold() not in {"", target.alias_or_name.casefold()}:
        return None
    where = tree.args.get("where")
    condition = where.this.sql(dialect=dialect) if isinstance(where, exp.Where) else None
    literal = assignment.expression.sql(dialect=dialect)
    return Constant(_name(target), column.name, found[0], literal, condition)


def _single(tree: exp.Expr | None) -> exp.EQ | None:
    """An update's one assignment to a column, when it updates one table and nothing more."""
    if not isinstance(tree, exp.Update):
        return None
    given = {key for key, value in tree.args.items() if value}
    target = tree.this
    if given - _STATEMENT_ARGS or not isinstance(target, exp.Table) or target.args.get("joins"):
        return None
    assignments = tree.expressions
    if len(assignments) != 1:
        return None
    (assignment,) = assignments
    good = isinstance(assignment, exp.EQ) and isinstance(assignment.this, exp.Column)
    return assignment if good else None


def _literal(node: exp.Expr) -> tuple[Value] | None:
    """A literal's value, in a tuple so that ``NULL`` is told from no literal."""
    match node:
        case exp.Null():
            return (None,)
        case exp.Boolean():
            return (bool(node.this),)
        case exp.Literal() if node.is_string:
            return (str(node.this),)
        case exp.Literal():
            return (_number(str(node.this)),)
        case exp.Neg() if isinstance(node.this, exp.Literal) and node.this.is_number:
            value = _number(str(node.this.this))
            return (-value,)
        case _:
            return None


def _number(text: str) -> int | float:
    try:
        return int(text)
    except ValueError:
        return float(text)


def uses(tree: exp.Expr) -> list[Reference]:
    """The tables and columns a statement uses: read, written, filtered on or joined on."""
    tables = _tables(tree)
    every = tuple(dict.fromkeys(tables.values()))
    target = _target(tree)
    found: list[Reference] = [
        Reference((name,), None, CodeUse.WRITE if name == target else CodeUse.READ)
        for name in every
    ]
    for column in tree.find_all(exp.Column):
        if not column.name or isinstance(column.this, exp.Star):
            continue
        qualifier = column.table.casefold()
        if qualifier:
            named = tables.get(qualifier)
            if named is None:
                continue
            within: tuple[Name, ...] = (named,)
        else:
            within = every
        found.append(Reference(within, column.name, _how(column, tree)))
    if isinstance(tree, exp.Insert) and isinstance(tree.this, exp.Schema) and target is not None:
        found.extend(
            Reference((target,), item.name, CodeUse.WRITE)
            for item in tree.this.expressions
            if isinstance(item, exp.Identifier)
        )
    return list(dict.fromkeys(found))


def _target(tree: exp.Expr) -> Name | None:
    """The table an ``INSERT``, ``UPDATE`` or ``DELETE`` writes."""
    if not isinstance(tree, exp.Insert | exp.Update | exp.Delete):
        return None
    node = tree.this
    if isinstance(node, exp.Schema):
        node = node.this
    return _name(node) if isinstance(node, exp.Table) else None


def _ancestors(node: exp.Expr, top: exp.Expr) -> Iterator[tuple[exp.Expr, str | None]]:
    """Each node above ``node`` up to ``top``, with the argument the child below it sits in."""
    child = node
    while child is not top and (above := child.parent) is not None:
        yield above, child.arg_key
        child = above


def _how(column: exp.Column, top: exp.Expr) -> CodeUse:
    for above, key in _ancestors(column, top):
        if isinstance(above, exp.Where | exp.Having):
            return CodeUse.FILTER
        if isinstance(above, exp.Join) and key in {"on", "using"}:
            return CodeUse.JOIN
        if isinstance(above, exp.EQ) and isinstance(above.parent, exp.Update):
            return CodeUse.WRITE if key == "this" else CodeUse.READ
    return CodeUse.READ
