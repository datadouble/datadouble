# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Rendering a pipeline's specs from its survey's accepted decisions.

One survey renders every spec of its pipeline, one spec for each accepted
size, named ``<pipeline>-<size>`` and written to ``<pipeline>-<size>.yml``.
:func:`render` is a pure function of the accepted decisions, so the same
state always renders the same text.

A survey owns only some of a spec's settings:

- ``extends`` and ``name``, from the size;
- ``subset.seeds``, from the size's seeds;
- ``exclude`` and ``structure_only``, from table dispositions;
- ``anonymize``, from column and JSON path handling;
- ``verify.pii_scan.allow``, from false alarms that a PII scan finding backs.

A size that extends another gets only the first three: everything else it
inherits from the spec it extends. Every other setting, such as ``sources``,
``hooks``, ``subset.follow`` or ``replicate``, is written by hand, and
:meth:`RenderedSpec.text` carries it over from the spec's file unchanged,
comments and all. It replaces the owned settings' lines in the file and
leaves every other line as it was. A file whose layout it can't follow, such
as a spec written as JSON, is written out again whole instead, which keeps its
settings but loses its comments.

Within the owned settings, entries the survey can't hold stay as written:
patterns and short table names in ``exclude``, ``structure_only`` and
``anonymize``, ``anonymize`` tables that rewrite JSON inside JSON, and
``allow`` entries with patterns of their own. The survey names tables in
full, and its entries replace written ones of the same name.
"""

import datetime as dt
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, override

import yaml
from pydantic import JsonValue, TypeAdapter

from datadouble.discover import Signal
from datadouble.locales.base import Detector
from datadouble.names import ColumnName, SpecName, check_name
from datadouble.spec import EXTENDS, ExpressionRule, PiiScan, Spec, Subset, Verify
from datadouble.survey.keys import (
    ColumnKey,
    PathKey,
    SizeKey,
    SubjectKeyError,
    TableKey,
    normal_path,
)
from datadouble.survey.model import (
    Channel,
    Disposition,
    DispositionChoice,
    Evidence,
    HandlingChoice,
    Method,
    ScanEvidence,
    SizesChoice,
)
from datadouble.survey.state import DecisionRecord, State, SurveyError


class RenderError(SurveyError):
    """Accepted decisions that make no spec, such as a size that extends one with no decision."""


class SpecFileError(SurveyError):
    """A spec file that isn't a YAML mapping, or whose owned settings don't fit the spec."""


SCAN_KINDS: Final = frozenset(str(kind) for kind in Signal) & frozenset(
    str(kind) for kind in Detector
)
"""The kinds both discover and the PII scan report: what a false alarm can allow."""

ALLOW_ALL: Final = "%"
"""The ``LIKE`` pattern that allows every value a detector flags."""

_GLOB = frozenset("*?[")
_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
_ALLOW_PATH = re.compile(r"\$[.\[]")
_COMMENT_WIDTH = 100


def spec_name(pipeline: str, size: str) -> SpecName:
    """The name of the spec that a pipeline's size renders, such as ``crm-qa``."""
    return SpecName(f"{pipeline}-{size}")


def spec_file(name: str) -> str:
    """The file a spec is written to, beside the other specs of its pipeline."""
    return f"{name}.yml"


def size_of(pipeline: str, name: object) -> str | None:
    """The size a spec named ``name`` renders, or None if it isn't named for one."""
    prefix = f"{pipeline}-"
    if not isinstance(name, str) or not name.startswith(prefix):
        return None
    try:
        return check_name("size", name.removeprefix(prefix))
    except ValueError:
        return None


def table_name(key: TableKey) -> str:
    """A table's name as a spec writes it: its parts joined with dots."""
    return ".".join(key.parts)


def table_key(text: str, table_parts: int) -> TableKey | None:
    """The table a spec names in full, or None for a pattern or a short name."""
    pieces = text.split(".")
    if _GLOB.intersection(text) or len(pieces) != table_parts or not all(pieces):
        return None
    return TableKey(tuple(pieces))


def allow_name(key: ColumnKey | PathKey) -> str:
    """A column or JSON path as ``verify.pii_scan.allow`` names it: ``table.column$.path``."""
    column = key if isinstance(key, ColumnKey) else key.column
    name = f"{table_name(column.table)}.{column.column}"
    return name if isinstance(key, ColumnKey) else name + key.path


def allow_subject(text: str, table_parts: int) -> ColumnKey | PathKey | None:
    """The column or JSON path an allow entry names in full, if it does."""
    found = _ALLOW_PATH.search(text)
    column, path = (text, None) if found is None else (text[: found.start()], text[found.start() :])
    table, _, name = column.rpartition(".")
    key = table_key(table, table_parts)
    if key is None or not name:
        return None
    subject = ColumnKey(key, ColumnName(name))
    if path is None:
        return subject
    try:
        return PathKey(subject, normal_path(path))
    except SubjectKeyError:
        return None


def allowed_kinds(value: JsonValue) -> tuple[str, ...] | None:
    """The kinds an allow entry excuses wholly, if that is all it does; otherwise None.

    Only such an entry, ``{email: ["%"]}``, is a false alarm the survey can
    hold. Entries with patterns of their own stay as written.
    """
    if not isinstance(value, dict) or not value:
        return None
    kinds: list[str] = []
    for kind, patterns in value.items():
        if kind not in SCAN_KINDS or patterns != [ALLOW_ALL]:
            return None
        kinds.append(kind)
    return tuple(sorted(kinds))


def _nested(rule: JsonValue) -> bool:
    paths = rule.get("paths") if isinstance(rule, dict) else None
    return isinstance(paths, dict) and any(
        isinstance(inner, dict) and "paths" in inner for inner in paths.values()
    )


def owned_table(text: str, columns: JsonValue, table_parts: int) -> TableKey | None:
    """The table an ``anonymize`` entry names, if the survey can hold all its rules.

    A pattern, a short name, or a table with a rule that rewrites JSON inside
    JSON stays as written.
    """
    key = table_key(text, table_parts)
    if key is None or (
        isinstance(columns, dict) and any(_nested(rule) for rule in columns.values())
    ):
        return None
    return key


def _plain(value: object) -> str:
    # YAML reads unquoted timestamps as dates; a spec reads them as ISO text.
    if isinstance(value, dt.date):
        return value.isoformat()
    message = f"a value with no JSON form: {value!r}"
    raise TypeError(message)


def _json(value: object) -> JsonValue:
    return _JSON.validate_json(json.dumps(value, default=_plain))


def read_document(text: str, origin: str) -> dict[str, JsonValue]:
    """A spec file's settings, as YAML reads them, in their JSON form."""
    try:
        document = _json(yaml.safe_load(text))
    except (yaml.YAMLError, TypeError) as error:
        message = f"{origin} is not a YAML or JSON spec: {error}"
        raise SpecFileError(message) from None
    if document is None:
        return {}
    if not isinstance(document, dict):
        message = f"{origin} is not a mapping of spec settings"
        raise SpecFileError(message)
    return document


def lookup(document: Mapping[str, JsonValue], path: Sequence[str]) -> JsonValue:
    """The value at ``path`` in nested mappings, or None where one is missing."""
    value: JsonValue = dict(document)
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def strings(value: JsonValue) -> list[str]:
    """The strings in a list setting, such as ``exclude``."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


# Rendered settings, with their comments


@dataclass(frozen=True, slots=True)
class Section:
    """A mapping or list whose entries carry comments."""

    items: tuple["Item", ...]
    sequence: bool = False

    def data(self) -> JsonValue:
        """The section as plain values, without comments."""
        if self.sequence:
            return [_data(item.value) for item in self.items if not item.note]
        return {item.key: _data(item.value) for item in self.items if item.key is not None}


@dataclass(frozen=True, slots=True)
class Item:
    """One entry of a mapping (with a key) or a list (without), and the comment lines above it.

    An item with neither key nor value is a note: comment lines alone.
    """

    key: str | None
    value: "JsonValue | Section"
    comments: tuple[str, ...] = ()

    @property
    def note(self) -> bool:
        """Whether the item is comment lines alone."""
        return self.key is None and self.value is None


def _data(value: "JsonValue | Section") -> JsonValue:
    return value.data() if isinstance(value, Section) else value


def _note(*lines: str) -> Item:
    return Item(None, None, lines)


class _BlockDumper(yaml.SafeDumper):
    """Block-style YAML with sequences indented under their keys, as the docs write it."""

    @override
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        del indentless
        super().increase_indent(flow, indentless=False)


def _dump(value: JsonValue, *, flow: bool) -> str:
    return yaml.dump(
        value,
        Dumper=_BlockDumper,
        sort_keys=False,
        default_flow_style=flow,
        allow_unicode=True,
        width=1_000_000,
    )


def _scalar(value: JsonValue) -> str:
    if isinstance(value, str) and ("\n" in value or "\r" in value):
        return json.dumps(value, ensure_ascii=False)
    return _dump(value, flow=True).removesuffix("\n...\n").rstrip("\n")


def emit(item: Item, indent: int) -> list[str]:
    """The item's lines, as block-style YAML indented by ``indent`` spaces."""
    pad = " " * indent
    lines = [f"{pad}# {comment}" for comment in item.comments]
    value = item.value
    if item.note:
        return lines
    head = f"{pad}-" if item.key is None else f"{pad}{_scalar(item.key)}:"
    if isinstance(value, Section):
        if all(entry.note for entry in value.items):
            notes = [line for entry in value.items for line in emit(entry, indent)]
            return [*lines, *notes, f"{head} {'[]' if value.sequence else '{}'}"]
        body = [line for entry in value.items for line in emit(entry, indent + 2)]
        return [*lines, head, *body]
    if isinstance(value, dict | list) and value:
        body = [f"{pad}  {line}" for line in _dump(value, flow=False).splitlines()]
        return [*lines, head, *body]
    return [*lines, f"{head} {_scalar(value)}"]


def _line(record: DecisionRecord) -> str:
    """A decision's reasoning on one line, with its id, and whether a person accepted it."""
    reasoning = " ".join(record.reasoning.split())
    if len(reasoning) > _COMMENT_WIDTH:
        reasoning = reasoning[: _COMMENT_WIDTH - 3].rstrip() + "..."
    review = "" if record.reviewed else ", unreviewed"
    return f"{reasoning} (decision {record.id}{review})"


# What the survey renders


type Edit = tuple[tuple[str, ...], Item | None]
"""A setting's path, and what the survey renders for it; None takes it out of the file."""


@dataclass(frozen=True, slots=True)
class RenderedSpec:
    """One spec's owned settings, as the survey renders them."""

    name: SpecName
    size: str
    extends: SpecName | None
    """The spec this size narrows, whose other settings it inherits."""
    seeds: Item
    table_parts: int
    exclude: tuple[Item, ...] = ()
    structure_only: tuple[Item, ...] = ()
    anonymize: tuple[Item, ...] = ()
    """Tables, with their columns' rules, and notes on columns that keep real values."""
    allow: tuple[Item, ...] = ()

    def edits(self, document: Mapping[str, JsonValue]) -> tuple[Edit, ...]:
        """What the survey sets in a spec file whose settings are ``document``."""
        root = self.extends is None
        return (
            ((EXTENDS,), None if root else Item(EXTENDS, spec_file(str(self.extends)))),
            (("name",), Item("name", self.name)),
            (("exclude",), self._list("exclude", self.exclude, document) if root else None),
            (
                ("structure_only",),
                self._list("structure_only", self.structure_only, document) if root else None,
            ),
            (("subset", "seeds"), self.seeds),
            (("anonymize",), self._anonymize(document) if root else None),
            (("verify", "pii_scan", "allow"), self._allow(document) if root else None),
        )

    def _list(
        self, key: str, rendered: tuple[Item, ...], document: Mapping[str, JsonValue]
    ) -> Item | None:
        kept = [
            Item(None, name)
            for name in strings(document.get(key))
            if table_key(name, self.table_parts) is None
        ]
        items = (*kept, *rendered)
        return Item(key, Section(items, sequence=True)) if items else None

    def _anonymize(self, document: Mapping[str, JsonValue]) -> Item | None:
        written = lookup(document, ("anonymize",))
        names = {item.key for item in self.anonymize}
        kept = [
            Item(str(name), columns)
            for name, columns in (written.items() if isinstance(written, dict) else ())
            if owned_table(str(name), columns, self.table_parts) is None and name not in names
        ]
        items = (*kept, *self.anonymize)
        return Item("anonymize", Section(items)) if items else None

    def _allow(self, document: Mapping[str, JsonValue]) -> Item | None:
        written = lookup(document, ("verify", "pii_scan", "allow"))
        names = {item.key for item in self.allow}
        kept = [
            Item(str(name), value)
            for name, value in (written.items() if isinstance(written, dict) else ())
            if name not in names
            and (allow_subject(str(name), self.table_parts) is None or allowed_kinds(value) is None)
        ]
        items = (*kept, *self.allow)
        return Item("allow", Section(items)) if items else None

    def text(self, existing: str | None = None) -> str:
        """The spec file's text: ``existing`` with the owned settings rendered, the rest as it was.

        With no existing file, the text holds only the owned settings. A size
        that extends another is then a complete spec; a size that doesn't
        still needs its sources and the rest written by hand.
        """
        origin = spec_file(self.name)
        document: dict[str, JsonValue] = {}
        if existing is not None:
            document = read_document(existing, origin)
        edits = self.edits(document)
        expected = document
        for path, item in edits:
            expected = _set(expected, path, None if item is None else _data(item.value), ())
        if existing is not None:
            try:
                lines = _splice(existing.splitlines(), 0, edits, ())
            except _UnspliceableError:
                pass
            else:
                text = "".join(f"{line}\n" for line in lines)
                if _reads_as(text, expected):
                    return text
        items = [_whole(key, value, edits, ()) for key, value in expected.items()]
        return "".join(f"{line}\n" for item in items for line in emit(item, 0))


def _reads_as(text: str, expected: JsonValue) -> bool:
    """Whether spliced text reads as the settings it should hold.

    A layout the splice misreads, such as an alias of an anchor in a replaced
    setting, or a key written twice, reads otherwise or not at all.
    """
    try:
        return _json(yaml.safe_load(text)) == expected
    except yaml.YAMLError:
        return False


def render(state: State) -> dict[SpecName, RenderedSpec]:
    """Every spec of the survey's pipeline, by name, from its accepted decisions."""
    pipeline = state.header.pipeline
    sizes = {
        record.subject.name: (record, record.choice)
        for record in state.accepted(Channel.SIZES)
        if isinstance(record.subject, SizeKey) and isinstance(record.choice, SizesChoice)
    }
    for size, (record, choice) in sizes.items():
        _check_chain(size, record, choice, sizes)
    dispositions = _dispositions(state)
    anonymize, allow = _handling(state)
    rendered: dict[SpecName, RenderedSpec] = {}
    for size, (record, choice) in sorted(sizes.items()):
        seeds = Section(tuple(Item(table, condition) for table, condition in choice.seeds.items()))
        base = None if choice.extends is None else spec_name(pipeline, choice.extends)
        name = spec_name(pipeline, size)
        shared = base is None
        rendered[name] = RenderedSpec(
            name=name,
            size=size,
            extends=base,
            seeds=Item("seeds", seeds, (_line(record),)),
            table_parts=state.header.table_parts,
            exclude=dispositions[Disposition.EXCLUDE] if shared else (),
            structure_only=dispositions[Disposition.STRUCTURE_ONLY] if shared else (),
            anonymize=anonymize if shared else (),
            allow=allow if shared else (),
        )
    return rendered


def _check_chain(
    size: str,
    record: DecisionRecord,
    choice: SizesChoice,
    sizes: Mapping[str, tuple[DecisionRecord, SizesChoice]],
) -> None:
    chain = [size]
    while choice.extends is not None:
        if choice.extends not in sizes:
            message = (
                f"decision {record.id}: size {chain[-1]} extends size {choice.extends}, which has"
                " no accepted decision"
            )
            raise RenderError(message)
        if choice.extends in chain:
            cycle = " -> ".join([*chain, choice.extends])
            message = f"sizes extend each other in a cycle: {cycle}"
            raise RenderError(message)
        chain.append(choice.extends)
        record, choice = sizes[choice.extends]


def _dispositions(state: State) -> dict[Disposition, tuple[Item, ...]]:
    records = [
        (record.subject, record, record.choice.disposition)
        for record in state.accepted(Channel.DISPOSITION)
        if isinstance(record.subject, TableKey) and isinstance(record.choice, DispositionChoice)
    ]
    return {
        disposition: tuple(
            Item(None, table_name(table), (_line(record),))
            for table, record, given in records
            if given is disposition
        )
        for disposition in Disposition
    }


def _rule(record: DecisionRecord) -> JsonValue | None:
    """The spec's rule for a handling decision, or None for one that keeps real values."""
    choice = record.choice
    if not isinstance(choice, HandlingChoice) or choice.rule is None:
        return None
    rule = choice.rule
    if choice.where is not None:
        if not isinstance(rule, ExpressionRule):
            message = (
                f"decision {record.id} handles {record.subject} with {choice.method} only where"
                f" {choice.where}, and a spec can limit only an expression to some rows; write"
                " it as an expression, or drop the condition"
            )
            raise RenderError(message)
        rule = ExpressionRule(expression=rule.expression, where=choice.where)
    return _json(rule.model_dump(mode="json", exclude_defaults=True))


def scan_kinds(evidence: Iterable[Evidence]) -> tuple[str, ...]:
    """The kinds of scan finding a false alarm's evidence names: what its allow entry excuses."""
    found = {str(item.scan) for item in evidence if isinstance(item, ScanEvidence)}
    return tuple(sorted(found & SCAN_KINDS))


def _kept(record: DecisionRecord) -> Item:
    choice = record.choice
    method = choice.method if isinstance(choice, HandlingChoice) else Method.KEEP_REAL
    where = choice.where if isinstance(choice, HandlingChoice) else None
    what = "keeps real values" if method is Method.KEEP_REAL else "is a false alarm"
    limit = "" if where is None else f" where {' '.join(where.split())}"
    return _note(f"{record.subject} {what}{limit}: {_line(record)}")


def _method(record: DecisionRecord) -> Method | None:
    return record.choice.method if isinstance(record.choice, HandlingChoice) else None


def _column(
    column: ColumnKey, record: DecisionRecord | None, paths: list[tuple[PathKey, DecisionRecord]]
) -> list[Item]:
    """The items one column renders under its table: a rule, or notes."""
    rules = [(path, found, rule) for path, found in paths if (rule := _rule(found)) is not None]
    notes = [_kept(found) for _, found in paths if _rule(found) is None]
    whole = None if record is None else _rule(record)
    if record is not None and whole is not None:
        if rules:
            message = (
                f"decision {record.id} anonymizes all of {column}, and decision {rules[0][1].id}"
                " a JSON path inside it; supersede one of them"
            )
            raise RenderError(message)
        return [*notes, Item(column.column, whole, (_line(record),))]
    own = [] if record is None else [_kept(record)]
    if not rules:
        return [*own, *notes]
    entries = tuple(Item(path.path, rule, (_line(found),)) for path, found, rule in rules)
    return [*own, Item(column.column, Section((Item("paths", Section((*notes, *entries))),)))]


def _handling(state: State) -> tuple[tuple[Item, ...], tuple[Item, ...]]:
    records = state.accepted(Channel.HANDLING)
    columns = {
        record.subject: record for record in records if isinstance(record.subject, ColumnKey)
    }
    paths: dict[ColumnKey, list[tuple[PathKey, DecisionRecord]]] = {}
    allow: list[Item] = []
    for record in records:
        subject = record.subject
        if isinstance(subject, PathKey):
            paths.setdefault(subject.column, []).append((subject, record))
        kinds = scan_kinds(record.evidence) if _method(record) is Method.FALSE_ALARM else ()
        if kinds and isinstance(subject, ColumnKey | PathKey):
            entry: dict[str, JsonValue] = {kind: [ALLOW_ALL] for kind in kinds}
            allow.append(Item(allow_name(subject), entry, (_line(record),)))
    tables: dict[TableKey, list[Item]] = {}
    for column in sorted({*columns, *paths}, key=str):
        tables.setdefault(column.table, []).extend(
            _column(column, columns.get(column), paths.get(column, []))
        )
    anonymize: list[Item] = []
    for table, items in sorted(tables.items(), key=lambda entry: str(entry[0])):
        if all(item.note for item in items):
            anonymize.extend(items)
        else:
            anonymize.append(Item(table_name(table), Section(tuple(items))))
    return tuple(anonymize), tuple(allow)


# Writing the owned settings into a spec file


class _UnspliceableError(Exception):
    """A file whose layout the splice can't follow, so it is written out again whole."""


_ORDERS: dict[tuple[str, ...], tuple[str, ...]] = {
    (): (EXTENDS, *Spec.model_fields),
    ("subset",): tuple(Subset.model_fields),
    ("verify",): tuple(Verify.model_fields),
    ("verify", "pii_scan"): tuple(PiiScan.model_fields),
}
_KEY = re.compile(r"""("[^"]*"|'[^']*'|[^\s#"'\[\]{},&*!|>%@`?-][^:#]*?)[ \t]*:(?:[ \t]+(.*))?$""")


def _position(keys: Sequence[object], key: str, where: tuple[str, ...]) -> int:
    """Where a new key goes among ``keys``: after the last one a spec writes before it."""
    order = _ORDERS.get(where, ())
    rank = order.index(key) if key in order else len(order)
    at = 0
    for index, other in enumerate(keys):
        if other in order and order.index(str(other)) < rank:
            at = index + 1
    return at


def _set(
    mapping: Mapping[str, JsonValue],
    path: tuple[str, ...],
    value: JsonValue,
    where: tuple[str, ...],
) -> dict[str, JsonValue]:
    """``mapping`` with ``path`` set to ``value``, or taken out for None, as a splice leaves it."""
    key, rest = path[0], path[1:]
    result = dict(mapping)
    if rest:
        inner = result.get(key)
        value = _set(inner if isinstance(inner, dict) else {}, rest, value, (*where, key))
        value = value or None
    if value is None:
        result.pop(key, None)
        return result
    if key in result:
        result[key] = value
        return result
    entries = list(result.items())
    entries.insert(_position(list(result), key, where), (key, value))
    return dict(entries)


def _whole(key: str, value: JsonValue, edits: Sequence[Edit], where: tuple[str, ...]) -> Item:
    """A setting as an item, with the rendered items (and their comments) where they go."""
    path = (*where, key)
    for target, item in edits:
        if target == path and item is not None:
            return item
    if isinstance(value, dict) and any(target[: len(path)] == path for target, _ in edits):
        return Item(key, Section(tuple(_whole(k, v, edits, path) for k, v in value.items())))
    return Item(key, value)


@dataclass(slots=True)
class _Entry:
    key: str
    lead: list[str]
    """Comment and blank lines above the key, at its indent."""
    lines: list[str] = field(default_factory=list[str])
    """The key's line and every line under it."""


def _depth(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _entries(lines: list[str], indent: int) -> tuple[list[str], list[_Entry], list[str]]:
    """A block mapping's lines at ``indent``: the lines before its keys, its entries, the rest."""
    entries: list[_Entry] = []
    pending: list[str] = []
    for line in lines:
        stripped = line.strip()
        depth = _depth(line)
        if not stripped or (stripped.startswith("#") and (depth <= indent or not entries)):
            pending.append(line)
            continue
        found = _KEY.match(line, indent) if depth == indent else None
        if found is not None:
            entries.append(_Entry(str(yaml.safe_load(found.group(1))), pending, [line]))
            pending = []
            continue
        if not entries or depth < indent or (depth == indent and not stripped.startswith("-")):
            raise _UnspliceableError
        entries[-1].lines.extend([*pending, line])
        pending = []
    head: list[str] = []
    if entries and indent == 0:
        head, entries[0].lead = entries[0].lead, []
    return head, entries, pending


def _content(lines: Iterable[str]) -> bool:
    return any(line.strip() and not line.strip().startswith("#") for line in lines)


def _wrap(key: str, rest: tuple[str, ...], item: Item) -> Item:
    """``item``, at ``rest`` under ``key``, inside the mappings that hold it."""
    for outer in reversed((key, *rest[:-1])):
        item = Item(outer, Section((item,)))
    return item


def _descend(entry: _Entry, indent: int, edit: Edit, where: tuple[str, ...]) -> bool:
    """Make ``edit`` inside ``entry``'s mapping; return whether anything is left in it."""
    first, body = entry.lines[0], entry.lines[1:]
    found = _KEY.match(first, indent)
    if found is not None and found.group(2) and not found.group(2).startswith("#"):
        raise _UnspliceableError
    inner = next((_depth(line) for line in body if _content([line])), indent + 2)
    body = _splice(body, inner, [edit], where)
    entry.lines = [first, *body]
    return _content(body)


def _splice(
    lines: list[str], indent: int, edits: Sequence[Edit], where: tuple[str, ...]
) -> list[str]:
    """``lines``, a block mapping at ``indent``, with each edit under ``where`` made."""
    head, entries, tail = _entries(lines, indent)
    for path, item in edits:
        key, rest = path[len(where)], path[len(where) + 1 :]
        found = next((entry for entry in entries if entry.key == key), None)
        if found is None:
            if item is not None:
                wrapped = _wrap(key, rest, item) if rest else item
                at = _position([entry.key for entry in entries], key, where)
                entries.insert(at, _Entry(key, [], emit(wrapped, indent)))
        elif rest:
            if not _descend(found, indent, (path, item), (*where, key)):
                entries.remove(found)
        elif item is None:
            entries.remove(found)
        else:
            found.lines = emit(item, indent)
    return [*head, *(line for entry in entries for line in (*entry.lead, *entry.lines)), *tail]
