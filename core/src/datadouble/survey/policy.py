# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Policies: a rule stated once that decides every subject it selects.

A policy is a subject of its own, ``policy/<name>``, whose decision on the
``policy`` channel holds the rule in plain words, a selector, and the
decision it makes. Only a person accepts one. This module says which
subjects a policy selects and why; :class:`~datadouble.survey.session.Refine`
writes the decisions, as the policy's own actor.

A selector's conditions all hold for a subject it selects:

- ``subjects``: a glob over the subject's key, such as ``crm.*.email``;
- ``columns``: a glob over a column's name, or for a JSON path the name of
  the column that holds it;
- ``verdicts``: the kind the subject's latest verdict that still holds gives.

Globs are the shell's, ``*``, ``?`` and ``[...]``, and follow the spec's
``case_sensitive`` setting. A policy that decides a disposition selects
tables; one that decides a handling selects columns and JSON paths, though
never a JSON path it can't decide, such as one an expression would rewrite.
"""

import fnmatch
from collections.abc import Iterator
from dataclasses import dataclass

from datadouble.spec import ExpressionRule, FakerRule, ScrubRule, ShortenRule, shortens
from datadouble.survey.keys import ColumnKey, PathKey, PolicyKey, SubjectKey, TableKey
from datadouble.survey.model import (
    Channel,
    Choice,
    DecisionStatus,
    DispositionChoice,
    HandlingChoice,
    PolicyChoice,
    VerdictFact,
)
from datadouble.survey.state import (
    DecisionRecord,
    State,
    SurveyError,
    protects,
    shortening,
    with_cut,
)

_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})


@dataclass(frozen=True, slots=True)
class Match:
    """A subject a policy selects, and the facts that made it match."""

    subject: SubjectKey
    grounds: tuple[int, ...]
    """The verdict a ``verdicts`` condition matched, which the decision rests on."""


def _fits(glob: str, text: str, *, case_sensitive: bool) -> bool:
    if case_sensitive:
        return fnmatch.fnmatchcase(text, glob)
    return fnmatch.fnmatchcase(text.casefold(), glob.casefold())


def verdict(state: State, key: SubjectKey) -> int | None:
    """The subject's latest verdict fact that still holds, if it has one."""
    record = state.subjects.get(key)
    if record is None:
        return None
    for seq in reversed(record.facts):
        fact = state.facts[seq]
        if isinstance(fact.fact, VerdictFact) and fact.contradicted is None:
            return seq
    return None


def column_name(key: ColumnKey | PathKey) -> str:
    """The name of a column, or of the column a JSON path is in."""
    return str(key.column if isinstance(key, ColumnKey) else key.column.column)


def _takes(choice: PolicyChoice, key: SubjectKey) -> bool:
    """Whether the policy's decision can be made about ``key`` at all."""
    decides = choice.decides
    if isinstance(decides, DispositionChoice):
        return isinstance(key, TableKey)
    if isinstance(key, ColumnKey):
        return True
    rule = decides.rule
    return isinstance(key, PathKey) and not (
        isinstance(rule, ExpressionRule)
        or (isinstance(rule, FakerRule) and rule.unique)
        or shortens(rule)
    )


def _named(choice: PolicyChoice, key: SubjectKey, *, case_sensitive: bool) -> bool:
    """Whether the selector's globs over keys and column names match ``key``."""
    selector = choice.selector
    if selector.subjects and not any(
        _fits(glob, str(key), case_sensitive=case_sensitive) for glob in selector.subjects
    ):
        return False
    return not selector.columns or (
        isinstance(key, ColumnKey | PathKey)
        and any(
            _fits(glob, column_name(key), case_sensitive=case_sensitive)
            for glob in selector.columns
        )
    )


def selects(
    state: State, choice: PolicyChoice, key: SubjectKey, *, case_sensitive: bool
) -> Match | None:
    """How the policy selects ``key``, or None when it doesn't."""
    if not (_takes(choice, key) and _named(choice, key, case_sensitive=case_sensitive)):
        return None
    selector = choice.selector
    if not selector.verdicts:
        return Match(key, ())
    seq = verdict(state, key)
    if seq is None:
        return None
    found = state.facts[seq].fact
    if not (isinstance(found, VerdictFact) and found.kind in selector.verdicts):
        return None
    return Match(key, (seq,))


def table_of(key: TableKey | ColumnKey | PathKey) -> TableKey:
    """The table a table, column or JSON path is, or is in."""
    if isinstance(key, PathKey):
        return key.column.table
    return key.table if isinstance(key, ColumnKey) else key


def candidates(state: State, choice: PolicyChoice) -> Iterator[SubjectKey]:
    """Every subject the policy's decision could be about, in key order.

    Tables count when only their columns have history, as most tables do.
    """
    found: set[SubjectKey] = set()
    for key in state.subjects:
        if not isinstance(key, TableKey | ColumnKey | PathKey):
            continue
        found.add(table_of(key) if isinstance(choice.decides, DispositionChoice) else key)
    yield from sorted(found, key=str)


def rule_of(record: DecisionRecord) -> tuple[PolicyKey, PolicyChoice]:
    """A policy decision's policy and its rule; refused for any other decision."""
    subject, choice = record.subject, record.choice
    if not (isinstance(subject, PolicyKey) and isinstance(choice, PolicyChoice)):
        message = f"{record.named} is not a policy"
        raise SurveyError(message)
    return subject, choice


def channel_of(choice: PolicyChoice) -> Channel:
    """The channel a policy decides on."""
    return Channel(choice.decides.channel)


def held(
    state: State, key: SubjectKey, choice: PolicyChoice, policy: PolicyKey | None = None
) -> DecisionRecord | None:
    """A live decision on the subject that ``policy``, deciding ``choice``, leaves alone, if any.

    That is one a person proposed or made (:meth:`DecisionRecord.binds`), or one
    another policy made while that policy's decision is still current: the first
    policy to decide a subject keeps it. A policy that only shortens a column
    never holds off one that anonymizes it.
    """
    record = state.subjects.get(key)
    if record is None:
        return None
    channel = channel_of(choice)
    for seq in record.decisions:
        decision = state.decisions[seq]
        if decision.channel is not channel or decision.status not in _LIVE:
            continue
        other = decision.policy
        if decision.binds(choice.decides) or (
            other is not None
            and other != policy
            and not (shortening(decision.choice) and protects(choice.decides))
            and state.current.get((other, Channel.POLICY)) in decision.rests_on
        ):
            return decision
    return None


def decided(state: State, choice: PolicyChoice, current: DecisionRecord | None) -> Choice:
    """What the policy decides for a subject whose decision is ``current``.

    That is the policy's own choice, except that a ``scrub`` keeps the cut the
    column already has: one from a ``shorten`` rule, or one an earlier policy
    decision carried over in its turn.
    """
    decides = choice.decides
    if (
        current is None
        or not isinstance(decides, HandlingChoice)
        or not isinstance(decides.rule, ScrubRule)
        or decides.rule.shorten is not None
        or not isinstance(current.choice, HandlingChoice)
    ):
        return decides
    rule = current.choice.rule
    if isinstance(rule, ShortenRule):
        return with_cut(decides, decides.rule, rule.shorten)
    if isinstance(rule, ScrubRule) and current.policy is not None:
        made = [state.decisions[seq].choice for seq in current.rests_on if seq in state.decisions]
        if any(isinstance(m, PolicyChoice) and m.decides != current.choice for m in made):
            return with_cut(decides, decides.rule, rule.shorten)
    return decides


@dataclass(frozen=True, slots=True)
class Preview:
    """What a policy decision would do now, for a person deciding whether to accept it."""

    matches: tuple[SubjectKey, ...]
    """Subjects it selects that it would decide, or has decided."""
    held: tuple[SubjectKey, ...]
    """Subjects it selects that a person decided, which it leaves alone."""
    decided: tuple[SubjectKey, ...]
    """Subjects whose live decision rests on it."""


def preview(state: State, record: DecisionRecord, *, case_sensitive: bool) -> Preview:
    """Which subjects the policy decision ``record`` selects, and which of them it decides."""
    owner, choice = rule_of(record)
    matches: list[SubjectKey] = []
    kept: list[SubjectKey] = []
    for key in candidates(state, choice):
        if selects(state, choice, key, case_sensitive=case_sensitive) is None:
            continue
        (kept if held(state, key, choice, owner) is not None else matches).append(key)
    decided = sorted({d.subject for d in state.dependents(record.id)}, key=str)
    return Preview(tuple(matches), tuple(kept), tuple(decided))
