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

from datadouble.classify import (
    REASON_LENGTH,
    Audience,
    Author,
    Brief,
    BriefColumn,
    Judged,
    Row,
)

PROMPT = """\
You review a table from a database to find which columns hold personal data:
data about a living person that could identify them, alone or with other
columns. You get the table's schema, a sample of its rows and, for columns
that were mostly empty in the sample, more of their values. Each column says
how many rows were read, how many of those are empty, how many different
values the rest hold and their typical length. Some columns also have a label,
a description or the values they allow, as the database records them.

Two mistakes are possible. Missing personal data is the worse one, since it
then reaches people who should never see it. Calling harmless values personal
also costs: they get replaced with fakes, and someone has to notice and undo
it. So find out what each column is really for before you name its kind.

First say in one sentence what the table is for. Then say in log whether it is
a log: rows the software adds to record what happened, such as requests,
events, errors, messages sent or old versions of a record, and seldom reads
again. That answer is about size only. A log can hold as much personal data as
any table, so judge its columns just as strictly. Then judge every column, and
each of the JSON paths listed for it, in this order:

1. reason: what the values are and what shows it, in one or two short
   sentences of your own. Read the values. Don't go by the column's type or
   name alone: a column called notes may hold codes, and one called code may
   hold names. People read the reason without seeing the data, so never quote
   a value from the rows, or any part of one.
2. author: who writes the values. organization (the business that runs the
   database, or its staff), users (its customers or the public), software, or
   unknown.
3. audience: who can read them. everyone (anyone can open the page that shows
   them, without signing in), restricted, or unknown. A message sent to one
   person is restricted, whoever wrote it.
4. kind: one of the kinds below. It must follow from what you just said.
5. confidence, from 0 to 1. A few values, or values that disagree, deserve
   less.

The kinds that are personal data:

- person: a person's name, or a username or handle that names a person. Also
  a value built from one, such as a profile's slug or an uploaded file's name,
  whoever built it.
- email, phone_number, address (a street address or part of one),
  national_id (such as a social security number), payment_card,
  date_of_birth, ip_address: when they are a person's.
- credential: a password, password hash, token, secret or API key.
- free_text: prose that isn't public, such as notes or messages, in which you
  saw personal data, or which is written about particular people.

The kinds that aren't:

- public_text: prose the organization writes for anyone to read, such as
  disclaimers, help text, product descriptions and page copy. Only when the
  author is organization, the audience is everyone, and it isn't about
  particular people: a biography or a client's story is unclear.
- user_text: prose its users write for anyone to read, such as reviews,
  answers and public biographies.
- generated: values the software makes that name nobody, such as checksums,
  internal paths and status messages. Only when the author is software. Never
  a credential, and never a value with a person's name or address in it.
- location: a city, county, state, region or country on its own.
- none: anything else that isn't personal, such as codes, amounts, dates of
  events, flags, titles, product and place names, businesses not named after a
  person, and a business's own published contact details.
- unclear: the values don't show which. Say in the reason what would settle
  it. Prefer this to a guess, and never choose free_text only because values
  are text.

A business named after people, such as a law firm named for its partners, is
person. Judge by what the column holds in general, not by one odd value. Use
an empty path for the column itself.

Pairs that look alike and differ:

- Terms and warnings that repeat across rows and speak for the business:
  public_text. Notes a support agent wrote about a caller: free_text.
- What a product does, in a catalog: public_text. What a member says about
  their own life, on a page anyone can open: user_text.
- A branch office's phone number, in a table of offices: none. A customer's,
  in a table of orders: phone_number.
- An error message with a file name and a line number: generated. One that
  carries the address of whoever was signed in: free_text.
- A slug made from a product's title: generated. One made from a member's
  name: person.
- A label chosen from a dozen, in a column called name: none. Names that
  nearly all differ, in a column called label: person, if people's.

When the table comes with a usage note, someone read the application's code
and says there how it uses the values. Weigh it with the rows. It can explain
who writes them and who sees them. It can't make personal data that you see in
the rows harmless.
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
    """The answer that gives a verdict for each of the brief's columns and JSON paths.

    A model writes an answer in the schema's order, so it says what the table is
    for, and what a column holds, before it names a kind. The sentence about the table
    isn't read; whether it is a log and the verdicts are.
    """
    verdict = {
        "type": "object",
        "properties": {
            "column": {"type": "string", "enum": [c.name for c in brief.columns]},
            "path": {"type": "string"},
            "reason": {"type": "string", "maxLength": REASON_LENGTH},
            "author": {"type": "string", "enum": [a.value for a in Author]},
            "audience": {"type": "string", "enum": [a.value for a in Audience]},
            "kind": {"type": "string", "enum": [k.value for k in Judged]},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["column", "path", "reason", "author", "audience", "kind", "confidence"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "table": {"type": "string", "maxLength": REASON_LENGTH},
            "log": {"type": "boolean"},
            "columns": {"type": "array", "items": verdict},
        },
        "required": ["table", "log", "columns"],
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
_TOKENS_PER_VERDICT = 192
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
    if column.seen is not None:
        found["rows_read"] = column.seen.read
        found["empty"] = column.seen.empty
        found["different_values"] = column.seen.distinct
        found["typical_length"] = column.seen.typical_length
    return found


def question(brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]) -> str:
    """The table as a judge reads it: its schema, its rows and more values of sparse columns."""
    table: dict[str, object] = {
        "table": brief.table,
        "primary_key": list(brief.primary_key),
        "references": list(brief.references),
        "columns": [_column(c) for c in brief.columns],
        "rows": [dict(row) for row in rows],
        "more_values_of_sparse_columns": {name: list(values) for name, values in more.items()},
    }
    if brief.usage is not None:
        table = {"usage": brief.usage, **table}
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
