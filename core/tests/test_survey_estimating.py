# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A size's estimate, table by table: the arithmetic, a survey's facts, and the API."""

import dataclasses
import hashlib
import itertools
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue
from test_survey_mcp import Tool, drive, tool_object
from test_survey_roots import ANA, NEW, column, key, observe, rank, shop
from test_survey_serve import get, post, served

from datadouble.catalog import ColumnKind
from datadouble.names import ColumnName
from datadouble.spec import ScrubKind, ScrubRule, ShortenOptions, ShortenRule, Unselected
from datadouble.subset import EdgeMode
from datadouble.survey import sizing
from datadouble.survey.estimating import (
    Certainty,
    Counted,
    Detail,
    Estimate,
    Graph,
    Reference,
    Size,
    Table,
    Why,
    estimate,
    picked,
)
from datadouble.survey.keys import SizeKey, TableKey
from datadouble.survey.model import (
    CountFact,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    LogFact,
    LongColumn,
    Method,
    ReferenceFact,
    RelationParent,
    RelationsChoice,
    ShapeFact,
    SizesChoice,
    StructureFact,
    SubjectRenamed,
    VolumeFact,
)
from datadouble.survey.pull import Session
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import (
    AddSize,
    Choose,
    EstimateSize,
    Note,
    NotFoundError,
    Propose,
    Refine,
)
from datadouble.survey.state import RefusedError

RECENT = "created_at >= :as_of - interval '{} days'"


def table(name: str, rows: int | None, counts: Mapping[str, int] | None = None) -> Table:
    size = None if rows is None else rows * 10
    found = tuple(Counted(condition, count) for condition, count in (counts or {}).items())
    return Table(name, rows, size, counts=found)


def refers(child: str, parent: str) -> Reference:
    return Reference(parent, child, ColumnName(f"{parent}_id"))


def graph(tables: Iterable[Table], *references: Reference, **details: Detail) -> Graph:
    """A graph whose references are never null; ``details`` are of others, by child."""
    return Graph(
        {each.name: each for each in tables},
        {each: details.get(each.child, Detail(filled=1.0)) for each in references},
    )


ORDERS = refers("orders", "customers")
ITEMS = refers("items", "orders")
ITEMS_CUSTOMER = refers("items", "customers")
ITEMS_PRODUCT = refers("items", "products")
REVIEWS = refers("reviews", "products")
REVIEWER = refers("reviews", "customers")

SHOP = graph(
    (
        table("customers", 1000, {"id <= 100": 100}),
        table("orders", 5000, {"id <= 500": 500}),
        table("items", 20000),
        table("products", 200),
        table("reviews", 4000),
        table("coupons", 50),
    ),
    ORDERS,
    ITEMS,
    ITEMS_CUSTOMER,
    ITEMS_PRODUCT,
    REVIEWS,
    REVIEWER,
)
TENTH = Size({"customers": "id <= 100"}, frozenset({ORDERS, ITEMS, ITEMS_CUSTOMER}))


def rows(found: Estimate) -> dict[str, int | None]:
    return {each.table: each.rows for each in found.tables}


# What the rules bring in


def test_children_come_with_the_share_of_their_parents() -> None:
    found = estimate(SHOP, TENTH)
    # The items name their customers too, and those are the customers already chosen.
    assert rows(found) == {
        "items": 2000,
        "orders": 500,
        "products": 200,
        "customers": 100,
        "coupons": 0,
        "reviews": 0,
    }
    assert (found.rows, found.bytes) == (2800, 28000)
    assert (found.full_rows, found.full_bytes) == (30250, 302500)
    assert found.unknown == ()
    customers = found.of("customers")
    # That is assumed, so the condition's count isn't the whole of it.
    assert (customers.why, customers.certainty) == (Why.CONDITION, Certainty.ESTIMATED)
    assert customers.condition == "id <= 100"
    items = found.of("items")
    assert (items.why, items.certainty) == (Why.CHILD, Certainty.ESTIMATED)
    assert {each.reference for each in items.reasons} == {ITEMS, ITEMS_CUSTOMER}
    products = found.of("products")
    assert [(each.why, each.reference) for each in products.reasons] == [
        (Why.PARENT, ITEMS_PRODUCT)
    ]


def test_the_way_that_brings_the_most_of_a_table_counts() -> None:
    # Few items name their customer themselves, and all of them come with their order.
    sparse = dataclasses.replace(
        SHOP, references={**SHOP.references, ITEMS_CUSTOMER: Detail(filled=0.1)}
    )
    assert estimate(sparse, TENTH).of("items").rows == 2000
    assert estimate(sparse, TENTH.without(ITEMS)).of("items").rows == 200


def test_turning_off_a_followed_reference_shows_what_it_costs() -> None:
    less = estimate(SHOP, TENTH.without(ITEMS))
    assert less.of("items").rows == 2000
    none = estimate(SHOP, TENTH.without(ITEMS).without(ITEMS_CUSTOMER))
    assert none.of("items").rows == 0
    assert none.of("items").why is Why.UNSELECTED
    assert estimate(SHOP, TENTH).bytes - none.bytes == 10 * (2000 + 200)


def test_rows_a_condition_leaves_out_come_back_through_a_reference() -> None:
    size = Size({"customers": "FALSE", "orders": "id <= 500"})
    customers = estimate(SHOP, size).of("customers")
    # 500 orders name about 393 of 1,000 customers.
    assert customers.rows == 393
    assert [(each.why, each.rows) for each in customers.reasons] == [
        (Why.PARENT, 393),
        (Why.CONDITION, 0),
    ]
    assert customers.certainty is Certainty.ESTIMATED


def test_counted_parents_are_better_than_expected_ones() -> None:
    counted = dataclasses.replace(SHOP, parents={(ORDERS, "id <= 500"): Counted("id <= 500", 120)})
    size = Size({"customers": "FALSE", "orders": "id <= 500"})
    assert estimate(counted, size).of("customers").rows == 120
    # The customers' own orders name them already, so following them down brings no more.
    followed = estimate(counted, Size(size.seeds, frozenset({ORDERS})))
    assert followed.of("customers").rows == 120
    assert followed.of("orders").rows == round(5000 * (1 - 0.9 * 0.88))


def test_a_loop_through_other_peoples_rows_reaches_much_of_the_database() -> None:
    loop = dataclasses.replace(TENTH, follow=TENTH.follow | {REVIEWS})
    # Reviews of the products bring their authors, then the authors' orders, and so on.
    found = estimate(SHOP, loop)
    customers = found.of("customers").rows
    assert customers is not None
    assert customers > 900
    # Blanking the author stops it, and dropping the review leaves out those of others.
    blank = estimate(SHOP, dataclasses.replace(loop, modes={REVIEWER: EdgeMode.NULL}))
    assert blank.of("customers").rows == 100
    assert blank.of("reviews").rows == 4000
    drop = estimate(SHOP, dataclasses.replace(loop, modes={REVIEWER: EdgeMode.DROP}))
    assert drop.of("customers").rows == 100
    assert drop.of("reviews").rows == 400
    assert drop.of("reviews").certainty is Certainty.ESTIMATED
    # An item came with its customer, so dropping items without one leaves out none.
    beside = estimate(SHOP, dataclasses.replace(TENTH, modes={ITEMS_CUSTOMER: EdgeMode.DROP}))
    assert beside.of("items").rows == 2000


def test_drops_that_go_round_in_a_circle_leave_nothing() -> None:
    one, other = refers("a", "b"), refers("b", "a")
    circle = graph((table("a", 100), table("b", 100)), one, other)
    size = Size({"a": "TRUE", "b": "TRUE"}, modes={one: EdgeMode.DROP, other: EdgeMode.DROP})
    assert rows(estimate(circle, size)) == {"a": 0, "b": 0}
    # A row that names nobody is a place to start from.
    some = graph((table("a", 100), table("b", 100)), one, other, a=Detail(filled=0.5))
    assert min(each.rows or 0 for each in estimate(some, size).tables) >= 99


def test_follow_all_copies_the_whole_parent() -> None:
    size = dataclasses.replace(
        TENTH,
        seeds={**TENTH.seeds, "products": "price > 5"},
        modes={ITEMS_PRODUCT: EdgeMode.ALL},
    )
    products = estimate(SHOP, size).of("products")
    assert (products.rows, products.why, products.basis) == (200, Why.WHOLE, None)
    assert products.reasons[0].reference == ITEMS_PRODUCT
    assert products.certainty is Certainty.ESTIMATED


def test_unselected_tables_follow_the_setting() -> None:
    for setting, kept in (
        (Unselected.FAIL, 0),
        (Unselected.NONE, 0),
        (Unselected.ALL, 50),
    ):
        coupons = estimate(SHOP, dataclasses.replace(TENTH, unselected=setting)).of("coupons")
        assert (coupons.rows, coupons.why) == (kept, Why.UNSELECTED)
        assert coupons.certainty is (Certainty.ESTIMATED if kept else Certainty.COUNTED)


def test_tables_copied_without_rows_hold_none_and_bring_none() -> None:
    tables = dict(SHOP.tables)
    tables["items"] = dataclasses.replace(tables["items"], disposition=Disposition.STRUCTURE_ONLY)
    tables["reviews"] = dataclasses.replace(tables["reviews"], disposition=Disposition.EXCLUDE)
    found = estimate(dataclasses.replace(SHOP, tables=tables), TENTH)
    assert (found.of("items").rows, found.of("items").why) == (0, Why.EMPTY)
    assert (found.of("reviews").rows, found.of("reviews").why) == (0, Why.LEFT_OUT)
    assert found.of("products").why is Why.UNSELECTED
    # Only orders still has rows that refer to customers.
    assert found.of("customers").needs_fallback == (ORDERS,)
    assert found.of("orders").needs_fallback == ()


# Tables that refer to themselves


def test_rows_of_one_table_bring_each_other() -> None:
    boss = refers("staff", "staff")
    people = table("staff", 1000, {"id <= 10": 10})
    seeds = {"staff": "id <= 10"}
    unsampled = graph([people], boss, staff=Detail())
    up = estimate(unsampled, Size(seeds)).of("staff")
    assert up.rows is not None
    assert 15 <= up.rows <= 25
    assert up.certainty is Certainty.GUESS
    down = estimate(
        graph([people], boss, staff=Detail(filled=0.9)),
        Size(seeds, frozenset({boss}), {boss: EdgeMode.NULL}),
    ).of("staff")
    assert down.rows == round(10 / (1 - 0.99 * 0.9))
    assert down.certainty is Certainty.ESTIMATED
    none = estimate(graph([people], boss), Size({"staff": "FALSE"}, frozenset({boss})))
    assert none.of("staff").rows == 0


def test_shares_that_never_settle_are_guesses() -> None:
    # Each table brings in a little more of the next, all the way round.
    names = [f"t{n}" for n in range(6)]
    ring = [
        refers(child, parent) for child, parent in zip(names, names[1:] + names[:1], strict=True)
    ]
    tables = [table(name, 10**9, {"id = 1": 10}) for name in names]
    found = estimate(graph(tables, *ring), Size({"t0": "id = 1"}))
    assert {each.certainty for each in found.tables} == {Certainty.GUESS}


# What nobody knows


def test_a_table_without_statistics_has_no_number() -> None:
    unsized = graph(
        (table("customers", 1000), table("logs", None), table("levels", 10)),
        refers("logs", "customers"),
        refers("logs", "levels"),
    )
    found = estimate(unsized, Size({"logs": "TRUE", "customers": "FALSE"}))
    logs = found.of("logs")
    assert (logs.rows, logs.bytes, logs.certainty) == (None, None, Certainty.UNKNOWN)
    assert found.unknown == ("logs",)
    assert found.rows == 1010
    # Nothing says how many customers the logs name, so it may be all of them.
    assert found.of("customers").certainty is Certainty.GUESS
    assert found.of("customers").rows == 1000
    nothing = estimate(unsized, Size({"logs": "FALSE"})).of("logs")
    assert (nothing.rows, nothing.certainty) == (0, Certainty.COUNTED)
    whole = Table("logs", None, 500)
    sized = estimate(graph([whole]), Size({"logs": "id < 5"})).of("logs")
    assert (sized.rows, sized.bytes, sized.certainty) == (None, 500, Certainty.GUESS)


def test_tables_with_no_rows() -> None:
    empty = graph((table("customers", 0), table("orders", 10)), ORDERS)
    found = estimate(empty, Size({"orders": "TRUE", "customers": RECENT.format(5)}))
    assert rows(found) == {"orders": 10, "customers": 0}
    assert found.of("customers").certainty is Certainty.ESTIMATED
    turned = graph((table("customers", 10), table("orders", 0)), ORDERS)
    bare = estimate(turned, Size({"orders": "TRUE"})).of("customers")
    assert (bare.rows, bare.why) == (0, Why.PARENT)
    assert estimate(graph(()), Size({})).tables == ()


def test_a_column_that_refers_to_several_tables_is_a_guess() -> None:
    events = refers("events", "orders")
    split = graph(
        (table("orders", 100, {"id <= 10": 10}), table("events", 1000)),
        events,
        events=Detail(filled=0.8, parents=2, conditional=True),
    )
    found = estimate(split, Size({"orders": "id <= 10"}, frozenset({events}))).of("events")
    assert (found.rows, found.certainty) == (40, Certainty.GUESS)
    up = estimate(split, Size({"events": "TRUE"})).of("orders")
    assert up.certainty is Certainty.GUESS


def test_a_guess_spreads_to_what_it_brings_in() -> None:
    size = Size({"customers": "vip"}, frozenset({ORDERS, ITEMS}))
    found = estimate(SHOP, dataclasses.replace(size, seeds={**size.seeds, "products": "TRUE"}))
    customers = found.of("customers")
    assert customers.rows == 1000
    assert customers.basis == "nobody counted this condition, so it is every row"
    assert found.of("items").certainty is Certainty.GUESS
    assert found.of("products").certainty is Certainty.ESTIMATED
    exact = dataclasses.replace(SHOP.tables["products"], exact=True)
    counted = dataclasses.replace(SHOP, tables={**SHOP.tables, "products": exact})
    whole = Size({"products": "1 = 1"})
    assert estimate(counted, whole).of("products").certainty is Certainty.COUNTED


# What a condition picks


def test_a_window_nobody_counted_is_read_between_those_somebody_did() -> None:
    known = table("orders", 5000, {RECENT.format(7): 700, RECENT.format(30): 1850, "id < 9": 8})
    for days, expected in ((7, 700), (30, 1850), (14, 1050), (1, 100), (60, 3700), (900, 5000)):
        found = picked(RECENT.format(days), known)
        assert round(found.share * 5000) == expected
        counted = days in {7, 30}
        assert found.certainty is (Certainty.COUNTED if counted else Certainty.GUESS)
        assert (found.basis is None) is counted
    assert picked(RECENT.format(14), known).basis == (
        "nobody counted 14 days, so it is judged by the count for 7 days"
    )
    # Another column's window, and a condition with no window, say nothing.
    assert picked("paid_at >= :as_of - interval '7 days'", known).share == 1.0
    assert picked("id < 10", known).share == 1.0
    # A condition with two windows is like one that differs in either, not in both.
    both = "a > :as_of - {} days and b > :as_of - {} days"
    two = table("t", 100, {both.format(7, 7): 10, both.format(30, 30): 50})
    assert picked(both.format(7, 14), two).share == 0.2
    assert picked(both.format(14, 14), two).share == 1.0
    none = table("t", 100, {RECENT.format(0): 0})
    assert picked(RECENT.format(5), none).share == 0.0


def test_counts_from_statistics_are_estimates() -> None:
    guessed = Table("t", 100, 100, counts=(Counted("id < 5", 40, estimated=True),))
    assert picked(" id < 5 ", guessed).certainty is Certainty.ESTIMATED
    assert picked("id < 5", dataclasses.replace(guessed, rows=20)).share == 1.0


@pytest.mark.parametrize(
    "form",
    [
        "at >= :as_of - INTERVAL {} DAY",
        "at >= :as_of - INTERVAL '{}' DAY",
        "at >= :as_of - NUMTODSINTERVAL({}, 'DAY')",
        "at >= :as_of - {} days",
        "at >= DATEADD(day, -{}, :as_of)",
        "at >= dateadd( DD , - {} , :as_of)",
    ],
)
def test_only_a_number_of_days_may_differ_between_windows(form: str) -> None:
    tenant = "tenant_id = {} AND " + form + " AND kind IN (1, 2)"
    known = table("orders", 1000, {tenant.format(5, 10): 100, tenant.format(5, 30): 300})
    assert picked(tenant.format(5, 20), known).share == 0.2
    assert picked(tenant.format(50, 30), known).share == 1.0
    assert picked(tenant.format(5, 20).replace("(1, 2)", "(1, 3)"), known).share == 1.0


@pytest.mark.parametrize(
    ("held", "size", "bytes_"), [(0, 0, None), (100, 1000, 5000), (None, None, None)]
)
def test_a_count_is_the_least_a_table_can_have(
    held: int | None, size: int | None, bytes_: int | None
) -> None:
    old = Table("orders", held, size, exact=True, counts=(Counted("recent", 500),))
    recent = estimate(graph([old]), Size({"orders": "recent"})).of("orders")
    assert (recent.rows, recent.full_rows, recent.bytes) == (500, 500, bytes_)
    assert recent.certainty is Certainty.COUNTED
    every = estimate(graph([old]), Size({"orders": "TRUE"})).of("orders")
    assert (every.rows, every.certainty) == (500, Certainty.GUESS)
    assert every.basis == "a count found 500 rows, more than the survey's size for the table"


def test_a_column_nobody_sampled_makes_a_guess() -> None:
    unsampled = graph(SHOP.tables.values(), ORDERS, ITEMS, orders=Detail(), items=Detail())
    up = estimate(unsampled, Size({"orders": "TRUE"})).of("customers")
    assert (up.rows, up.certainty) == (993, Certainty.GUESS)
    down = estimate(unsampled, Size({"customers": "id <= 100"}, frozenset({ORDERS})))
    assert down.of("orders").certainty is Certainty.GUESS
    assert down.of("customers").certainty is Certainty.COUNTED


# What a drop leaves out


def test_a_drop_says_why_a_table_has_less_than_its_condition_picks() -> None:
    seeds = {"customers": "id <= 100", "orders": "id <= 500"}
    drop = Size(seeds, modes={ORDERS: EdgeMode.DROP})
    orders = estimate(SHOP, drop).of("orders")
    assert (orders.rows, orders.certainty, orders.dropped) == (50, Certainty.ESTIMATED, (ORDERS,))
    assert [(each.why, each.rows) for each in orders.reasons] == [(Why.CONDITION, 500)]
    # Every order was wanted, but not every order comes.
    every = estimate(SHOP, dataclasses.replace(drop, seeds={**seeds, "orders": "TRUE"}))
    assert (every.of("orders").why, every.of("orders").rows) == (Why.CONDITION, 500)
    # With every customer there, nothing is dropped.
    full = estimate(SHOP, dataclasses.replace(drop, seeds={**seeds, "customers": "TRUE"}))
    assert full.of("orders").dropped == ()
    assert full.of("orders").certainty is Certainty.COUNTED


def test_dropped_rows_bring_nothing_with_them() -> None:
    shops = refers("orders", "shops")
    tables = (*SHOP.tables.values(), table("shops", 100, {"id = 1": 1}))
    towns = graph(tables, ORDERS, ITEMS, ITEMS_CUSTOMER, shops)
    seeds = {"customers": "id <= 100", "shops": "id = 1"}
    one = Size(seeds, frozenset({ORDERS, ITEMS}), {shops: EdgeMode.DROP})
    found = rows(estimate(towns, one))
    assert (found["orders"], found["items"]) == (5, 20)
    # Items that come with their customer lose the ones whose order was dropped.
    beside = Size(seeds, TENTH.follow, {shops: EdgeMode.DROP, ITEMS: EdgeMode.DROP})
    assert estimate(towns, beside).of("items").rows == 20


def test_a_count_of_parents_is_no_use_once_children_are_dropped() -> None:
    shops = refers("orders", "shops")
    tables = (*SHOP.tables.values(), table("shops", 100, {"id = 1": 1}))
    counted = dataclasses.replace(
        graph(tables, ORDERS, shops), parents={(ORDERS, "id <= 500"): Counted("id <= 500", 400)}
    )
    size = Size({"orders": "id <= 500", "shops": "id = 1"}, modes={shops: EdgeMode.DROP})
    assert estimate(counted, size).of("customers").rows == 5
    kept = dataclasses.replace(size, modes={shops: EdgeMode.NULL})
    assert estimate(counted, kept).of("customers").rows == 400


def test_many_drops_take_no_time() -> None:
    # Each table may be dropped for any of the 59 before it, so following every way back never ends.
    names = [f"t{n:02}" for n in range(60)]
    drops = [refers(child, parent) for n, child in enumerate(names) for parent in names[:n]]
    tables = [table(name, 1000, {"half": 500}) for name in names]
    size = Size(dict.fromkeys(names, "half"), modes=dict.fromkeys(drops, EdgeMode.DROP))
    found = rows(estimate(graph(tables, *drops), size))
    assert (found["t00"], found["t01"], found["t02"]) == (500, 250, 62)


# Two references between the same tables


SENDER = Reference("users", "messages", ColumnName("sender_id"))
RECIPIENT = Reference("users", "messages", ColumnName("recipient_id"))
MAIL = graph((table("users", 1000, {"id <= 100": 100}), table("messages", 3000)), SENDER, RECIPIENT)
FEW = {"users": "id <= 100"}


def test_nothing_that_rests_on_an_assumption_is_counted() -> None:
    # Whether an item's own customer is its order's is assumed, and so is all that hangs on it.
    items = Size({"customers": "id <= 100"}, frozenset({ORDERS, ITEMS}))
    assert estimate(SHOP, items).of("customers").certainty is Certainty.ESTIMATED
    alone = graph(SHOP.tables.values(), ORDERS)
    orders = Size({"customers": "id <= 100"}, frozenset({ORDERS}))
    assert estimate(alone, orders).of("customers").certainty is Certainty.COUNTED
    # Items dropped without their order: the ones here have it, if it is their customer's.
    drop = dataclasses.replace(TENTH, modes={ITEMS: EdgeMode.DROP})
    assert estimate(SHOP, drop).of("items").certainty is Certainty.ESTIMATED


# Against rows really chosen


def _picker() -> Callable[[int], int]:
    """Gives numbers below a limit, as good as random and the same in every run."""
    picks = itertools.count()

    def pick(most: int) -> int:
        said = hashlib.sha256(str(next(picks)).encode()).digest()
        return int.from_bytes(said[:8]) % most

    return pick


def test_the_estimate_is_near_what_a_build_would_choose() -> None:
    pick = _picker()
    held = {
        "customers": [{"id": n} for n in range(1000)],
        "orders": [{"id": n, "customers_id": pick(1000)} for n in range(5000)],
        "products": [{"id": n} for n in range(200)],
    }
    held["items"] = [
        {
            "id": n,
            "orders_id": (order := pick(5000)),
            "customers_id": held["orders"][order]["customers_id"],
            "products_id": pick(200),
        }
        for n in range(20000)
    ]
    held["reviews"] = [
        {"id": n, "products_id": pick(200), "customers_id": pick(1000)} for n in range(4000)
    ]
    follow = frozenset({ORDERS, ITEMS, ITEMS_CUSTOMER})
    for size in (
        TENTH,
        Size({"orders": "id <= 500"}, follow),
        Size({"orders": "id <= 500"}, follow, {ITEMS_PRODUCT: EdgeMode.NULL}),
        Size({"customers": "id <= 100"}, follow | {REVIEWS}, {REVIEWER: EdgeMode.NULL}),
        Size({"customers": "id <= 100"}, follow | {REVIEWS}, {REVIEWER: EdgeMode.DROP}),
        Size({"customers": "id <= 100"}, follow | {REVIEWS}),
        Size(
            {"customers": "id <= 100", "orders": "id <= 5000"},
            frozenset({ITEMS}),
            {ORDERS: EdgeMode.DROP, ITEMS_CUSTOMER: EdgeMode.NULL},
        ),
    ):
        _near(SHOP, held, size)


@pytest.mark.parametrize(
    "size",
    [
        Size(FEW, frozenset({SENDER})),
        Size(FEW, frozenset({SENDER, RECIPIENT})),
        Size(
            FEW, frozenset({SENDER, RECIPIENT}), {SENDER: EdgeMode.NULL, RECIPIENT: EdgeMode.NULL}
        ),
        Size(FEW, frozenset({SENDER}), {RECIPIENT: EdgeMode.DROP}),
        Size(FEW, frozenset({RECIPIENT}), {SENDER: EdgeMode.NULL}),
    ],
)
def test_a_sender_and_a_recipient_are_two_people(size: Size) -> None:
    pick = _picker()
    messages = [{"id": n, "sender_id": pick(1000), "recipient_id": pick(1000)} for n in range(3000)]
    _near(MAIL, {"users": [{"id": n} for n in range(1000)], "messages": messages}, size)
    strangers = RECIPIENT not in size.modes and SENDER not in size.modes
    certainty = estimate(MAIL, size).of("users").certainty
    assert certainty is (Certainty.ESTIMATED if strangers else Certainty.COUNTED)


def _near(source: Graph, held: Mapping[str, list[dict[str, int]]], size: Size) -> None:
    chosen = _chosen(source, held, size)
    for name, count in rows(estimate(source, size)).items():
        assert count is not None
        real = len(chosen.get(name, ()))
        assert abs(count - real) <= 0.15 * max(real, 50), (size, name, count, real)


def _chosen(
    source: Graph, held: Mapping[str, list[dict[str, int]]], size: Size
) -> dict[str, set[int]]:
    """The rows a build copies: the least set that the rules in ``datadouble.subset`` allow."""
    found: dict[str, set[int]] = {name: set() for name in held}
    limits = {name: int(text.rpartition(" ")[2]) for name, text in size.seeds.items()}
    before = -1
    while (total := sum(map(len, found.values()))) != before:
        before = total
        for name, records in held.items():
            for record in records:
                sources = record["id"] < limits.get(name, 0)
                kept = True
                for each in source.references:
                    if each.child != name:
                        continue
                    beside = record[each.column] in found[each.parent]
                    sources = sources or (each in size.follow and beside)
                    kept = kept and (beside or size.modes.get(each) is not EdgeMode.DROP)
                if not (sources and kept):
                    continue
                found[name].add(record["id"])
                for each in source.references:
                    if each.child == name and each not in size.modes:
                        found[each.parent].add(record[each.column])
    return found


# A survey's sizes


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW)
    yield started
    started.stop()


def answered(refine: Refine, **asked: object) -> dict[str, JsonValue]:
    return refine.estimate_size(EstimateSize.model_validate(asked))


def listed(body: Mapping[str, JsonValue], *names: str) -> dict[str, dict[str, JsonValue]]:
    """The tables of an answer, by their short names."""
    tables = body["tables"]
    assert isinstance(tables, list)
    found = {
        str(each["table"]).removeprefix("shop."): each for each in tables if isinstance(each, dict)
    }
    return {name: found[name] for name in names} if names else found


def test_a_survey_estimates_the_sizes_it_proposes(refine: Refine) -> None:
    shop(refine)
    rank(refine)
    observe(refine, key("countries"), CountFact(rows=21))
    observe(
        refine,
        key("orders"),
        CountFact(rows=600, condition="\"ordered_at\" >= :as_of - interval '30 days'"),
    )
    refine.add_size(ANA, AddSize(name="all", seeds={"*": "TRUE"}, if_version=0))
    seq = refine.state.seq
    follow = (
        "shop.customers -> shop.orders.customer_id",
        "orders -> order_items",
        "Shop.Orders -> archive.(order_id, line)",
    )
    choice = SizesChoice(
        extends="all",
        seeds={
            "orders": "\"ordered_at\" >= :as_of - interval '30 days'",
            "customers": "FALSE",
            "order_items": "FALSE",
            "archive": "FALSE",
        },
        follow=follow,
    )
    body = answered(refine, choice=choice)
    assert (body["size"], body["seq"], body["problems"]) == (None, seq, [])
    found = listed(body)
    # Profiling counted the customers of the last 30 days' orders.
    assert found["customers"]["rows"] == 100
    assert found["orders"]["rows"] == round(5000 * (1 - 0.88 * 0.9))
    assert found["countries"]["certainty"] == "counted"
    assert found["countries"]["rows"] == 21
    assert found["vendors"]["why"] == "whole"
    reasons = found["customers"]["reasons"]
    assert isinstance(reasons, list)
    assert reasons[0] == {
        "why": "parent",
        "rows": 100,
        "parent": "shop.customers",
        "child": "shop.orders.customer_id",
    }
    assert found["customers"]["needs_fallback"] == ["shop.orders.customer_id"]
    whole = answered(refine, size="all", limit=2)
    assert list(listed(whole)) == ["order_items", "orders"]
    assert whole["more"] == 5
    assert listed(whole, "orders")["orders"]["share"] == round(50000 / 262000, 4)
    assert refine.state.seq == seq


def test_a_proposed_size_is_estimated_by_name(refine: Refine) -> None:
    shop(refine)
    for limit in (100, 200):
        refine.propose(
            ANA,
            Propose(
                subject=SizeKey("few"),
                choice=SizesChoice(seeds={"vendors": f"id < {limit}"}),
                reasoning="a few vendors are enough",
                if_version=refine.version(SizeKey("few")),
            ),
        )
    found = listed(answered(refine, size="few"), "vendors")["vendors"]
    assert found["condition"] == "id < 200"
    assert found["certainty"] == "guess"
    with refine.reading() as state:
        few = [record.id for record in state.proposed()]
    for decision in few:
        subject = SizeKey("few")
        no = Note(reasoning="nobody needs it", if_version=refine.version(subject))
        refine.reject(ANA, decision, no)
    with pytest.raises(NotFoundError, match="the survey has no size/few"):
        answered(refine, size="few")


def test_what_the_survey_knows_of_a_column_counts(refine: Refine) -> None:
    shop(refine)
    observe(refine, column("orders", "customer_id"), ShapeFact(sampled=100, nulls=40))
    observe(refine, column("order_items", "vendor_id"), ShapeFact(sampled=0, nulls=0))
    refine.choose(
        ANA,
        Choose(
            subject=column("order_items", "vendor_id"),
            choice=RelationsChoice(
                parents=(
                    RelationParent(parent=column("vendors", "id"), when="kind = 'v'"),
                    RelationParent(parent=column("payments", "id"), when="kind = 'p'"),
                )
            ),
            if_version=refine.version(column("order_items", "vendor_id")),
        ),
    )
    composite = ReferenceFact(
        parent=column("vendors", "id"), checked=0, matched=0, declared=True, composite=True
    )
    observe(refine, column("archive", "vendor_id"), composite)
    refine.choose(
        ANA,
        Choose(
            subject=key("payments"),
            choice=DispositionChoice(disposition=Disposition.STRUCTURE_ONLY),
            if_version=refine.version(key("payments")),
        ),
    )
    with refine.reading() as state:
        found = sizing.graph(state, case_sensitive=True).graph
    details = {(each.child, each.parent): detail for each, detail in found.references.items()}
    assert details["shop.orders", "shop.customers"] == Detail(0.6)
    assert details["shop.order_items", "shop.vendors"] == Detail(None, 2, conditional=True)
    assert details["shop.archive", "shop.vendors"] == Detail(None)
    assert found.tables["shop.payments"].disposition is Disposition.STRUCTURE_ONLY


def test_names_a_build_would_refuse_are_problems(refine: Refine) -> None:
    shop(refine)
    observe(refine, TableKey(("old", "orders")), VolumeFact(rows=5, bytes=None))
    refine.choose(
        ANA,
        Choose(
            subject=key("vendors"),
            choice=DispositionChoice(disposition=Disposition.EXCLUDE),
            if_version=refine.version(key("vendors")),
        ),
    )
    body = answered(
        refine,
        choice=SizesChoice(
            seeds={
                "shop.*": "TRUE",
                "shop.c*": "FALSE",
                "[\x07": "TRUE",
                "ghosts": "TRUE",
                "orders": "TRUE",
                "vendors": "TRUE",
            },
            follow=("customers -> ghosts", "customers", "customers -> shop.orders.buyer_id"),
        ),
    )
    assert body["problems"] == [
        "no table the survey knows is named [\x07",
        "no table the survey knows is named ghosts",
        "orders fits several tables: old.orders, shop.orders",
        "vendors is given a condition, but isn't copied with rows",
        "shop.* and shop.c* each give shop.countries a condition",
        "shop.* and shop.c* each give shop.customers a condition",
        "it follows customers -> ghosts, a reference the survey doesn't know",
        "it follows customers, a reference the survey doesn't know",
        "it follows customers -> shop.orders.buyer_id, a reference the survey doesn't know",
    ]
    assert body["unknown"] == ["old.orders"]
    old = listed(body)["old.orders"]
    assert (old["bytes"], old["share"]) == (None, None)


def test_a_table_given_two_conditions_is_a_problem(refine: Refine) -> None:
    shop(refine)
    seeds = {"*": "TRUE", "orders": "FALSE"}
    refine.add_size(ANA, AddSize(name="base", seeds=seeds, if_version=0))
    twice = answered(refine, choice=SizesChoice(extends="base", seeds={"shop.orders": "TRUE"}))
    assert twice["problems"] == ["orders and shop.orders each give shop.orders a condition"]
    # The size's own condition is the one it means.
    assert listed(twice)["orders"]["condition"] == "TRUE"
    once = answered(refine, choice=SizesChoice(extends="base", seeds={"orders": "TRUE"}))
    assert once["problems"] == []
    # A table's own seed settles what two patterns would dispute.
    own = {"*": "TRUE", "shop.o*": "FALSE", "orders": "TRUE", "order_items": "TRUE"}
    assert answered(refine, choice=SizesChoice(seeds=own))["problems"] == []


def test_a_reference_that_fits_two_columns_is_a_problem(refine: Refine) -> None:
    shop(refine)
    parent = column("customers", "id")
    declared = ReferenceFact(parent=parent, checked=0, matched=0, declared=True)
    observe(refine, column("orders", "billing_id"), declared)
    observe(refine, TableKey(("old", "customers")), VolumeFact(rows=5, bytes=50))
    follow = ("shop.customers -> orders", "customers -> shop.orders.customer_id")
    body = answered(refine, choice=SizesChoice(seeds={"shop.customers": "TRUE"}, follow=follow))
    columns = "(billing_id, customer_id), so name the child's column"
    tables = "in which customers fits several tables: old.customers, shop.customers"
    assert body["problems"] == [
        f"it follows shop.customers -> orders, which fits several references {columns}",
        f"it follows customers -> shop.orders.customer_id, {tables}",
    ]
    assert listed(body)["orders"]["why"] == "unselected"


def test_a_column_that_cannot_be_null_is_no_guess(refine: Refine) -> None:
    shop(refine)
    for name, nullable in (("customer_id", False), ("id", True)):
        fact = StructureFact(kind=ColumnKind.INTEGER, type="int", nullable=nullable)
        observe(refine, column("orders", name), fact)
    body = answered(refine, choice=SizesChoice(seeds={"orders": "TRUE"}))
    found = listed(body)
    assert found["customers"]["certainty"] == "estimated"
    assert found["countries"]["certainty"] == "guess"


SPEC = """\
name: shop-base
subset:
  seeds:
    vendors: "TRUE"
  follow:
    down:
      - customers -> orders
  edges:
    customers.country_code -> countries:
      follow: all
    orders.customer_id -> customers:
      on_missing: null
    orders.g_id -> ghosts:
      follow: all
    payments.vendor_id -> vendors:
      follow: some
  unselected: all
"""


def test_the_settings_files_say_what_the_survey_does_not_decide(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "shop-base.yml").write_text(SPEC)
    (specs / "shop-odd.yml").write_text("name: something-else\n")
    (specs / "shop-plain.yml").write_text("name: shop-plain\n")
    (specs / "shop-other.yml").write_text(
        "name: shop-other\nsubset:\n  jailer:\n    model: a.jm\n    datamodel: b\n"
    )
    started = Refine.start(tmp_path / "state", dataclasses.replace(NEW, specs=specs))
    try:
        shop(started)
        started.add_size(
            ANA,
            AddSize(
                name="base",
                seeds={"customers": "id < 5"},
                if_version=started.version(SizeKey("base")),
            ),
        )
        body = answered(started, choice=SizesChoice(extends="base"))
        assert body["unselected"] == "all"
        assert body["problems"] == [
            "the settings file names orders.g_id -> ghosts, a reference the survey doesn't know",
            "the settings file's entry for payments.vendor_id -> vendors isn't one a build reads",
        ]
        found = listed(body)
        assert found["countries"]["why"] == "whole"
        # The followed reference is the file's, since the size names none of its own.
        assert found["orders"]["why"] == "child"
        assert found["customers"]["needs_fallback"] == []
        assert found["vendors"]["why"] == "unselected"
        with pytest.raises(RefusedError, match="a Jailer model chooses"):
            answered(started, size="other", choice=SizesChoice())
    finally:
        started.stop()


def test_a_spec_that_is_no_size_gives_its_rules_to_the_sizes_that_extend_it(
    tmp_path: Path,
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "company.yml").write_text(
        'name: company\nsubset:\n  seeds:\n    countries: "TRUE"\n  unselected: none\n'
    )
    (specs / "shop.yml").write_text(
        "extends: company.yml\nname: shop\nsubset:\n  unselected: all\n  edges:\n"
        "    orders.customer_id -> customers:\n      on_missing: null\n"
    )
    (specs / "shop-micro.yml").write_text(
        'extends: shop.yml\nname: shop-micro\nsubset:\n  seeds:\n    orders: "TRUE"\n'
    )
    (specs / "shop-tiny.yml").write_text(
        "extends:\n  - shop.yml\n  - shop-micro.yml\nname: shop-tiny\nsubset:\n  unselected: fail\n"
    )
    (specs / "shop-lost.yml").write_text("extends: gone.yml\nname: shop-lost\n")
    started = Refine.start(tmp_path / "state", dataclasses.replace(NEW, specs=specs))
    try:
        shop(started)
        micro = SizesChoice(seeds={"orders": "TRUE"})
        body = answered(started, size="micro", choice=micro)
        assert (body["unselected"], body["problems"]) == ("all", [])
        found = listed(body)
        assert found["customers"]["why"] == "unselected"
        assert found["countries"]["condition"] == "TRUE"
        # What tiny shares with micro is micro's already, and tiny's own rule stands.
        assert started.subsets["tiny"].base == {}
        assert answered(started, size="tiny", choice=micro)["unselected"] == "fail"
        lost = answered(started, size="lost", choice=micro)
        problems = lost["problems"]
        assert isinstance(problems, list)
        assert len(problems) == 1
        assert str(problems[0]).startswith("the specs that size/lost extends can't be read: ")
        assert "gone.yml" in str(problems[0])
    finally:
        started.stop()


def test_a_size_must_extend_one_the_survey_has(refine: Refine) -> None:
    shop(refine)
    refine.add_size(ANA, AddSize(name="base", seeds={"*": "TRUE"}, if_version=0))
    refine.add_size(ANA, AddSize(name="few", extends="base", if_version=0))
    with pytest.raises(RefusedError, match="extend size/gone, which the survey doesn't have"):
        answered(refine, choice=SizesChoice(extends="gone"))
    with pytest.raises(RefusedError, match="in a cycle: base -> few -> base"):
        answered(refine, size="base", choice=SizesChoice(extends="few"))


# The API and the agents' tool


def test_the_api_and_the_tool_estimate_a_size(refine: Refine) -> None:
    shop(refine)
    refine.add_size(ANA, AddSize(name="all", seeds={"*": "TRUE"}, if_version=0))
    choice: dict[str, JsonValue] = {"extends": "all", "seeds": {"shop.order_items": "FALSE"}}
    said: list[dict[str, JsonValue]] = []

    async def steps(call: Tool) -> None:
        said.append(tool_object(await call("estimate_size", {"choice": choice, "limit": 1})))
        refused = await call("estimate_size", {"size": "gone"})
        assert refused.is_error

    with served(application(refine, AsOwner(refine))) as client:
        before = get(client, "/survey")["seq"]
        saved = post(client, "/sizes/estimate", {"size": "all"})
        assert saved["bytes"] == 262000
        assert saved["size"] == "all"
        draft = post(
            client, "/sizes/estimate", {"size": "all", "choice": {"seeds": {"*": "FALSE"}}}
        )
        assert draft["bytes"] == 0
        _refused(client)
        drive(Session(str(client.base_url).rstrip("/")), steps)
        assert get(client, "/survey")["seq"] == before
    assert said[0]["bytes"] == 62000
    assert list(listed(said[0])) == ["orders"]


def _refused(client: httpx.Client) -> None:
    missing = post(client, "/sizes/estimate", {"size": "gone"}, 404)
    assert missing["message"] == "the survey has no size/gone"
    post(client, "/sizes/estimate", {}, 422)
    post(client, "/sizes/estimate", {"choice": {"extends": "gone"}}, 422)


def cut(characters: int) -> ShortenRule:
    return ShortenRule(shorten=ShortenOptions(characters=characters))


def handled(refine: Refine, name: str, method: Method, rule: ShortenRule | ScrubRule) -> None:
    subject = column("orders", name)
    choice = HandlingChoice(method=method, rule=rule)
    refine.choose(ANA, Choose(subject=subject, choice=choice, if_version=refine.version(subject)))


def test_shortened_text_makes_a_table_smaller(refine: Refine) -> None:
    shop(refine)
    whole = 1_000_000
    observe(refine, key("orders"), VolumeFact(rows=5000, bytes=whole))
    every = {"choice": SizesChoice(seeds={"*": "TRUE"})}

    def orders() -> tuple[JsonValue, JsonValue, JsonValue]:
        found = listed(answered(refine, **every), "orders")["orders"]
        assert found["full_bytes"] == whole
        return found["bytes"], found["shortened"], found["unmeasured"]

    # Nobody measured the column, so it counts at full length.
    handled(refine, "body", Method.SHORTEN, cut(500))
    assert orders() == (whole, [], ["shop.orders.body"])
    log = LogFact(
        rows=5000,
        bytes=whole,
        sampled=100,
        share=0.9,
        kept=500,
        columns=(
            LongColumn(column=ColumnName("body"), characters=1500, saving=400_000),
            LongColumn(column=ColumnName("trace"), characters=300, saving=200_000),
        ),
    )
    observe(refine, key("orders"), log)
    assert orders() == (600_000, ["shop.orders.body"], [])
    # A shorter cut saves at least as much. The average can't say how much more.
    handled(refine, "body", Method.SHORTEN, cut(100))
    assert orders() == (600_000, ["shop.orders.body"], [])
    # A longer one saves in proportion to what it cuts off the average value.
    handled(refine, "body", Method.SHORTEN, cut(1000))
    assert orders() == (800_000, ["shop.orders.body"], [])
    handled(refine, "body", Method.SHORTEN, cut(2000))
    assert orders() == (whole, [], ["shop.orders.body"])
    # A cut beside a scrub counts too. An average below the cut says a shorter
    # one saves at least as much, and nothing about a longer one.
    both = ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=ShortenOptions(characters=100))
    handled(refine, "trace", Method.SCRUB, both)
    assert orders() == (800_000, ["shop.orders.trace"], ["shop.orders.body"])
    handled(refine, "trace", Method.SHORTEN, cut(700))
    assert orders() == (whole, [], ["shop.orders.body", "shop.orders.trace"])
    # No cut saves more than the text takes.
    handled(refine, "body", Method.SHORTEN, cut(1))
    handled(refine, "trace", Method.SHORTEN, cut(1))
    observe(refine, key("orders"), log.model_copy(update={"share": 0.5}))
    assert orders()[0] == 500_000


def test_shortened_text_is_counted_by_the_names_columns_have_now(refine: Refine) -> None:
    shop(refine)
    observe(refine, key("orders"), VolumeFact(rows=5000, bytes=1_000_000))
    long = LongColumn(column=ColumnName("body"), characters=1500, saving=400_000)
    log = LogFact(rows=5000, bytes=1_000_000, sampled=100, share=0.9, kept=500, columns=(long,))
    observe(refine, key("orders"), log)
    handled(refine, "body", Method.SHORTEN, cut(500))
    refine.survey.append(
        SubjectRenamed(
            actor=ANA.actor, subject=column("orders", "text"), old=column("orders", "body")
        )
    )
    every = {"choice": SizesChoice(seeds={"*": "TRUE"})}
    found = listed(answered(refine, **every), "orders")["orders"]
    assert (found["bytes"], found["shortened"]) == (600_000, ["shop.orders.text"])
    # A size that copies no row says nothing about shortening them.
    none = {"choice": SizesChoice(seeds={"orders": "FALSE"})}
    found = listed(answered(refine, **none), "orders")["orders"]
    assert (found["bytes"], found["shortened"], found["unmeasured"]) == (0, [], [])
