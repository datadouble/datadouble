# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Core tables: the tables the rest of a database descends from, and how to seed a copy from one.

A useful copy starts from the table the rest of the database hangs off, such
as a shop's ``customers``, and follows references down from it. :func:`rank`
finds such tables in a reference graph: tables, their rows and time columns,
and the references between them, each from a child table's column to a
parent table. It is a pure function, so ``datadouble survey`` runs it on what
profiling found, and a refine session runs it again on the survey's facts and
decisions whenever they change (:mod:`datadouble.survey.seeding`).

The ranking works in three steps:

1. **Lookups.** A small table that is rarely written and that two or more
   tables reference, such as ``countries``, would rank first, since almost
   everything descends from it. It is a lookup instead: a copy takes it whole
   (``follow: all``), and the ranking leaves its references out.
2. **Candidates.** A table is a candidate core table when at least one table
   descends from it through child edges, and no other table does it descend
   from, outside a cycle through itself. Candidates rank by the rows of the
   table and everything that descends from it, then by how many tables do.
3. **Roots.** The first candidate is a core table, or root. A lower candidate
   is a root too when what descends from it, and nothing ranked above it,
   holds at least a tenth of every row, as ``vendors`` might beside
   ``customers``.

:func:`estimate` says how big a copy seeded from a root would be, from how
many of the root's rows the seed selects.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from datadouble.names import ColumnName

LOOKUP_CHILDREN = 2
"""A lookup is referenced by at least this many other tables."""
ROOT_SHARE = 0.1
"""A lower candidate is a root when what descends only from it holds this share of rows."""
CANDIDATES = 5
"""Candidates the ranking keeps, best first."""


class CoreRole(StrEnum):
    """Where a table stands in the ranking of core tables."""

    ROOT = "root"
    """A core table: the rest of the database, or a large part of it, descends from it."""
    CANDIDATE = "candidate"
    """A table things descend from, ranked below the roots."""
    LOOKUP = "lookup"
    """A small table, rarely written, that many tables reference: a copy takes it whole."""
    NONE = "none"
    """No longer ranked: a newer ranking left it out."""


class Seeding(StrEnum):
    """How a size seeded from a core table chooses the core table's rows."""

    OWN = "own"
    """By the core table's own time column, such as customers who signed up lately."""
    CHILD = "child"
    """By its busiest time-stamped child, such as customers who ordered lately."""


@dataclass(frozen=True, slots=True)
class Node:
    """One kept table: its rows and bytes, its time column, and whether it is still written."""

    name: str
    rows: int
    bytes: int
    time: ColumnName | None
    recent: bool
    """Whether rows are known to have been written within the last year."""


@dataclass(frozen=True, order=True, slots=True)
class Link:
    """A reference from a child table's column to a parent table."""

    parent: str
    child: str
    column: ColumnName


@dataclass(frozen=True, slots=True)
class Ranked:
    """A table's place in the ranking."""

    table: str
    role: CoreRole
    rank: int | None
    """1 for the best candidate; None for a lookup."""
    tables: int
    """Tables that descend from it through child edges."""
    rows: int
    """Rows of the table and of every table that descends from it; a lookup's own rows."""
    share: float
    """``rows`` as a share of every kept table's rows."""
    referenced_by: int = 0
    """Tables that reference it, for a lookup."""
    down: tuple[Link, ...] = ()
    """The child edges a copy seeded from it follows down, so each row brings its history."""
    busiest: Link | None = None
    """The reference from its largest child table that has a time column, if any."""


def rank(nodes: Sequence[Node], links: Sequence[Link]) -> tuple[Ranked, ...]:
    """The candidate core tables, best first, then the lookups, by name."""
    by_name = {node.name: node for node in nodes}
    kept = sorted(
        {
            link
            for link in links
            if link.child in by_name and link.parent in by_name and link.child != link.parent
        }
    )
    lookups = _lookups(by_name, kept)
    edges = [link for link in kept if link.parent not in lookups and link.child not in lookups]
    below: dict[str, list[Link]] = {}
    above: dict[str, set[str]] = {}
    for link in edges:
        below.setdefault(link.parent, []).append(link)
        above.setdefault(link.child, set()).add(link.parent)
    total = sum(node.rows for node in nodes)
    found: list[tuple[int, int, str, frozenset[str], tuple[Link, ...]]] = []
    for name in sorted(by_name):
        if name in lookups:
            continue
        reached, down = _descendants(name, below)
        if not reached or not above.get(name, set()) <= reached | {name}:
            continue
        rows = sum(by_name[table].rows for table in reached | {name})
        found.append((-rows, -len(reached), name, frozenset(reached), down))
    found.sort()
    ranked: list[Ranked] = []
    covered: set[str] = set()
    for place, (rows, _, name, under, down) in enumerate(found[:CANDIDATES], start=1):
        tree = under | {name}
        fresh = sum(by_name[table].rows for table in tree - covered)
        first = place == 1
        root = first or (bool(under - covered) and fresh >= ROOT_SHARE * total)
        if root:
            covered |= tree
        ranked.append(
            Ranked(
                table=name,
                role=CoreRole.ROOT if root else CoreRole.CANDIDATE,
                rank=place,
                tables=len(under),
                rows=-rows,
                share=_share(-rows, total),
                down=down,
                busiest=_busiest(name, below, by_name),
            )
        )
    for name in sorted(lookups):
        node = by_name[name]
        children = {link.child for link in kept if link.parent == name}
        ranked.append(
            Ranked(
                table=name,
                role=CoreRole.LOOKUP,
                rank=None,
                tables=0,
                rows=node.rows,
                share=_share(node.rows, total),
                referenced_by=len(children),
            )
        )
    return tuple(ranked)


def _share(rows: int, total: int) -> float:
    return 0.0 if total == 0 else round(rows / total, 4)


def _lookups(by_name: Mapping[str, Node], links: Sequence[Link]) -> frozenset[str]:
    """Small tables, not written for a year, that several other tables reference.

    Small means fewer rows than every table that references it.
    """
    children: dict[str, set[str]] = {}
    for link in links:
        children.setdefault(link.parent, set()).add(link.child)
    return frozenset(
        name
        for name, referencing in children.items()
        if len(referencing) >= LOOKUP_CHILDREN
        and not by_name[name].recent
        and all(by_name[name].rows < by_name[child].rows for child in referencing)
    )


def _descendants(
    root: str, below: Mapping[str, Sequence[Link]]
) -> tuple[set[str], tuple[Link, ...]]:
    """Every table below ``root`` through child edges, and those edges, without ``root`` itself."""
    reached: set[str] = set()
    down: set[Link] = set()
    queue = [root]
    while queue:
        table = queue.pop()
        for link in below.get(table, ()):
            if link.child == root:
                continue
            down.add(link)
            if link.child not in reached:
                reached.add(link.child)
                queue.append(link.child)
    return reached, tuple(sorted(down))


def _busiest(
    root: str, below: Mapping[str, Sequence[Link]], by_name: Mapping[str, Node]
) -> Link | None:
    """The reference from the root's largest direct child that has a time column."""
    timed = [
        link
        for link in below.get(root, ())
        if link.child != root and by_name[link.child].time is not None
    ]
    if not timed:
        return None
    return min(timed, key=lambda link: (-by_name[link.child].rows, link.child, link.column))


def estimate(nodes: Sequence[Node], ranked: Ranked, selected: int) -> tuple[int, int]:
    """Rows and bytes of a copy that keeps ``selected`` of the root's rows and their history.

    The root's descendants keep the same share of their rows as the root
    does, as if each root row had as many descendants as any other. Every
    other kept table is copied whole.
    """
    by_name = {node.name: node for node in nodes}
    root = by_name[ranked.table]
    tree = {ranked.table} | {link.child for link in ranked.down}
    share = 1.0 if root.rows == 0 else min(1.0, selected / root.rows)
    rows = size = 0
    for node in nodes:
        kept = share if node.name in tree else 1.0
        rows += round(node.rows * kept)
        size += round(node.bytes * kept)
    return rows, size


def expected_parents(parents: int, children: int) -> int:
    """How many of ``parents`` rows ``children`` rows reference, if each picks one at random.

    The estimate when nothing counted them.
    """
    if parents == 0:
        return 0
    return round(parents * (1 - math.exp(-children / parents)))
