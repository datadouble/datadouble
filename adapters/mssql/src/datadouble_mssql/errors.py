# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Error messages that are safe to show and log.

SQL Server messages can quote the data that caused them (``The duplicate key
value is (x)``, ``converting the varchar value 'x'``). Messages leaving this
adapter keep the error number and the message with data values hidden;
quoted object names and identifiers in brackets are kept (decisions 54 and
139). The number comes with a plain explanation where the adapter knows one
(decision 158). The driver's own trailer is dropped.
"""

import re

import pymssql

from datadouble.engine import EngineError
from datadouble.redaction import Meaning, Redactor, explained, kinds, labelled
from datadouble.runtime import runtime_failure

_TRAILER = "DB-Lib error message"

# The shapes in which SQL Server reports data values; the ``value`` group is
# hidden. Message texts are from sys.messages, named by number; a new one is
# one more line. Any other quoted string that no kind word names is hidden
# anyway. Truncation without a value (8152), NULL into a column (515) and
# conflicts with a constraint (547) name only objects.
_VALUES = (
    r"duplicate key value is \((?P<value>.*)\)",  # 2627, 2601
    r"when converting the [\w ]+? value '(?P<value>.*)' to data type",  # 245
    r"conversion of the [\w ]+? value '(?P<value>.*)' overflowed",  # 248
    r"Truncated value: '(?P<value>.*)'",  # 2628
    r"character string '(?P<value>.*)'",  # 105, 102: the statement, literals and all
)
# Words after which a quoted string names an object: ``column 'email'``,
# ``Invalid object name 'dbo.orders'``.
_NAMES = (
    r"\b(?:object|column)\s+name\s+",
    kinds(
        "table column constraint index object database schema login user role"
        " procedure function trigger view type statistics file partition"
    ),
)

# A message a user raised (RAISERROR or THROW, numbers from 50000) can quote
# any value, so every quoted string in it is hidden.
_USER_ERRORS = 50000
_RAISED = (r"\bMsg (?:[5-9]\d{4}|\d{6,})\b",)
# sqlcmd's line for an error: Msg 208, Level 16, State 1, ...
_MSG = re.compile(r"\bMsg (\d+),")

# What the common error numbers mean, added to the message. SQL Server has no
# symbolic names for its errors.
_MEANINGS = {
    102: Meaning("the server could not parse a statement"),
    156: Meaning("the server could not parse a statement"),
    207: Meaning("no column has that name"),
    208: Meaning("no table or view has that name"),
    229: Meaning("the login lacks a permission the statement needs"),
    245: Meaning("a value does not convert to the type it is compared or stored as"),
    248: Meaning("a value is outside the range of the type it is converted to"),
    271: Meaning(
        "a statement gave a value to a computed column, which the server computes from"
        " other columns; an anonymization rule cannot name one, so anonymize the columns"
        " it is computed from"
    ),
    515: Meaning("a NOT NULL column was given NULL"),
    547: Meaning("a row fails a foreign key or CHECK constraint"),
    1105: Meaning("a filegroup is full: the database cannot grow"),
    1205: Meaning("two sessions waited for each other's locks; the server cancelled this one"),
    1222: Meaning("a lock another session holds was not granted in time"),
    1776: Meaning("a foreign key refers to columns with no primary key or unique constraint"),
    1785: Meaning("a foreign key's cascading actions would form a cycle or multiple paths"),
    2601: Meaning("a row repeats the value of a unique index"),
    2627: Meaning("a row repeats the value of a primary key or unique constraint"),
    2628: Meaning("a value is longer than the column allows"),
    2714: Meaning("an object of that name exists already"),
    3701: Meaning("there is no object of that name to drop"),
    4060: Meaning("the login cannot open that database"),
    4405: Meaning("the target is a view that cannot be updated this way"),
    8115: Meaning("a value is outside the range of the type it is converted to"),
    8134: Meaning("an expression divided by zero"),
    8152: Meaning("a value is longer than the column allows"),
    9002: Meaning("the transaction log is full"),
    18456: Meaning("the server refused the login"),
}

redact = Redactor(values=_VALUES, names=_NAMES, marks="'\"", raised=_RAISED)
"""Hide the data values in a SQL Server message, keeping the objects it names."""


def database_error(error: pymssql.Error, action: str) -> EngineError:
    """An :class:`EngineError` for a failed database operation."""
    arguments: tuple[object, ...] = error.args
    if len(arguments) > 1 and isinstance(arguments[0], int):
        raw = arguments[1]
        detail = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        detail = detail.split(_TRAILER, 1)[0].strip()
        code, raised = arguments[0], arguments[0] >= _USER_ERRORS
        if raised:
            hint = " (a trigger or procedure raised this error itself, with THROW or RAISERROR)"
            return EngineError(f"{action} failed: [{code}] {redact(detail, raised=True)}{hint}")
        return EngineError(
            f"{action} failed: {labelled(code, redact(detail), _MEANINGS.get(code))}"
        )
    return EngineError(f"{action} failed: {type(error).__name__}")


def tool_error(tool: str, status: int, output: str) -> EngineError:
    """An :class:`EngineError` for a failed SQL Server program in a container.

    Its output is redacted, unless the status says the container runtime
    failed before the program ran (:func:`~datadouble.runtime.runtime_failure`).
    """
    keep = runtime_failure(status)
    raised = redact.raises(output)
    lines = [
        line.strip() if keep else redact(line.strip(), raised=raised)
        for line in output.splitlines()
        if line.strip()
    ]
    summary = "; ".join(lines[-3:]) or "no output"
    codes = [int(m[1]) for line in reversed(lines) if (m := _MSG.search(line))]
    note = "" if keep else explained(codes, _MEANINGS)
    return EngineError(f"{tool} exited with status {status}: {summary}{note}")
