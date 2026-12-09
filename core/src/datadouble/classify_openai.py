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

``discover`` sends it one table per call, up to the entry's ``concurrency``
calls at once: the table's schema, its sampled rows and more values of its
sparse columns (decision 185). The model answers through a JSON schema whose
columns and kinds are enums, with a confidence
for each column or JSON path. Its only free field, the path, must be one
discover found, so its answer can't carry a value. The binary checks every
verdict (:func:`judged`).
"""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from datadouble.classify import (
    Brief,
    ClassifyError,
    Judge,
    Judged,
    Judgement,
    ModelEntry,
    ModelSettingsError,
    Opener,
    Row,
    http_request,
    judged,
)
from datadouble.runtime import ContainerRuntime
from datadouble.secrets import SecretError, resolve_secret

_TIMEOUT = 600
_PAUSES = (5.0, 20.0)
"""Seconds to wait before the second and third tries of a call that failed in transit."""
_RETRIED_STATUS = frozenset({408, 429, 500, 502, 503, 504})


def _transient(error: OSError) -> bool:
    """A failure worth another try: the connection, a timeout, or a busy or broken server.

    Any other HTTP status (a refused key, a bad request) fails the same way again.
    """
    if isinstance(error, urllib.error.HTTPError):
        return error.code in _RETRIED_STATUS
    return True


_PROMPT = """\
You review a table from a database to find which columns hold personal data:
data about a living person that could identify them, alone or with other
columns. You get the table's schema, a sample of its rows and, for columns
that were mostly empty in the sample, more of their values.

Judge every column, from its name, its type and its values together. For a
JSON column, also judge each of the JSON paths listed for it. Give each one
kind:

- person: a person's name, or a username or handle that names a person.
- email, phone_number, address (a street address or part of one),
  national_id (such as a social security number), payment_card,
  date_of_birth, ip_address.
- credential: a password, password hash, token, secret or API key.
- free_text: prose, such as notes or messages, with personal data inside it.
- location: a city, county, state, region or country on its own.
- none: nothing personal, such as codes, amounts, dates of events, flags,
  product or place names, and businesses not named after a person.

A business named after people, such as a law firm named for its partners,
is person. Judge by what the column holds in general, not by one odd value.
Give a confidence from 0 to 1. Use an empty path for the column itself.
"""


def _schema(brief: Brief) -> dict[str, object]:
    verdict = {
        "type": "object",
        "properties": {
            "column": {"type": "string", "enum": [c.name for c in brief.columns]},
            "path": {"type": "string"},
            "kind": {"type": "string", "enum": [k.value for k in Judged]},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["column", "path", "kind", "confidence"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"columns": {"type": "array", "items": verdict}},
        "required": ["columns"],
        "additionalProperties": False,
    }


def _question(brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]) -> str:
    table = {
        "table": brief.table,
        "primary_key": list(brief.primary_key),
        "references": list(brief.references),
        "columns": [
            {"name": c.name, "type": c.type, "nullable": c.nullable, "json_paths": list(c.paths)}
            for c in brief.columns
        ],
        "rows": [dict(row) for row in rows],
        "more_values_of_sparse_columns": {name: list(values) for name, values in more.items()},
    }
    return json.dumps(table, ensure_ascii=False)


_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_LIST: TypeAdapter[list[object]] = TypeAdapter(list[object])


def _field(raw: object, key: str) -> object:
    try:
        return _OBJECT.validate_python(raw, strict=True).get(key)
    except ValidationError:
        return None


def _items(raw: object) -> list[object] | None:
    try:
        return _LIST.validate_python(raw, strict=True)
    except ValidationError:
        return None


@dataclass(slots=True)
class OpenAIJudge:
    """``POST /chat/completions`` on an OpenAI-compatible server, one table a call."""

    url: str
    model: str
    key: str | None = None
    timeout: int = _TIMEOUT
    opener: Opener = field(default_factory=lambda: urllib.request.urlopen)
    pause: Callable[[float], None] = time.sleep

    def _headers(self) -> dict[str, str]:
        return {} if self.key is None else {"Authorization": f"Bearer {self.key}"}

    def served(self) -> tuple[str, ...]:
        """The models the server lists at ``GET /models``."""
        request = http_request(f"{self.url.rstrip('/')}/models", headers=self._headers())
        try:
            with self.opener(request, timeout=30) as response:
                raw: object = json.loads(response.read())
        except (OSError, ValueError) as error:
            message = f"the model server at {self.url} didn't answer: {type(error).__name__}"
            raise ClassifyError(message) from error
        ids = [_field(item, "id") for item in _items(_field(raw, "data")) or []]
        return tuple(i for i in ids if isinstance(i, str))

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        """Verdicts for the table's columns; an answer that isn't JSON is unreadable."""
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": _PROMPT},
                    {"role": "user", "content": _question(brief, rows, more)},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "verdicts", "strict": True, "schema": _schema(brief)},
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        raw = self._send(request)
        choices = _items(_field(raw, "choices")) or [None]
        content = _field(_field(choices[0], "message"), "content")
        try:
            parsed: object = json.loads(content) if isinstance(content, str) else None
        except ValueError:
            parsed = None
        return judged(brief, _field(parsed, "columns"))

    def _send(self, request: urllib.request.Request) -> object:
        """The parsed answer, after up to three tries when the call fails in transit.

        A proxy that drops one connection in a long run shouldn't end the run's judging,
        so a connection error, a timeout, or status 408, 429 or 5xx is tried again after
        5 and then 20 seconds. Anything else fails at once.
        """
        pauses = list(_PAUSES)
        while True:
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    return json.loads(response.read())
            except OSError as error:
                if not pauses or not _transient(error):
                    raise self._failed(error) from error
                self.pause(pauses.pop(0))
            except ValueError as error:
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
    client = OpenAIJudge(url=entry.url, model=entry.model, key=key)
    served = client.served()
    if entry.model not in served:
        listed = ", ".join(served) or "none"
        message = (
            f"model {entry.name!r} names {entry.model}, but the server at {entry.url} serves"
            f" {listed}; give the entry the model the server lists"
        )
        raise ModelSettingsError(message)
    yield client
