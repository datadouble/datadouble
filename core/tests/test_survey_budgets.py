# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Inquiry budgets: what each actor's inquiries may use in an hour, and the owner who sets it."""

import datetime as dt
import json
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from starlette.requests import Request
from test_judge import ANSWERS
from test_judge import FakeJudge as TableJudge
from test_survey_inquiries import NAME, FakeJudge, PlainJudge, Source, inside
from test_survey_judging import QA, REPORT, Setup, engine_of, start
from test_survey_serve import served
from test_survey_session import NEW, Rows

from datadouble.classify import Brief, Judged, Judgement, Row
from datadouble.engine import (
    EngineError,
    Sample,
    SampleMethod,
    SampleRow,
    Selection,
    TableStats,
    Typed,
)
from datadouble.names import ColumnName, TableName
from datadouble.survey import judging
from datadouble.survey.access import Grant
from datadouble.survey.budgets import (
    WINDOW,
    Ledger,
    MeteredExplainer,
    MeteredInquiring,
    MeteredJudge,
    OverBudgetError,
    Spend,
    metered,
    metered_judge,
)
from datadouble.survey.inquiries import example, verdict
from datadouble.survey.keys import parse_key
from datadouble.survey.model import Actor, ActorKind, Budget, BudgetSet, KeyContext, Role
from datadouble.survey.serve import application
from datadouble.survey.session import (
    SURVEY_ACTOR,
    Caller,
    Inquire,
    Refine,
    SetBudget,
    StaleVersionError,
)
from datadouble.survey.state import RefusedError

START = dt.datetime(2026, 12, 12, 9, 0, tzinfo=dt.UTC)
ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))
MAPPER = Caller(
    Actor(id="mapper", kind=ActorKind.AGENT, model="claude-opus-5-5", sponsor="ana@example.com")
)
EMAIL = "crm.contacts.email"


@dataclass
class Clock:
    at: dt.datetime = START

    def __call__(self) -> dt.datetime:
        return self.at

    def advance(self, **delta: float) -> None:
        self.at += dt.timedelta(**delta)


# The ledger


def test_charges_count_for_an_hour_and_free_up_oldest_first() -> None:
    clock = Clock()
    ledger = Ledger(clock)
    budget = Budget(inquiries=3)
    ledger.charge("mapper", Spend.INQUIRIES)
    clock.advance(minutes=10)
    ledger.charge("mapper", Spend.INQUIRIES, 2)
    ledger.charge("mapper", Spend.ROWS, 0)
    assert ledger.used("mapper") == {Spend.INQUIRIES: 3, Spend.ROWS: 0, Spend.JUDGE_CALLS: 0}
    over = ledger.over("mapper", budget)
    assert over is not None
    # The first charge ages out first, and that is enough to fall under the limit.
    assert (over.spend, over.allowed, over.used) == (Spend.INQUIRIES, 3, 3)
    assert over.resets == START + WINDOW
    assert str(over) == (
        "mapper has used 3 of the 3 inquiries an hour its budget allows; ask again after"
        " 2026-12-12T10:00:00+00:00"
    )
    assert ledger.actors() == ["mapper"]
    clock.advance(minutes=50)
    assert ledger.over("mapper", budget) is None
    assert ledger.used("mapper")[Spend.INQUIRIES] == 2
    clock.advance(minutes=10)
    assert ledger.actors() == []
    assert ledger.used("mapper")[Spend.INQUIRIES] == 0


def test_no_budget_and_no_limit_never_refuse() -> None:
    ledger = Ledger(Clock())
    ledger.charge("mapper", Spend.ROWS, 10_000)
    assert ledger.over("mapper", None) is None
    assert ledger.over("mapper", Budget(inquiries=1)) is None


def test_a_limit_of_nothing_never_frees_up() -> None:
    over = Ledger(Clock()).over("mapper", Budget(judge_calls=0))
    assert over is not None
    assert over.resets is None
    assert str(over) == (
        "mapper's budget allows no judge calls; the session's owner can raise it with POST /budgets"
    )


def test_a_limit_frees_up_once_enough_has_aged_out() -> None:
    clock = Clock()
    ledger = Ledger(clock)
    for _ in range(3):
        ledger.charge("mapper", Spend.ROWS, 100)
        clock.advance(minutes=5)
    over = ledger.over("mapper", Budget(rows=150))
    assert over is not None
    # Two of the three charges must age out before less than 150 rows are used.
    assert over.resets == START + dt.timedelta(minutes=5) + WINDOW
    assert over.spend.noun == "rows read"


# Meters


@dataclass
class Counted:
    """A profile that answers every query with one row or value."""

    calls: list[str] = field(default_factory=list[str])

    def stats(self) -> tuple[TableStats, ...]:
        self.calls.append("stats")
        return ()

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        return Sample([("a",), ("b",)], SampleMethod.WHOLE)

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        return ["a", "b", "c"]

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        return (1,)

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        return (2,)

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        return START

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        if parent == TableName.of("crm", "locked"):
            message = "the query ran past its time limit"
            raise EngineError(message)
        return None if parent == TableName.of("crm", "leads") else (5, 4)

    def since(self, column: ColumnName, days: int) -> str:
        return f"{column} > now() - {days}"

    def equals(self, typed: Typed) -> str:
        return f"{typed.type} = {typed.value}"

    def count(self, table: TableName, where: str | None, as_of: dt.datetime) -> int:
        return 1000

    def matching(
        self, table: TableName, column: ColumnName, rows: int, selection: Selection
    ) -> Sequence[SampleRow]:
        return [("a",)] * 7

    def charsets(self, table: TableName) -> Mapping[ColumnName, str]:
        return {}


def test_a_metered_profile_charges_the_rows_it_reads() -> None:
    charged: list[tuple[Spend, int]] = []
    profile = MeteredInquiring(Counted(), lambda spend, n: charged.append((spend, n)))
    table, column = TableName.of("crm", "contacts"), ColumnName("email")
    assert profile.stats() == ()
    assert len(profile.sample(table, (column,), 2, None).rows) == 2
    assert len(profile.present(table, column, 3, None)) == 3
    assert profile.counts_since(table, column, (START,)) == (1,)
    assert profile.parents_since(table, column, column, (START,)) == (2,)
    assert profile.newest(table, column) == START
    assert profile.matched(table, column, table, column, 5) == (5, 4)
    assert profile.matched(table, column, TableName.of("crm", "leads"), column, 5) is None
    # A query that fails may have read as much as one that answers.
    before = len(charged)
    with pytest.raises(EngineError):
        profile.matched(table, column, TableName.of("crm", "locked"), column, 5)
    assert charged.pop() == (Spend.ROWS, 5)
    assert len(charged) == before
    assert profile.since(column, 3) == "email > now() - 3"
    assert profile.equals(Typed(column, column, "a")) == "email = a"
    # A count reads rows inside the engine but returns none of them.
    assert profile.count(table, None, START) == 1000
    assert len(profile.matching(table, column, 7, Selection(as_of=START))) == 7
    assert profile.charsets(table) == {}
    assert charged == [(Spend.ROWS, 2), (Spend.ROWS, 3), (Spend.ROWS, 5), (Spend.ROWS, 7)]


@dataclass
class Failing:
    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        raise RuntimeError

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        raise RuntimeError


def test_a_metered_judge_charges_every_call_even_one_that_fails() -> None:
    charged: list[tuple[Spend, int]] = []
    plain = metered_judge(PlainJudge(), lambda spend, n: charged.append((spend, n)))
    assert isinstance(plain, MeteredJudge)
    assert not isinstance(plain, MeteredExplainer)
    failing = metered_judge(Failing(), lambda spend, n: charged.append((spend, n)))
    assert isinstance(failing, MeteredExplainer)
    brief = Brief(table="crm.contacts", columns=())
    plain.judge(brief, [], {})
    with pytest.raises(RuntimeError):
        failing.judge(brief, [], {})
    with pytest.raises(RuntimeError):
        failing.example(brief, [], "name", None, Judged.PERSON)
    assert charged == [(Spend.JUDGE_CALLS, 1)] * 3


def test_an_inquiry_run_metered_charges_its_rows_and_calls() -> None:
    charged: list[tuple[Spend, int]] = []
    found = metered(inside(), lambda spend, n: charged.append((spend, n)))
    verdict(found, NAME)
    example(found, NAME, Judged.PERSON)
    assert (Spend.JUDGE_CALLS, 1) in charged
    assert sum(n for spend, n in charged if spend is Spend.JUDGE_CALLS) == 2
    assert sum(n for spend, n in charged if spend is Spend.ROWS) > 0
    assert isinstance(metered(inside(judge=FakeJudge()), _ignore).judge, MeteredExplainer)
    no_judge = inside()
    no_judge.judge = None
    assert metered(no_judge, _ignore).judge is None


def _ignore(spend: Spend, amount: int) -> None:
    del spend, amount


# Budgets in the survey and the session


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    started.ledger.now = Clock()
    yield started
    started.wait_for_inquiries(10)
    started.stop()


def _set(refine: Refine, holder: str | None, budget: Budget | None) -> None:
    request = SetBudget(
        reasoning="inquiries read production data",
        if_version=refine.version(None),
        holder=holder,
        budget=budget,
    )
    refine.set_budget(ANA, request)


def test_only_a_person_sets_a_budget_and_it_is_about_no_subject(refine: Refine) -> None:
    with pytest.raises(RefusedError, match="only a person sets a budget, not mapper"):
        refine.set_budget(
            MAPPER, SetBudget(reasoning="r", if_version=refine.version(None), budget=Budget())
        )
    with pytest.raises(ValidationError, match="a budget is about an actor, not a subject"):
        BudgetSet.model_validate(
            {"actor": ANA.actor.model_dump(), "subject": "crm.contacts", "budget": {}},
            context=KeyContext(2),
        )


def test_an_actor_spends_its_own_budget_or_the_default(refine: Refine) -> None:
    assert refine.budget_of("mapper") is None
    _set(refine, None, Budget(inquiries=10))
    assert refine.budget_of("mapper") == Budget(inquiries=10)
    # The session's own work never takes the default.
    assert refine.budget_of(SURVEY_ACTOR.id) is None
    _set(refine, "mapper", Budget())
    assert refine.budget_of("mapper") == Budget()
    _set(refine, SURVEY_ACTOR.id, Budget(rows=5))
    assert refine.budget_of(SURVEY_ACTOR.id) == Budget(rows=5)
    # Removing an actor's budget falls back to the default; removing the default, to none.
    _set(refine, "mapper", None)
    assert refine.budget_of("mapper") == Budget(inquiries=10)
    _set(refine, None, None)
    assert refine.budget_of("mapper") is None


def _ask(refine: Refine, caller: Caller, kind: str = "shape") -> int:
    version = refine.version(parse_key(EMAIL, 2))
    body = {"subject": EMAIL, "inquiry": kind, "reasoning": "r", "if_version": version}
    request = Inquire.model_validate_json(json.dumps(body), context=KeyContext(2))
    return refine.inquire(caller, request).event.seq


def test_an_inquiry_over_budget_is_refused_not_queued(refine: Refine) -> None:
    _set(refine, "mapper", Budget(inquiries=1))
    _ask(refine, MAPPER)
    assert refine.wait_for_inquiries(10)
    seq = refine.state.seq
    with pytest.raises(OverBudgetError, match="mapper has used 1 of the 1 inquiries"):
        _ask(refine, MAPPER)
    assert refine.state.seq == seq
    # Another actor's budget is its own.
    _ask(refine, ANA)


def test_rows_and_judge_calls_are_charged_as_the_inquiry_reads(refine: Refine) -> None:
    _set(refine, "mapper", Budget(rows=1))
    _ask(refine, MAPPER, "verdict")
    assert refine.wait_for_inquiries(10)
    used = refine.ledger.used("mapper")
    assert used[Spend.INQUIRIES] == 1
    assert used[Spend.ROWS] > 1
    assert used[Spend.JUDGE_CALLS] == 1
    # The inquiry that crossed the limit finished; the next is refused.
    assert refine.state.inquiries[max(refine.state.inquiries)].outcome is not None
    with pytest.raises(OverBudgetError, match="rows read"):
        _ask(refine, MAPPER)


def test_budgets_outlast_a_restart_and_what_was_used_does_not(tmp_path: Path) -> None:
    state = tmp_path / "state"
    first = Refine.start(state, NEW, Rows(Source()))
    _set(first, "mapper", Budget(inquiries=1))
    _ask(first, MAPPER)
    assert first.wait_for_inquiries(10)
    first.stop()
    second = Refine.start(state, NEW, Rows(Source()))
    try:
        assert second.budget_of("mapper") == Budget(inquiries=1)
        assert second.ledger.used("mapper")[Spend.INQUIRIES] == 0
    finally:
        second.stop()


# The API


@dataclass(frozen=True)
class ByHeader:
    """The owner, or with ``X-Agent``, that agent as a contributor."""

    refine: Refine

    def __call__(self, request: Request) -> Grant:
        agent = request.headers.get("x-agent")
        if agent is None:
            return Grant(Caller(self.refine.owner), Role.OWNER)
        actor = Actor(
            id=agent, kind=ActorKind.AGENT, model="claude-opus-5-5", sponsor="ana@example.com"
        )
        return Grant(Caller(actor), Role.CONTRIBUTOR)


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, ByHeader(refine))) as found:
        yield found


def _budget(client: httpx.Client, body: dict[str, object], **headers: str) -> httpx.Response:
    version = client.get("/survey").json()["version"]
    return client.post(
        "/budgets",
        json={"reasoning": "inquiries read production data", "if_version": version, **body},
        headers=headers,
    )


def test_the_owner_sets_budgets_and_everyone_sees_them(client: httpx.Client) -> None:
    refused = _budget(client, {"budget": {"inquiries": 1}}, **{"X-Agent": "mapper"})
    assert refused.status_code == 403, refused.text
    set_default = _budget(client, {"budget": {"inquiries": 10, "rows": 5000}})
    assert set_default.status_code == 200, set_default.text
    assert set_default.json()["event"]["type"] == "budget.set"
    own = _budget(client, {"holder": "mapper", "budget": {"judge_calls": 0}})
    assert own.status_code == 200, own.text
    seen = client.get("/budgets", headers={"X-Agent": "mapper"})
    assert seen.status_code == 200, seen.text
    report = seen.json()
    assert report["window"] == 3600
    assert report["default"] == {"inquiries": 10, "rows": 5000}
    actors = {entry["actor"]: entry for entry in report["actors"]}
    assert set(actors) == {"mapper", "session/survey"}
    assert actors["mapper"]["from"] == "own"
    assert actors["mapper"]["budget"] == {"judge_calls": 0}
    assert actors["mapper"]["over"] == {
        "limit": "judge_calls",
        "allowed": 0,
        "used": 0,
        "resets_at": None,
    }
    assert actors["session/survey"] == {
        "actor": "session/survey",
        "budget": None,
        "from": None,
        "used": {"inquiries": 0, "rows": 0, "judge_calls": 0},
        "over": None,
    }


def test_an_inquiry_over_budget_gets_429_with_when_to_ask_again(
    client: httpx.Client, refine: Refine
) -> None:
    assert _budget(client, {"budget": {"inquiries": 1}}).status_code == 200

    def ask() -> httpx.Response:
        version = client.get(f"/subjects/{EMAIL}").json().get("version", 0)
        body = {"subject": EMAIL, "inquiry": "shape", "reasoning": "r", "if_version": version}
        return client.post("/inquiries", json=body, headers={"X-Agent": "mapper"})

    assert ask().status_code == 202
    assert refine.wait_for_inquiries(10)
    refused = ask()
    assert refused.status_code == 429, refused.text
    said = refused.json()
    assert said["error"] == "over_budget"
    assert (said["actor"], said["limit"], said["allowed"], said["used"]) == (
        "mapper",
        "inquiries",
        1,
        1,
    )
    assert said["resets_at"] == (START + WINDOW).isoformat()
    # The clock in this test stands still in the past, so the wait is at least a second.
    assert refused.headers["Retry-After"] == "1"
    # A default of nothing refuses with no time to wait for.
    assert _budget(client, {"budget": {"inquiries": 0}}).status_code == 200
    never = client.post(
        "/inquiries",
        json={"subject": EMAIL, "inquiry": "shape", "reasoning": "r", "if_version": 0},
        headers={"X-Agent": "scout"},
    )
    assert never.status_code == 429, never.text
    assert never.json()["resets_at"] is None
    assert "Retry-After" not in never.headers
    listed = {entry["actor"]: entry for entry in client.get("/budgets").json()["actors"]}
    assert listed["mapper"]["from"] == "default"


# The judge pass


@pytest.fixture
def judged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Setup]:
    monkeypatch.setattr(judging, "_POLL", 0.01)
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "crm-qa.yml").write_text(QA, encoding="utf-8")
    found = start(tmp_path / "state", specs, engine_of())
    try:
        yield found
    finally:
        found.refine.stop()


def _wait_for(judge_pass: judging.JudgePass, state: str) -> None:
    deadline = time.monotonic() + 30
    while REPORT.validate_python(judge_pass.report())["state"] != state:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _owner_sets(refine: Refine, budget: Budget | None) -> None:
    owner = Caller(refine.owner)
    request = SetBudget(
        reasoning="the pass reads production data",
        if_version=refine.version(None),
        holder=SURVEY_ACTOR.id,
        budget=budget,
    )
    refine.set_budget(owner, request)


def test_the_pass_spends_its_own_budget_and_waits_when_it_runs_out(judged: Setup) -> None:
    refine = judged.refine
    _owner_sets(refine, Budget(inquiries=1))
    judge_pass = judged.judge_pass(TableJudge(answers=ANSWERS))
    thread = judge_pass.start()
    _wait_for(judge_pass, judging.OVER_BUDGET)
    assert any(note.startswith("the judge pass waits for its budget: ") for note in judged.notes)
    used = refine.ledger.used(SURVEY_ACTOR.id)
    assert used[Spend.INQUIRIES] >= 1
    # It checks again every poll, saying so only once.
    time.sleep(0.1)
    assert sum("waits for its budget" in note for note in judged.notes) <= 2
    # The owner raises the budget, and the pass carries on by itself.
    _owner_sets(refine, None)
    thread.join(timeout=60)
    report = REPORT.validate_python(judge_pass.report())
    assert report["state"] == "done"
    assert report["judged"] == report["tables"]
    used = refine.ledger.used(SURVEY_ACTOR.id)
    assert used[Spend.INQUIRIES] == report["tables"] + report["references"]
    assert used[Spend.ROWS] > 0
    assert used[Spend.JUDGE_CALLS] > 0


def test_a_pass_waiting_for_its_budget_stops_with_the_session(judged: Setup) -> None:
    _owner_sets(judged.refine, Budget(rows=0))
    judge_pass = judged.judge_pass(TableJudge(answers=ANSWERS))
    thread = judge_pass.start()
    _wait_for(judge_pass, judging.OVER_BUDGET)
    judged.refine.stop()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert REPORT.validate_python(judge_pass.report())["state"] == "stopped"
    assert not judged.refine.state.inquiries


def test_a_budget_change_is_a_survey_wide_write(refine: Refine) -> None:
    with pytest.raises(StaleVersionError, match="the survey is at version 1, not 0"):
        refine.set_budget(ANA, SetBudget(reasoning="r", if_version=0, budget=Budget()))
