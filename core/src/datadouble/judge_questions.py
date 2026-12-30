# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What every generative judge asks and reads, whichever API its model is behind.

The adapters (:mod:`datadouble.classify_openai`,
:mod:`datadouble.classify_anthropic`) differ in how they send a question and
unwrap the answer. The prompts, the schemas an answer must follow, the text
of a question and the reading of an answer are here, so a verdict means the
same from any of them.
"""

import json
from collections.abc import Mapping, Sequence

from pydantic import TypeAdapter, ValidationError

from datadouble.classify import REASON_LENGTH, Brief, BriefColumn, Judged, Row

PROMPT = """\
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


EXAMPLE_PROMPT = """\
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

HOOK_PROMPT = """\
You read a SQL script that runs against a copy of a database after its
personal data has been anonymized. A parser could not read the script, so
you tell which columns it rewrites: columns whose values in rows already in
the table it changes, directly or through code it calls or runs. Inserting
or deleting rows rewrites no column. Choose only from the columns listed,
and give none if it rewrites none of them.
"""


EXAMPLE_LENGTH = 2000
"""The longest example kept, in characters; the survey's limit."""


def example_schema() -> dict[str, object]:
    """The answer that holds one invented example."""
    return {
        "type": "object",
        "properties": {"example": {"type": "string", "maxLength": EXAMPLE_LENGTH}},
        "required": ["example"],
        "additionalProperties": False,
    }


def verdict_schema(brief: Brief) -> dict[str, object]:
    """The answer that gives a verdict for each of the brief's columns and JSON paths."""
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


def hook_schema(columns: Sequence[str]) -> dict[str, object]:
    """The answer to which of ``columns`` a hook rewrites."""
    return {
        "type": "object",
        "properties": {
            "columns": {"type": "array", "items": {"type": "string", "enum": list(columns)}}
        },
        "required": ["columns"],
        "additionalProperties": False,
    }


TOKENS_PER_ENTRY = 64
"""Room for one entry, such as a column a hook rewrites, about twice what one takes, so a long
answer is never cut short."""
_TOKENS_PER_VERDICT = 128
"""Room for one verdict and its reason, about twice what one takes."""
TOKENS_SPARE = 512


def max_tokens(brief: Brief) -> int:
    """The longest answer the brief needs, so a model that runs on stops (#279)."""
    entries = sum(1 + len(c.paths) for c in brief.columns)
    return TOKENS_SPARE + _TOKENS_PER_VERDICT * entries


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


def question(brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]) -> str:
    """The table as a judge reads it: its schema, its rows and more values of sparse columns."""
    table = {
        "table": brief.table,
        "primary_key": list(brief.primary_key),
        "references": list(brief.references),
        "columns": [_column(c) for c in brief.columns],
        "rows": [dict(row) for row in rows],
        "more_values_of_sparse_columns": {name: list(values) for name, values in more.items()},
    }
    return json.dumps(table, ensure_ascii=False)


def example_question(
    brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
) -> str:
    """The table as :func:`question` gives it, and which column or path to write an example of."""
    asked = json.loads(question(brief, rows, {}))
    asked["explain"] = {"column": column, "path": path or "", "kind": kind.value}
    return json.dumps(asked, ensure_ascii=False)


def hook_question(sql: str, columns: Sequence[str]) -> str:
    """The hook's script, and the columns to choose from."""
    return json.dumps({"script": sql, "columns": list(columns)})


_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_LIST: TypeAdapter[list[object]] = TypeAdapter(list[object])


def field_of(raw: object, key: str) -> object:
    """``raw[key]``, or None when ``raw`` isn't a JSON object that has it."""
    try:
        return _OBJECT.validate_python(raw, strict=True).get(key)
    except ValidationError:
        return None


def items_of(raw: object) -> list[object] | None:
    """``raw`` as a list, or None when it isn't one."""
    try:
        return _LIST.validate_python(raw, strict=True)
    except ValidationError:
        return None


def parsed_example(answer: object) -> str | None:
    """The example an answer holds, within its longest length; None if it holds none."""
    example = field_of(answer, "example")
    if not isinstance(example, str) or not example.strip():
        return None
    return example.strip()[:EXAMPLE_LENGTH]


def parsed_hook(answer: object, columns: Sequence[str]) -> tuple[str, ...] | None:
    """The entries of ``columns`` an answer names; None if it can't be read."""
    named = items_of(field_of(answer, "columns"))
    if named is None:
        return None
    listed = set(columns)
    return tuple(dict.fromkeys(item for item in named if isinstance(item, str) and item in listed))


PLAN_TOKENS = 8192
"""The longest plan, in tokens: room for a reply and many steps."""
