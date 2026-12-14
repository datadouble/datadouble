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

from pydantic import JsonValue, TypeAdapter, ValidationError

from datadouble.classify import (
    REASON_LENGTH,
    Brief,
    BriefColumn,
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
)
from datadouble.runtime import ContainerRuntime
from datadouble.secrets import SecretError, resolve_secret

_TIMEOUT = 600


_PROMPT = """\
You review a table from a database to find which columns hold personal data:
data about a living person that could identify them, alone or with other
columns. You get the table's schema, a sample of its rows and, for columns
that were mostly empty in the sample, more of their values.

Judge every column, from its name, its type and its values together. Some
columns also have a label, a description or the values they allow, as the
database records them: use those too. For a JSON column, also judge each of
the JSON paths listed for it. Give each one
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

Give a reason: one short sentence, in your own words, on what in the
column's name, type or values shows its kind, such as "Values are addresses
at many domains" or "Codes from a short fixed list". People read it beside
the verdict without seeing the data, so never quote a value from the rows,
or any part of one.
"""


_EXAMPLE_PROMPT = """\
You help people decide how to anonymize a database column without letting
them see its real values. You get the table's schema, a sample of its rows,
the column (and, for a JSON column, the JSON path inside it) to explain, and
the kind of personal data it was judged to hold.

Write one invented example of a value that column or path could hold: the
same format, length, language and kind of content as the real values, so a
reader can see what the verdict is about. Invent every part of it. Never copy
a value from the rows, or any part of one: not a name, an email address, a
phone number, an address, an identifier or a phrase. Use made-up names, and
example.com for email addresses and 555 numbers for phone numbers. If the
values hold no personal data, write an example that holds none either.
"""

_HOOK_PROMPT = """\
You read a SQL script that runs against a copy of a database after its
personal data has been anonymized. A parser could not read the script, so
you tell which columns it rewrites: columns whose values in rows already in
the table it changes, directly or through code it calls or runs. Inserting
or deleting rows rewrites no column. Choose only from the columns listed,
and give none if it rewrites none of them.
"""

_EXAMPLE_LENGTH = 2000
"""The longest example kept, in characters; the survey's limit."""


def _example_schema() -> dict[str, object]:
    return {
        "type": "object",
        "properties": {"example": {"type": "string", "maxLength": _EXAMPLE_LENGTH}},
        "required": ["example"],
        "additionalProperties": False,
    }


def _schema(brief: Brief) -> dict[str, object]:
    verdict = {
        "type": "object",
        "properties": {
            "column": {"type": "string", "enum": [c.name for c in brief.columns]},
            "path": {"type": "string"},
            "kind": {"type": "string", "enum": [k.value for k in Judged]},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "reason": {"type": "string", "maxLength": REASON_LENGTH},
        },
        "required": ["column", "path", "kind", "confidence", "reason"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"columns": {"type": "array", "items": verdict}},
        "required": ["columns"],
        "additionalProperties": False,
    }


_TOKENS_PER_ENTRY = 64
"""Room for one entry, such as a column a hook rewrites, about twice what one takes, so a long
answer is never cut short."""
_TOKENS_PER_VERDICT = 128
"""Room for one verdict and its reason, about twice what one takes."""
_TOKENS_SPARE = 512


def _max_tokens(brief: Brief) -> int:
    """The longest answer the brief needs, so a model that runs on stops (#279)."""
    entries = sum(1 + len(c.paths) for c in brief.columns)
    return _TOKENS_SPARE + _TOKENS_PER_VERDICT * entries


def _column(column: BriefColumn) -> dict[str, object]:
    """A column of the brief, with its notes only when the engine recorded any."""
    found: dict[str, object] = {
        "name": column.name,
        "type": column.type,
        "nullable": column.nullable,
        "json_paths": list(column.paths),
    }
    if column.label is not None:
        found["label"] = column.label
    if column.description is not None:
        found["description"] = column.description
    if column.values:
        found["allowed_values"] = list(column.values)
    return found


def _question(brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]) -> str:
    table = {
        "table": brief.table,
        "primary_key": list(brief.primary_key),
        "references": list(brief.references),
        "columns": [_column(c) for c in brief.columns],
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


def _content(raw: object) -> object:
    """The JSON a chat completion's first choice holds, parsed; None if it holds none."""
    choices = _items(_field(raw, "choices")) or [None]
    content = _field(_field(choices[0], "message"), "content")
    try:
        return json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return None


_PLAN_TOKENS = 8192
"""The longest plan, in tokens: room for a reply and many steps."""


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
        ids = [_field(item, "id") for item in _items(_field(raw, "data")) or []]
        return tuple(i for i in ids if isinstance(i, str))

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        """Verdicts for the table's columns; an answer that isn't JSON is unreadable."""
        cap = {"max_completion_tokens": _max_tokens(brief)} if self.cap_answers else {}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **cap,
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
        parsed = _content(self._send(request, f"judging {brief.table}"))
        return judged(brief, _field(parsed, "columns"))

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        """An invented value like the column's or path's; None if the answer can't be read."""
        question = json.loads(_question(brief, rows, {}))
        question["explain"] = {"column": column, "path": path or "", "kind": kind.value}
        cap = {"max_completion_tokens": _TOKENS_SPARE + _EXAMPLE_LENGTH} if self.cap_answers else {}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **cap,
                "messages": [
                    {"role": "system", "content": _EXAMPLE_PROMPT},
                    {"role": "user", "content": json.dumps(question, ensure_ascii=False)},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "example", "strict": True, "schema": _example_schema()},
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        parsed = _content(self._send(request, f"judging {brief.table}"))
        example = _field(parsed, "example")
        if not isinstance(example, str) or not example.strip():
            return None
        return example.strip()[:_EXAMPLE_LENGTH]

    def hook_writes(self, sql: str, columns: Sequence[str]) -> tuple[str, ...] | None:
        """Which of ``columns`` the hook's script rewrites; None if the answer can't be read."""
        schema = {
            "type": "object",
            "properties": {
                "columns": {"type": "array", "items": {"type": "string", "enum": list(columns)}}
            },
            "required": ["columns"],
            "additionalProperties": False,
        }
        cap = {"max_completion_tokens": _TOKENS_SPARE + _TOKENS_PER_ENTRY * len(columns)}
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                **(cap if self.cap_answers else {}),
                "messages": [
                    {"role": "system", "content": _HOOK_PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps({"script": sql, "columns": list(columns)}),
                    },
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "rewrites", "strict": True, "schema": schema},
                },
            }
        ).encode()
        request = http_request(
            f"{self.url.rstrip('/')}/chat/completions", body, headers=self._headers()
        )
        raw = self._send(request, "a hook")
        choices = _items(_field(raw, "choices")) or [None]
        content = _field(_field(choices[0], "message"), "content")
        try:
            parsed: object = json.loads(content) if isinstance(content, str) else None
        except ValueError:
            parsed = None
        named = _items(_field(parsed, "columns"))
        if named is None:
            return None
        listed = set(columns)
        return tuple(
            dict.fromkeys(item for item in named if isinstance(item, str) and item in listed)
        )

    def plan(self, prompt: str, question: str, schema: Mapping[str, JsonValue]) -> object:
        """The answer to ``question`` under the system ``prompt``, through ``schema``, parsed.

        The refine session's assistant plans with it (:mod:`datadouble.survey.assistant`).
        None for an answer that isn't JSON.
        """
        cap = {"max_completion_tokens": _PLAN_TOKENS} if self.cap_answers else {}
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
            return self.retry.send(self.opener, request, self.timeout, doing)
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
