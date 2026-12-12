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
  the column, or one on each JSON path of a ``paths`` rule.
- A personal-looking column no rule fits, or a path of a ``paths`` rule that no
  subject key can name: a question about the column.
- A table nothing has written to for a year: a question about the table.
- The time windows: a ``sizes`` decision for each, named ``all`` and ``<n>d``,
  each window's size extending ``all``, and a question asking which sizes the
  pipeline needs.

The session accepts every decision it proposes, so the specs render, and each
stays unreviewed until a person accepts it. When the pipeline's hand-written
specs already propose a decision on the subject's channel (drift), the survey
accepts that proposal if it makes the same choice, and otherwise decides
nothing there, so a person decides between them.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from datadouble.boundary import require_inside
from datadouble.catalog import Catalog, Table
from datadouble.names import SpecName
from datadouble.registry import Registry
from datadouble.spec import LoadedSpec, PathsRule, Rule, read_spec
from datadouble.survey import profiling, render
from datadouble.survey import session as sessions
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
from datadouble.survey.model import (
    Channel,
    Choice,
    CountFact,
    DecisionAccepted,
    DecisionProposed,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    DistinctFact,
    Fact,
    FactObserved,
    LabelFact,
    QuestionAsked,
    ReferenceFact,
    RelationsChoice,
    SessionMode,
    ShapeFact,
    SizesChoice,
    SpecRendered,
    StructureFact,
    VerdictFact,
    VolumeFact,
)
from datadouble.survey.state import SurveyError

ALL = "all"
"""The size that copies every table whole, which each time window's size extends."""

_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})
_UNREVIEWED = "it stays unreviewed until a person accepts it"
_ACCEPTED = f"the survey accepts its own finding; {_UNREVIEWED}"
_GROUNDS = frozenset({"shape", "label", "verdict"})
"""The facts a handling decision rests on: what the values, the span model and the judge showed."""


class SurveyRunError(SurveyError):
    """A survey that can't start or finish."""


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
        message = (
            f"{options.state} already holds a survey; a survey runs once for a pipeline, and"
            " refine serve carries it on"
        )
        raise SurveyRunError(message)
    loaded = read_spec(path)
    files = (
        sessions.pipeline_files(options.specs, options.pipeline) if options.specs.is_dir() else {}
    )
    ours = path.name in files and path.resolve().parent == options.specs.resolve()
    _check_base(path, loaded, options.pipeline, ours=ours)
    spec, text = loaded.spec, path.read_text(encoding="utf-8")
    profiled = profiling.profile(spec, registry, options.profiling)
    started = sessions.Options(
        owner=options.owner,
        pipeline=options.pipeline,
        table_parts=_table_parts(profiled.catalog),
        specs=options.specs if files else None,
        mode=SessionMode.SURVEY,
    )
    refine = sessions.Refine.start(options.state, started)
    try:
        recorder = _Recorder(refine, profiled)
        recorder.run()
        written = _render(refine, files, text, options.specs)
        refine.finish(
            f"the survey recorded {recorder.facts} facts, {recorder.decisions} decisions and"
            f" {recorder.questions} questions, and rendered {len(written)} specs"
        )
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
    ("exclude",),
    ("structure_only",),
    ("anonymize",),
    ("subset", "seeds"),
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
    """Write every spec the survey renders into ``directory``, and record each one."""
    with refine.reading() as state:
        rendered = render.render(state)
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, spec in rendered.items():
        file = render.spec_file(name)
        existing = files.get(file)
        if existing is None and spec.extends is None:
            existing = text
        output = spec.text(existing)
        path = directory / file
        path.write_text(output, encoding="utf-8")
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


class _Recorder:
    """Writes what profiling found into the survey, as the survey session."""

    def __init__(self, refine: sessions.Refine, profiled: profiling.Profiled) -> None:
        self.refine = refine
        self.bundle = profiled.bundle
        self.catalog = profiled.catalog
        self.tables = {str(t.name): t for t in profiled.catalog.tables}
        self.grounds: dict[SubjectKey, list[int]] = {}
        self.facts = 0
        self.decisions = 0
        self.questions = 0
        self.model = None if self.bundle.classifier is None else self.bundle.classifier.model

    def run(self) -> None:
        windows: dict[int, list[int]] = {}
        for table in self.bundle.tables:
            self._table(table, windows)
        for reference in self.bundle.references:
            self._reference(reference)
        self._handling()
        self._sizes(windows)

    # Writing

    def _fact(self, subject: SubjectKey, fact: Fact) -> int:
        event = FactObserved(actor=sessions.SURVEY_ACTOR, subject=subject, fact=fact)
        seq = self.refine.record(event).seq
        self.facts += 1
        if fact.fact in _GROUNDS:
            self.grounds.setdefault(subject, []).append(seq)
        return seq

    def _decide(
        self, subject: SubjectKey, choice: Choice, reasoning: str, rests_on: tuple[int, ...] = ()
    ) -> bool:
        """Propose and accept a decision, unless the subject's channel has one already.

        A proposal there comes from the pipeline's hand-written specs (drift).
        When it makes the same choice, the survey accepts it; otherwise a person
        decides between it and what the survey found. False when the survey
        decided nothing.
        """
        channel = Channel(choice.channel)
        with self.refine.reading() as state:
            resolved = state.resolve(subject)
            live = [
                record
                for record in state.decisions.values()
                if record.subject == resolved
                and record.channel is channel
                and record.status in _LIVE
            ]
        if live:
            same = next((r for r in live if r.choice == choice), None)
            if same is None or same.status is not DecisionStatus.PROPOSED:
                return False
            accepted = same.id
        else:
            accepted = None
        if accepted is None:
            proposed = self.refine.record(
                DecisionProposed(
                    actor=sessions.SURVEY_ACTOR,
                    subject=subject,
                    choice=choice,
                    rests_on=rests_on,
                    reasoning=reasoning,
                )
            )
            accepted, why = proposed.seq, _ACCEPTED
        else:
            why = f"the pipeline's spec files make the same choice, and {reasoning}; {_UNREVIEWED}"
        self.refine.record(
            DecisionAccepted(
                actor=sessions.SURVEY_ACTOR, subject=subject, decision=accepted, reasoning=why
            )
        )
        self.decisions += 1
        return True

    def _ask(self, subject: SubjectKey | None, question: str, reasoning: str) -> None:
        self.refine.record(
            QuestionAsked(
                actor=sessions.SURVEY_ACTOR,
                subject=subject,
                question=question,
                reasoning=reasoning,
            )
        )
        self.questions += 1

    # Tables and columns

    def _table(self, profiled: profiling.TableProfile, windows: dict[int, list[int]]) -> None:
        found = self.tables[profiled.table]
        key = TableKey(found.name.parts)
        self._fact(key, _volume(profiled))
        if profiled.time is not None:
            conditions = {
                size.days: size.seeds.get(profiled.table)
                for size in self.bundle.sizes
                if size.days is not None
            }
            for window in profiled.time.windows:
                condition = conditions.get(window.days) if window.days is not None else None
                if window.days is None or window.rows is None or condition is None:
                    continue
                fact = CountFact(rows=window.rows, condition=condition, estimated=window.estimated)
                windows.setdefault(window.days, []).append(self._fact(key, fact))
        for column in found.columns:
            try:
                structure = StructureFact(
                    kind=column.kind, type=column.type, nullable=column.nullable
                )
            except ValidationError:
                continue
            self._fact(ColumnKey(key, column.name), structure)
        for shaped in profiled.shapes:
            column_key = ColumnKey(key, shaped.column)
            self._fact(column_key, ShapeFact(**shaped.shape.model_dump()))
            for path, shape in shaped.paths.items():
                self._fact(PathKey(column_key, path), ShapeFact(**shape.model_dump()))
        for noted in profiled.columns:
            self._column(ColumnKey(key, noted.column), noted)
        self._disposition(key, profiled)

    def _column(self, key: ColumnKey, column: profiling.ColumnProfile) -> None:
        if column.sampled:
            self._fact(key, DistinctFact(sampled=column.sampled, distinct=column.distinct))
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
                ),
            )
            for verdict in column.verdicts
        )
        for path, fact in judged:
            subject = within(key, path)
            if subject is not None:
                self._fact(subject, fact)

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

    def _reference(self, reference: profiling.InferredReference) -> None:
        child = self.tables[reference.child]
        parent = self.tables[reference.parent]
        key = ColumnKey(TableKey(child.name.parts), reference.column)
        target = ColumnKey(TableKey(parent.name.parts), reference.key)
        fact = ReferenceFact(parent=target, checked=reference.checked, matched=reference.matched)
        seq = self._fact(key, fact)
        if profiling.holds(reference):
            self._decide(
                key,
                RelationsChoice(parent=target),
                f"{reference.matched} of {reference.checked} sampled values of {key} are"
                f" keys of {target}, and the name says it refers to it",
                (seq,),
            )

    def _handling(self) -> None:
        for gap in self.bundle.gaps:
            table = self.tables[gap.table]
            key = ColumnKey(TableKey(table.name.parts), gap.column)
            if gap.advised is None:
                self._ask(
                    key,
                    f"{key} looks personal ({gap.found}), and no rule fits it:"
                    f" {gap.recommendation}. How should it be handled?",
                    "the survey found no rule that fits the column, so a person decides",
                )
        for table_name, rules in self.bundle.suggestions.anonymize.items():
            table = self.tables[table_name]
            for column, rule in rules.items():
                key = ColumnKey(TableKey(table.name.parts), column)
                self._rule(table, key, rule)

    def _rule(self, table: Table, key: ColumnKey, rule: Rule) -> None:
        gap = next(
            g for g in self.bundle.gaps if g.table == str(table.name) and g.advised == key.column
        )
        reasoning = f"{gap.found} ({gap.severity} finding): {gap.recommendation}"
        if not isinstance(rule, PathsRule):
            self._decide(key, handling_of(rule), reasoning, self._grounds(key))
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
                self._decide(subject, handling_of(inner), reasoning, self._grounds(subject))

    def _grounds(self, subject: SubjectKey) -> tuple[int, ...]:
        return tuple(self.grounds.get(subject, ()))

    def _sizes(self, windows: Mapping[int, list[int]]) -> None:
        excluded = {t.table for t in self.bundle.tables if t.clutter}
        whole = next(size for size in self.bundle.sizes if size.days is None)
        pipeline = self.refine.state.header.pipeline
        decided = self._decide(
            SizeKey(ALL),
            SizesChoice(seeds={"*": "TRUE"}),
            f"every table whole: about {whole.rows:,} rows and {whole.bytes:,} bytes",
        )
        named = [f"{pipeline}-{ALL}"] if decided else []
        for size in self.bundle.sizes if decided else ():
            if size.days is None:
                continue
            seeds = {
                table: condition
                for table, condition in size.seeds.items()
                if table != "*" and table not in excluded
            }
            if not seeds:
                continue
            name = f"{size.days}d"
            self._decide(
                SizeKey(name),
                SizesChoice(extends=ALL, seeds=seeds),
                f"every table with a time column cut to the rows written in the last"
                f" {size.days} days, and the rest whole: about {size.rows:,} rows and"
                f" {size.bytes:,} bytes",
                tuple(windows.get(size.days, ())),
            )
            named.append(f"{pipeline}-{name}")
        rendered = (
            f" The survey rendered {', '.join(named)}: one copy of every table, and one cut to"
            " each time window."
            if named
            else f" The pipeline's own specs already have a size named {ALL}, so the survey"
            " rendered none."
        )
        self._ask(
            None,
            "Which sizes does this pipeline need, and who uses each?"
            + rendered
            + " A size usually seeds a few root tables and follows references from them.",
            "only the people who use the copies know which sizes they need",
        )


def _volume(profiled: profiling.TableProfile) -> VolumeFact:
    return VolumeFact(rows=profiled.rows, bytes=profiled.bytes, written=profiled.written)


def within(key: ColumnKey, path: str | None) -> ColumnKey | PathKey | None:
    """The column, or the JSON path inside it in its normal form; None for a hidden path."""
    if path is None:
        return key
    try:
        return PathKey(key, normal_path(path))
    except SubjectKeyError:
        return None
