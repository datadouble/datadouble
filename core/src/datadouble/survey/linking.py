# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Which column refers to which table, and what a child row is to its parent.

A database declares some of its references and an application knows the rest.
This module finds the ones a name gives away, and asks a judge model about
them. It is pure: :mod:`datadouble.survey.connecting` measures what it
suggests on the source and records the result.

**Candidates.** ``customer_id`` suggests ``customers``, and so does
``billing_customer_id``. A pair such as ``subject_type`` and ``subject_id`` is
polymorphic: the type column names the parent, so its distinct values are
matched to tables (``Order`` and ``Shop::Order`` to ``orders``).

**Ties.** A reference says two rows are connected, not whether a copy of the
parent needs the child. :class:`~datadouble.survey.model.Tie` says that: an
order's items are part of it, an audit row is a record about it, and a page
that names its last editor merely mentions them. Names settle a few
(:func:`tie_of`), and the judge says the rest (:func:`question`), from table
and column names, types and counts. It never gets a value of the source's rows.
"""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from datadouble.catalog import Column, ColumnKind, Table
from datadouble.names import ColumnName, TableName
from datadouble.survey.model import Tie

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_LOG = re.compile(r"(^|_)(logs?|audits?|history|histories|versions?|changelogs?)$")
_MENTION = re.compile(
    r"(^|_)(created|updated|modified|deleted|changed|edited|approved|rejected|reviewed|closed"
    r"|resolved|verified|published|uploaded|imported|cancell?ed)_by(_(id|user_id))?$"
    r"|^(creator|updater|editor|approver|modifier|reviewer|deleter)_id$"
)
_NOT_A_NAME = re.compile(r"[^a-z0-9]+")
_CLASS = re.compile(r"(?P<modules>(?:[A-Za-z_]\w*(?:::|\\|\.))*)[A-Za-z_][\w-]*", re.ASCII)
"""A class or table name, perhaps with its modules: the whole of a type column's value."""

SURE: Final = 0.95
"""The share of sampled values a parent must hold for a name alone to make a reference."""
LIKELY: Final = 0.8
"""The share that is enough when the judge says the reference is real: a source can hold
rows whose parents are gone."""
_COLUMNS: Final = 60
"""Columns of a table the judge is shown, its own first and the parents' cut shorter."""
_PARENT_COLUMNS: Final = 15
MAX_GUESSES: Final = 20
"""Columns whose parent the judge may guess in one table."""
_CANDIDATES: Final = 3
"""The most parents a column's name suggests, since each costs the source a query."""


def words(name: str) -> str:
    r"""A name in lower case, its words joined by underscores: ``customerId`` as ``customer_id``.

    A class name's modules go: ``Shop::OrderItem`` and ``App\OrderItem`` are ``order_item``.
    """
    last = re.split(r"::|[\\/.]", name.strip())[-1]
    return _NOT_A_NAME.sub("_", _CAMEL.sub("_", last).lower()).strip("_")


def _plurals(noun: str) -> tuple[str, ...]:
    found = (noun, f"{noun}s", f"{noun}es")
    return (*found, f"{noun[:-1]}ies") if noun.endswith("y") else found


@dataclass(frozen=True, slots=True)
class Parent:
    """A column a reference may point at: a table's whole primary key."""

    table: TableName
    key: ColumnName


@dataclass(frozen=True, slots=True)
class Pair:
    """A polymorphic reference: a column of keys, and the column that names each key's table."""

    type: ColumnName
    column: ColumnName


class Tables:
    """The tables a reference may point at, by name: those with a primary key of one column."""

    def __init__(self, tables: Iterable[Table]) -> None:
        """Index ``tables``."""
        self._by_name: dict[str, list[tuple[Table, Column]]] = {}
        self._by_key: dict[str, list[tuple[Table, Column]]] = {}
        self.parents: dict[str, Parent] = {}
        """Every table that can be a parent, by its full name."""
        for table in tables:
            key = table.column(table.primary_key[0]) if len(table.primary_key) == 1 else None
            if key is None:
                continue
            self.parents[str(table.name)] = Parent(table.name, key.name)
            self._by_name.setdefault(words(table.name.name), []).append((table, key))
            if key.name.lower() != "id":
                self._by_key.setdefault(words(key.name), []).append((table, key))

    def _named(self, noun: str) -> list[tuple[Table, Column]]:
        return [found for plural in _plurals(noun) for found in self._by_name.get(plural, [])]

    def of(self, table: Table, column: Column) -> tuple[Parent, ...]:
        """The parents a column's name suggests, whose keys are of its kind.

        The whole name first, then with words taken off its front, so
        ``billing_customer_id`` suggests ``customers`` unless a table is
        called ``billing_customers``. ``parent_id`` suggests the table itself,
        beside any table called ``parents``.
        """
        name = words(column.name)
        if not _is_reference(table, column):
            return ()
        parts = re.sub(r"_?id$", "", name).split("_")
        itself = parts[0] == "parent" and "_".join(parts[1:]) in {"", *_singulars(table)}
        found: list[Parent] = []
        for start in range(len(parts)):
            named = self._named("_".join(parts[start:]))
            if named:
                found += _nearest(table, column, named)
                break
        own = self.parents.get(str(table.name))
        key = None if own is None else table.column(own.key)
        if itself and own is not None and key is not None and key.kind is column.kind:
            found.append(own)
        found += _nearest(table, column, self._by_key.get(name, []))
        others = dict.fromkeys(parent for parent in found if itself or parent.table != table.name)
        return tuple(others)[:_CANDIDATES]

    def typed(self, table: Table, column: Column, value: str) -> Parent | None:
        """The parent a type column's value names, or None when it names none, or several."""
        found = set(_nearest(table, column, self._named(words(value))))
        return found.pop() if len(found) == 1 else None


_FRAMEWORKS: Final = frozenset({"app", "models", "entity", "entities"})
"""Modules that web frameworks put every model in."""


def safe_types(named: Mapping[str, Parent], schema: Iterable[str]) -> frozenset[str]:
    r"""The type values that are safe to write down, of those that name a parent.

    All of a value must be a name. Nothing in the schema vouches for a module,
    as in ``Shop::Order``, unless it is called as the database or the schema
    is, frameworks call it that (``App\Models``), or two different tables are
    named with it.
    """
    known = {words(part) for part in schema} | _FRAMEWORKS
    modules: dict[str, str] = {}
    sharing: dict[str, set[Parent]] = {}
    for value, parent in named.items():
        found = _CLASS.fullmatch(value)
        if found is not None:
            modules[value] = found["modules"]
            sharing.setdefault(found["modules"], set()).add(parent)
    return frozenset(
        value
        for value, module in modules.items()
        if len(sharing[module]) > 1
        or all(words(part) in known for part in re.split(r"::|[\\.]", module) if part)
    )


def _singulars(table: Table) -> tuple[str, ...]:
    """What one row of ``table`` may be called: ``category`` for ``categories``."""
    name = words(table.name.name)
    return (
        name,
        *((name[:-1],) if name.endswith("s") else ()),
        *((name[:-2],) if name.endswith("es") else ()),
        *((f"{name[:-3]}y",) if name.endswith("ies") else ()),
    )


def _nearest(table: Table, column: Column, found: Iterable[tuple[Table, Column]]) -> list[Parent]:
    """The parents of a column's kind in the table's own schema, or else the only one elsewhere.

    Databases that keep a schema per tenant have every table many times over,
    and a name alone can't choose between other schemas.
    """
    parents = [Parent(parent.name, key.name) for parent, key in found if key.kind is column.kind]
    own = [each for each in parents if each.table.parts[:-1] == table.name.parts[:-1]]
    return own or (parents if len(parents) == 1 else [])


def _is_reference(table: Table, column: Column) -> bool:
    """Whether a column's name says it holds a key, other than its own table's."""
    name = words(column.name)
    own = table.primary_key == (column.name,)
    return not own and name != "id" and name.endswith("id") and name not in _NOT_KEYS


_NOT_KEYS = frozenset(
    {"uuid", "guid", "paid", "valid", "void", "invalid", "bid", "grid", "android"}
)
"""Names that end in ``id`` and hold no key of another table."""


def pairs(table: Table) -> tuple[Pair, ...]:
    """The polymorphic pairs of ``table``: a text ``x_type`` beside an ``x_id``."""
    named = {words(column.name): column for column in table.columns}
    found: list[Pair] = []
    for name, column in named.items():
        if column.kind is ColumnKind.TEXT and name.endswith("_type"):
            other = named.get(f"{name.removesuffix('_type')}_id")
            if other is not None:
                found.append(Pair(column.name, other.name))
    return tuple(found)


def declared(table: Table) -> frozenset[ColumnName]:
    """The columns of ``table`` that are part of a declared foreign key."""
    return frozenset(column for key in table.foreign_keys for column in key.columns)


def undeclared(table: Table, typed: Collection[ColumnName] = ()) -> tuple[Column, ...]:
    """Columns whose names say they refer to something no foreign key says.

    ``typed`` are the columns a type column was found to name the tables of.
    """
    known = declared(table) | set(typed)
    return tuple(
        column
        for column in table.columns
        if column.name not in known and _is_reference(table, column)
    )


def asks(table: Table) -> bool:
    """Whether ``table`` refers to anything, as far as the catalog and its names say."""
    return bool(table.foreign_keys or undeclared(table))


def tie_of(table: str, column: str) -> Tie | None:
    """What a reference's names alone say a child row is to its parent; None when they don't."""
    if _LOG.search(words(table)):
        return Tie.RECORD
    if _MENTION.search(words(column)):
        return Tie.MENTION
    return None


# What the judge reads and answers


@dataclass(frozen=True, slots=True)
class Link:
    """A reference to weigh: what measured it, or that the schema declares it."""

    column: ColumnName
    parent: Parent
    checked: int = 0
    matched: int = 0
    declared: bool = False
    accepted: bool = False
    """Whether an accepted decision says so, so it is no longer a guess."""
    confirmed: bool = False
    """Whether somebody stands behind that decision, and not the survey alone."""
    failed: bool = False
    """Whether the source couldn't check its values, which says nothing of what they are."""
    when: str | None = None
    """The condition that picks a polymorphic column's rows for this parent."""

    @property
    def share(self) -> float:
        """The share of the sampled values the parent holds."""
        return self.matched / self.checked if self.checked else 0.0


@dataclass(frozen=True, slots=True)
class Weighed:
    """What the judge says of a reference: what the child is to the parent, and why."""

    tie: Tie
    reason: str | None = None


PROMPT: Final = """\
You help decide what a small copy of a production database needs. A copy starts from a few rows
of a core table, always takes the rows they refer to, and may also take the rows that refer to
them. You are given one table: its columns, the tables it refers to, and how many sampled values
of each column the other table holds. You see names, types and counts, never the data.

For each entry of "references", say what a row of the table is to the row it refers to:

- "part": the parent is not complete without it. An order's items, a customer's orders, a user's
  profile, the comments on a post. Someone testing the parent expects to find these.
- "record": it only tells what happened to the parent, and nothing in the product reads it back as
  part of the parent: audit rows, logs, delivery attempts, view counts, old versions, job runs.
- "mention": the row belongs to something else and merely names the parent: who created, approved
  or last edited it, the recipient of someone else's message, a lookup such as a country or status.
- "none": the column does not refer to that table. The match is a coincidence. Any small number is
  a key of any large table, so a high match alone proves nothing. Judge by the names.

"declared": true means the database enforces the reference, and "accepted": true that someone
who knows the product confirmed it, so never answer "none" for either. An entry without counts
wasn't measured.
A table can have several references. Usually one or two of them own the row ("part") and the
rest are mentions. When a child could make a copy of one parent bring in most of the database,
because its rows also belong to many other parents, it is a "mention" for all but its owner.

"unmatched" lists columns that look like references but whose names match no table. Where you can
tell from the names which of "tables" one refers to, add it to "guesses" with its tie. Leave out
any you can't tell. They will be measured.

"said" holds what someone who read the application's code wrote about this table's references.
Trust it above the names.

Give each reason in one short sentence about the tables, for a person who knows the product but
not databases.

Answer with one JSON object: {"references": [{"column", "parent", "tie", "reason"}], "guesses":
[{"column", "parent", "tie", "reason"}]}. Answer every entry of "references" once.
"""

_ENTRY: Final[dict[str, JsonValue]] = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "column": {"type": "string"},
            "parent": {"type": "string"},
            "tie": {"type": "string", "enum": [tie.value for tie in Tie]},
            "reason": {"type": "string"},
        },
        "required": ["column", "parent", "tie", "reason"],
    },
}
SCHEMA: Final[Mapping[str, JsonValue]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"references": _ENTRY, "guesses": _ENTRY},
    "required": ["references", "guesses"],
}


def _columns(table: Table, most: int) -> list[JsonValue]:
    return [f"{column.name} {column.type}" for column in table.columns[:most]]


def question(
    table: Table,
    links: Sequence[Link],
    unmatched: Sequence[ColumnName],
    tables: Mapping[str, Table],
    said: Sequence[str],
) -> dict[str, JsonValue]:
    """What the judge is asked about ``table``: names, types and counts, never a value.

    ``tables`` holds every table by its full name. Their names are listed
    only when a column's parent has to be guessed.
    """
    parents = sorted({str(link.parent.table) for link in links})
    names: list[JsonValue] = [*sorted(tables)]
    asked: dict[str, JsonValue] = {
        "table": str(table.name),
        "columns": _columns(table, _COLUMNS),
        "references": [
            {
                "column": link.column,
                "parent": str(link.parent.table),
                **({"declared": True} if link.declared else {}),
                **({"accepted": True} if link.confirmed else {}),
                **(
                    {"values_checked": link.checked, "values_matched": link.matched}
                    if link.checked
                    else {}
                ),
            }
            for link in links
        ],
        "parents": {
            name: _columns(tables[name], _PARENT_COLUMNS) for name in parents if name in tables
        },
    }
    if unmatched:
        asked["unmatched"] = list(unmatched[:MAX_GUESSES])
        asked["tables"] = names
    if said:
        asked["said"] = list(said)
    return asked


class _Said(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    column: str
    parent: str
    tie: Tie
    reason: str = ""


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    references: tuple[_Said, ...] = ()
    guesses: tuple[_Said, ...] = ()


REASON: Final = 500
"""Characters of a judge's reason that are kept."""


def _reason(text: str) -> str | None:
    return " ".join(text.split())[:REASON] or None


@dataclass(frozen=True, slots=True)
class Weighing:
    """The judge's answer about one table, held to what it was asked."""

    ties: Mapping[tuple[ColumnName, str], Weighed]
    """Each reference's tie, by its column and its parent's full name."""
    guesses: tuple[tuple[ColumnName, Parent, Weighed], ...] = ()
    """The parents it guessed for the unmatched columns."""


def weighed(
    answer: object, links: Sequence[Link], unmatched: Sequence[ColumnName], tables: Tables
) -> Weighing | None:
    """The judge's answer, or None when it can't be read.

    An entry about anything it wasn't asked is dropped, and so is a ``none``
    for a reference the database enforces or somebody vouches for.
    """
    try:
        read = _Answer.model_validate(answer)
    except ValidationError:
        return None
    asked = {(link.column, str(link.parent.table)): link for link in links}
    ties: dict[tuple[ColumnName, str], Weighed] = {}
    for said in read.references:
        key = (ColumnName(said.column), said.parent)
        link = asked.get(key)
        known = link is not None and (link.declared or link.confirmed)
        if link is not None and not (known and said.tie is Tie.NONE):
            ties[key] = Weighed(said.tie, _reason(said.reason))
    guesses: dict[ColumnName, tuple[ColumnName, Parent, Weighed]] = {}
    for said in read.guesses:
        parent = tables.parents.get(said.parent)
        column = ColumnName(said.column)
        if parent is not None and column in unmatched and said.tie is not Tie.NONE:
            guesses[column] = (column, parent, Weighed(said.tie, _reason(said.reason)))
    return Weighing(ties, tuple(guesses.values()))


def holds(link: Link, tie: Weighed | None) -> bool:
    """Whether a measured reference is worth proposing.

    With no word from the judge, nearly every sampled value must match. With
    the judge behind it, most must: rows whose parents are gone are common
    where nothing enforces a reference. The judge's word is enough for a type
    that names a table and whose rows weren't among those read, but not for one
    the source couldn't check.
    """
    if tie is not None and tie.tie is Tie.NONE:
        return False
    if link.checked == 0:
        return tie is not None and link.when is not None and not link.failed
    return link.share >= (SURE if tie is None else LIKELY)
