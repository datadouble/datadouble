# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A judge pass's references, ties and sizes, on an invented shop that declares no foreign keys."""

import datetime as dt
import json
import threading
import time
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import JsonValue
from test_judge import FakeJudge

from datadouble.catalog import Catalog, CatalogLock, ColumnKind, Table
from datadouble.classify import Brief, ClassifyError, Judgement, ModelEntry, Row
from datadouble.engine import (
    EngineError,
    Profile,
    Sample,
    SampleMethod,
    SampleRow,
    SourceSession,
    TableStats,
    Typed,
)
from datadouble.names import ColumnName, SpecName, TableName
from datadouble.planner import Capabilities, PlanOptions, plan
from datadouble.registry import Registry
from datadouble.spec import ImageFormat, OnMissing, load_spec
from datadouble.subset import EdgeMode
from datadouble.survey import (
    connecting,
    effects,
    first,
    judging,
    linking,
    profiling,
    render,
    seeding,
    sizing,
)
from datadouble.survey import source as sourcing
from datadouble.survey.estimating import estimate
from datadouble.survey.keys import ColumnKey, SizeKey, TableKey, parse_key
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    DecisionAccepted,
    DecisionProposed,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    FactObserved,
    InquiryKind,
    InquiryOutcome,
    ReferenceFact,
    RelationsChoice,
    SizesChoice,
    Tie,
    TieFact,
)
from datadouble.survey.session import (
    SURVEY_ACTOR,
    Caller,
    Choose,
    ClosedError,
    Decide,
    EstimateSize,
    Inquire,
    Note,
    Options,
    Propose,
    Refine,
    StaleVersionError,
)
from datadouble.survey.state import DecisionRecord, RefusedError, State
from fake_engine import FakeEngine, FakeSession
from fakes import FakeSource, catalog, one, table

TEXT = ColumnKind.TEXT
STAMP = ColumnKind.TIMESTAMP
NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)
OWNER = Caller(Actor(id="ana", kind=ActorKind.HUMAN))
AGENT = Caller(Actor(id="helper", kind=ActorKind.AGENT, sponsor="ana", model="m"))

QA = """\
name: shop-all
sources:
  app:
    engine: fake
exclude:
  tables:
    - shop.old_users
subset:
  seeds:
    "*": "TRUE"
"""

ENTRY = ModelEntry(name="llm", kind="judge", model="example/llm", concurrency=3)


def named(text: str) -> TableName:
    return TableName.of("shop", text)


def key(text: str) -> TableKey:
    return TableKey(("shop", text))


def col(text: str) -> ColumnKey:
    found = parse_key(f"shop.{text}", 2)
    assert isinstance(found, ColumnKey)
    return found


def shop() -> Catalog:
    """A shop whose schema declares nothing, as many application schemas do."""
    stamped = {"created_at": STAMP}
    return catalog(
        table(
            "users",
            ["id", "nickname", "created_at"],
            kinds={**stamped, "nickname": TEXT},
            namespace="shop",
        ),
        table("old_users", ["id"], namespace="shop"),
        table("categories", ["id", "title"], kinds={"title": TEXT}, namespace="shop"),
        table(
            "products",
            ["id", "category_id", "created_by_id", "batch_id"],
            nullable=["created_by_id", "batch_id"],
            namespace="shop",
        ),
        table(
            "orders",
            ["id", "user_id", "approver_id", "created_at"],
            nullable=["approver_id"],
            kinds=stamped,
            namespace="shop",
        ),
        table("order_items", ["id", "order_id", "product_id"], namespace="shop"),
        table(
            "messages",
            ["id", "sender_id", "recipient_id", "created_at"],
            nullable=["recipient_id"],
            kinds=stamped,
            namespace="shop",
        ),
        table(
            "comments",
            ["id", "subject_type", "subject_id"],
            kinds={"subject_type": TEXT},
            namespace="shop",
        ),
        table("order_audit_log", ["id", "order_id"], namespace="shop"),
    )


type Values = dict[str, list[dict[str, str | None]]]


def ago(days: int) -> str:
    return (NOW - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S+00")


def rows() -> Values:
    """Rows whose keys start at 1 in every table, so any small number matches many tables."""

    def some(count: int, **columns: int) -> list[dict[str, str | None]]:
        """``count`` rows, each column cycling through that many keys."""
        return [
            {"id": str(n + 1), **{name: str(n % keys + 1) for name, keys in columns.items()}}
            for n in range(count)
        ]

    found: Values = {
        "users": some(40),
        "old_users": some(40),
        "categories": some(4),
        "products": some(30, category_id=4, created_by_id=2, batch_id=3),
        "orders": some(120, user_id=40, approver_id=2),
        "order_items": some(300, order_id=120, product_id=30),
        "messages": some(80, sender_id=40, recipient_id=39),
        "comments": some(60, subject_id=25),
        "order_audit_log": some(500, order_id=120),
    }
    for number, row in enumerate(found["comments"]):
        row["subject_type"] = ("Order", "Shop::Product", "Newsletter")[number % 3]
    for name in ("users", "orders", "messages"):
        for number, row in enumerate(found[name]):
            row["created_at"] = ago(number)
            row["nickname"] = f"nick-{number}"
    return found


@dataclass
class RowsProfile:
    """A profile that answers from rows, as an engine does, and fails where it is told to."""

    rows: Values
    indexed: bool = True
    broken: set[str] = field(default_factory=set[str])
    """What fails: ``stats``, ``types``, ``newest``, or a child column's match."""
    asked: list[str] = field(default_factory=list[str])

    def _fail(self, what: str) -> None:
        if what in self.broken:
            message = f"{what} went wrong"
            raise EngineError(message)

    def stats(self) -> tuple[TableStats, ...]:
        self._fail("stats")
        return tuple(
            TableStats(
                table=named(name),
                rows=len(found),
                bytes=len(found) * 100,
                written=None,
                indexed=(ColumnName("created_at"),) if self.indexed else (),
            )
            for name, found in self.rows.items()
        )

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        if columns == ("subject_type",):
            self._fail("types")
        if columns == ("created_at",):
            self._fail("created_at")
        found: list[SampleRow] = [
            tuple(row.get(column) for column in columns) for row in self.rows[table.name][:rows]
        ]
        return Sample(found, SampleMethod.WHOLE)

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        return []

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        self.asked.append(f"count {table}")
        return tuple(len(self._since(table, column, cutoff)) for cutoff in cutoffs)

    def _since(
        self, table: TableName, column: ColumnName, cutoff: dt.datetime
    ) -> list[dict[str, str | None]]:
        since = cutoff.strftime("%Y-%m-%d %H:%M:%S+00")
        return [row for row in self.rows[table.name] if (row[column] or "") >= since]

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        self.asked.append(f"parents {table}.{reference}")
        return tuple(
            len({row[reference] for row in self._since(table, column, cutoff)})
            for cutoff in cutoffs
        )

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        self._fail("newest")
        return NOW

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        given = self.rows[child.name]
        name = column
        if isinstance(column, Typed):
            name = column.column
            given = [row for row in given if row[column.type] == column.value]
        self._fail(f"{child.name}.{name}")
        values = {row[str(name)] for row in given[:rows]} - {None}
        keys = {row[key] for row in self.rows[parent.name]}
        return len(values), len(values & keys)

    def since(self, column: ColumnName, days: int) -> str:
        return f"{column} >= '{ago(days)}'"

    def equals(self, typed: Typed) -> str:
        return f"{typed.type} = '{typed.value}'"


@dataclass
class RowsSession(FakeSession):
    reading: RowsProfile | None = None

    @contextmanager
    def profile(self, timeout: int) -> Generator[Profile]:
        assert self.reading is not None
        yield self.reading


@dataclass
class RowsEngine(FakeEngine):
    reading: RowsProfile = field(default_factory=lambda: RowsProfile(rows()))

    @contextmanager
    def connect(self, connection: Mapping[str, JsonValue]) -> Generator[SourceSession]:
        yield RowsSession(self, None, self.reading)


PART, RECORD, MENTION, NONE = Tie.PART, Tie.RECORD, Tie.MENTION, Tie.NONE
TRUTH: dict[tuple[str, str], tuple[str, Tie]] = {
    ("products", "category_id"): ("categories", MENTION),
    ("products", "created_by_id"): ("users", MENTION),
    ("orders", "user_id"): ("users", PART),
    ("orders", "approver_id"): ("users", MENTION),
    ("order_items", "order_id"): ("orders", PART),
    ("order_items", "product_id"): ("products", MENTION),
    ("messages", "sender_id"): ("users", PART),
    ("messages", "recipient_id"): ("users", MENTION),
    ("comments", "subject_id"): ("orders", PART),
    ("order_audit_log", "order_id"): ("orders", RECORD),
}
"""What each column refers to, and what its rows are to the parent."""


@dataclass
class KnowingJudge(FakeJudge):
    """A judge that weighs references by :data:`TRUTH`, as one that knows such a shop would."""

    questions: list[dict[str, JsonValue]] = field(default_factory=list[dict[str, JsonValue]])
    down: frozenset[str] = frozenset()
    """Tables it fails on."""
    nonsense: bool = False

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        assert prompt == linking.PROMPT
        assert schema == linking.SCHEMA
        asked = json.loads(question)
        if asked["table"] in self.down:
            message = "the model server failed"
            raise ClassifyError(message)
        self.questions.append(asked)
        if self.nonsense:
            return "no idea"
        table = str(asked["table"]).removeprefix("shop.")
        references = [
            {
                "column": each["column"],
                "parent": each["parent"],
                "tie": self._tie(table, each["column"], each["parent"]),
                "reason": f"What a row of {table} is.",
            }
            for each in asked["references"]
        ]
        guesses = [
            {"column": column, "parent": f"shop.{parent}", "tie": tie, "reason": "By its name."}
            for column in asked.get("unmatched", [])
            for parent, tie in [TRUTH.get((table, column), ("", ""))]
            if parent
        ]
        return {"references": references, "guesses": guesses}

    @staticmethod
    def _tie(table: str, column: str, parent: str) -> str:
        known, tie = TRUTH[table, column]
        if table == "comments":
            return PART
        return tie if parent == f"shop.{known}" else NONE


@dataclass
class Shop:
    """A refine session started from the shop's one spec, and its judge pass."""

    refine: Refine
    registry: Registry
    engine: RowsEngine
    specs: Path
    notes: list[str]
    judge: FakeJudge | None = None
    judge_pass: judging.JudgePass | None = None

    def run(self, judge: FakeJudge | None, entry: ModelEntry = ENTRY) -> dict[str, JsonValue]:
        spec = load_spec(self.specs / "shop-all.yml")
        source = sourcing.SpecSource(spec, self.registry, 9, judge, "example/llm")
        options = profiling.Options(work=self.refine.directory, windows=(), models=())
        found = judging.JudgePass(
            self.refine, source, entry=entry, options=options, log=self.notes.append
        )
        found.backoff = (0.01,)
        found.quiet = judging.Quiet(0)
        self.judge, self.judge_pass = judge, found
        return self.look()

    def look(self) -> dict[str, JsonValue]:
        """Run the pass, or let a finished one look again, and wait for it.

        A decision wakes the pass by itself, and that run is waited for first.
        """
        assert self.judge_pass is not None
        self.rest()
        self.judge_pass.start().join(timeout=60)
        report = self.judge_pass.report()
        assert isinstance(report, dict)
        return report

    def rest(self) -> None:
        """Wait for the runs that decisions woke."""
        for each in threading.enumerate():
            if each.name == "judge-pass":
                each.join(timeout=60)

    @property
    def state(self) -> State:
        """The survey's state, once the pass no longer writes to it."""
        self.rest()
        return self.refine.state

    def proposed(self, channel: Channel) -> dict[str, DecisionRecord]:
        with self.refine.reading() as state:
            return {
                str(record.subject): record
                for record in state.decisions.values()
                if record.channel is channel
                and record.status is DecisionStatus.PROPOSED
                and record.proposed_by == SURVEY_ACTOR
            }

    def references(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for subject, record in self.proposed(Channel.RELATIONS).items():
            assert isinstance(record.choice, RelationsChoice)
            found[subject.removeprefix("shop.")] = [
                str(parent.table).removeprefix("shop.") for parent, _ in record.choice.references
            ]
        return found

    def accept(self, record: DecisionRecord) -> None:
        version = self.refine.version(record.subject)
        self.refine.accept(OWNER, record.id, Decide(if_version=version))

    def ties(self) -> dict[tuple[str, str], TieFact]:
        with self.refine.reading() as state:
            return {
                (str(each.subject), str(each.fact.parent)): each.fact
                for each in state.facts.values()
                if isinstance(each.fact, TieFact) and each.contradicted is None
            }


def start(tmp_path: Path, live: Catalog, engine: RowsEngine | None = None) -> Shop:
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    engine = engine or RowsEngine(
        catalog=live, source=FakeSource(rows={}), capabilities_=capabilities
    )
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    specs = tmp_path / "specs"
    specs.mkdir(exist_ok=True)
    (specs / "shop-all.yml").write_text(QA, encoding="utf-8")
    spec = load_spec(specs / "shop-all.yml")
    options = Options(
        owner="ana",
        pipeline=SpecName("shop"),
        table_parts=2,
        specs=specs,
        catalog=lambda: sourcing.read_catalog(spec, registry),
    )
    notes: list[str] = []
    refine = Refine.start(tmp_path / "state", options, None, notes.append)
    return Shop(refine, registry, engine, specs, notes)


@pytest.fixture
def found(tmp_path: Path) -> Iterator[Shop]:
    started = start(tmp_path, shop())
    try:
        yield started
    finally:
        started.refine.stop()


def test_the_pass_recovers_the_references_nobody_declared(found: Shop) -> None:
    judge = KnowingJudge()
    report = found.run(judge)
    assert report["state"] == "done"
    assert report["references"] == report["references_found"] == 6
    expected = {f"{table}.{column}": [parent] for (table, column), (parent, _) in TRUTH.items()}
    expected["comments.subject_id"] = ["orders", "products"]
    # Every one is found, with its parent, and nothing else: not batch_id, whose values
    # match every table, nor the excluded old_users.
    assert found.references() == expected
    comments = found.proposed(Channel.RELATIONS)["shop.comments.subject_id"]
    assert isinstance(comments.choice, RelationsChoice)
    assert [when for _, when in comments.choice.references] == [
        "subject_type = 'Order'",
        "subject_type = 'Shop::Product'",
    ]
    assert comments.reasoning is not None
    assert "1 type the session can't match to a table" in comments.reasoning
    assert "Newsletter" not in (found.refine.directory / "events.jsonl").read_text("utf-8")
    ties = found.ties()
    order = ties["shop.orders.user_id", "shop.users.id"]
    assert (order.tie, order.model) == (PART, "example/llm")
    assert order.reason == "What a row of orders is."
    kinds = {record.kind for record in found.state.inquiries.values()}
    assert InquiryKind.CONNECTIONS in kinds


def test_the_judge_sees_names_types_and_counts_never_a_value(found: Shop) -> None:
    judge = KnowingJudge()
    found.run(judge)
    asked = next(each for each in judge.questions if each["table"] == "shop.messages")
    assert asked["unmatched"] == ["sender_id", "recipient_id"]
    listed = asked["tables"]
    assert isinstance(listed, list)
    assert "shop.users" in listed
    assert "shop.old_users" not in listed
    everything = json.dumps(judge.questions)
    assert "nick-" not in everything
    assert "Newsletter" not in everything


def test_accepted_references_rank_the_core_table_and_propose_sizes_that_plan(found: Shop) -> None:
    found.run(KnowingJudge())
    # Nothing is declared, and a proposal alone ranks nothing.
    assert found.proposed(Channel.SIZES) == {}
    for record in found.proposed(Channel.RELATIONS).values():
        found.accept(record)
    found.look()
    sizes = found.proposed(Channel.SIZES)
    assert set(sizes) == {"size/users-30d", "size/users-by-orders-30d"}
    record = sizes["size/users-30d"]
    choice = record.choice
    assert isinstance(choice, SizesChoice)
    # Down to what is part of a user, not to the audit log or what merely names them.
    assert choice.follow == (
        "shop.orders -> shop.comments.subject_id",
        "shop.orders -> shop.order_items.order_id",
        "shop.users -> shop.messages.sender_id",
        "shop.users -> shop.orders.user_id",
    )
    assert choice.seeds["shop.order_audit_log"] == seeding.NO_ROWS
    assert "shop.products" not in choice.seeds
    # A mention is cleared where the copy lacks the person, so it brings nobody back.
    assert choice.on_missing == dict.fromkeys(
        (
            "shop.messages.recipient_id -> shop.users",
            "shop.orders.approver_id -> shop.users",
            "shop.products.created_by_id -> shop.users",
        ),
        OnMissing.NULL,
    )
    assert record.reasoning is not None
    assert "it clears 3 references that only mention a row it doesn't copy" in record.reasoning
    found.accept(record)
    files = {"shop-all.yml": (found.specs / "shop-all.yml").read_text(encoding="utf-8")}
    for name, text in found.refine.render(files).items():
        (found.specs / name).write_text(text, encoding="utf-8")
    spec = load_spec(found.specs / "shop-users-30d.yml")
    live = found.engine.catalog
    capabilities = Capabilities(formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True)
    planned = plan(spec, one(live), CatalogLock.of(live), capabilities, PlanOptions(now=NOW))
    down = {edge.name for edge in planned.edges if edge.down}
    assert len(down) == 4


def test_a_changed_ranking_replaces_the_sizes_nobody_decided(found: Shop) -> None:
    found.run(KnowingJudge())
    references = found.proposed(Channel.RELATIONS)
    found.accept(references["shop.orders.user_id"])
    found.look()
    first = found.proposed(Channel.SIZES)["size/users-30d"]
    assert isinstance(first.choice, SizesChoice)
    assert first.choice.follow == ("shop.users -> shop.orders.user_id",)
    turned_down = found.proposed(Channel.SIZES)["size/users-by-orders-30d"]
    version = found.refine.version(turned_down.subject)
    found.refine.reject(OWNER, turned_down.id, Note(reasoning="too odd", if_version=version))
    found.accept(references["shop.order_items.order_id"])
    found.look()
    again = found.state.decisions[first.id]
    assert again.status is DecisionStatus.REJECTED
    assert again.decided_by == SURVEY_ACTOR
    # The one the owner turned down stays turned down.
    assert set(found.proposed(Channel.SIZES)) == {"size/users-30d"}
    seq = found.state.seq
    found.look()
    assert found.state.seq == seq


def test_a_restarted_session_repeats_nothing(tmp_path: Path) -> None:
    first = start(tmp_path, shop())
    first.run(KnowingJudge())
    first.accept(first.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    first.look()
    first.refine.stop()
    again = start(tmp_path, shop())
    try:
        seq = again.state.seq
        judge = KnowingJudge()
        report = again.run(judge)
        assert (report["state"], report["references"]) == ("done", 0)
        assert judge.questions == []
        assert again.state.seq == seq
    finally:
        again.refine.stop()


def test_without_a_judge_names_settle_what_they_can(found: Shop) -> None:
    found.run(None)
    assert found.references() == {
        "comments.subject_id": ["orders", "products"],
        "order_audit_log.order_id": ["orders"],
        "order_items.order_id": ["orders"],
        "order_items.product_id": ["products"],
        "orders.user_id": ["users"],
        "products.category_id": ["categories"],
    }
    ties = found.ties()
    assert ties == {
        ("shop.order_audit_log.order_id", "shop.orders.id"): TieFact(
            parent=col("orders.id"), tie=RECORD
        )
    }


def test_an_answer_that_cant_be_read_leaves_the_names(found: Shop) -> None:
    found.run(KnowingJudge(nonsense=True))
    assert "orders.user_id" in found.references()
    assert "messages.sender_id" not in found.references()


def test_what_an_agent_found_in_the_code_stands_and_the_judge_reads_it(found: Shop) -> None:
    subject = col("orders.user_id")
    said = "orders.rb:4 says belongs_to :buyer, class_name: 'User'"
    found.refine.propose(
        AGENT,
        Propose(
            subject=subject,
            choice=RelationsChoice(parent=col("users.id"), when="id > 0"),
            reasoning=said,
            if_version=found.refine.version(subject),
        ),
    )
    judge = KnowingJudge()
    found.run(judge)
    assert "orders.user_id" not in found.references()
    asked = next(each for each in judge.questions if each["table"] == "shop.orders")
    assert asked["said"] == [f"user_id -> shop.users.id: {said}"]


def test_a_table_the_judge_fails_on_fails_alone(found: Shop) -> None:
    report = found.run(KnowingJudge(down=frozenset({"shop.orders"})))
    assert report["state"] == "done"
    outcomes = {
        str(record.subject): record.outcome
        for record in found.state.inquiries.values()
        if record.kind is InquiryKind.CONNECTIONS
    }
    failed = {table for table, outcome in outcomes.items() if outcome is InquiryOutcome.FAILED}
    assert failed == {"shop.orders"}
    assert "orders.user_id" not in found.references()
    assert "order_items.order_id" in found.references()
    # Its columns were judged, so it doesn't count as a table that failed to be.
    assert (report["failed"], report["references"], report["references_found"]) == (0, 6, 5)


def test_queries_that_fail_leave_out_only_what_they_measure(found: Shop) -> None:
    found.engine.reading.broken = {"types", "newest", "orders.user_id"}
    found.run(None)
    assert "orders.user_id" not in found.references()
    assert "comments.subject_id" not in found.references()
    assert "order_items.order_id" in found.references()
    assert any("checking shop.orders.user_id -> shop.users skipped" in n for n in found.notes)
    assert any("reading the types of shop.comments.subject_type" in n for n in found.notes)
    assert any("the newest shop.orders.created_at skipped" in n for n in found.notes)


def declaring() -> Catalog:
    """The shop with its orders' reference declared, and one of two columns."""
    tables: list[Table] = []
    for each in shop().tables:
        declares: dict[str, list[tuple[str, tuple[str, ...], str, tuple[str, ...]]]] = {
            "orders": [("orders_user", ("user_id",), "users", ("id",))],
            "messages": [("messages_pair", ("sender_id", "recipient_id"), "users", ("id", "id"))],
        }
        keys = declares.get(each.name.name)
        if keys:
            declared = table(each.name.name, ["id"], references=keys, namespace="shop")
            tables.append(each.model_copy(update={"foreign_keys": declared.foreign_keys}))
        else:
            tables.append(each)
    return catalog(*tables)


def test_declared_references_propose_sizes_at_once(tmp_path: Path) -> None:
    started = start(tmp_path, declaring())
    try:
        started.engine.reading.indexed = False
        started.run(None)
        assert set(started.proposed(Channel.SIZES)) == {
            "size/users-30d",
            "size/users-by-orders-30d",
        }
        facts = [
            each.fact
            for each in started.state.facts.values()
            if isinstance(each.fact, ReferenceFact) and each.subject == col("orders.user_id")
        ]
        assert [fact.declared for fact in facts] == [True]
        # Nothing leads an index, so no window is counted: each is estimated from a sample.
        asked = started.engine.reading.asked
        assert not any(each.startswith(("count", "parents")) for each in asked)
    finally:
        started.refine.stop()


def test_windows_count_the_parents_their_rows_refer_to(tmp_path: Path) -> None:
    started = start(tmp_path, declaring())
    try:
        started.run(None)
        assert "parents shop.orders.user_id" in started.engine.reading.asked
    finally:
        started.refine.stop()


def test_a_source_that_goes_away_leaves_the_sizes_for_later(tmp_path: Path) -> None:
    started = start(tmp_path, declaring())
    try:
        started.engine.reading.indexed = False
        started.engine.reading.broken = {"created_at"}
        report = started.run(None)
        assert report["state"] == "done"
        assert started.proposed(Channel.SIZES) == {}
    finally:
        started.refine.stop()


def test_only_the_session_asks_for_connections(found: Shop) -> None:
    asked = Inquire(
        subject=key("orders"), inquiry=InquiryKind.CONNECTIONS, reasoning="look", if_version=0
    )
    with pytest.raises(RefusedError, match="only the session asks connections inquiries"):
        found.refine.inquire(OWNER, asked)


def test_a_table_the_owner_leaves_out_is_not_looked_at(found: Shop) -> None:
    subject = key("comments")
    choice = DispositionChoice(disposition=Disposition.EXCLUDE)
    version = found.refine.version(subject)
    found.refine.choose(OWNER, Choose(subject=subject, choice=choice, if_version=version))
    found.run(KnowingJudge())
    assert not connecting.connected(found.state, subject)
    assert "comments.subject_id" not in found.references()
    assert SizeKey("all") in found.state.subjects


def test_a_survey_with_its_columns_judged_gets_only_its_references(tmp_path: Path) -> None:
    started = start(tmp_path, shop())
    started.refine.stop()
    options = Options(owner="ana", pipeline=SpecName("shop"), table_parts=2, specs=started.specs)
    started.refine = Refine.start(tmp_path / "other", options, None)
    try:
        for name in ("users", "orders"):
            choice = DispositionChoice(disposition=Disposition.KEEP)
            chosen = Choose(subject=key(name), choice=choice, if_version=0)
            started.refine.choose(OWNER, chosen)
        assert not started.state.adopted
        assert judging.wanted(started.state, case_sensitive=True)
        judge = KnowingJudge()
        report = started.run(judge)
        assert (report["tables"], report["references_found"]) == (0, 1)
        assert judge.calls == []
        assert started.references() == {
            "orders.approver_id": ["users"],
            "orders.user_id": ["users"],
        }
    finally:
        started.refine.stop()


def test_the_pass_waits_for_a_quiet_moment_to_rank(found: Shop) -> None:
    found.run(KnowingJudge())
    assert found.judge_pass is not None
    # Longer than two looks at the clock, a second apart.
    found.judge_pass.quiet.seconds = 2.5
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    began = dt.datetime.now(dt.UTC)
    found.look()
    assert dt.datetime.now(dt.UTC) - began >= dt.timedelta(seconds=2)
    assert "size/users-30d" in found.proposed(Channel.SIZES)


def test_a_session_that_stops_first_ranks_nothing(found: Shop) -> None:
    found.run(KnowingJudge())
    assert found.judge_pass is not None
    found.judge_pass.quiet.seconds = 60
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    thread = found.judge_pass.start()
    found.refine.stop()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert found.proposed(Channel.SIZES) == {}


@pytest.mark.parametrize("closing", ["_wait_for_budget", "count", "offer"])
def test_a_session_that_closes_while_it_ranks_ends_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closing: str
) -> None:
    started = start(tmp_path, declaring())

    def closed(*_: object, **__: object) -> None:
        started.refine.stop()
        raise ClosedError

    started.run(None)
    assert started.judge_pass is not None
    owner = judging.JudgePass if closing.startswith("_") else connecting.Connections
    monkeypatch.setattr(owner, closing, closed)
    started.accept(started.proposed(Channel.RELATIONS)["shop.order_items.order_id"])
    report = started.look()
    assert report["state"] in {"done", "stopped"}
    assert not [n for n in started.notes if "the judge pass failed" in n]


@dataclass
class LeavingOut(KnowingJudge):
    """A judge during whose first answer the owner leaves every other table out."""

    shop: Shop | None = None

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        assert self.shop is not None
        refine, first = self.shop.refine, json.loads(question)["table"]
        for name in rows():
            if f"shop.{name}" not in {first, "shop.old_users"} and not self.questions:
                choice = DispositionChoice(disposition=Disposition.EXCLUDE)
                version = refine.version(key(name))
                asked = Choose(subject=key(name), choice=choice, if_version=version)
                refine.choose(OWNER, asked)
        return super().plan(prompt, question, schema)


def test_a_table_left_out_while_the_pass_runs_is_spared(found: Shop) -> None:
    judge = LeavingOut(shop=found)
    single = ModelEntry(name="llm", kind="judge", model="example/llm", concurrency=1)
    report = found.run(judge, single)
    assert len(judge.questions) == 1
    assert (report["references"], report["references_found"]) == (1, 1)


def test_a_guess_must_have_the_same_kind_of_key(found: Shop) -> None:
    found.run(None)
    assert found.judge_pass is not None
    connections = found.judge_pass.connections
    assert connections is not None
    messages = next(each for each in shop().tables if each.name == named("messages"))
    measured = connecting.Measured(messages, [], (ColumnName("sender_id"),))
    parents = [linking.Parent(named("users"), ColumnName("nickname"))]
    weighed = linking.Weighed(PART)
    weighing = linking.Weighing(
        {}, tuple((ColumnName("sender_id"), each, weighed) for each in parents)
    )
    assert dict(connections.guessed(found.engine.reading, measured, weighing).ties) == {}
    assert measured.links == []


def test_a_parent_the_survey_cant_name_is_left_out(found: Shop) -> None:
    found.run(None)
    assert found.judge_pass is not None
    connections = found.judge_pass.connections
    assert connections is not None
    connections.keys = {name: k for name, k in connections.keys.items() if name.name != "users"}
    orders = next(each for each in shop().tables if each.name == named("orders"))
    link = linking.Link(
        ColumnName("user_id"), linking.Parent(named("users"), ColumnName("id")), 5, 5
    )
    asked = max(found.state.inquiries)
    recorder = connections.record(
        asked, "ana", connecting.Measured(orders, [link], ()), linking.Weighing({})
    )
    assert recorder.written == []


def test_a_table_with_no_time_column_has_no_windows_to_count(found: Shop) -> None:
    found.run(None)
    assert found.judge_pass is not None
    connections = found.judge_pass.connections
    assert connections is not None
    options = profiling.Options(work=found.refine.directory, windows=(), models=())
    spec = load_spec(found.specs / "shop-all.yml")
    profiler = profiling.TableProfiler(spec, one(shop()), options, json_text=True, model=None)
    items = next(each for each in shop().tables if each.name == named("order_items"))
    counted = connections.count(profiler, found.engine.reading, items, None)
    assert counted == first.Counted((), (), ())


def shown(found: Shop, **asked: object) -> dict[str, dict[str, JsonValue]]:
    """What the session says of each reference a size decides about, by its child column."""
    request = EstimateSize.model_validate({"references": True, **asked})
    listed = found.refine.estimate_size(request)["references"]
    assert isinstance(listed, list)
    entries = [each for each in listed if isinstance(each, dict)]
    return {str(each["child"]).removeprefix("shop."): each for each in entries}


def test_each_reference_says_what_its_setting_does_to_the_size(found: Shop) -> None:
    found.run(KnowingJudge())
    for record in found.proposed(Channel.RELATIONS).values():
        found.accept(record)
    found.look()
    record = found.proposed(Channel.SIZES)["size/users-30d"]
    choice = record.choice
    assert isinstance(choice, SizesChoice)
    entries = shown(found, size="users-30d")
    orders = entries["orders.user_id"]
    assert (orders["setting"], orders["tie"]) == ("follow", "part")
    assert orders["reason"] == "What a row of orders is."
    assert orders["follow"] in (choice.follow or ())
    asked = EstimateSize(choice=choice)
    whole = found.refine.estimate_size(asked)
    without = choice.model_copy(
        update={"follow": tuple(each for each in choice.follow or () if each != orders["follow"])}
    )
    less = found.refine.estimate_size(EstimateSize(choice=without))
    for number in ("rows", "bytes"):
        now, then, adds = whole[number], less[number], orders[number]
        assert isinstance(now, int)
        assert isinstance(then, int)
        assert adds == now - then
    # The log is left out, and following it is what would cost the most.
    log = entries["order_audit_log.order_id"]
    assert (log["setting"], log["tie"]) == ("left_out", "record")
    assert isinstance(log["rows"], int)
    assert log["rows"] > 0
    # A mention is cleared, so the people it names aren't copied for it.
    approver = entries["orders.approver_id"]
    assert (approver["setting"], approver["tie"]) == ("fallback", "mention")
    assert approver["on_missing"] in (choice.on_missing or {})
    assert isinstance(approver["rows"], int)
    assert approver["rows"] >= 0
    assert record.reasoning is not None
    assert "Copying the rows it clears instead would add about" in record.reasoning


def test_an_estimate_leaves_out_the_references_nobody_asked_for(found: Shop) -> None:
    found.run(None)
    answered = found.refine.estimate_size(EstimateSize(size="all"))
    assert "references" not in answered
    assert shown(found, size="all") == {}


def test_effects_stop_when_they_take_too_long(found: Shop) -> None:
    found.run(None)
    for name in ("orders.user_id", "order_items.order_id"):
        found.accept(found.proposed(Channel.RELATIONS)[f"shop.{name}"])
    state = found.state
    sized = sizing.graph(state, case_sensitive=False)
    choice = SizesChoice(
        seeds={"shop.users": "TRUE"},
        follow=("shop.users -> shop.orders.user_id", "shop.orders -> shop.order_items.order_id"),
    )
    ruled = sizing.rules(state, sized, (None, choice), {}, case_sensitive=False)
    times = iter((0.0, effects.SECONDS / 2, effects.SECONDS))
    base = estimate(sized.graph, ruled.size)
    timed, late = effects.effects(sized, ruled, base, clock=lambda: next(times))
    assert timed.rows is not None
    assert (late.rows, late.bytes) == (None, None)
    [shown_as] = effects.as_json((late,), {}, sized)
    assert isinstance(shown_as, dict)
    assert (shown_as["tie"], shown_as["reason"], shown_as["fact"]) == (None, None, None)


def test_a_sizes_own_fallbacks_take_the_place_of_its_files(found: Shop) -> None:
    found.run(None)
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    state = found.state
    sized = sizing.graph(state, case_sensitive=False)
    edge = "shop.orders.user_id -> shop.users"
    choice = SizesChoice(seeds={"shop.orders": "TRUE"}, on_missing={edge: OnMissing.DROP})
    edges: dict[str, JsonValue] = {
        edge: {"on_missing": "null"},
        "shop.orders.approver_id -> shop.users": {"on_missing": "null"},
    }
    written = {"qa": render.Written(own={"edges": edges}, base={})}
    ruled = sizing.rules(state, sized, ("qa", choice), written, case_sensitive=False)
    assert ruled.problems == ()
    assert [(each.column, mode) for each, mode in ruled.size.modes.items()] == [
        ("user_id", EdgeMode.DROP)
    ]


def test_a_parent_copied_whole_is_no_fallback_to_measure(found: Shop) -> None:
    found.run(None)
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    state = found.state
    sized = sizing.graph(state, case_sensitive=False)
    choice = SizesChoice(seeds={"shop.orders": "TRUE"})
    edges: dict[str, JsonValue] = {"shop.orders.user_id -> shop.users": {"follow": "all"}}
    written = {"qa": render.Written(own={"edges": edges}, base={})}
    ruled = sizing.rules(state, sized, ("qa", choice), written, case_sensitive=False)
    assert list(ruled.size.modes.values()) == [EdgeMode.ALL]
    assert effects.effects(sized, ruled, estimate(sized.graph, ruled.size)) == ()
    # Names alone found this reference, and don't say what an order is to a user.
    assert effects.said(state, sized) == {}


# What a review found


def typed(found: Shop, *types: str, subjects: int = 25) -> None:
    """Give the comments these types in turn, and keys of ``subjects`` rows."""
    for number, row in enumerate(found.engine.reading.rows["comments"]):
        row["subject_type"] = types[number % len(types)]
        row["subject_id"] = str(number % subjects + 1)


def test_a_type_that_holds_more_than_a_name_is_never_written_down(found: Shop) -> None:
    secrets = ("Jane Doe 555-0100/Order", "jane@example.com::Product", "https://example.com/users")
    typed(found, *secrets, "Order")
    found.engine.reading.rows["comments"][0]["subject_type"] = "JaneDoe.Order"
    found.run(KnowingJudge())
    assert found.references()["comments.subject_id"] == ["orders"]
    log = (found.refine.directory / "events.jsonl").read_text(encoding="utf-8")
    assert "Doe" not in log
    assert "example.com" not in log
    record = found.proposed(Channel.RELATIONS)["shop.comments.subject_id"]
    assert record.reasoning is not None
    assert "4 types the session can't match to a table" in record.reasoning


def test_two_types_that_name_one_table_are_one_reference(found: Shop) -> None:
    typed(found, "Order", "Shop::Order", "Shop::Product")
    found.run(KnowingJudge())
    choice = found.proposed(Channel.RELATIONS)["shop.comments.subject_id"].choice
    assert isinstance(choice, RelationsChoice)
    assert [when for _, when in choice.references] == [
        "subject_type = 'Order' OR subject_type = 'Shop::Order'",
        "subject_type = 'Shop::Product'",
    ]


def test_an_ordinary_type_does_not_hide_the_key_beside_it(tmp_path: Path) -> None:
    live = catalog(
        table("orders", ["id"], namespace="shop"),
        table(
            "comments",
            ["id", "order_type", "order_id"],
            kinds={"order_type": TEXT},
            namespace="shop",
        ),
    )
    values = {name: rows()[name] for name in ("orders", "comments")}
    for row in values["comments"]:
        row |= {"order_type": "rush", "order_id": row["subject_id"]}
    started = start(tmp_path, live, engine_of(live, values))
    try:
        started.run(None)
        assert started.references() == {"comments.order_id": ["orders"]}
    finally:
        started.refine.stop()


def engine_of(live: Catalog, values: Values) -> RowsEngine:
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    return RowsEngine(
        catalog=live,
        source=FakeSource(rows={}),
        capabilities_=capabilities,
        reading=RowsProfile(values),
    )


def test_a_table_can_refer_to_itself(tmp_path: Path) -> None:
    live = catalog(table("categories", ["id", "parent_id"], namespace="shop"))
    values: Values = {
        "categories": [{"id": str(n), "parent_id": str(n // 2 or 1)} for n in range(1, 30)]
    }
    started = start(tmp_path, live, engine_of(live, values))
    try:
        started.run(None)
        assert started.references() == {"categories.parent_id": ["categories"]}
    finally:
        started.refine.stop()


def test_a_reference_accepted_later_is_weighed_before_a_size_follows_it(found: Shop) -> None:
    judge = KnowingJudge()
    found.run(judge)
    asked = len(judge.questions)
    # Its name doesn't say it is a key, so only the agent that read the code knows.
    choice = RelationsChoice(parent=col("users.id"))
    subject = col("order_audit_log.id")
    proposal = Propose(
        subject=subject,
        choice=choice,
        reasoning="Each entry has its user's key.",
        if_version=found.refine.version(subject),
    )
    seq = found.refine.propose(AGENT, proposal).event.seq
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(TRUTH, ("order_audit_log", "id"), ("users", RECORD))
        found.refine.accept(OWNER, seq, Decide(if_version=found.refine.version(subject)))
        found.look()
    again = judge.questions[asked:]
    assert [each["table"] for each in again] == ["shop.order_audit_log"]
    accepted = [each for each in _entries(again[0]) if each.get("accepted")]
    assert [each["column"] for each in accepted] == ["id"]
    assert found.ties()["shop.order_audit_log.id", "shop.users.id"].tie is RECORD
    # Once weighed, it isn't asked about again.
    found.look()
    assert len(judge.questions) == asked + 1


def _entries(question: Mapping[str, JsonValue]) -> list[dict[str, JsonValue]]:
    entries = question["references"]
    assert isinstance(entries, list)
    return [each for each in entries if isinstance(each, dict)]


def test_an_accepted_reference_nobody_weighed_goes_by_its_names(found: Shop) -> None:
    found.run(None)
    record = found.proposed(Channel.RELATIONS)["shop.order_audit_log.order_id"]
    found.accept(record)
    graph = seeding.graph(found.state, case_sensitive=False)
    assert list(graph.links) == []
    assert [(link.child, link.column) for link in graph.attached] == [
        ("shop.order_audit_log", "order_id")
    ]


def test_a_proposal_a_person_turned_down_is_neither_evidence_nor_proposed(found: Shop) -> None:
    subject = col("orders.user_id")
    wrong = RelationsChoice(parent=col("products.id"))
    proposal = Propose(
        subject=subject,
        choice=wrong,
        reasoning="A guess.",
        if_version=found.refine.version(subject),
    )
    seq = found.refine.propose(AGENT, proposal).event.seq
    found.refine.reject(
        OWNER,
        seq,
        Note(reasoning="No, users place orders.", if_version=found.refine.version(subject)),
    )
    judge = KnowingJudge()
    found.run(judge)
    orders = next(each for each in judge.questions if each["table"] == "shop.orders")
    assert "said" not in orders
    # The right one is still proposed.
    assert found.references()["orders.user_id"] == ["users"]


def test_the_right_reference_isnt_proposed_again_once_turned_down(found: Shop) -> None:
    subject = col("orders.user_id")
    proposal = Propose(
        subject=subject,
        choice=RelationsChoice(parent=col("users.id")),
        reasoning="Users place orders.",
        if_version=found.refine.version(subject),
    )
    seq = found.refine.propose(AGENT, proposal).event.seq
    note = Note(reasoning="We leave this one out.", if_version=found.refine.version(subject))
    found.refine.reject(OWNER, seq, note)
    found.run(KnowingJudge())
    assert "orders.user_id" not in found.references()


def test_a_parent_the_source_no_longer_has_isnt_weighed(found: Shop) -> None:
    subject = col("orders.user_id")
    choice = RelationsChoice(parent=col("people.id"))
    version = found.refine.version(subject)
    found.refine.choose(OWNER, Choose(subject=subject, choice=choice, if_version=version))
    judge = KnowingJudge()
    found.run(judge)
    orders = next(each for each in judge.questions if each["table"] == "shop.orders")
    assert not [each for each in _entries(orders) if each.get("accepted")]


def test_a_type_none_of_whose_rows_were_read_is_still_proposed_and_says_so(found: Shop) -> None:
    typed(found, "Order", "Product")
    for row in found.engine.reading.rows["comments"]:
        if row["subject_type"] == "Product":
            row["subject_id"] = None
    found.run(None)
    record = found.proposed(Channel.RELATIONS)["shop.comments.subject_id"]
    assert found.references()["comments.subject_id"] == ["orders", "products"]
    assert record.reasoning is not None
    assert (
        "no row where subject_type = 'Product' was among those read, so the keys of"
        " shop.products.id are unchecked"
    ) in record.reasoning


def test_types_whose_rows_were_never_read_need_the_judges_word(found: Shop) -> None:
    typed(found, "Order", "Product")
    for row in found.engine.reading.rows["comments"]:
        row["subject_id"] = None
    found.run(None)
    assert "comments.subject_id" not in found.references()


def test_the_judges_word_is_enough_for_a_type_whose_rows_were_never_read(found: Shop) -> None:
    typed(found, "Order", "Product")
    for row in found.engine.reading.rows["comments"]:
        row["subject_id"] = None
    found.run(KnowingJudge())
    assert found.references()["comments.subject_id"] == ["orders", "products"]


def test_a_proposal_says_when_rows_have_lost_their_parent(found: Shop) -> None:
    for number in range(5):
        found.engine.reading.rows["orders"][number]["user_id"] = str(900 + number)
    found.run(KnowingJudge())
    record = found.proposed(Channel.RELATIONS)["shop.orders.user_id"]
    assert record.reasoning is not None
    assert "5 values name a row that is gone, and a build fails" in record.reasoning


def test_a_size_the_survey_cant_estimate_is_proposed_without_the_number(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: object, **__: object) -> tuple[int, int]:
        message = "a Jailer model chooses this size's rows"
        raise RefusedError(message)

    monkeypatch.setattr(effects, "saved", refused)
    found.run(KnowingJudge())
    for record in found.proposed(Channel.RELATIONS).values():
        found.accept(record)
    report = found.look()
    assert report["state"] == "done"
    sizes = found.proposed(Channel.SIZES)
    assert "size/users-30d" in sizes
    assert "instead would add" not in (sizes["size/users-30d"].reasoning or "")


def test_a_ranking_waits_for_quiet_but_not_for_ever() -> None:
    quiet = judging.Quiet(20, 300)
    assert quiet.left(5, 100.0) == 0.0
    quiet.rest(5)
    assert quiet.left(6, 100.0) == 20.0
    assert quiet.left(6, 115.0) == 5.0
    # Each decision starts the wait again, up to the longest one.
    assert quiet.left(7, 115.0) == 20.0
    assert quiet.left(8, 395.0) == 5.0
    quiet.rest(8)
    assert quiet.left(8, 500.0) == 0.0


def test_an_event_ends_the_wait_so_a_new_column_is_judged_first(found: Shop) -> None:
    found.run(KnowingJudge())
    assert found.judge_pass is not None
    found.judge_pass.quiet.seconds = 60
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    deadline = time.monotonic() + 30
    while found.judge_pass.quiet.since is None:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    # The pass waits now, so what comes next ends its wait.
    asked = Choose(
        subject=key("old_users"),
        choice=DispositionChoice(disposition=Disposition.KEEP),
        if_version=found.refine.version(key("old_users")),
    )
    found.refine.choose(OWNER, asked)
    while True:
        report = found.judge_pass.report()
        assert isinstance(report, dict)
        if report["judged"] == 9:
            break
        assert time.monotonic() < deadline, report
        time.sleep(0.05)
    # The sizes still wait.
    assert found.proposed(Channel.SIZES) == {}


@dataclass
class Stumbling(KnowingJudge):
    """A judge whose first calls about the comments fail: two for columns, one for references."""

    columns: int = 2
    references: int = 1

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        if brief.table == "shop.comments" and self.columns:
            self.columns -= 1
            message = "the model server failed"
            raise ClassifyError(message)
        return super().judge(brief, rows, more)

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        if json.loads(question)["table"] == "shop.comments" and self.references:
            self.references -= 1
            message = "the model server failed"
            raise ClassifyError(message)
        return super().plan(prompt, question, schema)


def test_failed_calls_for_columns_leave_the_tries_for_references(found: Shop) -> None:
    # Two failed column calls, then one failed reference call, are no three failures.
    judge = Stumbling()
    report = found.run(judge)
    assert (judge.columns, judge.references) == (0, 0)
    assert report["errors"] == []
    assert found.references()["comments.subject_id"] == ["orders", "products"]


def test_an_empty_choice_says_none_and_a_missing_one_leaves_the_file_alone(found: Shop) -> None:
    found.run(None)
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    state = found.state
    sized = sizing.graph(state, case_sensitive=False)
    edges: dict[str, JsonValue] = {"shop.orders.user_id -> shop.users": {"on_missing": "null"}}
    own: dict[str, JsonValue] = {
        "edges": edges,
        "follow": {"down": ["shop.users -> shop.orders.user_id"]},
    }
    written = {"qa": render.Written(own=own, base={})}

    def ruled(choice: SizesChoice) -> tuple[int, int]:
        size = sizing.rules(state, sized, ("qa", choice), written, case_sensitive=False).size
        return len(size.follow), len(size.modes)

    seeds = {"shop.comments": "TRUE"}
    assert ruled(SizesChoice(seeds=seeds)) == (1, 1)
    assert ruled(SizesChoice(seeds=seeds, follow=(), on_missing={})) == (0, 0)


def _looks(found: Shop) -> int:
    return sum(record.kind is InquiryKind.CONNECTIONS for record in found.state.inquiries.values())


def _stale(found: Shop) -> list[str]:
    return [str(each.subject) for each in found.state.decisions.values() if each.stale]


def agreed(found: Shop, child: str, parent: str) -> None:
    """Have an agent that read the code propose a reference, and its owner accept it.

    The pass may be writing about the same column, so each reads again and
    tries once more when it is behind, as a client of the API does.
    """
    subject, choice = col(child), RelationsChoice(parent=col(parent))

    def propose() -> None:
        version = found.refine.version(subject)
        proposal = Propose(
            subject=subject, choice=choice, reasoning="The code says so.", if_version=version
        )
        found.refine.propose(AGENT, proposal)

    def accept() -> None:
        # The session may have proposed the same already, and then the agent only supports it.
        with found.refine.reading() as state:
            (record,) = [
                each
                for each in state.decisions.values()
                if each.subject == subject
                and each.choice == choice
                and each.status is DecisionStatus.PROPOSED
            ]
        found.accept(record)

    caught_up(propose)
    caught_up(accept)


def caught_up(decide: Callable[[], None]) -> None:
    """Run ``decide`` until nothing was written between its reading and its writing."""
    while True:
        try:
            decide()
        except StaleVersionError:
            continue
        return


def test_weighing_a_later_reference_leaves_accepted_ones_alone(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge = KnowingJudge()
    found.run(judge)
    found.accept(found.proposed(Channel.RELATIONS)["shop.orders.user_id"])
    found.look()
    looked, asked = _looks(found), len(judge.questions)
    # The source is live, so counting again would give other numbers.
    for row in found.engine.reading.rows["orders"][:7]:
        row["user_id"] = "900"
    monkeypatch.setitem(TRUTH, ("orders", "id"), ("products", MENTION))
    agreed(found, "orders.id", "products.id")
    found.look()
    assert _looks(found) == looked + 1
    (question,) = judge.questions[asked:]
    assert [each["column"] for each in _entries(question)] == ["id"]
    assert found.ties()["shop.orders.id", "shop.products.id"].tie is MENTION
    assert _stale(found) == []
    assert found.state.open_questions() == []


def test_without_a_judge_an_accepted_reference_is_not_looked_at_again(found: Shop) -> None:
    found.run(None)
    looked = _looks(found)
    for row in found.engine.reading.rows["orders"][:7]:
        row["user_id"] = "900"
    for record in found.proposed(Channel.RELATIONS).values():
        found.accept(record)
    found.look()
    assert _looks(found) == looked
    assert _stale(found) == []


def test_a_reference_the_judge_wont_weigh_is_asked_about_once(found: Shop) -> None:
    judge = KnowingJudge()
    found.run(judge)
    judge.nonsense = True
    asked = len(judge.questions)
    agreed(found, "orders.id", "products.id")
    for _ in range(3):
        found.look()
    assert len(judge.questions) == asked + 1


@dataclass
class BusyJudge(KnowingJudge):
    """A judge that is interrupted once, while it weighs a table."""

    during: str = "shop.products"
    meanwhile: list[Callable[[], None]] = field(default_factory=list[Callable[[], None]])

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        if json.loads(question)["table"] == self.during and self.meanwhile:
            self.meanwhile.pop()()
        return super().plan(prompt, question, schema)


def test_a_reference_accepted_during_the_first_run_is_weighed_before_the_sizes(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing in the table's name or the column's says it is a reference.
    monkeypatch.setitem(TRUTH, ("categories", "title"), ("users", RECORD))
    for row in found.engine.reading.rows["categories"]:
        row["title"] = "1"

    def meanwhile() -> None:
        agreed(found, "orders.user_id", "users.id")
        agreed(found, "categories.title", "users.id")

    judge = BusyJudge(meanwhile=[meanwhile])
    offered: list[Tie | None] = []
    offer = connecting.Connections.offer

    def watched(
        self: connecting.Connections,
        counted: Sequence[first.Counted],
        seeded: Sequence[TableKey],
        tables: Sequence[Table],
        *,
        final: bool = False,
    ) -> int | None:
        tie = found.ties().get(("shop.categories.title", "shop.users.id"))
        offered.append(None if tie is None else tie.tie)
        return offer(self, counted, seeded, tables, final=final)

    monkeypatch.setattr(connecting.Connections, "offer", watched)
    found.run(judge)
    assert offered
    assert set(offered) == {RECORD}


def test_a_ranking_that_changes_while_its_rows_are_counted_is_counted_again(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    found.run(KnowingJudge())
    offer, answers = connecting.Connections.offer, list[int | None]()

    def raced(
        self: connecting.Connections,
        counted: Sequence[first.Counted],
        seeded: Sequence[TableKey],
        tables: Sequence[Table],
        *,
        final: bool = False,
    ) -> int | None:
        if not answers:
            agreed(found, "categories.title", "users.id")
        answers.append(offer(self, counted, seeded, tables, final=final))
        return answers[-1]

    monkeypatch.setattr(connecting.Connections, "offer", raced)
    monkeypatch.setitem(TRUTH, ("categories", "title"), ("users", RECORD))
    # Each acceptance wakes the pass, so this comes after everything it is to meet.
    for record in found.proposed(Channel.RELATIONS).values():
        found.accept(record)
    found.look()
    # The first count is dropped, the new reference is weighed, and then sizes are proposed.
    assert answers[0] is None
    assert any(answers)
    assert found.ties()["shop.categories.title", "shop.users.id"].tie is RECORD


def test_a_table_called_parents_comes_before_the_table_itself(tmp_path: Path) -> None:
    live = catalog(
        table("parents", ["id"], namespace="shop"),
        table("students", ["id", "parent_id"], namespace="shop"),
    )
    values: Values = {
        "parents": [{"id": str(n)} for n in range(1, 30)],
        "students": [{"id": str(n), "parent_id": str(n % 29 + 1)} for n in range(1, 60)],
    }
    started = start(tmp_path, live, engine_of(live, values))
    try:
        started.run(None)
        assert started.references() == {"students.parent_id": ["parents"]}
    finally:
        started.refine.stop()


def test_the_judge_can_doubt_a_reference_the_survey_accepted_by_itself(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A batch is no table of this shop, so whatever its values match is a coincidence.
    monkeypatch.setitem(TRUTH, ("products", "batch_id"), ("batches", PART))
    refine, subject = found.refine, col("products.batch_id")
    fact = ReferenceFact(parent=col("orders.id"), checked=9, matched=9)
    counted = refine.record(
        FactObserved(actor=SURVEY_ACTOR, subject=subject, fact=fact, reasoning="Counted.")
    ).seq
    proposed = refine.record(
        DecisionProposed(
            actor=SURVEY_ACTOR,
            subject=subject,
            choice=RelationsChoice(parent=col("orders.id")),
            rests_on=(counted,),
            reasoning="The values match.",
        )
    ).seq
    refine.record(
        DecisionAccepted(
            actor=SURVEY_ACTOR, subject=subject, decision=proposed, reasoning="It holds."
        )
    )
    judge = KnowingJudge()
    found.run(judge)
    products = next(each for each in judge.questions if each["table"] == "shop.products")
    assert not [each for each in _entries(products) if each.get("accepted")]
    assert found.ties()["shop.products.batch_id", "shop.orders.id"].tie is NONE
    # A person decides. Until then no size follows it down, and the decision isn't stale.
    (question,) = refine.state.open_questions()
    assert question.question.startswith("The survey accepted that shop.products.batch_id refers")
    assert _stale(found) == []
    graph = seeding.graph(refine.state, case_sensitive=False)
    assert ("shop.products", "batch_id") not in [(link.child, link.column) for link in graph.links]


def test_a_column_with_an_open_proposal_gets_no_second_one(found: Shop) -> None:
    found.refine.record(
        DecisionProposed(
            actor=SURVEY_ACTOR,
            subject=col("comments.subject_id"),
            choice=RelationsChoice(parent=col("orders.id")),
            rests_on=(),
            reasoning="An earlier look.",
        )
    )
    found.run(KnowingJudge())
    assert found.references()["comments.subject_id"] == ["orders"]
    assert (
        sum(
            each.subject == col("comments.subject_id") and each.channel is Channel.RELATIONS
            for each in found.state.decisions.values()
        )
        == 1
    )


def test_a_reference_accepted_before_the_first_look_is_measured_and_weighed_once(
    found: Shop,
) -> None:
    agreed(found, "orders.user_id", "users.id")
    judge = KnowingJudge()
    found.run(judge)
    (orders,) = [each for each in judge.questions if each["table"] == "shop.orders"]
    (entry,) = [each for each in _entries(orders) if each["column"] == "user_id"]
    assert (entry["accepted"], entry["values_checked"], entry["values_matched"]) == (True, 40, 40)
    assert found.ties()["shop.orders.user_id", "shop.users.id"].tie is PART
    assert "orders.user_id" not in found.references()


def test_reading_the_tables_stops_with_the_session(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    outlined: list[TableName] = []

    def stopping(_self: object, _reading: object, live: Table, _stats: object) -> None:
        outlined.append(live.name)
        found.refine.stop()

    monkeypatch.setattr(connecting.Connections, "outline", stopping)
    assert found.run(None)["state"] == "stopped"
    assert len(outlined) == 1


def survey_accepts(found: Shop, child: str, parent: str) -> None:
    """Accept a reference as ``datadouble survey`` does, by its values alone."""
    refine, subject = found.refine, col(child)
    choice = RelationsChoice(parent=col(parent))
    proposed = refine.record(
        DecisionProposed(
            actor=SURVEY_ACTOR,
            subject=subject,
            choice=choice,
            rests_on=(),
            reasoning="The values match.",
        )
    ).seq
    refine.record(
        DecisionAccepted(
            actor=SURVEY_ACTOR, subject=subject, decision=proposed, reasoning="It holds."
        )
    )


def followed(found: Shop) -> list[tuple[str, str]]:
    graph = seeding.graph(found.state, case_sensitive=False)
    return [(link.child, link.column) for link in graph.links]


def test_a_person_outranks_the_judge_who_called_a_reference_a_coincidence(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TRUTH, ("products", "batch_id"), ("batches", PART))
    survey_accepts(found, "products.batch_id", "orders.id")
    judge = KnowingJudge()
    found.run(judge)
    assert ("shop.products", "batch_id") not in followed(found)
    subject = col("products.batch_id")
    decision = found.state.decision(subject, Channel.RELATIONS)
    assert decision is not None
    asked = len(judge.questions)
    found.accept(decision)
    # At once, and still after the judge, asked again, insists.
    assert ("shop.products", "batch_id") in followed(found)
    found.look()
    (question,) = judge.questions[asked:]
    assert [each.get("accepted") for each in _entries(question)] == [True]
    assert ("shop.products", "batch_id") in followed(found)
    found.look()
    assert len(judge.questions) == asked + 1


def test_a_reference_a_person_decides_against_the_judge_is_followed(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TRUTH, ("orders", "user_id"), ("nothing", PART))
    found.run(KnowingJudge())
    assert found.ties()["shop.orders.user_id", "shop.users.id"].tie is NONE
    subject = col("orders.user_id")
    choice = Choose(
        subject=subject,
        choice=RelationsChoice(parent=col("users.id")),
        if_version=found.refine.version(subject),
    )
    found.refine.choose(OWNER, choice)
    found.look()
    assert ("shop.orders", "user_id") in followed(found)
    assert found.proposed(Channel.SIZES)


def test_the_survey_is_doubted_once_however_the_judge_words_it(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TRUTH, ("products", "batch_id"), ("batches", PART))
    survey_accepts(found, "products.batch_id", "orders.id")
    # The source fails during the whole table's look, so only the second look answers.
    matched = found.engine.reading.matched

    def failing(*_: object) -> tuple[int, int] | None:
        message = "the connection broke"
        raise ValueError(message)

    monkeypatch.setattr(found.engine.reading, "matched", failing)
    found.run(KnowingJudge())
    assert len(found.state.open_questions()) == 1
    ties = [each for each in found.ties() if each[0] == "shop.products.batch_id"]
    monkeypatch.setattr(found.engine.reading, "matched", matched)

    @dataclass
    class Wordy(KnowingJudge):
        def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
            answer = json.dumps(super().plan(prompt, question, schema))
            return json.loads(answer.replace("What a row", "In other words, what a row"))

    found.run(Wordy())
    assert len(found.state.open_questions()) == 1
    assert [each for each in found.ties() if each[0] == "shop.products.batch_id"] == ties


@pytest.mark.parametrize(
    ("decider", "vouched"),
    [
        (SURVEY_ACTOR, False),
        (OWNER.actor, True),
        (AGENT.actor, True),
        (Actor(id="policy/keys", kind=ActorKind.POLICY), True),
    ],
)
def test_only_the_surveys_own_word_is_open_to_doubt(decider: Actor, vouched: bool) -> None:
    record = DecisionRecord(
        id=1,
        subject=col("products.batch_id"),
        choice=RelationsChoice(parent=col("orders.id")),
        proposed_by=SURVEY_ACTOR,
        reasoning=None,
        rests_on=(),
        evidence=(),
        version=1,
        at=NOW,
        decided_by=decider,
    )
    assert record.vouched is vouched
    record.confirmed = True
    assert record.vouched


def test_a_column_with_types_that_cant_be_quoted_gets_a_question_not_a_plain_reference(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed(found, "Billing::Order", "Billing::Newsletter")
    monkeypatch.setitem(TRUTH, ("comments", "subject_id"), ("orders", PART))
    judge = KnowingJudge()
    found.run(judge)
    assert "comments.subject_id" not in found.references()
    (question,) = found.state.open_questions()
    assert question.subject == col("comments.subject_id")
    assert "Billing" not in (found.refine.directory / "events.jsonl").read_text("utf-8")
    # Once somebody has said, there is nothing to ask.
    comments = [each for each in judge.questions if each["table"] == "shop.comments"]
    assert comments == []


def test_types_that_cant_be_quoted_raise_no_question_once_someone_has_said(found: Shop) -> None:
    typed(found, "Billing::Order", "Billing::Newsletter")
    agreed(found, "comments.subject_id", "orders.id")
    found.run(None)
    assert found.state.open_questions() == []


def test_a_type_the_source_couldnt_check_is_not_called_unread(found: Shop) -> None:
    typed(found, "Order", "Product")
    matched = found.engine.reading.matched

    def failing(
        child: TableName, column: ColumnName | Typed, parent: TableName, key: ColumnName, rows: int
    ) -> tuple[int, int] | None:
        if parent == named("products"):
            message = "the query ran past its time limit"
            raise EngineError(message)
        return matched(child, column, parent, key, rows)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(found.engine.reading, "matched", failing)
        found.run(KnowingJudge())
    record = found.proposed(Channel.RELATIONS)["shop.comments.subject_id"]
    assert record.reasoning is not None
    assert "the source couldn't check the values where subject_type = 'Product'" in record.reasoning


def test_the_judge_alone_cant_carry_a_type_the_source_couldnt_check(found: Shop) -> None:
    typed(found, "Order", "Product")
    found.engine.reading.broken.add("comments.subject_id")
    found.run(KnowingJudge())
    assert "comments.subject_id" not in found.references()


def test_sizes_come_at_the_longest_wait_though_people_go_on_accepting(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    found.run(KnowingJudge())
    for record in found.proposed(Channel.RELATIONS).values():
        found.accept(record)
    assert found.judge_pass is not None
    found.judge_pass.quiet = judging.Quiet(60, 0)
    offer, answers = connecting.Connections.offer, list[int | None]()
    extra = iter([("categories.title", "users.id"), ("users.nickname", "orders.id")])

    def raced(
        self: connecting.Connections,
        counted: Sequence[first.Counted],
        seeded: Sequence[TableKey],
        tables: Sequence[Table],
        *,
        final: bool = False,
    ) -> int | None:
        for child, parent in extra:
            monkeypatch.setitem(TRUTH, tuple_of(child), (parent.split(".")[0], RECORD))
            agreed(found, child, parent)
            break
        answers.append(offer(self, counted, seeded, tables, final=final))
        return answers[-1]

    monkeypatch.setattr(connecting.Connections, "offer", raced)
    found.look()
    assert found.proposed(Channel.SIZES)
    assert len(answers) <= 4


def tuple_of(column: str) -> tuple[str, str]:
    name, _, last = column.partition(".")
    return name, last


def test_quiet_knows_when_it_has_waited_long_enough() -> None:
    quiet = judging.Quiet(20, 300)
    assert not quiet.spent(100.0)
    quiet.left(5, 100.0)
    assert not quiet.spent(399.0)
    assert quiet.spent(400.0)
    quiet.rest(5)
    assert not quiet.spent(900.0)


def test_a_column_whose_types_couldnt_be_read_gets_a_question_not_a_plain_reference(
    found: Shop,
) -> None:
    found.engine.reading.broken.add("types")
    found.run(KnowingJudge())
    assert "comments.subject_id" not in found.references()
    (question,) = found.state.open_questions()
    assert question.subject == col("comments.subject_id")
    assert "The source couldn't read the types." in question.question


def test_an_ordinary_reference_survives_types_that_couldnt_be_read(found: Shop) -> None:
    pair = linking.Pair(ColumnName("subject_type"), ColumnName("user_id"))
    found.engine.reading.broken.add("types")

    def pairs(live: Table) -> tuple[linking.Pair, ...]:
        return (pair,) if live.name == named("orders") else ()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(linking, "pairs", pairs)
        found.run(None)
    assert found.references()["orders.user_id"] == ["users"]
    assert found.state.open_questions() == []


def test_a_size_doesnt_repeat_a_none_that_a_person_overruled(
    found: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TRUTH, ("orders", "user_id"), ("nothing", PART))
    found.run(KnowingJudge())
    agreed(found, "orders.user_id", "users.id")
    found.look()
    assert ("shop.orders", "user_id") in followed(found)
    subject = col("orders.user_id")
    assert seeding.ties(found.state, subject)
    assert seeding.weighed(found.state, subject) == {}
    size = next(iter(found.proposed(Channel.SIZES).values())).choice
    assert isinstance(size, SizesChoice)
    answer = json.dumps(
        found.refine.estimate_size(EstimateSize(choice=size, references=True)), default=str
    )
    assert "user_id" in answer
    assert '"none"' not in answer
