# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling for ``datadouble survey``: bounded, read-only queries.

The connection is set read-only, with ``max_execution_time`` limiting every
``SELECT``, before the first query. Statistics come from
``information_schema``, refreshed from the storage engine rather than its
cache, without reading rows. MySQL has no page sampling, so a sample reads the
newest rows by a single-column primary key, through the key's index, or the
first rows the server returns for a table without one. Counts and maximums on
a time column are asked only for columns that lead a B-tree index. A reference
is checked between any two databases, since one query can read them all.

A long survey can leave the connection idle long enough for the server,
or something between it and Datadouble, to drop it. A query that finds the
connection lost reconnects, sets the session up again and runs once more,
with a warning.
"""

import datetime as dt
import secrets
from collections.abc import Mapping, Sequence

import pymysql
from pymysql.connections import Connection

from datadouble import progress
from datadouble.catalog import Catalog, ColumnKind
from datadouble.engine import (
    ProfileTimeoutError,
    Sample,
    SampleMethod,
    SampleRow,
    Selection,
    TableStats,
    Typed,
    utc,
)
from datadouble.names import ColumnName, TableName
from datadouble_mysql.errors import database_error
from datadouble_mysql.render import compose, native, qualified, quote

_READ = 10
_RUNS = 8
"""Runs a spread sample reads from random points across the key, besides the newest."""
"""A reference check reads at most ten times as many child rows as values it wants."""
_TYPED_READ = 100
"""The same for one type of a polymorphic column, whose rows lie among those of other types."""

_TIMEOUT_CODE = 3024
"""ER_QUERY_TIMEOUT: a statement ran past ``max_execution_time``."""

_LOST_CODES = frozenset({2006, 2013})
"""CR_SERVER_GONE_ERROR and CR_SERVER_LOST."""

_STATS = """
SELECT t.TABLE_SCHEMA, t.TABLE_NAME, t.TABLE_ROWS, t.DATA_LENGTH + t.INDEX_LENGTH, t.UPDATE_TIME
FROM information_schema.TABLES t
WHERE t.TABLE_TYPE = 'BASE TABLE' AND t.TABLE_SCHEMA IN ({})
ORDER BY 1, 2
"""

_INDEXED = """
SELECT DISTINCT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME
FROM information_schema.STATISTICS
WHERE SEQ_IN_INDEX = 1 AND INDEX_TYPE = 'BTREE' AND COLUMN_NAME IS NOT NULL
  AND TABLE_SCHEMA IN ({})
ORDER BY 1, 2, 3
"""


_UNICODE = frozenset({"utf8mb4", "utf16", "utf16le", "utf32", "binary"})
"""Character sets that hold every character, so an inquiry needn't check them."""

_CHARSETS = """
SELECT COLUMN_NAME, CHARACTER_SET_NAME
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND CHARACTER_SET_NAME IS NOT NULL
ORDER BY ORDINAL_POSITION
"""

type Params = Sequence[object] | Mapping[str, object]
"""Positional parameters, or named ones for statements with spec SQL in them."""


class MysqlProfile:
    """Implements :class:`datadouble.engine.Inquiring` over one connection."""

    def __init__(
        self, connection: Connection, databases: tuple[str, ...], catalog: Catalog
    ) -> None:
        """Profile through ``connection``, already read-only and time-limited."""
        self.connection = connection
        self.databases = databases
        self.catalog = catalog

    timeout: int = 0
    """Seconds each ``SELECT`` may run, set again on a new connection."""

    def fetch(self, statement: str, params: Params, action: str) -> list[tuple[object, ...]]:
        """Run one query; one that ran past the limit is a :class:`ProfileTimeoutError`.

        On a lost connection, reconnect and run it once more.
        """
        try:
            return self._run(statement, params)
        except pymysql.MySQLError as error:
            if not lost(error):
                raise _failed(error, action) from None
        progress.note(f"the source dropped the connection while {action}; reconnecting")
        try:
            # The same connection, opened again with the settings it was made with.
            self.connection.connect()
            self.settle()
            return self._run(statement, params)
        except pymysql.MySQLError as error:
            raise _failed(error, action) from None

    def _run(self, statement: str, params: Params) -> list[tuple[object, ...]]:
        with self.connection.cursor() as cursor:
            if isinstance(params, Mapping):
                cursor.execute(statement, dict(params))
            else:
                cursor.execute(statement, tuple(params) or None)
            return [tuple(row) for row in cursor.fetchall()]

    def settings(self) -> tuple[str, ...]:
        """What makes the session read-only, in UTC, with each ``SELECT`` time-limited."""
        return (
            "SET SESSION TRANSACTION READ ONLY",
            "SET SESSION information_schema_stats_expiry = 0",
            "SET SESSION time_zone = '+00:00'",
            compose("SET SESSION max_execution_time = {}", str(self.timeout * 1000)),
        )

    def settle(self) -> None:
        """Set a new connection up as :func:`prepare` set up the first."""
        for statement in self.settings():
            self._run(statement, ())

    def stats(self) -> tuple[TableStats, ...]:
        """Estimated rows and size, last write time and indexed leading columns."""
        marks = ", ".join(["%s"] * len(self.databases))
        indexed: dict[TableName, list[ColumnName]] = {}
        for schema, name, column in self.fetch(
            compose(_INDEXED, marks), self.databases, "reading indexes"
        ):
            indexed.setdefault(TableName.of(str(schema), str(name)), []).append(
                ColumnName(str(column))
            )
        found: list[TableStats] = []
        for schema, name, rows, size, updated in self.fetch(
            compose(_STATS, marks), self.databases, "reading table statistics"
        ):
            table = TableName.of(str(schema), str(name))
            found.append(
                TableStats(
                    table=table,
                    rows=None if rows is None else int(str(rows)),
                    bytes=None if size is None else int(str(size)),
                    written=utc(updated),
                    indexed=tuple(indexed.get(table, ())),
                )
            )
        return tuple(found)

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        """Up to ``rows`` rows, as text, spread across a single-column integer key.

        A table no bigger than the sample is read whole. Otherwise each read is a
        short run from a random point of the key, plus the newest run, so old rows
        count as much as new ones; every read is an index seek. Without an integer
        key the newest rows by the key are read, and without a key the first rows.
        """
        selected = ", ".join(f"CAST({quote(c)} AS CHAR)" for c in columns)
        action = f"sampling {table}"
        if estimate is not None and estimate <= rows:
            statement = compose("SELECT {} FROM {} LIMIT %s", selected, qualified(table))
            found = self.fetch(statement, (rows + 1,), action)
            if len(found) <= rows:
                return Sample(_text(found), SampleMethod.WHOLE)
        key, integer = self._key(table)
        if key is None:
            statement = compose("SELECT {} FROM {} LIMIT %s", selected, qualified(table))
            return Sample(_text(self.fetch(statement, (rows,), action)), SampleMethod.FIRST)
        if not integer:
            statement = compose(
                "SELECT {} FROM {} ORDER BY {} DESC LIMIT %s",
                selected,
                qualified(table),
                quote(key),
            )
            return Sample(_text(self.fetch(statement, (rows,), action)), SampleMethod.NEWEST)
        return Sample(self._spread(table, key, selected, rows, action), SampleMethod.SPREAD)

    def _key(self, table: TableName) -> tuple[ColumnName | None, bool]:
        """The table's single-column primary key, if any, and whether it's an integer."""
        found = self.catalog.table(table)
        if found is None or len(found.primary_key) != 1:
            return None, False
        (key,) = found.primary_key
        kind = next((c.kind for c in found.columns if c.name == key), None)
        return key, kind is ColumnKind.INTEGER

    def _starts(self, table: TableName, key: ColumnName, count: int) -> list[int]:
        """``count`` random points between the key's smallest and largest values."""
        statement = compose("SELECT MIN({0}), MAX({0}) FROM {1}", quote(key), qualified(table))
        ((low, high),) = self.fetch(statement, (), f"reading the key range of {table}")
        if low is None or high is None:
            return []
        first, last = int(str(low)), int(str(high))
        return sorted(first + secrets.randbelow(last - first + 1) for _ in range(count))

    def _spread(
        self, table: TableName, key: ColumnName, selected: str, rows: int, action: str
    ) -> list[SampleRow]:
        per = -(-rows // (_RUNS + 1))
        newest = compose(
            "SELECT {0}, {1} FROM {2} ORDER BY {0} DESC LIMIT %s",
            quote(key),
            selected,
            qualified(table),
        )
        later = compose(
            "SELECT {0}, {1} FROM {2} WHERE {0} >= %s ORDER BY {0} LIMIT %s",
            quote(key),
            selected,
            qualified(table),
        )
        found: dict[str, tuple[object, ...]] = {}
        for row in self.fetch(newest, (per,), action):
            found.setdefault(str(row[0]), row[1:])
        for start in self._starts(table, key, _RUNS):
            for row in self.fetch(later, (start, per), action):
                found.setdefault(str(row[0]), row[1:])
        if len(found) < rows:
            # Runs that overlap, or start near the key's end, find fewer rows. The
            # newest ``rows`` rows are enough on their own, so the sample is full.
            for row in self.fetch(newest, (rows,), action):
                found.setdefault(str(row[0]), row[1:])
        return _text(list(found.values())[:rows])

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        """Up to ``rows`` non-empty values of ``column``, from a random point of the key on."""
        del estimate
        value = compose("CAST({} AS CHAR)", quote(column))
        where = compose("{} IS NOT NULL AND {} <> ''", quote(column), value)
        action = f"sampling {table}.{column}"
        key, integer = self._key(table)
        starts = self._starts(table, key, 1) if key is not None and integer else []
        if key is None or not starts:
            statement = compose(
                "SELECT {} FROM {} WHERE {} LIMIT %s", value, qualified(table), where
            )
            return [str(row[0]) for row in self.fetch(statement, (rows,), action)]
        after = compose(
            "SELECT {} FROM {} WHERE {} >= %s AND {} ORDER BY {} LIMIT %s",
            value,
            qualified(table),
            quote(key),
            where,
            quote(key),
        )
        before = compose(
            "SELECT {} FROM {} WHERE {} < %s AND {} ORDER BY {} DESC LIMIT %s",
            value,
            qualified(table),
            quote(key),
            where,
            quote(key),
        )
        found = [str(row[0]) for row in self.fetch(after, (starts[0], rows), action)]
        if len(found) < rows:
            found += [
                str(row[0]) for row in self.fetch(before, (starts[0], rows - len(found)), action)
            ]
        return found

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        """Rows at or after each cutoff, compared in UTC, in one range scan from the earliest."""
        sums = ", ".join(f"COALESCE(SUM({quote(column)} >= %s), 0)" for _ in cutoffs)
        statement = compose(
            "SELECT {} FROM {} WHERE {} >= %s", sums, qualified(table), quote(column)
        )
        moments = tuple(c.astimezone(dt.UTC).replace(tzinfo=None) for c in cutoffs)
        found = self.fetch(statement, (*moments, min(moments)), f"counting rows of {table}")
        return tuple(int(str(value)) for value in found[0])

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        """Distinct references at or after each cutoff, compared in UTC, in one range scan."""
        counts = ", ".join(
            f"COUNT(DISTINCT CASE WHEN {quote(column)} >= %s THEN {quote(reference)} END)"
            for _ in cutoffs
        )
        statement = compose(
            "SELECT {} FROM {} WHERE {} >= %s", counts, qualified(table), quote(column)
        )
        moments = tuple(c.astimezone(dt.UTC).replace(tzinfo=None) for c in cutoffs)
        action = f"counting {table}'s parents by window"
        found = self.fetch(statement, (*moments, min(moments)), action)
        return tuple(int(str(value)) for value in found[0])

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """The latest value of ``column``, taken as UTC."""
        statement = compose("SELECT MAX({}) FROM {}", quote(column), qualified(table))
        found = self.fetch(statement, (), f"reading the newest {table} row")
        return utc(found[0][0])

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        """How many of a sample of the child's values the parent's key holds."""
        typed, column = (column, column.column) if isinstance(column, Typed) else (None, column)
        statement = compose(
            "SELECT COUNT(*), COUNT(p.{0}) FROM (SELECT DISTINCT v FROM"
            " (SELECT {1} AS v FROM (SELECT {1}{4} FROM {2} LIMIT %s) r"
            " WHERE {1} IS NOT NULL{5} LIMIT %s) s) d"
            " LEFT JOIN {3} p ON p.{0} = d.v",
            quote(key),
            quote(column),
            qualified(child),
            qualified(parent),
            "" if typed is None else compose(", {}", quote(typed.type)),
            "" if typed is None else compose(" AND {} = %s", quote(typed.type)),
        )
        action = f"checking {child}.{column} against {parent}"
        chosen = () if typed is None else (typed.value,)
        read = rows * (_READ if typed is None else _TYPED_READ)
        found = self.fetch(statement, (read, *chosen, rows), action)
        return int(str(found[0][0])), int(str(found[0][1]))

    def since(self, column: ColumnName, days: int) -> str:
        """```created_at` >= :as_of - INTERVAL 30 DAY``."""
        return f"{quote(column)} >= :as_of - INTERVAL {days} DAY"

    def equals(self, typed: Typed) -> str:
        """```subject_type` = 'Order'``, escaped as the session's SQL mode reads it."""
        value = typed.value.replace("'", "''")
        if "\\" in value:
            mode = self.fetch("SELECT @@SESSION.sql_mode", (), "reading the SQL mode")
            if "NO_BACKSLASH_ESCAPES" not in str(mode[0][0]).split(","):
                value = value.replace("\\", "\\\\")
        return f"{quote(typed.type)} = '{value}'"

    def count(self, table: TableName, where: str | None, as_of: dt.datetime) -> int:
        """Rows that match the driver's condition, with ``:as_of`` bound, or every row."""
        filtered = "" if where is None else compose(" WHERE ({})", native(where))
        statement = compose("SELECT COUNT(*) FROM {}{}", _named(qualified(table)), filtered)
        found = self.fetch(statement, {"as_of": _naive(as_of)}, f"counting {table}")
        return int(str(found[0][0]))

    def matching(
        self, table: TableName, column: ColumnName, rows: int, selection: Selection
    ) -> Sequence[SampleRow]:
        """The first rows that match, as text: the column, and the expression over each row."""
        selected = compose("CAST({} AS CHAR)", _named(quote(column)))
        if selection.expression is not None:
            selected += compose(", CAST(({}) AS CHAR)", native(selection.expression))
        filtered = (
            "" if selection.where is None else compose(" WHERE ({})", native(selection.where))
        )
        statement = compose(
            "SELECT {} FROM {}{} LIMIT %(rows)s", selected, _named(qualified(table)), filtered
        )
        params = {"as_of": _naive(selection.as_of), "rows": rows}
        return _text(self.fetch(statement, params, f"reading {table}.{column}"))

    def charsets(self, table: TableName) -> Mapping[ColumnName, str]:
        """Each column's character set, from the catalog, leaving out those that hold everything."""
        found = self.fetch(
            _CHARSETS, (table.outermost, table.name), f"reading the character sets of {table}"
        )
        return {
            ColumnName(str(name)): str(charset)
            for name, charset in found
            if str(charset) not in _UNICODE
        }


def _named(identifier: str) -> str:
    """A quoted identifier in a statement with named parameters, its ``%`` escaped.

    PyMySQL reads every ``%`` in such a statement as the start of a parameter.
    """
    return identifier.replace("%", "%%")


def _naive(moment: dt.datetime) -> dt.datetime:
    """``moment`` in UTC without its zone, as the session, set to UTC, reads times."""
    return moment.astimezone(dt.UTC).replace(tzinfo=None)


def prepare(
    connection: Connection, databases: tuple[str, ...], catalog: Catalog, timeout: int
) -> MysqlProfile:
    """Make the connection read-only, with each ``SELECT`` limited to ``timeout`` seconds.

    The session's time zone is UTC, so ``TIMESTAMP`` columns compare and read in UTC.
    """
    profile = MysqlProfile(connection, databases, catalog)
    profile.timeout = timeout
    for statement in profile.settings():
        profile.fetch(statement, (), "preparing the source for profiling")
    return profile


def lost(error: pymysql.MySQLError) -> bool:
    """Whether ``error`` means the connection is gone, including pymysql's empty ``(0, '')``."""
    code = error.args[0] if error.args else 0
    if code in _LOST_CODES:
        return True
    return isinstance(error, pymysql.err.InterfaceError) and not code


def _failed(error: pymysql.MySQLError, action: str) -> Exception:
    if error.args and error.args[0] == _TIMEOUT_CODE:
        return ProfileTimeoutError(f"{action} ran past the time limit")
    return database_error(error, action)


def _text(rows: Sequence[tuple[object, ...]]) -> list[SampleRow]:
    return [tuple(None if v is None else str(v) for v in row) for row in rows]
