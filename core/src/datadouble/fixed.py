# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A ``fixed`` value as the text a column of each kind stores, checked against the column.

Value rules hand their replacements to an engine as text, which the engine
converts back to the column's type. So a fixed value becomes one text per
kind of column, in a form every engine reads the same way:

- a text column stores the value's text: a string as it is, a number or
  boolean as JSON writes it;
- an integer column takes an integer, within 64 bits;
- a decimal or float column takes a number, or a string holding one, written
  out in full, such as ``12.50`` or ``0.0000001``;
- a boolean column takes ``true`` or ``false``, stored as ``1`` or ``0``;
- a date column takes an ISO date string, ``2001-02-03``;
- a timestamp column takes an ISO date and time string without a time zone,
  ``2001-02-03 04:05:06``, or a date, which means its midnight.

Other kinds of column take no fixed value.
"""

import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Final

from datadouble.catalog import Column, ColumnKind
from datadouble.spec import FixedValue

FIXABLE: Final = frozenset(
    {
        ColumnKind.TEXT,
        ColumnKind.INTEGER,
        ColumnKind.DECIMAL,
        ColumnKind.FLOAT,
        ColumnKind.BOOLEAN,
        ColumnKind.DATE,
        ColumnKind.TIMESTAMP,
    }
)
"""The kinds of column a fixed value can fill."""

_INTEGER_RANGE = range(-(2**63), 2**63)
"""The integers every engine's widest integer column holds."""

_PRECISION = re.compile(r"\(\s*(\d+)\s*(?:,\s*(-?\d+)\s*)?\)")
"""A decimal type's precision and scale, as in ``numeric(10,2)`` or ``NUMBER(8)``."""


class FixedValueError(ValueError):
    """A fixed value a column of some kind can't store; the message says why."""


def stored(value: FixedValue, kind: ColumnKind) -> str:
    """The text a column of ``kind`` stores for ``value``, which must not be null.

    Raises :class:`FixedValueError` when the kind takes no such value.
    """
    match kind:
        case ColumnKind.TEXT:
            return value if isinstance(value, str) else json.dumps(value)
        case ColumnKind.INTEGER:
            return str(_integer(value))
        case ColumnKind.DECIMAL | ColumnKind.FLOAT:
            return format(_number(value, kind), "f")
        case ColumnKind.BOOLEAN:
            if not isinstance(value, bool):
                message = "is a boolean column, and the fixed value isn't true or false"
                raise FixedValueError(message)
            return "1" if value else "0"
        case ColumnKind.DATE:
            return _date(value).isoformat()
        case ColumnKind.TIMESTAMP:
            return _timestamp(value).isoformat(sep=" ")
        case _:
            message = f"is a {kind} column; a fixed value needs {', '.join(sorted(FIXABLE))}"
            raise FixedValueError(message)


def unstorable(column: Column, value: FixedValue) -> str | None:
    """Why ``column`` can't store ``value`` in every row, by its kind and type; None if it can.

    Beyond what :func:`stored` checks, a decimal column with a precision and
    scale must hold the number without rounding it, and a timestamp column
    of type ``date``, as Oracle's, holds whole seconds.
    """
    try:
        text = stored(value, column.kind)
    except FixedValueError as error:
        return str(error)
    if column.kind is ColumnKind.DECIMAL:
        return _unfitting(Decimal(text), column.type)
    whole = column.kind is ColumnKind.TIMESTAMP and column.type.strip().lower() == "date"
    if whole and "." in text:
        return (
            f"is a {column.type} column, which holds whole seconds, and the fixed value"
            " has a fraction of one"
        )
    return None


def _integer(value: FixedValue) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        message = "is an integer column, and the fixed value isn't an integer"
        raise FixedValueError(message)
    if value not in _INTEGER_RANGE:
        message = "is an integer column, and the fixed value is out of its range"
        raise FixedValueError(message)
    return value


def _number(value: FixedValue, kind: ColumnKind) -> Decimal:
    message = f"is a {kind} column, and the fixed value isn't a number"
    if isinstance(value, bool) or value is None:
        raise FixedValueError(message)
    try:
        number = Decimal(value if isinstance(value, str) else repr(value))
    except InvalidOperation:
        raise FixedValueError(message) from None
    if not number.is_finite():
        raise FixedValueError(message)
    return number


def _unfitting(number: Decimal, type_name: str) -> str | None:
    """Why a decimal column of ``type_name`` can't hold ``number`` exactly, if it can't.

    A type that names no precision, or a negative scale, which rounds to tens
    or hundreds, is not checked.
    """
    match = _PRECISION.search(type_name)
    if match is None or int(match.group(2) or 0) < 0:
        return None
    precision, scale = int(match.group(1)), int(match.group(2) or 0)
    exponent = number.normalize().as_tuple().exponent
    places = max(0, -exponent) if isinstance(exponent, int) else 0
    if places > scale:
        return (
            f"is a {type_name} column, which holds {scale} decimal places, and the fixed"
            f" value has {places}"
        )
    whole = abs(int(number))
    digits = len(str(whole)) if whole else 0
    if digits > precision - scale:
        return (
            f"is a {type_name} column, which holds {precision - scale} digits before the"
            f" point, and the fixed value has {digits}"
        )
    return None


def _date(value: FixedValue) -> dt.date:
    message = "is a date column, and the fixed value isn't a date such as 2001-02-03"
    if not isinstance(value, str):
        raise FixedValueError(message)
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise FixedValueError(message) from None


def _timestamp(value: FixedValue) -> dt.datetime:
    message = (
        "is a timestamp column, and the fixed value isn't a date and time such as"
        " 2001-02-03 04:05:06"
    )
    if not isinstance(value, str):
        raise FixedValueError(message)
    try:
        found = dt.datetime.fromisoformat(value)
    except ValueError:
        raise FixedValueError(message) from None
    if found.tzinfo is not None:
        message = (
            "is a timestamp column, and the fixed value has a time zone; give the time"
            " without one, as the copy's server reads it"
        )
        raise FixedValueError(message)
    return found
