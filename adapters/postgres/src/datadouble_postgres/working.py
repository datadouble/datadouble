# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The scratch side: working databases, anonymization, images and restores.

``load`` builds a group's working database in a fresh cluster holding every
database every source read, under its own name: hooks, then in each database the
source's extensions at the source's versions, the schema's pre-data section,
the rows (with triggers off), fallbacks for missing parents, the post-data
section (indexes and constraints, which also check the data), sequences, and
finally dropping the tables that belong to other groups. A standalone group's
database holds exactly its closure: the tables it pulls in are kept, with
the rows of the group's own extract, and every object the closure lacks is
dropped, dependents first and without ``CASCADE``, so a dependency the
catalog missed stops the load rather than silently removing something.
``transform`` copies the stopped cluster and anonymizes the copy, a chunk of
each table at a time, every statement committing on its own. ``package``
writes a ``pg_dump`` archive per database (logical) or the data directory of
a fresh cluster restored from them (physical); ``restore`` brings either back
up for verification. Spec SQL that names no table (hooks and assertions)
runs in the default database.
"""

import re
import shutil
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import BaseModel, ConfigDict

from datadouble import progress
from datadouble.catalog import (
    Column,
    ColumnKind,
    ObjectKind,
    ObjectRef,
    Requirement,
    RequirementKind,
    SourceObject,
)
from datadouble.closure import ordered
from datadouble.engine import (
    Account,
    EngineError,
    KeyRange,
    RestoredImage,
    TableCount,
    Transformation,
    group_extract,
    integer_key,
    key_ranges,
)
from datadouble.files import copy_tree, move_tree
from datadouble.names import ColumnName, ColumnRef, TableName
from datadouble.planner import Fixup, Plan, PlannedGroup, PlannedRule
from datadouble.spec import (
    AccountPrivileges,
    ExpressionRule,
    Hook,
    ImageFormat,
    NullRule,
    ShortenRule,
)
from datadouble.subset import Edge, EdgeMode
from datadouble_postgres.cluster import SUPERUSER, Cluster, Tools
from datadouble_postgres.errors import database_error, redact
from datadouble_postgres.introspect import Extension
from datadouble_postgres.render import (
    Statement,
    columns,
    database_of,
    trusted,
    unqualified,
)
from datadouble_postgres.source import ExtractedDatabase, ExtractedTable, ExtractIndex

type Connection = psycopg.Connection[tuple[object, ...]]

_DATADIR = "pgdata"
_INFO = "database.json"
_AUTO_CONF = "postgresql.auto.conf"
# An entry ends with its owner; extensions have none, so their lines end in a space.
_TOC = re.compile(r"^\d+; \d+ \d+ (.+) \S*$")
_DESCRIPTIONS = (
    "FK CONSTRAINT",
    "MATERIALIZED VIEW DATA",
    "MATERIALIZED VIEW",
    "VIEW",
    "COMMENT",
    "SCHEMA",
    "EXTENSION",
)
_PLACEHOLDERS: dict[ColumnKind, str] = {
    ColumnKind.TEXT: "",
    ColumnKind.INTEGER: "0",
    ColumnKind.DECIMAL: "0",
    ColumnKind.FLOAT: "0",
    ColumnKind.BOOLEAN: "false",
    ColumnKind.DATE: "epoch",
    ColumnKind.TIMESTAMP: "epoch",
    ColumnKind.TIME: "00:00",
    ColumnKind.UUID: "00000000-0000-0000-0000-000000000000",
    ColumnKind.JSON: "{}",
    ColumnKind.ARRAY: "{}",
    ColumnKind.BINARY: "",
}


class DatabaseInfo(BaseModel):
    """Stored beside a working database and in every image."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    databases: tuple[str, ...]
    default: str
    """The database spec SQL without a table runs in, and copies announce."""
    server_version: str
    partitioned: tuple[TableName, ...]


def dump_name(position: int) -> str:
    """The file holding the ``position``-th database's archive in a logical image."""
    return f"database-{position:03d}.dump"


_qualified = unqualified


def _table(name: TableName, partitioned: frozenset[TableName]) -> sql.Composable:
    return _qualified(name) if name in partitioned else sql.SQL("ONLY {}").format(_qualified(name))


def _and(parts: Iterable[sql.Composable]) -> sql.Composed:
    return sql.SQL(" AND ").join(parts)


def _commas(parts: Iterable[sql.Composable]) -> sql.Composed:
    return sql.SQL(", ").join(parts)


def toc_entry(line: str) -> tuple[str, str, str] | None:
    """A ``pg_restore --list`` line's ``(description, schema, tag)``, for the kinds handled."""
    match = _TOC.match(line)
    if match is None:
        return None
    description = next((d for d in _DESCRIPTIONS if match.group(1).startswith(d + " ")), None)
    if description is None:
        return None
    schema, _, tag = match.group(1)[len(description) + 1 :].partition(" ")
    return description, schema, tag


def filter_toc(
    listing: str, drop: frozenset[tuple[str, str, str]], *, comments: bool = True
) -> str:
    """Remove ``pg_restore --list`` entries matching ``(description, schema, tag)``.

    Comments on a removed object are removed with it, unless ``comments`` is false.
    """
    commented = (
        {(schema, f"{description} {tag}") for description, schema, tag in drop}
        if comments
        else set[tuple[str, str]]()
    )
    kept: list[str] = []
    for line in listing.splitlines():
        entry = toc_entry(line)
        if entry is not None:
            description, schema, tag = entry
            if entry in drop or (description == "COMMENT" and (schema, tag) in commented):
                continue
        kept.append(line)
    return "\n".join(kept) + "\n"


_ENTRY = re.compile(r"^(\d+); (\d+) (\d+) (.+)$")
_DEPENDS_ON = ";\tdepends on: "


def without_entries(listing: str, left_out: frozenset[tuple[int, int]]) -> str:
    """Remove the entries of the objects ``left_out`` from a verbose ``pg_restore --list``.

    ``left_out`` names each by the OID of its system catalog and its own, as the
    listing does. What belongs to a removed entry goes with it: its comment,
    its privileges, a sequence's owner and value, and a materialized view's
    indexes. Those are the entries that depend on it and have no catalog row
    of their own, or index a removed materialized view. Anything else that
    depends on a removed entry stays, and fails to restore.
    """
    if not left_out:
        return listing
    lines = listing.splitlines()
    entries: dict[int, tuple[int, int, str]] = {}
    needs: dict[int, frozenset[int]] = {}
    position: dict[int, int] = {}
    last: int | None = None
    for number, line in enumerate(lines):
        match = _ENTRY.match(line)
        if match is not None:
            last = int(match.group(1))
            entries[last] = (int(match.group(2)), int(match.group(3)), match.group(4))
            position[number] = last
        elif last is not None and line.startswith(_DEPENDS_ON):
            needs[last] = frozenset(int(part) for part in line[len(_DEPENDS_ON) :].split())
            position[number] = last
    removed = {entry for entry, (catalog, oid, _) in entries.items() if (catalog, oid) in left_out}
    views = {e for e in removed if entries[e][2].startswith("MATERIALIZED VIEW ")}
    while True:
        more = {
            entry
            for entry, (catalog, _, text) in entries.items()
            if entry not in removed
            and (
                (catalog == 0 and needs.get(entry, frozenset()) & removed)
                or (text.startswith("INDEX ") and needs.get(entry, frozenset()) & views)
            )
        }
        if not more:
            break
        removed |= more
    kept = [line for number, line in enumerate(lines) if position.get(number) not in removed]
    return "\n".join(kept) + "\n"


def only_toc(listing: str, description: str) -> tuple[str, frozenset[tuple[str, str, str]]]:
    """The listing reduced to entries of one ``description``, and those entries."""
    entries = [(line, toc_entry(line)) for line in listing.splitlines()]
    kept = [(line, e) for line, e in entries if e is not None and e[0] == description]
    return "".join(line + "\n" for line, _ in kept), frozenset(e for _, e in kept)


def placeholder(table: TableName, column: Column) -> sql.Composable:
    """A stand-in value for a required column of a stub row."""
    value = _PLACEHOLDERS.get(column.kind)
    if value is None:
        message = (
            f"cannot stub {table}: no placeholder for {column.name} ({column.type}); "
            "make the column nullable, give it a default, or use another fallback"
        )
        raise EngineError(message)
    return sql.SQL("{}::{}").format(sql.Literal(value), trusted(column.type))


def _execute(connection: Connection, action: str, statement: Statement) -> None:
    try:
        connection.execute(statement)
    except psycopg.Error as error:
        raise database_error(error, action) from None


def _in_chunks(
    connection: Connection,
    table: TableName,
    update: sql.Composed,
    transformation: Transformation,
    partitioned: frozenset[TableName],
) -> Iterator[sql.Composed]:
    """``update``, which ends in ``WHERE``, once per chunk of the table's key.

    A table without a chunk key gets one statement over every row.
    """
    key = transformation.keys.get(table)

    def within(bounds: KeyRange) -> sql.Composable:
        low, high = bounds
        column = sql.SQL("t.{}").format(sql.Identifier(key or ""))
        parts = [
            *([sql.SQL("{} > {}").format(column, sql.Literal(low))] if low is not None else []),
            *([sql.SQL("{} <= {}").format(column, sql.Literal(high))] if high is not None else []),
        ]
        return _and(parts) if parts else sql.SQL("TRUE")

    def following(key: str, low: int | None) -> int | None:
        query = sql.SQL("SELECT t.{} FROM {} AS t WHERE {} ORDER BY t.{} LIMIT 1 OFFSET {}")
        statement = query.format(
            sql.Identifier(key),
            _table(table, partitioned),
            within((low, None)),
            sql.Identifier(key),
            sql.Literal(transformation.chunk_rows - 1),
        )
        try:
            found = connection.execute(statement).fetchone()
        except psycopg.Error as error:
            raise database_error(error, f"splitting {table}") from None
        return integer_key(found[0]) if found else None

    for bounds in key_ranges(key, following):
        yield update + within(bounds)


class PostgresRestored:
    """Databases open for checks: a restored image, or a working database.

    Each database gets its connection when a check first needs it; checks that
    name no table run in the default database.
    """

    def __init__(
        self,
        connect: Callable[[str], Connection],
        default: str,
        partitioned: frozenset[TableName],
    ) -> None:
        """Open connections with ``connect``, by database name."""
        self.connect = connect
        self.default = default
        self.partitioned = partitioned
        self.connections: dict[str, Connection] = {}

    def close(self) -> None:
        """Close every connection opened."""
        for connection in self.connections.values():
            connection.close()

    def _connection(self, database: str) -> Connection:
        if database not in self.connections:
            self.connections[database] = self.connect(database)
        return self.connections[database]

    def _scalar(self, database: str, action: str, statement: Statement) -> int:
        try:
            row = self._connection(database).execute(statement).fetchone()
        except psycopg.Error as error:
            raise database_error(error, action) from None
        return int(str(row[0])) if row else 0

    def counts(self, tables: Iterable[TableName]) -> dict[TableName, int]:
        """Rows per table."""
        return {
            table: self._scalar(
                database_of(table),
                f"counting {table}",
                sql.SQL("SELECT count(*) FROM {}").format(_table(table, self.partitioned)),
            )
            for table in tables
        }

    def orphans(self, edge: Edge) -> int:
        """Child rows with a non-null reference and no parent."""
        present = _and(sql.SQL("c.{} IS NOT NULL").format(sql.Identifier(c)) for c in edge.columns)
        matches = _and(
            (
                sql.SQL("p.{} = c.{}").format(sql.Identifier(p), sql.Identifier(c))
                for p, c in zip(edge.parent_columns, edge.columns, strict=True)
            ),
        )
        when = sql.SQL(" AND ({})").format(trusted(edge.when)) if edge.when else sql.SQL("")
        return self._scalar(
            database_of(edge.child),
            f"checking {edge.name}",
            sql.SQL(
                "SELECT count(*) FROM {} c WHERE {}{} AND NOT EXISTS (SELECT 1 FROM {} p WHERE {})"
            ).format(
                _table(edge.child, self.partitioned),
                present,
                when,
                _table(edge.parent, self.partitioned),
                matches,
            ),
        )

    def text_values(self, column: ColumnRef) -> Iterator[str]:
        """Distinct non-null values of a column, as text, streamed."""
        statement = sql.SQL("SELECT DISTINCT {}::text FROM {} WHERE {} IS NOT NULL").format(
            sql.Identifier(column.column),
            _table(column.table, self.partitioned),
            sql.Identifier(column.column),
        )
        connection = self._connection(database_of(column.table))
        try:
            with connection.transaction(), connection.cursor(name="dd_values") as cursor:
                cursor.execute(statement)
                for (value,) in cursor:
                    yield str(value)
        except psycopg.Error as error:
            raise database_error(error, f"scanning {column}") from None

    def failing_rows(self, query: str) -> int:
        """Rows a spec assertion returns."""
        return self._scalar(
            self.default,
            "running an assertion",
            sql.SQL("SELECT count(*) FROM ({}) AS assertion").format(trusted(query)),
        )


def _sources(
    group: PlannedGroup, index: ExtractIndex, extract: Path
) -> Iterator[tuple[Path, ExtractedTable]]:
    """Each table whose rows the group's database holds, and the folder its file is in.

    A standalone group's own extract has the rows it pulls in, and its own
    tables' when they gained some; other own tables come from the shared one.
    """
    own = group_extract(extract, group.name)
    taken: set[TableName] = set()
    if own is not None:
        pulled = ExtractIndex.model_validate_json((own / "index.json").read_bytes())
        for table in pulled.tables:
            taken.add(table.table)
            yield own, table
    members = frozenset(group.tables)
    for table in index.tables:
        if table.table in members and table.table not in taken:
            yield extract, table


def drop_outside(
    connection: Connection,
    objects: tuple[SourceObject, ...],
    group: PlannedGroup,
    database: str,
) -> None:
    """Drop the database's ``objects`` the group's closure lacks, dependents first."""
    wanted = frozenset(group.objects)
    members = frozenset(group.packaged())
    # What needs a table the database lacks went with it.
    found = [
        item.ref
        for item in objects
        if item.ref.namespace[0] == database
        and item.ref not in wanted
        and all(
            edge.table in members
            for edge in item.depends_on
            if edge.table is not None and not edge.inferred
        )
    ]
    for ref in reversed(ordered(found, objects)):
        try:
            for statement in _drop(connection, ref):
                connection.execute(statement)
        except psycopg.errors.DependentObjectsStillExist as error:
            # Aggregates, operators, casts and the like are not in the catalog,
            # so PostgreSQL's detail is what names the dependent.
            blocking = redact(error.diag.message_detail or "no detail given")
            message = (
                f"dropping {ref}, which the closure of group {group.name!r} lacks, failed: "
                f"something outside the closure, perhaps not in the catalog, depends on it "
                f"({blocking}); declare {ref.kind} "
                f"{'.'.join((ref.namespace[-1], ref.name))} in the group's `objects` to keep it"
            )
            raise EngineError(message) from None
        except psycopg.Error as error:
            raise database_error(error, f"dropping {ref}") from None


_DROPPED: dict[ObjectKind, sql.SQL] = {
    ObjectKind.FUNCTION: sql.SQL("FUNCTION"),
    ObjectKind.PROCEDURE: sql.SQL("PROCEDURE"),
    ObjectKind.VIEW: sql.SQL("VIEW"),
    ObjectKind.MATERIALIZED_VIEW: sql.SQL("MATERIALIZED VIEW"),
    ObjectKind.SEQUENCE: sql.SQL("SEQUENCE"),
}


_TRIGGER_RELATION = """
SELECT c.relname, t.tgname
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE NOT t.tgisinternal AND n.nspname = %s AND c.relname || '.' || t.tgname = %s
"""
"""The table or view a trigger is on, found by the name the catalog gives it."""


def _drop(connection: Connection, ref: ObjectRef) -> tuple[sql.Composed, ...]:
    """The statements that drop ``ref``, refusing if anything depends on it; none if it is gone."""
    schema = ref.namespace[-1]
    name = sql.Identifier(schema, ref.name)
    if ref.kind is ObjectKind.TRIGGER:
        # A trigger's catalog name is its table's or view's and its own, joined
        # with a dot; either may hold dots, so the database says which is which.
        # Nothing is found if the trigger went with its table or view.
        relations = connection.execute(_TRIGGER_RELATION, [schema, ref.name]).fetchall()
        return tuple(
            sql.SQL("DROP TRIGGER {} ON {}").format(
                sql.Identifier(str(trigger)), sql.Identifier(schema, str(relation))
            )
            for relation, trigger in relations
        )
    if ref.kind is ObjectKind.TYPE:
        found = connection.execute(
            "SELECT t.typtype FROM pg_catalog.pg_type t"
            " JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace"
            " WHERE n.nspname = %s AND t.typname = %s",
            [schema, ref.name],
        ).fetchone()
        kind = sql.SQL("DOMAIN") if found and found[0] == "d" else sql.SQL("TYPE")
        return (sql.SQL("DROP {} IF EXISTS {}").format(kind, name),)
    # The signature is the catalog's own spelling of the argument types.
    arguments = trusted(ref.signature) if ref.signature else sql.SQL("")
    return (sql.SQL("DROP {} IF EXISTS {}{}").format(_DROPPED[ref.kind], name, arguments),)


_SEQUENCES = """
SELECT n.nspname, c.relname, a.attname,
       pg_catalog.pg_get_serial_sequence(
           pg_catalog.format('%I.%I', n.nspname, c.relname), a.attname)
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute a
  ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
UNION
SELECT n.nspname, c.relname, a.attname, s.oid::pg_catalog.regclass::text
FROM pg_catalog.pg_extension x
CROSS JOIN LATERAL unnest(x.extconfig) AS u(relid)
JOIN pg_catalog.pg_class s ON s.oid = u.relid AND s.relkind = 'S'
JOIN pg_catalog.pg_depend d
  ON d.refclassid = 'pg_catalog.pg_class'::regclass AND d.refobjid = s.oid
  AND d.classid = 'pg_catalog.pg_attrdef'::regclass
JOIN pg_catalog.pg_attrdef ad ON ad.oid = d.objid
JOIN pg_catalog.pg_class c ON c.oid = ad.adrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute a ON a.attrelid = ad.adrelid AND a.attnum = ad.adnum
"""
"""Each table column and the sequence that numbers it, if any."""


@dataclass(frozen=True, slots=True)
class _Loading:
    """What loading each database of a group's working database needs."""

    cluster: Cluster
    plan: Plan
    group: PlannedGroup
    index: ExtractIndex
    extract: Path


class PostgresWorking:
    """Working databases and images under one scratch directory."""

    def __init__(self, tools: Tools, scratch: Path) -> None:
        """Use ``tools`` for every cluster under ``scratch``."""
        self.tools = tools
        self.scratch = scratch
        self._version: str | None = None

    def server_version(self) -> str:
        """The version of the image's server, which images are built for."""
        if self._version is None:
            self._version = self.tools.version()
        return self._version

    def close(self) -> None:
        """Nothing to stop: each call starts and stops its own servers."""

    def available(self) -> tuple[Requirement, ...]:
        """Every version of every extension the image has, from a throwaway cluster."""
        directory = self.scratch / "available"
        cluster = Cluster(self.tools, directory / _DATADIR, directory)
        try:
            cluster.initialize()
            with cluster.running(), cluster.connect("postgres") as connection:
                rows = connection.execute(
                    "SELECT name, version FROM pg_catalog.pg_available_extension_versions"
                ).fetchall()
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        return tuple(
            Requirement(kind=RequirementKind.EXTENSION, name=str(name), version=str(version))
            for name, version in rows
        )

    # load

    def load(
        self,
        plan: Plan,
        group: PlannedGroup,
        extracts: tuple[Path, ...],
        directory: Path,
        hooks: tuple[Hook, ...],
    ) -> tuple[TableCount, ...]:
        """Build the group's working database, holding every database every source read.

        Hooks run in the first source's default database.
        """
        indexes = [
            (extract, ExtractIndex.model_validate_json((extract / "index.json").read_bytes()))
            for extract in extracts
        ]
        default = indexes[0][1].default
        partitioned = tuple(sorted({t for _, index in indexes for t in index.partitioned}))
        databases = tuple(database.name for _, index in indexes for database in index.databases)
        cluster = Cluster(self.tools, directory / _DATADIR, directory, extracts)
        cluster.initialize()
        with cluster.running():
            for name in databases:
                cluster.create_database(name)
            with cluster.connect(default) as connection:
                for hook in hooks:
                    _execute(connection, "a before_load hook", trusted(hook.sql))
            for extract, index in indexes:
                loading = _Loading(cluster, plan, group, index, extract)
                for database in index.databases:
                    self._load_database(loading, database)
            restored = PostgresRestored(cluster.connect, default, frozenset(partitioned))
            try:
                counts = restored.counts(group.packaged())
            finally:
                restored.close()
        info = DatabaseInfo(
            databases=databases,
            default=default,
            server_version=self.server_version(),
            partitioned=partitioned,
        )
        (directory / _INFO).write_text(info.model_dump_json(indent=2), "utf-8")
        return tuple(TableCount(table=t, rows=n) for t, n in counts.items())

    def _load_database(self, loading: "_Loading", database: ExtractedDatabase) -> None:
        """Restore one database's schema and load its rows."""
        cluster, plan, group, index, extract = (
            loading.cluster,
            loading.plan,
            loading.group,
            loading.index,
            loading.extract,
        )
        name = database.name
        members = frozenset(group.packaged())
        rowless = group.rowless()
        dump = extract / database.schema_file
        # A verbose listing says what each entry depends on.
        listing = cluster.execute("pg_restore", ["--list", "--verbose", str(dump)])
        listing = without_entries(listing, frozenset(database.left_out))
        views = frozenset(
            (kind, view.namespace[-1], view.name)
            for view in database.omitted_views
            for kind in ("VIEW", "MATERIALIZED VIEW", "MATERIALIZED VIEW DATA")
        )
        # A constraint whose table is in the group but whose target is not (in
        # another group, or excluded) would fail on the rows: leave it out.
        # So would one into a pulled-in table that comes without rows.
        foreign = frozenset(
            ("FK CONSTRAINT", constraint.namespace, f"{constraint.table} {constraint.name}")
            for constraint in database.constraints
            if constraint.child in members
            and (
                constraint.parent not in members
                or (constraint.parent in rowless and constraint.child not in rowless)
            )
        )
        listing = self._extensions(cluster, database, plan, dump, listing)
        self._restore(cluster, name, dump, "pre-data", filter_toc(listing, views))
        own = [table for table in index.tables if database_of(table.table) == name]
        with cluster.connect(name) as connection, connection.transaction():
            connection.execute("SET LOCAL session_replication_role = replica")
            mine = [
                (folder, table)
                for folder, table in _sources(group, index, extract)
                if database_of(table.table) == name
            ]
            action = f"loading database {name}, table"
            for folder, table in progress.each(action, mine, lambda f: f[1].table):
                self._copy_in(connection, folder / table.file, table.table, table.columns)
            progress.step(f"applying fallbacks in database {name}")
            for fixup in group.fixups:
                if database_of(fixup.edge.child) == name:
                    self._fixup(connection, plan, index, fixup)
        progress.step(f"restoring indexes and constraints in database {name}")
        self._restore(cluster, name, dump, "post-data", filter_toc(listing, views | foreign))
        with cluster.connect(name) as connection:
            self._sequences(connection)
            # CREATE EXTENSION made the configuration tables, and only dropping the
            # extension removes them; another group's has no rows here to remove.
            configuration = frozenset(database.configuration)
            for table in own:
                if table.table not in members and table.table not in configuration:
                    _execute(
                        connection,
                        f"dropping {table.table}",
                        sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(_qualified(table.table)),
                    )
            if group.standalone:
                drop_outside(connection, plan.catalog.objects, group, name)

    def _extensions(
        self, cluster: Cluster, database: ExtractedDatabase, plan: Plan, dump: Path, listing: str
    ) -> str:
        """Create the kept extensions at the source's versions; the listing left to restore.

        ``pg_dump`` writes ``CREATE EXTENSION`` without a version, which would
        install the image's default. So the schemas are restored first, then
        each extension is created at its version, and the listing returned
        holds neither. Omitted extensions are left out; whatever uses one fails
        to restore.
        """
        if not database.extensions:
            return listing
        omitted = frozenset(r.name for r in plan.omitted)
        schemas, schema_entries = only_toc(listing, "SCHEMA")
        _, extension_entries = only_toc(listing, "EXTENSION")
        if schema_entries:
            self._restore(cluster, database.name, dump, "pre-data", schemas)
        with cluster.connect(database.name) as connection:
            for extension in database.extensions:
                if extension.name in omitted:
                    continue
                _execute(
                    connection,
                    f"creating extension {extension.name} {extension.version}",
                    sql.SQL("CREATE EXTENSION IF NOT EXISTS {} WITH SCHEMA {} VERSION {}").format(
                        sql.Identifier(extension.name),
                        sql.Identifier(extension.schema_),
                        sql.Literal(extension.version),
                    ),
                )
        rest = filter_toc(listing, extension_entries)
        return filter_toc(rest, schema_entries, comments=False)

    def _restore(self, cluster: Cluster, database: str, dump: Path, section: str, toc: str) -> None:
        listing = cluster.datadir.parent / f"{section}.list"
        listing.write_text(toc, "utf-8")
        try:
            cluster.execute(
                "pg_restore",
                [
                    f"--section={section}",
                    f"--use-list={listing}",
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                    f"--dbname={cluster.local_conninfo(database)}",
                    str(dump),
                ],
            )
        finally:
            listing.unlink(missing_ok=True)

    @staticmethod
    def _copy_in(
        connection: Connection, path: Path, table: TableName, names: tuple[ColumnName, ...]
    ) -> None:
        statement = sql.SQL("COPY {} ({}) FROM STDIN").format(_qualified(table), columns(names))
        try:
            with (
                connection.cursor() as cursor,
                cursor.copy(statement) as copy,
                path.open("rb") as data,
            ):
                read = 0
                while chunk := data.read(1 << 20):
                    copy.write(chunk)
                    read += len(chunk)
                    progress.count(read, progress.Unit.BYTES)
        except psycopg.Error as error:
            raise database_error(error, f"loading {table}") from None

    def _fixup(self, connection: Connection, plan: Plan, index: ExtractIndex, fixup: Fixup) -> None:
        """Null or stub references whose parent rows are missing."""
        edge = fixup.edge
        conditions = [sql.SQL("c.{} IS NOT NULL").format(sql.Identifier(c)) for c in edge.columns]
        if edge.when:
            conditions.append(sql.SQL("({})").format(trusted(edge.when)))
        if fixup.parent_present:
            conditions.append(
                sql.SQL("NOT EXISTS (SELECT 1 FROM {} p WHERE {})").format(
                    _table(edge.parent, frozenset(index.partitioned)),
                    _and(
                        (
                            sql.SQL("p.{} = c.{}").format(sql.Identifier(p), sql.Identifier(c))
                            for p, c in zip(edge.parent_columns, edge.columns, strict=True)
                        ),
                    ),
                )
            )
        where = _and(conditions)
        child = _qualified(edge.child)
        if fixup.mode is EdgeMode.NULL:
            assignments = _commas(
                sql.SQL("{} = NULL").format(sql.Identifier(c)) for c in edge.columns
            )
            statement: Statement = sql.SQL("UPDATE {} c SET {} WHERE {}").format(
                child, assignments, where
            )
        else:
            statement = self._stub(plan, index, edge, child, where)
        _execute(connection, f"applying the fallback for {edge.name}", statement)

    @staticmethod
    def _stub(
        plan: Plan, index: ExtractIndex, edge: Edge, child: sql.Composable, where: sql.Composable
    ) -> Statement:
        # The planner only allows stubs into tables the image has; if one is
        # missing anyway, the INSERT fails and the database says why.
        parent = plan.catalog.table(edge.parent)
        extracted = index.table(edge.parent)
        columns = parent.columns if parent else ()
        copied = extracted.columns if extracted else ()
        fillers = [
            (column.name, placeholder(edge.parent, column))
            for column in columns
            if column.name not in edge.parent_columns
            and not column.nullable
            and column.name in copied
        ]
        return sql.SQL("INSERT INTO {} ({}) SELECT DISTINCT {} FROM {} c WHERE {}").format(
            _qualified(edge.parent),
            _commas(sql.Identifier(n) for n in [*edge.parent_columns, *(n for n, _ in fillers)]),
            _commas(
                [
                    *(sql.SQL("c.{}").format(sql.Identifier(c)) for c in edge.columns),
                    *(value for _, value in fillers),
                ],
            ),
            child,
            where,
        )

    @staticmethod
    def _sequences(connection: Connection) -> None:
        """Move sequences past the loaded rows.

        That is every column-owned sequence, and every sequence an extension lists as
        configuration that a column default draws from (``cron.jobid_seq``).
        """
        rows = connection.execute(_SEQUENCES).fetchall()
        for schema, table, column, sequence in rows:
            if sequence is None:
                continue
            name = sql.Identifier(str(column))
            _execute(
                connection,
                f"setting {sequence}",
                sql.SQL(
                    "SELECT pg_catalog.setval({}, coalesce(max({}), 1), max({}) IS NOT NULL) "
                    "FROM {}"
                ).format(
                    sql.Literal(str(sequence)), name, name, sql.Identifier(str(schema), str(table))
                ),
            )

    # transform

    def transform(
        self,
        group: PlannedGroup,
        source: Path,
        directory: Path,
        transformation: Transformation,
    ) -> tuple[TableCount, ...]:
        """Copy the working database and anonymize the copy, one database at a time.

        Each connection commits every statement on its own, so no transaction
        grows with the whole transformation. If a statement fails, the run
        discards this copy and the next attempt starts from a fresh one. Hooks
        run in the default database, after its rules.
        """
        directory.parent.mkdir(parents=True, exist_ok=True)
        _copy_tree(source, directory)
        info = DatabaseInfo.model_validate_json((directory / _INFO).read_bytes())
        partitioned = frozenset(info.partitioned)
        by_table = transformation.tables()
        cluster = Cluster(self.tools, directory / _DATADIR, directory)
        last = [name for name in info.databases if name != info.default] + [info.default]
        done = 0
        with cluster.running():
            for database in last:
                with cluster.connect(database) as connection:
                    # Triggers and foreign key checks stay off for the session.
                    _execute(
                        connection,
                        "preparing the transformation",
                        sql.SQL("SET session_replication_role = replica"),
                    )
                    for position, (table, rules) in enumerate(by_table.items()):
                        if database_of(table) == database:
                            done += 1
                            progress.item("anonymizing table", done, len(by_table), table)
                            self._anonymize(
                                connection, (position, table), rules, transformation, partitioned
                            )
                    if database == info.default:
                        progress.step("running after_transform hooks")
                        for hook in transformation.hooks:
                            _execute(connection, "an after_transform hook", trusted(hook.sql))
            restored = PostgresRestored(cluster.connect, info.default, partitioned)
            try:
                counts = restored.counts(group.packaged())
            finally:
                restored.close()
        return tuple(TableCount(table=t, rows=n) for t, n in counts.items())

    def _anonymize(
        self,
        connection: Connection,
        numbered: tuple[int, TableName],
        rules: list[PlannedRule],
        transformation: Transformation,
        partitioned: frozenset[TableName],
    ) -> None:
        """Apply every rule for one table, one chunk of its key at a time.

        Each chunk is one UPDATE that sets every rule's column. The tables of
        replacements are temporary, so they last for the session, across
        chunks, and are dropped once the table is done.
        """
        position, table = numbered
        assignments: list[sql.Composable] = []
        maps: list[sql.Identifier] = []
        for number, rule in enumerate(rules):
            column = sql.Identifier(rule.column.column)
            match rule.rule:
                case NullRule():
                    assignments.append(sql.SQL("{} = NULL").format(column))
                case ExpressionRule(expression=expression, where=where):
                    value = sql.SQL("({})").format(trusted(expression))
                    if where:
                        value = sql.SQL("CASE WHEN ({}) THEN {} ELSE {} END").format(
                            trusted(where), value, column
                        )
                    assignments.append(sql.SQL("{} = {}").format(column, value))
                case ShortenRule(shorten=options):
                    # left() counts characters, whatever the database's encoding.
                    assignments.append(
                        sql.SQL("{} = left(t.{}::text, {})::{}").format(
                            column, column, sql.Literal(options.characters), trusted(rule.type)
                        )
                    )
                case _:
                    name = sql.Identifier(f"dd_map_{position}_{number}")
                    self._replacements(connection, name, rule, transformation, partitioned)
                    maps.append(name)
                    assignments.append(
                        sql.SQL(
                            "{} = (SELECT m.new FROM {} m WHERE m.old = t.{}::text)::{}"
                        ).format(column, name, column, trusted(rule.type))
                    )
        update = sql.SQL("UPDATE {} AS t SET {} WHERE ").format(
            _table(table, partitioned), _commas(assignments)
        )
        columns = ", ".join(str(rule.column.column) for rule in rules)
        action = f"anonymizing {table} with the rules for {columns}"
        for statement in _in_chunks(connection, table, update, transformation, partitioned):
            _execute(connection, action, statement)
        for name in maps:
            _execute(connection, "dropping replacements", sql.SQL("DROP TABLE {}").format(name))

    @staticmethod
    def _replacements(
        connection: Connection,
        name: sql.Identifier,
        rule: PlannedRule,
        transformation: Transformation,
        partitioned: frozenset[TableName],
    ) -> None:
        """Fill a temporary table mapping each original value to its replacement."""
        column = sql.Identifier(rule.column.column)
        distinct = sql.SQL("SELECT DISTINCT {}::text FROM {} WHERE {} IS NOT NULL").format(
            column, _table(rule.column.table, partitioned), column
        )
        try:
            values = [str(row[0]) for row in connection.execute(distinct)]
        except psycopg.Error as error:
            raise database_error(error, f"reading {rule.column}") from None
        mapping = transformation.mapper(rule, values)
        # Not ON COMMIT DROP: the table must outlast the commit of each chunk.
        create = sql.SQL("CREATE TEMPORARY TABLE {} (old text NOT NULL, new text)").format(name)
        _execute(connection, "preparing replacements", create)
        statement = sql.SQL("COPY {} (old, new) FROM STDIN").format(name)
        with connection.cursor() as cursor, cursor.copy(statement) as copy:
            for old, new in mapping.items():
                copy.write_row((old, new))
        # A hash index, as a B-tree entry cannot hold a value over about 2.7 kB,
        # and JSON documents and free text often are longer.
        index = sql.SQL("CREATE INDEX ON {} USING hash (old)").format(name)
        _execute(connection, "preparing replacements", index)

    # package and restore

    def package(self, source: Path, image_format: ImageFormat, directory: Path) -> None:
        """Write one format of the image into ``directory``.

        A physical image is never a copy of the working cluster's files. Those
        hold the values anonymization replaced: in old row versions, and in
        full-page images in the write-ahead log. So each database is dumped and
        restored into a freshly initialized cluster, and the image is that
        cluster's data directory. Settings made with ``ALTER SYSTEM`` come
        along in ``postgresql.auto.conf``.
        """
        info = DatabaseInfo.model_validate_json((source / _INFO).read_bytes())
        shutil.copyfile(source / _INFO, directory / _INFO)
        if image_format is ImageFormat.LOGICAL:
            self._dump(source, info, directory)
            return
        dumped = directory.parent / f".{directory.name}-dump"
        dumped.mkdir(parents=True, exist_ok=True)
        try:
            extensions = self._dump(source, info, dumped)
            datadir = directory / _DATADIR
            cluster = Cluster(self.tools, datadir, directory, [dumped])
            cluster.initialize()
            with cluster.running():
                for position, database in enumerate(info.databases):
                    cluster.create_database(database)
                    self._restore_at_versions(
                        cluster, database, dumped / dump_name(position), extensions[database]
                    )
            # Copied once the cluster has stopped: a setting such as
            # default_transaction_read_only would otherwise stop the restore.
            shutil.copyfile(source / _DATADIR / _AUTO_CONF, datadir / _AUTO_CONF)
        finally:
            shutil.rmtree(dumped, ignore_errors=True)

    def _restore_at_versions(
        self, cluster: Cluster, database: str, dump: Path, extensions: list[Extension]
    ) -> None:
        """Restore ``dump`` into ``database``, with each extension at its version.

        ``pg_dump`` writes ``CREATE EXTENSION`` without a version, which would
        install the image's default, so the schemas are restored first, then
        each extension is created as the working cluster had it, then the rest.
        """
        listing = cluster.execute("pg_restore", ["--list", str(dump)])
        schemas, schema_entries = only_toc(listing, "SCHEMA")
        _, extension_entries = only_toc(listing, "EXTENSION")
        self._restore(cluster, database, dump, "pre-data", schemas)
        with cluster.connect(database) as connection:
            for extension in extensions:
                _execute(
                    connection,
                    f"creating extension {extension.name} {extension.version}",
                    sql.SQL("CREATE EXTENSION IF NOT EXISTS {} WITH SCHEMA {} VERSION {}").format(
                        sql.Identifier(extension.name),
                        sql.Identifier(extension.schema_),
                        sql.Literal(extension.version),
                    ),
                )
        rest = filter_toc(filter_toc(listing, extension_entries), schema_entries, comments=False)
        for section in ("pre-data", "data", "post-data"):
            self._restore(cluster, database, dump, section, rest)

    def _dump(
        self, source: Path, info: DatabaseInfo, directory: Path
    ) -> dict[str, list[Extension]]:
        """Dump each of the working cluster's databases into ``directory``.

        Returns each database's extensions, in the order they were created.
        """
        cluster = Cluster(self.tools, source / _DATADIR, directory, [directory])
        extensions: dict[str, list[Extension]] = {}
        with cluster.running():
            for position, database in enumerate(info.databases):
                with cluster.connect(database) as connection:
                    extensions[database] = [
                        Extension(name=str(name), schema_=str(schema), version=str(version))
                        for name, schema, version in connection.execute(
                            "SELECT e.extname, n.nspname, e.extversion FROM pg_extension e"
                            " JOIN pg_namespace n ON n.oid = e.extnamespace ORDER BY e.oid"
                        ).fetchall()
                    ]
                cluster.execute(
                    "pg_dump",
                    [
                        "--format=custom",
                        "--no-owner",
                        "--no-privileges",
                        f"--file={directory / dump_name(position)}",
                        f"--dbname={cluster.local_conninfo(database)}",
                    ],
                )
        return extensions

    def add_accounts(self, image: Path, accounts: Sequence[Account]) -> None:
        """Give the physical image each account as a role that logs in with a password.

        A cluster starts on the image's own data directory, so the roles are
        written into it, and its ``pg_hba.conf``, which ``initdb`` wrote for
        local connections only, gains a password rule for every address. An
        ``all`` account is a superuser. A ``read`` account gets ``CONNECT`` on
        each database, and ``USAGE`` and ``SELECT`` on every table, view and
        sequence of each schema but the system ones; a copy does not change, so
        no default privileges are needed. Unlike ``pg_read_all_data`` this
        leaves ``pg_authid`` and its password hashes out of reach. Passwords
        reach the server only as SCRAM verifiers computed here, so no statement
        the server could log holds one in plain text.
        """
        datadir = image / _DATADIR
        cluster = Cluster(self.tools, datadir, image)
        with cluster.running():
            with cluster.connect(SUPERUSER) as connection:
                for account in accounts:
                    _create_role(connection, account)
                    _check_role(connection, account)
                databases = [
                    str(name)
                    for (name,) in connection.execute(
                        "SELECT datname FROM pg_database"
                        " WHERE datallowconn AND NOT datistemplate ORDER BY datname"
                    ).fetchall()
                ]
            readers = [a.user for a in accounts if a.privileges is AccountPrivileges.READ]
            if readers:
                for database in databases:
                    with cluster.connect(database) as connection:
                        _grant_reading(connection, database, readers)
            endpoint = cluster.server.endpoint
            for account in accounts:
                conninfo = make_conninfo(
                    host=endpoint.host,
                    port=str(endpoint.port),
                    dbname=SUPERUSER,
                    user=account.user,
                )
                try:
                    psycopg.connect(conninfo, password=account.password, connect_timeout=30).close()
                except psycopg.Error as error:
                    action = f"logging in with the image's account {account.user!r}"
                    raise database_error(error, action) from None
        hba = datadir / "pg_hba.conf"
        rule = "host all all all scram-sha-256"
        if rule not in hba.read_text("utf-8").splitlines():
            with hba.open("a", encoding="utf-8") as file:
                file.write(f"# package.accounts: password logins from anywhere\n{rule}\n")

    @contextmanager
    def restore(
        self, image: Path, image_format: ImageFormat, directory: Path
    ) -> Generator[RestoredImage]:
        """Bring an image up in a scratch cluster for checks."""
        info = DatabaseInfo.model_validate_json((image / _INFO).read_bytes())
        datadir = directory / _DATADIR
        directory.mkdir(parents=True, exist_ok=True)
        cluster = Cluster(self.tools, datadir, directory, [image])
        if image_format is ImageFormat.PHYSICAL:
            _copy_tree(image / _DATADIR, datadir, move_tree)
            datadir.chmod(0o700)
        else:
            cluster.initialize()
        with cluster.running(), ExitStack() as stack:
            if image_format is ImageFormat.LOGICAL:
                _restore_dumps(cluster, info, image)
            restored = PostgresRestored(cluster.connect, info.default, frozenset(info.partitioned))
            stack.callback(restored.close)
            yield restored


def _restore_dumps(cluster: Cluster, info: DatabaseInfo, folder: Path) -> None:
    """Create each database in the running ``cluster`` and restore its dump from ``folder``."""
    for position, database in enumerate(info.databases):
        cluster.create_database(database)
        cluster.execute(
            "pg_restore",
            [
                "--no-owner",
                "--no-privileges",
                "--exit-on-error",
                f"--dbname={cluster.local_conninfo(database)}",
                str(folder / dump_name(position)),
            ],
        )


def _copy_tree(
    source: Path, destination: Path, copy: Callable[[Path, Path], str | None] = copy_tree
) -> None:
    """Copy a directory with ``copy``, sharing blocks where the filesystem allows."""
    problem = copy(source, destination)
    if problem:
        message = f"cannot copy {source.name}: {problem}"
        raise EngineError(message)


_SCRAM = "SCRAM-SHA-256$"


def _create_role(connection: Connection, account: Account) -> None:
    """Create the account's role or reset it, with a SCRAM verifier for its password."""
    action = f"giving the image the account {account.user!r}"
    exists = connection.execute(
        "SELECT 1 FROM pg_roles WHERE rolname = %s", (account.user,)
    ).fetchone()
    verifier = connection.pgconn.encrypt_password(
        account.password.encode(), account.user.encode(), b"scram-sha-256"
    ).decode()
    read = account.privileges is AccountPrivileges.READ
    attributes = (
        "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        if read
        else "LOGIN SUPERUSER"
    )
    role = sql.Identifier(account.user)
    _execute(
        connection,
        action,
        sql.SQL("{} ROLE {} WITH {} PASSWORD {}").format(
            sql.SQL("CREATE" if exists is None else "ALTER"),
            role,
            sql.SQL(attributes),
            sql.Literal(verifier),
        ),
    )


def _check_role(connection: Connection, account: Account) -> None:
    """Fail unless the catalog shows the role as declared, with a SCRAM password.

    The login over the network alone does not prove this: the working
    cluster trusts the loopback address, which is where a port-forward arrives.
    """
    read = account.privileges is AccountPrivileges.READ
    row = connection.execute(
        sql.SQL(
            "SELECT rolcanlogin, rolsuper, left(rolpassword, {}) = {}"
            " FROM pg_authid WHERE rolname = %s"
        ).format(sql.Literal(len(_SCRAM)), sql.Literal(_SCRAM)),
        (account.user,),
    ).fetchone()
    if row != (True, not read, True):
        message = (
            f"checking the image's account {account.user!r} failed: the role does not log in"
            f" with a SCRAM password and {account.privileges} privileges"
        )
        raise EngineError(message)


def _grant_reading(connection: Connection, database: str, users: Sequence[str]) -> None:
    """Let ``users`` connect to ``database`` and read everything in its own schemas."""
    action = "granting read access"
    roles = sql.SQL(", ").join(sql.Identifier(user) for user in users)
    _execute(
        connection,
        action,
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), roles),
    )
    schemas = [
        str(name)
        for (name,) in connection.execute(
            "SELECT nspname FROM pg_namespace WHERE left(nspname, 3) <> 'pg_'"
            " AND nspname <> 'information_schema' ORDER BY nspname"
        ).fetchall()
    ]
    for schema in schemas:
        name = sql.Identifier(schema)
        for statement in (
            "GRANT USAGE ON SCHEMA {} TO {}",
            "GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}",
            "GRANT SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}",
        ):
            _execute(connection, action, sql.SQL(statement).format(name, roles))
