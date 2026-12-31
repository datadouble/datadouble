# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``datadouble survey``: a pipeline's first session, which profiles its source and closes itself.

:func:`survey` profiles the sources of one of the pipeline's specs
(:mod:`datadouble.survey.profiling`), starts a new survey in a state
directory, and opens a session in ``survey`` mode with no drivers. The
session records what profiling found, renders the pipeline's specs, and
closes itself. Every event it writes is its own, as ``session/survey``.

What profiling finds becomes events this way:

- A table's size and last write: a ``volume`` fact on the table.
- A time window's row count: a ``count`` fact on the table, whose condition
  is the window's seed.
- A column's catalog type: a ``structure`` fact on each column of every table.
- A sampled column's classes, detector matches and prose, and each JSON path's:
  a ``shape`` fact on the column, and one on each path.
- A noted column's distinct values: a ``distinct`` fact.
- What the span model labelled, and what the judge model judged: ``label`` and
  ``verdict`` facts on the column, or on the JSON path.
- An inferred reference: a ``reference`` fact on the child column. One that
  matched in at least 95% of sampled values is also a ``relations`` decision.
- A clutter table, such as a backup: an ``exclude`` disposition decision.
- A suggested rule for a column that looks personal: a ``handling`` decision on
  the column, or one on each JSON path of a ``paths`` rule. A rule on a
  generated column's source rests on the generated column's facts too.
- A personal-looking column no rule fits, or a path of a ``paths`` rule that no
  subject key can name: a question about the column.
- A table nothing has written to for a year: a question about the table.
- A table that long text fills and that looks like a log: a ``log`` fact on it,
  and a proposal to shorten each long column, which the session never accepts.
- The time windows: a ``sizes`` decision for each, named ``all`` and ``<n>d``,
  each window's size extending ``all``, and a question asking which sizes the
  pipeline needs.

The session accepts every other decision it proposes, so the specs render, and each
stays unreviewed until a person accepts it. When the pipeline's hand-written
specs already propose a decision on the subject's channel (drift), the survey
accepts that proposal if it makes the same choice. When something else is
live there instead, such as a hand-written choice that differs, a second
inferred parent for one column, or a rule for a whole column against rules
for JSON paths inside it, the survey proposes its own choice without
accepting it, and asks the session's owner which it should be.

A survey runs once. If it fails after it starts, the error says to delete the
state directory and run it again.
"""

import contextlib
import os
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from datadouble.boundary import require_inside
from datadouble.catalog import Catalog, ColumnKind, Table
from datadouble.names import ColumnName, SpecName
from datadouble.registry import Registry
from datadouble.spec import (
    LoadedSpec,
    PathsRule,
    Rule,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
    read_spec,
)
from datadouble.survey import effects, profiling, render, roots, seeding
from datadouble.survey import session as sessions
from datadouble.survey.adopt import declared_references, structure_of
from datadouble.survey.drift import handling_of
from datadouble.survey.keys import (
    ColumnKey,
    PathKey,
    SizeKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
    normal_path,
)
from datadouble.survey.log import EVENTS, digest
from datadouble.survey.long_text import KEPT, log_named, looks_like_a_log, size_words
from datadouble.survey.model import (
    ActorKind,
    Channel,
    Choice,
    CountFact,
    DecisionAccepted,
    DecisionProposed,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    DistinctFact,
    EventEvidence,
    Fact,
    FactObserved,
    HandlingChoice,
    LabelFact,
    LogFact,
    LongColumn,
    Method,
    QuestionAsked,
    ReferenceFact,
    RelationsChoice,
    SeedFact,
    SessionMode,
    ShapeFact,
    SizesChoice,
    SpecRendered,
    TimeFact,
    VerdictFact,
    VolumeFact,
    when,
)
from datadouble.survey.roots import CoreRole, Seeding
from datadouble.survey.state import (
    DecisionRecord,
    RefusedError,
    SurveyError,
    protects,
    shortening,
)

ALL = seeding.ALL
"""The size that copies every table whole, which a size seeded from a core table extends."""

_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})
_UNREVIEWED = "it stays unreviewed until a person accepts it"
_ACCEPTED = f"the survey accepts its own finding; {_UNREVIEWED}"
_GROUNDS = frozenset({"shape", "label", "verdict"})
"""The facts a handling decision rests on: what the values, the span model and the judge showed."""


class SurveyRunError(SurveyError):
    """A survey that can't start or finish."""


class _Finding(NamedTuple):
    """What the survey would decide about a subject, and why."""

    choice: Choice
    reasoning: str
    rests_on: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Options:
    """How to run a survey."""

    state: Path
    """The new survey's state directory, which must hold no survey yet."""
    pipeline: SpecName
    specs: Path
    """The directory of the pipeline's spec files: drift reads them, and the rendered specs
    are written there."""
    owner: str
    """The person who runs the survey, as an actor id."""
    profiling: profiling.Options


@dataclass(frozen=True, slots=True)
class Surveyed:
    """What a survey wrote."""

    pipeline: str
    seq: int
    """The survey's last event."""
    facts: int
    decisions: int
    """Decisions the survey proposed and accepted."""
    questions: int
    files: tuple[Path, ...]
    """The spec files rendered."""
    skipped: tuple[str, ...]
    """Profiling queries that failed or ran past the time limit, each with its reason."""


def survey(path: Path, registry: Registry, options: Options) -> Surveyed:
    """Profile the spec at ``path``'s sources, start a survey with them, and render its specs.

    A size that extends no other size and has no file yet starts from the
    spec file's text, so it keeps the spec's sources and the rest of what
    the survey doesn't own.
    """
    require_inside("survey", registry)
    if (options.state / EVENTS).exists():
        # Refine.start checks again, under the lock; this saves profiling first.
        raise SurveyRunError(str(sessions.SurveyedError(options.state)))
    loaded = read_spec(path)
    files = (
        sessions.pipeline_files(options.specs, options.pipeline) if options.specs.is_dir() else {}
    )
    ours = path.name in files and path.resolve().parent == options.specs.resolve()
    _check_base(path, loaded, options.pipeline, ours=ours)
    _check_names(files, options.pipeline, path.name if ours else None)
    spec, text = loaded.spec, path.read_text(encoding="utf-8")
    profiled = profiling.profile(spec, registry, options.profiling)
    started = sessions.Options(
        owner=options.owner,
        pipeline=options.pipeline,
        table_parts=_table_parts(profiled.catalog),
        specs=options.specs if files else None,
        mode=SessionMode.SURVEY,
    )
    try:
        refine = sessions.Refine.start(options.state, started)
    except sessions.SurveyedError as error:
        raise SurveyRunError(str(error)) from None
    try:
        recorder = Recorder(refine, profiled.catalog, options.owner, _model(profiled.bundle))
        recorder.set_types = registry.engine(spec.engine).capabilities().set_types
        recorder.run(profiled.bundle)
        written = _render(refine, files, text, options.specs)
        refine.finish(
            f"the survey recorded {recorder.facts} facts, {recorder.decisions} decisions and"
            f" {recorder.questions} questions, and rendered {len(written)} specs"
        )
    except Exception as error:
        raise SurveyRunError(sessions.incomplete(options.state, error)) from error
    else:
        return Surveyed(
            pipeline=options.pipeline,
            seq=refine.state.seq,
            facts=recorder.facts,
            decisions=recorder.decisions,
            questions=recorder.questions,
            files=written,
            skipped=profiled.bundle.skipped,
        )
    finally:
        refine.stop()


_OWNED = (
    *render.TABLE_LISTS,
    ("anonymize",),
    ("subset", "seeds"),
    ("subset", "virtual_fks"),
    ("verify", "pii_scan", "allow"),
)


def _check_base(path: Path, loaded: LoadedSpec, pipeline: str, *, ours: bool) -> None:
    """Refuse a spec whose settings the survey would lose.

    New specs start from the spec's own text, so it can't extend another
    file. A spec that isn't one of the pipeline's files isn't read by drift,
    so it can't hold settings the survey owns.
    """
    if len(loaded.layers) > 1:
        message = (
            f"{path} extends another spec; survey starts new specs from its text, so give it a"
            " spec that holds its sources itself"
        )
        raise SurveyRunError(message)
    if ours:
        return
    owned = [".".join(keys) for keys in _OWNED if render.lookup(loaded.document, keys)]
    if owned:
        message = (
            f"{path} sets {', '.join(owned)}, which the survey owns, but isn't one of the"
            f" pipeline's spec files ({pipeline}-<size>.yml beside the others), so the survey"
            " can't read them; rename it, or take them out"
        )
        raise SurveyRunError(message)


def _check_names(files: Mapping[str, str], pipeline: str, spec: str | None) -> None:
    """Refuse the pipeline's files that drift can't read and the survey would lose.

    Those are the ``--spec`` itself, named ``spec`` when it is one of the
    pipeline's files, whose rules profiling counts as covered, and the file of
    the size ``all``, which the survey renders.
    """
    checked = {render.spec_file(render.spec_name(pipeline, ALL)), *([] if spec is None else [spec])}
    for file in sorted(checked & files.keys()):
        try:
            document = render.read_document(files[file], file)
        except render.SpecFileError as error:
            raise SurveyRunError(str(error)) from None
        unread = render.misnamed(pipeline, file, document)
        if unread is not None:
            message = (
                f"{unread}, nor read the settings the survey owns in it, which it would lose;"
                " rename the file, or set its name to the size it holds"
            )
            raise SurveyRunError(message)


def _table_parts(catalog: Catalog) -> int:
    lengths = {len(table.name.parts) for table in catalog.tables}
    if len(lengths) != 1:
        message = (
            "the spec's sources have no tables to survey"
            if not lengths
            else "the spec's sources name tables with different numbers of parts"
        )
        raise SurveyRunError(message)
    return lengths.pop()


def _render(
    refine: sessions.Refine, files: Mapping[str, str], text: str, directory: Path
) -> tuple[Path, ...]:
    """Write every spec the survey renders into ``directory``, and record each one.

    Every spec renders before any is written, and each file is written to a
    temporary file beside it and then renamed over it, so a failure never
    leaves half a spec.
    """
    with refine.reading() as state:
        rendered = render.render(state)
    outputs: list[tuple[SpecName, str]] = []
    for name, spec in rendered.items():
        existing = files.get(render.spec_file(name))
        if existing is None and spec.open:
            continue
        if existing is None and spec.extends is None:
            outputs.append((name, spec.text(text, own=False)))
        else:
            outputs.append((name, spec.text(existing)))
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, output in outputs:
        path = directory / render.spec_file(name)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(output, encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        written.append(path)
        refine.record(
            SpecRendered(
                actor=sessions.SURVEY_ACTOR,
                spec=name,
                digest=digest(output.encode("utf-8")),
                reasoning="the survey rendered the spec from its accepted decisions",
            )
        )
    return tuple(written)


def _full_key(table: Table) -> TableKey:
    return TableKey(table.name.parts)


def _model(bundle: profiling.Bundle) -> str | None:
    return None if bundle.classifier is None else bundle.classifier.model


@dataclass(frozen=True, slots=True)
class Answering:
    """A judge pass's inquiry, whose answer a recorder writes."""

    inquiry: int | None
    """None for what the pass finds about the whole survey, which answers no one inquiry."""
    key_of: Callable[[Table], TableKey]
    """The survey's key for a table of the catalog."""


@dataclass(frozen=True, slots=True)
class Counted:
    """What a survey counted to estimate its sizes."""

    tables: tuple[profiling.TableProfile, ...]
    """Tables with their time columns' windows."""
    sizes: tuple[profiling.SizeEstimate, ...]
    """Each window's condition on every table with a time column."""
    parents: tuple[profiling.ParentCount, ...]


class Recorder:
    """Writes what profiling found into a survey, as the survey session.

    ``datadouble survey`` records a whole profiling run with :meth:`run`, and
    accepts what it decides. A refine session's judge pass records one table
    at a time instead, with :meth:`table` and :meth:`handling`, as the answer
    to a ``survey`` inquiry (``answering``): each fact cites the inquiry, a
    fact that answers a question an older fact answered differently
    contradicts it, and each decision is proposed without being accepted, on
    top of what the spec the survey started from says.
    """

    def __init__(
        self,
        refine: sessions.Refine,
        catalog: Catalog,
        owner: str,
        model: str | None,
        answering: Answering | None = None,
    ) -> None:
        """A recorder for ``catalog``'s tables, which a survey names in full unless it answers."""
        self.refine = refine
        self.owner = owner
        self.catalog = catalog
        self.tables = {str(t.name): t for t in catalog.tables}
        self.key_of = _full_key if answering is None else answering.key_of
        self.proposing = answering is not None
        """Whether it only proposes, as a judge pass does."""
        self.answering = None if answering is None else answering.inquiry
        self.written: list[int] = []
        """The facts written, in order."""
        self.grounds: dict[SubjectKey, list[int]] = {}
        self.facts = 0
        self.decisions = 0
        self.questions = 0
        self.model = model
        self.set_types: tuple[str, ...] = ()
        """The engine's column types that take no cut (``Capabilities.set_types``)."""
        self.cuts: dict[ColumnKey, _Cut] = {}
        """Long columns of tables that look like logs, which :meth:`handling` suggests cutting."""

    def run(self, bundle: profiling.Bundle) -> None:
        """Record a whole profiling run, as ``datadouble survey`` does."""
        windows: dict[int, list[int]] = {}
        for table in bundle.tables:
            self.table(table, windows, bundle.sizes)
        self._declared()
        for reference in bundle.references:
            self._reference(reference)
        for table in bundle.tables:
            self.long_text(table)
        self.handling(bundle.gaps, bundle.suggestions)
        self._sizes(bundle)

    def _key(self, name: str) -> TableKey:
        return self.key_of(self.tables[name])

    # Writing

    def fact(self, subject: SubjectKey, fact: Fact) -> int:
        """Write a fact; one that answers a judge pass reuses the same fact already written.

        A table the pass tried before, and that failed or was cut off partway
        through writing its answer, would otherwise hold each fact twice.
        """
        seq = self._held(subject, fact) if self.proposing else None
        if seq is None:
            evidence = () if self.answering is None else (EventEvidence(event=self.answering),)
            event = FactObserved(
                actor=sessions.SURVEY_ACTOR, subject=subject, fact=fact, evidence=evidence
            )
            seq = self.refine.record(event, contradict=self.proposing).seq
            self.written.append(seq)
            self.facts += 1
        if fact.fact in _GROUNDS:
            self.grounds.setdefault(subject, []).append(seq)
        return seq

    def _held(self, subject: SubjectKey, fact: Fact) -> int | None:
        """The survey's own fact that says ``fact`` about ``subject`` and still holds, if any."""
        with self.refine.reading() as state:
            filed = state.subject(subject)
            held = () if filed is None else (state.facts[seq] for seq in filed.facts)
            return next(
                (
                    record.id
                    for record in held
                    if record.contradicted is None
                    and record.actor == sessions.SURVEY_ACTOR
                    and record.fact == fact
                ),
                None,
            )

    def _decide(
        self, subject: SubjectKey, choice: Choice, reasoning: str, rests_on: tuple[int, ...] = ()
    ) -> bool:
        """Propose and accept a decision, unless something live on the subject stands against it.

        A proposal that makes the same choice, from the pipeline's hand-written
        specs (drift), the survey accepts. When anything live differs, the
        survey proposes its own choice without accepting it, and asks the
        owner which it should be. False when the survey accepted nothing new.

        A judge pass only proposes, unless something live already makes the
        same choice.
        """
        if self.proposing:
            self._suggest(subject, _Finding(choice, reasoning, rests_on))
            return False
        with self.refine.reading() as state:
            resolved = state.resolve(subject)
            live = [
                record
                for record in state.decisions.values()
                if record.status in _LIVE
                and (
                    (record.subject == resolved and record.channel is Channel(choice.channel))
                    or _overlaps(resolved, choice, record)
                )
            ]
        same = next((r for r in live if r.subject == resolved and r.choice == choice), None)
        against = [record for record in live if record is not same]
        if against:
            ours = (
                same.id if same is not None else self._propose(subject, choice, reasoning, rests_on)
            )
            self._disagree(subject, ours, _Finding(choice, reasoning, rests_on), against)
            return False
        if same is not None and same.status is DecisionStatus.ACCEPTED:
            return True
        if same is None:
            proposed = self._propose(subject, choice, reasoning, rests_on)
            accepted, why = proposed, _ACCEPTED
        else:
            accepted = same.id
            why = f"the pipeline's spec files make the same choice, and {reasoning}; {_UNREVIEWED}"
        self.refine.record(
            DecisionAccepted(
                actor=sessions.SURVEY_ACTOR, subject=subject, decision=accepted, reasoning=why
            )
        )
        self.decisions += 1
        return True

    def suggest(
        self, subject: SubjectKey, choice: Choice, reasoning: str, rests_on: tuple[int, ...]
    ) -> None:
        """Propose ``choice`` without accepting it, unless something live makes it already."""
        self._suggest(subject, _Finding(choice, reasoning, rests_on))

    def doubt(
        self, subject: SubjectKey, question: str, reasoning: str, about: tuple[int, ...]
    ) -> None:
        """Ask the owner about something the survey accepted that a later finding speaks against."""
        self._ask(subject, question, reasoning, about=about)

    def _suggest(self, subject: SubjectKey, finding: "_Finding") -> None:
        """Propose ``finding`` without accepting it, unless something live makes its choice.

        Nor against a policy's decision: a person stated that rule for such a
        subject. A policy that only shortens the column says nothing about the
        personal data in it, so a rule that anonymizes is proposed all the same.
        """
        choice, reasoning, rests_on = finding
        with self.refine.reading() as state:
            resolved = state.resolve(subject)
            ruled = state.decision(resolved, Channel(choice.channel))
            stated = (
                ruled is not None
                and ruled.policy is not None
                and not (shortening(ruled.choice) and protects(choice))
            )
            known = stated or any(
                record.subject == resolved and record.choice == choice
                for record in state.decisions.values()
                if record.status in _LIVE
            )
        if not known:
            self._propose(subject, choice, reasoning, rests_on)
            self.decisions += 1

    def _propose(
        self, subject: SubjectKey, choice: Choice, reasoning: str, rests_on: tuple[int, ...]
    ) -> int:
        proposed = DecisionProposed(
            actor=sessions.SURVEY_ACTOR,
            subject=subject,
            choice=choice,
            rests_on=rests_on,
            reasoning=reasoning,
        )
        return self.refine.record(proposed).seq

    def _disagree(
        self, subject: SubjectKey, ours: int, finding: "_Finding", against: list[DecisionRecord]
    ) -> None:
        """Ask the owner to decide between the survey's proposal ``ours`` and the others."""
        choice, reasoning, rests_on = finding
        with self.refine.reading() as state:

            def grounds(seqs: tuple[int, ...]) -> list[str]:
                return [state.facts[seq].named for seq in seqs]

            others = " ".join(
                f"The decision {_by(record)} at {when(record.at)} gives {record.subject}"
                f" {_said(record.choice)}: {_reason(record.reasoning, grounds(record.rests_on))}."
                for record in against
            )
            ours_said = _reason(reasoning, grounds(rests_on))
        self._ask(
            subject,
            f"The survey gives {subject} {_said(choice)}: {ours_said}"
            f" (it proposes this and doesn't accept it). {others} Which should it be?",
            "the survey's finding disagrees with a decision already made or proposed, so it"
            " accepts neither and a person decides",
            to=self.owner,
            about=(ours, *(record.id for record in against), *rests_on),
        )

    def _ask(
        self,
        subject: SubjectKey | None,
        question: str,
        reasoning: str,
        *,
        to: str | None = None,
        about: tuple[int, ...] = (),
    ) -> None:
        if self.proposing:
            to = to or self.owner
            with self.refine.reading() as state:
                if any(
                    record.subject == subject and record.question == question
                    for record in state.open_questions()
                ):
                    return
        self.refine.record(
            QuestionAsked(
                actor=sessions.SURVEY_ACTOR,
                subject=subject,
                question=question,
                reasoning=reasoning,
                to=to,
                about=about,
            )
        )
        self.questions += 1

    # Tables and columns

    def table(
        self,
        profiled: profiling.TableProfile,
        windows: dict[int, list[int]],
        sizes: Sequence[profiling.SizeEstimate] = (),
        *,
        only: frozenset[ColumnName] | None = None,
    ) -> None:
        """Record what profiling found in one table, and decide its disposition.

        A judge pass records only the columns ``only`` names, and none of
        their structure, which the session read from the catalog when the
        survey started; it leaves the table's disposition to the spec.
        """
        found = self.tables[profiled.table]
        key = self.key_of(found)
        self.fact(key, _volume(profiled))
        self._windows(key, profiled, windows, sizes)
        if only is None and profiled.time is not None:
            time = profiled.time
            fact = TimeFact(
                column=time.column,
                indexed=time.indexed,
                named=profiling.time_named(time.column),
                newest=time.newest,
            )
            self.fact(key, fact)
        for column in found.columns if only is None else ():
            structure = structure_of(column)
            if structure is not None:
                self.fact(ColumnKey(key, column.name), structure)
        self._values(key, profiled, only)
        if only is None:
            self._disposition(key, profiled)

    def windows(self, counted: Counted) -> None:
        """A count fact for each window a judge pass counted, for estimates to read."""
        for each in counted.tables:
            self._windows(self._key(each.table), each, {}, counted.sizes)

    def _windows(
        self,
        key: TableKey,
        profiled: profiling.TableProfile,
        windows: dict[int, list[int]],
        sizes: Sequence[profiling.SizeEstimate],
    ) -> None:
        """A count fact for each time window a size cuts the table to."""
        if profiled.time is None:
            return
        conditions = {
            size.days: size.seeds.get(profiled.table) for size in sizes if size.days is not None
        }
        for window in profiled.time.windows:
            condition = conditions.get(window.days) if window.days is not None else None
            if window.days is None or window.rows is None or condition is None:
                continue
            fact = CountFact(rows=window.rows, condition=condition, estimated=window.estimated)
            windows.setdefault(window.days, []).append(self.fact(key, fact))

    def _values(
        self, key: TableKey, profiled: profiling.TableProfile, only: frozenset[ColumnName] | None
    ) -> None:
        """What the sample showed of the columns, and what the model found in them."""
        for shaped in profiled.shapes:
            if only is not None and shaped.column not in only:
                continue
            column_key = ColumnKey(key, shaped.column)
            self.fact(column_key, ShapeFact(**shaped.shape.model_dump()))
            for path, shape in shaped.paths.items():
                self.fact(PathKey(column_key, path), ShapeFact(**shape.model_dump()))
        for noted in profiled.columns:
            if only is None or noted.column in only:
                self._column(ColumnKey(key, noted.column), noted)

    def _column(self, key: ColumnKey, column: profiling.ColumnProfile) -> None:
        if column.sampled:
            self.fact(key, DistinctFact(sampled=column.sampled, distinct=column.distinct))
        if self.model is None:
            return
        judged: list[tuple[str | None, Fact]] = [
            (
                label.path,
                LabelFact(
                    kind=label.kind,
                    checked=label.checked,
                    hits=label.hits,
                    max_score=label.max_score,
                    mean_score=label.mean_score,
                    model=self.model,
                ),
            )
            for label in column.labels
        ]
        judged.extend(
            (
                verdict.path,
                VerdictFact(
                    kind=verdict.kind,
                    confidence=verdict.confidence,
                    agreed=verdict.agreed,
                    calls=verdict.calls,
                    model=self.model,
                    reason=verdict.reason,
                ),
            )
            for verdict in column.verdicts
        )
        for path, fact in judged:
            subject = within(key, path)
            if subject is not None:
                self.fact(subject, fact)

    def _disposition(self, key: TableKey, profiled: profiling.TableProfile) -> None:
        if profiled.clutter:
            self._decide(
                key,
                DispositionChoice(disposition=Disposition.EXCLUDE),
                "its name looks like a backup, copy, test or temporary table, which no copy needs",
            )
        elif profiled.stale and profiled.treatment is profiling.Treatment.COPIED:
            self._ask(
                key,
                f"Nothing is known to have been written to {key} for a year. Does any copy"
                " need its rows, or should it be excluded or kept without rows?",
                "an old table may be dead, and only people who know the application can say",
            )

    # References, handling and sizes

    def _declared(self) -> None:
        """A ``reference`` fact for each foreign key the schema declares."""
        keys = {table.name: self.key_of(table) for table in self.catalog.tables}
        for subject, fact in declared_references(self.catalog, keys):
            self.fact(subject, fact)

    def _reference(self, reference: profiling.InferredReference) -> None:
        key = ColumnKey(self._key(reference.child), reference.column)
        target = ColumnKey(self._key(reference.parent), reference.key)
        fact = ReferenceFact(parent=target, checked=reference.checked, matched=reference.matched)
        seq = self.fact(key, fact)
        if profiling.holds(reference):
            self._decide(
                key,
                RelationsChoice(parent=target),
                f"{reference.matched} of {reference.checked} sampled values of {key} are"
                f" keys of {target}, and the name says it refers to it",
                (seq,),
            )

    def handling(self, gaps: Sequence[profiling.Gap], suggestions: profiling.Suggestions) -> None:
        """Decide a rule for each personal-looking column, or ask about one no rule fits."""
        for gap in gaps:
            key = ColumnKey(self._key(gap.table), gap.column)
            if gap.advised is None:
                self._ask(
                    key,
                    f"{key} looks personal ({gap.found}), and no rule fits it:"
                    f" {gap.recommendation}. How should it be handled?",
                    "the survey found no rule that fits the column, so a person decides",
                )
        for table_name, rules in suggestions.anonymize.items():
            for column, rule in rules.items():
                key = ColumnKey(self._key(table_name), column)
                advised = [g for g in gaps if g.table == table_name and g.advised == column]
                self._rule(key, rule, advised)
        self._shorten({ColumnKey(self._key(gap.table), gap.column) for gap in gaps})

    def _rule(self, key: ColumnKey, rule: Rule, gaps: Sequence[profiling.Gap]) -> None:
        if not gaps:
            self._ask(
                key,
                f"Profiling suggests a rule for {key}, {_said(handling_of(rule))}, but names no"
                " finding behind it. How should it be handled?",
                "the survey records no decision it can't give a reason for",
            )
            return
        # A rule that rests on one verdict gives only that verdict as its reason.
        reasoning = "; ".join(
            f"{gap.basis or gap.found} ({gap.severity} finding): {gap.recommendation}"
            + ("" if gap.column == key.column else f" (found in {gap.column})")
            for gap in gaps
        )
        # A generated column takes no rule, so its source's rule rests on its facts too.
        generated = tuple(
            seq
            for gap in gaps
            if gap.column != key.column
            for seq in self._grounds(ColumnKey(key.table, gap.column))
        )
        if not isinstance(rule, PathsRule):
            grounds = (*self._grounds(key), *generated)
            if isinstance(rule, ScrubRule):
                rule, reasoning, grounds = self._cut_too(key, rule, reasoning, grounds)
            self._decide(key, handling_of(rule), reasoning, grounds)
            return
        for path, inner in rule.paths.items():
            subject = within(key, path)
            if subject is None:
                self._ask(
                    key,
                    f"{key} holds personal data at {path}, a path the survey can't record a"
                    f" decision for: {reasoning}. How should that path be handled?",
                    "a survey subject can't name a JSON member with a double quote in it",
                )
            else:
                grounds = (*self._grounds(subject), *generated)
                self._decide(subject, handling_of(inner), _at(path, gaps) or reasoning, grounds)

    # Long text (decision 430)

    def long_text(
        self, profiled: profiling.TableProfile, *, only: frozenset[ColumnName] | None = None
    ) -> None:
        """Record that a table looks like a log its long text fills, and what shortening saves.

        :meth:`handling` then suggests it, once it knows which columns look
        personal. A table whose text is all JSON, or that takes no cut for
        another reason, gets a question about its rows instead. A judge that
        read the table as something else has the last word. A judge pass names
        in ``only`` the columns no rule or hook changes; of the others, only a
        scrubbed one can take a cut.
        """
        text = profiled.long_text
        if text is None or profiled.clutter or not profiled.rows:
            return
        table = self.tables[profiled.table]
        key = self.key_of(table)
        time = profiled.time.column if profiled.time and profiled.time.indexed else None
        referring = self._referring(key)
        fact = LogFact(
            rows=profiled.rows,
            bytes=text.bytes,
            sampled=profiled.sampled,
            share=text.share,
            kept=KEPT,
            columns=tuple(
                LongColumn(
                    column=each.column,
                    characters=each.characters,
                    saving=each.saving,
                    documents=each.documents,
                )
                for each in text.columns
            ),
            named=log_named(table.name.name),
            time=time,
            referenced_by=referring,
            judged=profiled.log,
        )
        if not looks_like_a_log(
            named=fact.named,
            timed=time is not None,
            unreferenced=not referring,
            judged=profiled.log,
        ):
            return
        seq = self.fact(key, fact)
        if profiled.log is False:
            return
        cuts = {
            ColumnKey(key, each.column): _Cut(
                _why_shorten(key, fact, each), seq, plain=only is None or each.column in only
            )
            for each in fact.columns
            if not each.documents and _takes_a_cut(table, each.column, self.set_types)
        }
        self.cuts.update(cuts)
        if not cuts:
            named = " and ".join(str(each.column) for each in fact.columns)
            self._ask(
                key,
                f"{_log_words(key, fact)} Its long text is in {named}, which can't be cut short."
                f" {_rows_words(fact)} Does any copy need all of its rows?",
                "a log's old rows often take most of a copy's space, and only people who use"
                " the copies know whether they need them",
                about=(seq,),
            )

    def _referring(self, key: TableKey) -> tuple[TableKey, ...]:
        """The other tables that refer to ``key``: declared, or matched on a sample."""
        with self.refine.reading() as state:
            resolved = state.resolve(key)
            found = {
                record.subject.table
                for record in state.facts.values()
                if isinstance(record.fact, ReferenceFact)
                and record.contradicted is None
                and isinstance(record.subject, ColumnKey)
                and record.fact.parent.table in {key, resolved}
                and (
                    record.fact.declared
                    or (
                        record.fact.checked > 0
                        and profiling.matches(record.fact.matched, record.fact.checked)
                    )
                )
            }
        return tuple(sorted(found - {key, resolved}, key=str))

    def _cut_too(
        self, key: ColumnKey, rule: ScrubRule, reasoning: str, grounds: tuple[int, ...]
    ) -> tuple[ScrubRule, str, tuple[int, ...]]:
        """``rule`` with the cut its column already has, or that a judge pass would suggest.

        One proposal then says both. ``datadouble survey`` accepts the
        scrub it finds, and a cut waits for a person, so it stays out of that.
        """
        with self.refine.reading() as state:
            current = state.decision(state.resolve(key), Channel.HANDLING)
        held = current.choice if current is not None else None
        if isinstance(held, HandlingChoice) and isinstance(held.rule, ShortenRule):
            said = f"{reasoning}; it keeps the length the column is already shortened to"
            return rule.model_copy(update={"shorten": held.rule.shorten}), said, grounds
        cut = self.cuts.pop(key, None) if self.answering is not None else None
        if cut is None:
            return rule, reasoning, grounds
        both = rule.model_copy(update={"shorten": ShortenOptions(characters=KEPT)})
        return both, f"{reasoning}; {cut.why} {_SCRUBBED_FIRST}", (*grounds, cut.fact)

    def _shorten(self, personal: Collection[ColumnKey]) -> None:
        """Suggest shortening the long columns, and accept none of it.

        A column that looks personal gets no suggestion by itself, since
        shortening hides nothing: only one that is scrubbed gets a cut, inside
        its ``scrub`` rule. Nor does one that a question is open about, or a
        path in it, since the answer may be a rule. A column with any other rule
        is short already, and one a person called public keeps the reason they gave.
        """
        for key, cut in self.cuts.items():
            with self.refine.reading() as state:
                resolved = state.resolve(key)
                about = [
                    record
                    for record in state.decisions.values()
                    if record.channel is Channel.HANDLING and _in(record.subject, resolved)
                ]
                asked = any(_in(record.subject, resolved) for record in state.open_questions())
            live = [record.choice for record in about if record.status in _LIVE]
            rules = [c.rule for c in live if isinstance(c, HandlingChoice) and c.rule is not None]
            why = cut.why
            rule: Rule = ShortenRule(shorten=ShortenOptions(characters=KEPT))
            if len(live) == 1 and len(rules) == 1 and isinstance(rules[0], ScrubRule):
                if rules[0].shorten is not None:
                    continue
                rule = rules[0].model_copy(update={"shorten": ShortenOptions(characters=KEPT)})
                why = f"{why} {_SCRUBBED_FIRST}"
            elif not cut.plain or key in personal or asked or any(c != _REAL for c in live):
                continue
            else:
                why = f"{why} {_STILL_REAL}"
            choice = handling_of(rule)
            # Nobody is asked twice about a suggestion they turned down.
            if not any(record.choice == choice for record in about):
                self._suggest(key, _Finding(choice, why, (cut.fact,)))
        self.cuts.clear()

    def _grounds(self, subject: SubjectKey) -> tuple[int, ...]:
        return tuple(self.grounds.get(subject, ()))

    def _sizes(self, bundle: profiling.Bundle) -> None:
        """Accept the size that copies every table whole, and propose sizes seeded from roots."""
        whole = next(size for size in bundle.sizes if size.days is None)
        pipeline = self.refine.state.header.pipeline
        decided = self._decide(
            SizeKey(ALL),
            SizesChoice(seeds={"*": "TRUE"}),
            f"every table whole: about {whole.rows:,} rows and {whole.bytes:,} bytes",
        )
        core, offered = self.core(Counted(bundle.tables, bundle.sizes, bundle.parents))
        rendered = (
            f" The survey rendered only {pipeline}-{ALL}, which copies every table whole."
            if decided
            else f" The pipeline's own specs already have a size named {ALL} that differs, so"
            " the survey proposed its own beside it and asked which it should be. Until someone"
            f" decides, {pipeline}-{ALL} keeps its own seeds, and the decisions the survey"
            " accepted render into it."
        )
        if not offered:
            self._ask(
                None,
                "The survey proposed no size seeded from a core table. Which sizes does this"
                " pipeline need, and who uses each?"
                + rendered
                + " A size usually seeds a few root tables and follows references down from them.",
                "only the people who use the copies know which sizes they need",
                about=core,
            )
            return
        ways = " ".join(
            f"{name}: {seeding.described(way, window)}." for name, way, window, _ in offered
        )
        self._ask(
            None,
            f"{self._roots()} The survey proposes sizes seeded from it and accepts none. {ways}"
            " Accept one, change its window, or pick another core table, in the Sizes area."
            + rendered,
            "which table a copy starts from, and how far back, is for the people who use it",
            about=(*(seq for _, _, _, seq in offered), *core),
        )

    def core(
        self, counted: Counted
    ) -> tuple[tuple[int, ...], list[tuple[str, seeding.Way, seeding.Window, int]]]:
        """Record the ranking of core tables and its estimates, and propose a size per way.

        The ranking is the survey's own, from what it recorded, so the
        estimates are of the trees its proposals seed. Each root gets a
        proposal for each way to seed it, at the shortest window of 30 days
        or more.
        """
        with self.refine.reading() as state:
            found, ranked = seeding.ranking(state, case_sensitive=self.refine.case_sensitive)
        facts = seeding.core_facts(found, ranked)
        core = {key: self.fact(key, fact) for key, fact in facts.items()}
        self._seeds(found, ranked, counted)
        with self.refine.reading() as state:
            ways = [way for way in seeding.choices(state) if facts[way.root].role is CoreRole.ROOT]
            offers: list[tuple[str, seeding.Way, seeding.Window, SizesChoice]] = []
            saves: dict[str, int] = {}
            for way in ways:
                days = seeding.default_days([window.days for window in way.windows])
                window = next((w for w in way.windows if w.days == days), None)
                if window is not None:
                    name = seeding.size_name(way, window.days)
                    choice = seeding.proposal(state, way, window)
                    offers.append((name, way, window, choice))
                    if choice.on_missing:
                        # A size can't be estimated when a file it reads leaves its rows to a
                        # Jailer model. It is proposed without the number.
                        with contextlib.suppress(RefusedError):
                            saves[name], _ = effects.saved(
                                state,
                                choice,
                                self.refine.subsets,
                                case_sensitive=self.refine.case_sensitive,
                            )
        offered: list[tuple[str, seeding.Way, seeding.Window, int]] = []
        for name, way, window, choice in offers:
            reasoning = (
                f"{way.root} is a core table, and this size seeds {seeding.described(way, window)}"
            )
            if saves.get(name):
                reasoning += (
                    f". Copying the rows it clears instead would add about {saves[name]:,} rows"
                )
            rests_on = (way.core, *(() if window.fact is None else (window.fact,)))
            seq = self._offer(SizeKey(name), choice, reasoning, rests_on)
            if seq is not None:
                offered.append((name, way, window, seq))
        return tuple(core.values()), offered

    def _seeds(
        self, found: seeding.Graph, ranked: Sequence[roots.Ranked], windowed: Counted
    ) -> None:
        """A ``seed`` fact for each way to seed each ranked candidate, at each window.

        A way seeded by a child takes the parents profiling counted for that
        child and reference, or, where it counted none, the expected share of
        the core table that the window's child rows refer to. Rows and bytes
        are of the tree the survey's own ranking gives the candidate.
        """
        windows = self._time_windows(windowed)
        counts = {
            (self._key(c.parent), self._key(c.child), c.reference, c.column, c.days): c.parents
            for c in windowed.parents
        }
        rows_of = {node.name: node.rows for node in found.nodes}
        for each in (each for each in ranked if each.role is not CoreRole.LOOKUP):
            root = found.keys[each.table]
            seeded: list[tuple[Seeding, TableKey, ColumnName | None]] = [(Seeding.OWN, root, None)]
            if each.busiest is not None:
                child = found.keys[each.busiest.child]
                seeded.append((Seeding.CHILD, child, each.busiest.column))
            for how, table, reference in seeded:
                if table not in windows:
                    continue
                column, counted = windows[table]
                for days, rows, estimated, condition in counted:
                    selected, guessed = rows, estimated
                    if reference is not None:
                        exact = counts.get((root, table, reference, column, days))
                        guessed = exact is None
                        selected = (
                            roots.expected_parents(rows_of[each.table], rows)
                            if exact is None
                            else exact
                        )
                    size_rows, size = roots.estimate(found.nodes, each, selected)
                    fact = SeedFact(
                        seeding=how,
                        table=table,
                        column=column,
                        days=days,
                        condition=condition,
                        selected=selected,
                        rows=size_rows,
                        bytes=size,
                        estimated=guessed,
                    )
                    self.fact(root, fact)

    def _time_windows(
        self, windowed: Counted
    ) -> dict[TableKey, tuple[ColumnName, list[tuple[int, int, bool, str]]]]:
        """Each table's time column, and each window's rows and condition, where both are known."""
        conditions = {size.days: size.seeds for size in windowed.sizes if size.days is not None}
        found: dict[TableKey, tuple[ColumnName, list[tuple[int, int, bool, str]]]] = {}
        for table in windowed.tables:
            if table.time is None:
                continue
            counted = [
                (window.days, window.rows, window.estimated, condition)
                for window in table.time.windows
                if window.days is not None
                and window.rows is not None
                and (condition := conditions.get(window.days, {}).get(table.table)) is not None
            ]
            found[self._key(table.table)] = (table.time.column, counted)
        return found

    def _roots(self) -> str:
        """The roots the survey found, in words."""
        with self.refine.reading() as state:
            held = seeding.held(state)
        said = [
            f"{key} looks like a core table: {seeding.counted(fact.tables, 'table')} and"
            f" {fact.share:.0%} of rows descend from it."
            for key, (_, fact) in sorted(held.items(), key=lambda each: each[1][1].rank or 0)
            if fact.role is CoreRole.ROOT
        ]
        return " ".join(said)

    def _offer(
        self, subject: SizeKey, choice: SizesChoice, reasoning: str, rests_on: tuple[int, ...]
    ) -> int | None:
        """Propose a size without accepting it, unless one is live or a person turned it down."""
        with self.refine.reading() as state:
            if any(
                record.subject == subject
                and (record.status in _LIVE or record.decided_by != sessions.SURVEY_ACTOR)
                for record in state.decisions.values()
            ):
                return None
        self.decisions += 1
        return self._propose(subject, choice, reasoning, rests_on)


class _Cut(NamedTuple):
    """Why a long column is worth shortening, and the ``log`` fact that says so."""

    why: str
    fact: int
    plain: bool
    """Whether the column could be shortened by itself: no rule or hook changes it."""


_REAL = HandlingChoice(method=Method.KEEP_REAL)
_STILL_REAL = (
    "This only saves space: the text it keeps is real, so it doesn't anonymize the column. If the"
    " text can hold personal data, scrub it and shorten it together."
)
_SCRUBBED_FIRST = "The whole text is scrubbed before it is cut."


def _in(subject: SubjectKey | None, column: SubjectKey) -> bool:
    """Whether ``subject`` is ``column``, or a JSON path in it."""
    return subject == column or (isinstance(subject, PathKey) and subject.column == column)


def _takes_a_cut(table: Table, name: ColumnName, set_types: tuple[str, ...]) -> bool:
    """Whether a build could shorten the column: not a key, unique, set or generated one."""
    column = table.column(name)
    keys = {*table.primary_key, *(c for fk in table.foreign_keys for c in fk.columns)}
    return (
        column is not None
        and column.kind is ColumnKind.TEXT
        and column.generated_from is None
        and not column.unique
        and column.type not in set_types
        and name not in keys
    )


def _log_words(key: TableKey, fact: LogFact) -> str:
    """The signs that a table is a log, in a sentence, and the tables that refer to it."""
    signs = [
        *(["its name says so"] if fact.named else []),
        *([f"{fact.time} leads an index"] if fact.time is not None else []),
        *([] if fact.referenced_by else ["no table is known to refer to it"]),
        *(["the judge model read it as one"] if fact.judged else []),
    ]
    said = f"{key} looks like a log: {', '.join(signs)}, and long text is {fact.share:.0%} of it."
    if fact.referenced_by:
        shown = ", ".join(map(str, fact.referenced_by[:3]))
        more = len(fact.referenced_by) - 3
        said += f" But {shown}{f' and {more} more' if more > 0 else ''}"
        said += f" {'refers' if len(fact.referenced_by) == 1 else 'refer'} to it."
    return said


def _rows_words(fact: LogFact) -> str:
    """The other ways to make a log smaller: fewer rows, or none."""
    recent = (
        "a size's seed can keep only its recent rows"
        if fact.time is None
        else f"a size's seed can keep only its recent rows, by {fact.time}"
    )
    return f"To save more, {recent}, or the table can be copied empty."


def _why_shorten(key: TableKey, fact: LogFact, column: LongColumn) -> str:
    """Why to shorten ``column``, with what it saves and what else would, as whole sentences."""
    return (
        f"{_log_words(key, fact)} {column.column} averages about {column.characters:,}"
        f" characters, and keeping the first {fact.kept} saves about"
        f" {size_words(column.saving)} of the table's {size_words(fact.bytes)}."
        f" {_rows_words(fact)}"
    )


def _at(path: str, gaps: Sequence[profiling.Gap]) -> str:
    """What ``gaps`` found at one JSON path, with severity; empty if they name nothing there."""
    return "; ".join(
        f"{gap.paths[path]} ({gap.severity} finding)" for gap in gaps if gap.paths.get(path)
    )


def _volume(profiled: profiling.TableProfile) -> VolumeFact:
    return VolumeFact(rows=profiled.rows, bytes=profiled.bytes, written=profiled.written)


def _overlaps(subject: SubjectKey, choice: Choice, record: DecisionRecord) -> bool:
    """Whether ``record`` rules on a column while ``choice`` rules on a JSON path inside it.

    Or the other way round: a column takes a rule for all of it or rules for
    paths inside it, not both, so the two can't both be accepted.
    """
    if not isinstance(choice, HandlingChoice) or choice.rule is None:
        return False
    other = record.choice
    if not isinstance(other, HandlingChoice) or other.rule is None:
        return False
    found = record.subject
    return (isinstance(subject, PathKey) and subject.column == found) or (
        isinstance(found, PathKey) and found.column == subject
    )


def _said(choice: Choice) -> str:
    return choice.model_dump_json(exclude_defaults=True, exclude={"channel"})


def _by(record: DecisionRecord) -> str:
    if record.proposed_by.kind is ActorKind.UNKNOWN:
        who = "from the pipeline's spec files"
    else:
        who = f"by {record.proposed_by.id}"
    return f"{record.status.value} {who}"


def _reason(reasoning: str | None, grounds: list[str]) -> str:
    """Reasoning on one line, with the facts it rests on, in words."""
    said = " ".join((reasoning or "no reason given").split())
    if grounds:
        said += f", resting on {'; '.join(grounds)}"
    return said


def within(key: ColumnKey, path: str | None) -> ColumnKey | PathKey | None:
    """The column, or the JSON path inside it in its normal form; None for a hidden path."""
    if path is None:
        return key
    try:
        return PathKey(key, normal_path(path))
    except SubjectKeyError:
        return None
