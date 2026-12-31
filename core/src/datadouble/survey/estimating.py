# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""How big each table of a size would be, worked out from counts the survey already has.

A person choosing a size's rules needs to see where its bytes go while they
edit the rules, so an estimate can't query the source. :func:`estimate` is a
pure function of three things: the tables with their rows and bytes, the
references between them, and a size's rules. It follows the rules as a build
does (:mod:`datadouble.subset`), with a share of each table's rows in place of
the rows themselves:

- A **seed** picks the rows its condition matches (:func:`picked`).
- A **child reference** the size follows brings each chosen parent's children,
  as many as the average parent has. So the child keeps the share of its rows
  that the parent keeps.
- A **parent reference** is always followed, unless it has a fallback. The
  chosen child rows bring in the parents they name, each picking one at random
  (:func:`datadouble.survey.roots.expected_parents`), unless profiling counted
  them.
- ``follow: all`` copies the whole parent, and ``on_missing: drop`` leaves out
  the child rows whose parent isn't chosen, with everything they would bring.
- A table none of these reach follows ``subset.unselected``.

References can form cycles, so the shares are worked out again and again until
they settle, at most :data:`ROUNDS` times.

**Rows that hang from the same row are taken to refer to each other.** A shop's
``order_items`` may name both an order and its customer. A size that follows
both down from ``customers`` has the customer of every item it copies already.
Taking the items' customers at random would bring in a new customer for almost
every item, then their orders and items, and end at the whole database. So a
parent reference brings in nothing when its parent hangs from the row its
child rows came down from, or from a row above that one. Where such rows do
refer to somebody else's, the estimate is too low, so it never calls a table
counted that rests on this.

It holds for one reference between two tables only. A message's sender and its
recipient are two people: a size that follows the sender down has the sender of
each message already, and the recipients come in as strangers.

Bytes are the table's bytes on the source times the share of its rows, less
what shortening its text saves, as if
every row were as large as the average one.
"""

import dataclasses
import heapq
import math
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from datadouble.names import ColumnName
from datadouble.spec import Unselected
from datadouble.subset import EdgeMode
from datadouble.survey.model import Disposition
from datadouble.survey.roots import expected_parents

ROUNDS = 50
"""How many times the shares are worked out before the estimate stops waiting for them to settle."""
SETTLED = 0.01
"""The shares have settled when none grew by more than this part of itself in a round."""
TREE_SHARE = 0.5
"""The share of a table's rows taken to name another row of the same table, when nothing sampled
the column. Some row has to be at the top, so it can't be every row."""

_EVERY = re.compile(r"(?i)^\s*(true|1\s*=\s*1)\s*$")
_NONE = re.compile(r"(?i)^\s*(false|1\s*=\s*0)\s*$")
_WINDOW = re.compile(
    r"(?i)(?<![\w.])\d+(?=\s*'?\s*,?\s*'?days?\b)"
    r"|(?<=[(,\s-])\d+(?=\s*,)"
)
_DATEADD = re.compile(r"(?i)\bdateadd\s*\(\s*(?:day|dd|d)\s*,[\s-]*$")


class Certainty(StrEnum):
    """How sure a number is."""

    COUNTED = "counted"
    """The source counted it, or a rule says it is none."""
    ESTIMATED = "estimated"
    """Worked out from the engine's statistics and counts the survey has."""
    GUESS = "guess"
    """Rests on something nobody counted, such as a condition's share of its table."""
    UNKNOWN = "unknown"
    """The survey has no size for the table, so there is no number."""


class Why(StrEnum):
    """What gives a table the rows it has in a size."""

    WHOLE = "whole"
    """Its seed takes every row, or a reference to it has ``follow: all``."""
    CONDITION = "condition"
    """The rows its seed's condition picks."""
    PARENT = "parent"
    """Rows of a child table refer to these, and a copy takes every parent."""
    CHILD = "child"
    """They refer to chosen rows of a parent table, along a reference the size follows down."""
    UNSELECTED = "unselected"
    """No seed or reference selects its rows, so ``subset.unselected`` says what happens."""
    EMPTY = "empty"
    """It is copied without rows."""
    LEFT_OUT = "left_out"
    """It isn't copied."""


@dataclass(frozen=True, slots=True)
class Counted:
    """A count the survey recorded of the rows that match a condition."""

    condition: str
    rows: int
    estimated: bool = False


@dataclass(frozen=True, slots=True)
class Table:
    """One table of the source, as the survey knows it."""

    name: str
    rows: int | None
    """None when the survey has no statistics for it, which is not the same as no rows."""
    bytes: int | None
    exact: bool = False
    """Whether ``rows`` was counted, not read from the engine's statistics."""
    disposition: Disposition = Disposition.KEEP
    counts: tuple[Counted, ...] = ()
    kept: float = 1.0
    """The share of its rows' bytes a copy keeps, less than 1 when it shortens text."""
    shortened: tuple[ColumnName, ...] = ()
    """The columns ``kept`` leaves text out of."""
    unmeasured: tuple[ColumnName, ...] = ()
    """The columns a copy shortens by an amount nobody measured, which count at full length."""


@dataclass(frozen=True, order=True, slots=True)
class Reference:
    """A reference from a child table's column to a parent table."""

    parent: str
    child: str
    column: ColumnName


@dataclass(frozen=True, slots=True)
class Detail:
    """What is known of a reference besides its ends."""

    filled: float | None = None
    """The share of the child's rows whose column holds a value; None when nothing sampled it."""
    parents: int = 1
    """How many tables the column refers to, each for rows of its own condition."""
    conditional: bool = False
    """Whether only the child rows that match a condition refer to the parent."""


@dataclass(frozen=True, slots=True)
class Graph:
    """The source's tables and the references between them."""

    tables: Mapping[str, Table]
    references: Mapping[Reference, Detail]
    parents: Mapping[tuple[Reference, str], Counted] = field(
        default_factory=dict[tuple[Reference, str], Counted]
    )
    """The parents counted for the child rows that match a condition, by both."""


@dataclass(frozen=True, slots=True)
class Size:
    """A size's rules, merged over those of the sizes it extends."""

    seeds: Mapping[str, str]
    """Each seeded table's condition, with globs already matched to tables."""
    follow: frozenset[Reference] = frozenset()
    """The references followed down, from a parent's rows to its children."""
    modes: Mapping[Reference, EdgeMode] = field(default_factory=dict[Reference, EdgeMode])
    """What ``subset.edges`` says of a reference; one not here brings its parents in."""
    unselected: Unselected = Unselected.FAIL

    def without(self, reference: Reference) -> "Size":
        """The same size, but not following ``reference`` down."""
        return dataclasses.replace(self, follow=self.follow - {reference})


@dataclass(frozen=True, slots=True)
class Reason:
    """One thing that gives a table rows in a size."""

    why: Why
    rows: int | None
    """The rows it gives by itself. Several may give the same rows, so they can add up to more
    than the table's."""
    reference: Reference | None = None


@dataclass(frozen=True, slots=True)
class TableEstimate:
    """One table of a size."""

    table: str
    rows: int | None
    bytes: int | None
    full_rows: int | None
    full_bytes: int | None
    certainty: Certainty
    reasons: tuple[Reason, ...]
    """Why it has its rows: the reason that gives the most first. Never empty."""
    condition: str | None = None
    """Its seed's condition, if it has one."""
    basis: str | None = None
    """What a guessed condition was judged by, in words."""
    needs_fallback: tuple[Reference, ...] = ()
    """References that would each need a fallback if the table were copied without rows."""
    dropped: tuple[Reference, ...] = ()
    """Its references with ``on_missing: drop`` that leave out some of the rows it would have."""
    shortened: tuple[ColumnName, ...] = ()
    """Its columns whose shortening ``bytes`` counts."""
    unmeasured: tuple[ColumnName, ...] = ()
    """Its shortened columns that ``bytes`` counts at full length, since nobody measured them."""

    @property
    def why(self) -> Why:
        """The reason that gives it the most rows."""
        return self.reasons[0].why


@dataclass(frozen=True, slots=True)
class Estimate:
    """Every table of a size, the largest first, and their totals."""

    tables: tuple[TableEstimate, ...]
    rows: int
    bytes: int
    """The total of the tables with a known size; see ``unknown``."""
    full_rows: int
    full_bytes: int
    unknown: tuple[str, ...]
    """Tables whose bytes are in no total, since the survey has no size for them."""

    def of(self, table: str) -> TableEstimate:
        """One table's estimate."""
        return next(each for each in self.tables if each.table == table)


# What a condition picks


@dataclass(frozen=True, slots=True)
class Picked:
    """The share of a table's rows that a condition picks."""

    share: float
    certainty: Certainty
    basis: str | None = None


def _sized(table: Table) -> Table:
    """``table`` with at least as many rows as the most a condition of it was counted to match.

    An engine's statistics can be old, or missing, where a count was made
    since. Its bytes grow with its rows. Bytes for a table that had no rows
    say nothing about the size of a row, so they become unknown.
    """
    most = max((count.rows for count in table.counts), default=0)
    if most <= (table.rows or 0):
        return table
    size = table.bytes
    if size is not None and table.rows is not None:
        size = round(size * most / table.rows) if table.rows else None
    return dataclasses.replace(table, rows=most, bytes=size, exact=False)


def picked(condition: str, table: Table) -> Picked:
    """The share of ``table`` that ``condition`` picks, by the closest thing the survey recorded.

    A condition nobody counted has no known share, so what this gives for one
    is a guess, and its ``basis`` says what it was judged by.
    """
    table = _sized(table)
    if _EVERY.match(condition):
        return Picked(1.0, Certainty.ESTIMATED)
    if _NONE.match(condition):
        return Picked(0.0, Certainty.COUNTED)
    if table.rows == 0:
        return Picked(0.0, Certainty.ESTIMATED)
    if table.rows is None:
        return Picked(1.0, Certainty.GUESS, "the survey has no size for the table")
    wanted = condition.strip()
    # The last count of a condition is the newest.
    for count in reversed(table.counts):
        if count.condition.strip() == wanted:
            sure = Certainty.ESTIMATED if count.estimated else Certainty.COUNTED
            return Picked(min(1.0, count.rows / table.rows), sure)
    return _guessed(wanted, table.counts, table.rows)


def _guessed(condition: str, counts: Sequence[Counted], full: int) -> Picked:
    """The share of ``full`` rows that a condition nobody counted may pick.

    When the survey counted the same condition for other numbers of days, the
    rows are read off a straight line between those counts. A window is the
    commonest condition a size has, profiling counts several, and changing the
    window is the commonest edit. With nothing like it recorded, the guess is
    every row. That is too high, on purpose: the table stays near the top of
    the list with a mark on it, where a person sees that nobody knows. A small
    guess would hide it.
    """
    windows = _windows(condition, counts)
    if windows is None:
        return Picked(1.0, Certainty.GUESS, "nobody counted this condition, so it is every row")
    days, known = windows
    rows = _between(days, known)
    near = min(known, key=lambda each: (abs(each - days), each))
    basis = f"nobody counted {days} days, so it is judged by the count for {near} days"
    return Picked(min(1.0, rows / full), Certainty.GUESS, basis)


def _windows(condition: str, counts: Iterable[Counted]) -> tuple[int, dict[int, int]] | None:
    """The days ``condition`` looks back, and the rows counted for other numbers of days.

    Two conditions are the same window when their text differs in one number of
    days only, whatever the engine's way to write one. Any other number, such
    as a tenant's, has to be the same in both.
    """
    shape, numbers = _shape(condition)
    found: dict[int, dict[int, int]] = {}
    for count in counts:
        other, theirs = _shape(count.condition.strip())
        if other != shape:
            continue
        pairs = zip(numbers, theirs, strict=True)
        differ = [(at, their) for at, (ours, their) in enumerate(pairs) if ours != their]
        if len(differ) == 1:
            at, days = differ[0]
            found.setdefault(at, {})[days] = count.rows
    if not found:
        return None
    at, known = max(found.items(), key=lambda each: len(each[1]))
    return numbers[at], known


def _shape(condition: str) -> tuple[str, list[int]]:
    """A condition with its numbers of days taken out, and those numbers.

    A number of days stands before the word, as in ``INTERVAL 30 DAY``,
    ``interval '30 days'`` and ``INTERVAL '30' DAY``, or is the second thing
    given to ``DATEADD(day, -30, ...)``.
    """
    days: list[int] = []

    def take(found: re.Match[str]) -> str:
        before, after = condition[: found.start()], condition[found.end() :]
        if after.lstrip().startswith(",") and not (
            _DATEADD.search(before) or re.match(r"(?i)\s*,\s*'days?\b", after)
        ):
            return found.group()
        days.append(int(found.group()))
        return "#"

    return _WINDOW.sub(take, condition), days


def _between(days: int, known: Mapping[int, int]) -> float:
    """The rows of ``days`` days, on a line through no rows for no days and each known count.

    Past the longest window counted, the rows go on at that window's average a day.
    """
    before, rows = 0, 0
    for at, counted in sorted(known.items()):
        if days < at:
            return rows + (counted - rows) * (days - before) / (at - before)
        before, rows = at, counted
    return rows * days / before if before else rows


# The size


def estimate(graph: Graph, size: Size) -> Estimate:
    """What each table of ``graph`` holds in ``size``, and the size's totals.

    To see what one followed reference costs, compare it with the estimate of
    ``size.without(reference)``.
    """
    run = _Run(graph, size)
    run.settle()
    guesses = run.guesses()
    assumed = run.assumed()
    found = [
        run.result(table, guess=name in guesses, assumed=name in assumed)
        for name, table in run.tables.items()
    ]
    found.sort(key=lambda each: (-(each.bytes or 0), -(each.rows or 0), each.table))
    return Estimate(
        tables=tuple(found),
        rows=sum(each.rows or 0 for each in found),
        bytes=sum(each.bytes or 0 for each in found),
        full_rows=sum(each.full_rows or 0 for each in found),
        full_bytes=sum(each.full_bytes or 0 for each in found),
        unknown=tuple(sorted(each.table for each in found if each.bytes is None)),
    )


def _either(shares: Iterable[float]) -> float:
    """The share that at least one of several independent choices takes."""
    left = 1.0
    for share in shares:
        left *= 1.0 - share
    return 1.0 - left


_ALL_BUT_ROUNDING = 1.0 - 1e-9
"""A share of rows under this one leaves some out; the rest is arithmetic's rounding."""

_PULLS_PARENTS = frozenset({EdgeMode.FOLLOW, EdgeMode.ALL})
"""The modes under which a chosen child row brings in its parent rows."""


def _by(
    references: Iterable[Reference], end: Callable[[Reference], str]
) -> dict[str, list[Reference]]:
    """``references`` by the table at one of their ends."""
    found: dict[str, list[Reference]] = {}
    for each in references:
        found.setdefault(end(each), []).append(each)
    return found


def _spread(
    found: Iterable[str], feeds: Mapping[str, set[str]], stop: Collection[str] = frozenset()
) -> set[str]:
    """``found`` and every table they feed, and those feed, but for the ones in ``stop``."""
    reached = set(found)
    queue = list(reached)
    while queue:
        fresh = {
            name for name in feeds.get(queue.pop(), ()) if name not in reached and name not in stop
        }
        reached |= fresh
        queue.extend(fresh)
    return reached


type _Ways = dict[Reference, float]
"""The share of a table that came down by each reference its rows came down by."""


class _Run:
    """One estimate being worked out.

    A table's rows are in two kinds of part. Its **base** is what its seed and
    the rows that refer to it choose. The other parts came down from another
    table's base, the part's **origin**, by one last reference, the part's
    **via**: ``down[origin][table][via]`` is the share of ``table`` that comes
    with one whole ``origin``. Parts from different origins are independent
    choices, and so are two references from one table to one other. Rows that
    come down from one origin by way of different tables are the same rows.

    ``on_missing: drop`` makes a table's rows depend on another table's, so
    everything starts from no rows and grows, as a build's selection does.
    """

    def __init__(self, graph: Graph, size: Size) -> None:
        self.tables = {name: _sized(table) for name, table in graph.tables.items()}
        self.short = {name for name, table in graph.tables.items() if self.tables[name] != table}
        """Tables with fewer rows on record than a condition of theirs was counted to match."""
        self.details = graph.references
        self.counted = graph.parents
        self.size = size
        self.keeps = {
            name for name, table in self.tables.items() if table.disposition is Disposition.KEEP
        }
        # What exclude leaves out takes its own references with it.
        self.references = [
            each
            for each in sorted(self.details)
            if each.parent in self.tables
            and each.child in self.tables
            and self.tables[each.child].disposition is not Disposition.EXCLUDE
        ]
        inside = [e for e in self.references if e.parent in self.keeps and e.child in self.keeps]
        self.followed = [each for each in inside if each in size.follow]
        self.below = _by(self.followed, lambda each: each.parent)
        self.above = _by(self.followed, lambda each: each.child)
        self.up = _by(
            (each for each in inside if self.mode(each) is EdgeMode.FOLLOW),
            lambda each: each.parent,
        )
        self.rising = _by((e for found in self.up.values() for e in found), lambda each: each.child)
        self.all: dict[str, Reference] = {
            each.parent: each
            for each in reversed(self.references)
            if self.mode(each) is EdgeMode.ALL and each.parent in self.keeps
        }
        kept = [each for each in self.references if each.child in self.keeps]
        self.drops = _by(
            (e for e in kept if self.mode(e) is EdgeMode.DROP and e.child not in self.all),
            lambda each: each.child,
        )
        self.needing = _by(
            (e for e in kept if e.child != e.parent and self.mode(e) in _PULLS_PARENTS),
            lambda each: each.parent,
        )
        self.seeds = {
            name: picked(condition, self.tables[name])
            for name, condition in size.seeds.items()
            if name in self.keeps
        }
        self.unselected = self.keeps - self.reached(inside)
        self.main: dict[tuple[str, str], Reference] = {}
        """The one of several references between two tables that names the row a child hangs from:
        one the size follows, or else the first."""
        for each in (*reversed(inside), *reversed(self.followed)):
            self.main[each.child, each.parent] = each
        self.place()
        self.referred: dict[str, float] = {}
        """The share of each table that rows of other tables refer to and bring in."""
        self.now: dict[str, float] = {}
        """The share so far of each table that a ``drop`` reference names."""
        self.moving: set[str] = set()
        """Tables whose share was still growing when the rounds ran out."""

    def place(self) -> None:
        """Find which tables hang from which, before any row is chosen."""
        self.down = {name: self.descend(name) for name in sorted(self.below)}
        self.over: dict[str, set[str]] = {}
        """The tables above each one: a chosen row brings in the row of each it hangs from."""
        for name in self.down:
            for table in self.descend(name, pulls=True):
                self.over.setdefault(table, set()).add(name)
        self.beside: dict[tuple[str, bool], set[str]] = {}
        self.origins: dict[str, list[str]] = {}
        for origin, below in self.down.items():
            for table in below:
                self.origins.setdefault(table, []).append(origin)
        self.shrinks = [
            origin for origin, below in self.down.items() if not self.drops.keys().isdisjoint(below)
        ]
        """The origins some of whose rows below are dropped."""
        self.flow = {**self.down, **{origin: {} for origin in self.shrinks}}
        """``down``, less the rows that are dropped on the way."""

    def mode(self, reference: Reference) -> EdgeMode:
        return self.size.modes.get(reference, EdgeMode.FOLLOW)

    def reached(self, inside: Sequence[Reference]) -> set[str]:
        """Tables a seed, ``follow: all`` or a followed reference selects, as a plan finds them."""
        found = {*self.seeds, *self.all}
        beside: dict[str, set[str]] = {}
        for each in inside:
            if self.mode(each) in _PULLS_PARENTS:
                beside.setdefault(each.child, set()).add(each.parent)
        for each in self.followed:
            beside.setdefault(each.parent, set()).add(each.child)
        return _spread(found, beside)

    def refers(self, reference: Reference) -> float:
        """The share of the child's rows that refer to the parent through ``reference``."""
        detail = self.details[reference]
        filled = detail.filled
        if filled is None:
            filled = TREE_SHARE if reference.parent == reference.child else 1.0
        # Nobody counted how a column that names several tables splits between them.
        return filled / detail.parents

    def unsure(self, reference: Reference) -> bool:
        """Whether nobody counted how many of the child's rows refer to the parent."""
        detail = self.details[reference]
        return detail.conditional or detail.filled is None

    def descend(self, origin: str, *, pulls: bool = False, drops: bool = False) -> dict[str, _Ways]:
        """The share of every table below ``origin`` that comes with the whole of it.

        A table that several tables bring takes the one that brings the most
        of it. ``pulls`` goes only by references that bring in parents too, and
        ``drops`` leaves out what is dropped on the way.
        """
        below: dict[str, _Ways] = {}
        most = {origin: 1.0}
        settled: set[str] = set()
        queue = [(-1.0, origin)]
        while queue:
            share, parent = heapq.heappop(queue)
            if parent in settled:
                continue
            settled.add(parent)
            ways: dict[str, _Ways] = {}
            for each in self.below.get(parent, ()):
                if each.child in settled or (pulls and self.mode(each) not in _PULLS_PARENTS):
                    continue
                brought = -share * self.refers(each)
                if drops:
                    brought *= self.kept(each.child, origin, each)
                ways.setdefault(each.child, {})[each] = brought
            for child, found in ways.items():
                brought = _either(found.values())
                if brought > most.get(child, 0.0):
                    most[child] = brought
                    below[child] = found
                    heapq.heappush(queue, (-brought, child))
        return below

    # What is beside what

    def family(self, origin: str, *, itself: bool) -> set[str]:
        """Tables whose rows are chosen with ``origin``'s, whatever else refers to them.

        They are the tables below it, those above it, and what hangs from
        those. For a reference ``itself`` makes, a table above it counts only
        when another table between them brings it in: an item's order brings
        in the customer, so the item's own reference to them adds nobody.
        """
        below = set(self.down.get(origin, ()))
        over = self.over.get(origin, set())
        cousins = {table for each in over for table in self.down[each]}
        if not itself:
            return {origin} | below | over | cousins
        between = {
            table
            for table in over
            for each in over & self.down[table].keys()
            if each not in self.over.get(table, ())
        }
        return below | (cousins - over - {origin}) | between

    def held(self, reference: Reference, origin: str, via: Reference | None) -> float | None:
        """The share of a part's rows that have the parent ``reference`` names beside them.

        None when they name any parent at random. The rows came down by
        ``via``, so they have that parent. Another reference between the same
        two tables names somebody else.
        """
        if reference == via:
            return 1.0
        child, parent = reference.child, reference.parent
        beside_it = via is not None and via.parent == parent
        if beside_it or self.main.get((child, parent)) != reference:
            return None
        key = (origin, child == origin)
        if key not in self.beside:
            self.beside[key] = self.family(origin, itself=child == origin)
        if parent not in self.beside[key]:
            return None
        whole = self.down.get(origin, {}).get(parent)
        if whole is None:
            return 1.0
        # What a drop took from the parents below the same origin isn't beside them any more.
        left = _either(self.flow[origin].get(parent, {}).values())
        return min(1.0, left / _either(whole.values()))

    # Shares

    def base(self, name: str, *, seeded: bool = True) -> float:
        """The share of a table that its seed and the rows that refer to it choose."""
        if name in self.all:
            return 1.0
        if name in self.unselected:
            return 1.0 if self.size.unselected is Unselected.ALL else 0.0
        seed = self.seeds.get(name) if seeded else None
        share = _either([0.0 if seed is None else seed.share, self.referred.get(name, 0.0)])
        own = _either(self.refers(e) for e in self.below.get(name, ()) if e.child == name)
        # A chosen row's children in its own table come too, then theirs: the share x that
        # leaves is x = share + (1 - share) * own * x.
        return share / (1.0 - (1.0 - share) * own) if share else 0.0

    def left(self, reference: Reference, origin: str, via: Reference | None) -> float:
        """The share of a part's rows that a ``drop`` reference leaves in."""
        held = self.held(reference, origin, via)
        there = self.now.get(reference.parent, 0.0) if held is None else held
        return 1.0 - self.refers(reference) * (1.0 - there)

    def kept(self, name: str, origin: str, via: Reference | None) -> float:
        """The share ``on_missing: drop`` leaves of the rows a table has from ``origin``."""
        return math.prod(self.left(each, origin, via) for each in self.drops.get(name, ()))

    def parts(
        self, name: str, *, seeded: bool = True
    ) -> Iterator[tuple[str, Reference | None, float]]:
        """Each part of a table's rows: its origin, its last reference, and its share."""
        yield name, None, self.base(name, seeded=seeded) * self.kept(name, name, None)
        for origin in self.origins.get(name, ()):
            ways = self.flow[origin].get(name)
            if ways:
                share = self.base(origin) * self.kept(origin, origin, None)
                for via, brought in ways.items():
                    yield origin, via, share * brought

    def share(self, name: str) -> float:
        """The share of a table's rows that the size has."""
        if name not in self.keeps:
            return 0.0
        return _either(share for _, _, share in self.parts(name))

    def exact(self, reference: Reference) -> Counted | None:
        """The parents counted for the rows the child's condition picks, when a copy has them all.

        A ``drop`` may leave some of those rows out, and the count can't say whose they were.
        """
        name = reference.child
        shrunk = any(self.held(each, name, None) is None for each in self.drops.get(name, ()))
        if shrunk or self.held(reference, name, None) is not None:
            return None
        return self.counted.get((reference, self.size.seeds.get(name, "")))

    def brings(self, reference: Reference) -> float:
        """The share of the parent that the chosen child rows bring in by themselves."""
        child, parent = self.tables[reference.child], self.tables[reference.parent]
        exact = self.exact(reference) if parent.rows else None
        chosen = _either(
            share
            for origin, via, share in self.parts(child.name, seeded=exact is None)
            if share and self.held(reference, origin, via) is None
        )
        if not chosen and exact is None:
            return 0.0
        if child.rows is None or parent.rows is None:
            return 1.0  # Nothing says how many parents they name, so it could be all of them.
        if parent.rows == 0:
            return 0.0
        referring = round(child.rows * chosen * self.refers(reference))
        found = expected_parents(parent.rows, referring) / parent.rows
        return found if exact is None else _either([found, min(1.0, exact.rows / parent.rows)])

    def settle(self) -> None:
        """Work out what refers to what until the shares stop growing."""
        named = sorted({e.parent for found in self.drops.values() for e in found} & self.keeps)
        for _ in range(ROUNDS):
            self.moving = set()
            for origin in self.shrinks:
                self.flow[origin] = self.descend(origin, drops=True)
            for name in named:
                self.grow(self.now, name, self.share(name))
            for name, references in self.up.items():
                self.grow(self.referred, name, _either(self.brings(each) for each in references))
            if not self.moving:
                return

    def grow(self, shares: dict[str, float], name: str, share: float) -> None:
        """Keep a table's new share, and note whether it is still moving."""
        before = shares.get(name, 0.0)
        if share - before > SETTLED * share:
            self.moving.add(name)
        shares[name] = max(share, before)

    # What the shares say

    def chosen(self, name: str) -> Iterator[tuple[str, Reference | None]]:
        """The parts a table would have rows in, if none were dropped."""
        if self.base(name):
            yield name, None
        for origin in self.origins.get(name, ()):
            if self.base(origin):
                for via in self.down[origin][name]:
                    yield origin, via

    def dropped(self, name: str) -> tuple[Reference, ...]:
        """The ``drop`` references that leave out some of a table's rows."""
        parts = list(self.chosen(name)) if name in self.drops else []
        return tuple(
            each
            for each in self.drops.get(name, ())
            if any(self.left(each, *part) < _ALL_BUT_ROUNDING for part in parts)
        )

    def assumed(self) -> set[str]:
        """Tables whose rows rest on rows of one tree referring to each other, which nobody checked.

        Were that wrong, a table would have more rows, and so would every
        table those rows bring in.
        """
        found: set[str] = set()
        feeds: dict[str, set[str]] = {}
        for name in self.keeps:
            pulls = [each for each in self.rising.get(name, ()) if each.parent != name]
            drops = self.drops.get(name, ())
            above = self.above.get(name, ())
            for each in pulls:
                feeds.setdefault(name, set()).add(each.parent)
            for each in (*drops, *above):
                feeds.setdefault(each.parent, set()).add(name)
            for origin, via in self.chosen(name):
                found |= {
                    each.parent
                    for each in pulls
                    if each != via and self.held(each, origin, via) is not None
                }
                if any(each != via and self.held(each, origin, via) is not None for each in drops):
                    found.add(name)
                # Rows that come down by two ways are taken to be the same rows.
                ways = self.down.get(origin, {})
                if via is not None and any(
                    each not in ways[name] and each.parent in {origin, *ways} for each in above
                ):
                    found.add(name)
        return _spread(found, feeds)

    def guesses(self) -> set[str]:
        """Tables whose rows rest on something nobody counted, theirs or another table's."""
        found = {name for name, seed in self.seeds.items() if seed.certainty is Certainty.GUESS}
        found |= self.moving
        # The most a condition matched is the least its table has, and says no more than that.
        found |= {
            name
            for name in self.short
            if name not in self.seeds or _EVERY.match(self.size.seeds[name])
        }
        feeds: dict[str, set[str]] = {}
        for each, source, fed in self.active():
            feeds.setdefault(source, set()).add(fed)
            unsized = source == each.child and None in {
                self.tables[source].rows,
                self.tables[fed].rows,
            }
            if self.unsure(each) or unsized:
                found.add(fed)
        # A table a rule copies whole rests on nothing else.
        certain = {name for name in self.keeps if self.whole(name)}
        return _spread(found - certain, feeds, certain)

    def active(self) -> Iterator[tuple[Reference, str, str]]:
        """Each reference that decides rows here, the table it reads and the one it feeds."""
        for each in self.followed:
            if self.share(each.parent):
                yield each, each.parent, each.child
        for references in self.up.values():
            for each in references:
                if self.brings(each):
                    yield each, each.child, each.parent
        for name in self.drops:
            for each in self.dropped(name):
                yield each, each.parent, each.child

    def whole(self, name: str) -> bool:
        """Whether a rule copies the whole table, whatever else refers to it."""
        if name in self.short or self.dropped(name):
            return False
        every = self.size.unselected is Unselected.ALL and name in self.unselected
        seed = self.seeds.get(name)
        sure = seed is not None and seed.share >= 1.0 and seed.certainty is not Certainty.GUESS
        return name in self.all or every or sure

    def reasons(self, table: Table) -> tuple[Reason, ...]:
        name = table.name

        def rows(share: float) -> int | None:
            return _part(table.rows, share)

        if table.disposition is Disposition.EXCLUDE:
            return (Reason(Why.LEFT_OUT, 0),)
        if table.disposition is Disposition.STRUCTURE_ONLY:
            return (Reason(Why.EMPTY, 0),)
        if name in self.all:
            return (Reason(Why.WHOLE, table.rows, self.all[name]),)
        if name in self.unselected:
            return (Reason(Why.UNSELECTED, rows(self.base(name))),)
        found: list[tuple[float, Reason]] = []
        seed = self.seeds.get(name)
        if seed is not None:
            if _EVERY.match(self.size.seeds[name]) and not self.dropped(name):
                return (Reason(Why.WHOLE, table.rows),)
            found.append((seed.share, Reason(Why.CONDITION, rows(seed.share))))
        for each in self.above.get(name, ()):
            share = self.share(each.parent) * self.refers(each) * self.kept(name, each.parent, each)
            found.append((share, Reason(Why.CHILD, rows(share), each)))
        for each in self.up.get(name, ()):
            share = self.brings(each)
            found.append((share, Reason(Why.PARENT, rows(share), each)))
        found.sort(key=lambda each: -each[0])
        # A condition that picks no row still says why, beside the references that bring some in.
        given = [reason for share, reason in found if share or reason.reference is None]
        return tuple(given) or (found[0][1],)

    def certainty(self, table: Table, share: float, *, guess: bool, assumed: bool) -> Certainty:
        name = table.name
        if name not in self.keeps or (name in self.unselected and not share):
            return Certainty.COUNTED
        if table.rows is None and table.bytes is None and share:
            return Certainty.UNKNOWN
        if guess:
            return Certainty.GUESS
        if self.whole(name):
            return Certainty.COUNTED if table.exact else Certainty.ESTIMATED
        seed = self.seeds.get(name)
        others = (
            self.referred.get(name)
            or assumed
            or self.dropped(name)
            or any(map(self.base, self.origins.get(name, ())))
            or any(each.child == name for each in self.below.get(name, ()))
        )
        return Certainty.ESTIMATED if seed is None or others else seed.certainty

    def result(self, table: Table, *, guess: bool, assumed: bool) -> TableEstimate:
        name = table.name
        share = self.share(name)
        seed = self.seeds.get(name)
        basis = None if seed is None or name in self.all else seed.basis
        if guess and basis is None and name in self.short:
            basis = f"a count found {table.rows} rows, more than the survey's size for the table"
        return TableEstimate(
            table=name,
            rows=_part(table.rows, share),
            bytes=_part(table.bytes, share * table.kept),
            full_rows=table.rows,
            full_bytes=table.bytes,
            certainty=self.certainty(table, share, guess=guess, assumed=assumed),
            reasons=self.reasons(table),
            condition=self.size.seeds.get(name),
            basis=basis,
            needs_fallback=tuple(self.needing.get(name, ())),
            dropped=self.dropped(name),
            shortened=table.shortened if share else (),
            unmeasured=table.unmeasured if share else (),
        )


def _part(whole: int | None, share: float) -> int | None:
    """``share`` of a number, which is none of it for no share even when nobody knows the number."""
    if whole is None:
        return None if share else 0
    return round(whole * share)
