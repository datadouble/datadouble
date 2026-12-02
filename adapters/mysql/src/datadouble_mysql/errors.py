# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Error messages that are safe to show and log.

MySQL messages can quote the data that caused them (``Duplicate entry 'x'
for key``, a value that does not fit). Messages leaving this adapter keep the
error number, the error's symbolic name and a plain explanation where the
adapter knows them, and the message with data values hidden; quoted object
names and identifiers in backticks are kept (decisions 54, 139 and 158).
"""

import re

import pymysql

from datadouble.engine import EngineError
from datadouble.redaction import Meaning, Redactor, explained, kinds, labelled
from datadouble.runtime import runtime_failure

_NOISE = ("mysql: [Warning]", "mysqldump: [Warning]", "Warning:")

# The shapes in which MySQL reports data values; the ``value`` group is
# hidden. Message texts are the server's (share/messages_to_clients.txt),
# named by error; a new one is one more line. Any other quoted string that no
# kind word names is hidden anyway. Data too long (1406), data truncated
# (1265) and out of range (1264) name only the column.
_VALUES = (
    r"Duplicate entry '(?P<value>.*)' for key",  # ER_DUP_ENTRY 1062
    # ER_TRUNCATED_WRONG_VALUE_FOR_FIELD 1366, ER_WRONG_VALUE 1525
    r"Incorrect [\w ]+? value: '(?P<value>.*)'(?= for column|$)",
    r"Truncated incorrect [\w ]+? value: '(?P<value>.*)'$",  # ER_TRUNCATED_WRONG_VALUE 1292
    r"can't be set to the value of '(?P<value>.*)'$",  # ER_WRONG_VALUE_FOR_VAR 1231
    r"Invalid \w+ character string: '(?P<value>.*)'$",  # ER_INVALID_CHARACTER_STRING 1300
    r"Cannot convert string '(?P<value>.*)' from",  # ER_CANNOT_CONVERT_STRING 3854
    r"near '(?P<value>.*)' at line \d+",  # ER_PARSE_ERROR 1064: the statement, literals and all
)
# What says a quoted string names an object: an account ('app'@'%'), a kind
# word (``column 'email'``), or a clause (``in 'field list'``).
_KINDS = (
    "table column key index constraint database schema user role procedure"
    " function trigger view event file directory tablespace partition"
    " plugin component engine server field"
)
_NAMES = (
    rf"{kinds('user role')}'[^']*'@",
    kinds(_KINDS),
    r"\bin\s+(?='[\w ]+ (?:list|clause|statement)')",
    # Duplicate column name 'x', Duplicate key name 'x', Can't DROP 'x'
    r"\b(?:column|key)\s+name\s+",
    r"\bDROP\s+",
)

# A message a user raised (SIGNAL or RESIGNAL) can quote any value after any
# word, so every quoted string in it is hidden. A trigger can SIGNAL with any
# error number, a real one such as 1062 included, and pymysql drops the
# SQLSTATE, so names are kept only in a message that matches, whole, the
# server's own text for its number; any other has every quoted string
# hidden. The texts are from share/messages_to_clients.txt; a quoted name is
# '[^']*', a quoted value '.*'.
_NAME = "'[^']*'"
_ACCOUNT = f"{_NAME}@{_NAME}"
# An unquoted name, as in ``The target table v of the UPDATE is not updatable``.
_BARE = r"[\w.`$]+"
TEMPLATES = {
    1044: f"Access denied for user {_ACCOUNT} to database {_NAME}",
    1045: rf"Access denied for user {_ACCOUNT} \(using password: (?:YES|NO)\)",
    1048: f"Column {_NAME} cannot be null",
    1049: f"Unknown database {_NAME}",
    1050: f"Table {_NAME} already exists",
    1051: f"Unknown table {_NAME}",
    1054: f"Unknown column {_NAME} in {_NAME}",
    1062: f"Duplicate entry '.*' for key {_NAME}",
    1064: (
        r"You have an error in your SQL syntax; check the manual that corresponds to your"
        r" (?:MySQL|MariaDB) server version for the right syntax to use near '.*' at line \d+"
    ),
    1142: rf"[\w ]+ command denied to user {_ACCOUNT} for table {_NAME}",
    1143: rf"[\w ]+ command denied to user {_ACCOUNT} for column {_NAME} in table {_NAME}",
    1146: f"Table {_NAME} doesn't exist",
    1231: f"Variable {_NAME} can't be set to the value of '.*'",
    1264: rf"Out of range value for column {_NAME} at row \d+",
    1265: rf"Data truncated for column {_NAME} at row \d+",
    1292: r"Truncated incorrect [\w ]+ value: '.*'",
    1300: r"Invalid \w+ character string: '.*'",
    1366: rf"Incorrect [\w ]+ value: '.*' for column {_NAME} at row \d+",
    1406: rf"Data too long for column {_NAME} at row \d+",
    1451: r"Cannot delete or update a parent row: a foreign key constraint fails \([^']*\)",
    1452: r"Cannot add or update a child row: a foreign key constraint fails \([^']*\)",
    1525: r"Incorrect [\w ]+ value: '.*'",
    3819: f"Check constraint {_NAME} is violated\\.",
    3854: r"Cannot convert string '.*' from \w+ to \w+",
    # Schema errors: they name objects and never quote data.
    1030: rf"Got error -?\d+ - {_NAME} from storage engine",
    1036: f"Table {_NAME} is read only",
    1052: rf"Column {_NAME} in [\w ]+ is ambiguous",
    1060: f"Duplicate column name {_NAME}",
    1061: f"Duplicate key name {_NAME}",
    1068: "Multiple primary key defined",
    1075: (
        "Incorrect table definition; there can be only one auto column and it must be"
        " defined as a key"
    ),
    1091: f"Can't DROP {_NAME}; check that column/key exists",
    1093: f"You can't specify target table {_NAME} for update in FROM clause",
    1109: rf"Unknown table {_NAME} in [\w ]+",
    1114: f"The table {_NAME} is full",
    1136: r"Column count doesn't match value count at row \d+",
    1205: "Lock wait timeout exceeded; try restarting transaction",
    1213: "Deadlock found when trying to get lock; try restarting transaction",
    1215: "Cannot add foreign key constraint",
    1227: (
        r"Access denied; you need \(at least one of\) the [\w ,]+ privilege\(s\)"
        r" for this operation"
    ),
    1288: rf"The target table {_BARE} of the [\w ]+ is not updatable",
    1305: rf"(?:FUNCTION|PROCEDURE) {_BARE} does not exist",
    1347: rf"{_NAME} is not [\w ]+",
    1356: (
        rf"View {_NAME} references invalid table\(s\) or column\(s\) or function\(s\)"
        r" or definer/invoker of view lack rights to use them"
    ),
    1364: f"Field {_NAME} doesn't have a default value",
    1449: rf"The user specified as a definer \({_ACCOUNT}\) does not exist",
    1471: rf"The target table {_BARE} of the [\w ]+ is not insertable-into",
    1822: (
        f"Failed to add the foreign key constraint\\. Missing index for constraint {_NAME}"
        f" in the referenced table {_NAME}"
    ),
    1824: f"Failed to open the referenced table {_NAME}",
    2006: r"MySQL server has gone away(?: \([^']*\))?",
    2013: r"Lost connection to MySQL server during query(?: \([^']*\))?",
    3102: f"Expression of generated column {_NAME} contains a disallowed function\\.?",
    3104: r"Cannot define foreign key with [\w ]+ clause on a generated column\.",
    3105: f"The value specified for generated column {_NAME} in table {_NAME} is not allowed\\.",
    3106: f"{_NAME} is not supported for generated columns\\.",
    3107: f"Generated column {_NAME} cannot refer to auto-increment column\\.",
    3108: f"Column {_NAME} has a generated column dependency\\.",
    3730: (
        f"Cannot drop table {_NAME} referenced by a foreign key constraint {_NAME}"
        f" on table {_NAME}\\."
    ),
    3780: (
        f"Referencing column {_NAME} and referenced column {_NAME} in foreign key"
        f" constraint {_NAME} are incompatible\\."
    ),
}

# What the common errors mean, by number: the server's symbolic name and a
# plain explanation, added to the message.
MEANINGS = {
    1030: Meaning("the storage engine reported an operating-system error", "ER_GET_ERRNO"),
    1036: Meaning("the table cannot be written", "ER_OPEN_AS_READONLY"),
    1044: Meaning("the account may not use that database", "ER_DBACCESS_DENIED_ERROR"),
    1045: Meaning("the server refused the user name or password", "ER_ACCESS_DENIED_ERROR"),
    1048: Meaning("a NOT NULL column was given NULL", "ER_BAD_NULL_ERROR"),
    1049: Meaning("no database has that name", "ER_BAD_DB_ERROR"),
    1050: Meaning("a table of that name exists already", "ER_TABLE_EXISTS_ERROR"),
    1051: Meaning("no table has that name", "ER_BAD_TABLE_ERROR"),
    1052: Meaning("a column name matches columns of more than one table", "ER_NON_UNIQ_ERROR"),
    1054: Meaning("no column has that name", "ER_BAD_FIELD_ERROR"),
    1060: Meaning("a table definition names a column twice", "ER_DUP_FIELDNAME"),
    1061: Meaning("a table definition names an index twice", "ER_DUP_KEYNAME"),
    1062: Meaning("a row repeats the value of a unique key", "ER_DUP_ENTRY"),
    1064: Meaning("the server could not parse a statement", "ER_PARSE_ERROR"),
    1068: Meaning("a table definition has two primary keys", "ER_MULTIPLE_PRI_KEY"),
    1075: Meaning("an AUTO_INCREMENT column is missing its key", "ER_WRONG_AUTO_KEY"),
    1091: Meaning("there is no column or index of that name to drop", "ER_CANT_DROP_FIELD_OR_KEY"),
    1093: Meaning("a statement reads the table it changes in a subquery", "ER_UPDATE_TABLE_USED"),
    1109: Meaning("a statement names a table it does not use", "ER_UNKNOWN_TABLE"),
    1114: Meaning("the table, or the disk under it, is full", "ER_RECORD_FILE_FULL"),
    1136: Meaning(
        "an INSERT gives more or fewer values than columns", "ER_WRONG_VALUE_COUNT_ON_ROW"
    ),
    1142: Meaning("the account lacks a privilege on the table", "ER_TABLEACCESS_DENIED_ERROR"),
    1143: Meaning("the account lacks a privilege on the column", "ER_COLUMNACCESS_DENIED_ERROR"),
    1146: Meaning("no table has that name", "ER_NO_SUCH_TABLE"),
    1205: Meaning(
        "a statement waited too long for a row lock another session held",
        "ER_LOCK_WAIT_TIMEOUT",
    ),
    1213: Meaning(
        "two sessions waited for each other's locks; the server cancelled this one",
        "ER_LOCK_DEADLOCK",
    ),
    1215: Meaning(
        "a foreign key's columns do not match the referenced ones", "ER_CANNOT_ADD_FOREIGN"
    ),
    1227: Meaning(
        "the account lacks a privilege the statement needs", "ER_SPECIFIC_ACCESS_DENIED_ERROR"
    ),
    1231: Meaning(
        "a server variable was given a value it does not accept", "ER_WRONG_VALUE_FOR_VAR"
    ),
    1264: Meaning("a value is outside the range of the column's type", "ER_WARN_DATA_OUT_OF_RANGE"),
    1265: Meaning("a value was cut short to fit the column", "WARN_DATA_TRUNCATED"),
    1288: Meaning("the target is a view that cannot be updated", "ER_NON_UPDATABLE_TABLE"),
    1292: Meaning("a value does not convert to the type it is used as", "ER_TRUNCATED_WRONG_VALUE"),
    1300: Meaning("a string is not valid in its character set", "ER_INVALID_CHARACTER_STRING"),
    1305: Meaning("no stored function or procedure has that name", "ER_SP_DOES_NOT_EXIST"),
    1347: Meaning("the object is not of the kind the statement needs", "ER_WRONG_OBJECT"),
    1356: Meaning(
        "a view refers to a table, column or function that is missing, or its definer lacks rights",
        "ER_VIEW_INVALID",
    ),
    1364: Meaning(
        "a NOT NULL column without a default was given no value", "ER_NO_DEFAULT_FOR_FIELD"
    ),
    1366: Meaning(
        "a value does not convert to the column's type",
        "ER_TRUNCATED_WRONG_VALUE_FOR_FIELD",
    ),
    1406: Meaning("a value is longer than the column allows", "ER_DATA_TOO_LONG"),
    1449: Meaning("a view, routine or trigger's definer account is missing", "ER_NO_SUCH_USER"),
    1451: Meaning("a row other rows refer to was deleted or changed", "ER_ROW_IS_REFERENCED_2"),
    1452: Meaning("a row refers to a parent row that does not exist", "ER_NO_REFERENCED_ROW_2"),
    1471: Meaning("the target is a view that cannot take inserts", "ER_NON_INSERTABLE_TABLE"),
    1525: Meaning("a value is not valid for its type", "ER_WRONG_VALUE"),
    1644: Meaning(
        "a trigger or stored routine raised this error itself, with SIGNAL",
        "ER_SIGNAL_EXCEPTION",
    ),
    1822: Meaning("a foreign key's referenced columns have no index", "ER_FK_NO_INDEX_PARENT"),
    1824: Meaning("a foreign key refers to a table that is missing", "ER_FK_CANNOT_OPEN_PARENT"),
    2006: Meaning(
        "the connection to the server closed; the server may have stopped or restarted",
        "CR_SERVER_GONE_ERROR",
    ),
    2013: Meaning(
        "the connection to the server broke during a statement; the server may have"
        " stopped, run out of memory or hit a timeout",
        "CR_SERVER_LOST",
    ),
    3102: Meaning(
        "a generated column's expression uses a function generated columns may not use",
        "ER_GENERATED_COLUMN_FUNCTION_IS_NOT_ALLOWED",
    ),
    3104: Meaning(
        "a foreign key on a generated column uses an action it may not use",
        "ER_WRONG_FK_OPTION_FOR_GENERATED_COLUMN",
    ),
    3105: Meaning(
        "a statement gave a value to a generated column, which the server computes from"
        " other columns; an anonymization rule cannot name one, so anonymize the columns"
        " it is computed from",
        "ER_NON_DEFAULT_VALUE_FOR_GENERATED_COLUMN",
    ),
    3106: Meaning(
        "the statement does something generated columns do not support",
        "ER_UNSUPPORTED_ACTION_ON_GENERATED_COLUMN",
    ),
    3107: Meaning(
        "a generated column's expression reads an AUTO_INCREMENT column",
        "ER_GENERATED_COLUMN_REF_AUTO_INC",
    ),
    3108: Meaning(
        "a generated column is computed from this column, so it cannot be dropped or renamed",
        "ER_DEPENDENT_BY_GENERATED_COLUMN",
    ),
    3730: Meaning(
        "another table's foreign key refers to the table being dropped",
        "ER_FK_CANNOT_DROP_PARENT",
    ),
    3780: Meaning(
        "a foreign key's columns and the referenced ones differ in type, length,"
        " character set or collation",
        "ER_FK_INCOMPATIBLE_COLUMNS",
    ),
    3819: Meaning("a row fails a CHECK constraint", "ER_CHECK_CONSTRAINT_VIOLATED"),
    3854: Meaning(
        "a string's bytes are not valid in the character set it is converted to",
        "ER_CANNOT_CONVERT_STRING",
    ),
}
_KNOWN = {code: re.compile(text, re.DOTALL) for code, text in TEMPLATES.items()}
# The client's line for a server error: ERROR 1062 (23000) at line 1: ...
_CLIENT = re.compile(r"ERROR (?P<code>\d+) \(\w+\)(?: at line \d+)?[^:]*: (?P<message>.*)")
# mysqldump's: Got error: 1146: Table 'shop.t' doesn't exist when using LOCK TABLES
_DUMP = re.compile(r"Got error: (?P<code>\d+): (?P<message>.*?)(?: when [\w ]+)?$")


def _error_line(line: str) -> re.Match[str] | None:
    """The code and message of a client's or mysqldump's line for a server error."""
    return _CLIENT.search(line) or _DUMP.search(line)


# SIGNAL's SQLSTATE class 45 and error 1644, as the client prints them.
_RAISED = (r"\b1644\b", r"\(45\d{3}\)")

redact = Redactor(values=_VALUES, names=_NAMES, marks="'\"", raised=_RAISED)
"""Hide the data values in a MySQL message, keeping the objects it names."""


def genuine(code: object, message: str) -> bool:
    """Whether ``message`` is the server's own text for error ``code``, not a user's."""
    known = _KNOWN.get(code) if isinstance(code, int) else None
    return known is not None and known.fullmatch(message.strip()) is not None


def _raised_in_client(output: str) -> bool:
    """Whether the client's output holds an error a user may have raised.

    Each ``ERROR n (state)`` line, and mysqldump's ``Got error: n:`` line
    (with its trailing ``when ...``), must be the server's own text for ``n``,
    and the whole of its error: a further line before the next one could be
    a user's text continuing it.
    """
    lines = [
        line.strip()
        for line in output.splitlines()
        if line.strip() and not line.strip().startswith(_NOISE)
    ]
    for index, line in enumerate(lines):
        match = _error_line(line)
        if match is None:
            continue
        rest = lines[index + 1 :]
        follows = bool(rest) and _error_line(rest[0]) is None
        if follows or not genuine(int(match["code"]), match["message"]):
            return True
    return False


def _meaning(code: object) -> Meaning | None:
    return MEANINGS.get(code) if isinstance(code, int) else None


_PAIR = 2
"""pymysql's error arguments: the error number, then the message."""


def database_error(
    error: pymysql.MySQLError, action: str, *, unraised: bool = False
) -> EngineError:
    """An :class:`EngineError` for a failed database operation.

    The message names the error and says what it means, where the adapter
    knows. With ``unraised``, the caller vouches that no user code ran in the
    statement (no trigger, routine or user SQL), so the message cannot be a
    user's own and keeps the objects it names even when it is not a known
    template (decision 158). Data values are hidden either way.
    """
    arguments: tuple[object, ...] = error.args
    if len(arguments) < _PAIR:
        return EngineError(f"{action} failed: {type(error).__name__}")
    code, detail = arguments[0], str(arguments[1])
    raised = not unraised and not genuine(code, detail)
    return EngineError(
        f"{action} failed: {labelled(code, redact(detail, raised=raised), _meaning(code))}"
    )


def tool_error(tool: str, status: int, stderr: str) -> EngineError:
    """An :class:`EngineError` for a failed MySQL command-line tool.

    Its output is redacted, unless the status says the container runtime
    failed before the program ran (:func:`~datadouble.runtime.runtime_failure`).
    """
    keep = runtime_failure(status)
    raised = redact.raises(stderr) or _raised_in_client(stderr)
    lines = [
        line.strip() if keep else redact(line.strip(), raised=raised)
        for line in stderr.splitlines()
        if line.strip() and not line.strip().startswith(_NOISE)
    ]
    summary = "; ".join(lines[-3:]) or "no output"
    codes = [int(m["code"]) for line in reversed(lines) if (m := _error_line(line))]
    note = "" if keep else explained(codes, MEANINGS)
    return EngineError(f"{tool} exited with status {status}: {summary}{note}")
