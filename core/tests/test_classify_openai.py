# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``openai`` judge: one table a call, and only kinds come back."""

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import Self

import pytest

from datadouble.classify import (
    Brief,
    BriefColumn,
    ClassifyError,
    Judged,
    ModelEntry,
    ModelSettingsError,
    Verdict,
    load_models,
)
from datadouble.classify_openai import OpenAIJudge, openai_judge
from datadouble.spec import EnvSecret, FileSecret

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
    return OpenAIJudge(url=URL, model=MODEL, key=key, opener=llm, pause=waited.append)


ROWS = [{"id": "1", "name": "Pat Lee", "profile": '{"email": "pat@corp.net"}'}]


def test_the_judge_sends_the_schema_and_rows_and_keeps_kinds() -> None:
    llm = Llm()
    answer = _judge(llm, key="sk-test").judge(BRIEF, ROWS, {"name": ["Robin"]})
    assert answer.verdicts == [Verdict("name", None, Judged.PERSON, 0.9)]
    (sent,) = llm.bodies
    body = json.loads(sent)
    assert (body["model"], body["temperature"]) == (MODEL, 0)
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
    assert llm.keys == ["Bearer sk-test"]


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
    assert pauses == [5.0, 20.0]


def test_a_call_fails_after_three_tries() -> None:
    llm, pauses = Llm(fail=ConnectionResetError()), list[float]()
    with pytest.raises(ClassifyError, match=r"failed: ConnectionResetError$"):
        _judge(llm, pauses=pauses).judge(BRIEF, ROWS, {})
    assert pauses == [5.0, 20.0]


def test_a_refused_request_is_not_tried_again() -> None:
    llm, pauses = Llm(fail=_status(401)), list[float]()
    with pytest.raises(ClassifyError, match=r"failed: HTTPError$"):
        _judge(llm, pauses=pauses).judge(BRIEF, ROWS, {})
    assert pauses == []


def test_an_answer_that_isnt_json_is_not_tried_again() -> None:
    pauses = list[float]()

    def garbled(_request: urllib.request.Request, timeout: int) -> Response:
        assert timeout > 0
        return Response(b"<html>gateway</html>")

    judge = OpenAIJudge(url=URL, model=MODEL, opener=garbled, pause=pauses.append)
    with pytest.raises(ClassifyError, match=r"failed: JSONDecodeError$"):
        judge.judge(BRIEF, ROWS, {})
    assert pauses == []
