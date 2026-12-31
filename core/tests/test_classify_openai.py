# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``openai`` judge: one table a call, and only kinds come back."""

import http.client
import io
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import Self

import pytest
from pydantic import JsonValue

from datadouble import progress
from datadouble.classify import (
    REASON_LENGTH,
    Brief,
    BriefColumn,
    ClassifyError,
    Explainer,
    HookReader,
    Judged,
    ModelEntry,
    ModelSettingsError,
    Retry,
    Verdict,
    load_models,
)
from datadouble.classify_openai import OpenAIJudge, openai_judge
from datadouble.spec import EnvSecret, FileSecret
from datadouble.survey.assistant import Planner

URL = "https://llm.example.internal/v1"
MODEL = "example/instruct-70b"
BRIEF = Brief(
    table="crm.contacts",
    columns=(
        BriefColumn(name="id", type="int", nullable=False),
        BriefColumn(name="name", type="varchar(40)", nullable=True),
        BriefColumn(name="profile", type="json", nullable=True, paths=("$.email",)),
    ),
    primary_key=("id",),
    references=("account_id -> crm.accounts.id",),
)


@dataclass
class Response:
    body: bytes

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _names(content: str) -> object:
    """Every column whose first row value is capitalized is a person, at 0.9."""
    rows: list[dict[str, object]] = json.loads(content)["rows"]
    first: dict[str, object] = rows[0] if rows else {}
    return {
        "columns": [
            {"column": c, "path": "", "kind": "person", "confidence": 0.9}
            for c, v in first.items()
            if isinstance(v, str) and v[:1].isupper()
        ]
    }


@dataclass
class Llm:
    """An OpenAI-compatible server: lists its models and answers chat completions."""

    answer: Callable[[str], object] = _names
    raw: object = None
    """The whole response body, in place of a chat completion around ``answer``."""
    models: object = field(default_factory=lambda: {"data": [{"id": MODEL}, {"id": "other"}]})
    fail: Exception | None = None
    fails: list[Exception] = field(default_factory=list[Exception])
    """Raised one per call, before ``fail`` or an answer."""
    bodies: list[bytes] = field(default_factory=list[bytes])
    keys: list[str | None] = field(default_factory=list[str | None])

    def __call__(self, request: urllib.request.Request, timeout: int) -> Response:
        assert timeout > 0
        if self.fails:
            raise self.fails.pop(0)
        if self.fail is not None:
            raise self.fail
        self.keys.append(request.get_header("Authorization"))
        if request.full_url == f"{URL}/models":
            assert request.get_method() == "GET"
            return Response(json.dumps(self.models).encode())
        assert request.full_url == f"{URL}/chat/completions"
        data = request.data
        assert isinstance(data, bytes)
        self.bodies.append(data)
        if self.raw is not None:
            return Response(json.dumps(self.raw).encode())
        content = self.answer(json.loads(data)["messages"][1]["content"])
        text = content if isinstance(content, str) else json.dumps(content)
        return Response(json.dumps({"choices": [{"message": {"content": text}}]}).encode())


def _judge(llm: Llm, *, key: str | None = None, pauses: list[float] | None = None) -> OpenAIJudge:
    waited = pauses if pauses is not None else []
    return OpenAIJudge(url=URL, model=MODEL, key=key, opener=llm, retry=Retry(pause=waited.append))


ROWS = [{"id": "1", "name": "Pat Lee", "profile": '{"email": "pat@corp.net"}'}]


def test_the_judge_sends_the_schema_and_rows_and_keeps_kinds() -> None:
    llm = Llm()
    answer = _judge(llm, key="sk-test").judge(BRIEF, ROWS, {"name": ["Robin"]})
    assert answer.verdicts == [Verdict("name", None, Judged.PERSON, 0.9)]
    (sent,) = llm.bodies
    body = json.loads(sent)
    assert (body["model"], body["temperature"]) == (MODEL, 0)
    assert body["max_completion_tokens"] == 512 + 192 * 4  # three columns and one JSON path
    question = json.loads(body["messages"][1]["content"])
    assert question["table"] == "crm.contacts"
    assert question["primary_key"] == ["id"]
    assert question["references"] == ["account_id -> crm.accounts.id"]
    assert question["columns"][2] == {
        "name": "profile",
        "type": "json",
        "nullable": True,
        "json_paths": ["$.email"],
    }
    assert question["rows"] == ROWS
    assert question["more_values_of_sparse_columns"] == {"name": ["Robin"]}
    item = body["response_format"]["json_schema"]["schema"]["properties"]["columns"]["items"]
    assert item["properties"]["column"]["enum"] == ["id", "name", "profile"]
    assert item["properties"]["kind"]["enum"] == [k.value for k in Judged]
    assert item["additionalProperties"] is False
    # Each verdict gives one sentence of reason, which the prompt forbids from quoting the rows.
    assert "reason" in item["required"]
    assert item["properties"]["reason"]["maxLength"] == REASON_LENGTH
    assert "never quote\n   a value from the rows" in body["messages"][0]["content"]
    assert llm.keys == ["Bearer sk-test"]


def test_the_answer_says_whether_the_table_is_a_log() -> None:
    assert _judge(Llm()).judge(BRIEF, ROWS, {}).log is None

    llm = Llm(answer=lambda _: {"log": True, "columns": []})
    assert _judge(llm).judge(BRIEF, ROWS, {}).log is True
    schema = json.loads(llm.bodies[0])["response_format"]["json_schema"]["schema"]
    # The table's purpose comes first, so the model says it before it answers.
    assert list(schema["properties"]) == ["table", "log", "columns"]
    assert "log" in schema["required"]


def test_the_question_carries_column_notes_when_there_are_any() -> None:
    llm = Llm()
    noted = BriefColumn(
        name="dob",
        type="date",
        nullable=True,
        label="Date of Birth",
        description="As the contact gave it.",
        values=("x",),
    )
    brief = Brief(table="crm.contacts", columns=(*BRIEF.columns, noted))
    _judge(llm).judge(brief, ROWS, {})
    question = json.loads(json.loads(llm.bodies[0])["messages"][1]["content"])
    assert question["columns"][3] == {
        "name": "dob",
        "type": "date",
        "nullable": True,
        "json_paths": [],
        "label": "Date of Birth",
        "description": "As the contact gave it.",
        "allowed_values": ["x"],
    }
    assert "label" not in question["columns"][1]


def test_without_a_key_no_authorization_is_sent() -> None:
    llm = Llm()
    _judge(llm).judge(BRIEF, ROWS, {})
    assert llm.keys == [None]


@pytest.mark.parametrize(
    "llm",
    [
        Llm(answer=lambda _: "not json"),
        Llm(answer=lambda _: {"other": []}),
        Llm(raw={"choices": []}),
        Llm(raw={"choices": [{"message": {"content": None}}]}),
    ],
)
def test_an_answer_that_cant_be_read_is_unreadable(llm: Llm) -> None:
    answer = _judge(llm).judge(BRIEF, ROWS, {})
    assert (answer.verdicts, answer.unreadable) == ([], True)


def test_a_failed_request_never_repeats_values() -> None:
    llm = Llm(fail=OSError("refused: Pat Lee"))
    with pytest.raises(ClassifyError, match=r"failed: OSError$") as caught:
        _judge(llm).judge(BRIEF, ROWS, {})
    assert "Pat" not in str(caught.value)


def test_the_list_reads_a_key_reference(tmp_path: Path) -> None:
    listed = tmp_path / "models.yml"
    listed.write_text(
        f"- name: llm\n  kind: openai\n  url: {URL}\n  model: {MODEL}\n"
        "  key: {env: LLM_KEY}\n- name: other\n  kind: openai\n  url: "
        f"{URL}\n  model: {MODEL}\n  key: {{file: /run/secrets/llm}}\n"
    )
    first, second = load_models({"DATADOUBLE_MODELS": str(listed)})
    assert first.key == EnvSecret(env="LLM_KEY")
    assert second.key == FileSecret(file=Path("/run/secrets/llm"))


def _entry(**changes: object) -> ModelEntry:
    settings: dict[str, object] = {"name": "llm", "kind": "openai", "url": URL, "model": MODEL}
    settings.update(changes)
    return ModelEntry.model_validate(settings, strict=False)


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> Llm:
    fake = Llm()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return fake


def test_the_factory_checks_the_server_serves_the_model(
    tmp_path: Path, llm: Llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_KEY", "sk-test")
    with openai_judge(_entry(key={"env": "LLM_KEY"}), None, tmp_path) as judge:
        assert judge.judge(BRIEF, ROWS, {}).verdicts == [Verdict("name", None, Judged.PERSON, 0.9)]
    assert llm.keys == ["Bearer sk-test", "Bearer sk-test"]


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"url": None}, "needs the url"),
        ({"key": {"env": "DATADOUBLE_TEST_UNSET_KEY"}}, "its key can't be read"),
        ({"model": "example/missing"}, "serves example/instruct-70b, other"),
    ],
)
def test_the_factory_refuses_settings_to_fix(
    tmp_path: Path, llm: Llm, changes: dict[str, object], error: str
) -> None:
    with (
        pytest.raises(ModelSettingsError, match=error),
        openai_judge(_entry(**changes), None, tmp_path),
    ):
        pass
    assert llm.bodies == []


def test_a_server_listing_nothing_is_a_mismatch(tmp_path: Path, llm: Llm) -> None:
    llm.models = {"data": "none"}
    with (
        pytest.raises(ModelSettingsError, match="serves none"),
        openai_judge(_entry(), None, tmp_path),
    ):
        pass


def test_a_server_that_doesnt_answer_is_skipped_not_fatal(tmp_path: Path, llm: Llm) -> None:
    llm.fail = OSError("refused")
    with (
        pytest.raises(ClassifyError, match="didn't answer: OSError") as caught,
        openai_judge(_entry(), None, tmp_path),
    ):
        pass
    assert not isinstance(caught.value, ModelSettingsError)


def _status(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(f"{URL}/chat/completions", code, "status", Message(), None)


@pytest.mark.parametrize(
    "error",
    [ConnectionResetError(), TimeoutError(), urllib.error.URLError("reset"), _status(503)],
    ids=["reset", "timeout", "unreachable", "503"],
)
def test_a_call_that_fails_in_transit_is_tried_again(error: OSError) -> None:
    llm, pauses = Llm(fails=[error, error]), list[float]()
    answer = _judge(llm, pauses=pauses).judge(BRIEF, ROWS, {})
    assert [v.column for v in answer.verdicts] == ["name"]
    assert pauses == [5.0, 10.0]


def test_a_call_fails_after_its_last_try_with_waits_doubling_to_the_cap() -> None:
    llm, pauses = Llm(fail=ConnectionResetError()), list[float]()
    retry = Retry(retries=6, wait=10.0, wait_max=100.0, pause=pauses.append)
    with pytest.raises(ClassifyError, match=r"failed: ConnectionResetError$"):
        OpenAIJudge(url=URL, model=MODEL, opener=llm, retry=retry).judge(BRIEF, ROWS, {})
    assert pauses == [10.0, 20.0, 40.0, 80.0, 100.0, 100.0]


@pytest.mark.parametrize(
    ("asked", "waited"), [("7", 7.0), ("900", 120.0), ("Wed, 21 Oct 2026 07:28:00 GMT", 5.0)]
)
def test_a_wait_the_server_asks_for_is_used_within_the_cap(asked: str, waited: float) -> None:
    headers = Message()
    headers["Retry-After"] = asked
    busy = urllib.error.HTTPError(f"{URL}/chat/completions", 429, "busy", headers, None)
    llm, pauses = Llm(fails=[busy]), list[float]()
    _judge(llm, pauses=pauses).judge(BRIEF, ROWS, {})
    assert pauses == [waited]


def test_no_retries_tries_each_call_once() -> None:
    llm, pauses = Llm(fails=[ConnectionResetError()]), list[float]()
    retry = Retry(retries=0, pause=pauses.append)
    with pytest.raises(ClassifyError):
        OpenAIJudge(url=URL, model=MODEL, opener=llm, retry=retry).judge(BRIEF, ROWS, {})
    assert pauses == []


def test_a_model_entry_gives_the_retry_settings() -> None:
    entry = ModelEntry(name="llm", kind="openai", retries=2, retry_wait=1, retry_wait_max=9)
    assert Retry.of(entry) == Retry(retries=2, wait=1.0, wait_max=9.0)
    assert Retry.of(ModelEntry(name="llm", kind="openai")) == Retry()


def test_each_retry_is_reported_without_values() -> None:
    stream = io.StringIO()
    llm = Llm(fails=[ConnectionResetError("Pat Lee")])
    with progress.reporting(progress.Reporter(stream)):
        _judge(llm).judge(BRIEF, ROWS, {})
    assert "judging crm.contacts failed (ConnectionResetError); try 2 of 6 in" in stream.getvalue()
    assert "Pat" not in stream.getvalue()


def test_a_refused_request_is_not_tried_again() -> None:
    llm, pauses = Llm(fail=_status(401)), list[float]()
    with pytest.raises(ClassifyError, match=r"failed: HTTPError$"):
        _judge(llm, pauses=pauses).judge(BRIEF, ROWS, {})
    assert pauses == []


def test_a_body_that_isnt_json_is_tried_again() -> None:
    pauses = list[float]()
    bodies = iter([b"<html>502 Bad Gateway</html>", b"<html>cut sh"])

    def proxied(request: urllib.request.Request, timeout: int) -> Response:
        body = next(bodies, None)
        return Llm()(request, timeout) if body is None else Response(body)

    judge = OpenAIJudge(url=URL, model=MODEL, opener=proxied, retry=Retry(pause=pauses.append))
    assert [v.column for v in judge.judge(BRIEF, ROWS, {}).verdicts] == ["name"]
    assert pauses == [5.0, 10.0]


def test_a_body_that_is_never_json_fails_after_the_last_try() -> None:
    pauses = list[float]()

    def garbled(_request: urllib.request.Request, timeout: int) -> Response:
        assert timeout > 0
        return Response(b"<html>gateway</html>")

    retry = Retry(retries=1, pause=pauses.append)
    judge = OpenAIJudge(url=URL, model=MODEL, opener=garbled, retry=retry)
    with pytest.raises(ClassifyError, match=r"failed: JSONDecodeError$"):
        judge.judge(BRIEF, ROWS, {})
    assert pauses == [5.0]


class _CutShort(Response):
    def read(self) -> bytes:
        partial = b"{"
        raise http.client.IncompleteRead(partial, 200)


def test_an_answer_the_connection_cuts_short_is_tried_again() -> None:
    pauses = list[float]()
    calls = iter([_CutShort(b"")])

    def flaky(request: urllib.request.Request, timeout: int) -> Response:
        return next(calls, None) or Llm()(request, timeout)

    judge = OpenAIJudge(url=URL, model=MODEL, opener=flaky, retry=Retry(pause=pauses.append))
    assert [v.column for v in judge.judge(BRIEF, ROWS, {}).verdicts] == ["name"]
    assert pauses == [5.0]


class _Busy(urllib.error.HTTPError):
    shut = False

    def close(self) -> None:
        self.shut = True


def test_an_error_response_is_closed_before_the_wait() -> None:
    busy = _Busy(f"{URL}/chat/completions", 503, "busy", Message(), None)
    _judge(Llm(fails=[busy]), pauses=[]).judge(BRIEF, ROWS, {})
    assert busy.shut


def test_a_model_that_reasons_first_gets_no_answer_cap() -> None:
    llm = Llm()
    OpenAIJudge(url=URL, model=MODEL, opener=llm, cap_answers=False).judge(BRIEF, ROWS, {})
    assert "max_completion_tokens" not in json.loads(llm.bodies[0])
    assert ModelEntry(name="llm", kind="openai", cap_answers=False).cap_answers is False


def _example(content: str) -> object:
    asked = json.loads(content)["explain"]
    return {"example": f"  Jordan Example ({asked['kind']} in {asked['column']}{asked['path']})  "}


def test_the_judge_writes_an_example_from_the_rows_without_copying_them() -> None:
    llm = Llm(answer=_example)
    judge = _judge(llm)
    assert isinstance(judge, Explainer)
    written = judge.example(BRIEF, ROWS, "profile", "$.email", Judged.EMAIL)
    assert written == "Jordan Example (email in profile$.email)"
    (sent,) = llm.bodies
    body = json.loads(sent)
    assert body["max_completion_tokens"] == 512 + 2000
    system = body["messages"][0]["content"]
    assert "Never copy" in system
    assert re.search(r"\bexample\.com\b", system)
    question = json.loads(body["messages"][1]["content"])
    assert question["rows"] == ROWS
    assert question["explain"] == {"column": "profile", "path": "$.email", "kind": "email"}
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["example"] == {"type": "string", "maxLength": 2000}
    assert schema["additionalProperties"] is False


def test_an_example_without_a_path_or_a_cap() -> None:
    llm = Llm(answer=_example)
    judge = OpenAIJudge(url=URL, model=MODEL, opener=llm, cap_answers=False)
    assert judge.example(BRIEF, ROWS, "name", None, Judged.PERSON) == (
        "Jordan Example (person in name)"
    )
    body = json.loads(llm.bodies[0])
    assert "max_completion_tokens" not in body
    assert json.loads(body["messages"][1]["content"])["explain"]["path"] == ""


def test_a_long_example_is_cut_to_the_surveys_limit() -> None:
    llm = Llm(answer=lambda _: {"example": "x" * 3000})
    written = _judge(llm).example(BRIEF, ROWS, "name", None, Judged.NONE)
    assert written == "x" * 2000


@pytest.mark.parametrize(
    "llm",
    [
        Llm(answer=lambda _: "not json"),
        Llm(answer=lambda _: {"example": "   "}),
        Llm(answer=lambda _: {"example": 7}),
        Llm(raw={"choices": [{"message": {"content": None}}]}),
    ],
)
def test_an_example_that_cant_be_read_is_none(llm: Llm) -> None:
    assert _judge(llm).example(BRIEF, ROWS, "name", None, Judged.PERSON) is None


def test_a_failed_example_request_never_repeats_values() -> None:
    llm = Llm(fail=OSError("refused: Pat Lee"))
    with pytest.raises(ClassifyError, match=r"failed: OSError$") as caught:
        _judge(llm).example(BRIEF, ROWS, "name", None, Judged.PERSON)
    assert "Pat" not in str(caught.value)


# Hooks


def test_the_judge_says_which_columns_a_hook_rewrites() -> None:
    llm = Llm(answer=lambda _: {"columns": ["crm.contacts.email", "crm.nowhere.x", 3]})
    judge = _judge(llm)
    assert isinstance(judge, HookReader)
    script = "CALL scrub_contacts()"
    columns = ["crm.contacts.email", "crm.contacts.name"]
    assert judge.hook_writes(script, columns) == ("crm.contacts.email",)
    body = json.loads(llm.bodies[0])
    assert body["max_completion_tokens"] == 512 + 2 * 64
    assert "Choose only from the columns listed" in body["messages"][0]["content"]
    assert json.loads(body["messages"][1]["content"]) == {"script": script, "columns": columns}
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["columns"]["items"]["enum"] == columns
    uncapped = Llm(answer=lambda _: {"columns": []})
    reader = OpenAIJudge(url=URL, model=MODEL, opener=uncapped, cap_answers=False)
    assert reader.hook_writes(script, columns) == ()
    assert "max_completion_tokens" not in json.loads(uncapped.bodies[0])


@pytest.mark.parametrize(
    "llm",
    [
        Llm(answer=lambda _: "not json"),
        Llm(answer=lambda _: {"columns": "crm.contacts.email"}),
        Llm(raw={"choices": []}),
    ],
)
def test_a_hook_answer_that_cant_be_read_is_none(llm: Llm) -> None:
    assert _judge(llm).hook_writes("CALL scrub()", ["crm.contacts.email"]) is None


# Plans


PLAN_SCHEMA: dict[str, JsonValue] = {"type": "object", "properties": {"reply": {"type": "string"}}}


def test_the_judge_plans_under_the_prompt_and_schema_it_is_given() -> None:
    llm = Llm(answer=lambda question: {"reply": f"read {question}", "steps": []})
    judge = _judge(llm)
    assert isinstance(judge, Planner)
    answer = judge.plan("You plan.", '{"request": "fake the names"}', PLAN_SCHEMA)
    assert answer == {"reply": 'read {"request": "fake the names"}', "steps": []}
    (sent,) = llm.bodies
    body = json.loads(sent)
    assert (body["model"], body["temperature"], body["max_completion_tokens"]) == (MODEL, 0, 8192)
    assert body["messages"] == [
        {"role": "system", "content": "You plan."},
        {"role": "user", "content": '{"request": "fake the names"}'},
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "plan", "strict": False, "schema": PLAN_SCHEMA},
    }


def test_a_plan_that_isnt_json_is_none_and_a_reasoning_model_gets_no_cap() -> None:
    llm = Llm(answer=lambda _: "not json")
    judge = OpenAIJudge(url=URL, model=MODEL, opener=llm, cap_answers=False)
    assert judge.plan("You plan.", "{}", PLAN_SCHEMA) is None
    assert "max_completion_tokens" not in json.loads(llm.bodies[0])


def test_a_failed_plan_never_repeats_the_request() -> None:
    llm = Llm(fail=OSError("refused: fake Pat Lee"))
    with pytest.raises(ClassifyError, match=r"failed: OSError$") as caught:
        _judge(llm).plan("You plan.", "fake Pat Lee", PLAN_SCHEMA)
    assert "Pat" not in str(caught.value)
