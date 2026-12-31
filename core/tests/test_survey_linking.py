# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What names say about references, and how a judge's answer about them is held to the question."""

import pytest

from datadouble.catalog import ColumnKind, Table
from datadouble.names import ColumnName, TableName
from datadouble.survey import linking
from datadouble.survey.linking import Link, Pair, Parent, Tables, Weighed
from datadouble.survey.model import Tie
from fakes import table

TEXT = ColumnKind.TEXT

SCHEMA = ("shop",)


def parent(name: str, key: str = "id") -> Parent:
    return Parent(TableName.of("public", name), ColumnName(key))


def tables(*names: str) -> Tables:
    return Tables(table(name, ["id"]) for name in names)


def suggested(known: Tables, child: Table, column: str) -> list[str]:
    found = child.column(ColumnName(column))
    assert found is not None
    return [each.table.name for each in known.of(child, found)]


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("customerId", "customer_id"),
        ("Shop::OrderItem", "order_item"),
        ("App\\Models\\Order", "order"),
        ("shop.orders", "orders"),
        ("Order Items", "order_items"),
    ],
)
def test_names_are_compared_as_words(name: str, words: str) -> None:
    assert linking.words(name) == words


def test_a_column_suggests_the_longest_name_a_table_has() -> None:
    known = Tables(
        (
            table("customers", ["id"]),
            table("billing_customers", ["id"]),
            table("categories", ["id"]),
            table("couriers", ["courier_id"], key=("courier_id",)),
            table("tags", ["id", "tag"], key=("id", "tag")),
            table("teams", ["id"], kinds={"id": ColumnKind.UUID}),
        )
    )
    child = table(
        "orders",
        [
            "id",
            "customer_id",
            "billing_customer_id",
            "shipping_customer_id",
            "categoryId",
            "courier_id",
            "tag_id",
            "team_id",
            "uuid",
            "total",
        ],
    )
    assert suggested(known, child, "customer_id") == ["customers"]
    assert suggested(known, child, "billing_customer_id") == ["billing_customers"]
    assert suggested(known, child, "shipping_customer_id") == ["customers"]
    assert suggested(known, child, "categoryId") == ["categories"]
    assert suggested(known, child, "courier_id") == ["couriers"]
    # A key of two columns, or of another kind, is no parent.
    assert suggested(known, child, "tag_id") == []
    assert suggested(known, child, "team_id") == []
    assert suggested(known, child, "uuid") == []
    assert suggested(known, child, "total") == []
    assert [column.name for column in linking.undeclared(child)][-1] == "team_id"


def test_a_type_names_a_table_of_the_same_kind_of_key_and_only_one() -> None:
    child = table("notes", ["id", "about_type", "about_id"], kinds={"about_type": TEXT})
    column = child.column(ColumnName("about_id"))
    assert column is not None
    known = tables("orders", "notes", "box", "boxes")
    assert known.typed(child, column, "Order") == parent("orders")
    # A comment can be about a comment.
    assert known.typed(child, column, "Note") == parent("notes")
    assert known.typed(child, column, "Box") is None
    assert known.typed(child, column, "Newsletter") is None
    assert linking.pairs(child) == (Pair(ColumnName("about_type"), ColumnName("about_id")),)
    # A number is no name, and a type with no key beside it is no pair.
    assert linking.pairs(table("a", ["id", "b_type", "b_id"])) == ()
    assert linking.pairs(table("a", ["id", "b_type"], kinds={"b_type": TEXT})) == ()


def test_a_module_is_written_down_only_when_the_schema_or_two_tables_vouch_for_it() -> None:
    orders, users = parent("orders"), parent("users")

    def safe(**named: Parent) -> set[str]:
        return set(linking.safe_types({k.replace("__", "::"): v for k, v in named.items()}, SCHEMA))

    assert safe(Order=orders) == {"Order"}
    assert safe(Shop__Order=orders) == {"Shop::Order"}
    # One table under a module could be anybody's name, however many rows have it.
    assert safe(JaneDoe__Order=orders) == set()
    assert safe(JaneDoe__Shop__Order=orders) == set()
    assert safe(JaneDoe__Order=orders, JaneDoe__Orders=orders) == set()
    assert safe(Billing__Order=orders, Billing__User=users) == {"Billing::Order", "Billing::User"}
    laravel = {r"App\Models\Order": orders, r"App\Models\User": users}
    assert linking.safe_types(laravel, ()) == set(laravel)
    assert linking.safe_types({"Jane Doe/Order": orders, "+1 555-0100": users}, ()) == set()


def test_only_a_table_that_refers_to_something_is_worth_asking_about() -> None:
    assert not linking.asks(table("countries", ["id", "name"]))
    assert linking.asks(table("orders", ["id", "customer_id"]))
    declared = table("orders", ["id", "buyer"], references=[("fk", ("buyer",), "users", ("id",))])
    assert linking.asks(declared)
    assert linking.undeclared(declared) == ()


@pytest.mark.parametrize(
    ("child", "column", "tie"),
    [
        ("audit_logs", "user_id", Tie.RECORD),
        ("page_versions", "page_id", Tie.RECORD),
        ("orders", "created_by_id", Tie.MENTION),
        ("orders", "approver_id", Tie.MENTION),
        ("blogs", "author_id", None),
        ("orders", "user_id", None),
    ],
)
def test_names_alone_settle_a_few_ties(child: str, column: str, tie: Tie | None) -> None:
    assert linking.tie_of(child, column) is tie


def test_a_reference_holds_by_its_values_and_the_judges_word() -> None:
    def link(matched: int, checked: int = 100) -> Link:
        return Link(ColumnName("user_id"), parent("users"), checked=checked, matched=matched)

    part, none = Weighed(Tie.PART), Weighed(Tie.NONE)
    assert linking.holds(link(95), None)
    assert not linking.holds(link(94), None)
    assert linking.holds(link(80), part)
    assert not linking.holds(link(79), part)
    assert not linking.holds(link(100), none)
    assert not linking.holds(link(0, 0), part)
    # The judge's word is enough for a type whose rows weren't read.
    unread = Link(ColumnName("about_id"), parent("users"), when="about_type = 'User'")
    assert linking.holds(unread, part)
    assert not linking.holds(unread, none)
    assert not linking.holds(unread, None)
    assert link(0, 0).share == 0


def test_the_judge_may_reject_what_only_the_survey_accepted() -> None:
    user = ColumnName("user_id")
    answer = {"references": [{"column": "user_id", "parent": "public.users", "tie": "none"}]}
    for confirmed, expected in ((False, {(user, "public.users"): Weighed(Tie.NONE)}), (True, {})):
        links = [Link(user, parent("users"), accepted=True, confirmed=confirmed)]
        found = linking.weighed(answer, links, [], tables("users"))
        assert found is not None
        assert dict(found.ties) == expected


def test_an_answer_is_held_to_what_was_asked() -> None:
    user, team = ColumnName("user_id"), ColumnName("team_id")
    links = [
        Link(user, parent("users"), declared=True),
        Link(ColumnName("shop_id"), parent("shops"), checked=9, matched=9),
    ]

    def entry(column: str, name: str, tie: str, reason: str = "") -> dict[str, str]:
        return {"column": column, "parent": f"public.{name}", "tie": tie, "reason": reason}

    answer = {
        "references": [
            entry("user_id", "users", "none"),
            entry("shop_id", "shops", "none", " It is \n a count. "),
            entry("shop_id", "users", "part"),
        ],
        "guesses": [
            entry("team_id", "groups", "part"),
            entry("team_id", "nowhere", "part"),
            entry("other_id", "groups", "part"),
        ],
    }
    known = tables("users", "shops", "groups")
    found = linking.weighed(answer, links, [team], known)
    assert found is not None
    # The database enforces a declared reference, whatever the judge says.
    assert dict(found.ties) == {
        (ColumnName("shop_id"), "public.shops"): Weighed(Tie.NONE, "It is a count.")
    }
    assert found.guesses == ((team, parent("groups"), Weighed(Tie.PART)),)
    assert linking.weighed("nonsense", links, [], known) is None


def test_a_question_names_the_tables_only_when_a_parent_must_be_guessed() -> None:
    child = table("orders", ["id", "user_id", "team_id"])
    users = table("users", ["id", "name"], kinds={"name": TEXT})
    links = [Link(ColumnName("user_id"), parent("users"), checked=5, matched=4)]
    known = {"public.users": users}
    asked = linking.question(child, links, [], known, [])
    assert asked == {
        "table": "public.orders",
        "columns": ["id integer", "user_id integer", "team_id integer"],
        "references": [
            {
                "column": "user_id",
                "parent": "public.users",
                "values_checked": 5,
                "values_matched": 4,
            }
        ],
        "parents": {"public.users": ["id integer", "name text"]},
    }
    guessing = linking.question(child, links, [ColumnName("team_id")], known, ["team_id -> x: y"])
    assert guessing["unmatched"] == ["team_id"]
    assert guessing["tables"] == ["public.users"]
    assert guessing["said"] == ["team_id -> x: y"]
