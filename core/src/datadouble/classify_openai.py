# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``openai`` judge: a generative model behind an OpenAI-compatible API.

The machine's operator runs the endpoint inside the boundary, such as vLLM or
a proxy that speaks ``/v1/chat/completions``, and lists it with its ``url``,
the ``model`` it serves and, if it wants one, a ``key`` (decision 181):

.. code-block:: yaml

    - name: llm
      kind: openai
      url: https://llm.example.internal/v1
      model: example/Llama-3.3-70B-Instruct
      key:
        env: DATADOUBLE_LLM_KEY

A survey sends it one table per call, up to the entry's ``concurrency``
calls at once: the table's schema, its sampled rows and more values of its
sparse columns (decision 185). The model answers through a JSON schema whose
columns and kinds are enums, with a confidence
for each column or JSON path. Its only free field, the path, must be one
profiling found, so its answer can't carry a value. The binary checks every
verdict (:func:`judged`).

An inquiry can also ask it for an example (:meth:`OpenAIJudge.example`): one
invented value that looks like a column's values, written free of personal
data, to explain a verdict to drivers who never see the real ones. And the
refine session's assistant asks it for a plan (:meth:`OpenAIJudge.plan`):
the API calls a person's request in plain words would make, from the
survey's state alone.
"""

import http.client
import json
import urllib.request
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import JsonValue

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
    items_of,
    max_tokens,
    parsed_example,
    parsed_hook,
    question,
    verdict_schema,
)
from datadouble.runtime import ContainerRuntime
from datadouble.secrets import SecretError, resolve_secret

_TIMEOUT = 600


def _content(raw: object) -> object:
    """The JSON a chat completion's first choice holds, parsed; None if it holds none."""
    choices = items_of(field_of(raw, "choices")) or [None]
    content = field_of(field_of(choices[0], "message"), "content")
    try:
        return json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return None


@dataclass(slots=True)
class OpenAIJudge:
    """``POST /chat/completions`` on an OpenAI-compatible server, one table a call."""

    url: str
    model: str
    key: str | None = None
    timeout: int = _TIMEOUT
    opener: Opener = field(default_factory=lambda: urllib.request.urlopen)
    retry: Retry = field(default_factory=Retry)
    cap_answers: bool = True
    """Send ``max_completion_tokens``; off for a model that reasons before it answers."""

    def _headers(self) -> dict[str, str]:
        return {} if self.key is None else {"Authorization": f"Bearer {self.key}"}

    def served(self) -> tuple[str, ...]:
        """The models the server lists at ``GET /models``."""
        request = http_request(f"{self.url.rstrip('/')}/models", headers=self._headers())
        try:
            with self.opener(request, timeout=30) as response:
                raw: object = json.loads(response.read())
        except (OSError, ValueError, http.client.HTTPException) as error:
            message = f"the model server at {self.url} didn't answer: {type(error).__name__}"
            raise ClassifyError(message) from error
        ids = [field_of(item, "id") for item in items_of(field_of(raw, "data")) or []]
        return tuple(i for i in ids if isinstance(i, str))

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        """Verdicts for the table's columns; an answer that isn't JSON is unreadable."""
        cap = {"max_completion_tokens": max_tokens(brief)} if self.cap_answers else {}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **cap,
                "messages": [
                    {"role": "system", "content": PROMPT},
                    {"role": "user", "content": question(brief, rows, more)},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "verdicts",
                        "strict": True,
                        "schema": verdict_schema(brief),
                    },
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        parsed = _content(self._send(request, f"judging {brief.table}"))
        return judged(brief, field_of(parsed, "columns"), field_of(parsed, "log"))

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        """An invented value like the column's or path's; None if the answer can't be read."""
        cap = {"max_completion_tokens": TOKENS_SPARE + EXAMPLE_LENGTH} if self.cap_answers else {}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **cap,
                "messages": [
                    {"role": "system", "content": EXAMPLE_PROMPT},
                    {
                        "role": "user",
                        "content": example_question(brief, rows, column, path, kind),
                    },
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "example", "strict": True, "schema": example_schema()},
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        parsed = _content(self._send(request, f"judging {brief.table}"))
        return parsed_example(parsed)

    def hook_writes(self, sql: str, columns: Sequence[str]) -> tuple[str, ...] | None:
        """Which of ``columns`` the hook's script rewrites; None if the answer can't be read."""
        cap = {"max_completion_tokens": TOKENS_SPARE + TOKENS_PER_ENTRY * len(columns)}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **(cap if self.cap_answers else {}),
                "messages": [
                    {"role": "system", "content": HOOK_PROMPT},
                    {
                        "role": "user",
                        "content": hook_question(sql, columns),
                    },
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "rewrites",
                        "strict": True,
                        "schema": hook_schema(columns),
                    },
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        return parsed_hook(_content(self._send(request, "a hook")), columns)

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        """The answer to ``question`` under the system ``prompt``, through ``schema``, parsed.

        The refine session's assistant plans with it (:mod:`datadouble.survey.assistant`).
        None for an answer that isn't JSON.
        """
        cap = {"max_completion_tokens": PLAN_TOKENS} if self.cap_answers else {}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **cap,
                "messages": [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": question},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "plan", "strict": False, "schema": schema},
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        return _content(self._send(request, "planning"))

    def _send(self, request: urllib.request.Request, doing: str) -> object:
        """The parsed answer; :class:`Retry` tries a call that fails in transit again."""
        try:
            return self.retry.send(self.opener, request, self.timeout, doing, parsed)
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise self._failed(error) from error

    def _failed(self, error: Exception) -> ClassifyError:
        # Never the request or the answer: either could hold a value.
        return ClassifyError(f"the model server at {self.url} failed: {type(error).__name__}")


@contextmanager
def openai_judge(
    entry: ModelEntry,
    _runtime: ContainerRuntime | None,
    _owner: Path,
) -> Generator[Judge]:
    """The endpoint ``entry.url``, once it says it serves ``entry.model``.

    The machine's operator runs the server, so the runtime and directory go unused.
    """
    if entry.url is None:
        message = (
            f"model {entry.name!r} is kind openai, which needs the url of the server that"
            " runs it, such as https://llm.example.internal/v1"
        )
        raise ModelSettingsError(message)
    try:
        key = None if entry.key is None else resolve_secret(entry.key)
    except SecretError as error:
        message = f"model {entry.name!r}: its key can't be read: {error}"
        raise ModelSettingsError(message) from error
    client = OpenAIJudge(
        url=entry.url,
        model=entry.model,
        key=key,
        retry=Retry.of(entry),
        cap_answers=entry.cap_answers,
    )
    served = client.served()
    if entry.model not in served:
        listed = ", ".join(served) or "none"
        message = (
            f"model {entry.name!r} names {entry.model}, but the server at {entry.url} serves"
            f" {listed}; give the entry the model the server lists"
        )
        raise ModelSettingsError(message)
    yield client
