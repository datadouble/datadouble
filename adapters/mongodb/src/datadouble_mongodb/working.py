# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The scratch side: working databases, anonymization, images and restores.

``load`` restores the group's collections from the extract into a fresh
``mongod`` with ``mongorestore`` (which also builds the indexes) and applies
the fallbacks for missing parents. ``transform`` copies the stopped data
directory and anonymizes the copy, so an interrupted transform leaves the
loaded database untouched. ``package`` writes a ``mongodump`` archive (logical) or
the data directory of a fresh server restored from one (physical); ``restore``
brings either back up.
"""

import datetime as dt
import shutil
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from bson import Decimal128
from pydantic import BaseModel, ConfigDict
from pymongo import UpdateMany
from pymongo.database import Database
from pymongo.errors import PyMongoError

from datadouble import progress
from datadouble.catalog import ColumnKind, Requirement
from datadouble.engine import EngineError, RestoredImage, TableCount, Transformation, one_extract
from datadouble.files import copy_tree, move_tree
from datadouble.fixed import stored
from datadouble.names import ColumnRef, TableName
from datadouble.planner import Fixup, Plan, PlannedGroup, PlannedRule
from datadouble.spec import ExpressionRule, FixedRule, Hook, ImageFormat, NullRule, ShortenRule
from datadouble.subset import Edge, EdgeMode
from datadouble_mongodb.filters import Document, as_document, as_list, parse
from datadouble_mongodb.server import MongoServer, Tools
from datadouble_mongodb.source import ExtractIndex, failure

_DBPATH = "db"
_ARCHIVE = "database.archive"
_INFO = "database.json"
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


class DatabaseInfo(BaseModel):
    """Stored beside a working database and in every image."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    database: str
    server_version: str


def _single(edge: Edge) -> tuple[str, str]:
    if len(edge.columns) != 1:
        message = f"{edge.name}: MongoDB references must have one field on each side"
        raise EngineError(message)
    return edge.columns[0], edge.parent_columns[0]


class MongoRestored:
    """A database open for checks: a restored image, or a working database."""

    def __init__(self, database: Database[dict[str, object]]) -> None:
        """Wrap a database."""
        self.database = database

    def counts(self, tables: Iterable[TableName]) -> dict[TableName, int]:
        """Documents per collection."""
        try:
            return {table: self.database[table.name].count_documents({}) for table in tables}
        except PyMongoError as error:
            raise failure(error, "counting") from None

    def orphans(self, edge: Edge) -> int:
        """Child documents with a reference (or array element) that has no parent."""
        child, parent = _single(edge)
        when: Document = parse(edge.when, _EPOCH, f"{edge.name} `when`") if edge.when else {}
        try:
            parents = self.database[edge.parent.name].distinct(parent)
            pipeline: list[Document] = [
                {"$match": {**when, child: {"$ne": None}}},
                {"$unwind": f"${child}"},
                {"$match": {child: {"$nin": parents}}},
                {"$group": {"_id": "$_id"}},
                {"$count": "orphans"},
            ]
            found = list(self.database[edge.child.name].aggregate(pipeline))
        except PyMongoError as error:
            raise failure(error, f"checking {edge.name}") from None
        return int(str(found[0]["orphans"])) if found else 0

    def text_values(self, column: ColumnRef) -> Iterator[str]:
        """Distinct values at a field path as text, streamed: strings, numbers, booleans, dates.

        A boolean reads ``true`` or ``false``, and a date as ISO 8601 in UTC.
        """
        pipeline: list[Document] = [
            {"$match": {column.column: {"$type": list(_SCALARS)}}},
            {"$group": {"_id": f"${column.column}"}},
        ]
        try:
            for document in self.database[column.table.name].aggregate(pipeline, allowDiskUse=True):
                yield bson_text(document["_id"])
        except PyMongoError as error:
            raise failure(error, f"scanning {column}") from None

    def failing_rows(self, query: str) -> int:
        """Documents an assertion returns: ``{"collection": ..., "pipeline": [...]}``."""
        assertion = parse(query, _EPOCH, "an assertion")
        collection = assertion.get("collection")
        pipeline = as_list(assertion.get("pipeline"))
        if not isinstance(collection, str) or pipeline is None:
            message = 'a MongoDB assertion is {"collection": "...", "pipeline": [...]}'
            raise EngineError(message)
        try:
            stages = [stage for item in pipeline if (stage := as_document(item)) is not None]
            return len(list(self.database[collection].aggregate(stages)))
        except PyMongoError as error:
            raise failure(error, "running an assertion") from None


def _copy_tree(
    source: Path, destination: Path, copy: Callable[[Path, Path], str | None] = copy_tree
) -> None:
    """Copy a directory with ``copy``, sharing blocks where the filesystem allows."""
    problem = copy(source, destination)
    if problem:
        message = f"cannot copy {source.name}: {problem}"
        raise EngineError(message)


def apply_fixup(database: Database[dict[str, object]], fixup: Fixup) -> None:
    """Null references to missing parents, or insert stub parents for them."""
    edge = fixup.edge
    child, parent = _single(edge)
    when: Document = parse(edge.when, _EPOCH, f"{edge.name} `when`") if edge.when else {}
    try:
        present = database[edge.parent.name].distinct(parent) if fixup.parent_present else []
        missing: Document = {**when, child: {"$ne": None, "$nin": present}}
        if fixup.mode is EdgeMode.NULL:
            database[edge.child.name].update_many(missing, {"$set": {child: None}})
            return
        values = database[edge.child.name].distinct(child, missing)
        for value in values:
            database[edge.parent.name].update_one(
                {parent: value}, {"$setOnInsert": {parent: value}}, upsert=True
            )
    except PyMongoError as error:
        raise failure(error, f"applying the fallback for {edge.name}") from None


class MongoWorking:
    """Working databases and images under one scratch directory."""

    def __init__(self, tools: Tools, scratch: Path) -> None:
        """Use ``tools`` for every server under ``scratch``."""
        self.tools = tools
        self.scratch = scratch
        self._version: str | None = None

    def server_version(self) -> str:
        """The version of the image's ``mongod``."""
        if self._version is None:
            self._version = self.tools.version(self.scratch)
        return self._version

    def close(self) -> None:
        """Nothing to stop: each call starts and stops its own servers."""

    def available(self) -> tuple[Requirement, ...]:
        """Nothing yet: this adapter reports no requirements of its sources."""
        return ()

    def load(
        self,
        plan: Plan,  # noqa: ARG002 - the protocol passes the plan; restoring needs only the group
        group: PlannedGroup,
        extracts: tuple[Path, ...],
        directory: Path,
        hooks: tuple[Hook, ...],
    ) -> tuple[TableCount, ...]:
        """Restore the group's collections and apply its fallbacks."""
        extract = one_extract(extracts)
        if hooks:
            message = "the mongodb adapter does not run hooks"
            raise EngineError(message)
        index = ExtractIndex.model_validate_json((extract / "index.json").read_bytes())
        members = set(group.tables)
        server = MongoServer(self.tools, directory / _DBPATH, directory, [extract])
        with server.running(), server.client() as client:
            includes = [
                f"--nsInclude={index.database}.{c.table.name}"
                for c in index.collections
                if c.table in members
            ]
            if includes:
                progress.step(f"restoring {len(includes)} collection(s) with mongorestore")
                server.tool("mongorestore", [*includes, str(extract)])
            database = client[index.database]
            for fixup in group.fixups:
                apply_fixup(database, fixup)
            counts = MongoRestored(database).counts(group.tables)
        info = DatabaseInfo(database=index.database, server_version=self.server_version())
        (directory / _INFO).write_text(info.model_dump_json(indent=2), "utf-8")
        return tuple(TableCount(table=t, rows=n) for t, n in counts.items())

    def transform(
        self,
        group: PlannedGroup,
        source: Path,
        directory: Path,
        transformation: Transformation,
    ) -> tuple[TableCount, ...]:
        """Copy the working database and anonymize the copy."""
        if transformation.hooks:
            message = "the mongodb adapter does not run hooks"
            raise EngineError(message)
        directory.parent.mkdir(parents=True, exist_ok=True)
        _copy_tree(source, directory)
        info = DatabaseInfo.model_validate_json((directory / _INFO).read_bytes())
        server = MongoServer(self.tools, directory / _DBPATH, directory)
        with server.running(), server.client() as client:
            database = client[info.database]
            tables = list(transformation.tables().items())
            for _, rules in progress.each("anonymizing collection", tables, lambda t: t[0]):
                # Each rule reads what the ones before it wrote, so cuts come last.
                for step in transformation.steps(rules):
                    for rule in step.rules:
                        self._anonymize(database, rule, step)
            counts = MongoRestored(database).counts(group.tables)
        return tuple(TableCount(table=t, rows=n) for t, n in counts.items())

    @staticmethod
    def _anonymize(
        database: Database[dict[str, object]], rule: PlannedRule, transformation: Transformation
    ) -> None:
        collection = database[rule.column.table.name]
        field = rule.column.column
        try:
            match rule.rule:
                case NullRule():
                    collection.update_many({field: {"$ne": None}}, {"$set": {field: None}})
                case ExpressionRule(expression=expression, where=where):
                    value = parse(
                        f'{{"value": {expression}}}', _EPOCH, f"the expression for {rule.column}"
                    )
                    match_: Document = (
                        parse(where, _EPOCH, f"the `where` for {rule.column}") if where else {}
                    )
                    collection.update_many(match_, [{"$set": {field: value["value"]}}])
                case ShortenRule(shorten=options):
                    # The type is checked with $expr, since {"$type": "string"} also matches an
                    # array that holds a string. $substrCP counts whole characters.
                    held = f"${field}"
                    collection.update_many(
                        {"$expr": {"$eq": [{"$type": held}, "string"]}},
                        [{"$set": {field: {"$substrCP": [held, 0, options.characters]}}}],
                    )
                case FixedRule() if rule.kind in _TYPED:
                    collection.update_many(
                        {field: {"$type": _TYPED[rule.kind]}},
                        {"$set": {field: typed_fixed(rule.rule, rule.kind)}},
                    )
                case _:
                    originals = [v for v in collection.distinct(field) if isinstance(v, str | int)]
                    mapping = transformation.mapper(rule, [str(v) for v in originals])
                    updates = [
                        UpdateMany(
                            {field: original},
                            {"$set": {field: _typed(original, mapping[str(original)])}},
                        )
                        for original in originals
                    ]
                    if updates:
                        collection.bulk_write(updates, ordered=False)
        except PyMongoError as error:
            raise failure(error, f"anonymizing {rule.column}") from None

    # package and restore

    def package(self, source: Path, image_format: ImageFormat, directory: Path) -> None:
        """Write one format of the image into ``directory``.

        A physical image is never a copy of the working server's files. Those
        hold the values anonymization replaced: in the journal and in blocks
        WiredTiger freed. So the database is dumped and restored into a fresh
        server, and the image is that server's data directory.
        """
        shutil.copyfile(source / _INFO, directory / _INFO)
        if image_format is ImageFormat.LOGICAL:
            self._dump(source, directory)
            return
        dumped = directory.parent / f".{directory.name}-dump"
        dumped.mkdir(parents=True, exist_ok=True)
        try:
            self._dump(source, dumped)
            server = MongoServer(self.tools, directory / _DBPATH, directory, [dumped])
            with server.running():
                server.tool("mongorestore", [f"--archive={dumped / _ARCHIVE}", "--gzip"])
        finally:
            shutil.rmtree(dumped, ignore_errors=True)

    def _dump(self, source: Path, directory: Path) -> None:
        """Dump the working server's database into ``directory``."""
        info = DatabaseInfo.model_validate_json((source / _INFO).read_bytes())
        server = MongoServer(self.tools, source / _DBPATH, directory, [directory])
        with server.running():
            server.tool(
                "mongodump",
                [f"--db={info.database}", f"--archive={directory / _ARCHIVE}", "--gzip"],
            )

    @contextmanager
    def restore(
        self, image: Path, image_format: ImageFormat, directory: Path
    ) -> Generator[RestoredImage]:
        """Bring an image up in a scratch server for checks."""
        info = DatabaseInfo.model_validate_json((image / _INFO).read_bytes())
        directory.mkdir(parents=True, exist_ok=True)
        if image_format is ImageFormat.PHYSICAL:
            _copy_tree(image / _DBPATH, directory / _DBPATH, move_tree)
        server = MongoServer(self.tools, directory / _DBPATH, directory, [image])
        with server.running(), server.client() as client:
            if image_format is ImageFormat.LOGICAL:
                server.tool("mongorestore", [f"--archive={image / _ARCHIVE}", "--gzip"])
            yield MongoRestored(client[info.database])


_SCALARS = ("string", "bool", "int", "long", "double", "decimal", "date")
"""The BSON types whose values ``text_values`` reads."""


def bson_text(value: object) -> str:
    """A BSON value as text: a boolean as ``true`` or ``false``, a date in ISO 8601."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ")
    return str(value)


_TYPED: dict[ColumnKind, str] = {
    ColumnKind.BOOLEAN: "bool",
    ColumnKind.FLOAT: "double",
    ColumnKind.DECIMAL: "decimal",
    ColumnKind.TIMESTAMP: "date",
}
"""The BSON type a fixed value fills in each kind of field it writes as that type, not text."""


def typed_fixed(rule: FixedRule, kind: ColumnKind) -> object:
    """The BSON value ``rule`` writes in a boolean, number or date field of ``kind``.

    A date without a time zone is read as UTC, as MongoDB stores every date.
    """
    text = stored(rule.fixed, kind)
    match kind:
        case ColumnKind.BOOLEAN:
            return text == "1"
        case ColumnKind.FLOAT:
            return float(text)
        case ColumnKind.DECIMAL:
            return Decimal128(text)
        case _:
            return dt.datetime.fromisoformat(text).replace(tzinfo=dt.UTC)


def _typed(original: object, replacement: str) -> object:
    """Keep integer fields integers when a hash or a fixed integer replaced them."""
    if (
        isinstance(original, int)
        and not isinstance(original, bool)
        and replacement.removeprefix("-").isdigit()
    ):
        return int(replacement)
    return replacement
