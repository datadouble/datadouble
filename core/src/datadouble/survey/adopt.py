# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Starting a survey from a pipeline's spec files: the source's catalog, and the specs adopted.

A pipeline whose specs were written by hand starts its survey in a refine
session given one of those specs. The specs are what its owner already
decided, so a new survey takes them as accepted decisions instead of asking
the owner to accept each one again (decision 203). When the session opens
such a survey, before it serves anything:

1. :func:`catalog_facts` records the structure of every column of every
   table in the source's live catalog, so the survey names the whole
   database, not only what the specs mention.
2. Drift proposes what the spec files say, as it does for any session.
3. :func:`adopt` records each spec file's name and hash, and accepts, as the
   owner, every proposal drift made that no question of drift's is about.
   Every table no spec excludes or copies without rows is kept, and every
   column of a kept table that no spec gives a rule keeps real values: the
   specs' silence, adopted. Rendering writes nothing for either, so the
   specs render back byte for byte.

Adopted decisions are proposed by the ``unknown`` actor, whoever wrote the
specs, and accepted by the owner, citing the files' ``spec.adopted`` events.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError

from datadouble.catalog import Catalog, Column, Table
from datadouble.names import TableName
from datadouble.resolve import ResolveError, Resolver
from datadouble.survey.drift import UNKNOWN
from datadouble.survey.keys import ColumnKey, PathKey, SizeKey, SubjectKey, TableKey
from datadouble.survey.log import digest
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    DecisionAccepted,
    DecisionProposed,
    Disposition,
    DispositionChoice,
    Event,
    EventEvidence,
    FactObserved,
    HandlingChoice,
    Method,
    QuestionAsked,
    ReferenceFact,
    SizesChoice,
    SpecAdopted,
    StructureFact,
)
from datadouble.survey.render import TABLE_LISTS, lookup, read_document, strings
from datadouble.survey.state import State, within

ADOPTED: Final = "in the spec the survey started from"
"""Why the owner accepts what the specs say."""

_CATALOG = "the session read the source's catalog when the survey started"

type Append = Callable[[Event], Event]
"""Writes an event to the survey and returns it as written."""


@dataclass(frozen=True, slots=True)
class Adopted:
    """What a new survey took from its specs."""

    tables: int
    """Tables the survey keeps, excludes or copies without rows."""
    decisions: int
    """Decisions accepted, the specs' silence included."""
    proposals: int
    """Proposals left for a person, because drift asked about their subjects."""


def table_keys(catalog: Catalog, table_parts: int) -> tuple[dict[TableName, TableKey], list[str]]:
    """The key a survey with ``table_parts`` gives each table of ``catalog``, and what it can't.

    A key is the last ``table_parts`` parts of the table's name, as a spec
    names it. Tables whose names have fewer parts, or that share a key, get
    none; the second list says why, in words.
    """
    found: dict[TableName, TableKey] = {}
    owners: dict[TableKey, list[TableName]] = {}
    short: list[str] = []
    for table in catalog.tables:
        parts = table.name.parts
        if len(parts) < table_parts:
            short.append(str(table.name))
            continue
        owners.setdefault(TableKey(parts[-table_parts:]), []).append(table.name)
    notes: list[str] = []
    if short:
        notes.append(
            f"the survey names tables in {table_parts} parts, so it can't name {', '.join(short)}"
        )
    for key, names in owners.items():
        if len(names) == 1:
            found[names[0]] = key
        else:
            named = ", ".join(str(name) for name in names)
            notes.append(f"{named} would all be {key} in the survey, so it names none of them")
    return found, notes


def structure_of(column: Column) -> StructureFact | None:
    """A column's structure fact, from the catalog; None for a type name the format can't hold."""
    try:
        return StructureFact(kind=column.kind, type=column.type, nullable=column.nullable)
    except ValidationError:
        return None


def catalog_facts(catalog: Catalog, keys: Mapping[TableName, TableKey]) -> list[FactObserved]:
    """A ``structure`` fact for every column of every table the survey can name."""
    return [
        FactObserved(
            actor=_session(),
            subject=ColumnKey(keys[table.name], column.name),
            fact=structure,
            reasoning=_CATALOG,
        )
        for table in catalog.tables
        if table.name in keys
        for column in table.columns
        if (structure := structure_of(column)) is not None
    ]


def declared_references(
    catalog: Catalog, keys: Mapping[TableName, TableKey]
) -> list[tuple[ColumnKey, ReferenceFact]]:
    """A ``reference`` fact for each foreign key between two tables the survey can name.

    A key of several columns is on its first column, marked ``composite``: a
    copy takes parents through it, but can't follow it down.
    """
    return [
        (
            ColumnKey(keys[table.name], fk.columns[0]),
            ReferenceFact(
                parent=ColumnKey(keys[fk.target], fk.target_columns[0]),
                checked=0,
                matched=0,
                declared=True,
                composite=len(fk.columns) > 1,
            ),
        )
        for table in catalog.tables
        if table.name in keys
        for fk in table.foreign_keys
        if fk.target in keys
    ]


def _session() -> Actor:
    return Actor(id="session/refine", kind=ActorKind.SESSION)


@dataclass(frozen=True, slots=True)
class _Named:
    """What the spec files name, matched against the catalog the way a build matches them."""

    tables: frozenset[TableName]
    """Tables an ``exclude.tables``, ``exclude.namespaces`` or ``structure_only`` entry
    matches, patterns included."""
    columns: frozenset[tuple[TableName, str]]
    """Columns an ``anonymize`` or ``allow`` entry names, by their names in the catalog."""


def _named(files: Mapping[str, str], resolver: Resolver) -> _Named:
    tables: set[TableName] = set()
    columns: set[tuple[TableName, str]] = set()
    for file, text in files.items():
        document = read_document(text, file)
        for setting in TABLE_LISTS:
            for name in strings(lookup(document, setting)):
                tables.update(resolver.glob(name))
        for pattern in strings(lookup(document, ("exclude", "namespaces"))):
            tables.update(
                name
                for name in resolver.catalog.names()
                if resolver.in_namespace(pattern, name.namespace)
            )
        written = lookup(document, ("anonymize",))
        for name, rules in written.items() if isinstance(written, dict) else ():
            for column in rules if isinstance(rules, dict) else ():
                columns.update(_columns(resolver, name, column))
        allowed = lookup(document, ("verify", "pii_scan", "allow"))
        for name in allowed if isinstance(allowed, dict) else ():
            table, _, column = name.split("$", 1)[0].rpartition(".")
            columns.update(_columns(resolver, table, column))
    return _Named(frozenset(tables), frozenset(columns))


def _columns(resolver: Resolver, table: str, column: str) -> set[tuple[TableName, str]]:
    found: set[tuple[TableName, str]] = set()
    names: set[TableName] = set(resolver.glob(table)) if table else set()
    for each in resolver.catalog.tables:
        if each.name not in names:
            continue
        try:
            found.add((each.name, resolver.column_of(each, column).name))
        except ResolveError:
            continue
    return found


class _Adoption:
    def __init__(
        self,
        state: State,
        append: Append,
        owner: str,
        drifted: Sequence[Event],
    ) -> None:
        self.state = state
        self.append = append
        self.owner = Actor(id=owner, kind=ActorKind.HUMAN)
        self.evidence: tuple[EventEvidence, ...] = ()
        self.asked = {
            state.resolve(event.subject)
            for event in drifted
            if isinstance(event, QuestionAsked) and event.subject is not None
        }
        self.proposals = [event for event in drifted if isinstance(event, DecisionProposed)]
        self.accepted = 0

    def accept(self, subject: SubjectKey, proposal: int) -> None:
        self.append(
            DecisionAccepted(
                actor=self.owner,
                subject=subject,
                decision=proposal,
                reasoning=ADOPTED,
                evidence=self.evidence,
            )
        )
        self.accepted += 1

    def silence(self, subject: SubjectKey, choice: DispositionChoice | HandlingChoice) -> None:
        """Propose what a spec says by saying nothing about ``subject``, and accept it."""
        if isinstance(choice, DispositionChoice):
            reasoning = f"no spec excludes {subject} or copies it without rows"
        else:
            reasoning = (
                f"no spec anonymizes {subject} or allows findings in it, so it keeps real values"
            )
        proposed = self.append(
            DecisionProposed(actor=UNKNOWN, subject=subject, choice=choice, reasoning=reasoning)
        )
        self.accept(subject, proposed.seq)

    def written(self) -> list[DecisionProposed]:
        """Drift's proposals that the owner takes: those no question of drift's is about."""
        ruled = {
            self.state.resolve(event.subject)
            for event in self.proposals
            if isinstance(event.choice, HandlingChoice) and event.choice.rule is not None
        }
        # A column takes a rule for all of it or rules for paths inside it, not both.
        overlapping = {
            subject
            for subject in ruled
            if any(other != subject and within(other, subject) for other in ruled)
            or (isinstance(subject, PathKey) and subject.column in ruled)
        }
        found = [
            event
            for event in self.proposals
            if (subject := self.state.resolve(event.subject)) not in self.asked
            and subject not in overlapping
        ]
        return _sizes(found, self.asked)


def _sizes(proposals: list[DecisionProposed], asked: set[SubjectKey]) -> list[DecisionProposed]:
    """``proposals`` without the sizes that extend a size the owner doesn't take."""
    sizes = {
        event.subject.name: event.choice
        for event in proposals
        if isinstance(event.subject, SizeKey) and isinstance(event.choice, SizesChoice)
    }
    taken: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, choice in sizes.items():
            if name not in taken and (choice.extends is None or choice.extends in taken):
                taken.add(name)
                changed = True
    return [
        event
        for event in proposals
        if not isinstance(event.subject, SizeKey)
        or (event.subject.name in taken and event.subject not in asked)
    ]


@dataclass(frozen=True, slots=True)
class Start:
    """What a new survey starts from: the source's catalog and the pipeline's spec files."""

    catalog: Catalog
    keys: Mapping[TableName, TableKey]
    """The survey's key for each table it can name (:func:`table_keys`)."""
    files: Mapping[str, str]
    """Each spec file's text, by its name."""
    owner: str
    case_sensitive: bool
    """Whether the specs match names case-sensitively."""


def adopt(state: State, append: Append, start: Start, drifted: Sequence[Event]) -> Adopted:
    """Accept, as the owner, what a new survey's spec files say, and what their silence says.

    ``drifted`` are the events drift wrote for the files when the session
    opened. Every proposal no drift question is about is accepted, except a
    size that extends one that isn't and rules for a column and a JSON path
    inside it, which a person sorts out. Every catalog table drift proposed
    no disposition for, and no spec entry matches, is kept; and every column
    of a kept table that no spec entry names keeps real values.
    """
    catalog, keys, files, owner = start.catalog, start.keys, start.files, start.owner
    adoption = _Adoption(state, append, owner, drifted)
    adoption.evidence = tuple(
        EventEvidence(
            event=append(
                SpecAdopted(
                    actor=adoption.owner,
                    file=name,
                    digest=digest(text.encode("utf-8")),
                    reasoning=f"{owner} started the survey from the pipeline's spec files",
                )
            ).seq
        )
        for name, text in sorted(files.items())
    )
    taken = adoption.written()
    for proposal in taken:
        adoption.accept(proposal.subject, proposal.seq)
    named = _named(files, Resolver(catalog, case_sensitive=start.case_sensitive))
    tables: dict[TableKey, Table] = {
        key: table for table in catalog.tables if (key := keys.get(table.name)) is not None
    }
    kept = _keep(adoption, tables, named)
    subjects = [event.subject for event in adoption.proposals]
    subjects.extend(event.subject for event in _questions(drifted) if event.subject is not None)
    covered = {_column_of(state.resolve(subject)) for subject in subjects}
    for key in kept:
        table = tables[key]
        for column in table.columns:
            subject = ColumnKey(key, column.name)
            if (table.name, column.name) not in named.columns and subject not in covered:
                adoption.silence(subject, HandlingChoice(method=Method.KEEP_REAL))
    decided = sum(1 for key in tables if state.decision(key, Channel.DISPOSITION) is not None)
    return Adopted(
        tables=decided,
        decisions=adoption.accepted,
        proposals=len(adoption.proposals) - len(taken),
    )


def _questions(drifted: Iterable[Event]) -> list[QuestionAsked]:
    return [event for event in drifted if isinstance(event, QuestionAsked)]


def _column_of(subject: SubjectKey) -> SubjectKey:
    """The column a JSON path is in; any other subject itself."""
    return subject.column if isinstance(subject, PathKey) else subject


def _keep(adoption: _Adoption, tables: Mapping[TableKey, Table], named: _Named) -> list[TableKey]:
    """Keep every table nothing else decides; the tables the survey keeps."""
    proposed = {
        adoption.state.resolve(event.subject)
        for event in adoption.proposals
        if isinstance(event.choice, DispositionChoice)
    }
    keep = DispositionChoice(disposition=Disposition.KEEP)
    kept: list[TableKey] = []
    for key, table in tables.items():
        if key in proposed or key in adoption.asked or table.name in named.tables:
            continue
        adoption.silence(key, keep)
        kept.append(key)
    return kept
