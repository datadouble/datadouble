# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Error messages that are safe to show and log.

PostgreSQL messages can quote the data that caused them (a duplicate key, a
value that does not parse). Messages leaving this adapter keep the SQLSTATE,
the primary message with data values hidden, and the names of the objects
involved, which are identifiers rather than data (decisions 54 and 139). The
SQLSTATE comes with its condition name and a plain explanation where the
adapter knows them (decision 158).
"""

from collections.abc import Iterator

import psycopg

from datadouble.engine import EngineError
from datadouble.redaction import Meaning, Redactor, kinds, labelled
from datadouble.runtime import runtime_failure

_NOISE = ("DETAIL:", "CONTEXT:", "HINT:", "LINE ", "QUERY:", "STATEMENT:")

# The shapes in which PostgreSQL reports data values; the ``value`` group is
# hidden. Message texts are from the server's sources (src/backend), named
# below; a new one is one more line. Values are matched greedily, so one
# holding a quote mark is hidden whole. Any other quoted string that no kind
# word names is hidden anyway.
_VALUES = (
    # utils/adt: numutils.c, int8.c, float.c, uuid.c, bool.c, enum.c, json.c...
    r'invalid input syntax for type [^:]+: "(?P<value>.*)"',
    r'invalid input value for enum [^:]+: "(?P<value>.*)"',
    r'value "(?P<value>.*)" is out of range for type',
    # utils/adt/datetime.c, formatting.c
    r'(?:date/time field value|time zone displacement) out of range: "(?P<value>.*)"',
    r'invalid value "(?P<value>.*)" for',
    # utils/adt/arrayfuncs.c, rowtypes.c, rangetypes.c, multirangetypes.c
    r'malformed (?:array|record|range|multirange) literal: "(?P<value>.*)"',
    # utils/adt/jsonfuncs.c, a DETAIL line
    r'Token "(?P<value>.*)" is invalid',
    # utils/mb/mbutils.c: the bytes are the data's
    r"invalid byte sequence for encoding \"[^\"]*\": (?P<value>.*)",
    r"character with byte sequence (?P<value>.*?) in encoding",
    # access/nbtree/nbtinsert.c, utils/adt/ri_triggers.c, catalog/index.c,
    # executor/execIndexing.c, DETAIL lines naming the key's columns and values
    (
        r"Key \(.*?\)=\((?P<value>.*)\) (?:already exists|is not present in table"
        r"|is still referenced from table|is duplicated|conflicts with existing key)"
    ),
    r"existing key \(.*?\)=\((?P<value>.*)\)",
    # executor/execMain.c, a DETAIL line with the whole row
    r"Failing row contains \((?P<value>.*)\)",
    # commands/copyfrom.c, a CONTEXT line
    r'COPY [^,]+, line \d+, column [^:]+: "(?P<value>.*)"',
    r'COPY [^,]+, line \d+: "(?P<value>.*)"',
)
# Words after which a quoted string names an object: ``relation "orders"``.
_NAMES = (
    kinds(
        "relation table column constraint index sequence view schema database role"
        " user extension type domain function procedure aggregate operator trigger"
        " rule policy collation conversion encoding language tablespace publication"
        " subscription slot server parameter statistics attribute file directory"
    ),
)

# A message a user raised (RAISE in PL/pgSQL, SQLSTATE P0001; plpy.error in
# PL/Python, XX000; die in PL/Perl, 38000; error in PL/Tcl) can quote any
# value, so every quoted string in it is hidden. Its context names the
# language (``PL/Python function "f"``), and psql and pg_restore print it.
_RAISED = (r"\bP0001\b", r"\bPL/\w+")

# What the common SQLSTATEs mean: the condition name PL/pgSQL uses for each,
# and a plain explanation, added to the message.
_MEANINGS = {
    "0A000": Meaning(
        "the server does not support what the statement asks", "feature_not_supported"
    ),
    "08006": Meaning("the connection to the server failed", "connection_failure"),
    "22001": Meaning("a value is longer than the column allows", "string_data_right_truncation"),
    "22003": Meaning("a value is outside the range of its type", "numeric_value_out_of_range"),
    "22007": Meaning(
        "a date or time is not in a format the server reads", "invalid_datetime_format"
    ),
    "22008": Meaning("a date or time field is out of range", "datetime_field_overflow"),
    "22012": Meaning("an expression divided by zero", "division_by_zero"),
    "22021": Meaning(
        "a string's bytes are not valid in the database's encoding", "character_not_in_repertoire"
    ),
    "22P02": Meaning("a value does not convert to its type", "invalid_text_representation"),
    "23502": Meaning("a NOT NULL column was given NULL", "not_null_violation"),
    "23503": Meaning(
        "a row refers to a missing parent row, or a referenced row was removed",
        "foreign_key_violation",
    ),
    "23505": Meaning("a row repeats the value of a unique key", "unique_violation"),
    "23514": Meaning("a row fails a CHECK constraint", "check_violation"),
    "25P02": Meaning(
        "an earlier statement in the transaction failed, so the server refuses the rest",
        "in_failed_sql_transaction",
    ),
    "28P01": Meaning("the server refused the user name or password", "invalid_password"),
    "2BP01": Meaning(
        "other objects depend on the object being dropped", "dependent_objects_still_exist"
    ),
    "3D000": Meaning("no database has that name", "invalid_catalog_name"),
    "40P01": Meaning(
        "two sessions waited for each other's locks; the server cancelled this one",
        "deadlock_detected",
    ),
    "428C9": Meaning(
        "a statement gave a value to a generated column, which the server computes from"
        " other columns; an anonymization rule cannot name one, so anonymize the columns"
        " it is computed from",
        "generated_always",
    ),
    "42501": Meaning("the role lacks a privilege the statement needs", "insufficient_privilege"),
    "42601": Meaning("the server could not parse a statement", "syntax_error"),
    "42701": Meaning("a definition names a column twice", "duplicate_column"),
    "42703": Meaning("no column has that name", "undefined_column"),
    "42704": Meaning("no object of that kind has that name", "undefined_object"),
    "42710": Meaning("an object of that name exists already", "duplicate_object"),
    "42804": Meaning("an expression's type does not match the column's", "datatype_mismatch"),
    "42883": Meaning("no function or operator takes those argument types", "undefined_function"),
    "42P01": Meaning("no table or view has that name", "undefined_table"),
    "42P07": Meaning("a table of that name exists already", "duplicate_table"),
    "53100": Meaning("the server's disk is full", "disk_full"),
    "53200": Meaning("the server ran out of memory", "out_of_memory"),
    "55P03": Meaning("a lock another session holds was not granted in time", "lock_not_available"),
    "57014": Meaning("the statement was cancelled, by a timeout or an operator", "query_canceled"),
    "57P01": Meaning("the server is shutting down", "admin_shutdown"),
}
_USER_RAISED = Meaning("a function or trigger raised this error itself")

redact = Redactor(values=_VALUES, names=_NAMES, marks="\"'", raised=_RAISED)
"""Hide the data values in a PostgreSQL message, keeping the objects it names."""


def database_error(error: psycopg.Error, action: str) -> EngineError:
    """An :class:`EngineError` for a failed database operation."""
    diag = error.diag
    raised = diag.sqlstate == "P0001" or redact.raises(diag.context or "")
    primary = redact(diag.message_primary or type(error).__name__, raised=raised)
    names = [
        f"{label} {value}"
        for label, value in (
            ("schema", diag.schema_name),
            ("table", diag.table_name),
            ("column", diag.column_name),
            ("constraint", diag.constraint_name),
        )
        if value
    ]
    where = f" ({', '.join(names)})" if names else ""
    # A raised error's SQLSTATE is whatever its author chose, so it means only that.
    meaning = _USER_RAISED if raised else _MEANINGS.get(diag.sqlstate or "")
    if not diag.sqlstate:
        return EngineError(f"{action} failed: {primary}{where}")
    return EngineError(f"{action} failed: {labelled(diag.sqlstate, primary + where, meaning)}")


def _without_commands(tool: str, lines: list[str]) -> Iterator[str]:
    """The lines without the statements ``pg_restore`` quotes after an error.

    A ``Command was:`` block runs to the tool's next message. It can hold a
    whole function body, which would crowd out the lines that name the
    archive entry and the error.
    """
    quoted = False
    for line in lines:
        if line.startswith("Command was:"):
            quoted = True
        elif line.startswith(f"{tool}: "):
            quoted = False
        if not quoted:
            yield line


def tool_error(tool: str, status: int, stderr: str) -> EngineError:
    """An :class:`EngineError` for a failed PostgreSQL command-line tool.

    Its output is redacted, unless the status says the container runtime
    failed before the program ran (:func:`~datadouble.runtime.runtime_failure`).
    """
    keep = runtime_failure(status)
    raised = redact.raises(stderr)
    lines = [
        line.strip() if keep else redact(line.strip(), raised=raised)
        for line in _without_commands(tool, stderr.splitlines())
        if line.strip() and not line.strip().startswith(_NOISE)
    ]
    summary = "; ".join(lines[-3:]) or "no output"
    return EngineError(f"{tool} exited with status {status}: {summary}")
