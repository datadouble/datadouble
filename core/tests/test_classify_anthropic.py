# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``anthropic`` judge: the same questions as any judge, through the Claude API."""

import io
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import Message
from importlib.metadata import entry_points
from pathlib import Path
from typing import Self

import pytest

from datadouble import progress
from datadouble.classify import (
    JUDGES,
    Brief,
    BriefColumn,
    ClassifyError,
    Explainer,
    HookReader,
    Judged,
    ModelEntry,
    ModelSettingsError,
    Retry,
)
from datadouble.classify_anthropic import URL, AnthropicJudge, anthropic_judge
from datadouble.judge_questions import PROMPT
from datadouble.spec import EnvSecret
from datadouble.survey.assistant import Planner

MODEL = "claude-opus-5-5"
KEY = "invented-key"
BRIEF = Brief(
    table="crm.contacts",
    columns=(BriefColumn(name="name", type="varchar(40)", nullable=True),),
    primary_key=(),
    references=(),
)
VERDICT = {"column": "name", "path": "", "kind": "person", "confidence": 0.9, "reason": "Names"}


@dataclass
class Response:
    body: bytes

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def stream(*events: Mapping[str, object]) -> bytes:
    """Server-sent events, as the API streams a message."""
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def says(answer: object, stop: str = "end_turn") -> bytes:
    """A message that thinks first, as the models do, and then answers with JSON, in two parts."""
    text = answer if isinstance(answer, str) else json.dumps(answer)
    parts = [text[:7], text[7:]]
    return stream(
        {"type": "message_start", "message": {"content": []}},
        {"type": "ping"},
        {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "{"}},
        *(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": part}}
            for part in parts
        ),
        {"type": "message_delta", "delta": {"stop_reason": stop}},
        {"type": "message_stop"},
    )


def status(code: int) -> urllib.error.HTTPError:
    body = io.BytesIO(b'{"error": {"message": "rows[0]: Ann Example"}}')
    return urllib.error.HTTPError(URL, code, "said Ann Example", Message(), body)


@dataclass
class Claude:
    """The Claude API: answers each request with the next of ``answers``."""

    answers: list[object]
    requests: list[urllib.request.Request] = field(default_factory=list[urllib.request.Request])

    def __call__(self, request: urllib.request.Request, timeout: int) -> Response:
        assert timeout > 0
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    def body(self) -> dict[str, object]:
        sent = self.requests[-1].data
        assert isinstance(sent, bytes)
        found: dict[str, object] = json.loads(sent)
        return found


def judge(claude: Claude) -> AnthropicJudge:
    return AnthropicJudge(MODEL, KEY, opener=claude, retry=Retry(pause=lambda _: None))


@pytest.mark.parametrize("log", [True, False])
def test_the_answer_says_whether_the_table_is_a_log(log: bool) -> None:
    claude = Claude([says({"log": log, "columns": [VERDICT]})])
    assert judge(claude).judge(BRIEF, [], {}).log is log


def test_a_table_is_judged_through_the_messages_api() -> None:
    claude = Claude([says({"columns": [VERDICT]})])
    answer = judge(claude).judge(BRIEF, [{"name": "Ann Example"}], {})
    assert [(v.column, v.kind, v.reason) for v in answer.verdicts] == [
        ("name", Judged.PERSON, "Names")
    ]
    request = claude.requests[0]
    assert request.full_url == f"{URL}/messages"
    assert request.get_header("X-api-key") == KEY
    assert request.get_header("Anthropic-version") == "2026-10-21"
    body = claude.body()
    assert (body["model"], body["system"]) == (MODEL, PROMPT)
    # Current models refuse sampling settings, and the format takes no bounds.
    assert "temperature" not in body
    assert body["stream"] is True
    schema = json.dumps(body["output_config"])
    assert '"json_schema"' in schema
    assert not any(word in schema for word in ("minimum", "maximum", "maxLength"))


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "something_new"])
def test_an_answer_refused_or_cut_off_is_unreadable_and_says_so(stop: str) -> None:
    stream = io.StringIO()
    with progress.reporting(progress.Reporter(stream)):
        answer = judge(Claude([says({"columns": [VERDICT]}, stop)])).judge(BRIEF, [], {})
    assert answer.unreadable
    assert "judging crm.contacts: the model" in stream.getvalue()


def test_an_answer_that_isnt_json_is_unreadable() -> None:
    assert judge(Claude([says("I can't say.")])).judge(BRIEF, [], {}).unreadable


def test_an_answer_with_no_verdict_in_it_is_unreadable() -> None:
    stranger = {**VERDICT, "column": "nobody"}
    for found in ([], [stranger], ["name"]):
        assert judge(Claude([says({"columns": found})])).judge(BRIEF, [], {}).unreadable


def test_a_stream_cut_short_or_carrying_an_error_is_asked_again() -> None:
    short = stream({"type": "message_start"})
    failed = stream({"type": "error", "error": {"type": "overloaded_error"}})
    claude = Claude([short, failed, says({"columns": [VERDICT]})])
    assert len(judge(claude).judge(BRIEF, [], {}).verdicts) == 1


def test_it_writes_examples_reads_hooks_and_plans() -> None:
    claude = Claude([says({"example": " Nora Field "})])
    client = judge(claude)
    assert isinstance(client, Explainer)
    assert client.example(BRIEF, [], "name", None, Judged.PERSON) == "Nora Field"
    claude.answers = [says({"columns": ["a.b", "a.z", "a.b"]})]
    assert isinstance(client, HookReader)
    assert client.hook_writes("CALL tidy()", ["a.b", "a.c"]) == ("a.b",)
    # A plan's steps hold any object, which a format can't say, so the prompt gives the schema.
    claude.answers = [says('```json\n{"reply": "Done", "steps": []}\n```')]
    assert isinstance(client, Planner)
    assert client.plan("You plan.", "Keep it", {"type": "object"}) == {"reply": "Done", "steps": []}
    body = claude.body()
    assert "output_config" not in body
    assert str(body["system"]).startswith("You plan.")
    assert '{"type": "object"}' in str(body["system"])


def test_an_overloaded_api_is_asked_again_and_an_error_never_quotes_it() -> None:
    claude = Claude([status(529), status(429), says({"columns": [VERDICT]})])
    assert len(judge(claude).judge(BRIEF, [], {}).verdicts) == 1
    with pytest.raises(ClassifyError, match="failed: status 400") as refused:
        judge(Claude([status(400)])).judge(BRIEF, [{"name": "Ann Example"}], {})
    assert "Ann" not in str(refused.value)
    assert KEY not in repr(judge(claude))


def entry(**more: object) -> ModelEntry:
    given = {"name": "claude", "kind": "anthropic", "model": MODEL, "retries": 0, **more}
    return ModelEntry.model_validate(given)


def test_the_entry_is_checked_before_any_row_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = EnvSecret(env="CLAUDE_KEY")
    with (
        pytest.raises(ModelSettingsError, match="needs a key"),
        anthropic_judge(entry(), None, tmp_path),
    ):
        pass
    monkeypatch.delenv("CLAUDE_KEY", raising=False)
    with (
        pytest.raises(ModelSettingsError, match="its key can't be read"),
        anthropic_judge(entry(key=key), None, tmp_path),
    ):
        pass
    monkeypatch.setenv("CLAUDE_KEY", KEY)
    claude = Claude([{"id": MODEL}, status(404), status(401), status(400), OSError("down")])
    monkeypatch.setattr(urllib.request, "urlopen", claude)
    with anthropic_judge(entry(key=key), None, tmp_path) as client:
        assert isinstance(client, AnthropicJudge)
    assert claude.requests[0].full_url == f"{URL}/models/{MODEL}"
    gateway = entry(key=key, url="https://gateway.example.com/v1/")
    with (
        pytest.raises(ModelSettingsError, match="doesn't serve the model"),
        anthropic_judge(gateway, None, tmp_path),
    ):
        pass
    assert claude.requests[1].full_url == f"https://gateway.example.com/v1/models/{MODEL}"
    with (
        pytest.raises(ModelSettingsError, match="refused the key"),
        anthropic_judge(entry(key=key), None, tmp_path),
    ):
        pass
    for said in ("status 400", "OSError"):
        with (
            pytest.raises(ClassifyError, match=said),
            anthropic_judge(entry(key=key), None, tmp_path),
        ):
            pass


def test_it_is_installed_as_a_judge() -> None:
    assert "anthropic" in JUDGES
    (found,) = entry_points(group="datadouble.classifiers", name="anthropic")
    assert found.load() is anthropic_judge
