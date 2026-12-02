# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Error messages that are safe to show and log.

Oracle messages can quote the data that caused them: a value that does not
convert or fit, and, where ``ERROR_MESSAGE_DETAILS`` is on, a second line
naming the row's key values (``row with column values (ID:1) already
exists``). Messages leaving this adapter keep the first line, with data
values hidden, and only the error codes of the lines after it; identifiers
in double quotes name objects rather than data and are kept (decisions 54
and 139). The code comes with a plain explanation where the adapter knows one
(decision 158).
"""

import re

from datadouble.engine import EngineError
from datadouble.redaction import Meaning, Redactor, explained, kinds
from datadouble_oracle.driver import Error

_CODE = re.compile(r"\b(?:ORA|DPY|PLS|TNS)-\d{4,5}\b")

# The shapes in which Oracle reports data values; the ``value`` group is
# hidden. Message texts are from Oracle's error reference
# (docs.oracle.com/en/error-help/db/ora-NNNNN), named by code; a new one is
# one more line. Any single-quoted string, a literal, is hidden anyway unless
# a kind word names it. ORA-00001 and ORA-12899 name only objects and lengths.
_VALUES = (
    r"string value containing (?P<value>.*?) to a number",  # ORA-01722
    r"invalid string value: (?P<value>.*)",  # ORA-03302, ORA-01722's detail
    r"value (?P<value>\S+) greater than specified precision",  # ORA-01438
    r"(?:column )?values \((?P<value>.*)\)",  # ORA-03301, ORA-00001's detail
)
# Words after which a single-quoted string names an object: ``file '/u01/x.dbf'``.
_NAMES = (kinds("file directory user role tablespace"),)

# A message a user raised (RAISE_APPLICATION_ERROR, ORA-20000 to ORA-20999)
# can quote any value, so every quoted string in it is hidden.
_RAISED = (r"\bORA-20\d{3}\b",)

# What the common error codes mean, added to the message. Oracle's codes are
# their own names.
_MEANINGS = {
    "ORA-00001": Meaning("a row repeats the value of a primary key or unique constraint"),
    "ORA-00054": Meaning("a lock another session holds was not granted"),
    "ORA-00060": Meaning(
        "two sessions waited for each other's locks; the server cancelled this statement"
    ),
    "ORA-00904": Meaning("no column has that name, or the name is not valid"),
    "ORA-00933": Meaning("the server could not parse a statement"),
    "ORA-00936": Meaning("the server could not parse a statement"),
    "ORA-00942": Meaning("no table or view has that name, or the user may not see it"),
    "ORA-00955": Meaning("an object of that name exists already"),
    "ORA-01017": Meaning("the server refused the user name or password"),
    "ORA-01031": Meaning("the user lacks a privilege the statement needs"),
    "ORA-01400": Meaning("a NOT NULL column was given NULL"),
    "ORA-01407": Meaning("a NOT NULL column was set to NULL"),
    "ORA-01438": Meaning("a number has more digits than the column allows"),
    "ORA-01555": Meaning("undo data a long query needed was overwritten (snapshot too old)"),
    "ORA-01652": Meaning("the temporary tablespace is full"),
    "ORA-01653": Meaning("a tablespace is full: the table cannot grow"),
    "ORA-01722": Meaning("a string does not convert to a number"),
    "ORA-01861": Meaning("a string does not match the date format it is read with"),
    "ORA-02291": Meaning("a row refers to a parent row that does not exist"),
    "ORA-02292": Meaning("other rows refer to the row being deleted"),
    "ORA-02449": Meaning("other tables' foreign keys refer to the table being dropped"),
    "ORA-03113": Meaning("the connection to the server broke; the server may have stopped"),
    "ORA-04091": Meaning("a trigger reads or changes the table whose change fired it"),
    "ORA-12541": Meaning("nothing listens for connections at that address"),
    "ORA-12899": Meaning("a value is longer than the column allows"),
    "ORA-54017": Meaning(
        "a statement gave a value to a virtual column, which the server computes from"
        " other columns; an anonymization rule cannot name one, so anonymize the columns"
        " it is computed from"
    ),
}

_redact = Redactor(values=_VALUES, names=_NAMES, marks="'", raised=_RAISED)


def redact(text: str) -> str:
    """The first line of ``text``, redacted, and the error codes of the lines after it.

    Data values and literals become ``…``; the later lines are reduced
    to their codes (such as ``ORA-27040``), which say what failed without data.
    """
    lines = text.strip().splitlines()
    if not lines:
        return ""
    first = _redact(lines[0], raised=_redact.raises(text))
    codes = [code for line in lines[1:] for code in _CODE.findall(line)]
    later = [code for code in dict.fromkeys(codes) if code not in first]
    return f"{first} (also {', '.join(later)})" if later else first


def database_error(error: Error, action: str) -> EngineError:
    """An :class:`EngineError` for a failed database operation."""
    arguments: tuple[object, ...] = error.args
    detail = arguments[0] if arguments else None
    message = getattr(detail, "message", None)
    if isinstance(message, str) and message:
        first = _CODE.findall(message.strip().partition("\n")[0])
        user = any(code.startswith("ORA-20") for code in first)
        hint = (
            " (a trigger or procedure raised this error itself, with RAISE_APPLICATION_ERROR)"
            if user
            else explained(first, _MEANINGS)
        )
        return EngineError(f"{action} failed: {redact(message)}{hint}")
    return EngineError(f"{action} failed: {type(error).__name__}")
