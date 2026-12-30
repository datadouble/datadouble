# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Real rows for an agent an owner lets read them (decision 428).

The session enforces two controls. Its operator starts it with
``--allow-agent-rows``, and an owner grants one named agent some tables until
a time they choose. The agent's client is also meant to ask the person using
it, and says how it did. The session records that and can't check it.
Then ``POST /rows`` answers with a few sampled rows, and each answer is
recorded first as ``rows.read``.

Some columns stay out whatever anyone grants: binary columns, those a list of
names or a verdict says hold credentials, payment details or national IDs, and
any single value a detector finds to be a card or social security number. The
list is a backstop. A secret under a name it doesn't know is sent.

:mod:`datadouble.survey.quotes` remembers what was sent, so the session can
refuse an agent's text that quotes it.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from datadouble.catalog import Column, ColumnKind
from datadouble.classify import Judged
from datadouble.names import ColumnName
from datadouble.survey.keys import ColumnKey, PathKey, TableKey
from datadouble.survey.model import ClientReport, Subject, VerdictFact
from datadouble.survey.profiling import Signal, signals
from datadouble.survey.quotes import Quotes
from datadouble.survey.state import State

MOST: Final = 50
"""The most rows one request asks for: as many as a session samples of a table."""
CUT: Final = 500
"""The longest value sent, in characters; a longer one is cut there."""
_MARGIN: Final = 64
"""Characters past the cut that the detectors read, so a number the cut splits is found."""
CAP: Final = 256 * 1024
"""The most bytes of rows one answer holds."""
WITHHELD: Final = "[withheld]"
"""What stands for a single value that is a card number or a national ID."""

_NEVER_KINDS = frozenset({Judged.CREDENTIAL, Judged.NATIONAL_ID, Judged.PAYMENT_CARD})
_PERSONAL_KINDS = frozenset({Judged.PERSON, Judged.ADDRESS})
_NEVER_SIGNALS = frozenset({Signal.PAYMENT_CARD, Signal.US_SSN})

_NEVER_ANYWHERE = (
    "password",
    "passwd",
    "passphrase",
    "passcode",
    "secret",
    "token",
    "credential",
    "api_?key",
    "(?:access|private|signing|encryption|session|ssh|license)_?key",
    "session_?id",
    "cookie",
    "(?:security|secret)_?(?:question|answer)",
    "(?:recovery|backup|verification)_?code",
    "two_?factor",
    "(?:credit|debit|payment)_?card",
    "card_?(?:number|num|no|code|holder|expiry|exp)",
    "cc_?(?:number|num|no|exp)",
    "(?:bank_?)?account_?(?:number|num|no)",
    "bank_?account",
    "routing_?(?:number|num|no)",
    "sort_?code",
    "iban",
    "ssn",
    "social_?security",
    "social_?insurance",
    "national_?(?:id|insurance|identity)",
    "tax_?(?:id|payer)",
    "passport",
    "driver_?s?_?licen[cs]e",
    "identity_?(?:card|number|no)",
    "nhs_?(?:number|num|no)",
    "aadhaa?r",
)
"""What a name holds anywhere in it when no agent reads what it names."""
_NEVER_WORDS = re.findall(
    r"\w+",
    "pwd pass pin pan salt otp totp mfa auth jwt cvv cvv2 cvc cvc2 cid sin nin nino cpf cnpj curp"
    " dni nie nif bsn pesel itin ein tin",
)
"""What a name holds as a word of its own when no agent reads what it names."""
_NEVER = re.compile(rf"{'|'.join(_NEVER_ANYWHERE)}|(?:^|_)(?:{'|'.join(_NEVER_WORDS)})(?:$|_)")
_KEY = re.compile(
    r"""([\w$][\w $./:-]{0,47})(?:\\*["']\s*[:=;]|\s*[:=])"""
    r"""|</?([\w$:.-]{1,48})"""
)
"""A name just before its value in a text: in JSON, YAML, a hash or array written as text, a
query string, or an XML tag."""
_KEY_WORDS = 3
"""The last words of a name in a text that count, since prose may lead up to it."""


class ReadRows(BaseModel):
    """A few real rows of a table to read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: Subject
    columns: tuple[ColumnName, ...] = ()
    """The columns to read; none means every column that may be read."""
    rows: Annotated[int, Field(ge=1, le=MOST)] = 20
    client_reported: ClientReport
    """How the agent's client says the person using it approved."""


def secret(name: str) -> bool:
    """Whether a column or key of this name may hold a credential, payment details or an ID."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    return _NEVER.search(re.sub(r"[^a-z0-9]+", "_", snake)) is not None


def _holds_secret(value: str) -> bool:
    """Whether a text names something secret just before giving it."""
    found = {named or tag for named, tag in _KEY.findall(value)}
    return any(secret(" ".join(name.split()[-_KEY_WORDS:])) for name in found)


def verdicts(state: State, table: TableKey) -> dict[ColumnName, set[Judged]]:
    """What the judge says each column of ``table`` holds, its JSON paths included."""
    found: dict[ColumnName, set[Judged]] = {}
    for key, record in state.subjects.items():
        column = key.column if isinstance(key, PathKey) else key
        if not isinstance(column, ColumnKey) or column.table != table:
            continue
        for fact in (state.facts[seq] for seq in record.facts):
            if fact.contradicted is None and isinstance(fact.fact, VerdictFact):
                found.setdefault(column.column, set()).add(fact.fact.kind)
    return found


def withheld(
    columns: Sequence[Column],
    rows: Sequence[Sequence[str | None]],
    judged: Mapping[ColumnName, set[Judged]],
) -> frozenset[ColumnName]:
    """The columns no agent reads: credentials, payment details, national IDs and binary data."""
    return frozenset(
        column.name
        for index, column in enumerate(columns)
        if column.kind is ColumnKind.BINARY
        or secret(column.name)
        or _NEVER_KINDS & judged.get(column.name, set())
        or any(_holds_secret((row[index] or "")[:CUT]) for row in rows)
    )


def _shown(value: str | None) -> str | None:
    if value is None:
        return None
    found = _NEVER_SIGNALS & set(signals(value[: CUT + _MARGIN]))
    return WITHHELD if found else value[:CUT]


@dataclass(frozen=True, slots=True)
class Answered:
    """An answer to an agent, what the log says of it, and what of it an agent may not write."""

    body: dict[str, JsonValue]
    columns: tuple[ColumnName, ...]
    rows: int
    quotes: Quotes


def answer(
    table: TableKey,
    columns: Sequence[Column],
    sampled: Sequence[Sequence[str | None]],
    asked: ReadRows,
    judged: Mapping[ColumnName, set[Judged]],
) -> Answered:
    """The answer to ``asked``: as many of the rows it asks for as fit in :data:`CAP`."""
    never = withheld(columns, sampled, judged)
    wanted = [c.name for c in columns if not asked.columns or c.name in asked.columns]
    given = tuple(name for name in wanted if name not in never)
    places = [index for index, column in enumerate(columns) if column.name in given]
    shown = [[_shown(row[index]) for index in places] for row in sampled]
    sent = 0
    size = 0
    for row in shown[: asked.rows]:
        size += len(json.dumps(row, ensure_ascii=False).encode())
        if size > CAP:
            break
        sent += 1
    cut = sum(1 for row in sampled[:sent] for i in places if len(row[i] or "") > CUT)
    body: dict[str, JsonValue] = {
        "table": str(table),
        "columns": [str(name) for name in given],
        "rows": [list[JsonValue](row) for row in shown[:sent]],
        "withheld": [str(name) for name in wanted if name in never],
        "cut": cut,
    }
    seen = [[None if value == WITHHELD else value for value in row] for row in shown]
    personal = frozenset(n for n, kinds in judged.items() if _PERSONAL_KINDS & kinds)
    return Answered(body, given, sent, Quotes(table, given, sent, seen, personal))
