# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Drift: what a pipeline's spec files say that its survey doesn't.

People edit specs by hand. When a session opens, :func:`drift` compares each
spec file with what the survey renders and returns a proposal for every
difference in the settings the survey owns, by the ``unknown`` actor, since
nobody knows who made the edit. A person accepts or rejects each one. A spec
with no survey behind it is all drift, so a session can start from specs
written by hand: accept the proposals, and the survey renders the same specs.

Drift never accepts anything, and it proposes nothing it has already
proposed and nobody has decided. Nor does it propose again what a file still
says after a person turned it down: a value drift proposed last for a
subject's channel and that was rejected or superseded since, or, where drift
never proposed one, a value a person's own decision there had and that was
turned down. A file that changes to another value is proposed again. What a
survey can't hold, it asks about instead, as a question by the same actor.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from pydantic import JsonValue, TypeAdapter, ValidationError

from datadouble.locales import Detector
from datadouble.names import ColumnName
from datadouble.spec import (
    EXTENDS,
    ExpressionRule,
    FakerRule,
    FixedRule,
    FormatPreservingRule,
    HashRule,
    NullOptions,
    NullRule,
    OnMissing,
    PathsRule,
    Rule,
    ScrubRule,
    ShortenRule,
    anonymizes,
)
from datadouble.survey.keys import ColumnKey, PathKey, SizeKey, SubjectKey, normal_path
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    Choice,
    DecisionProposed,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    Evidence,
    HandlingChoice,
    Method,
    QuestionAsked,
    RelationParent,
    RelationsChoice,
    ScanEvidence,
    SizesChoice,
    public_reason,
)
from datadouble.survey.profiling import Signal
from datadouble.survey.render import (
    ALLOWING,
    EXCLUDE_TABLES,
    STRUCTURE_ONLY,
    TABLE_LISTS,
    Known,
    SpecFileError,
    allow_subject,
    allowed_kinds,
    fallback,
    known_tables,
    listed,
    lookup,
    misnamed,
    owned_table,
    public_reasons,
    read_document,
    scan_kinds,
    setting_name,
    settled,
    size_of,
    spelled_twice,
    strings,
    table_key,
    virtual_reference,
)
from datadouble.survey.state import DecisionRecord, State

UNKNOWN: Final = Actor(id="unknown", kind=ActorKind.UNKNOWN)
"""Who drift proposes as: whoever edited the spec, whom the survey can't name."""

type Drift = DecisionProposed | QuestionAsked
"""A proposal for a difference, or a question about one the survey can't hold."""

_RULES: TypeAdapter[dict[str, dict[str, Rule]]] = TypeAdapter(dict[str, dict[str, Rule]])
_METHODS: dict[type, Method] = {
    FakerRule: Method.FAKE,
    HashRule: Method.HASH,
    NullRule: Method.NULL,
    FormatPreservingRule: Method.FORMAT_PRESERVING,
    FixedRule: Method.FIXED,
    ScrubRule: Method.SCRUB,
    ExpressionRule: Method.EXPRESSION,
    ShortenRule: Method.SHORTEN,
}
_OWNED_BY_BASE = (
    *((path, setting_name(path)) for path in TABLE_LISTS),
    (("anonymize",), "anonymize"),
    (("verify", "pii_scan", "allow"), "verify.pii_scan.allow"),
    (("subset", "virtual_fks"), "subset.virtual_fks"),
)


@dataclass(frozen=True, slots=True)
class _Found:
    """A handling a spec file gives a column or JSON path."""

    choice: HandlingChoice
    evidence: tuple[Evidence, ...]
    file: str
    what: str
    """What the file does, as reasoning says it."""
    reason: str | None = None
    """For public data, why the values are public, as the file's comment says it: the
    reasoning drift proposes it with."""


def handling_of(rule: Rule) -> HandlingChoice:
    """The handling a spec's rule makes; an expression's condition moves to the handling."""
    if isinstance(rule, FixedRule) and rule.fixed is None:
        rule = NullRule(null=NullOptions())
    where = rule.where if isinstance(rule, ExpressionRule) else None
    bare = rule.model_copy(update={"where": None}) if isinstance(rule, ExpressionRule) else rule
    return HandlingChoice.model_validate(
        {"method": _METHODS[type(rule)], "rule": bare, "where": where}
    )


def _said(choice: Choice) -> str:
    return choice.model_dump_json(exclude_defaults=True, exclude={"channel"})


def _together(named: Sequence[RelationsChoice]) -> RelationsChoice | None:
    """The one choice several entries for a column make; None if a survey can't hold it."""
    if len(named) == 1:
        return named[0]
    found = [reference for choice in named for reference in choice.references]
    parents = tuple(
        RelationParent(parent=parent, when=when) for parent, when in found if when is not None
    )
    if len(parents) < len(found) or len({each.parent for each in parents}) < len(parents):
        return None
    return RelationsChoice(parents=parents)


def _against(current: DecisionRecord | None) -> str:
    if current is None:
        return "; the survey has no decision on it"
    return f"; {current.named} says {_said(current.choice)}"


def _scans(record: DecisionRecord) -> tuple[str, ...]:
    choice = record.choice
    allows = isinstance(choice, HandlingChoice) and choice.method in ALLOWING
    return scan_kinds(record.evidence) if allows else ()


_SIGNALS = frozenset(str(kind) for kind in Signal)


def _detector(kind: str) -> Signal | Detector:
    """A scan kind as evidence holds it: one of the survey's signals, if it is one."""
    return Signal(kind) if kind in _SIGNALS else Detector(kind)


_TURNED_DOWN = frozenset({DecisionStatus.REJECTED, DecisionStatus.SUPERSEDED})


def _same(
    record: DecisionRecord, choice: Choice, evidence: tuple[Evidence, ...], reasoning: str
) -> bool:
    """Whether ``record`` says what a file says; public data must give the same reason too."""
    return (
        record.choice == choice
        and _scans(record) == scan_kinds(evidence)
        and public_reason(record.choice, record.reasoning) == public_reason(choice, reasoning)
    )


@dataclass(slots=True)
class _Drift:
    state: State
    known: Known
    proposals: list[DecisionProposed] = field(default_factory=list[DecisionProposed])
    questions: list[QuestionAsked] = field(default_factory=list[QuestionAsked])
    settled: frozenset[SubjectKey] = frozenset()
    """Subjects someone decided after drift last asked about them."""
    unsure: set[SubjectKey] = field(default_factory=set[SubjectKey])
    """Subjects a file gives more than one rule, which drift asks about and proposes nothing for."""
    reasons: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    """By file, the reason each ``allow`` entry's comment gives for public data."""

    @property
    def parts(self) -> int:
        return self.state.header.table_parts

    def ask(
        self, subject: SubjectKey | None, question: str, choices: Iterable[Choice] = ()
    ) -> None:
        """Ask about ``subject`` once, offering the decisions the files give it, if they differ."""
        for record in self.state.open_questions():
            if record.subject == subject and record.question == question:
                return
        given = tuple(choices)
        offered = [choice for at, choice in enumerate(given) if choice not in given[:at]]
        self.questions.append(
            QuestionAsked(
                actor=UNKNOWN,
                subject=subject,
                question=question,
                choices=tuple(offered) if len(offered) > 1 else (),
            )
        )

    def propose(
        self,
        subject: SubjectKey,
        choice: Choice,
        reasoning: str,
        evidence: tuple[Evidence, ...] = (),
    ) -> None:
        resolved = self.state.resolve(subject)
        channel = Channel(choice.channel)
        history = [
            record
            for record in self.state.decisions.values()
            if record.subject == resolved and record.channel is channel
        ]
        if any(
            record.status is DecisionStatus.PROPOSED and _same(record, choice, evidence, reasoning)
            for record in history
        ):
            return
        drifted = [record for record in history if record.proposed_by == UNKNOWN]
        # What drift proposed last stands for what the file said then: a file that still says
        # it, after a person turned it down, has not changed.
        said = drifted[-1:] or history
        if any(
            record.status in _TURNED_DOWN and _same(record, choice, evidence, reasoning)
            for record in said
        ):
            return
        self.proposals.append(
            DecisionProposed(
                actor=UNKNOWN,
                subject=subject,
                choice=choice,
                reasoning=reasoning,
                evidence=evidence,
            )
        )

    # Sizes

    def size(
        self, file: str, size: str, base: str | None, document: Mapping[str, JsonValue]
    ) -> None:
        seeds = lookup(document, ("subset", "seeds"))
        written = {
            str(table): str(condition)
            for table, condition in (seeds.items() if isinstance(seeds, dict) else ())
        }
        key = SizeKey(size)
        current = self.state.decision(key, Channel.SIZES)
        # The survey owns a size's child edges only once its decision names some.
        owned = (
            current is not None
            and isinstance(current.choice, SizesChoice)
            and current.choice.follow is not None
        )
        down = lookup(document, ("subset", "follow", "down")) if owned else None
        follow = tuple(str(edge) for edge in down) if isinstance(down, list) else ()
        edges = lookup(document, ("subset", "edges"))
        # The same goes for its fallbacks.
        cleared = (
            current is not None
            and isinstance(current.choice, SizesChoice)
            and current.choice.on_missing is not None
        )
        on_missing = {
            str(edge): OnMissing(str(policy["on_missing"] or OnMissing.NULL.value))
            for edge, policy in (edges.items() if isinstance(edges, dict) else ())
            if isinstance(policy, dict) and fallback(policy)
        }
        choice = SizesChoice(
            extends=base,
            seeds=written,
            follow=follow if owned else None,
            on_missing=on_missing if cleared else None,
        )
        if current is not None and current.choice == choice:
            return
        self.propose(key, choice, f"{file} gives size {size} {_said(choice)}{_against(current)}")

    def inherited(self, file: str, size: str, document: Mapping[str, JsonValue]) -> None:
        for path, name in _OWNED_BY_BASE:
            if lookup(document, path):
                self.ask(
                    SizeKey(size),
                    f"{file} extends another spec and sets its own {name}. A survey decides"
                    f" {name} once for every size, so a size that extends another renders"
                    f" none of its own, and these entries would go. Should the base size take"
                    " them, or should they go?",
                )

    # Dispositions

    def given(self, document: Mapping[str, JsonValue]) -> dict[SubjectKey, Disposition]:
        """The dispositions a spec file gives the tables it names in full, and its patterns."""
        given: dict[SubjectKey, Disposition] = {}
        for setting, disposition in (
            (STRUCTURE_ONLY, Disposition.STRUCTURE_ONLY),
            (EXCLUDE_TABLES, Disposition.EXCLUDE),
        ):
            for name in strings(lookup(document, setting)):
                key = listed(name, self.parts, self.known)
                if key is not None:
                    given[self.state.resolve(key)] = disposition
        return given

    def dispositions(self, roots: Iterable[tuple[str, Mapping[str, JsonValue]]]) -> None:
        found: dict[SubjectKey, tuple[Disposition, str]] = {}
        for file, document in roots:
            for key, disposition in self.given(document).items():
                earlier = found.setdefault(key, (disposition, file))
                if earlier[0] is not disposition:
                    self.ask(
                        key,
                        f"{earlier[1]} gives {key} {earlier[0]} and {file} gives it"
                        f" {disposition}; a survey keeps one disposition for every size."
                        " Which should it be?",
                        (
                            DispositionChoice(disposition=earlier[0]),
                            DispositionChoice(disposition=disposition),
                        ),
                    )
        for key, (disposition, file) in sorted(found.items(), key=lambda entry: str(entry[0])):
            current = self.state.decision(key, Channel.DISPOSITION)
            choice = DispositionChoice(disposition=disposition)
            if current is None or current.choice != choice:
                reasoning = f"{file} gives {key} {disposition}{_against(current)}"
                self.propose(key, choice, reasoning)
        for record in self.state.accepted(Channel.DISPOSITION):
            keep = DispositionChoice(disposition=Disposition.KEEP)
            if record.subject not in found and record.choice != keep:
                reasoning = f"no spec excludes {record.subject} or copies it without rows"
                self.propose(record.subject, keep, reasoning + _against(record))

    # References

    def _virtual(
        self, file: str, document: Mapping[str, JsonValue]
    ) -> dict[SubjectKey, list[RelationsChoice]]:
        """The virtual references a spec declares, by child column; asks about any it can't hold."""
        written = lookup(document, ("subset", "virtual_fks"))
        found: dict[SubjectKey, list[RelationsChoice]] = {}
        for name, value in written.items() if isinstance(written, dict) else ():
            held = virtual_reference(name, value, self.parts, self.known)
            if held is None:
                self.ask(
                    None,
                    f"{file} declares the virtual reference {name!r}, which a survey can't"
                    " hold: it holds a column that refers to one column each of tables named"
                    " in full, so it leaves this one as written. Should it move into the"
                    " survey?",
                )
                continue
            found.setdefault(self.state.resolve(held[0]), []).append(held[1])
        return found

    def relations(self, roots: Iterable[tuple[str, Mapping[str, JsonValue]]]) -> None:
        found: dict[SubjectKey, tuple[RelationsChoice, str]] = {}
        unclear: set[SubjectKey] = set()
        for file, document in roots:
            for key, named in self._virtual(file, document).items():
                choice = _together(named)
                if choice is None:
                    unclear.add(key)
                    self.ask(
                        key,
                        f"{file} says {key} refers to several columns, not each once with a"
                        " condition of its own, which a survey can't hold. Which rows refer to"
                        " which?",
                    )
                    continue
                earlier = found.setdefault(key, (choice, file))
                if earlier[0] != choice:
                    self.ask(
                        key,
                        f"{earlier[1]} says {key} refers to {_said(earlier[0])} and {file} says"
                        f" {_said(choice)}; a survey keeps the same references for every size."
                        " Which should it be?",
                    )
        for key, (choice, file) in sorted(found.items(), key=lambda entry: str(entry[0])):
            current = self.state.decision(key, Channel.RELATIONS)
            if current is None or current.choice != choice:
                reasoning = f"{file} says {key} refers to {_said(choice)}{_against(current)}"
                self.propose(key, choice, reasoning)
        for record in self.state.accepted(Channel.RELATIONS):
            chosen = record.choice
            refers = isinstance(chosen, RelationsChoice) and bool(chosen.references)
            if record.subject not in found and record.subject not in unclear and refers:
                reasoning = f"no spec declares a virtual reference from {record.subject}"
                self.propose(record.subject, RelationsChoice(), reasoning + _against(record))

    # Handling

    def rules(self, file: str, document: Mapping[str, JsonValue]) -> dict[SubjectKey, _Found]:
        written = lookup(document, ("anonymize",))
        owned = {
            name: (table, entry)
            for name, entry in (written.items() if isinstance(written, dict) else ())
            if (table := owned_table(name, entry, self.parts, self.known)) is not None
        }
        for name in written if isinstance(written, dict) else ():
            if name not in owned:
                self.ask(
                    table_key(name, self.parts, self.known),
                    f"{file} anonymizes {name}, which a survey can't hold: it names tables in"
                    " full, one rule a column or JSON path, so it leaves these rules as"
                    " written. Should they move into the survey?",
                )
        try:
            rules = _RULES.validate_json(json.dumps({n: c for n, (_, c) in owned.items()}))
        except ValidationError as error:
            message = f"{file}: anonymize does not match the spec schema: {error}"
            raise SpecFileError(message) from None
        found: dict[SubjectKey, _Found] = {}
        for name, table_rules in rules.items():
            for column, rule in table_rules.items():
                key = ColumnKey(owned[name][0], ColumnName(column))
                if isinstance(rule, PathsRule):
                    twice = self.spelled_twice(file, key, rule)
                    for path, inner in rule.paths.items():
                        subject = PathKey(key, normal_path(path))
                        if subject not in twice:
                            self.found(found, subject, handling_of(inner), file)
                else:
                    self.found(found, key, handling_of(rule), file)
        return found

    def spelled_twice(self, file: str, column: ColumnKey, rule: PathsRule) -> set[PathKey]:
        """The paths ``rule`` writes twice, spelled two ways; asks which rule each should have."""
        twice: set[PathKey] = set()
        for spellings in spelled_twice({"paths": dict.fromkeys(rule.paths)}):
            subject = PathKey(column, normal_path(spellings[0]))
            twice.add(subject)
            self.unsure.add(self.state.resolve(subject))
            if self.state.resolve(subject) in self.settled:
                continue  # decided since drift asked: rendering writes it once
            written = " and ".join(repr(spelling) for spelling in spellings)
            self.ask(
                subject,
                f"{file} gives {column} a rule for each of the JSON paths {written}, which name"
                " the same values, since .* and [*] are the same step. A survey holds one"
                " rule a path, so rendering leaves the column as written. Which rule should"
                " it have?",
                (handling_of(rule.paths[spelling]) for spelling in spellings),
            )
        return twice

    def found(
        self,
        found: dict[SubjectKey, _Found],
        subject: SubjectKey,
        choice: HandlingChoice,
        file: str,
    ) -> None:
        found[self.state.resolve(subject)] = _Found(
            choice, (), file, f"{file} sets {subject} to {_said(choice)}"
        )

    def allowed(
        self, file: str, document: Mapping[str, JsonValue], found: dict[SubjectKey, _Found]
    ) -> None:
        written = lookup(document, ("verify", "pii_scan", "allow"))
        allowed: dict[SubjectKey, str] = {}
        for name, value in written.items() if isinstance(written, dict) else ():
            subject = allow_subject(name, self.parts, self.known)
            kinds = allowed_kinds(value)
            if subject is None or kinds is None:
                continue
            key = self.state.resolve(subject)
            earlier = allowed.setdefault(key, name)
            if earlier != name:
                found.pop(key, None)
                self.unsure.add(key)
                if key in self.settled:
                    continue
                self.ask(
                    key,
                    f"{file} allows findings in {key} twice, as {earlier!r} and {name!r}. A"
                    " survey holds one handling for it, so rendering leaves both as written."
                    " Which should it be?",
                )
                continue
            if key in self.unsure:
                continue
            if key in found:
                rule = found[key].choice.rule
                does = "shortens" if rule is not None and not anonymizes(rule) else "anonymizes"
                self.ask(
                    key,
                    f"{file} {does} {key} and also allows every {', '.join(kinds)} finding"
                    " the PII scan makes in it. A survey holds one handling for it, so the"
                    " rule stays and the allow entry goes. Is that right?",
                )
                continue
            evidence = tuple(ScanEvidence(scan=_detector(kind)) for kind in kinds)
            what = f"{file} allows every {', '.join(kinds)} finding the PII scan makes in {key}"
            reason = self.reasons.get(file, {}).get(name)
            method = Method.FALSE_ALARM if reason is None else Method.PUBLIC_DATA
            if reason is not None:
                what += ", as public data"
            found[key] = _Found(HandlingChoice(method=method), evidence, file, what, reason)

    def handling(self, roots: Iterable[tuple[str, Mapping[str, JsonValue]]]) -> None:
        found: dict[SubjectKey, _Found] = {}
        for file, document in roots:
            given = self.rules(file, document)
            self.allowed(file, document, given)
            for key, handling in given.items():
                earlier = found.setdefault(key, handling)
                if (earlier.choice, earlier.evidence, earlier.reason) != (
                    handling.choice,
                    handling.evidence,
                    handling.reason,
                ):
                    self.ask(
                        key,
                        f"{earlier.what}, and {handling.what}; a survey keeps one handling for"
                        " every size. Which should it be?",
                        (earlier.choice, handling.choice),
                    )
        for key, handling in sorted(found.items(), key=lambda entry: str(entry[0])):
            current = self.state.decision(key, Channel.HANDLING)
            reasoning = handling.reason or handling.what + _against(current)
            if current is None or not _same(current, handling.choice, handling.evidence, reasoning):
                self.propose(key, handling.choice, reasoning, handling.evidence)
        for record in self.state.accepted(Channel.HANDLING):
            choice = record.choice
            keeps = isinstance(choice, HandlingChoice) and choice.rule is None
            if record.subject in self.unsure:
                continue
            if record.subject not in found and not (keeps and not _scans(record)):
                reasoning = (
                    f"no spec anonymizes {record.subject} or allows findings in it, so it keeps"
                    " real values"
                )
                keep = HandlingChoice(method=Method.KEEP_REAL)
                self.propose(record.subject, keep, reasoning + _against(record))


def drift(state: State, files: Mapping[str, str]) -> list[Drift]:
    """Proposals for every difference between a pipeline's spec files and its survey.

    ``files`` maps each spec file's name, such as ``crm-qa.yml``, to its
    text. Each must be named ``<pipeline>-<size>.yml`` for the spec it holds,
    and a size that extends another names that size's file. Proposals come
    first, sizes then dispositions then handling then references, and
    questions last.
    """
    run = _Drift(state, known_tables(state), settled=settled(state))
    run.reasons = {file: public_reasons(text) for file, text in files.items()}
    pipeline = state.header.pipeline
    documents = {file: read_document(text, file) for file, text in sorted(files.items())}
    sizes: dict[str, str] = {}
    for file, document in documents.items():
        unread = misnamed(pipeline, file, document)
        size = size_of(pipeline, document.get("name"))
        if unread is not None or size is None:
            run.ask(None, f"{unread}. Should it be renamed?")
        else:
            sizes[file] = size
    roots: list[tuple[str, Mapping[str, JsonValue]]] = []
    for file, size in sizes.items():
        document = documents[file]
        extends = document.get(EXTENDS)
        base = sizes.get(extends) if isinstance(extends, str) else None
        if extends is None:
            roots.append((file, document))
        elif base is None:
            run.ask(
                SizeKey(size),
                f"{file} extends {extends!r}, which isn't the file of another size of this"
                " pipeline, so the survey can't take this size. Which size should it narrow?",
            )
            continue
        else:
            run.inherited(file, size, document)
        run.size(file, size, base, document)
    if roots:
        run.dispositions(roots)
        run.handling(roots)
        run.relations(roots)
    return [*run.proposals, *run.questions]
