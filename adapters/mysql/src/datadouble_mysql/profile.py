# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling for ``datadouble discover``: bounded, read-only queries.

The connection is set read-only, with ``max_execution_time`` limiting every
``SELECT``, before the first query. Statistics come from
``information_schema``, refreshed from the storage engine rather than its
cache, without reading rows. MySQL has no page sampling, so a sample reads the
newest rows by a single-column primary key, through the key's index, or the
first rows the server returns for a table without one. Counts and maximums on
a time column are asked only for columns that lead a B-tree index. A reference
is checked between any two databases, since one query can read them all.
"""

import datetime as dt
from collections.abc import Sequence

import pymysql
from pymysql.connections import Connection

from datadouble.catalog import Catalog
from datadouble.engine import ProfileTimeoutError, SampleRow, TableStats, utc
from datadouble.names import ColumnName, TableName
from datadouble_mysql.errors import database_error
from datadouble_mysql.render import compose, qualified, quote

_READ = 10
"""A reference check reads at most ten times as many child rows as values it wants."""

_TIMEOUT_CODE = 3024
"""ER_QUERY_TIMEOUT: a statement ran past ``max_execution_time``."""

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


class MysqlProfile:
    """Implements :class:`datadouble.engine.Profile` over one connection."""

    def __init__(
        self, connection: Connection, databases: tuple[str, ...], catalog: Catalog
    ) -> None:
        """Profile through ``connection``, already read-only and time-limited."""
        self.connection = connection
        self.databases = databases
        self.catalog = catalog

    def fetch(
        self, statement: str, params: Sequence[object], action: str
    ) -> list[tuple[object, ...]]:
        """Run one query; one that ran past the limit is a :class:`ProfileTimeoutError`."""
        try:
            with self.connection.cursor() as cursor:
                cursor.execute(statement, tuple(params) or None)
                return [tuple(row) for row in cursor.fetchall()]
        except pymysql.MySQLError as error:
            if error.args and error.args[0] == _TIMEOUT_CODE:
                message = f"{action} ran past the time limit"
                raise ProfileTimeoutError(message) from None
            raise database_error(error, action) from None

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
    ) -> Sequence[SampleRow]:
        """Up to ``rows`` rows, as text: the newest by a single-column primary key."""
        del estimate
        found = self.catalog.table(table)
        key = found.primary_key if found else ()
        order = f" ORDER BY {quote(key[0])} DESC" if len(key) == 1 else ""
        selected = ", ".join(f"CAST({quote(c)} AS CHAR)" for c in columns)
        statement = compose("SELECT {} FROM {}{} LIMIT %s", selected, qualified(table), order)
        found_rows = self.fetch(statement, (rows,), f"sampling {table}")
        return [tuple(None if v is None else str(v) for v in row) for row in found_rows]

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

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """The latest value of ``column``, taken as UTC."""
        statement = compose("SELECT MAX({}) FROM {}", quote(column), qualified(table))
        found = self.fetch(statement, (), f"reading the newest {table} row")
        return utc(found[0][0])

    def matched(
        self, child: TableName, column: ColumnName, parent: TableName, key: ColumnName, rows: int
    ) -> tuple[int, int] | None:
        """How many of a sample of the child's values the parent's key holds."""
        statement = compose(
            "SELECT COUNT(*), COUNT(p.{0}) FROM (SELECT DISTINCT v FROM"
            " (SELECT {1} AS v FROM (SELECT {1} FROM {2} LIMIT %s) r"
            " WHERE {1} IS NOT NULL LIMIT %s) s) d"
            " LEFT JOIN {3} p ON p.{0} = d.v",
            quote(key),
            quote(column),
            qualified(child),
            qualified(parent),
        )
        action = f"checking {child}.{column} against {parent}"
        found = self.fetch(statement, (rows * _READ, rows), action)
        return int(str(found[0][0])), int(str(found[0][1]))

    def since(self, column: ColumnName, days: int) -> str:
        """```created_at` >= :as_of - INTERVAL 30 DAY``."""
        return f"{quote(column)} >= :as_of - INTERVAL {days} DAY"


def prepare(
    connection: Connection, databases: tuple[str, ...], catalog: Catalog, timeout: int
) -> MysqlProfile:
    """Make the connection read-only, with each ``SELECT`` limited to ``timeout`` seconds.

    The session's time zone is UTC, so ``TIMESTAMP`` columns compare and read in UTC.
    """
    profile = MysqlProfile(connection, databases, catalog)
    for statement in (
        "SET SESSION TRANSACTION READ ONLY",
        "SET SESSION information_schema_stats_expiry = 0",
        "SET SESSION time_zone = '+00:00'",
        compose("SET SESSION max_execution_time = {}", str(timeout * 1000)),
    ):
        profile.fetch(statement, (), "preparing the source for profiling")
    return profile
