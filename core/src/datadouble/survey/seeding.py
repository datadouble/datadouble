# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Core tables in a survey: ranking them from its facts, and the sizes seeded from them.

:func:`ranking` reads a survey's reference graph from its facts and decisions,
and ranks it with :func:`datadouble.survey.roots.rank`, the function
``datadouble survey`` ranks what profiling found with:

- A table is in the graph when it has a ``volume`` fact and no accepted
  disposition, of its own or through a table pattern, leaves out its rows.
- A column refers to a parent when its accepted ``relations`` decision says
  so, or, when it has none, when a ``reference`` fact says the schema
  declares it.
- A table's time column is its accepted ``time`` decision's, or else its
  ``time`` fact's.

:func:`core_facts` turns a ranking into a ``core`` fact for each table it
ranks, and :func:`choices` the ways to seed a size from each candidate: by its
own time column, or by its busiest time-stamped child, each with the
``seed`` facts that estimate it per time window. :func:`proposal` makes one of
those a ``sizes`` choice.
"""

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import JsonValue

from datadouble.names import ColumnName, check_name
from datadouble.survey import roots
from datadouble.survey.keys import ColumnKey, SizeKey, TableKey
from datadouble.survey.model import (
    Channel,
    CoreFact,
    Disposition,
    DispositionChoice,
    Down,
    ReferenceFact,
    RelationsChoice,
    SeedFact,
    SizesChoice,
    TimeChoice,
    TimeFact,
    VolumeFact,
)
from datadouble.survey.roots import Seeding
from datadouble.survey.state import State

ALL = "all"
DEFAULT_DAYS = 30
"""A seeded size is proposed at the shortest window of at least this many days."""
"""The size that copies every table whole, which a seeded size extends."""
NO_ROWS = "FALSE"
"""The seed a seeded size gives the core table's other descendants: they get rows only through
the references it follows down."""
_RECENT = dt.timedelta(days=365)
_LEFT_OUT = frozenset({Disposition.EXCLUDE, Disposition.STRUCTURE_ONLY})
_QUOTES = ('"', "`")


@dataclass(frozen=True, slots=True)
class Graph:
    """A survey's reference graph, as :func:`roots.rank` reads it."""

    nodes: tuple[roots.Node, ...]
    links: tuple[roots.Link, ...]
    keys: Mapping[str, TableKey]
    """Each table by the name the graph gives it, which is the name a spec writes."""


def spec_name(key: TableKey) -> str:
    """A table's name as a spec writes it: its parts joined with dots."""
    return ".".join(key.parts)


def _live[F](state: State, key: TableKey | ColumnKey, kind: type[F]) -> list[tuple[int, F]]:
    """The facts of ``kind`` about ``key`` that still hold, oldest first, with their ids."""
    record = state.subjects.get(key)
    found = [
        (seq, fact)
        for seq in (() if record is None else record.facts)
        if state.facts[seq].contradicted is None and isinstance(fact := state.facts[seq].fact, kind)
    ]
    return sorted(found, key=lambda each: each[0])


def time_column(state: State, key: TableKey) -> ColumnName | None:
    """A table's time column: its accepted ``time`` decision's, or else its ``time`` fact's."""
    decision = state.decision(key, Channel.TIME)
    if decision is not None and isinstance(decision.choice, TimeChoice):
        return decision.choice.column
    facts = _live(state, key, TimeFact)
    return facts[-1][1].column if facts else None


def _left_out(state: State, key: TableKey, *, case_sensitive: bool) -> bool:
    decision = state.decision(key, Channel.DISPOSITION)
    if decision is not None and isinstance(decision.choice, DispositionChoice):
        return decision.choice.disposition in _LEFT_OUT
    return state.covering(key, case_sensitive=case_sensitive) is not None


def graph(state: State, *, case_sensitive: bool) -> Graph:
    """The survey's reference graph: its kept tables, and the references between them."""
    nodes: list[roots.Node] = []
    keys: dict[str, TableKey] = {}
    for key in sorted(k for k in state.subjects if isinstance(k, TableKey)):
        volumes = _live(state, key, VolumeFact)
        if not volumes or _left_out(state, key, case_sensitive=case_sensitive):
            continue
        seq, volume = volumes[-1]
        times = _live(state, key, TimeFact)
        newest = times[-1][1].newest if times else None
        moments = [m for m in (volume.written, newest) if m is not None]
        name = spec_name(key)
        keys[name] = key
        nodes.append(
            roots.Node(
                name=name,
                rows=volume.rows or 0,
                bytes=volume.bytes or 0,
                time=time_column(state, key),
                recent=bool(moments) and max(moments) >= state.facts[seq].at - _RECENT,
            )
        )
    return Graph(tuple(nodes), tuple(_links(state, keys)), keys)


def _links(state: State, keys: Mapping[str, TableKey]) -> list[roots.Link]:
    kept = set(keys.values())
    found: list[roots.Link] = []
    for subject in state.subjects:
        if not isinstance(subject, ColumnKey) or subject.table not in kept:
            continue
        decision = state.decision(subject, Channel.RELATIONS)
        parents: list[TableKey]
        if decision is not None and isinstance(decision.choice, RelationsChoice):
            parent = decision.choice.parent
            parents = [] if parent is None else [parent.table]
        else:
            parents = [
                fact.parent.table
                for _, fact in _live(state, subject, ReferenceFact)
                if fact.declared
            ]
        found.extend(
            roots.Link(
                parent=spec_name(parent), child=spec_name(subject.table), column=subject.column
            )
            for parent in parents
            if parent in kept
        )
    return found


def ranking(state: State, *, case_sensitive: bool) -> tuple[Graph, tuple[roots.Ranked, ...]]:
    """The survey's graph, and its tables ranked as core tables."""
    found = graph(state, case_sensitive=case_sensitive)
    return found, roots.rank(found.nodes, found.links)


def core_facts(found: Graph, ranked: Sequence[roots.Ranked]) -> dict[TableKey, CoreFact]:
    """A ``core`` fact for each table the ranking ranks."""
    keys = found.keys
    return {
        keys[each.table]: CoreFact(
            role=each.role,
            rank=each.rank,
            tables=each.tables,
            rows=each.rows,
            share=each.share,
            referenced_by=each.referenced_by,
            down=tuple(
                Down(parent=keys[link.parent], child=ColumnKey(keys[link.child], link.column))
                for link in each.down
            ),
            busiest=None
            if each.busiest is None
            else ColumnKey(keys[each.busiest.child], each.busiest.column),
        )
        for each in ranked
    }


def held(state: State) -> dict[TableKey, tuple[int, CoreFact]]:
    """Each table's ``core`` fact that still holds, with its id."""
    found: dict[TableKey, tuple[int, CoreFact]] = {}
    for key in state.subjects:
        if isinstance(key, TableKey):
            facts = _live(state, key, CoreFact)
            if facts:
                found[key] = facts[-1]
    return found


def changed(state: State, *, case_sensitive: bool) -> dict[TableKey, CoreFact]:
    """The ``core`` facts a ranking now gives that differ from those that hold.

    A table whose fact ranks it no longer gets one with the role ``none``.
    Nothing when the survey has never ranked its tables.
    """
    before = held(state)
    if not before:
        return {}
    found, ranked = ranking(state, case_sensitive=case_sensitive)
    now = core_facts(found, ranked)
    for key, (_, fact) in before.items():
        if key not in now and fact.role is not roots.CoreRole.NONE:
            now[key] = CoreFact(role=roots.CoreRole.NONE)
    return {key: fact for key, fact in now.items() if key not in before or before[key][1] != fact}


# The ways to seed a size from a core table


@dataclass(frozen=True, slots=True)
class Window:
    """One time window of a way to seed a size, with its estimate when one was made."""

    days: int
    condition: str
    selected: int | None
    """The core table's rows the seed selects; None when nobody counted them."""
    rows: int | None
    bytes: int | None
    estimated: bool
    fact: int | None
    """The ``seed`` fact the estimate comes from."""


@dataclass(frozen=True, slots=True)
class Way:
    """One way to seed a size from a core table."""

    root: TableKey
    seeding: Seeding
    table: TableKey
    """The seeded table: the core table itself, or its busiest child."""
    column: ColumnName
    windows: tuple[Window, ...]
    follow: tuple[str, ...]
    others: tuple[TableKey, ...]
    """The core table and its descendants besides the seeded table: no rows of their own."""
    core: int
    """The ``core`` fact the way rests on."""


def choices(state: State) -> list[Way]:
    """The ways to seed a size from each ranked candidate, best candidate first."""
    found: list[Way] = []
    ranked = sorted(
        (fact.rank, key, seq, fact)
        for key, (seq, fact) in held(state).items()
        if fact.rank is not None and fact.role is not roots.CoreRole.NONE
    )
    for _, key, seq, fact in ranked:
        follow = tuple(
            sorted(
                f"{spec_name(edge.parent)} -> {spec_name(edge.child.table)}.{edge.child.column}"
                for edge in fact.down
            )
        )
        tree = {key} | {edge.child.table for edge in fact.down}
        seeded = {Seeding.OWN: key}
        if fact.busiest is not None:
            seeded[Seeding.CHILD] = fact.busiest.table
        for seeding, table in seeded.items():
            column = time_column(state, table)
            if column is None:
                continue
            found.append(
                Way(
                    root=key,
                    seeding=seeding,
                    table=table,
                    column=column,
                    windows=_windows(state, key, seeding, table, column),
                    follow=follow,
                    others=tuple(sorted(tree - {table})),
                    core=seq,
                )
            )
    return found


def _windows(
    state: State, root: TableKey, seeding: Seeding, table: TableKey, column: ColumnName
) -> tuple[Window, ...]:
    """The windows the survey estimated a way for; a changed time column drops the counts."""
    found: dict[int, Window] = {}
    for seq, fact in _live(state, root, SeedFact):
        if fact.seeding is not seeding or fact.table != table:
            continue
        if fact.column == column:
            found[fact.days] = Window(
                fact.days,
                fact.condition,
                fact.selected,
                fact.rows,
                fact.bytes,
                fact.estimated,
                seq,
            )
            continue
        condition = recolumned(fact.condition, fact.column, column)
        if condition is not None:
            found[fact.days] = Window(
                fact.days, condition, None, None, None, estimated=True, fact=None
            )
    return tuple(found[days] for days in sorted(found))


def recolumned(condition: str, old: ColumnName, new: ColumnName) -> str | None:
    """A window's condition on another time column: ``old`` quoted as it was, replaced by ``new``.

    None when the condition doesn't name ``old`` the way the engine quoted it.
    """
    for quote in _QUOTES:
        named = f"{quote}{old}{quote}"
        if named in condition:
            return condition.replace(named, f"{quote}{new}{quote}")
    if condition.startswith(f"{old} "):
        return f"{new}{condition[len(old) :]}"
    return None


def default_days(days: Sequence[int]) -> int | None:
    """The window a survey proposes a seeded size at: the shortest of 30 days or more."""
    if not days:
        return None
    return min((d for d in days if d >= DEFAULT_DAYS), default=max(days))


def size_name(way: Way, days: int) -> str:
    """A name for a size seeded this way, such as ``customers-by-orders-30d``."""
    root = _word(way.root.parts[-1])
    suffix = f"-{days}d"
    stem = root if way.seeding is Seeding.OWN else f"{root}-by-{_word(way.table.parts[-1])}"
    stem = stem[: 63 - len(suffix)].rstrip("-_") or "core"
    return check_name("size", f"{stem}{suffix}")


def _word(text: str) -> str:
    cleaned = "".join(
        c if c.isascii() and (c.isalnum() or c in "-_") else "-" for c in text.lower()
    )
    return cleaned.strip("-_") or "table"


def proposal(state: State, way: Way, window: Window) -> SizesChoice:
    """A size seeded ``way`` at ``window``: the seed, the others with no rows, and the edges.

    It extends ``all`` when the survey has that size, so every table outside
    the core table's descendants is copied whole; otherwise its own ``"*"``
    seed copies them whole.
    """
    seeds = {spec_name(way.table): window.condition}
    seeds.update({spec_name(other): NO_ROWS for other in way.others})
    base = state.decision(SizeKey(ALL), Channel.SIZES)
    if base is None:
        seeds = {"*": "TRUE", **seeds}
    return SizesChoice(
        extends=None if base is None else ALL, seeds=seeds, follow=way.follow or None
    )


def described(way: Way, window: Window) -> str:
    """A way and window in words, with its estimate."""
    root, table = way.root, way.table
    if way.seeding is Seeding.OWN:
        what = f"the {root} rows written in the last {window.days} days, by {way.column}"
    else:
        what = (
            f"the {root} rows that {table} rows written in the last {window.days} days"
            f" reference, by {table}.{way.column}"
        )
    what += (
        f", with every row that descends from them through {counted(len(way.follow), 'child edge')}"
    )
    if window.rows is None:
        return f"{what} (not estimated)"
    about = "about " if window.estimated else ""
    return (
        f"{what}: {about}{window.selected:,} {root} rows, and {window.rows:,} rows and"
        f" {window.bytes:,} bytes in all"
    )


def counted(number: int, noun: str) -> str:
    """``number`` and ``noun``, plural unless it is one: ``1 table``, ``14 tables``."""
    return f"{number:,} {noun}" if number == 1 else f"{number:,} {noun}s"


def as_json(state: State) -> JsonValue:
    """The ranking and the ways to seed a size from each candidate, as the API returns them."""
    ranked: list[JsonValue] = []
    for key, (seq, fact) in sorted(held(state).items(), key=lambda each: str(each[0])):
        if fact.role is not roots.CoreRole.NONE:
            data: dict[str, JsonValue] = {"table": str(key), "fact": seq}
            data.update(fact.model_dump(mode="json", exclude={"fact"}))
            ranked.append(data)
    ranked.sort(key=_rank_order)
    ways: list[JsonValue] = []
    for way in choices(state):
        windows: list[JsonValue] = [
            {
                "days": window.days,
                "condition": window.condition,
                "selected": window.selected,
                "rows": window.rows,
                "bytes": window.bytes,
                "estimated": window.estimated,
                "fact": window.fact,
                "name": size_name(way, window.days),
                "choice": proposal(state, way, window).model_dump(
                    mode="json", exclude_defaults=True
                ),
                "described": described(way, window),
            }
            for window in way.windows
        ]
        ways.append(
            {
                "root": str(way.root),
                "seeding": way.seeding.value,
                "table": str(way.table),
                "column": way.column,
                "follow": list(way.follow),
                "core": way.core,
                "windows": windows,
            }
        )
    return {"ranking": ranked, "ways": ways}


def _rank_order(entry: JsonValue) -> tuple[int, str]:
    data = entry if isinstance(entry, dict) else {}
    place = data.get("rank")
    return (place if isinstance(place, int) else 1_000_000, str(data.get("table")))
