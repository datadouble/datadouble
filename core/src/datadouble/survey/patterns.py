# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What a table pattern would match, before anyone decides it.

As a person types a glob for a spec's ``exclude.tables`` or ``structure_only``,
:func:`preview` says which of the survey's tables it matches, with
:func:`~datadouble.survey.state.matches`, exactly as a build matches them.
It also says which of those a spec keeps by name, since a pattern that
excludes such a table takes it out of the copy all the same:

- a size seeds it, by its name or a glob;
- a column or JSON path in it has an accepted rule;
- a person accepted keeping it.
"""

import datetime as dt
import fnmatch
from dataclasses import dataclass

from datadouble.resolve import ends_with
from datadouble.spec import anonymizes
from datadouble.survey.keys import PatternKey, SubjectKey, TableKey, parent
from datadouble.survey.model import (
    Channel,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    SizesChoice,
    VolumeFact,
)
from datadouble.survey.state import Coverage, Review, State, matches


@dataclass(frozen=True, slots=True)
class Matched:
    """A table a pattern matches."""

    table: TableKey
    disposition: Disposition | None
    """The table's own accepted disposition, if it has one."""
    covered: Coverage | None
    """The table pattern whose disposition it takes now, if any."""
    written: dt.datetime | None
    """Its newest write on the source, where the engine keeps one."""
    named: tuple[str, ...]
    """Why a spec keeps it by name; empty when none does."""


def _table_of(key: SubjectKey) -> TableKey | None:
    current: SubjectKey | None = key
    while current is not None and not isinstance(current, TableKey):
        current = parent(current)
    return current


def tables(state: State) -> list[TableKey]:
    """Every table the survey names: a subject itself, or holding one."""
    return sorted({table for key in state.subjects if (table := _table_of(key)) is not None})


def _written(state: State, table: TableKey) -> dt.datetime | None:
    record = state.subjects.get(table)
    found = [
        fact.fact.written
        for seq in ([] if record is None else record.facts)
        if (fact := state.facts[seq]).contradicted is None
        and isinstance(fact.fact, VolumeFact)
        and fact.fact.written is not None
    ]
    return max(found, default=None)


def _named(state: State, table: TableKey, *, case_sensitive: bool) -> tuple[str, ...]:
    """Why a spec keeps ``table`` by name, if it does."""

    def fold(text: str) -> str:
        return text if case_sensitive else text.casefold()

    def same(piece: str, part: str) -> bool:
        return fnmatch.fnmatchcase(fold(part), fold(piece))

    found: list[str] = []
    for record in state.accepted(Channel.SIZES):
        choice = record.choice
        if isinstance(choice, SizesChoice) and any(
            ends_with(table.parts, seed.split("."), same) for seed in choice.seeds
        ):
            found.append(f"{record.subject} seeds it")
    ruled = sorted(
        (str(record.subject), anonymizes(record.choice.rule))
        for record in state.accepted(Channel.HANDLING)
        if isinstance(record.choice, HandlingChoice)
        and record.choice.rule is not None
        and _table_of(record.subject) == table
    )
    for private, does in ((True, "anonymizes"), (False, "shortens")):
        named = ", ".join(subject for subject, protects in ruled if protects is private)
        if named:
            found.append(f"a rule {does} {named}")
    own = state.decision(table, Channel.DISPOSITION)
    if (
        own is not None
        and isinstance(own.choice, DispositionChoice)
        and own.choice.disposition is Disposition.KEEP
        and own.review is Review.REVIEWED
    ):
        found.append("a person accepted keeping it")
    return tuple(found)


def preview(state: State, glob: str, *, case_sensitive: bool) -> list[Matched]:
    """The survey's tables ``glob`` matches, as a build matches them, in key order.

    ``case_sensitive`` is the spec's setting of that name. A glob that is no
    table pattern raises :class:`~datadouble.survey.keys.SubjectKeyError`.
    """
    pattern = PatternKey(glob)
    found: list[Matched] = []
    for table in tables(state):
        if not matches(pattern, table, case_sensitive=case_sensitive):
            continue
        own = state.decision(table, Channel.DISPOSITION)
        disposition = (
            own.choice.disposition
            if own is not None and isinstance(own.choice, DispositionChoice)
            else None
        )
        found.append(
            Matched(
                table,
                disposition,
                state.covering(table, case_sensitive=case_sensitive),
                _written(state, table),
                _named(state, table, case_sensitive=case_sensitive),
            )
        )
    return found
