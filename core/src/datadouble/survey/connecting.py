# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What a refine session's judge pass finds between tables: references, ties and sizes.

``datadouble survey`` finds undeclared references, ranks the core tables and
proposes sizes in one run over the whole source. A session that started from
spec files gets the same from its judge pass, a table at a time, once every
column is judged. The pass has two steps left then:

1. **Connections.** For each kept table that refers to anything, a
   ``connections`` inquiry measures the references its column names suggest
   (:mod:`datadouble.survey.linking`), with the types a polymorphic pair
   names, and asks the judge which are real and what the table's rows are to
   each parent. It records a ``reference`` fact and a ``tie`` fact for each,
   and proposes the undeclared ones that hold.
2. **Sizes.** Then the session ranks the core tables and proposes sizes
   seeded from the best, as ``datadouble survey`` does. The ranking counts
   the references the schema declares and those a person accepted, never a
   mere proposal, so accepting references changes it. The pass looks again
   after every change, and replaces a size it proposed itself, and nobody
   decided, with one that fits the new ranking.

What a person or an agent already said about a column's reference stands: the
pass proposes nothing against it, and the judge reads an agent's reasoning,
which can cite the application's code, before it weighs the table.
"""

import dataclasses
import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from datadouble.catalog import Catalog, Table
from datadouble.classify import ClassifyError
from datadouble.engine import EngineError, Profile, TableStats, Typed
from datadouble.names import ColumnName, TableName
from datadouble.survey import linking, profiling, roots, seeding
from datadouble.survey.assistant import Planner
from datadouble.survey.budgets import Charge, Spend
from datadouble.survey.first import Answering, Counted, Recorder
from datadouble.survey.keys import ColumnKey, SizeKey, TableKey
from datadouble.survey.model import (
    Channel,
    DecisionRejected,
    DecisionStatus,
    InquiryKind,
    InquiryOutcome,
    ReferenceFact,
    RelationParent,
    RelationsChoice,
    Tie,
    TieFact,
    TimeFact,
    VolumeFact,
)
from datadouble.survey.roots import CoreRole
from datadouble.survey.session import SURVEY_ACTOR, Refine
from datadouble.survey.state import DecisionRecord, State

ASKED: Final = (
    "the session measures the references the table's column names suggest, and has the judge"
    " say which are real and what the table's rows are to each parent"
)
"""Why the session asks each table's ``connections`` inquiry."""
ASKED_AGAIN: Final = (
    "someone accepted these references after the session looked at the table, so the judge says"
    " what its rows are to each parent"
)
"""Why the session asks about a table's references a second time."""
DOUBTED: Final = (
    "the survey accepted this reference by its names and values alone, and the judge says it is"
    " a coincidence, so a person decides"
)
"""Why the session asks a person about a reference the survey accepted."""
_DOUBT: Final = "The survey accepted that"
"""How that question starts, by which the session knows it asked it."""
UNSURE: Final = (
    "the survey can't tell from this column's types which tables it refers to, and a reference"
    " without a condition could point rows at the wrong table, so a person decides"
)
"""Why the session asks a person what a polymorphic column refers to."""
_UNQUOTED: Final = (
    "Some of its types seem to name tables, but may hold more than a name, so the survey doesn't"
    " quote them."
)
_UNREAD: Final = "The source couldn't read the types."
REPLACED: Final = (
    "the ranking this size was proposed from has changed, so the session proposes sizes from"
    " the new one"
)
"""Why the session takes back a size it proposed."""
_TYPES: Final = 1000
"""Rows of a type column read to see which tables it names."""


@dataclass(slots=True)
class Measured:
    """What one table's references measure on the source."""

    table: Table
    links: list[linking.Link]
    unmatched: tuple[ColumnName, ...]
    """Columns that look like references and suggest no table."""
    unknown: Mapping[ColumnName, int] = field(default_factory=dict[ColumnName, int])
    """For each polymorphic column, how many of its sampled types name no table. The types
    themselves stay here: only one that names a table is ever recorded."""
    unsure: Mapping[ColumnName, str] = field(default_factory=dict[ColumnName, str])
    """Polymorphic columns whose types the survey can't go by, each with why, in a sentence."""


def connected(state: State, key: TableKey) -> int | None:
    """The newest answered ``connections`` inquiry about a whole table, if it has one."""
    record = state.subject(key)
    return max(
        (
            seq
            for seq in (() if record is None else record.inquiries)
            if state.inquiries[seq].kind is InquiryKind.CONNECTIONS
            and state.inquiries[seq].outcome is InquiryOutcome.ANSWERED
            and not state.inquiries[seq].asked.columns
        ),
        default=None,
    )


class Connections:
    """Measures, weighs and records references, and proposes sizes, for a judge pass."""

    def __init__(
        self,
        refine: Refine,
        survey: tuple[Catalog, Mapping[TableName, TableKey]],
        options: profiling.Options,
        planner: tuple[Planner, str] | None,
        told: tuple[Charge, Callable[[str], None]],
    ) -> None:
        """Work on the catalog's tables, each filed under its key in the survey.

        ``planner`` is the judge and its model's name, if there is a judge that can plan.

        ``told`` hears of each call to the judge, to charge it, and of each
        query that failed. The latter's words can quote a value, so they stay
        inside the boundary.
        """
        self.refine = refine
        self.catalog, self.keys = survey
        self.options = options
        self.planner = planner
        self.charge, self.skipped = told
        self._tried: set[tuple[TableKey, int]] = set()
        """The core tables sizes were proposed for, with the ranking they came from."""
        self._asked: set[tuple[ColumnKey, TableKey, bool]] = set()
        """The accepted references the judge was asked about, or is about to be, each with
        whether somebody vouched for it then: a ``none`` no longer counts once somebody does."""
        self.by_name = {str(table.name): table for table in self.catalog.tables}
        self.tables = linking.Tables(())

    def keep(self, tables: Iterable[Table]) -> None:
        """Say which tables the survey keeps with rows: only those are parents worth finding."""
        self.tables = linking.Tables(tables)

    def _model(self) -> str | None:
        return None if self.planner is None else self.planner[1]

    # One table's references

    def measure(self, reading: Profile, table: Table, rows: int | None) -> Measured:
        """How well each reference ``table`` declares, or its names suggest, holds."""
        links = [
            linking.Link(
                key.columns[0], linking.Parent(key.target, key.target_columns[0]), declared=True
            )
            for key in table.foreign_keys
        ]
        unknown, unsure, typed = self._pairs(reading, table, links, rows)
        accepted = self._accepted(table)
        unmatched: list[ColumnName] = []
        for column in linking.undeclared(table, typed):
            parents = self.tables.of(table, column)
            if not parents and all(link.column != column.name for link in accepted):
                unmatched.append(column.name)
            for parent in parents:
                self._check(reading, table, linking.Link(column.name, parent), links)
        for link in accepted:
            same = [
                at
                for at, each in enumerate(links)
                if (each.column, each.parent.table) == (link.column, link.parent.table)
            ]
            for at in same:
                links[at] = dataclasses.replace(links[at], accepted=True, confirmed=link.confirmed)
            if not same:
                links.append(link)
        self._ask_of(table, accepted)
        return Measured(table, links, tuple(unmatched), unknown, unsure)

    def _pairs(
        self, reading: Profile, table: Table, links: list[linking.Link], rows: int | None
    ) -> tuple[dict[ColumnName, int], dict[ColumnName, str], set[ColumnName]]:
        """Measure every polymorphic pair of ``table``, adding its references to ``links``.

        Returns how many types of each column can't be matched to a table, why
        the types of some can't be gone by, and which columns are polymorphic.
        """
        unknown: dict[ColumnName, int] = {}
        unsure: dict[ColumnName, str] = {}
        typed: set[ColumnName] = set()
        kinds = {column.name: column for column in table.columns}
        for pair in linking.pairs(table):
            read = self._pair(reading, table, pair, (links, rows))
            if read is None:
                # A column named after a table may still be an ordinary reference.
                if not self.tables.of(table, kinds[pair.column]):
                    typed.add(pair.column)
                    unsure[pair.column] = _UNREAD
                continue
            unknown[pair.column], named, safe = read
            # A type that names a table says the column refers to several, safe to write or not.
            if named:
                typed.add(pair.column)
            if named > safe:
                unsure[pair.column] = _UNQUOTED
        return unknown, unsure, typed

    def _accepted(self, table: Table) -> list[linking.Link]:
        """The references of ``table`` that accepted decisions name, whoever proposed them."""
        names = {key: name for name, key in self.keys.items()}
        found: list[linking.Link] = []
        with self.refine.reading() as state:
            for column in table.columns:
                current = state.decision(
                    ColumnKey(self.keys[table.name], column.name), Channel.RELATIONS
                )
                if current is None or not isinstance(current.choice, RelationsChoice):
                    continue
                for parent, when in current.choice.references:
                    name = names.get(parent.table)
                    if name is not None:
                        target = linking.Parent(name, parent.column)
                        found.append(
                            linking.Link(
                                column.name,
                                target,
                                accepted=True,
                                confirmed=current.vouched,
                                when=when,
                            )
                        )
        return found

    def _ask_of(self, table: Table, links: Iterable[linking.Link]) -> None:
        """Note accepted references as asked about, so nothing asks about them for ever."""
        self._asked.update(
            (
                ColumnKey(self.keys[table.name], link.column),
                self.keys[link.parent.table],
                link.confirmed,
            )
            for link in links
        )

    def recall(self, table: Table, columns: Collection[ColumnName]) -> Measured:
        """The accepted references of ``columns``, for the judge to weigh by what is known.

        The source isn't read again. New counts would contradict the facts
        that decisions already rest on.
        """
        links: list[linking.Link] = []
        for link in self._accepted(table):
            if link.column in columns:
                fact = self._counted(table, link)
                links.append(
                    link
                    if fact is None
                    else dataclasses.replace(link, checked=fact.checked, matched=fact.matched)
                )
        self._ask_of(table, links)
        return Measured(table, links, ())

    def _counted(self, table: Table, link: linking.Link) -> ReferenceFact | None:
        """The newest live count of a reference's values, if the survey has one."""
        subject = ColumnKey(self.keys[table.name], link.column)
        parent = self.keys[link.parent.table]
        with self.refine.reading() as state:
            found = [
                fact
                for _, fact in seeding.live(state, subject, ReferenceFact)
                if state.resolve(fact.parent.table) == state.resolve(parent)
            ]
        return found[-1] if found else None

    def unweighed(self, state: State, table: Table) -> frozenset[ColumnName]:
        """Columns of ``table`` with an accepted reference that nobody has weighed.

        One accepted after the table was looked at may name a column or a
        parent the names didn't suggest, so the judge weighs it before a size
        follows it. Without a judge there is nothing to ask: the ranking goes
        by the names.
        """
        if self.planner is None:
            return frozenset()
        key = self.keys[table.name]
        here = set(self.keys.values())
        found: set[ColumnName] = set()
        for column in table.columns:
            subject = ColumnKey(key, column.name)
            current = state.decision(subject, Channel.RELATIONS)
            if current is not None and isinstance(current.choice, RelationsChoice):
                known = seeding.weighed(state, subject)
                if any(
                    parent.table in here
                    and parent.table not in known
                    and (subject, parent.table, current.vouched) not in self._asked
                    for parent, _ in current.choice.references
                ):
                    found.add(column.name)
        return frozenset(found)

    def _check(
        self,
        reading: Profile,
        table: Table,
        link: linking.Link,
        links: list[linking.Link],
    ) -> None:
        """Measure one reference, and add it to ``links`` unless the source can't say."""
        measured = self._matched(reading, table, link)
        if measured is not None and measured[0] > 0:
            links.append(dataclasses.replace(link, checked=measured[0], matched=measured[1]))

    def _matched(
        self, reading: Profile, table: Table, link: linking.Link, typed: Typed | None = None
    ) -> tuple[int, int] | None:
        """How many sampled values were checked, and matched; None when the source can't say."""
        parent = link.parent
        try:
            return reading.matched(
                table.name,
                link.column if typed is None else typed,
                parent.table,
                parent.key,
                self.options.sample_rows,
            )
        except EngineError as error:
            self.skipped(f"checking {table.name}.{link.column} -> {parent.table} skipped: {error}")
            return None

    def _pair(
        self,
        reading: Profile,
        table: Table,
        pair: linking.Pair,
        into: tuple[list[linking.Link], int | None],
    ) -> tuple[int, int, int] | None:
        """Measure a polymorphic pair's references, by parent.

        Returns how many types can't be matched to a table for certain, how
        many name one, and how many of those are safe to write down; None when
        the source couldn't read them.
        """
        links, rows = into
        kinds = {column.name: column for column in table.columns}
        try:
            sampled = reading.sample(table.name, (pair.type,), _TYPES, rows).rows
        except EngineError as error:
            self.skipped(f"reading the types of {table.name}.{pair.type} skipped: {error}")
            return None
        types = {row[0] for row in sampled if row[0]}
        named = {
            value: parent
            for value in sorted(types)
            if (parent := self.tables.typed(table, kinds[pair.column], value)) is not None
        }
        safe = linking.safe_types(named, table.name.parts[:-1])
        # Two values can name one table, such as a class before and after it moved to a module.
        naming: dict[linking.Parent, list[Typed]] = {}
        for value, parent in named.items():
            if value in safe:
                naming.setdefault(parent, []).append(Typed(pair.column, pair.type, value))
        for parent, values in naming.items():
            when = " OR ".join(reading.equals(typed) for typed in values)
            link = linking.Link(pair.column, parent, when=when)
            counts = [self._matched(reading, table, link, typed) for typed in values]
            checked = sum(each[0] for each in counts if each is not None)
            matched = sum(each[1] for each in counts if each is not None)
            # A type can be rare enough that none of its rows were read. It still names a table.
            links.append(
                dataclasses.replace(
                    link, checked=checked, matched=matched, failed=not checked and None in counts
                )
            )
        return len(types - safe), len(named), len(safe)

    def said(self, table: Table) -> list[str]:
        """What people and agents wrote about the table's references, for the judge to read."""
        key = self.keys[table.name]
        found: list[str] = []
        with self.refine.reading() as state:
            for column in table.columns:
                subject = ColumnKey(key, column.name)
                found += [
                    f"{column.name} -> {', '.join(str(p) for p, _ in record.choice.references)}:"
                    f" {record.reasoning}"
                    for record in _others(state, subject)
                    if record.status is not DecisionStatus.REJECTED
                    and isinstance(record.choice, RelationsChoice)
                    and record.reasoning
                ]
        return found

    def weigh(self, measured: Measured) -> linking.Weighing | None:
        """What the judge says of a table's references; None without a judge, or a clear answer.

        A failed call raises :class:`~datadouble.survey.profiling.JudgeCallError`.
        """
        if self.planner is None or not (measured.links or measured.unmatched):
            return None
        asked = linking.question(
            measured.table,
            measured.links,
            measured.unmatched,
            {name: self.by_name[name] for name in self.tables.parents},
            self.said(measured.table),
        )
        self.charge(Spend.JUDGE_CALLS, 1)
        try:
            answer = self.planner[0].plan(linking.PROMPT, json.dumps(asked), linking.SCHEMA)
        except ClassifyError as error:
            self.skipped(f"weighing the references of {measured.table.name} failed: {error}")
            message = f"weighing the references of {measured.table.name} failed"
            raise profiling.JudgeCallError(message) from error
        return linking.weighed(answer, measured.links, measured.unmatched, self.tables)

    def guessed(
        self, reading: Profile, measured: Measured, weighing: linking.Weighing
    ) -> linking.Weighing:
        """Measure the parents the judge guessed, and count those as weighed."""
        ties = dict(weighing.ties)
        kinds = {column.name: column.kind for column in measured.table.columns}
        for column, parent, tie in weighing.guesses:
            key = self.by_name[str(parent.table)].column(parent.key)
            if key is not None and key.kind is kinds[column]:
                self._check(reading, measured.table, linking.Link(column, parent), measured.links)
                ties[column, str(parent.table)] = tie
        return linking.Weighing(ties)

    def record(
        self, asked: int, owner: str, measured: Measured, weighing: linking.Weighing | None
    ) -> Recorder:
        """Write a table's facts as the answer to the inquiry, and propose what holds."""
        answering = Answering(asked, lambda table: self.keys[table.name])
        recorder = Recorder(self.refine, self.catalog, owner, self._model(), answering)
        table = measured.table
        ties = linking.Weighing({}).ties if weighing is None else weighing.ties
        proposed: dict[ColumnName, list[tuple[linking.Link, tuple[int, ...]]]] = {}
        unread: list[tuple[linking.Link, tuple[int, ...]]] = []
        for link in measured.links:
            # Values that match nothing say nothing; the answered inquiry says it looked.
            if link.parent.table not in self.keys or not (
                link.declared or link.accepted or link.matched or _unread(link)
            ):
                continue
            tie = ties.get((link.column, str(link.parent.table)))
            seqs = self._facts(recorder, table, link, tie)
            if link.declared or link.accepted:
                continue
            if linking.holds(link, tie):
                proposed.setdefault(link.column, []).append((link, seqs))
            elif _unread(link) and (tie is None or tie.tie is not Tie.NONE):
                unread.append((link, seqs))
        for link, seqs in unread:
            # Nothing speaks for it but its name, so it only joins parents that hold.
            if link.column in proposed:
                proposed[link.column].append((link, seqs))
        unsure = {at: why for at, why in measured.unsure.items() if at not in proposed}
        self._unsure(recorder, table, unsure)
        for column, held in proposed.items():
            self._propose(recorder, ColumnKey(self.keys[table.name], column), held, measured)
        return recorder

    def _facts(
        self, recorder: Recorder, table: Table, link: linking.Link, tie: linking.Weighed | None
    ) -> tuple[int, ...]:
        """Write what was found of one reference; the facts a proposal of it rests on."""
        subject = ColumnKey(self.keys[table.name], link.column)
        target = ColumnKey(self.keys[link.parent.table], link.parent.key)
        seqs: list[int] = []
        # New counts would contradict the facts an accepted decision rests on.
        if link.checked and not (link.accepted and self._counted(table, link)):
            fact = ReferenceFact(parent=target, checked=link.checked, matched=link.matched)
            seqs.append(recorder.fact(subject, fact))
        named = linking.tie_of(table.name.name, link.column)
        known = link.declared or link.accepted
        held = self._tied(subject, link)
        if tie is not None and held is not None and held[1].tie is tie.tie:
            seqs.append(held[0])  # the same answer in other words
        elif tie is not None:
            weighed = TieFact(parent=target, tie=tie.tie, model=self._model(), reason=tie.reason)
            seqs.append(recorder.fact(subject, weighed))
        elif named is not None and (known or linking.holds(link, None)):
            seqs.append(recorder.fact(subject, TieFact(parent=target, tie=named)))
        if tie is not None and tie.tie is Tie.NONE and link.accepted and not link.confirmed:
            self._doubt(recorder, subject, target, (tie.reason, tuple(seqs)))
        return tuple(seqs)

    def _tied(self, subject: ColumnKey, link: linking.Link) -> tuple[int, TieFact] | None:
        """What the survey already says a reference's rows are to its parent, if anything."""
        with self.refine.reading() as state:
            return seeding.ties(state, subject).get(self.keys[link.parent.table])

    def _unsure(self, recorder: Recorder, table: Table, columns: Mapping[ColumnName, str]) -> None:
        """Ask what polymorphic columns refer to, when their types can't be written down."""
        with self.refine.reading() as state:
            said = {
                record.subject
                for record in state.decisions.values()
                if record.channel is Channel.RELATIONS
                and record.status in {DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED}
            }
            subjects = {ColumnKey(self.keys[table.name], at): why for at, why in columns.items()}
            asking = {at: why for at, why in subjects.items() if state.resolve(at) not in said}
        for subject, why in asking.items():
            recorder.doubt(
                subject,
                f"{subject} seems to refer to several tables, and the column beside it says which."
                f" {why} Which tables does it refer to, and for which types?",
                UNSURE,
                (),
            )

    def _doubt(
        self,
        recorder: Recorder,
        subject: ColumnKey,
        target: ColumnKey,
        found: tuple[str | None, tuple[int, ...]],
    ) -> None:
        """Ask the owner about a reference the survey accepted and the judge calls a coincidence."""
        reason, seqs = found
        with self.refine.reading() as state:
            current = state.decision(subject, Channel.RELATIONS)
            if current is None or any(
                current.id in record.about and record.question.startswith(_DOUBT)
                for record in state.questions.values()
            ):
                return
        said = "" if reason is None else f" It says: {reason}"
        recorder.doubt(
            subject,
            f"{_DOUBT} {subject} refers to {target}, since the names and the"
            f" values match. The judge says it doesn't.{said} Does it?",
            DOUBTED,
            (current.id, *seqs),
        )

    def _propose(
        self,
        recorder: Recorder,
        subject: ColumnKey,
        held: Sequence[tuple[linking.Link, tuple[int, ...]]],
        measured: Measured,
    ) -> None:
        """Propose the parents a column's values match, unless a proposal for it is open."""
        with self.refine.reading() as state:
            others = _others(state, subject)
            resolved = state.resolve(subject)
            already = any(
                record.subject == resolved
                and record.channel is Channel.RELATIONS
                and record.status is DecisionStatus.PROPOSED
                for record in state.decisions.values()
            )
            refused = {
                parent
                for record in others
                if isinstance(record.choice, RelationsChoice)
                for parent, _ in record.choice.references
            }
        if already or any(record.status is not DecisionStatus.REJECTED for record in others):
            return
        held = [
            each
            for each in held
            if ColumnKey(self.keys[each[0].parent.table], each[0].parent.key) not in refused
        ]
        if not held:
            return
        if held[0][0].when is None:
            # Several tables can match a plain column by name; its values match one best.
            held = [max(held, key=lambda each: (each[0].share, each[0].matched))]
        found = [
            (ColumnKey(self.keys[link.parent.table], link.parent.key), link) for link, _ in held
        ]
        if len(found) == 1:
            parent, link = found[0]
            choice = RelationsChoice(parent=parent, when=link.when)
        else:
            choice = RelationsChoice(
                parents=tuple(
                    RelationParent(parent=parent, when=link.when or "") for parent, link in found
                )
            )
        said = "; ".join(
            f"{link.matched} of {link.checked} sampled values"
            f"{'' if link.when is None else f' where {link.when}'} are keys of {parent}"
            if link.checked
            else f"the source couldn't check the values where {link.when} against {parent}"
            if link.failed
            else f"no row where {link.when} was among those read, so the keys of {parent} are"
            " unchecked"
            for parent, link in found
        )
        unknown = measured.unknown.get(subject.column, 0)
        if unknown:
            said += (
                f". Its type column also holds {seeding.counted(unknown, 'type')} the session"
                " can't match to a table"
            )
        lost = sum(link.checked - link.matched for _, link in found)
        if lost:
            said += (
                f". {seeding.counted(lost, 'value')} {'names' if lost == 1 else 'name'} a row that"
                " is gone, and a build fails on such rows unless subset.edges says what becomes"
                " of them, such as on_missing: null"
            )
        rests = tuple(seq for _, seqs in held for seq in seqs)
        recorder.suggest(subject, choice, said, rests)

    # Sizes

    def unsized(self, state: State, table: Table) -> bool:
        """Whether the survey lacks a table's size, or the time column it has."""
        key = self.keys[table.name]
        dated = profiling.time_column(table, frozenset()) is not None
        return not seeding.sized(state, key) or (dated and seeding.time_column(state, key) is None)

    def outline(self, reading: Profile, table: Table, stats: TableStats | None) -> None:
        """Record the size and time column of a table the survey has neither of."""
        key = self.keys[table.name]
        with self.refine.reading() as state:
            sized = seeding.sized(state, key)
            timed = seeding.time_column(state, key) is not None
        recorder = self._recorder()
        if not sized and stats is not None:
            volume = VolumeFact(rows=stats.rows, bytes=stats.bytes, written=stats.written)
            recorder.fact(key, volume)
        chosen = profiling.time_column(table, frozenset(stats.indexed if stats else ()))
        if timed or chosen is None:
            return
        indexed = stats is not None and chosen.name in stats.indexed
        newest = None
        if indexed:
            try:
                newest = reading.newest(table.name, chosen.name)
            except EngineError as error:
                self.skipped(f"the newest {table.name}.{chosen.name} skipped: {error}")
        day = None if newest is None else newest.replace(hour=0, minute=0, second=0, microsecond=0)
        fact = TimeFact(
            column=chosen.name,
            indexed=indexed,
            named=profiling.time_named(chosen.name),
            newest=day,
        )
        recorder.fact(key, fact)

    def _recorder(self) -> Recorder:
        """A recorder that proposes without accepting, and answers no inquiry."""
        answering = Answering(None, lambda table: self.keys[table.name])
        return Recorder(self.refine, self.catalog, self.refine.owner.id, self._model(), answering)

    def wanting(self) -> bool:
        """Whether a ranking now would propose sizes the survey hasn't been offered."""
        with self.refine.reading() as state:
            sensitive = self.refine.case_sensitive
            held = seeding.held(state)
            if not held:
                _, ranked = seeding.ranking(state, case_sensitive=sensitive)
                return bool(ranked)
            proposed = {
                seq
                for record in state.decisions.values()
                if isinstance(record.subject, SizeKey) and record.proposed_by == SURVEY_ACTOR
                for seq in record.rests_on
            }
            return any(
                fact.role is CoreRole.ROOT and seq not in proposed and (key, seq) not in self._tried
                for key, (seq, fact) in held.items()
            )

    def seeded(self) -> list[TableKey]:
        """The tables whose windows the sizes need counted: each candidate and its busiest child."""
        with self.refine.reading() as state:
            found, ranked = seeding.ranking(state, case_sensitive=self.refine.case_sensitive)
        return list(
            dict.fromkeys(
                found.keys[name]
                for each in ranked
                if each.role is not CoreRole.LOOKUP
                for name in (each.table, *(() if each.busiest is None else (each.busiest.child,)))
            )
        )

    def count(
        self,
        profiler: profiling.TableProfiler,
        reading: Profile,
        table: Table,
        stats: TableStats | None,
    ) -> Counted:
        """A table's rows by window, and the parents its rows in each window refer to."""
        with self.refine.reading() as state:
            named = seeding.time_column(state, self.keys[table.name])
            _, ranked = seeding.ranking(state, case_sensitive=self.refine.case_sensitive)
        column = None if named is None else table.column(named)
        if column is None:
            return Counted((), (), ())
        profiled = profiler.windows(reading, table, column, stats)
        name = seeding.spec_name(self.keys[table.name])
        names = {seeding.spec_name(key): str(full) for full, key in self.keys.items()}
        parents: list[profiling.ParentCount] = []
        for each in ranked:
            link = each.busiest
            if link is None or link.child != name or profiled.time is None:
                continue
            if profiled.time.indexed:
                parent = roots.Link(names[link.parent], profiled.table, link.column)
                parents += profiler.parents(reading, parent, profiled.time)
        sizes = tuple(
            profiling.SizeEstimate(
                days=days,
                rows=0,
                bytes=0,
                seeds={profiled.table: reading.since(column.name, days)},
            )
            for days in self.options.windows
        )
        return Counted((profiled,), sizes, tuple(parents))

    def waiting(self, tables: Iterable[Table]) -> bool:
        """Whether someone accepted a reference of ``tables`` that nobody has weighed."""
        with self.refine.reading() as state:
            return any(self.unweighed(state, table) for table in tables)

    def offer(
        self,
        counted: Sequence[Counted],
        seeded: Sequence[TableKey],
        tables: Iterable[Table],
        *,
        final: bool = False,
    ) -> int | None:
        """Rank the core tables and propose a size for each way to seed the best; how many.

        None when what people accepted meanwhile changed the ranking that
        ``counted`` was counted for, that of ``seeded``, or left a reference
        of ``tables`` to weigh first. A ``final`` ranking, which has waited as
        long as it may, doesn't wait for such a reference: its names say.

        A size the session proposed from an older ranking, which nobody
        decided, makes room for the new one.
        """
        recorder = self._recorder()
        together = _together(counted)
        # Nobody can accept a reference between the ranking and the sizes it gives.
        with self.refine.reading() as state:
            if (not final and self.waiting(tables)) or self.seeded() != list(seeded):
                return None
            stale = [
                record
                for record in state.decisions.values()
                if isinstance(record.subject, SizeKey)
                and record.status is DecisionStatus.PROPOSED
                and record.proposed_by == SURVEY_ACTOR
                and record.stale
            ]
            for record in stale:
                self.refine.record(
                    DecisionRejected(
                        actor=SURVEY_ACTOR,
                        subject=record.subject,
                        decision=record.id,
                        reasoning=REPLACED,
                    )
                )
            recorder.windows(together)
            _, offered = recorder.core(together)
            self._tried.update((key, seq) for key, (seq, _) in seeding.held(state).items())
        return len(offered)


def _together(counted: Sequence[Counted]) -> Counted:
    """What was counted a table at a time, as one count."""
    seeds: dict[int | None, dict[str, str]] = {}
    for each in counted:
        for size in each.sizes:
            seeds.setdefault(size.days, {}).update(size.seeds)
    return Counted(
        tables=tuple(table for each in counted for table in each.tables),
        sizes=tuple(
            profiling.SizeEstimate(days=days, rows=0, bytes=0, seeds=conditions)
            for days, conditions in seeds.items()
        ),
        parents=tuple(count for each in counted for count in each.parents),
    )


def _unread(link: linking.Link) -> bool:
    """Whether a type names this parent and none of its rows were read."""
    return link.when is not None and link.checked == 0 and not link.accepted


def _others(state: State, subject: ColumnKey) -> list[DecisionRecord]:
    """What anybody but the survey said a column refers to: decided, proposed or turned down.

    A person who turned down the survey's own proposal has spoken of its parents too.
    """
    resolved = state.resolve(subject)
    return [
        record
        for record in state.decisions.values()
        if record.subject == resolved
        and record.channel is Channel.RELATIONS
        and (
            record.proposed_by != SURVEY_ACTOR
            or (record.decided_by is not None and record.decided_by != SURVEY_ACTOR)
        )
    ]
