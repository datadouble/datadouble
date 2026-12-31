# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Long text that fills a table, and the signs that the table is a log.

Request bodies, stack traces, payloads and old versions often take most of a
copy's space, and few copies need them whole. Profiling measures them from the
lengths of the values it sampled anyway (:func:`measured`), so nothing is read
twice. A table reads as a log only when several signs agree
(:func:`looks_like_a_log`): its long text fills it, and at least two of these
hold: its name, a time column that leads an index, no table that refers to
it, and the judge's reading.

Everything here is a size and never a privacy finding. Shortened text is still
real text, and whether it needs a rule is decided as if none of this existed.
"""

import re
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from datadouble.catalog import Column, ColumnKind
from datadouble.engine import SampleRow
from datadouble.names import ColumnName

KEPT = 500
"""The characters the survey suggests keeping. It holds an error's message and the
first frames of its trace, or the start of a request, which is what people look at a
log for, and it is what a judge reads of a value, so a shortened copy shows no less
than the judge saw. A thousand rows of it take about half a megabyte."""

FILLS = 0.5
"""The share of a table's bytes its long text must hold for the table to count as full of it."""

COLUMN_SHARE = 0.1
"""The share of the sampled bytes a column must hold to be worth shortening."""

WORTH = 100_000_000
"""The least saving, in bytes, worth a person's time: a smaller table copies in a moment."""

SIGNS = 2
"""The signs, besides the long text, that must agree before a table reads as a log."""

ENOUGH = 20
"""Sampled values that must be longer than :data:`KEPT` before a column counts, so an
average is never one row's length."""

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_CUSTOM = re.compile(r"__c$", re.IGNORECASE)
_PART = re.compile(r"(?:_p?\d+)+$")
"""The end of a partition's name, such as ``_2026_01``."""
_LOG_NAME = re.compile(r"(?:^|_)(?:logs?|events?|versions?|audits?|history|histories)$")


class LongColumn(BaseModel):
    """A column of long text: averages and estimates from the sample, never a value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    column: ColumnName
    characters: int
    """The average length of the values that aren't null, rounded to two digits."""
    saving: int
    """Roughly the bytes a copy saves when it keeps the first :data:`KEPT` characters."""
    documents: bool = False
    """Whether it holds JSON documents, which can't be cut short and stay JSON."""


class LongText(BaseModel):
    """The long text that fills a table."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bytes: int
    """The table's size: the engine's figure, or an estimate from the sample."""
    share: float
    """The long columns' share of it."""
    columns: tuple[LongColumn, ...]


def rounded(number: float) -> int:
    """``number`` to two digits, so an estimate doesn't read as a measurement."""
    whole = round(number)
    return round(whole, 2 - len(str(whole)))


def measured(
    columns: Sequence[Column], sampled: Sequence[SampleRow], rows: int | None, size: int | None
) -> LongText | None:
    """The long text that fills a table of ``rows`` rows and ``size`` bytes; None if none does.

    ``sampled`` holds whole rows, each with a value for every one of
    ``columns``. Where the engine says the table takes less than the sample
    suggests, as it does when it compresses text, the savings shrink to match.
    Where it says more, as for a table with binary columns or large indexes,
    the text's share of it is smaller.
    """
    if not rows or len(sampled) < ENOUGH:
        return None
    held = [0] * len(columns)
    cut = [0] * len(columns)
    characters = [0] * len(columns)
    present = [0] * len(columns)
    longer = [0] * len(columns)
    for row in sampled:
        for index, value in enumerate(row):
            if value is None:
                continue
            present[index] += 1
            characters[index] += len(value)
            held[index] += len(value.encode(errors="surrogatepass"))
            if len(value) > KEPT:
                longer[index] += 1
                cut[index] += len(value[KEPT:].encode(errors="surrogatepass"))
    read = sum(held)
    each = rows / len(sampled)
    total = size or round(read * each)
    # Text the engine compresses takes less than its length, and so saves less.
    packed = min(1.0, total / (read * each)) if read else 1.0
    found = [
        index
        for index, column in enumerate(columns)
        if column.kind in {ColumnKind.TEXT, ColumnKind.JSON}
        and longer[index] >= ENOUGH
        and held[index] >= COLUMN_SHARE * read
    ]
    share = sum(held[index] for index in found) * each * packed / max(total, 1)
    if share < FILLS or sum(cut[index] for index in found) * each * packed < WORTH:
        return None
    return LongText(
        bytes=total,
        share=round(share, 2),
        columns=tuple(
            LongColumn(
                column=columns[index].name,
                characters=rounded(characters[index] / present[index]),
                saving=rounded(cut[index] * each * packed),
                documents=columns[index].kind is ColumnKind.JSON,
            )
            for index in found
        ),
    )


def log_named(name: str) -> bool:
    """Whether a table's name says it is a log, such as ``request_log`` or ``page_versions``."""
    plain = _CAMEL.sub("_", _CUSTOM.sub("", name)).lower()
    return _LOG_NAME.search(_PART.sub("", plain)) is not None


def looks_like_a_log(*, named: bool, timed: bool, unreferenced: bool, judged: bool | None) -> bool:
    """Whether a table that long text fills is a log: at least two of the other signs hold."""
    return sum((named, timed, unreferenced, judged is True)) >= SIGNS


def size_words(size: float) -> str:
    """A size in bytes as a person says it, such as ``40 GB``."""
    unit, scale = next(
        (each for each in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)) if size >= each[1]),
        ("kB", 1e3),
    )
    return f"{size / scale:.3g} {unit}"
