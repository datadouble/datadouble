# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A fake date, written as the date it replaces is.

Text columns hold dates in many layouts, often with no room for another.
:func:`laid_out` keeps the order of the year, month and day, the separator and
how many digits each part has, so a fake is exactly as long as the date it
replaces. Text that isn't a date in one of the layouts gives no layout to
follow, and the fake stays as ``1957-08-21``.
"""

import datetime as dt
import re

_YEAR = r"(?P<year>(?:18|19|20|21)\d\d)"
_SEPARATOR = r"(?P<separator>[-/. ])"
_LAYOUTS = tuple(
    re.compile(layout, re.ASCII)
    for layout in (
        rf"{_YEAR}{_SEPARATOR}(?P<month>\d\d?)(?P=separator)(?P<day>\d\d?)",
        rf"{_YEAR}(?P<month>\d\d)(?P<day>\d\d)",
        rf"(?P<day>\d\d?){_SEPARATOR}(?P<month>\d\d?)(?P=separator)(?:{_YEAR}|(?P<short>\d\d))",
        rf"(?P<month>\d\d?){_SEPARATOR}(?P<day>\d\d?)(?P=separator)(?:{_YEAR}|(?P<short>\d\d))",
        rf"(?P<day>\d\d)(?P<month>\d\d){_YEAR}",
        rf"(?P<month>\d\d)(?P<day>\d\d){_YEAR}",
        _YEAR,
    )
)
_MONTHS = 12
_DAYS = 31
_ANY_MONTHS_DAYS = 28
"""Days every month has."""
_ONE_DIGIT = 9


def _read(text: str) -> list[re.Match[str]]:
    """The ways ``text`` reads as a date; two when its day and month could be either way round.

    A month or day of zero is one that isn't known.
    """
    found: list[re.Match[str]] = []
    for layout in _LAYOUTS:
        match = layout.fullmatch(text)
        if match is None:
            continue
        parts = match.groupdict()
        if int(parts.get("month") or 0) <= _MONTHS and int(parts.get("day") or 0) <= _DAYS:
            found.append(match)
    return found


def _within(number: int, most: int) -> int:
    return (number - 1) % most + 1


def laid_out(value: str, fake: dt.date) -> str:
    """``fake`` in the layout of the date ``value`` holds, or as ISO 8601 when it holds none.

    When ``value`` doesn't say which part is the day, the fake's day is at
    most 12, so it is a date read either way. A part written with one digit
    gets one digit, and an unknown part, written as zeros, keeps them.
    """
    text = value.strip()
    readings = _read(text)
    if not readings:
        return fake.isoformat()
    reading = readings[0]
    written = reading.groupdict()
    month = _within(fake.month, _ONE_DIGIT if len(written.get("month") or "") == 1 else _MONTHS)
    day = fake.day if month == fake.month else min(fake.day, _ANY_MONTHS_DAYS)
    if len(readings) > 1:
        day = _within(day, _MONTHS)
    if len(written.get("day") or "") == 1:
        day = _within(day, _ONE_DIGIT)
    numbers = {
        "year": f"{fake.year}",
        "short": f"{fake.year}"[-2:],
        "month": f"{month}",
        "day": f"{day}",
    }
    out = list(text)
    for part, number in numbers.items():
        old = written.get(part)
        # Two-digit years can be 00; an unknown month or day is only zeros.
        if old is None or (part in {"month", "day"} and int(old) == 0):
            continue
        out[slice(*reading.span(part))] = number.zfill(len(old))
    return "".join(out)
