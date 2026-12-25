# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Subject keys: the names a survey files its facts, decisions and questions under.

A key names one thing about a pipeline's source, in a form a person can read
and type:

- a source, ``source/crm``;
- a table, ``crm.contacts``, its namespaces and then its name;
- a column, ``crm.contacts.email``, its table and then its name;
- a JSON path inside a column, ``crm.leads.payload:$.consumer.phone``, with
  ``[*]`` for every element or member (``.*`` means the same) and ``[0]`` for
  one element;
- a size, ``size/qa``, one of the specs the survey renders;
- a code base at a revision, ``code/web-app@4f2a1c``;
- a table pattern, ``pattern/temp_*``, a glob a spec's ``exclude.tables`` or
  ``structure_only`` names, written after the prefix exactly as the spec
  writes it;
- a policy, ``policy/staff-names``, a rule stated once that decides many
  subjects.

Every table of a survey has the same number of parts, the number its
pipeline's specs name tables with, so ``crm.contacts.email`` is a column in a
survey of two-part names (database and table) and a table in one of
three-part names (database, schema and table). Parsing a key needs that
number, which the survey's header records. A part that holds anything besides
letters, digits, ``_``, ``$``, ``#`` and ``-`` is written in double quotes,
with a quote inside it doubled: ``crm."order items".id``.
"""

import re
from dataclasses import dataclass

from datadouble.jsonpath import Element, Member, PathError, parse_path
from datadouble.names import ColumnName, SourceName, check_name


class SubjectKeyError(ValueError):
    """A subject key that does not follow the grammar."""


_BARE = re.compile(r"^[A-Za-z0-9_$#-]+$")
_BARE_RUN = re.compile(r"[A-Za-z0-9_$#-]+")
_COLUMN_PARTS = 2
_MEMBER = re.compile(r"""^[^.\[\]\s'"*]+$""")
_CODE = re.compile(r"^code/(?P<name>[a-z0-9][a-z0-9._-]{0,62})@(?P<revision>[A-Za-z0-9._-]{1,64})$")
_SOURCE = "source/"
_SIZE = "size/"
_PATTERN = "pattern/"
_POLICY = "policy/"
GLOB: frozenset[str] = frozenset("*?[")
"""The characters that make a spec's table name a pattern."""
_LINE = re.compile(r"^[^\x00-\x1f\x7f]{1,500}$")


def _quote(part: str) -> str:
    if _BARE.match(part):
        return part
    doubled = part.replace('"', '""')
    return f'"{doubled}"'


@dataclass(frozen=True, order=True, slots=True)
class SourceKey:
    """One of the spec's sources, such as ``source/crm``."""

    name: SourceName

    def __str__(self) -> str:
        """The key as written."""
        return f"{_SOURCE}{self.name}"


@dataclass(frozen=True, order=True, slots=True)
class TableKey:
    """A table, by its namespaces and name, outermost first, such as ``crm.contacts``."""

    parts: tuple[str, ...]

    def __post_init__(self) -> None:
        """Refuse a key with no parts, or with an empty one."""
        if not self.parts or not all(self.parts):
            message = f"a table key has an empty part: {self.parts!r}"
            raise SubjectKeyError(message)

    def __str__(self) -> str:
        """The key as written."""
        return ".".join(_quote(part) for part in self.parts)


@dataclass(frozen=True, order=True, slots=True)
class ColumnKey:
    """A column of a table, such as ``crm.contacts.email``."""

    table: TableKey
    column: ColumnName

    def __post_init__(self) -> None:
        """Refuse an empty column name."""
        if not self.column:
            message = f"column key on {self.table} has an empty column name"
            raise SubjectKeyError(message)

    def __str__(self) -> str:
        """The key as written."""
        return f"{self.table}.{_quote(self.column)}"


@dataclass(frozen=True, order=True, slots=True)
class PathKey:
    """A JSON path inside a column, such as ``crm.leads.payload:$.consumer.phone``.

    ``path`` is kept in its normal form: members as ``.name`` (or ``["name"]``
    when the name needs quoting), elements as ``[0]``, and every member or
    element as ``[*]``.
    """

    column: ColumnKey
    path: str

    def __str__(self) -> str:
        """The key as written."""
        return f"{self.column}:{self.path}"


@dataclass(frozen=True, order=True, slots=True)
class SizeKey:
    """A size of the pipeline: one of the specs the survey renders, such as ``size/qa``."""

    name: str

    def __str__(self) -> str:
        """The key as written."""
        return f"{_SIZE}{self.name}"


@dataclass(frozen=True, order=True, slots=True)
class CodeKey:
    """A code base at one revision, such as ``code/web-app@4f2a1c``."""

    name: str
    revision: str

    def __str__(self) -> str:
        """The key as written."""
        return f"code/{self.name}@{self.revision}"


@dataclass(frozen=True, order=True, slots=True)
class PatternKey:
    """A table pattern, such as ``pattern/temp_*``: a glob a spec's table lists name.

    ``glob`` is as the spec writes it, spaces and all. It matches tables as a
    build matches them, part by part from the right.
    """

    glob: str

    def __post_init__(self) -> None:
        """Refuse a name that isn't a glob, or that a spec's list can't hold."""
        if not _LINE.match(self.glob) or self.glob != self.glob.strip():
            message = f"a table pattern is one line with no space at either end: {self.glob!r}"
            raise SubjectKeyError(message)
        if not GLOB.intersection(self.glob):
            message = f"a table pattern has *, ? or [ in it: {self.glob!r}"
            raise SubjectKeyError(message)

    def __str__(self) -> str:
        """The key as written."""
        return f"{_PATTERN}{self.glob}"


@dataclass(frozen=True, order=True, slots=True)
class PolicyKey:
    """A policy, such as ``policy/staff-names``: a rule that decides many subjects at once."""

    name: str

    def __str__(self) -> str:
        """The key as written."""
        return f"{_POLICY}{self.name}"


type DataKey = TableKey | ColumnKey | PathKey
"""A key for something in the source's data."""

type SubjectKey = (
    SourceKey | TableKey | ColumnKey | PathKey | SizeKey | CodeKey | PatternKey | PolicyKey
)
"""Any subject a survey can hold events about."""


def normal_path(text: str) -> str:
    """A JSON path in its normal form, so two spellings of one path make one key.

    ``.*`` and ``[*]`` are the same step, every member or element, so both
    become ``[*]``. Rendering writes a path as the spec file spells it.
    """
    try:
        steps = parse_path(text)
    except PathError as error:
        raise SubjectKeyError(str(error)) from error
    written = ["$"]
    for step in steps:
        match step:
            case Member(name=name) if _MEMBER.match(name):
                written.append(f".{name}")
            case Member(name=name) if '"' not in name:
                written.append(f'["{name}"]')
            case Member(name=name):
                message = f"JSON path {text!r} names a member with a double quote, {name!r}"
                raise SubjectKeyError(message)
            case Element(position=position):
                written.append(f"[{position}]")
            case _:
                written.append("[*]")
    return "".join(written)


def _parts(text: str) -> tuple[tuple[str, ...], str]:
    """Split dotted, optionally quoted parts off the front of ``text``; return the rest."""
    parts: list[str] = []
    position = 0
    while True:
        if text.startswith('"', position):
            end = position + 1
            piece: list[str] = []
            while True:
                close = text.find('"', end)
                if close < 0:
                    message = f"key {text!r} has an unclosed quote"
                    raise SubjectKeyError(message)
                piece.append(text[end:close])
                if text.startswith('"', close + 1):
                    piece.append('"')
                    end = close + 2
                    continue
                position = close + 1
                break
            parts.append("".join(piece))
        else:
            found = _BARE_RUN.match(text, position)
            if found is None:
                message = f"key {text!r} is not understood at {text[position:]!r}"
                raise SubjectKeyError(message)
            parts.append(found.group())
            position = found.end()
        if text.startswith(".", position):
            position += 1
            continue
        return tuple(parts), text[position:]


def column_key(text: str) -> ColumnKey:
    """Parse a column key, such as ``crm.contacts.email``; its last part is the column."""
    parts, rest = _parts(text)
    if rest or len(parts) < _COLUMN_PARTS:
        message = f"{text!r} is not a column key: write the table's parts, then the column"
        raise SubjectKeyError(message)
    return ColumnKey(TableKey(parts[:-1]), ColumnName(parts[-1]))


def table_key(text: str) -> TableKey:
    """Parse a table key, such as ``crm.contacts``, with however many parts it has."""
    parts, rest = _parts(text)
    if rest:
        message = f"{text!r} is not a table key: write the table's parts, joined with dots"
        raise SubjectKeyError(message)
    return TableKey(parts)


def parse_key(text: str, table_parts: int) -> SubjectKey:
    """Parse a subject key, for a source whose table names have ``table_parts`` parts."""
    prefixed = _prefixed(text)
    if prefixed is not None:
        return prefixed
    parts, rest = _parts(text)
    if rest.startswith(":"):
        if len(parts) != table_parts + 1:
            message = f"{text!r}: a JSON path follows a column, {table_parts + 1} parts"
            raise SubjectKeyError(message)
        column = ColumnKey(TableKey(parts[:-1]), ColumnName(parts[-1]))
        return PathKey(column, normal_path(rest[1:]))
    if rest:
        message = f"key {text!r} is not understood at {rest!r}"
        raise SubjectKeyError(message)
    if len(parts) == table_parts:
        return TableKey(parts)
    if len(parts) == table_parts + 1:
        return ColumnKey(TableKey(parts[:-1]), ColumnName(parts[-1]))
    message = (
        f"key {text!r} has {len(parts)} parts; a table has {table_parts}"
        f" and a column {table_parts + 1}"
    )
    raise SubjectKeyError(message)


def _prefixed(text: str) -> SubjectKey | None:
    """A key that starts with its kind, such as ``size/qa``; None for a data key."""
    if text.startswith(_SOURCE):
        return SourceKey(SourceName(_named("source", text[len(_SOURCE) :])))
    if text.startswith(_SIZE):
        return SizeKey(_named("size", text[len(_SIZE) :]))
    if text.startswith(_PATTERN):
        return PatternKey(text[len(_PATTERN) :])
    if text.startswith(_POLICY):
        return PolicyKey(_named("policy", text[len(_POLICY) :]))
    if text.startswith("code/"):
        found = _CODE.match(text)
        if found is None:
            message = f"code key {text!r} must be code/<name>@<revision>"
            raise SubjectKeyError(message)
        return CodeKey(found["name"], found["revision"])
    return None


def _named(kind: str, name: str) -> str:
    try:
        return check_name(kind, name)
    except ValueError as error:
        raise SubjectKeyError(str(error)) from error


def parent(key: SubjectKey) -> SubjectKey | None:
    """The key ``key`` sits inside: a column's table, a path's column; otherwise None."""
    match key:
        case ColumnKey(table=table):
            return table
        case PathKey(column=column):
            return column
        case _:
            return None


def with_parent(key: SubjectKey, outer: SubjectKey) -> SubjectKey:
    """``key`` moved inside ``outer``, which must be the same kind as its parent."""
    match key, outer:
        case ColumnKey(column=column), TableKey():
            return ColumnKey(outer, column)
        case PathKey(path=path), ColumnKey():
            return PathKey(outer, path)
        case _:
            message = f"{key} cannot sit inside {outer}"
            raise SubjectKeyError(message)


def rebase(key: SubjectKey, old: SubjectKey, new: SubjectKey) -> SubjectKey:
    """``key`` with ``old`` replaced by ``new``, where ``old`` is ``key`` or contains it."""
    if key == old:
        return new
    outer = parent(key)
    if outer is None:
        return key
    moved = rebase(outer, old, new)
    return key if moved == outer else with_parent(key, moved)
