# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Profiling for ``datadouble survey``: bounded, read-only REST queries.

Every request is limited to the survey's per-query time. Record counts come
from the org's stored counts (``/limits/recordCount``), which lag by up to a
day and give no sizes. Salesforce has no random sampling, so a sample reads
the newest records by ``CreatedDate``, or the first the org returns for an
object without it. A sample with more fields than fit in one query's text is
read in parts: the first part picks the records, and the later parts read
those records by ``Id``, so a record added or deleted in between can't shift
them.
``CreatedDate`` and ``SystemModstamp``, which Salesforce indexes on every
object, are the time fields counted.

Besides values, the profile gives the survey each field's label, help text and
active picklist values (:class:`datadouble.engine.ColumnNotes`): a field's
API name often says less than its label.
"""

import datetime as dt
import json
from collections.abc import Mapping, Sequence

from pydantic import JsonValue

from datadouble.catalog import Catalog
from datadouble.engine import (
    ColumnNotes,
    EngineError,
    Sample,
    SampleMethod,
    SampleRow,
    TableStats,
    Typed,
    utc,
)
from datadouble.names import ColumnName, TableName
from datadouble.subset import ValuesIn
from datadouble_salesforce.org import FieldDescription, Org
from datadouble_salesforce.soql import REST_LIMIT, datetime_literal, wheres

ID = ColumnName("Id")
_IDS = 2_000
"""Characters of a wide sample's query kept for the ``Id`` list of its later parts."""
CREATED = ColumnName("CreatedDate")
_INDEXED = (CREATED, ColumnName("SystemModstamp"))
"""Time fields Salesforce indexes on every object that has them."""
_READ = 10
"""A top-up or reference check reads at most ten times as many records as values it wants."""
_VALUES = 50
"""The most picklist values a field's notes list."""


def text(value: JsonValue) -> str | None:
    """A queried value as text, as a survey reads values; None for null."""
    match value:
        case None:
            return None
        case bool():
            return "true" if value else "false"
        case str():
            return value
        case int() | float():
            return str(value)
        case _:
            return json.dumps(value, ensure_ascii=False)


_LISTED = frozenset({"picklist", "multipicklist"})
"""Field types that hold only values from their picklist when it is restricted; a combobox, or
an unrestricted picklist, takes free text too."""


def notes(field: FieldDescription) -> ColumnNotes | None:
    """A field's label, help text and active picklist values; None if it has none."""
    values = tuple(v.value for v in field.picklist_values if v.active)[:_VALUES]
    listed = field.type in _LISTED and field.restricted_picklist
    if field.label is None and field.inline_help_text is None and not values and not listed:
        return None
    return ColumnNotes(
        label=field.label, description=field.inline_help_text, values=values, listed=listed
    )


class SalesforceProfile:
    """Implements :class:`datadouble.engine.Profile` and ``Described`` over an org."""

    def __init__(self, org: Org, catalog: Catalog) -> None:
        """Profile ``org``, whose requests are already time-limited; ``catalog`` is its catalog."""
        self.org = org
        self.catalog = catalog
        self.fields: dict[TableName, tuple[FieldDescription, ...]] = {}

    def _columns(self, table: TableName) -> frozenset[ColumnName]:
        found = self.catalog.table(table)
        return frozenset(c.name for c in found.columns) if found is not None else frozenset()

    def _described(self, table: TableName) -> dict[ColumnName, FieldDescription]:
        if table not in self.fields:
            self.fields[table] = self.org.describe(table.name).fields
        return {ColumnName(f.name): f for f in self.fields[table]}

    def _order(self, table: TableName) -> tuple[str, SampleMethod]:
        if CREATED in self._columns(table):
            return f" ORDER BY {CREATED} DESC, {ID} DESC", SampleMethod.NEWEST
        return f" ORDER BY {ID}", SampleMethod.FIRST

    def stats(self) -> tuple[TableStats, ...]:
        """Each object's stored record count, and the indexed time fields it has."""
        names = tuple(t.name.name for t in self.catalog.tables)
        counts = self.org.record_counts(names)
        return tuple(
            TableStats(
                table=t.name,
                rows=counts.get(t.name.name),
                bytes=None,
                indexed=tuple(c for c in _INDEXED if c in self._columns(t.name)),
            )
            for t in self.catalog.tables
        )

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        """Up to ``rows`` records: the newest by ``CreatedDate``, or the first by ``Id``.

        An object no bigger than the sample is read whole.
        """
        order, method = self._order(table)
        limit = rows
        if estimate is not None and estimate <= rows:
            limit = rows + 1
        records = self._read(table, columns, order, limit)
        if len(records) <= rows and limit > rows:
            method = SampleMethod.WHOLE
        return Sample(records[:rows], method)

    def _parts(self, columns: tuple[ColumnName, ...], fixed: int) -> list[list[ColumnName]]:
        """``columns`` in groups whose query fits the REST API's limit, besides ``fixed`` text."""
        parts: list[list[ColumnName]] = [[]]
        size = fixed
        for column in columns:
            if parts[-1] and size + len(column) + 2 > REST_LIMIT:
                parts.append([])
                size = fixed
            parts[-1].append(column)
            size += len(column) + 2
        return parts

    def _read(
        self, table: TableName, columns: tuple[ColumnName, ...], order: str, limit: int
    ) -> list[SampleRow]:
        """Up to ``limit`` records' ``columns``, in parts if one query can't name them all.

        The first part's order and limit choose the records. The other parts
        read those records by ``Id``, so every part reads the same ones, and a
        record a later part doesn't find, deleted in between, is dropped. The
        parts are separate queries, so a record changed in between can mix
        values from before and after the change.
        """
        tail = f" FROM {table.name}{order} LIMIT {limit}"
        wanted = tuple(c for c in columns if c != ID)
        room = len(f"SELECT {ID}, ") + max(len(tail), len(f" FROM {table.name} WHERE ") + _IDS)
        first, *rest = self._parts(wanted, room)
        found: dict[str, dict[str, JsonValue]] = {}
        for record in self.org.query(f"SELECT {', '.join([ID, *first])}{tail}"):
            found[str(record.get(ID))] = dict(record)
        for part in rest:
            found = self._by_id(table, part, found)
        return [tuple(text(record.get(c)) for c in columns) for record in found.values()]

    def _by_id(
        self, table: TableName, part: list[ColumnName], found: dict[str, dict[str, JsonValue]]
    ) -> dict[str, dict[str, JsonValue]]:
        """``found``'s records with ``part`` read too; those no longer there are left out."""
        if not found:
            return found
        select = f"SELECT {', '.join([ID, *part])} FROM {table.name} WHERE "
        condition = ValuesIn((ID,), frozenset((key,) for key in found))
        read: set[str] = set()
        # The anchor time is unused: the condition names no :as_of.
        anchor = dt.datetime.now(dt.UTC)
        for clause in wheres(condition, anchor, REST_LIMIT - len(select)):
            for record in self.org.query(select + (clause or "")):
                key = str(record.get(ID))
                if key in found:
                    found[key].update(record)
                    read.add(key)
        return {key: record for key, record in found.items() if key in read}

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        """Up to ``rows`` non-empty values of ``column``, from the newest records.

        A field a query can't filter on, such as a long text field, is read from
        at most ten times as many records, and its empty values dropped.
        """
        del estimate
        order, _ = self._order(table)
        field = self._described(table).get(column)
        if field is not None and field.filterable:
            soql = f"SELECT {column} FROM {table.name} WHERE {column} != null{order} LIMIT {rows}"
        else:
            soql = f"SELECT {column} FROM {table.name}{order} LIMIT {rows * _READ}"
        values = (text(record.get(column)) for record in self.org.query(soql))
        return [value for value in values if value is not None and value.strip()][:rows]

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        """Records whose ``column`` is at or after each cutoff, one ``COUNT()`` each."""
        return tuple(
            self.org.count(
                f"SELECT COUNT() FROM {table.name} WHERE {column} >= {datetime_literal(cutoff)}"
            )
            for cutoff in cutoffs
        )

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        """Distinct non-null ``reference`` values at or after each cutoff, one query each.

        SOQL's ``COUNT_DISTINCT()`` answers each window with one aggregate row.
        """
        found: list[int] = []
        for cutoff in cutoffs:
            soql = (
                f"SELECT COUNT_DISTINCT({reference}) FROM {table.name}"
                f" WHERE {column} >= {datetime_literal(cutoff)}"
            )
            records = list(self.org.query(soql))
            value = records[0].get("expr0") if records else 0
            found.append(value if isinstance(value, int) else 0)
        return tuple(found)

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """The latest value of ``column``."""
        soql = (
            f"SELECT {column} FROM {table.name} WHERE {column} != null"
            f" ORDER BY {column} DESC LIMIT 1"
        )
        for record in self.org.query(soql):
            value = record.get(column)
            try:
                return utc(dt.datetime.fromisoformat(str(value)))
            except ValueError:
                message = f"{table}.{column} does not hold times"
                raise EngineError(message) from None
        return None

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
        chosen = "" if typed is None else f" AND {self.equals(typed)}"
        soql = (
            f"SELECT {column} FROM {child.name} WHERE {column} != null{chosen} LIMIT {rows * _READ}"
        )
        values: list[str] = []
        for record in self.org.query(soql):
            value = text(record.get(column))
            if value is not None and value not in values:
                values.append(value)
                if len(values) == rows:
                    break
        if not values:
            return 0, 0
        condition = ValuesIn((key,), frozenset((v,) for v in values))
        held: set[str] = set()
        prefix = f"SELECT {key} FROM {parent.name} WHERE "
        # The anchor time is unused: the condition names no :as_of.
        anchor = dt.datetime.now(dt.UTC)
        for clause in wheres(condition, anchor, REST_LIMIT - len(prefix)):
            for record in self.org.query(prefix + (clause or "")):
                found = text(record.get(key))
                if found is not None:
                    held.add(found)
        return len(values), sum(1 for v in values if v in held)

    def since(self, column: ColumnName, days: int) -> str:
        """``CreatedDate >= :as_of - 30 days``, which the adapter turns into a literal."""
        return f"{column} >= :as_of - {days} days"

    def equals(self, typed: Typed) -> str:
        """``Type__c = 'Order'``."""
        value = typed.value.replace("\\", "\\\\").replace("'", "\\'")
        return f"{typed.type} = '{value}'"

    def notes(self, table: TableName) -> Mapping[ColumnName, ColumnNotes]:
        """Each field's label, help text and active picklist values."""
        columns = self._columns(table)
        found: dict[ColumnName, ColumnNotes] = {}
        for name, field in self._described(table).items():
            noted = notes(field)
            if name in columns and noted is not None:
                found[name] = noted
        return found
