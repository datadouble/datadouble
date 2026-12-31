# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling for ``datadouble survey``: bounded, read-only queries.

Every connection is set read-only, in UTC with ISO dates, with a
``statement_timeout``, before the first query. Statistics come from
``pg_class``, without reading rows. A sample takes a share of a table's pages
with ``TABLESAMPLE SYSTEM``, sized from the row estimate (every page of a
table estimated at 100,000 rows or fewer), and picks rows from them at random
up to the row limit. Counts and maximums on a time column are asked only for
columns that lead a valid, non-partial B-tree index. A reference is checked
only between tables of one database, since a query cannot read across
databases.

A long survey can leave a connection idle long enough for the server,
or something between it and Datadouble, to drop it. A query that finds its
connection lost opens a new one, sets it up again and runs once more, with a
warning.
"""

import datetime as dt
from collections.abc import Callable, Mapping, Sequence

import psycopg
from psycopg import errors, sql

from datadouble import progress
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
from datadouble_postgres.errors import database_error
from datadouble_postgres.render import Statement, database_of, native, unqualified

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

_TYPED_READ = 100
"""How many times as many rows a check reads for one type of a polymorphic column, whose rows
lie among those of other types."""
_READ = 10
"""A reference check reads at most ten times as many child rows as values it wants."""

_OVERSAMPLE = 4
"""Pages are sampled for four times the rows wanted, since some pages hold few rows."""

_WHOLE = 100_000
"""Tables estimated at this many rows or fewer are sampled from every page: a few pages of
a small table hold too few rows to say anything."""

_SPARSE_OVERSAMPLE = 40
"""A sparse column's top-up samples ten times more pages, since most rows hold nothing."""

_ALL = 100.0
"""Every page, as a ``TABLESAMPLE`` percentage."""

_UNICODE = frozenset({"UTF8", "SQL_ASCII"})
"""Encodings an inquiry needn't check: UTF-8 holds every character, and SQL_ASCII
stores bytes without checking them."""

_ENCODING = """
SELECT pg_catalog.pg_encoding_to_char(encoding) FROM pg_catalog.pg_database
WHERE datname = pg_catalog.current_database()
"""

_TEXT_COLUMNS = """
SELECT a.attname
FROM pg_catalog.pg_attribute a
JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
  AND (t.typcategory = 'S' OR t.typname IN ('json', 'jsonb'))
ORDER BY a.attnum
"""

type Connection = psycopg.Connection[tuple[object, ...]]
type Params = Sequence[object] | Mapping[str, object]


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class PostgresProfile:
    """Implements :class:`datadouble.engine.Profile` over one connection per database."""

    def __init__(
        self,
        connections: dict[str, Connection],
        timeout: int = 0,
        reopen: Callable[[str], Connection] | None = None,
    ) -> None:
        """Profile through the source's connections; ``reopen`` replaces a lost one."""
        self.connections = connections
        self.timeout = timeout
        self.reopen = reopen
        self.opened: list[Connection] = []

    def fetch(
        self, database: str, statement: Statement, params: Params, action: str
    ) -> list[tuple[object, ...]]:
        """Run one query in a database; a cancelled query is a :class:`ProfileTimeoutError`.

        On a lost connection, open a new one and run the query once more.
        """
        try:
            return self._run(database, statement, params)
        except errors.QueryCanceled:
            message = f"{action} ran past the time limit"
            raise ProfileTimeoutError(message) from None
        except psycopg.Error as error:
            if self.reopen is None or not self.connections[database].broken:
                raise database_error(error, action) from None
        progress.note(f"the source dropped the connection while {action}; reconnecting")
        try:
            connection = self.reopen(database)
            self.opened.append(connection)
            self.connections[database] = connection
            self.settle(database)
            return self._run(database, statement, params)
        except errors.QueryCanceled:
            message = f"{action} ran past the time limit"
            raise ProfileTimeoutError(message) from None
        except psycopg.Error as error:
            raise database_error(error, action) from None

    def _run(self, database: str, statement: Statement, params: Params) -> list[tuple[object, ...]]:
        with self.connections[database].cursor() as cursor:
            # Without parameters, a literal % in the query is not a placeholder.
            cursor.execute(statement, params or None)
            return cursor.fetchall() if cursor.description else []

    def settings(self) -> tuple[Statement, ...]:
        """What makes a connection read-only, in UTC with ISO dates, each statement time-limited."""
        return (
            sql.SQL("SET default_transaction_read_only = on"),
            sql.SQL("SET statement_timeout = {}").format(sql.Literal(self.timeout * 1000)),
            sql.SQL("SET TimeZone = 'UTC'"),
            sql.SQL("SET DateStyle = 'ISO, YMD'"),
        )

    def settle(self, database: str) -> None:
        """Set a new connection up as :func:`prepare` set up the first."""
        for statement in self.settings():
            self._run(database, statement, ())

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
    ) -> Sample:
        """Up to ``rows`` rows, as text, chosen at random from a sample of the table's pages."""
        percent = self._percent(estimate, rows)
        statement = sql.SQL(
            "SELECT {} FROM {} TABLESAMPLE SYSTEM (%s) ORDER BY random() LIMIT %s"
        ).format(
            sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(c)) for c in columns),
            unqualified(table),
        )
        found = self.fetch(database_of(table), statement, (percent, rows), f"sampling {table}")
        whole = percent >= _ALL and len(found) < rows
        return Sample(
            [tuple(None if v is None else str(v) for v in row) for row in found],
            SampleMethod.WHOLE if whole else SampleMethod.RANDOM,
        )

    @staticmethod
    def _percent(estimate: int | None, rows: int, oversample: int = _OVERSAMPLE) -> float:
        whole = estimate or _WHOLE
        return _ALL if whole <= _WHOLE else min(_ALL, _ALL * oversample * rows / whole)

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        """Up to ``rows`` non-empty values of ``column``, from a larger sample of pages.

        A column too sparse for the page sample to find enough is read from the
        table's start, up to the per-query time limit.
        """
        name = sql.Identifier(column)
        where = sql.SQL("{0} IS NOT NULL AND {0}::text <> ''").format(name)
        percent = self._percent(estimate, rows, _SPARSE_OVERSAMPLE)
        sampled = sql.SQL(
            "SELECT {0}::text FROM {1} TABLESAMPLE SYSTEM (%s) WHERE {2} ORDER BY random() LIMIT %s"
        ).format(name, unqualified(table), where)
        action = f"sampling {table}.{column}"
        database = database_of(table)
        found = [str(row[0]) for row in self.fetch(database, sampled, (percent, rows), action)]
        if len(found) < rows and percent < _ALL:
            first = sql.SQL("SELECT {0}::text FROM {1} WHERE {2} LIMIT %s").format(
                name, unqualified(table), where
            )
            found = [str(row[0]) for row in self.fetch(database, first, (rows,), action)]
        return found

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

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        """Distinct references at or after each cutoff, in one range scan from the earliest."""
        name = sql.Identifier(column)
        counts = sql.SQL(", ").join(
            sql.SQL("count(DISTINCT {}) FILTER (WHERE {} >= %s)").format(
                sql.Identifier(reference), name
            )
            for _ in cutoffs
        )
        statement = sql.SQL("SELECT {} FROM {} WHERE {} >= %s").format(
            counts, unqualified(table), name
        )
        params = (*cutoffs, min(cutoffs))
        action = f"counting {table}'s parents by window"
        found = self.fetch(database_of(table), statement, params, action)
        return tuple(int(str(value)) for value in found[0])

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """The latest value of ``column``."""
        statement = sql.SQL("SELECT max({0}) FILTER (WHERE isfinite({0})) FROM {1}").format(
            sql.Identifier(column), unqualified(table)
        )
        found = self.fetch(database_of(table), statement, (), f"reading the newest {table} row")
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
        if database_of(child) != database_of(parent):
            return None
        statement = sql.SQL(
            "SELECT count(*), count(p.{key}) FROM (SELECT DISTINCT v FROM"
            " (SELECT {column} AS v FROM (SELECT {column}{type} FROM {child} LIMIT %s) r"
            " WHERE {column} IS NOT NULL{chosen_rows} LIMIT %s) s) d"
            " LEFT JOIN {parent} p ON p.{key} = d.v"
        ).format(
            key=sql.Identifier(key),
            column=sql.Identifier(column),
            child=unqualified(child),
            parent=unqualified(parent),
            type=sql.SQL("")
            if typed is None
            else sql.SQL(", {}").format(sql.Identifier(typed.type)),
            chosen_rows=sql.SQL("")
            if typed is None
            else sql.SQL(" AND {} = %s").format(sql.Identifier(typed.type)),
        )
        chosen = () if typed is None else (typed.value,)
        action = f"checking {child}.{column} against {parent}"
        read = rows * (_READ if typed is None else _TYPED_READ)
        found = self.fetch(database_of(child), statement, (read, *chosen, rows), action)
        return int(str(found[0][0])), int(str(found[0][1]))

    def since(self, column: ColumnName, days: int) -> str:
        """``"created_at" >= :as_of - interval '30 days'``."""
        return f"{_quoted(column)} >= :as_of - interval '{days} days'"

    def equals(self, typed: Typed) -> str:
        """``"subject_type" = 'Order'``."""
        value = typed.value.replace("'", "''")
        return f"{_quoted(typed.type)} = '{value}'"

    def count(self, table: TableName, where: str | None, as_of: dt.datetime) -> int:
        """Rows that match the driver's condition, with ``:as_of`` bound, or every row."""
        filtered = sql.SQL("") if where is None else sql.SQL(" WHERE ({})").format(native(where))
        statement = sql.SQL("SELECT count(*) FROM {}{}").format(_named(*table.parts[1:]), filtered)
        found = self.fetch(database_of(table), statement, {"as_of": as_of}, f"counting {table}")
        return int(str(found[0][0]))

    def matching(
        self, table: TableName, column: ColumnName, rows: int, selection: Selection
    ) -> Sequence[SampleRow]:
        """The first rows that match, as text: the column, and the expression over each row."""
        selected: list[Statement] = [sql.SQL("{}::text").format(_named(column))]
        if selection.expression is not None:
            selected.append(sql.SQL("({})::text").format(native(selection.expression)))
        filtered = (
            sql.SQL("")
            if selection.where is None
            else sql.SQL(" WHERE ({})").format(native(selection.where))
        )
        statement = sql.SQL("SELECT {} FROM {}{} LIMIT %(rows)s").format(
            sql.SQL(", ").join(selected), _named(*table.parts[1:]), filtered
        )
        params = {"as_of": selection.as_of, "rows": rows}
        found = self.fetch(database_of(table), statement, params, f"reading {table}.{column}")
        return [tuple(None if v is None else str(v) for v in row) for row in found]

    def charsets(self, table: TableName) -> Mapping[ColumnName, str]:
        """The database's encoding for each text and JSON column, unless it holds everything."""
        database = database_of(table)
        action = f"reading the character sets of {table}"
        ((encoding,),) = self.fetch(database, sql.SQL(_ENCODING), (), action)
        if str(encoding) in _UNICODE:
            return {}
        schema = table.namespace[1]
        found = self.fetch(database, sql.SQL(_TEXT_COLUMNS), (schema, table.name), action)
        return {ColumnName(str(name)): str(encoding) for (name,) in found}


def prepare(
    connections: dict[str, Connection],
    timeout: int,
    reopen: Callable[[str], Connection] | None = None,
) -> PostgresProfile:
    """Make every connection read-only, with each statement limited to ``timeout`` seconds."""
    profile = PostgresProfile(connections, timeout, reopen)
    for database in connections:
        for statement in profile.settings():
            profile.fetch(database, statement, (), f"preparing {database} for profiling")
    return profile


def _named(*parts: str) -> sql.Identifier:
    """An identifier in a statement with named parameters, its ``%`` escaped.

    psycopg reads every ``%`` in such a statement as the start of a parameter.
    """
    return sql.Identifier(*(part.replace("%", "%%") for part in parts))
