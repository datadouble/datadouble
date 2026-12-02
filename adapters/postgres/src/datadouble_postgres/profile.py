# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling for ``datadouble discover``: bounded, read-only queries.

Every connection is set read-only, in UTC with ISO dates, with a
``statement_timeout``, before the first query. Statistics come from
``pg_class``, without reading rows. A sample takes a share of a table's pages
with ``TABLESAMPLE SYSTEM``, sized from the row estimate (every page of a
table estimated at 100,000 rows or fewer), and picks rows from them at random
up to the row limit. Counts and maximums on a time column are asked only for
columns that lead a valid, non-partial B-tree index. A reference is checked
only between tables of one database, since a query cannot read across
databases.
"""

import datetime as dt
from collections.abc import Sequence

import psycopg
from psycopg import errors, sql

from datadouble.engine import (
    ProfileTimeoutError,
    SampleRow,
    TableStats,
    utc,
)
from datadouble.names import ColumnName, TableName
from datadouble_postgres.errors import database_error
from datadouble_postgres.render import Statement, database_of, unqualified

_STATS = """
SELECT n.nspname, c.relname,
       CASE WHEN c.relkind = 'r' THEN
                CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END
            ELSE (SELECT CASE WHEN bool_and(k.reltuples < 0) THEN NULL
                              ELSE sum(greatest(k.reltuples, 0))::bigint END
                  FROM pg_catalog.pg_partition_tree(c.oid) t
                  JOIN pg_catalog.pg_class k ON k.oid = t.relid
                  WHERE t.isleaf) END,
       CASE WHEN c.relkind = 'r' THEN pg_catalog.pg_total_relation_size(c.oid)
            ELSE (SELECT sum(pg_catalog.pg_total_relation_size(t.relid))::bigint
                  FROM pg_catalog.pg_partition_tree(c.oid) t) END
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%'
  AND n.nspname NOT LIKE 'pg\\_temp%'
ORDER BY 1, 2
"""

_INDEXED = """
SELECT DISTINCT n.nspname, c.relname, a.attname
FROM pg_catalog.pg_index i
JOIN pg_catalog.pg_class c ON c.oid = i.indrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_class x ON x.oid = i.indexrelid
JOIN pg_catalog.pg_am m ON m.oid = x.relam
JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
WHERE i.indkey[0] <> 0 AND m.amname = 'btree' AND i.indpred IS NULL AND i.indisvalid
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
ORDER BY 1, 2, 3
"""

_READ = 10
"""A reference check reads at most ten times as many child rows as values it wants."""

_OVERSAMPLE = 4
"""Pages are sampled for four times the rows wanted, since some pages hold few rows."""

_WHOLE = 100_000
"""Tables estimated at this many rows or fewer are sampled from every page: a few pages of
a small table hold too few rows to say anything."""

type Connection = psycopg.Connection[tuple[object, ...]]


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class PostgresProfile:
    """Implements :class:`datadouble.engine.Profile` over one connection per database."""

    def __init__(self, connections: dict[str, Connection]) -> None:
        """Profile through the source's connections, already read-only and time-limited."""
        self.connections = connections

    def fetch(
        self, database: str, statement: Statement, params: Sequence[object], action: str
    ) -> list[tuple[object, ...]]:
        """Run one query in a database; a cancelled query is a :class:`ProfileTimeoutError`."""
        try:
            with self.connections[database].cursor() as cursor:
                # Without parameters, a literal % in the query is not a placeholder.
                cursor.execute(statement, params or None)
                return cursor.fetchall() if cursor.description else []
        except errors.QueryCanceled:
            message = f"{action} ran past the time limit"
            raise ProfileTimeoutError(message) from None
        except psycopg.Error as error:
            raise database_error(error, action) from None

    def stats(self) -> tuple[TableStats, ...]:
        """Estimated rows and size, and indexed leading columns, from the catalog."""
        found: list[TableStats] = []
        for database in self.connections:
            indexed: dict[TableName, list[ColumnName]] = {}
            for schema, name, column in self.fetch(
                database, sql.SQL(_INDEXED), (), "reading indexes"
            ):
                table = TableName.of(database, str(schema), str(name))
                indexed.setdefault(table, []).append(ColumnName(str(column)))
            for schema, name, rows, size in self.fetch(
                database, sql.SQL(_STATS), (), "reading table statistics"
            ):
                table = TableName.of(database, str(schema), str(name))
                found.append(
                    TableStats(
                        table=table,
                        rows=None if rows is None else int(str(rows)),
                        bytes=None if size is None else int(str(size)),
                        indexed=tuple(indexed.get(table, ())),
                    )
                )
        return tuple(found)

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sequence[SampleRow]:
        """Up to ``rows`` rows, as text, chosen at random from a sample of the table's pages."""
        whole = estimate or 0
        percent = 100.0 if whole <= _WHOLE else min(100.0, 100.0 * _OVERSAMPLE * rows / whole)
        statement = sql.SQL(
            "SELECT {} FROM {} TABLESAMPLE SYSTEM (%s) ORDER BY random() LIMIT %s"
        ).format(
            sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(c)) for c in columns),
            unqualified(table),
        )
        found = self.fetch(database_of(table), statement, (percent, rows), f"sampling {table}")
        return [tuple(None if v is None else str(v) for v in row) for row in found]

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        """Rows at or after each cutoff, counted in one range scan from the earliest."""
        name = sql.Identifier(column)
        counts = sql.SQL(", ").join(
            sql.SQL("count(*) FILTER (WHERE {} >= %s)").format(name) for _ in cutoffs
        )
        statement = sql.SQL("SELECT {} FROM {} WHERE {} >= %s").format(
            counts, unqualified(table), name
        )
        params = (*cutoffs, min(cutoffs))
        found = self.fetch(database_of(table), statement, params, f"counting rows of {table}")
        return tuple(int(str(value)) for value in found[0])

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """The latest value of ``column``."""
        statement = sql.SQL("SELECT max({0}) FILTER (WHERE isfinite({0})) FROM {1}").format(
            sql.Identifier(column), unqualified(table)
        )
        found = self.fetch(database_of(table), statement, (), f"reading the newest {table} row")
        return utc(found[0][0])

    def matched(
        self, child: TableName, column: ColumnName, parent: TableName, key: ColumnName, rows: int
    ) -> tuple[int, int] | None:
        """How many of a sample of the child's values the parent's key holds."""
        if database_of(child) != database_of(parent):
            return None
        statement = sql.SQL(
            "SELECT count(*), count(p.{key}) FROM (SELECT DISTINCT v FROM"
            " (SELECT {column} AS v FROM (SELECT {column} FROM {child} LIMIT %s) r"
            " WHERE {column} IS NOT NULL LIMIT %s) s) d"
            " LEFT JOIN {parent} p ON p.{key} = d.v"
        ).format(
            key=sql.Identifier(key),
            column=sql.Identifier(column),
            child=unqualified(child),
            parent=unqualified(parent),
        )
        action = f"checking {child}.{column} against {parent}"
        found = self.fetch(database_of(child), statement, (rows * _READ, rows), action)
        return int(str(found[0][0])), int(str(found[0][1]))

    def since(self, column: ColumnName, days: int) -> str:
        """``"created_at" >= :as_of - interval '30 days'``."""
        return f"{_quoted(column)} >= :as_of - interval '{days} days'"


def prepare(connections: dict[str, Connection], timeout: int) -> PostgresProfile:
    """Make every connection read-only, with each statement limited to ``timeout`` seconds."""
    profile = PostgresProfile(connections)
    limit = sql.SQL("SET statement_timeout = {}").format(sql.Literal(timeout * 1000))
    for database in connections:
        action = f"preparing {database} for profiling"
        profile.fetch(database, sql.SQL("SET default_transaction_read_only = on"), (), action)
        profile.fetch(database, limit, (), action)
        profile.fetch(database, sql.SQL("SET TimeZone = 'UTC'"), (), action)
        profile.fetch(database, sql.SQL("SET DateStyle = 'ISO, YMD'"), (), action)
    return profile
