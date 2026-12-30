# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The refine session's assistant: a request planned as API calls, and nothing written."""

import contextlib
import io
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue, TypeAdapter
from test_judge import FakeJudge
from test_survey_inquiries import CATALOG, Source
from test_survey_serve import J, get, items, number, post, served, write
from test_survey_session import NEW, Rows

from datadouble import api, cli
from datadouble.classify import Classifier, ClassifyError, Judge, Judged, ModelEntry
from datadouble.outcome import ExitCode
from datadouble.registry import Registry
from datadouble.runtime import ContainerRuntime
from datadouble.survey import assistant
from datadouble.survey.assistant import PROMPT, Assist, Planner, brief, schema
from datadouble.survey.keys import parse_key
from datadouble.survey.model import (
    Actor,
    ActorKind,
    FactObserved,
    Role,
    ShapeFact,
    VerdictFact,
)
from datadouble.survey.serve import AsOwner, Listening, Reach, application
from datadouble.survey.session import ACTOR, Caller, Note, Refine
from fake_engine import FakeEngine
from fakes import FakeSource

MODEL = "example/instruct-70b"
EMAIL = "crm.contacts.email"
NAME = "crm.contacts.name"
FAKE_EMAIL: dict[str, JsonValue] = {
    "channel": "handling",
    "method": "fake",
    "rule": {"faker": "email"},
}
FAKE_NAME: dict[str, JsonValue] = {
    "channel": "handling",
    "method": "fake",
    "rule": {"faker": "name"},
}
STORED_EMAIL: dict[str, JsonValue] = {
    "channel": "handling",
    "method": "fake",
    "rule": {"faker": "email", "unique": False},
}
STORED_NAME: dict[str, JsonValue] = {
    "channel": "handling",
    "method": "fake",
    "rule": {"faker": "name", "unique": False},
}
ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))


@dataclass
class FakePlanner:
    """A judge model that plans: answers every question with ``answer``, or fails."""

    answer: object = field(default_factory=lambda: {"reply": "Nothing to do.", "steps": []})
    fail: bool = False
    asked: list[tuple[str, str, Mapping[str, JsonValue]]] = field(
        default_factory=list[tuple[str, str, Mapping[str, JsonValue]]]
    )

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        self.asked.append((prompt, question, schema))
        if self.fail:
            message = "the model server failed: OSError (Pat Lee)"
            raise ClassifyError(message)
        return self.answer


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    yield started
    started.wait_for_inquiries(10)
    started.stop()


@pytest.fixture
def planner(refine: Refine) -> FakePlanner:
    found = FakePlanner()
    refine.planner, refine.planner_model = found, MODEL
    return found


@pytest.fixture
def client(refine: Refine, planner: FakePlanner) -> Iterator[httpx.Client]:
    del planner
    with served(application(refine, AsOwner(refine))) as found:
        yield found


def observe(refine: Refine, key: str, fact: ShapeFact | VerdictFact) -> int:
    subject = parse_key(key, 2)
    event = FactObserved(actor=ACTOR, subject=subject, fact=fact, reasoning="observed")
    return refine.record(event, contradict=True).seq


def verdict(kind: Judged) -> VerdictFact:
    return VerdictFact(kind=kind, confidence=0.9, agreed=1, calls=1, model=MODEL)


@dataclass(frozen=True)
class Seeded:
    proposed: int
    """A proposed decision on crm.contacts.email."""
    question: int
    """An open question about crm.contacts."""
    change: int
    """The owner's change on crm.leads."""


def seed(client: httpx.Client, refine: Refine) -> Seeded:
    observe(refine, NAME, ShapeFact(sampled=10, nulls=1))
    observe(refine, NAME, ShapeFact(sampled=10, nulls=2))  # contradicts the first
    observe(refine, NAME, verdict(Judged.PERSON))
    observe(refine, "crm.contacts.profile:$.city", verdict(Judged.LOCATION))
    proposed = write(client, "/decisions", EMAIL, subject=EMAIL, choice=FAKE_EMAIL)
    rejected = write(client, "/decisions", NAME, subject=NAME, choice=FAKE_EMAIL)
    write(client, f"/decisions/{number(rejected['event']['seq'])}/reject", NAME)
    write(client, "/changes", "crm.contacts.city", subject="crm.contacts.city", choice=FAKE_NAME)
    asked = write(client, "/questions", "crm.contacts", subject="crm.contacts", question="Whose?")
    answered = write(client, "/questions", "crm.contacts", subject="crm.contacts", question="Old?")
    write(
        client,
        f"/questions/{number(answered['event']['seq'])}/answer",
        "crm.contacts",
        answer="Yes.",
    )
    change = write(
        client,
        "/changes",
        "crm.leads",
        subject="crm.leads",
        choice={"channel": "disposition", "disposition": "exclude"},
    )
    write(client, "/sizes", "size/qa", name="qa")
    write(client, "/patterns", "pattern/tmp_*", glob="tmp_*", disposition="exclude")
    return Seeded(
        proposed=number(proposed["event"]["seq"]),
        question=number(asked["event"]["seq"]),
        change=number(change["event"]["seq"]),
    )


def step(path: str, body: object, says: str = "Do it", method: str = "POST") -> JsonValue:
    found: JsonValue = json.loads(
        json.dumps({"method": method, "path": path, "body": body, "says": says})
    )
    return found


def ask(client: httpx.Client, request: str, status: int = 200, **more: object) -> J:
    return post(client, "/assistant", {"request": request, **more}, status)


ASKED = 'Asked the assistant: "fake the names"'


def test_a_plan_comes_back_checked_and_writes_nothing(
    client: httpx.Client, refine: Refine, planner: FakePlanner
) -> None:
    seeded = seed(client, refine)
    planner.answer = {
        "reply": "  I'll fake the name column as names.  ",
        "steps": [
            step("decisions", {"subject": NAME, "choice": FAKE_NAME, "if_version": 99}),
            step(f"decisions/{seeded.proposed}/accept", {"reasoning": "the app emails them"}),
            step(f"decisions/{seeded.proposed}/reject", {"reasoning": "   "}),
            step("/inquiries", {"subject": NAME, "inquiry": "example", "judged": "person"}),
            step("changes", {"subject": NAME, "choice": FAKE_NAME}, says="  "),
            step(f"changes/{seeded.change}/undo", {}),
            step("questions", {"question": "Is this survey done?"}),
            step(f"questions/{seeded.question}/answer", {"answer": "Ana's."}),
            step("patterns", {"glob": "log_*", "disposition": "structure_only"}),
            step("patterns/remove", {"glob": "tmp_*"}),
            step("sizes", {"name": "dev", "extends": "qa"}),
            step("sizes/remove", {"name": "qa"}),
            # Dropped: another method, a path off the list, ids the survey doesn't have, a body
            # that doesn't fit or isn't an object, a glob that is no pattern, no step at all.
            step("decisions", {"subject": NAME, "choice": FAKE_NAME}, method="GET"),
            step("close", {}),
            step("decisions/9999/accept", {}),
            step("changes/9999/undo", {}),
            step("questions/9999/answer", {"answer": "No."}),
            step("decisions", {"subject": NAME, "choice": {"channel": "handling"}}),
            step("decisions", {"subject": NAME, "choice": FAKE_NAME, "extra": 1}),
            step("decisions", "subject"),
            step("patterns", {"glob": "plain", "disposition": "exclude"}),
            json.loads('{"method": "POST", "path": 7, "body": {}, "says": "x"}'),
            "not a step",
        ],
    }
    before = refine.state.seq
    planned = ask(client, "fake the names", subject="crm.contacts")
    assert refine.state.seq == before
    assert planned["model"] == MODEL
    assert planned["reply"] == "I'll fake the name column as names."
    assert planned["dropped"] == 11
    found = [
        (s["path"].value, s["version_of"].value, s["says"].value, s["body"].value)
        for s in items(planned["steps"])
    ]
    assert found == [
        ("decisions", NAME, "Do it", {"subject": NAME, "choice": FAKE_NAME, "reasoning": ASKED}),
        (
            f"decisions/{seeded.proposed}/accept",
            EMAIL,
            "Do it",
            {"reasoning": "the app emails them"},
        ),
        (f"decisions/{seeded.proposed}/reject", EMAIL, "Do it", {"reasoning": ASKED}),
        (
            "inquiries",
            NAME,
            "Do it",
            {"subject": NAME, "inquiry": "example", "judged": "person", "reasoning": ASKED},
        ),
        (
            "changes",
            NAME,
            "POST changes",
            {"subject": NAME, "choice": FAKE_NAME, "reasoning": ASKED},
        ),
        (f"changes/{seeded.change}/undo", "crm.leads", "Do it", {"reasoning": ASKED}),
        ("questions", None, "Do it", {"question": "Is this survey done?", "reasoning": ASKED}),
        (
            f"questions/{seeded.question}/answer",
            "crm.contacts",
            "Do it",
            {"answer": "Ana's.", "reasoning": ASKED},
        ),
        (
            "patterns",
            "pattern/log_*",
            "Do it",
            {"glob": "log_*", "disposition": "structure_only", "reasoning": ASKED},
        ),
        ("patterns/remove", "pattern/tmp_*", "Do it", {"glob": "tmp_*", "reasoning": ASKED}),
        ("sizes", "size/dev", "Do it", {"name": "dev", "extends": "qa", "reasoning": ASKED}),
        ("sizes/remove", "size/qa", "Do it", {"name": "qa", "reasoning": ASKED}),
    ]
    assert all(s["method"] == "POST" for s in items(planned["steps"]))
    # Every step the plan keeps goes through the ordinary API, with the version it names.
    (first,) = [s for s in items(planned["steps"]) if s["path"] == "decisions"]
    body = dict(_object(first["body"].value))
    sent = post(client, "/decisions", {**body, "if_version": refine.version(parse_key(NAME, 2))})
    assert sent["event"]["type"] == "decision.proposed"
    # The call spent one of the caller's judge calls.
    budgets = get(client, "/budgets")
    (ana,) = [a for a in items(budgets["actors"]) if a["actor"] == ANA.actor.id]
    assert ana["used"]["judge_calls"] == 1


_OBJECT = TypeAdapter(dict[str, object])


def _object(value: object) -> dict[str, object]:
    return _OBJECT.validate_python(value)


def test_the_model_reads_the_survey_state_and_the_request(
    client: httpx.Client, refine: Refine, planner: FakePlanner
) -> None:
    seeded = seed(client, refine)
    ask(client, "fake these as contacts.email does, not as contacts.name", subject="crm.contacts")
    ((prompt, question, given),) = planner.asked
    assert prompt == PROMPT
    assert given == schema()
    read = json.loads(question)
    assert read["pipeline"] == "crm"
    assert read["table_parts"] == 2
    assert read["asked_by"] == {"actor": "ana@example.com", "role": "owner"}
    assert read["request"] == "fake these as contacts.email does, not as contacts.name"
    shown = read["subject_in_view"]
    assert (shown["key"], shown["kind"]) == ("crm.contacts", "table")
    assert shown["decisions"] == []
    assert shown["facts"] == []
    assert [q["question"] for q in shown["questions"]] == ["Whose?"]
    assert shown["questions"][0]["id"] == seeded.question
    assert shown["columns"] == [
        {"key": "crm.contacts.city", "handling": STORED_NAME, "verdict": None},
        {"key": EMAIL, "handling": None, "verdict": None},
        {"key": NAME, "handling": None, "verdict": "person"},
    ]
    assert shown["columns_left_out"] == 0
    (named,) = read["named_in_request"]
    assert named["key"] == EMAIL
    assert named["decisions"] == [
        {
            "id": seeded.proposed,
            "status": "proposed",
            "current": False,
            "stale": False,
            "choice": STORED_EMAIL,
        }
    ]
    kinds = [(c["kind"], c["subject"]) for c in read["your_changes"]]
    assert kinds[:2] == [("change", "pattern/tmp_*"), ("change", "size/qa")]
    assert read["your_changes"][0]["undone"] is False
    assert read["sizes"] == ["size/qa"]
    assert read["patterns"] == ["pattern/tmp_*"]
    assert read["tables"] == ["crm.contacts", "crm.leads"]
    assert read["tables_left_out"] == 0


def test_a_column_in_view_shows_its_standing_facts(
    client: httpx.Client, refine: Refine, planner: FakePlanner
) -> None:
    seed(client, refine)
    ask(client, "show me an example of what this column holds", subject=NAME)
    shown = json.loads(planner.asked[0][1])["subject_in_view"]
    assert shown["kind"] == "column"
    assert "columns" not in shown
    # The contradicted shape is gone; the rejected decision too.
    assert [f["fact"] for f in shown["facts"]] == [
        {
            "fact": "shape",
            "sampled": 10,
            "nulls": 2,
            "classes": {},
            "signals": {},
            "prose": 0,
            "blank": 0,
            "topped_up": 0,
        },
        {
            "fact": "verdict",
            "kind": "person",
            "confidence": 0.9,
            "agreed": 1,
            "calls": 1,
            "model": MODEL,
            "usage": False,
        },
    ]
    assert shown["decisions"] == []


def test_long_lists_are_cut_and_say_how_much_was_left_out(
    client: httpx.Client, refine: Refine, planner: FakePlanner, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(client, refine)
    monkeypatch.setattr(assistant, "TABLES_SHOWN", 1)
    monkeypatch.setattr(assistant, "MENTIONED_SHOWN", 1)
    ask(client, f"copy {EMAIL} and crm.contacts.city", subject="crm.contacts")
    read = json.loads(planner.asked[0][1])
    assert read["tables"] == ["crm.contacts"]
    assert read["tables_left_out"] == 1
    assert len(read["subject_in_view"]["columns"]) == 1
    assert read["subject_in_view"]["columns_left_out"] == 2
    assert [n["key"] for n in read["named_in_request"]] == ["crm.contacts.city"]


def test_a_subject_with_no_history_and_no_subject_at_all(refine: Refine) -> None:
    asked = Assist(request="what is left?", subject=parse_key("crm.orders", 2))
    with refine.reading() as state:
        read = json.loads(brief(state, ANA, Role.CONTRIBUTOR, asked, ()))
        none = json.loads(brief(state, ANA, Role.OWNER, Assist(request="hi"), ()))
    assert read["subject_in_view"] == {
        "key": "crm.orders",
        "kind": "table",
        "decisions": [],
        "facts": [],
        "questions": [],
        "columns": [],
        "columns_left_out": 0,
    }
    assert read["asked_by"]["role"] == "contributor"
    assert none["subject_in_view"] is None
    assert none["tables"] == []


def test_a_long_request_is_quoted_in_short_and_a_long_plan_cut(
    client: httpx.Client, planner: FakePlanner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assistant, "STEPS_KEPT", 1)
    question = step("questions", {"question": "Done?"})
    planner.answer = {"reply": "Asking.", "steps": [question, question]}
    request = "please " * 280
    planned = ask(client, request)
    assert planned["dropped"] == 1
    (kept,) = items(planned["steps"])
    reasoning = kept["body"]["reasoning"].value
    assert isinstance(reasoning, str)
    assert reasoning.startswith('Asked the assistant: "please please')
    assert reasoning.endswith('..."')
    assert len(reasoning) < 340


@pytest.mark.parametrize(
    "answer",
    [None, "not json", {"reply": 3, "steps": []}, {"reply": "Hi."}, {"steps": []}, [1]],
)
def test_an_answer_that_cant_be_read_plans_nothing(
    client: httpx.Client, planner: FakePlanner, answer: object
) -> None:
    planner.answer = answer
    planned = ask(client, "fake the names")
    assert planned["steps"] == []
    assert planned["dropped"] == 0
    assert "couldn't be read" in str(planned["reply"].value)


def test_a_session_without_a_planner_says_so(refine: Refine) -> None:
    with served(application(refine, AsOwner(refine))) as client:
        refused = ask(client, "fake the names", 503)
    assert refused["error"] == "no_model"
    assert "no judge model that can plan" in str(refused["message"].value)


def test_a_failed_model_quotes_nothing(client: httpx.Client, planner: FakePlanner) -> None:
    planner.fail = True
    refused = ask(client, "fake Pat Lee's names", 502)
    assert refused["error"] == "model"
    message = str(refused["message"].value)
    assert MODEL in message
    assert "Pat" not in message


def test_the_callers_budget_of_judge_calls_bounds_it(
    client: httpx.Client, planner: FakePlanner
) -> None:
    write(client, "/budgets", None, holder=ANA.actor.id, budget={"judge_calls": 1})
    ask(client, "fake the names")
    refused = ask(client, "fake the names again", 429)
    assert refused["error"] == "over_budget"
    assert refused["actor"] == ANA.actor.id
    assert refused["limit"] == "judge_calls"
    assert len(planner.asked) == 1


@pytest.mark.parametrize(
    "body",
    [{"request": ""}, {"request": "x" * 2001}, {"request": "hi", "if_version": 1}, {}],
)
def test_a_request_that_doesnt_fit_is_refused(client: httpx.Client, body: object) -> None:
    response = client.post("/assistant", json=body)
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "invalid_request"


# Starting a session with a planner


@dataclass
class PlanningJudge(FakeJudge):
    """A judge that can also plan."""

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        del prompt, question, schema
        return None


SPEC = """\
name: crm-qa
sources:
  crm:
    engine: fake
"""


@pytest.mark.parametrize(("judge", "plans"), [(PlanningJudge(), True), (FakeJudge(), False)])
def test_a_session_plans_with_its_judge_when_the_judge_can(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge: Judge, *, plans: bool
) -> None:
    found: list[Refine] = []

    def serve(refine: Refine, _listen: str, ready: Callable[[Listening], None], _: Reach) -> None:
        found.append(refine)
        ready(Listening("http://127.0.0.1:8750", None, None))
        refine.close(ANA, Note(reasoning="done", if_version=refine.version(None)))

    def factory(
        entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier | Judge]:
        del entry, runtime, owner
        return contextlib.nullcontext(judge)

    monkeypatch.setattr(api, "serve", serve)
    models = tmp_path / "models.yml"
    models.write_text(f"- {{name: local, kind: fake, model: {MODEL}}}\n", encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(models))
    engine = FakeEngine(catalog=CATALOG, source=FakeSource(rows={}))
    registry = Registry(engines={"fake": lambda: engine}, stores={}, classifiers={"fake": factory})
    monkeypatch.setattr(api, "installed", lambda: registry)
    spec = tmp_path / "crm-qa.yml"
    spec.write_text(SPEC, encoding="utf-8")
    argv = [
        "refine",
        "serve",
        "--state",
        str(tmp_path / "state"),
        "--pipeline",
        "crm",
        "--table-parts",
        "2",
    ]
    out = io.StringIO()
    code = cli.main([*argv, "--spec", str(spec)], stdin=io.StringIO(""), stdout=out)
    assert code == ExitCode.SUCCESS, out.getvalue()
    (refine,) = found
    assert isinstance(judge, Planner) is plans
    assert (id(refine.planner) == id(judge)) is plans
    assert refine.planner_model == (MODEL if plans else None)
