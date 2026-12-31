# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What each reference's setting does to a size (decision 429).

A size follows some references down, clears or drops where others name a row
it lacks, and leaves the rest alone. :func:`effects` estimates the size with
each of these the other way, so a person can turn one off and see what it
costs or saves before they save anything:

- a reference it **follows**: what its child rows, and all they bring, add;
- one with a **fallback**: what copying its parent rows instead would add;
- one it **leaves out**, whose parent rows it copies: what following it would add.

Each comes with what the survey says the child rows are to the parent, and
why. Every number is an estimate over the whole size, so two settings that
bring in the same rows each show those rows' whole size, or neither does.
"""

import dataclasses
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from pydantic import JsonValue

from datadouble.subset import EdgeMode
from datadouble.survey.estimating import Estimate, Reference, Size, estimate
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.model import Disposition, SizesChoice, TieFact
from datadouble.survey.seeding import weighed
from datadouble.survey.sizing import Ruled, Sized, Subsets, graph, rules
from datadouble.survey.state import State

type Ties = dict[Reference, tuple[int, TieFact]]
"""What the survey says each reference's child rows are to its parent, with the fact."""

MOST: Final = 60
"""The most references one answer lists."""
SECONDS: Final = 3.0
"""How long one answer goes on estimating; the references left then have no numbers."""


class Setting(StrEnum):
    """What a size does with a reference."""

    FOLLOW = "follow"
    """It copies the child rows that refer to the parent rows it copies."""
    FALLBACK = "fallback"
    """It copies no parent row for it, and clears, drops or stubs what names a missing one."""
    LEFT_OUT = "left_out"
    """It copies the child rows only where something else asks for them."""


@dataclass(frozen=True, slots=True)
class Effect:
    """One reference's setting, and the rows and bytes the other setting would add or save."""

    reference: Reference
    setting: Setting
    rows: int | None
    """None when there was no time to estimate it."""
    bytes: int | None


def said(state: State, sized: Sized) -> Ties:
    """The ties the survey has for the references of ``sized``."""
    found: Ties = {}
    for each in sized.graph.references:
        tie = weighed(state, ColumnKey(sized.keys[each.child], each.column)).get(
            sized.keys[each.parent]
        )
        if tie is not None:
            found[each] = tie
    return found


def effects(
    sized: Sized, ruled: Ruled, base: Estimate, *, clock: Callable[[], float] = time.monotonic
) -> tuple[Effect, ...]:
    """Each reference the size decides about, with what its setting does to ``base``."""
    ends = clock() + SECONDS
    found: list[Effect] = []
    for reference, setting, other in list(_other_ways(sized, ruled.size, base))[:MOST]:
        if clock() >= ends:
            found.append(Effect(reference, setting, None, None))
            continue
        changed = estimate(sized.graph, other)
        sign = -1 if setting is Setting.FOLLOW else 1
        rows, size = changed.rows - base.rows, changed.bytes - base.bytes
        found.append(Effect(reference, setting, sign * rows, sign * size))
    return tuple(found)


def _other_ways(
    sized: Sized, size: Size, base: Estimate
) -> Iterator[tuple[Reference, Setting, Size]]:
    """Each reference a size decides about, its setting, and the size with it the other way."""
    for each in sorted(size.follow):
        yield each, Setting.FOLLOW, size.without(each)
    for each, mode in sorted(size.modes.items()):
        if mode is not EdgeMode.ALL and each not in size.follow:
            modes = {other: kept for other, kept in size.modes.items() if other != each}
            yield each, Setting.FALLBACK, dataclasses.replace(size, modes=modes)
    held = {table.table: table for table in base.tables}
    for each in sorted(sized.graph.references.keys() - size.follow - size.modes.keys()):
        parent, child = held[each.parent], held[each.child]
        if (
            sized.graph.tables[each.child].disposition is Disposition.KEEP
            and parent.rows
            # A table copied whole, such as a lookup, would bring in nearly every row.
            and parent.rows != parent.full_rows
            and child.rows != child.full_rows
        ):
            yield each, Setting.LEFT_OUT, dataclasses.replace(size, follow=size.follow | {each})


def saved(
    state: State, choice: SizesChoice, written: Subsets, *, case_sensitive: bool
) -> tuple[int, int]:
    """The rows and bytes that a size's own fallbacks keep out of it, all together."""
    sized = graph(state, case_sensitive=case_sensitive)
    totals: list[Estimate] = []
    for each in (choice, choice.model_copy(update={"on_missing": {}})):
        ruled = rules(state, sized, (None, each), written, case_sensitive=case_sensitive)
        totals.append(estimate(sized.graph, ruled.size))
    having, without = totals
    return without.rows - having.rows, without.bytes - having.bytes


def followed(size: Size) -> list[JsonValue]:
    """Every reference a size follows down, its own and inherited, as its choice writes them."""
    return [_down(each) for each in sorted(size.follow)]


def _down(reference: Reference) -> str:
    return f"{reference.parent} -> {reference.child}.{reference.column}"


def as_json(found: tuple[Effect, ...], known: Ties, sized: Sized) -> list[JsonValue]:
    """The effects as the API returns them, each reference as a size's choice writes it."""
    return [_shown(each, known.get(each.reference), sized) for each in found]


def _shown(each: Effect, tie: tuple[int, TieFact] | None, sized: Sized) -> JsonValue:
    parent: TableKey = sized.keys[each.reference.parent]
    child = ColumnKey(sized.keys[each.reference.child], each.reference.column)
    up = f"{each.reference.child}.{each.reference.column} -> {each.reference.parent}"
    return {
        "follow": _down(each.reference),
        "on_missing": up,
        "parent": str(parent),
        "child": str(child),
        "setting": each.setting.value,
        "tie": None if tie is None else tie[1].tie.value,
        "reason": None if tie is None else tie[1].reason,
        "fact": None if tie is None else tie[0],
        "rows": each.rows,
        "bytes": each.bytes,
    }
