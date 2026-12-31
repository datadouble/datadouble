# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Measure how well a judge model sorts the invented columns of ``tables.json``.

    DATADOUBLE_MODELS=models.yml uv run python dev/judging/measure.py [model]

Each column in the file says what a careful person would do with it: ``clear``
(real values can stay), ``ask`` (a person decides) or ``personal`` (it needs a
rule). These numbers matter, and all should be low:

- **missed:** personal columns the judge cleared or left out. The worse mistake.
- **needless:** clear columns it called personal, so each would get a rule.
- **asked:** clear columns it left to a person, who then does the judge's work.

Change a prompt only when the first doesn't rise. Every value in the file is
invented, so any model may read it. It calls the model, which can cost money.
"""

import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel

from datadouble.classify import (
    ASKED,
    PERSONAL,
    Brief,
    BriefColumn,
    Judge,
    Judged,
    Row,
    Seen,
    load_models,
    select,
)
from datadouble.registry import installed


class Expect(StrEnum):
    """What a careful person would do with a column."""

    CLEAR = "clear"
    ASK = "ask"
    PERSONAL = "personal"


class Column(BaseModel):
    """A column, and the right answer for it."""

    name: str
    type: str
    expect: Expect


class Table(BaseModel):
    """An invented table and its rows."""

    table: str
    references: tuple[str, ...]
    columns: tuple[Column, ...]
    rows: tuple[tuple[str | None, ...], ...]


class Cases(BaseModel):
    """The file."""

    tables: tuple[Table, ...]


@dataclass(frozen=True, slots=True)
class Answer:
    """What the judge said of one column."""

    where: str
    expect: Expect
    said: Judged | None
    reason: str

    @property
    def mistake(self) -> str | None:
        """``missed``, ``needless``, ``asked`` or ``unasked``, or None when the answer will do."""
        personal = self.said in PERSONAL
        asked = self.said in ASKED
        match self.expect:
            case Expect.PERSONAL:
                return None if personal or asked else "missed"
            case Expect.CLEAR:
                return "needless" if personal else "asked" if asked else None
            case Expect.ASK:
                return None if personal or asked else "unasked"


def answers(judge: Judge, table: Table) -> Sequence[Answer]:
    """The judge's answer for each column of a table."""
    names = [column.name for column in table.columns]
    rows: list[Row] = [dict(zip(names, row, strict=True)) for row in table.rows]
    brief = Brief(
        table=table.table,
        columns=tuple(
            BriefColumn(c.name, c.type, nullable=True, seen=Seen.of([row[c.name] for row in rows]))
            for c in table.columns
        ),
        primary_key=(names[0],),
        references=table.references,
    )
    verdicts = {v.column: v for v in judge.judge(brief, rows, {}).verdicts}
    return [
        Answer(
            f"{table.table}.{column.name}",
            column.expect,
            verdict.kind if (verdict := verdicts.get(column.name)) else None,
            (verdict.reason if verdict else None) or "",
        )
        for column in table.columns
    ]


def report(found: Sequence[Answer]) -> str:
    """The mistakes, and the counts that matter."""
    expected: Mapping[Expect, int] = Counter(answer.expect for answer in found)
    mistakes = Counter(answer.mistake for answer in found)
    lines = [
        f"{a.mistake:9} {a.where}: {a.said or 'no verdict'}. {a.reason}" for a in found if a.mistake
    ]
    return "\n".join(
        [
            *lines,
            f"missed    {mistakes['missed']} of {expected[Expect.PERSONAL]} personal columns",
            f"needless  {mistakes['needless']} of {expected[Expect.CLEAR]} clear columns",
            f"asked     {mistakes['asked']} of {expected[Expect.CLEAR]} clear columns",
            f"unasked   {mistakes['unasked']} of {expected[Expect.ASK]} columns to ask about",
        ]
    )


def main() -> None:
    """Judge every table with the machine's model, and print what it got wrong."""
    entry = select(load_models(), sys.argv[1] if len(sys.argv) > 1 else None)
    if entry is None:
        sys.exit("list a judge model in the file DATADOUBLE_MODELS names")
    cases = Cases.model_validate(
        json.loads(Path(__file__).with_name("tables.json").read_text(encoding="utf-8"))
    )
    factory = installed().classifier(entry.kind)
    with TemporaryDirectory() as owner, factory(entry, None, Path(owner)) as judge:
        if not isinstance(judge, Judge):
            sys.exit(f"{entry.name} is a span model, which judges no column")
        print(report([each for table in cases.tables for each in answers(judge, table)]))


if __name__ == "__main__":
    main()
