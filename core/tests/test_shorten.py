# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``shorten`` rule: what it keeps, what refuses it, and that it never counts as privacy."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from test_planner import CAPABILITIES, HEADER, planned
from test_run import SPEC, T, dataset, run, stored_rows

from datadouble.anonymize import Anonymizer
from datadouble.catalog import Catalog, ColumnKind, Limit, LimitUnit
from datadouble.names import ColumnName
from datadouble.planner import PlanError
from datadouble.registry import Registry
from datadouble.spec import (
    HashOptions,
    HashRule,
    Rule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
    SpecError,
    anonymizes,
    parse_spec,
    shortens,
)
from datadouble.storage import filesystem_store
from fake_engine import FakeEngine, FakeRuntime
from fakes import shop

KEY = b"k" * 32
FACE = "\N{GRINNING FACE}"
BOTH = {"scrub": ["email"], "shorten": {"characters": 20}}


def cut(characters: int) -> ShortenRule:
    return ShortenRule(shorten=ShortenOptions(characters=characters))


def scrub_and_cut(characters: int) -> ScrubRule:
    return ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=ShortenOptions(characters=characters))


def rule_of(written: Mapping[str, object]) -> Rule:
    text = f"{HEADER}anonymize: {json.dumps({'users': {'note': written}})}\n"
    return parse_spec(text).anonymize["users"][ColumnName("note")]


# The rule as a spec writes it


def test_only_a_rule_that_scrubs_too_anonymizes() -> None:
    alone = rule_of({"shorten": {"characters": 20}})
    assert alone == cut(20)
    assert shortens(alone)
    assert not anonymizes(alone)
    both = rule_of(BOTH)
    assert both == scrub_and_cut(20)
    assert shortens(both)
    assert anonymizes(both)
    for other in (ScrubRule(scrub=(ScrubKind.EMAIL,)), HashRule(hash=HashOptions())):
        assert not shortens(other)
        assert anonymizes(other)
    assert not shortens(None)


@pytest.mark.parametrize(
    "written",
    [
        {"shorten": {}},
        {"shorten": {"characters": 0}},
        {"shorten": {"characters": 5, "bytes": 5}},
        # Only scrub takes a cut: every other rule's output is short, or is a document.
        {"faker": "email", "shorten": {"characters": 5}},
        {"hash": {}, "shorten": {"characters": 5}},
        {"null": {}, "shorten": {"characters": 5}},
        {"paths": {"$.a": {"null": {}}}, "shorten": {"characters": 5}},
        {"paths": {"$.a": {"shorten": {"characters": 5}}}},
    ],
)
def test_other_ways_to_write_it_are_refused(written: Mapping[str, object]) -> None:
    with pytest.raises(SpecError):
        rule_of(written)


def test_a_json_path_takes_no_cut() -> None:
    with pytest.raises(SpecError) as caught:
        rule_of({"paths": {"$.a": BOTH}})
    said = [problem for _, problem in caught.value.details]
    assert any("$.a: shorten applies to whole columns" in problem for problem in said)


# What it keeps


def test_it_keeps_whole_characters() -> None:
    a = Anonymizer(KEY)
    values = [f"ab{FACE}cd", "abc", ""]
    assert a.mapping(cut(3), ColumnKind.TEXT, values, unique=False) == {
        f"ab{FACE}cd": f"ab{FACE}",
        "abc": "abc",
        "": "",
    }


def test_text_is_scrubbed_before_it_is_cut() -> None:
    a = Anonymizer(KEY)
    text = "write to pat.smith@corp.net about the order, then to sam@corp.net"
    whole, fakes = a.scrubbed((ScrubKind.EMAIL,), text)
    assert len(fakes) == 2
    for characters in range(1, len(whole) + 2):
        kept = a.replacement(scrub_and_cut(characters), ColumnKind.TEXT, text, 0)
        assert whole.startswith(kept)
        assert len(kept) <= characters
        # No piece of a real address is left at the end, and none of a fake one.
        assert "pat" not in kept
        assert "sam" not in kept
        assert not any(start < len(kept) < stop for start, stop in fakes)
    assert a.replacement(scrub_and_cut(len(whole)), ColumnKind.TEXT, text, 0) == whole


def test_a_column_shorter_than_the_cut_still_fits() -> None:
    a = Anonymizer(KEY)
    limit = Limit(size=6, unit=LimitUnit.CHARACTERS)
    text = "it is late, write to sam@corp.net"
    found = a.replacements(scrub_and_cut(8), ColumnKind.TEXT, [text], unique=False, limit=limit)
    assert found.values[text] == "it is "


# What the plan refuses


def shop_with(column: str, **changes: object) -> Catalog:
    live = shop()
    users = live.tables[0]
    columns = tuple(c.model_copy(update=changes) if c.name == column else c for c in users.columns)
    changed = users.model_copy(update={"columns": columns})
    return live.model_copy(update={"tables": (changed, *live.tables[1:])})


def refused(column: str, rule: str, live: Catalog | None = None) -> tuple[str, ...]:
    live = live or shop()
    body = f"anonymize:\n  users:\n    {column}:\n{rule}"
    with pytest.raises(PlanError) as caught:
        planned(body, live=live, lock=live, capabilities=CAPABILITIES)
    return caught.value.problems


ALONE = "      shorten:\n        characters: 20\n"
AFTER_SCRUB = f"      scrub: [email]\n{ALONE}"


@pytest.mark.parametrize("rule", [ALONE, AFTER_SCRUB])
def test_a_json_column_refuses_it(rule: str) -> None:
    live = shop_with("note", kind=ColumnKind.JSON, type="json")
    assert refused("note", rule, live) == (
        (
            "public.users.note is a json column, and a document cut short is not JSON, so"
            " shorten cannot apply; use null on it, or keep fewer of the table's rows"
        ),
    )


@pytest.mark.parametrize("rule", [ALONE, AFTER_SCRUB])
def test_a_unique_column_refuses_it(rule: str) -> None:
    (problem,) = refused("note", rule, shop_with("note", unique=True))
    assert problem.startswith("public.users.note is in a unique index, and two values cut short")


def test_a_number_a_key_and_a_generated_column_refuse_it() -> None:
    (number,) = refused("created", ALONE)
    assert "this rule needs text" in number
    keyed = refused("id", ALONE, shop_with("id", kind=ColumnKind.TEXT, type="text"))
    assert any("shortening key columns is not supported" in problem for problem in keyed)
    computed = refused("note", ALONE, shop_with("note", generated_from=(ColumnName("name"),)))
    assert computed == (
        (
            "public.users.note is a generated column, computed from name; shorten that column"
            " instead, and the copy computes it from the shortened values"
        ),
    )


def test_a_plan_takes_it_on_text() -> None:
    (rule,) = planned(f"anonymize:\n  users:\n    note:\n{ALONE}").anonymization
    assert rule.rule == cut(20)


# It never counts as privacy


def test_strict_mode_still_asks_about_a_new_column_it_shortens() -> None:
    lock = shop()
    users = lock.tables[0]
    trace = users.columns[-1].model_copy(update={"name": ColumnName("trace")})
    live = lock.model_copy(
        update={
            "tables": (
                users.model_copy(update={"columns": (*users.columns, trace)}),
                *lock.tables[1:],
            )
        }
    )
    with pytest.raises(PlanError) as caught:
        planned(f"anonymize:\n  users:\n    trace:\n{ALONE}", live=live, lock=lock)
    assert caught.value.strict is not None
    (finding,) = caught.value.strict.findings
    assert (finding.object, finding.severity.value) == ("public.users.trace", "fail")


def test_a_changed_column_names_the_shorten_rule_it_breaks() -> None:
    live = shop_with("note", kind=ColumnKind.JSON, type="json")
    with pytest.raises(PlanError) as caught:
        planned(f"anonymize:\n  users:\n    note:\n{ALONE}", live=live, lock=shop())
    assert caught.value.strict is not None
    (finding,) = caught.value.strict.findings
    assert finding.breaks is not None
    assert finding.breaks.startswith("its shorten rule no longer fits: is a json column")


def test_a_column_built_from_others_needs_more_than_a_cut() -> None:
    live = shop_with("note", derived_from=(ColumnName("email"),))
    masked = "anonymize:\n  users:\n    email:\n      faker: email\n"
    with pytest.raises(PlanError) as caught:
        planned(f"{masked}    note:\n{ALONE}", live=live, lock=live)
    assert "give it a rule that anonymizes too" in caught.value.problems[0]
    assert planned(f"{masked}    note:\n{AFTER_SCRUB}", live=live, lock=live).anonymization
    # A source that is only shortened keeps real text, so what is built from it is no news.
    shortened = f"anonymize:\n  users:\n    email:\n{ALONE}"
    assert planned(shortened, live=live, lock=live).anonymization


LONG = "Call 617-222-3344 about the order. " * 10


@pytest.fixture
def registry() -> Registry:
    source = dataset()
    comments = source.rows[T("public", "comments")]
    comments[:] = [{**c, "body": LONG} for c in comments]
    engine = FakeEngine(catalog=shop(), source=source)
    return Registry(
        engines={"fake": lambda: engine},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )


REDACTED = "      expression: \"'redacted'\"\n"


def test_verify_finds_personal_data_in_what_a_cut_keeps(tmp_path: Path, registry: Registry) -> None:
    rule = ALONE.replace("20", "40")
    result = run(tmp_path, registry, spec=SPEC.replace(REDACTED, rule))
    (report,) = result.verification
    failed = {c.name: c.detail for c in report.checks() if not c.passed}
    assert failed["public.comments.body"] == "1 value(s) look like phone"
    assert result.failed()
    assert not result.stored


def test_a_build_says_which_columns_were_only_shortened(tmp_path: Path, registry: Registry) -> None:
    def manifest(rule: str, work: Path) -> dict[str, dict[str, object]]:
        result = run(work, registry, spec=SPEC.replace(REDACTED, rule))
        found = Path(result.work) / "transform" / "all" / "manifest.json"
        text = json.loads(found.read_text(encoding="utf-8"))
        outputs: dict[str, dict[str, object]] = text["outputs"]
        return outputs

    alone = manifest(ALONE.replace("20", "5"), tmp_path / "alone")
    assert alone["shortened"] == {"public.comments.body": 5}
    assert "public.comments.body" not in alone["rules"]
    scrubbed = "      scrub: [phone_number]\n      shorten:\n        characters: 40\n"
    both = manifest(scrubbed, tmp_path / "both")
    assert both["shortened"] == {}
    assert "public.comments.body" in both["rules"]


def test_scrubbed_and_shortened_text_passes_verification(
    tmp_path: Path, registry: Registry
) -> None:
    rule = "      scrub: [phone_number]\n      shorten:\n        characters: 40\n"
    result = run(tmp_path, registry, spec=SPEC.replace(REDACTED, rule))
    assert not result.failed(), result.verification
    bodies = {row["body"] for row in stored_rows(tmp_path, result)["public.comments"]}
    (body,) = bodies
    assert isinstance(body, str)
    assert len(body) <= 40
    assert body.startswith("Call ")
    assert "617-222-3344" not in body
