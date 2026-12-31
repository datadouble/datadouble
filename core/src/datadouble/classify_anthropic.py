# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``anthropic`` judge: a Claude model behind the Claude API (decision 432).

The machine's operator lists it with the ``model`` and the ``key`` to send:

.. code-block:: yaml

    - name: claude
      kind: anthropic
      model: claude-opus-5-5
      key:
        env: ANTHROPIC_API_KEY

It asks what the ``openai`` judge asks (:mod:`datadouble.judge_questions`),
through ``POST /v1/messages``. ``url`` names another server that speaks the
same API, such as a gateway; without it, calls go to Anthropic, so an
operator lists the entry only where that endpoint is inside the boundary.

The answer follows a JSON schema (``output_config.format``). That schema can't
bound a number or a text, so :func:`datadouble.classify.judged` does, as it
does for every judge. An answer the model refuses, or doesn't finish, is
unreadable, which is never the same as finding nothing personal.
"""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from pydantic import JsonValue

from datadouble import progress
from datadouble.classify import (
    Brief,
    ClassifyError,
    Judge,
    Judged,
    Judgement,
    ModelEntry,
    ModelSettingsError,
    Opener,
    Retry,
    Row,
    http_request,
    judged,
    parsed,
)
from datadouble.judge_questions import (
    EXAMPLE_LENGTH,
    EXAMPLE_PROMPT,
    HOOK_PROMPT,
    PLAN_TOKENS,
    PROMPT,
    TOKENS_PER_ENTRY,
    TOKENS_SPARE,
    example_question,
    example_schema,
    field_of,
    hook_question,
    hook_schema,
    max_tokens,
    parsed_example,
    parsed_hook,
    question,
    verdict_schema,
)
from datadouble.runtime import ContainerRuntime
from datadouble.secrets import SecretError, resolve_secret

URL: Final = "https://api.anthropic.com/v1"
"""Where the Claude API is."""

_VERSION: Final = "2026-10-21"
"""The API version every request names."""

_TIMEOUT = 120
"""Seconds without a word before a call counts as lost; the API sends pings while it works."""

_THINKING_TOKENS = 16_000
"""Room to think before an answer, which counts against a call's ``max_tokens``."""

_UNSUPPORTED = frozenset({"minimum", "maximum", "maxLength"})
"""The JSON schema keywords the API refuses in an answer's format, or doesn't enforce."""

_LONGEST = 64_000
"""The most tokens any call asks for, which every current model allows."""

_UNANSWERED: Final = {
    "refusal": "the model declined to answer",
    "max_tokens": "the model's answer was cut off",
    "model_context_window_exceeded": "the question left no room for an answer",
}
"""What the stop reasons a call can expect mean; only ``end_turn`` gives a whole answer."""

_PLAN_FORMAT = """
Answer with one JSON object that follows this JSON schema, and nothing around it:
"""


def _format(schema: Mapping[str, object]) -> dict[str, object]:
    """The answer format for ``schema``, without the keywords the API refuses."""
    kept: object = json.loads(
        json.dumps(schema),
        object_hook=lambda each: {k: v for k, v in each.items() if k not in _UNSUPPORTED},
    )
    return {"type": "json_schema", "schema": kept}


@dataclass(frozen=True, slots=True)
class _Reply:
    """A message put back together from its stream: its text, and why it stopped."""

    text: str
    stop: str


def _reply(body: bytes) -> _Reply:
    """The message in a stream of server-sent events; ``ValueError`` when it isn't whole.

    A stream that ends early, or carries the API's own error, is worth another
    try, as a body that isn't JSON is.
    """
    text: list[str] = []
    stop = ""
    for line in body.decode().splitlines():
        if not line.startswith("data:"):
            continue
        event: object = json.loads(line.removeprefix("data:"))
        delta = field_of(event, "delta")
        match field_of(event, "type"):
            case "content_block_delta" if field_of(delta, "type") == "text_delta":
                text.append(str(field_of(delta, "text")))
            case "message_delta":
                stop = str(field_of(delta, "stop_reason"))
            case "message_stop":
                return _Reply("".join(text), stop)
            case _:
                pass
    message = "the stream ended before its message did"
    raise ValueError(message)


@dataclass(slots=True)
class AnthropicJudge:
    """``POST /messages`` on the Claude API, one table a call."""

    model: str
    key: str = field(repr=False)
    url: str = URL
    timeout: int = _TIMEOUT
    opener: Opener = field(default_factory=lambda: urllib.request.urlopen)
    retry: Retry = field(default_factory=Retry)

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.key, "anthropic-version": _VERSION}

    def check(self) -> None:
        """Make sure the key works and the API serves the model, before any row is sent."""
        named = urllib.parse.quote(self.model, safe="")
        request = http_request(f"{self.url.rstrip('/')}/models/{named}", headers=self._headers())
        try:
            self.retry.send(self.opener, request, 30, "asking for the model", parsed)
        except urllib.error.HTTPError as error:
            refused = {
                http.client.UNAUTHORIZED: f"{self.url} refused the key",
                http.client.FORBIDDEN: f"{self.url} refused the key",
                http.client.NOT_FOUND: (
                    f"{self.url} doesn't serve the model {self.model} to this key"
                ),
            }.get(error.code)
            if refused is None:
                raise self._failed(error) from error
            raise ModelSettingsError(refused) from error
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise self._failed(error) from error

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        """Verdicts for the table's columns; a refused or unfinished answer is unreadable."""
        answer = self._ask(
            PROMPT,
            question(brief, rows, more),
            verdict_schema(brief),
            max_tokens(brief),
            f"judging {brief.table}",
        )
        return judged(brief, field_of(answer, "columns"), field_of(answer, "log"))

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        """An invented value like the column's or path's; None if the answer can't be read."""
        return parsed_example(
            self._ask(
                EXAMPLE_PROMPT,
                example_question(brief, rows, column, path, kind),
                example_schema(),
                TOKENS_SPARE + EXAMPLE_LENGTH,
                f"writing an example for {brief.table}",
            )
        )

    def hook_writes(self, sql: str, columns: Sequence[str]) -> tuple[str, ...] | None:
        """Which of ``columns`` the hook's script rewrites; None if the answer can't be read."""
        answer = self._ask(
            HOOK_PROMPT,
            hook_question(sql, columns),
            hook_schema(columns),
            TOKENS_SPARE + TOKENS_PER_ENTRY * len(columns),
            "reading a hook",
        )
        return parsed_hook(answer, columns)

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        """The answer to ``question`` under the system ``prompt``, parsed; None if it isn't JSON.

        A step's body is any object, which an answer's format can't say, so the
        prompt gives the schema and the assistant checks each step.
        """
        asked = f"{prompt}{_PLAN_FORMAT}{json.dumps(schema)}\n"
        return self._ask(asked, question, None, PLAN_TOKENS, "planning")

    def _ask(
        self, prompt: str, content: str, schema: Mapping[str, object] | None, room: int, doing: str
    ) -> object:
        """The JSON the model answers with; None if it refused, ran out of room or wrote other."""
        body: dict[str, object] = {
            "model": self.model,
            "max_tokens": min(_THINKING_TOKENS + room, _LONGEST),
            # Streamed, so a long answer never leaves the connection idle for a network to drop.
            "stream": True,
            "system": prompt,
            "messages": [{"role": "user", "content": content}],
        }
        if schema is not None:
            body["output_config"] = {"format": _format(schema)}
        request = http_request(
            f"{self.url.rstrip('/')}/messages", json.dumps(body).encode(), headers=self._headers()
        )
        try:
            reply = self.retry.send(self.opener, request, self.timeout, doing, _reply)
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise self._failed(error) from error
        if reply.stop != "end_turn":
            why = _UNANSWERED.get(reply.stop, "the model stopped before it finished")
            progress.note(f"{doing}: {why}, so this call says nothing")
            return None
        text = reply.text
        try:
            found: object = json.loads(text[text.find("{") : text.rfind("}") + 1])
        except ValueError:
            return None
        return found

    def _failed(self, error: Exception) -> ClassifyError:
        # Never the request or the answer: either could hold a value.
        said = (
            f"status {error.code}"
            if isinstance(error, urllib.error.HTTPError)
            else type(error).__name__
        )
        return ClassifyError(f"the Claude API at {self.url} failed: {said}")


@contextmanager
def anthropic_judge(
    entry: ModelEntry,
    _runtime: ContainerRuntime | None,
    _owner: Path,
) -> Generator[Judge]:
    """The Claude API, once it says it serves ``entry.model`` to the entry's key."""
    if entry.key is None:
        message = (
            f"model {entry.name!r} is kind anthropic, which needs a key, such as"
            " {env: ANTHROPIC_API_KEY}"
        )
        raise ModelSettingsError(message)
    try:
        key = resolve_secret(entry.key)
    except SecretError as error:
        message = f"model {entry.name!r}: its key can't be read: {error}"
        raise ModelSettingsError(message) from error
    client = AnthropicJudge(model=entry.model, key=key, url=entry.url or URL, retry=Retry.of(entry))
    client.check()
    yield client
