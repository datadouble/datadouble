# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A survey's sizes, estimated table by table: what :mod:`~datadouble.survey.estimating` reads.

:func:`graph` turns a survey's facts and decisions into the tables and
references an estimate works on:

- Every table the survey names is there, with what a copy does with it. Its
  rows are from its newest ``volume`` fact, or a newer ``count`` of all of
  them. A table with neither has no rows to give, rather than none.
- Its references are the ones a build follows: declared ones, and accepted
  ``relations`` decisions. A ``shape`` fact says how often the column is null.
- An accepted ``shorten`` makes its table smaller by what the table's ``log`` fact
  says a cut saves.
- ``count`` facts give a condition's rows, and a ``seed`` fact gives the
  parents counted for a core table's busiest child.

:func:`rules` turns a size into the rules it follows. It merges the size over
those it extends the way a build merges their spec files, with the specs those
files extend that are no size. What the survey doesn't decide comes from the
spec files the session read when it started: ``subset.unselected``, and
``subset.follow`` and ``subset.edges`` for a size whose decision says nothing
of references to follow, or of fallbacks. A session that read none takes no
reference to have a fallback, and ``unselected`` to be ``fail``.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from pydantic import JsonValue, ValidationError

from datadouble.names import ColumnName
from datadouble.planner import edge_mode
from datadouble.spec import (
    EdgePolicy,
    OnMissing,
    ScrubRule,
    ShortenRule,
    Unselected,
    merge_documents,
)
from datadouble.subset import EdgeMode
from datadouble.survey.estimating import (
    Counted,
    Detail,
    Estimate,
    Graph,
    Reference,
    Size,
    Table,
    TableEstimate,
)
from datadouble.survey.keys import (
    GLOB,
    ColumnKey,
    PatternKey,
    SizeKey,
    SubjectKeyError,
    TableKey,
)
from datadouble.survey.model import (
    Channel,
    CountFact,
    DecisionStatus,
    HandlingChoice,
    LogFact,
    LongColumn,
    ReferenceEdge,
    SeedFact,
    ShapeFact,
    SizesChoice,
    StructureFact,
    VolumeFact,
)
from datadouble.survey.patterns import tables as named_tables
from datadouble.survey.render import Written, fallback, lookup, strings
from datadouble.survey.roots import Seeding
from datadouble.survey.seeding import disposition_of, held, live, referring, spec_name
from datadouble.survey.state import RefusedError, State, matches

type Subsets = Mapping[str, Written]
"""What each size's spec file says under ``subset``, by the size's name."""

_NOTHING = Written(own={}, base={})


@dataclass(frozen=True, slots=True)
class Sized:
    """A survey's graph, with each table's key by the name the graph gives it."""

    graph: Graph
    keys: Mapping[str, TableKey]


@dataclass(frozen=True, slots=True)
class Ruled:
    """A size's rules, and what the survey couldn't make of them."""

    size: Size
    problems: tuple[str, ...]
    """What a build would refuse, or the survey can't match, in words."""


# The source


def graph(state: State, *, case_sensitive: bool) -> Sized:
    """The survey's tables and the references between them, as an estimate reads them."""
    keys = {spec_name(key): key for key in named_tables(state) if state.resolve(key) == key}
    cuts = _cuts(state)
    tables = {
        name: _shorter(
            _table(state, name, key, case_sensitive=case_sensitive),
            _measured(state, key),
            cuts.get(key, {}),
        )
        for name, key in keys.items()
    }
    references: dict[Reference, Detail] = {}
    for each in referring(state, frozenset(keys.values())):
        filled = _filled(state, each.column)
        child, column = spec_name(each.column.table), each.column.column
        for parent in each.unfollowed:
            references[Reference(spec_name(parent), child, column)] = Detail(filled)
        for parent, when in each.parents:
            references[Reference(spec_name(parent), child, column)] = Detail(
                filled, parents=len(each.parents), conditional=when is not None
            )
    return Sized(Graph(tables, references, _parents(state)), keys)


def _table(state: State, name: str, key: TableKey, *, case_sensitive: bool) -> Table:
    volumes = live(state, key, VolumeFact)
    counts = live(state, key, CountFact)
    rows = [(seq, fact.rows, False) for seq, fact in volumes if fact.rows is not None]
    rows += [(seq, f.rows, not f.estimated) for seq, f in counts if f.condition is None]
    _, newest, exact = max(rows, default=(0, None, False))
    return Table(
        name=name,
        rows=newest,
        bytes=volumes[-1][1].bytes if volumes else None,
        exact=exact,
        disposition=disposition_of(state, key, case_sensitive=case_sensitive),
        counts=tuple(
            Counted(fact.condition, fact.rows, fact.estimated)
            for _, fact in counts
            if fact.condition is not None
        ),
    )


def _cuts(state: State) -> dict[TableKey, dict[ColumnName, int]]:
    """The characters each accepted ``shorten`` keeps, by table and column."""
    found: dict[TableKey, dict[ColumnName, int]] = {}
    for record in state.accepted(Channel.HANDLING):
        subject, choice = state.resolve(record.subject), record.choice
        rule = choice.rule if isinstance(choice, HandlingChoice) else None
        if (
            isinstance(subject, ColumnKey)
            and isinstance(rule, ShortenRule | ScrubRule)
            and rule.shorten is not None
        ):
            found.setdefault(subject.table, {})[subject.column] = rule.shorten.characters
    return found


def _measured(state: State, key: TableKey) -> LogFact | None:
    """The table's newest ``log`` fact, with its columns by the names they have now."""
    logs = live(state, key, LogFact)
    if not logs:
        return None
    log = logs[-1][1]
    columns: list[LongColumn] = []
    for each in log.columns:
        now = state.resolve(ColumnKey(key, each.column))
        name = now.column if isinstance(now, ColumnKey) else each.column
        columns.append(each.model_copy(update={"column": name}))
    return log.model_copy(update={"columns": tuple(columns)})


def _shorter(table: Table, log: LogFact | None, cuts: Mapping[ColumnName, int]) -> Table:
    """``table`` with what shortening its text saves, as far as the survey measured it."""
    if not cuts:
        return table
    measured = {} if log is None else {each.column: each for each in log.columns}
    saved = {
        name: _saving(measured[name], cuts[name], log.kept)
        for name in cuts
        if log is not None and name in measured
    }
    counted = tuple(sorted(name for name, bytes_ in saved.items() if bytes_))
    share = 0.0
    if log is not None and log.bytes:
        share = min(sum(saved.values()) / log.bytes, log.share)
    return replace(
        table,
        kept=1 - share,
        shortened=counted,
        unmeasured=tuple(sorted(cuts.keys() - set(counted))),
    )


def _saving(column: LongColumn, characters: int, kept: int) -> float:
    """Roughly the bytes saved by keeping ``characters`` of a column's text; 0 for not known.

    Profiling measured what keeping ``kept`` saves, and the average length.
    The result is never more than the real saving. A shorter cut saves at
    least as much as was measured. A longer one saves at least in proportion
    to what it cuts off the average value, and an average no longer than the
    cut says nothing.
    """
    if characters <= kept:
        return column.saving
    if column.characters <= characters:
        return 0
    return column.saving * (column.characters - characters) / (column.characters - kept)


def _filled(state: State, column: ColumnKey) -> float | None:
    """The share of a column's values that aren't null: as sampled, or all when none can be."""
    shapes = [fact for _, fact in live(state, column, ShapeFact) if fact.sampled]
    if shapes:
        return 1.0 - shapes[-1].nulls / shapes[-1].sampled
    structures = live(state, column, StructureFact)
    return 1.0 if structures and not structures[-1][1].nullable else None


def _parents(state: State) -> dict[tuple[Reference, str], Counted]:
    """The core tables' rows counted for each window of their busiest child."""
    found: dict[tuple[Reference, str], Counted] = {}
    for key, (_, core) in held(state).items():
        busiest = core.busiest
        for _, seed in () if busiest is None else live(state, key, SeedFact):
            if (
                seed.seeding is Seeding.CHILD
                and busiest is not None
                and seed.table == busiest.table
            ):
                reference = Reference(spec_name(key), spec_name(busiest.table), busiest.column)
                counted = Counted(seed.condition, seed.selected, seed.estimated)
                found[reference, seed.condition] = counted
    return found


# The size


def saved(state: State, name: str) -> SizesChoice | None:
    """What a size copies: its accepted decision, or else its newest proposal."""
    key = SizeKey(name)
    current = state.decision(key, Channel.SIZES)
    if current is not None and isinstance(current.choice, SizesChoice):
        return current.choice
    record = state.subject(key)
    for seq in reversed(() if record is None else record.decisions):
        proposed = state.decisions[seq]
        if proposed.status is DecisionStatus.PROPOSED and isinstance(proposed.choice, SizesChoice):
            return proposed.choice
    return None


def _merged(
    state: State,
    size: tuple[str | None, SizesChoice],
    written: Subsets,
    problems: list[str],
) -> dict[str, JsonValue]:
    """A size's choice over the sizes it extends, as a build merges their files' ``subset``."""
    name, choice = size
    layers: list[dict[str, JsonValue]] = []
    chain = [] if name is None else [name]
    while True:
        file = _NOTHING if name is None else written.get(name, _NOTHING)
        if file.unread is not None:
            problems.append(f"the specs that size/{name} extends can't be read: {file.unread}")
        layer = dict(file.own)
        layer["seeds"] = dict(choice.seeds)
        if choice.follow is not None:
            layer["follow"] = {"down": list(choice.follow)}
        if choice.on_missing is not None:
            layer["edges"] = _fallbacks(layer.get("edges"), choice.on_missing)
        layers += [layer, dict(file.base)]
        if choice.extends is None:
            break
        base = saved(state, choice.extends)
        if base is None:
            message = f"a size can't extend size/{choice.extends}, which the survey doesn't have"
            raise RefusedError(message)
        name, choice = choice.extends, base
        if name in chain:
            message = f"sizes extend each other in a cycle: {' -> '.join([*chain, name])}"
            raise RefusedError(message)
        chain.append(name)
    merged: dict[str, JsonValue] = {}
    for layer in reversed(layers):
        merged = merge_documents(merged, layer)
    return merged


def _fallbacks(
    written: JsonValue, chosen: Mapping[ReferenceEdge, OnMissing]
) -> dict[str, JsonValue]:
    """A size's own fallbacks in place of its file's, whose ``follow: all`` entries stay."""
    kept = {
        text: policy
        for text, policy in (written.items() if isinstance(written, dict) else ())
        if text not in chosen and not fallback(policy)
    }
    return {**kept, **{text: {"on_missing": what.value} for text, what in chosen.items()}}


class _Names:
    """The graph's tables and references by the names a spec may give them.

    A spec may leave out a table's leading parts, so each table is filed
    under every name that ends its full one.
    """

    def __init__(self, sized: Sized, *, case_sensitive: bool) -> None:
        self.keys = sized.keys
        self.case_sensitive = case_sensitive
        self.short: dict[str, list[str]] = {}
        for name, key in sized.keys.items():
            for start in range(len(key.parts)):
                self.short.setdefault(self.fold(".".join(key.parts[start:])), []).append(name)
        self.between: dict[tuple[str, str], list[Reference]] = {}
        for each in sorted(sized.graph.references):
            self.between.setdefault((each.parent, each.child), []).append(each)

    def fold(self, text: str) -> str:
        return text if self.case_sensitive else text.casefold()

    def tables(self, text: str) -> list[str]:
        """The tables a name or a glob fits."""
        if not GLOB.intersection(text):
            return self.short.get(self.fold(text), [])
        pattern = PatternKey(text)
        return [
            name
            for name, key in self.keys.items()
            if matches(pattern, key, case_sensitive=self.case_sensitive)
        ]

    def side(self, text: str) -> tuple[list[str], str | None]:
        """The tables one side of a reference fits, and the column it names, if it names one.

        A reference of several columns is known by the first.
        """
        found = self.tables(text)
        if found:
            return found, None
        table, _, column = text.rpartition(".")
        if text.endswith(")"):
            table, _, columns = text.rpartition(".(")
            column = columns.partition(",")[0].rstrip(")")
        return self.tables(table), self.fold(column.strip())

    def reference(self, text: str, *, down: bool) -> Reference:
        """The one reference ``parent -> child`` (``down``) or ``child -> parent`` names.

        Raises :class:`_UnclearError` for one a plan would refuse.
        """
        match [part.strip() for part in text.split("->")]:
            case [left, right]:
                above, below = (left, right) if down else (right, left)
            case _:
                raise _UnclearError(_UNKNOWN)
        parents, _ = self.side(above)
        children, column = self.side(below)
        for side, found in ((above, parents), (below, children)):
            if len(found) > 1:
                message = f"in which {side} fits several tables: {', '.join(found)}"
                raise _UnclearError(message)
        fits = [
            each
            for parent in parents
            for child in children
            for each in self.between.get((parent, child), ())
            if column is None or self.fold(each.column) == column
        ]
        if len(fits) > 1:
            columns = ", ".join(each.column for each in fits)
            message = f"which fits several references ({columns}), so name the child's column"
            raise _UnclearError(message)
        if not fits:
            raise _UnclearError(_UNKNOWN)
        return fits[0]


_UNKNOWN = "a reference the survey doesn't know"


class _UnclearError(Exception):
    """A spec's text doesn't name one reference the survey knows; the message says why."""


def rules(
    state: State,
    sized: Sized,
    size: tuple[str | None, SizesChoice],
    written: Subsets,
    *,
    case_sensitive: bool,
) -> Ruled:
    """The rules a size follows: its name, if it has one, and what it copies.

    ``written`` is what the spec files say under ``subset``. Raises
    :class:`RefusedError` for a size that extends one the survey doesn't
    have, or itself, and for one a Jailer model gives its rows.
    """
    problems: list[str] = []
    merged = _merged(state, size, written, problems)
    if merged.get("jailer") is not None:
        message = "a Jailer model chooses this size's rows, and the survey can't estimate those"
        raise RefusedError(message)
    names = _Names(sized, case_sensitive=case_sensitive)
    seeds = _seeds(merged, sized, names, problems)
    follow: set[Reference] = set()
    for text in strings(lookup(merged, ("follow", "down"))):
        try:
            follow.add(names.reference(text, down=True))
        except _UnclearError as error:
            problems.append(f"it follows {text}, {error}")
    unselected = merged.get("unselected")
    return Ruled(
        Size(
            seeds=seeds,
            follow=frozenset(follow),
            modes=_modes(merged, names, problems),
            unselected=(
                Unselected(unselected) if unselected in set(Unselected) else Unselected.FAIL
            ),
        ),
        tuple(problems),
    )


def _modes(
    merged: Mapping[str, JsonValue], names: _Names, problems: list[str]
) -> dict[Reference, EdgeMode]:
    """What ``subset.edges`` does with each reference it names."""
    edges = merged.get("edges")
    found: dict[Reference, EdgeMode] = {}
    for text, policy in (edges if isinstance(edges, dict) else {}).items():
        try:
            reference = names.reference(text, down=False)
        except _UnclearError as error:
            problems.append(f"the settings file names {text}, {error}")
            continue
        try:
            found[reference] = edge_mode(EdgePolicy.model_validate(policy, strict=False))
        except ValidationError:
            problems.append(f"the settings file's entry for {text} isn't one a build reads")
    return found


def _seeds(
    merged: Mapping[str, JsonValue], sized: Sized, names: _Names, problems: list[str]
) -> dict[str, str]:
    """Each table's condition, matched as a plan matches seeds: its own name wins over a glob.

    A plan refuses a table given two conditions the same way, such as one for
    ``orders`` in a base size and one for ``shop.orders`` in the size. The
    later one stands in here, which is the size's own.
    """
    written = merged.get("seeds")
    exact: dict[str, list[tuple[str, str]]] = {}
    globbed: dict[str, list[tuple[str, str]]] = {}
    for text, condition in (written if isinstance(written, dict) else {}).items():
        glob = bool(GLOB.intersection(text))
        try:
            found = names.tables(text)
        except SubjectKeyError:
            found = []
        keeping = [name for name in found if sized.graph.tables[name].disposition == "keep"]
        if not found:
            problems.append(f"no table the survey knows is named {text}")
        elif not glob and len(found) > 1:
            problems.append(f"{text} fits several tables: {', '.join(found)}")
        elif not keeping:
            problems.append(f"{text} is given a condition, but isn't copied with rows")
        for name in keeping:
            (globbed if glob else exact).setdefault(name, []).append((text, str(condition)))
    given = {**globbed, **exact}
    problems.extend(
        f"{' and '.join(text for text, _ in conditions)} each give {name} a condition"
        for name, conditions in given.items()
        if len(conditions) > 1
    )
    return {name: conditions[-1][1] for name, conditions in given.items()}


# The answer


def as_json(
    estimate: Estimate, ruled: Ruled, sized: Sized, *, limit: int | None = None
) -> dict[str, JsonValue]:
    """An estimate as the API returns it, with at most ``limit`` tables, the largest."""
    shown = estimate.tables if limit is None else estimate.tables[:limit]
    return {
        "rows": estimate.rows,
        "bytes": estimate.bytes,
        "full_rows": estimate.full_rows,
        "full_bytes": estimate.full_bytes,
        "unknown": [str(sized.keys[name]) for name in estimate.unknown],
        "unselected": ruled.size.unselected.value,
        "problems": list(ruled.problems),
        "tables": [_shown(each, estimate.bytes, sized.keys) for each in shown],
        "more": len(estimate.tables) - len(shown),
    }


def _child(reference: Reference, keys: Mapping[str, TableKey]) -> str:
    return str(ColumnKey(keys[reference.child], reference.column))


def _children(references: Iterable[Reference], keys: Mapping[str, TableKey]) -> list[JsonValue]:
    return [_child(each, keys) for each in references]


def _shown(each: TableEstimate, total: int, keys: Mapping[str, TableKey]) -> JsonValue:
    reasons: list[JsonValue] = [
        {
            "why": reason.why.value,
            "rows": reason.rows,
            "parent": None if reason.reference is None else str(keys[reason.reference.parent]),
            "child": None if reason.reference is None else _child(reason.reference, keys),
        }
        for reason in each.reasons
    ]
    return {
        "table": str(keys[each.table]),
        "rows": each.rows,
        "bytes": each.bytes,
        "share": None if each.bytes is None or not total else round(each.bytes / total, 4),
        "full_rows": each.full_rows,
        "full_bytes": each.full_bytes,
        "certainty": each.certainty.value,
        "why": each.why.value,
        "reasons": reasons,
        "condition": each.condition,
        "basis": each.basis,
        "needs_fallback": _children(each.needs_fallback, keys),
        "dropped": _children(each.dropped, keys),
        "shortened": [str(ColumnKey(keys[each.table], name)) for name in each.shortened],
        "unmeasured": [str(ColumnKey(keys[each.table], name)) for name in each.unmeasured],
    }
