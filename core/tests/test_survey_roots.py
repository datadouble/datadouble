# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Core tables: ranking them, and the sizes seeded from them, in a survey and a session."""

import datetime as dt
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from test_survey_profiling import NOW, ProfilingEngine, Script, ago
from test_survey_profiling import name as crm

from datadouble.catalog import Catalog, ColumnKind
from datadouble.engine import TableStats
from datadouble.names import ColumnName, SpecName
from datadouble.registry import Registry
from datadouble.spec import OnMissing, parse_spec
from datadouble.survey import profiling, render, roots, seeding
from datadouble.survey.drift import drift
from datadouble.survey.keys import ColumnKey, SizeKey, SubjectKeyError, TableKey, table_key
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    CoreFact,
    DecisionAccepted,
    DecisionFlaggedStale,
    DecisionProposed,
    Disposition,
    DispositionChoice,
    Event,
    Fact,
    FactContradicted,
    FactObserved,
    ReferenceFact,
    RelationsChoice,
    SeedFact,
    SizesChoice,
    SubjectRenamed,
    TimeChoice,
    TimeFact,
    VolumeFact,
)
from datadouble.survey.roots import CoreRole, Link, Node, Seeding
from datadouble.survey.session import (
    SURVEY_ACTOR,
    AddSize,
    Caller,
    Choose,
    Decide,
    Options,
    Propose,
    Refine,
    Written,
)
from fakes import FakeSource, catalog, table

ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))
NEW = Options(owner="ana@example.com", pipeline=SpecName("shop"), table_parts=2)
LONG_AGO = NOW - dt.timedelta(days=900)


def node(name: str, rows: int, time: str | None = None, *, stale: bool = False) -> Node:
    column = None if time is None else ColumnName(time)
    return Node(name=name, rows=rows, bytes=rows * 10, time=column, stale=stale)


def link(parent: str, child: str, column: str) -> Link:
    return Link(parent=parent, child=child, column=ColumnName(column))


SHOP_NODES = (
    node("customers", 1000, "created_at"),
    node("orders", 5000, "ordered_at"),
    node("order_items", 20000),
    node("reviews", 300, "written_at"),
    node("products", 200, stale=True),
    node("categories", 10),
    node("countries", 20, stale=True),
    node("vendors", 100, "joined_at"),
    node("vendor_payments", 3000, "paid_at"),
    node("tags", 5),
    node("taggings", 10),
    node("settings", 3),
)
SHOP_LINKS = (
    link("customers", "orders", "customer_id"),
    link("orders", "order_items", "order_id"),
    link("products", "order_items", "product_id"),
    link("customers", "reviews", "customer_id"),
    link("products", "reviews", "product_id"),
    link("categories", "products", "category_id"),
    link("countries", "customers", "country_code"),
    link("countries", "vendors", "country_code"),
    link("vendors", "vendor_payments", "vendor_id"),
    link("tags", "taggings", "tag_id"),
    link("customers", "customers", "referrer_id"),
    link("customers", "ghosts", "customer_id"),
)


def test_the_ranking_finds_roots_candidates_and_lookups() -> None:
    ranked = {each.table: each for each in roots.rank(SHOP_NODES, SHOP_LINKS)}
    assert [(name, each.role, each.rank) for name, each in ranked.items()] == [
        ("customers", CoreRole.ROOT, 1),
        ("vendors", CoreRole.ROOT, 2),
        ("tags", CoreRole.CANDIDATE, 3),
        ("countries", CoreRole.LOOKUP, None),
        ("products", CoreRole.LOOKUP, None),
    ]
    customers = ranked["customers"]
    assert (customers.tables, customers.rows) == (3, 26300)
    assert customers.share == round(26300 / 29648, 4)
    assert customers.down == (
        link("customers", "orders", "customer_id"),
        link("customers", "reviews", "customer_id"),
        link("orders", "order_items", "order_id"),
    )
    assert customers.busiest == link("customers", "orders", "customer_id")
    assert ranked["tags"].busiest is None
    assert ranked["countries"].referenced_by == 2
    assert roots.rank((), ()) == ()


def test_tables_that_refer_to_each_other_are_both_candidates() -> None:
    nodes = (node("a", 10, "at"), node("b", 20, "at"))
    links = (link("a", "b", "a_id"), link("b", "a", "b_id"))
    ranked = roots.rank(nodes, links)
    assert [(each.table, each.role, each.down) for each in ranked] == [
        ("a", CoreRole.ROOT, (link("a", "b", "a_id"),)),
        ("b", CoreRole.CANDIDATE, (link("b", "a", "b_id"),)),
    ]
    assert ranked[0].share == 1.0
    empty = roots.rank((node("a", 0), node("b", 0)), (link("a", "b", "a_id"),))
    assert empty[0].share == 0.0


def test_a_table_two_paths_reach_is_counted_once() -> None:
    nodes = (node("a", 1, "at"), node("b", 1), node("c", 1), node("d", 1))
    links = (
        link("a", "b", "a_id"),
        link("a", "c", "a_id"),
        link("b", "d", "b_id"),
        link("c", "d", "c_id"),
    )
    (top, *_) = roots.rank(nodes, links)
    assert (top.table, top.tables, top.rows, len(top.down)) == ("a", 3, 4, 4)


def test_a_busy_table_with_no_last_write_is_no_lookup() -> None:
    # Most engines don't say when a table was last written: users is a core table, not a lookup.
    activity = [f"activity_{n}" for n in range(6)]
    nodes = (node("users", 5000), *(node(name, 60000, "at") for name in activity))
    links = tuple(link("users", name, "user_id") for name in activity)
    (users,) = roots.rank(nodes, links)
    assert (users.table, users.role, users.tables) == ("users", CoreRole.ROOT, 6)
    assert users.busiest == link("users", "activity_0", "user_id")


def test_a_small_parent_neither_ranks_first_nor_blocks_its_children() -> None:
    # countries is written lately, yet it is small next to customers: customers is the core table.
    nodes = (
        node("countries", 250, "updated_at"),
        node("customers", 100000, "created_at"),
        node("orders", 400000, "ordered_at"),
        node("vendors", 100),
        node("plans", 5),
        node("accounts", 500, "created_at"),
        node("contacts", 5000, "created_at"),
    )
    links = (
        link("countries", "customers", "country_id"),
        link("countries", "vendors", "country_id"),
        link("customers", "orders", "customer_id"),
        link("plans", "accounts", "plan_id"),
        link("accounts", "contacts", "account_id"),
    )
    ranked = {each.table: (each.role, each.rank) for each in roots.rank(nodes, links)}
    assert ranked == {
        "customers": (CoreRole.ROOT, 1),
        "accounts": (CoreRole.CANDIDATE, 2),
        "countries": (CoreRole.LOOKUP, None),
        "plans": (CoreRole.LOOKUP, None),
    }
    # A small parent with a single child that has nothing below it is still a core table.
    (accounts,) = roots.rank(
        (node("accounts", 20), node("contacts", 400, "created_at")),
        (link("accounts", "contacts", "account_id"),),
    )
    assert accounts.role is CoreRole.ROOT


def test_tables_attached_through_unfollowed_references_get_no_rows() -> None:
    nodes = (
        node("customers", 100, "at"),
        node("orders", 400, "at"),
        node("order_notes", 900),
        node("note_tags", 50),
        node("other", 30),
    )
    links = (link("customers", "orders", "customer_id"), link("order_notes", "note_tags", "n"))
    attached = (link("orders", "order_notes", "order_id"),)
    customers = next(e for e in roots.rank(nodes, links, attached) if e.table == "customers")
    assert customers.attached == ("note_tags", "order_notes")
    rows, _ = roots.estimate(nodes, customers, 10)
    assert rows == 10 + 40 + 30


def test_the_ranking_keeps_the_best_candidates() -> None:
    nodes = [node(f"p{n}", 1) for n in range(8)] + [node(f"c{n}", 1) for n in range(8)]
    links = [link(f"p{n}", f"c{n}", "p_id") for n in range(8)]
    assert len(roots.rank(nodes, links)) == roots.CANDIDATES


def test_an_estimate_scales_what_descends_from_the_selected_rows() -> None:
    customers = next(each for each in roots.rank(SHOP_NODES, SHOP_LINKS) if each.rank == 1)
    rows, size = roots.estimate(SHOP_NODES, customers, 100)
    whole = sum(n.rows for n in SHOP_NODES)
    assert rows == whole - 26300 + 2630
    assert size == rows * 10
    zero = roots.Ranked("settings", CoreRole.CANDIDATE, 1, 0, 0, 0.0)
    assert roots.estimate((node("settings", 0),), zero, 5) == (0, 0)
    assert roots.expected_parents(0, 10) == 0
    assert roots.expected_parents(100, 100) == 63


# Keys and models


def test_table_keys_parse_and_models_refuse_others() -> None:
    assert table_key('crm."order items"') == TableKey(("crm", "order items"))
    with pytest.raises(SubjectKeyError, match="is not a table key"):
        table_key("crm.contacts:$.x")
    with pytest.raises(ValidationError, match="a table key is a string"):
        SeedFact.model_validate_json(
            '{"seeding": "own", "table": 3, "column": "at", "days": 7, "condition": "TRUE",'
            ' "selected": 1, "rows": 1, "bytes": 1}'
        )
    fact = SeedFact(
        seeding=Seeding.OWN,
        table=TableKey(("shop", "customers")),
        column=ColumnName("at"),
        days=7,
        condition="TRUE",
        selected=1,
        rows=1,
        bytes=1,
    )
    assert SeedFact.model_validate_json(fact.model_dump_json()) == fact
    assert SeedFact.model_validate({**fact.model_dump(), "table": fact.table}) == fact


# In a session


def key(name: str) -> TableKey:
    return TableKey(("shop", name))


def column(table: str, name: str) -> ColumnKey:
    return ColumnKey(key(table), ColumnName(name))


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW)
    yield started
    started.stop()


def observe(refine: Refine, subject: TableKey | ColumnKey, fact: Fact) -> int:
    event = FactObserved(actor=SURVEY_ACTOR, subject=subject, fact=fact)
    return refine.record(event, contradict=True).seq


def shop(refine: Refine) -> None:
    """A survey of a small shop, with the facts the ranking reads."""
    for name, rows, time, written in (
        ("customers", 1000, "created_at", NOW),
        ("orders", 5000, "ordered_at", NOW),
        ("order_items", 20000, None, None),
        ("countries", 20, None, LONG_AGO),
        ("vendors", 100, None, NOW),
        ("payments", 30, "paid_at", NOW),
        ("archive", 50, None, None),
    ):
        observe(refine, key(name), VolumeFact(rows=rows, bytes=rows * 10, written=written))
        if time is not None:
            newest = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
            observe(refine, key(name), TimeFact(column=ColumnName(time), newest=newest))
    for child, name, parent in (
        ("orders", "customer_id", "customers"),
        ("order_items", "order_id", "orders"),
        ("customers", "country_code", "countries"),
        ("vendors", "country_code", "countries"),
        ("payments", "vendor_id", "vendors"),
        ("archive", "order_id", "orders"),
    ):
        fact = ReferenceFact(parent=column(parent, "id"), checked=0, matched=0, declared=True)
        observe(refine, column(child, name), fact)


def everything(written: Written) -> list[Event]:
    return [written.event, *written.also]


def rank(refine: Refine) -> dict[TableKey, int]:
    """Record the ranking as a survey does, and its seed estimates."""
    with refine.reading() as state:
        found, ranked = seeding.ranking(state, case_sensitive=False)
    facts = seeding.core_facts(found, ranked)
    written = {table: observe(refine, table, fact) for table, fact in facts.items()}
    for seeded, way, name, days in (
        (key("customers"), Seeding.OWN, "created_at", 30),
        (key("customers"), Seeding.OWN, "created_at", 7),
        (key("orders"), Seeding.CHILD, "ordered_at", 30),
    ):
        observe(
            refine,
            key("customers"),
            SeedFact(
                seeding=way,
                table=seeded,
                column=ColumnName(name),
                days=days,
                condition=f"\"{name}\" >= :as_of - interval '{days} days'",
                selected=100,
                rows=2000,
                bytes=20000,
                estimated=way is Seeding.CHILD,
            ),
        )
    return written


def test_a_survey_ranks_from_its_facts(refine: Refine) -> None:
    shop(refine)
    written = rank(refine)
    with refine.reading() as state:
        held = seeding.held(state)
        ways = seeding.choices(state)
        body = seeding.as_json(state)
    assert {table: fact.role for table, (_, fact) in held.items()} == {
        key("customers"): CoreRole.ROOT,
        key("vendors"): CoreRole.CANDIDATE,
        key("countries"): CoreRole.LOOKUP,
    }
    assert held[key("customers")][0] == written[key("customers")]
    own, child = ways[0], ways[1]
    assert (own.seeding, own.table, own.column) == (
        Seeding.OWN,
        key("customers"),
        "created_at",
    )
    assert [window.days for window in own.windows] == [7, 30]
    assert own.follow == (
        "shop.customers -> shop.orders.customer_id",
        "shop.orders -> shop.archive.order_id",
        "shop.orders -> shop.order_items.order_id",
    )
    assert (child.seeding, child.table, child.others) == (
        Seeding.CHILD,
        key("orders"),
        (key("archive"), key("customers"), key("order_items")),
    )
    # vendors has no time column, so only its child by time can seed it, and nobody counted it.
    assert [(way.root, way.seeding, way.windows) for way in ways[2:]] == [
        (key("vendors"), Seeding.CHILD, ())
    ]
    window = child.windows[0]
    choice = seeding.proposal(state, child, window)
    assert choice == SizesChoice(
        seeds={
            "*": "TRUE",
            "shop.orders": "\"ordered_at\" >= :as_of - interval '30 days'",
            "shop.archive": "FALSE",
            "shop.customers": "FALSE",
            "shop.order_items": "FALSE",
        },
        follow=own.follow,
    )
    assert seeding.size_name(child, 30) == "customers-by-orders-30d"
    assert seeding.described(own, own.windows[0]).endswith(
        "100 shop.customers rows, and 2,000 rows and 20,000 bytes in all"
    )
    assert "about 100" in seeding.described(child, window)
    ranking = body["ranking"] if isinstance(body, dict) else None
    assert isinstance(ranking, list)
    assert [entry["table"] for entry in ranking if isinstance(entry, dict)] == [
        "shop.customers",
        "shop.vendors",
        "shop.countries",
    ]


def test_names_and_windows_for_seeded_sizes() -> None:
    way = seeding.Way(
        root=TableKey(("shop", "Ünïcode Customers!")),
        seeding=Seeding.CHILD,
        table=TableKey(("shop", "x" * 80)),
        column=ColumnName("at"),
        windows=(),
        follow=(),
        others=(),
        core=1,
    )
    name = seeding.size_name(way, 365)
    assert name.endswith("-365d")
    assert len(name) == 63
    assert name.startswith("n-code-customers-by-xxx")
    odd = seeding.Way(
        TableKey(("s", "__")), Seeding.OWN, TableKey(("s", "__")), ColumnName("a"), (), (), (), 1
    )
    assert seeding.size_name(odd, 7) == "table-7d"
    assert seeding.default_days(()) is None
    assert seeding.default_days((7, 30, 90)) == 30
    assert seeding.default_days((7, 14)) == 14
    assert seeding.recolumned("`at` >= :as_of - INTERVAL 7 DAY", ColumnName("at"), ColumnName("b"))
    assert seeding.recolumned("at >= :as_of - 7d", ColumnName("at"), ColumnName("b")) == (
        "b >= :as_of - 7d"
    )
    assert seeding.recolumned("[at] >= 1", ColumnName("at"), ColumnName("b")) is None
    assert seeding.counted(1, "table") == "1 table"
    assert seeding.counted(1200, "row") == "1,200 rows"


def test_a_session_ranks_again_and_flags_seeded_sizes_stale(refine: Refine) -> None:
    shop(refine)
    written = rank(refine)
    with refine.reading() as state:
        way = seeding.choices(state)[0]
        choice = seeding.proposal(state, way, way.windows[-1])
    proposed = refine.record(
        DecisionProposed(
            actor=SURVEY_ACTOR,
            subject=SizeKey("customers-30d"),
            choice=choice,
            rests_on=(written[key("customers")],),
            reasoning="customers is a core table",
        )
    )
    # A person says archive.order_id refers to nothing: what descends from customers changes.
    changed = refine.choose(
        ANA,
        Choose(
            subject=column("archive", "order_id"),
            choice=RelationsChoice(parent=None),
            reasoning="archived orders keep their old ids",
            if_version=refine.version(column("archive", "order_id")),
        ),
    )
    types = [event.type for event in everything(changed)]
    assert "fact.observed" in types
    assert "fact.contradicted" in types
    assert "decision.flagged_stale" in types
    with refine.reading() as state:
        held = seeding.held(state)
        record = state.decisions[proposed.seq]
        assert record.stale
        customers = held[key("customers")][1]
        assert customers.tables == 2
        assert key("archive") not in held
    contradicted = [e for e in everything(changed) if isinstance(e, FactContradicted)]
    assert contradicted[0].fact == written[key("customers")]
    flagged = [e for e in everything(changed) if isinstance(e, DecisionFlaggedStale)]
    assert flagged[0].decision == proposed.seq

    # Excluding vendors takes it out of the ranking: its fact says it ranks no longer.
    gone = refine.choose(
        ANA,
        Choose(
            subject=key("vendors"),
            choice=DispositionChoice(disposition=Disposition.EXCLUDE),
            reasoning="vendors stay out of copies",
            if_version=refine.version(key("vendors")),
        ),
    )
    observed = [
        e.fact
        for e in everything(gone)
        if isinstance(e, FactObserved) and e.subject == key("vendors")
    ]
    assert observed == [CoreFact(role=CoreRole.NONE)]
    with refine.reading() as state:
        body = seeding.as_json(state)
    assert "shop.vendors" not in str(body)
    # Nothing that changes the ranking writes nothing new.
    again = refine.choose(
        ANA,
        Choose(
            subject=key("orders"),
            choice=DispositionChoice(disposition=Disposition.KEEP),
            reasoning="orders are kept",
            if_version=refine.version(key("orders")),
        ),
    )
    assert sorted(e.type for e in everything(again)) == ["decision.accepted", "decision.proposed"]


def test_new_row_counts_alone_rank_nothing_again(refine: Refine) -> None:
    shop(refine)
    written = rank(refine)
    with refine.reading() as state:
        way = seeding.choices(state)[0]
        choice = seeding.proposal(state, way, way.windows[-1])
    proposed = refine.record(
        DecisionProposed(
            actor=SURVEY_ACTOR,
            subject=SizeKey("customers-30d"),
            choice=choice,
            rests_on=(written[key("customers")],),
            reasoning="customers is a core table",
        )
    )
    # A judge pass counts the tables again: the rows and shares move, the shape doesn't.
    for name, rows in (("customers", 1500), ("orders", 9000), ("order_items", 30000)):
        observe(refine, key(name), VolumeFact(rows=rows, bytes=rows * 10, written=NOW))
    with refine.reading() as state:
        assert seeding.held(state)[key("customers")][0] == written[key("customers")]
        assert not state.decisions[proposed.seq].stale


def test_a_write_says_what_the_ranking_wrote_because_of_it(refine: Refine) -> None:
    shop(refine)
    rank(refine)
    subject = column("archive", "order_id")
    proposed = refine.propose(
        ANA,
        Propose(
            subject=subject,
            choice=RelationsChoice(parent=None),
            reasoning="archived orders keep their old ids",
            if_version=refine.version(subject),
        ),
    )
    accepted = refine.accept(
        ANA,
        proposed.event.seq,
        Decide(reasoning="checked", if_version=refine.version(subject)),
    )
    observed = [e for e in accepted.also if isinstance(e, FactObserved)]
    assert {e.subject for e in observed} == {key("customers")}


def test_a_renamed_table_ranks_again(refine: Refine) -> None:
    shop(refine)
    rank(refine)
    clients = key("clients")
    refine.record(SubjectRenamed(actor=refine.actor, subject=clients, old=key("customers")))
    with refine.reading() as state:
        held = seeding.held(state)
        fact = held[clients][1]
        assert fact.role is CoreRole.ROOT
        assert fact.down[0].parent == clients


def test_inferred_references_alone_find_the_core_table(refine: Refine) -> None:
    # A schema with no foreign keys: members, its activity tables, and a few small settings.
    rows = {
        "members": (3000, "joined_at"),
        "logins": (90000, "at"),
        "posts": (20000, "posted_at"),
        "messages": (50000, "sent_at"),
        "plan_types": (5, None),
        "settings": (12, None),
    }
    for name, (count, time) in rows.items():
        observe(refine, key(name), VolumeFact(rows=count, bytes=count * 10, written=None))
        if time is not None:
            observe(refine, key(name), TimeFact(column=ColumnName(time), indexed=True))
    for child, name, parent in (
        ("logins", "member_id", "members"),
        ("posts", "member_id", "members"),
        ("messages", "sender_id", "members"),
        ("members", "plan_type_id", "plan_types"),
    ):
        subject = column(child, name)
        seq = observe(
            refine, subject, ReferenceFact(parent=column(parent, "id"), checked=100, matched=99)
        )
        refine.record(
            DecisionProposed(
                actor=SURVEY_ACTOR,
                subject=subject,
                choice=RelationsChoice(parent=column(parent, "id")),
                rests_on=(seq,),
                reasoning="99 of 100 sampled values are its keys",
            )
        )
    with refine.reading() as state:
        proposals = [
            (r.id, r.subject) for r in state.decisions.values() if r.channel is Channel.RELATIONS
        ]
    for decision, decided in proposals:
        accepted = DecisionAccepted(
            actor=SURVEY_ACTOR, subject=decided, decision=decision, reasoning="holds"
        )
        refine.record(accepted)
    with refine.reading() as state:
        _, ranked = seeding.ranking(state, case_sensitive=False)
    by_table = {each.table: each for each in ranked}
    members = by_table["shop.members"]
    assert (members.role, members.tables) == (CoreRole.ROOT, 3)
    assert members.busiest == link("shop.members", "shop.logins", "member_id")
    assert by_table["shop.plan_types"].role is CoreRole.LOOKUP
    assert "shop.settings" not in by_table


def test_a_changed_time_column_rewrites_the_seed_and_drops_its_estimate(
    refine: Refine,
) -> None:
    shop(refine)
    rank(refine)
    refine.choose(
        ANA,
        Choose(
            subject=key("customers"),
            choice=TimeChoice(column=ColumnName("signed_up")),
            reasoning="created_at is when the row was imported",
            if_version=refine.version(key("customers")),
        ),
    )
    with refine.reading() as state:
        own = seeding.choices(state)[0]
        assert own.column == "signed_up"
        window = own.windows[-1]
        assert window.condition == "\"signed_up\" >= :as_of - interval '30 days'"
        assert (window.rows, window.fact) == (None, None)
        assert seeding.described(own, window).endswith("(not estimated)")
        assert seeding.time_column(state, key("customers")) == "signed_up"
    refine.choose(
        ANA,
        Choose(
            subject=key("orders"),
            choice=TimeChoice(column=None),
            reasoning="orders have no time column",
            if_version=refine.version(key("orders")),
        ),
    )
    with refine.reading() as state:
        assert all(way.table != key("orders") for way in seeding.choices(state))
    # A seed fact the time column can't be rewritten for is left out.
    observe(
        refine,
        key("customers"),
        SeedFact(
            seeding=Seeding.OWN,
            table=key("customers"),
            column=ColumnName("created_at"),
            days=90,
            condition="DATEADD(day, -90, :as_of) <= created",
            selected=1,
            rows=1,
            bytes=1,
        ),
    )
    with refine.reading() as state:
        assert [w.days for w in seeding.choices(state)[0].windows] == [7, 30]


def test_a_seeded_size_extends_all_and_renders_its_edges(refine: Refine) -> None:
    shop(refine)
    rank(refine)
    refine.add_size(ANA, AddSize(name="all", seeds={"*": "TRUE"}, if_version=0))
    with refine.reading() as state:
        way = seeding.choices(state)[0]
        choice = seeding.proposal(state, way, way.windows[-1])
    assert choice.extends == "all"
    assert "*" not in choice.seeds
    refine.add_size(
        ANA,
        AddSize(
            name="customers-30d",
            extends=choice.extends,
            seeds=choice.seeds,
            follow=choice.follow,
            if_version=0,
        ),
    )
    with refine.reading() as state:
        rendered = render.render(state)
        files = {
            render.spec_file(name): spec.text(
                "name: x\nsources: {}\n" if spec.extends is None else None, own=False
            )
            for name, spec in rendered.items()
        }
        text = files["shop-customers-30d.yml"]
        assert "  follow:\n    down:\n      - shop.customers -> shop.orders.customer_id\n" in text
        assert drift(state, files) == []
        # A hand-edited edge is a change drift proposes; a size without edges ignores them.
        edited = text.replace("shop.orders.customer_id", "shop.orders.buyer_id")
        found = drift(state, {**files, "shop-customers-30d.yml": edited})
    proposals = [d for d in found if isinstance(d, DecisionProposed)]
    assert [p.subject for p in proposals] == [SizeKey("customers-30d")]
    assert isinstance(proposals[0].choice, SizesChoice)
    assert proposals[0].choice.follow is not None
    assert "shop.customers -> shop.orders.buyer_id" in proposals[0].choice.follow
    hand = "extends: shop-all.yml\nname: shop-qa\nsubset:\n  follow:\n    down:\n    - a -> b.c\n"
    refine.add_size(ANA, AddSize(name="qa", extends="all", if_version=0))
    with refine.reading() as state:
        assert render.render(state)[SpecName("shop-qa")].text(hand).count("a -> b.c") == 1
        assert [
            d
            for d in drift(state, {**files, "shop-qa.yml": hand})
            if isinstance(d, DecisionProposed)
        ] == []


def test_a_sizes_fallbacks_render_and_read_back(refine: Refine) -> None:
    shop(refine)
    refine.add_size(ANA, AddSize(name="all", seeds={"*": "TRUE"}, if_version=0))
    edge = "shop.orders.approver_id -> shop.customers"
    size = AddSize(name="qa", extends="all", on_missing={edge: OnMissing.NULL}, if_version=0)
    refine.add_size(ANA, size)
    # A person's ``follow: all`` stays, and a fallback the size doesn't have goes.
    hand = """\
extends: shop-all.yml
name: shop-qa
subset:
  edges:
    a.b -> c:
      follow: all
    d.e -> f:
      on_missing: drop
"""
    with refine.reading() as state:
        rendered = render.render(state)
        text = rendered[SpecName("shop-qa")].text(hand)
        files = {
            "shop-all.yml": rendered[SpecName("shop-all")].text("name: shop-all\nsources: {}\n"),
            "shop-qa.yml": text,
        }
        assert drift(state, files) == []
        assert yaml.safe_load(text)["subset"]["edges"] == {
            "a.b -> c": {"follow": "all"},
            edge: {"on_missing": None},
        }
        edited = text.replace("on_missing: null", "on_missing: drop")
        assert edited != text
        found = drift(state, {**files, "shop-qa.yml": edited})
    [proposal] = [each for each in found if isinstance(each, DecisionProposed)]
    assert isinstance(proposal.choice, SizesChoice)
    assert proposal.choice.on_missing == {edge: OnMissing.DROP}


def test_new_facts_and_choices_read_back_from_the_log(tmp_path: Path) -> None:
    started = Refine.start(tmp_path / "state", NEW)
    try:
        shop(started)
        rank(started)
        started.choose(
            ANA,
            Choose(
                subject=key("customers"),
                choice=TimeChoice(column=ColumnName("signed_up")),
                reasoning="created_at is when the row was imported",
                if_version=started.version(key("customers")),
            ),
        )
        seq = started.state.seq
    finally:
        started.stop()
    with Survey.open(tmp_path / "state" / EVENTS) as survey:
        assert survey.state.seq == seq
        assert seeding.held(survey.state)
        assert seeding.time_column(survey.state, key("customers")) == "signed_up"


# While profiling


STAMP = ColumnKind.TIMESTAMP


def sales() -> Catalog:
    """Customers and orders, vendors and payments, teams and their log, and countries."""
    return catalog(
        table("countries", ["id"], namespace="crm"),
        table(
            "customers",
            ["id", "country_id", "created_at"],
            kinds={"created_at": STAMP},
            references=[("c_country", ("country_id",), "countries", ("id",))],
            namespace="crm",
        ),
        table(
            "orders",
            ["id", "customer_id", "ordered_at"],
            kinds={"ordered_at": STAMP},
            references=[("o_customer", ("customer_id",), "customers", ("id",))],
            namespace="crm",
        ),
        table(
            "vendors",
            ["id", "country_id"],
            references=[("v_country", ("country_id",), "countries", ("id",))],
            namespace="crm",
        ),
        table(
            "payments",
            ["id", "vendor_id", "paid_at"],
            kinds={"paid_at": STAMP},
            references=[("p_vendor", ("vendor_id",), "vendors", ("id",))],
            namespace="crm",
        ),
        table("tags", ["id"], namespace="crm"),
        table(
            "taggings",
            ["id", "tag_id"],
            references=[("t_tag", ("tag_id",), "tags", ("id",))],
            namespace="crm",
        ),
        table(
            "audits",
            ["id", "vendor_id"],
            references=[("a_vendor", ("vendor_id", "id"), "vendors", ("id", "x"))],
            namespace="crm",
        ),
        table("teams", ["id"], namespace="crm"),
        table(
            "team_log",
            ["id", "team_id", "logged_at"],
            kinds={"logged_at": STAMP},
            references=[("l_team", ("team_id",), "teams", ("id",))],
            namespace="crm",
        ),
    )


def sales_script(parents: int | None) -> Script:
    rows = {
        "countries": 5,
        "customers": 100,
        "orders": 400,
        "vendors": 50,
        "payments": 300,
        "teams": 10,
        "team_log": 1000,
        "audits": 2,
        "tags": 1,
        "taggings": 1,
    }
    indexed = {"customers": ("created_at",), "orders": ("ordered_at",)}
    return Script(
        stats=tuple(
            TableStats(
                table=crm(table_name),
                rows=count,
                bytes=count * 10,
                written=NOW - dt.timedelta(days=900) if table_name == "countries" else None,
                indexed=tuple(ColumnName(c) for c in indexed.get(table_name, ())),
            )
            for table_name, count in rows.items()
        ),
        samples={
            crm("payments"): [("1", "1", ago(3)), ("2", "2", ago(40))],
            crm("customers"): [("1", "1", ago(1))],
            crm("orders"): [("1", "1", ago(1))],
        },
        counts={crm("customers"): 30, crm("orders"): 120},
        newest={crm("customers"): NOW, crm("orders"): NOW},
        parents={crm("orders"): parents},
    )


def profiled(parents: int | None, tmp_path: Path) -> profiling.Bundle:
    engine = ProfilingEngine(
        catalog=sales(), source=FakeSource(rows={}), script=sales_script(parents)
    )
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    spec = parse_spec("name: crm\nsources:\n  app:\n    engine: fake\n")
    options = profiling.Options(work=tmp_path / "work", windows=(7, 30), models=())
    return profiling.profile(spec, registry, options).bundle


def test_profiling_counts_the_parents_of_each_candidates_indexed_children(
    tmp_path: Path,
) -> None:
    bundle = profiled(25, tmp_path)
    # Only orders' time column leads an index: payments' and team_log's don't.
    assert [
        (c.parent, c.child, c.reference, c.column, c.days, c.parents) for c in bundle.parents
    ] == [
        ("crm.customers", "crm.orders", "customer_id", "ordered_at", days, 25) for days in (7, 30)
    ]
    assert bundle.skipped == ()


def test_a_parent_count_that_fails_is_skipped(tmp_path: Path) -> None:
    bundle = profiled(None, tmp_path)
    assert bundle.parents == ()
    skipped = (
        "counting crm.orders's crm.customers rows by window skipped: counting parents ran past"
        " the limit"
    )
    assert bundle.skipped == (skipped,)


# Surveys written before core tables


OLD = Path(__file__).parent / "fixtures" / "survey-0.2.0"


def test_a_survey_from_before_core_tables_loads_and_renders_the_same(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    shutil.copyfile(OLD / EVENTS, state / EVENTS)
    files = {path.name: path.read_text(encoding="utf-8") for path in OLD.glob("crm-*.yml")}
    with Survey.open(state / EVENTS) as survey:
        rendered = render.render(survey.state)
        assert seeding.as_json(survey.state) == {"ranking": [], "ways": []}
    assert {render.spec_file(name) for name in rendered} == set(files)
    for name, spec in rendered.items():
        text = files[render.spec_file(name)]
        if spec.open:
            # Size qa is still open; its file takes the decisions the survey accepted.
            assert name == "crm-qa"
            document = yaml.safe_load(spec.text(text))
            assert document["anonymize"]["crm.contacts"]["phone"] == {"faker": "phone_number"}
        else:
            assert spec.text(text) == text
    # A refine session on it ranks nothing until a survey has ranked.
    started = Refine.start(state, Options(owner="ana@example.com"))
    try:
        before = started.state.seq
        shop_key = TableKey(("crm", "contacts"))
        started.choose(
            ANA,
            Choose(
                subject=shop_key,
                choice=TimeChoice(column=ColumnName("created_at")),
                reasoning="created_at is when a contact signed up",
                if_version=started.version(shop_key),
            ),
        )
        assert started.state.seq == before + 2
    finally:
        started.stop()
