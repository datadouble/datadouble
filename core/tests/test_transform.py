# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""How ``transform`` splits tables into chunks."""

from collections.abc import Iterable, Mapping
from decimal import Decimal

import pytest

from datadouble.catalog import ColumnKind
from datadouble.engine import (
    EngineError,
    Transformation,
    integer_key,
    key_condition,
    key_ranges,
)
from datadouble.names import ColumnName, ColumnRef, TableName
from datadouble.planner import PlannedRule
from datadouble.run import chunk_keys
from datadouble.spec import (
    ExpressionRule,
    NullOptions,
    NullRule,
    Rule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
)
from fakes import catalog, table

T = TableName.of


def _rule(name: str, column: str) -> PlannedRule:
    return PlannedRule(
        column=ColumnRef(table=T("public", name), column=ColumnName(column)),
        kind=ColumnKind.TEXT,
        type="text",
        rule=NullRule(null=NullOptions()),
    )


def test_key_ranges_cover_every_key_once() -> None:
    keys = [3, 5, 8, 13, 21]
    asked: list[int | None] = []

    def following(key: ColumnName, low: int | None) -> int | None:
        assert key == "id"
        asked.append(low)
        after = [k for k in keys if low is None or k > low]
        return after[1] if len(after) > 2 else None

    assert list(key_ranges(ColumnName("id"), following)) == [(None, 5), (5, 13), (13, None)]
    assert asked == [None, 5, 13]
    # Without a key, one range covers the table and nothing is asked.
    assert list(key_ranges(None, following)) == [(None, None)]
    assert asked == [None, 5, 13]


def test_key_conditions() -> None:
    assert key_condition("`id`", (None, None)) == "1 = 1"
    assert key_condition("`id`", (None, 9)) == "`id` <= 9"
    assert key_condition("`id`", (9, 20)) == "`id` > 9 AND `id` <= 20"
    assert key_condition("`id`", (20, None)) == "`id` > 20"


def test_integer_keys() -> None:
    assert integer_key(7) == 7
    assert integer_key(Decimal(12)) == 12
    assert integer_key(4.0) == 4
    for value in (True, Decimal("1.5"), 2.5, float("nan"), "3", None):
        with pytest.raises(EngineError, match="not an integer"):
            integer_key(value)


def test_rules_are_grouped_by_table_in_order() -> None:
    rules = (_rule("b", "x"), _rule("a", "y"), _rule("b", "z"))
    grouped = Transformation(rules, lambda _rule, _values: {}, ()).tables()
    assert [str(t) for t in grouped] == ["public.b", "public.a"]
    assert [str(r.column.column) for r in grouped[T("public", "b")]] == ["x", "z"]


def _on(column: str, rule: Rule) -> PlannedRule:
    return _rule("log", column).model_copy(update={"rule": rule})


MARK = _on("label", ExpressionRule(expression="'x'", where="body LIKE '%end%'"))
CUT = ShortenOptions(characters=3)
SHORT = _on("body", ShortenRule(shorten=CUT))
SCRUBBED = _on("note", ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=CUT))
WHOLE = _on("note", ScrubRule(scrub=(ScrubKind.EMAIL,)))


def _mapper(rule: PlannedRule, values: Iterable[str]) -> Mapping[str, str]:
    """Scrubbed text in capitals, cut if the rule cuts."""
    kept = rule.rule.shorten if isinstance(rule.rule, ScrubRule | ShortenRule) else None
    end = None if kept is None else kept.characters
    return {value: value.upper()[:end] for value in values}


def test_cuts_run_after_every_expression_on_their_table() -> None:
    transformation = Transformation((SHORT, SCRUBBED, MARK), _mapper, (), chunk_rows=7)
    steps = transformation.steps(transformation.rules)
    first = next(steps)
    assert first.rules == (WHOLE, MARK)
    assert first.chunk_rows == 7
    # An expression reads scrubbed text whole, as it would without the cut.
    assert first.mapper(WHOLE, ["abcde"]) == {"abcde": "ABCDE"}
    assert first.mapper(_rule("log", "other"), ["abcde"]) == {"abcde": "ABCDE"}
    second = next(steps)
    assert second.rules == (SHORT, SCRUBBED)
    assert second.mapper(SCRUBBED, ["ABCDE"]) == {"ABCDE": "ABC"}
    assert second.mapper(SHORT, ["abcde"]) == {"abcde": "ABC"}
    with pytest.raises(EngineError, match="the text changed after it was scrubbed") as caught:
        second.mapper(SCRUBBED, ["private"])
    assert "private" not in str(caught.value)
    assert list(steps) == []


@pytest.mark.parametrize("rules", [(SHORT, SCRUBBED), (WHOLE, MARK), ()])
def test_a_table_with_no_expression_or_no_cut_takes_one_step(
    rules: tuple[PlannedRule, ...],
) -> None:
    transformation = Transformation(rules, _mapper, ())
    (step,) = transformation.steps(rules)
    assert step == transformation


def test_chunk_keys_need_one_unchanged_integer_key_column() -> None:
    text = {"code": ColumnKind.TEXT, "body": ColumnKind.TEXT}
    found = catalog(
        table("plain", ["id", "body"], kinds=text),
        table("pair", ["a", "b", "body"], key=("a", "b"), kinds=text),
        table("open", ["id", "body"], nullable=["id"], kinds=text),
        table("coded", ["code", "body"], key=("code",), kinds=text),
        table("loose", ["body"], key=(), kinds=text),
        table("rekeyed", ["id", "body"], kinds=text),
    )
    rules = (
        _rule("plain", "body"),
        _rule("pair", "body"),
        _rule("open", "body"),
        _rule("coded", "body"),
        _rule("loose", "body"),
        _rule("rekeyed", "id"),
        _rule("missing", "body"),
    )
    assert chunk_keys(found, rules) == {
        T("public", "plain"): ColumnName("id"),
    }
