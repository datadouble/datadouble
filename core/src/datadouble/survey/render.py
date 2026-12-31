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
- ``subset.follow.down``, from the size's child edges, when it names any;
- the fallbacks in ``subset.edges``, from the size's, when it names any;
- ``exclude.tables`` and ``structure_only``, from the dispositions of tables
  and of table patterns;
- ``anonymize``, from column and JSON path handling;
- ``verify.pii_scan.allow``, from false alarms and public data that a PII scan
  finding backs;
- ``subset.virtual_fks``, from the references columns are decided to make.

A size that extends another gets only the first three: everything else it
inherits from the spec it extends, plus ``subset.follow.down`` when the size
names child edges. Every other setting, such as ``sources``, ``hooks``,
``subset.follow`` of a size that names no child edges, or ``replicate``, is
written by hand, and
:meth:`RenderedSpec.text` carries it over from the spec's file unchanged,
comments and all. Inside the owned settings it writes again only the entries
whose values changed, adds new ones last, and keeps every other line, so a
survey that holds what its files say renders them back byte for byte. A file
whose layout it can't follow, such as a spec written as JSON, is written out
again whole instead, which keeps its settings but loses its comments.

Within the owned settings, entries the survey can't hold stay as written:
short table names in ``exclude.tables`` and ``structure_only``, patterns and short
table names in ``anonymize``, ``anonymize`` tables that rewrite JSON inside JSON,
``allow`` entries with patterns of their own, and virtual references that
name a parent table without its column, or several columns. The survey names tables in
full, and its entries replace written ones of the same name.

Entries about a subject with an open proposal or question stay as written
too, and the survey's own entries for that subject wait, so rendering before
anyone decides never takes protection away. A size that extends another
keeps its own ``exclude.tables``, ``structure_only``, ``anonymize``, ``allow`` and
``virtual_fks`` while a proposal or question about the size is open.
"""

import datetime as dt
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Final, override

import yaml
from pydantic import JsonValue, TypeAdapter, ValidationError

from datadouble.locales.base import Detector
from datadouble.names import ColumnName, SpecName, check_name
from datadouble.spec import (
    EXTENDS,
    Exclude,
    ExpressionRule,
    Follow,
    OnMissing,
    PiiScan,
    Rule,
    Spec,
    SpecError,
    Subset,
    Verify,
    merge_documents,
    read_layers,
)
from datadouble.survey.keys import (
    GLOB,
    ColumnKey,
    PathKey,
    PatternKey,
    SizeKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
    normal_path,
    parent,
)
from datadouble.survey.model import (
    ActorKind,
    Channel,
    Disposition,
    DispositionChoice,
    Evidence,
    HandlingChoice,
    HookEvidence,
    Method,
    RelationsChoice,
    ScanEvidence,
    SizesChoice,
    public_reason,
)
from datadouble.survey.state import (
    DecisionRecord,
    Review,
    State,
    SurveyError,
    resolve_key,
    within,
)


class RenderError(SurveyError):
    """Accepted decisions that make no spec, such as a size that extends one with no decision."""


class SpecFileError(SurveyError):
    """A spec file that isn't a YAML mapping, or whose owned settings don't fit the spec."""


SCAN_KINDS: Final = frozenset(str(kind) for kind in Detector)
"""The kinds the PII scan reports: what a false alarm or public data can allow."""

ALLOW_ALL: Final = "%"
"""The ``LIKE`` pattern that allows every value a detector flags."""

_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
_RULE: TypeAdapter[Rule] = TypeAdapter(Rule)
_ALLOW_PATH = re.compile(r"\$[.\[]")
_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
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


def misnamed(pipeline: str, file: str, document: Mapping[str, JsonValue]) -> str | None:
    """Why drift can't read a pipeline's spec file ``file``, or None if it can.

    Drift reads a file only when its ``name`` is the spec its file name
    holds, ``<pipeline>-<size>``, so it can tell which size the file is.
    """
    name = document.get("name")
    size = size_of(pipeline, name)
    if size is not None and spec_file(spec_name(pipeline, size)) == file:
        return None
    return (
        f"{file} holds the spec {name!r}; a survey renders the size <size> of pipeline"
        f" {pipeline} as {pipeline}-<size>.yml, so it can't tell which size this file is"
    )


def table_name(key: TableKey) -> str:
    """A table's name as a spec writes it: its parts joined with dots.

    A spec has no quotes for a part that holds a dot, such as the collection
    ``fs.files``: it matches such names part by part from the right.
    """
    return ".".join(key.parts)


type Known = Mapping[str, TableKey]
"""Tables the survey knows, by the name a spec writes them with."""


def known_tables(state: State) -> dict[str, TableKey]:
    """Every table the survey has a subject or an alias in, by its spec name."""
    found: dict[str, TableKey] = {}
    for key in [*state.subjects, *state.aliases]:
        current: SubjectKey | None = key
        while current is not None and not isinstance(current, TableKey):
            current = parent(current)
        if current is not None:
            found[table_name(current)] = current
    return found


def table_key(text: str, table_parts: int, known: Known | None = None) -> TableKey | None:
    """The table a spec names in full, or None for a pattern or a short name.

    A name with more dots than a table has parts is a table whose parts hold
    dots only if the survey knows that table, in ``known``.
    """
    if GLOB.intersection(text):
        return None
    pieces = text.split(".")
    if len(pieces) == table_parts and all(pieces):
        return TableKey(tuple(pieces))
    return None if known is None else known.get(text)


def listed(text: str, table_parts: int, known: Known | None = None) -> TableKey | PatternKey | None:
    """The table or table pattern an ``exclude.tables`` or ``structure_only`` entry names.

    None for a short name, or a pattern no key can hold, which stay as written.
    """
    found = table_key(text, table_parts, known)
    if found is not None or not GLOB.intersection(text):
        return found
    try:
        return PatternKey(text)
    except SubjectKeyError:
        return None


def allow_name(key: ColumnKey | PathKey) -> str:
    """A column or JSON path as ``verify.pii_scan.allow`` names it: ``table.column$.path``."""
    column = key if isinstance(key, ColumnKey) else key.column
    name = f"{table_name(column.table)}.{column.column}"
    return name if isinstance(key, ColumnKey) else name + key.path


def allow_subject(
    text: str, table_parts: int, known: Known | None = None
) -> ColumnKey | PathKey | None:
    """The column or JSON path an allow entry names in full, if it does.

    A ``$`` that ends a table or column name, as in ``app.obj$.name``, looks
    like the start of a path too, so each place a path could start is tried
    in turn, and then the whole entry as a column.
    """
    splits = [
        (text[: found.start()], text[found.start() :]) for found in _ALLOW_PATH.finditer(text)
    ]
    for column, path in [*splits, (text, None)]:
        table, _, name = column.rpartition(".")
        key = table_key(table, table_parts, known)
        if key is None or not name:
            continue
        subject = ColumnKey(key, ColumnName(name))
        if path is None:
            return subject
        try:
            return PathKey(subject, normal_path(path))
        except SubjectKeyError:
            continue
    return None


def _arrow_split(text: str) -> list[str]:
    """A reference's sides, split at ``->`` with the spaces around it dropped."""
    return [side.strip() for side in text.split("->")]


def fallback(policy: JsonValue) -> bool:
    """Whether a ``subset.edges`` entry is a fallback, rather than ``follow: all``."""
    return isinstance(policy, dict) and policy.get("on_missing", "") in _FALLBACKS


_FALLBACKS = frozenset({None, *(what.value for what in OnMissing)})
"""What a written ``on_missing`` may be; YAML reads ``null`` as None."""


def virtual_name(child: ColumnKey, parent: ColumnKey) -> str:
    """A reference as ``subset.virtual_fks`` names it: ``child.column -> parent.column``."""
    return f"{table_name(child.table)}.{child.column} -> {table_name(parent.table)}.{parent.column}"


def _named_column(text: str, table_parts: int, known: Known | None) -> ColumnKey | None:
    text = text.strip()
    if known is not None and text in known:
        return None  # a table, which leaves its column to the parent's primary key
    table, dot, column = text.rpartition(".")
    if not dot or not column or "(" in text or ")" in text:
        return None
    key = table_key(table, table_parts, known)
    return None if key is None else ColumnKey(key, ColumnName(column))


def virtual_reference(
    text: str, value: JsonValue, table_parts: int, known: Known | None = None
) -> tuple[ColumnKey, RelationsChoice] | None:
    """The child column and reference a ``subset.virtual_fks`` entry makes, if a survey holds it.

    A survey holds a reference from one column to one column of a table named
    in full, for every row or for the rows a ``when`` condition selects. A
    parent named without its column, several columns, or a short name stays
    as written.
    """
    match _arrow_split(text):
        case [left, right]:
            child = _named_column(left, table_parts, known)
            parent = _named_column(right, table_parts, known)
        case _:
            return None
    if child is None or parent is None:
        return None
    if value is None or value == {}:
        return child, RelationsChoice(parent=parent)
    when = value.get("when") if isinstance(value, dict) and len(value) == 1 else None
    if not isinstance(when, str) or not when:
        return None
    return child, RelationsChoice(parent=parent, when=when)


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


def spelled_twice(rule: JsonValue) -> list[tuple[str, ...]]:
    """The JSON paths a ``paths`` rule writes more than once, each spelling of each.

    ``.*`` and ``[*]`` are the same step, so ``$.a.*.b`` and ``$.a[*].b``
    name the same values. A survey holds one rule a path, so a column that
    writes one path twice stays as written.
    """
    paths = rule.get("paths") if isinstance(rule, dict) else None
    spellings: dict[str, list[str]] = {}
    for written in paths if isinstance(paths, dict) else ():
        try:
            spellings.setdefault(normal_path(written), []).append(written)
        except SubjectKeyError:
            continue
    return [tuple(found) for found in spellings.values() if len(found) > 1]


def owned_table(
    text: str, columns: JsonValue, table_parts: int, known: Known | None = None
) -> TableKey | None:
    """The table an ``anonymize`` entry names, if the survey can hold all its rules.

    A pattern, a short name, or a table with a rule that rewrites JSON inside
    JSON stays as written.
    """
    key = table_key(text, table_parts, known)
    if key is None or (
        isinstance(columns, dict) and any(_nested(rule) for rule in columns.values())
    ):
        return None
    return key


def _meaning(value: JsonValue) -> JsonValue:
    """A spec rule as a spec reads it, defaults left out."""
    return _JSON.validate_python(
        _RULE.validate_python(value).model_dump(mode="json", exclude_defaults=True)
    )


def _plain(value: object) -> str:
    # YAML reads unquoted timestamps as dates; a spec reads them as ISO text.
    if isinstance(value, dt.date):
        return value.isoformat()
    message = f"a value with no JSON form: {value!r}"
    raise TypeError(message)


def _json(value: object) -> JsonValue:
    return _JSON.validate_json(json.dumps(value, default=_plain))


def read_document(text: str, origin: str) -> dict[str, JsonValue]:
    """A spec file's settings, as YAML reads them, in their JSON form.

    A file that writes ``exclude`` as a list is refused: the survey reads and
    writes the tables under ``exclude.tables``, and would lose the list.
    """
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
    if isinstance(document.get("exclude"), list):
        message = (
            f"{origin} writes `exclude` as a list; `exclude` is a mapping from a kind to its"
            " patterns, so list each table under `exclude.tables`"
        )
        raise SpecFileError(message)
    return document


def lookup(document: Mapping[str, JsonValue], path: Sequence[str]) -> JsonValue:
    """The value at ``path`` in nested mappings, or None where one is missing."""
    value: JsonValue = dict(document)
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


@dataclass(frozen=True, slots=True)
class Written:
    """What a size's spec file says under ``subset``."""

    own: Mapping[str, JsonValue]
    """The file's own ``subset``."""
    base: Mapping[str, JsonValue]
    """The ``subset`` of the specs it extends that aren't sizes, merged as a build merges them."""
    unread: str | None = None
    """Why the files it extends couldn't be read, or None if they could."""


def subsets(pipeline: str, files: Mapping[str, str], directory: Path) -> dict[str, Written]:
    """What each size's spec file says under ``subset``, by the size's name.

    ``files`` maps the name of each of the pipeline's files in ``directory``
    to its text. A file drift can't read, since its name doesn't fit the spec
    it holds, is left out. A size may extend another size, whose rules the
    survey decides, and specs that are no size of their own, whose rules only
    their files hold.
    """
    sizes: dict[str, str] = {}
    documents: dict[str, dict[str, JsonValue]] = {}
    for file, text in files.items():
        document = read_document(text, file)
        size = size_of(pipeline, document.get("name"))
        if size is not None and misnamed(pipeline, file, document) is None:
            sizes[file] = size
            documents[file] = document
    layers: dict[str, dict[PurePosixPath, dict[str, JsonValue]]] = {}
    unread: dict[str, str] = {}
    for file in sizes:
        try:
            layers[file] = read_layers(directory / file)
        except SpecError as error:
            unread[file] = str(error)
    found: dict[str, Written] = {}
    for file, size in sizes.items():
        chain = layers.get(file, {})
        extended = [str(path) for path in chain if str(path) in sizes and str(path) != file]
        # A spec that a size it extends extends too is merged with that size.
        theirs = {path for each in extended for path in layers.get(each, {})}
        base: dict[str, JsonValue] = {}
        for path, document in chain.items():
            if str(path) != file and str(path) not in sizes and path not in theirs:
                base = merge_documents(base, _subset(document))
        found[size] = Written(_subset(documents[file]), base, unread.get(file))
    return found


def _subset(document: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    subset = document.get("subset")
    return subset if isinstance(subset, dict) else {}


def strings(value: JsonValue) -> list[str]:
    """The strings in a list setting, such as ``structure_only``."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


EXCLUDE_TABLES: Final = ("exclude", "tables")
"""Where a spec lists the tables it excludes."""

STRUCTURE_ONLY: Final = ("structure_only",)
"""Where a spec lists the tables it copies without rows."""

TABLE_LISTS: Final = (EXCLUDE_TABLES, STRUCTURE_ONLY)
"""The settings that list tables and table patterns, which the survey owns. The other
kinds under ``exclude``, such as ``namespaces``, are written by hand."""


def setting_name(path: Sequence[str]) -> str:
    """A setting's path as people write it: ``exclude.tables``."""
    return ".".join(path)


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
    subject: SubjectKey | None = field(default=None, compare=False)
    """What the survey rendered the item for: a table, or the column a rule or note is on."""
    told: bool = field(default=True, compare=False)
    """Whether the comments hold reasoning a person or agent gave.

    Drift's own reasoning only says what the file says, so its comments are
    written only where the entry changes.
    """

    @property
    def note(self) -> bool:
        """Whether the item is comment lines alone."""
        return self.key is None and self.value is None


def _data(value: "JsonValue | Section") -> JsonValue:
    return value.data() if isinstance(value, Section) else value


def _note(*lines: str, told: bool = True) -> Item:
    return Item(None, None, lines, told=told)


class _BlockDumper(yaml.SafeDumper):
    """Block-style YAML with sequences indented under their keys, as the docs write it."""

    @override
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        del indentless
        super().increase_indent(flow, indentless=False)


def _represent_text(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    """Text on one line: anything unprintable, a line break above all, escaped in double quotes."""
    if text.isprintable():
        return dumper.represent_str(text)
    return yaml.ScalarNode("tag:yaml.org,2002:str", text, style='"')


_BlockDumper.add_representer(str, _represent_text)


def _represent_script(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    """Text with line breaks as a literal block, as people write SQL; anything else as above.

    YAML writes the block only where one can hold the text as it is, so text
    with trailing spaces stays in double quotes. Only block-style dumps use
    it, never the one-line form of an item's key.
    """
    lines = text.split("\n")
    # Breaks kept at the end would hang on the lines after the block, so they stay quoted.
    kept = text.endswith("\n\n") or not text.rstrip("\n")
    if len(lines) > 1 and not kept and all(map(str.isprintable, lines)):
        return yaml.ScalarNode("tag:yaml.org,2002:str", text, style="|")
    return _represent_text(dumper, text)


class _ScriptDumper(_BlockDumper):
    """Block-style YAML whose values with line breaks are literal blocks."""


_ScriptDumper.add_representer(str, _represent_script)


def _printable(text: str) -> str:
    """``text`` with every unprintable character escaped, so it stays on one comment line."""
    if text.isprintable():
        return text
    return "".join(
        character if character.isprintable() else character.encode("unicode_escape").decode()
        for character in text
    )


def _dump(value: JsonValue, *, flow: bool) -> str:
    """``value`` as YAML: in flow style, all on one line; in block style, scripts as blocks."""
    return yaml.dump(
        value,
        Dumper=_BlockDumper if flow else _ScriptDumper,
        sort_keys=False,
        default_flow_style=flow,
        allow_unicode=True,
        width=1_000_000,
    )


def _scalar(value: JsonValue) -> str:
    return _dump(value, flow=True).removesuffix("\n...\n").rstrip("\n")


def emit(item: Item, indent: int) -> list[str]:
    """The item's lines, as block-style YAML indented by ``indent`` spaces.

    No line holds a line break of any kind, even in a comment about a name
    that has one, so the lines read back as the same lines. Text with line
    breaks, such as a hook's SQL, is a literal block where YAML can hold it
    as it is, and otherwise one double-quoted line.
    """
    pad = " " * indent
    lines = [f"{pad}# {_printable(comment)}" for comment in item.comments]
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
    if isinstance(value, str) and "\n" in value:
        # A block's first line goes beside the key, and its lines under it.
        first, *rest = _dump(value, flow=False).removesuffix("\n...\n").splitlines()
        return [*lines, f"{head} {first}", *(f"{pad}{line}" for line in rest)]
    return [*lines, f"{head} {_scalar(value)}"]


def _line(record: DecisionRecord) -> str:
    """A decision's reasoning on one line, with its id, and who accepted it.

    Public data says its reasoning whole, since it is why the values are public and
    drift reads it back.
    """
    reason = _reason(record)
    if reason is not None:
        return f"{reason}{_cited(record)}"
    reasoning = " ".join((record.reasoning or "no reason given").split())
    if len(reasoning) > _COMMENT_WIDTH:
        reasoning = reasoning[: _COMMENT_WIDTH - 3].rstrip() + "..."
    return f"{reasoning}{_cited(record)}"


def _cited(record: DecisionRecord) -> str:
    """`` (decision 4)``, with ``, unreviewed`` until a person accepts it.

    A decision a policy made names the policy instead: ``, by policy/staff-names``.
    """
    if record.policy is not None:
        return f" (decision {record.id}, by {record.policy})"
    review = ", unreviewed" if record.review is Review.UNREVIEWED else ""
    return f" (decision {record.id}{review})"


def _reason(record: DecisionRecord) -> str | None:
    """Why a public data decision's values are public: its reasoning; None for other decisions."""
    return public_reason(record.choice, record.reasoning)


PUBLIC_DATA = "public data: "
"""How the comment on a public data decision's ``allow`` entry starts, which drift reads."""


def _told(record: DecisionRecord) -> bool:
    """Whether a person or agent gave the decision's reasoning, rather than drift."""
    return record.proposed_by.kind is not ActorKind.UNKNOWN


def _paths(rule: JsonValue) -> dict[str, JsonValue] | None:
    """A written column rule's JSON paths, when it is a ``paths`` rule and nothing else."""
    paths = rule.get("paths") if isinstance(rule, dict) and len(rule) == 1 else None
    return paths if isinstance(paths, dict) else None


def _path_key(
    column: ColumnKey, spelling: str, resolve: Callable[[SubjectKey], SubjectKey]
) -> SubjectKey | None:
    """A written JSON path's subject, by the survey's current names; None for one it can't read."""
    try:
        return resolve(PathKey(column, normal_path(spelling)))
    except SubjectKeyError:
        return None


def _rendered_paths(entry: Item) -> Section | None:
    """The paths a rendered column item holds, if it renders a ``paths`` rule."""
    value = entry.value
    inner = value.items[0].value if isinstance(value, Section) and value.items else None
    return inner if isinstance(inner, Section) else None


def _empty(item: Item) -> bool:
    """Whether an item is a mapping or list with nothing in it but drift's own notes."""
    return isinstance(item.value, Section) and all(
        entry.note and not entry.told for entry in item.value.items
    )


def _shown(item: Item) -> Item:
    """``item`` without the notes drift's own reasoning gave, which only say what the file says."""
    value = item.value
    if not isinstance(value, Section):
        return item
    entries = tuple(_shown(entry) for entry in value.items if entry.told or not entry.note)
    return replace(item, value=Section(entries, value.sequence))


def _held_column(as_written: Item, held: tuple[Item, ...]) -> Item:
    """A column the survey renders nothing for, with just the JSON paths that wait."""
    return Item(as_written.key, Section((Item("paths", Section(held)),)), (), as_written.subject)


type _Partial = tuple[str, Item, tuple[Item, ...]]
"""A column written as a ``paths`` rule with paths that wait: its table as written, the
column as written, and the paths that stay."""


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
    seeds: Item | None
    """The size's seeds; None, for an open size, leaves them as written."""
    table_parts: int
    follow: Item | None = None
    """The child edges the size follows down; None leaves ``subset.follow`` as written."""
    on_missing: Mapping[str, OnMissing] | None = None
    """What becomes of references whose parent the size doesn't copy; with none,
    ``subset.edges`` stays as written."""
    exclude: tuple[Item, ...] = ()
    structure_only: tuple[Item, ...] = ()
    anonymize: tuple[Item, ...] = ()
    """Tables, with their columns' rules, and notes on columns that keep real values."""
    allow: tuple[Item, ...] = ()
    relations: tuple[Item, ...] = ()
    """Each column's reference, as a ``subset.virtual_fks`` entry."""
    held: frozenset[SubjectKey] = frozenset()
    """Subjects with an open proposal or question, whose written entries stay as written."""
    recorded: frozenset[SubjectKey] = frozenset()
    """Subjects with any decision or question in the survey. A written rule or listed table
    with none is a hand edit drift hasn't read, which :meth:`unread` names."""
    settled: frozenset[SubjectKey] = frozenset()
    """Subjects a person decided after the last question about them, which the decision answers."""
    aliases: Mapping[SubjectKey, SubjectKey] = field(default_factory=dict[SubjectKey, SubjectKey])
    """The survey's old names, so written entries that use them find their subjects."""
    known: Known = field(default_factory=dict[str, TableKey])
    """The survey's tables by spec name, for names whose parts hold dots."""
    replaced: tuple[str, ...] = ()
    """Hook statements that accepted rules replace, which rendering takes out of their hooks."""
    open: bool = False
    """The size has an open proposal or question and no accepted decision. It renders only
    into its file, which keeps its ``extends``, seeds and ``subset.follow`` as written, and
    narrows another size when it says ``extends``."""

    def _resolve(self, key: SubjectKey) -> SubjectKey:
        return resolve_key(key, self.aliases)

    def _holds(self, key: SubjectKey) -> bool:
        """Whether an open proposal or question is about ``key`` itself."""
        return self._resolve(key) in self.held

    def _unrecorded(self, key: SubjectKey) -> bool:
        """Whether the survey has no decision or question about ``key``, or inside a column.

        A table that holds a column doesn't count: a table's disposition says nothing
        about its columns' rules.
        """
        found = self._resolve(key)
        if not isinstance(found, ColumnKey):
            return found not in self.recorded
        return not any(within(subject, found) for subject in self.recorded)

    def _holds_rule(self, key: SubjectKey) -> bool:
        """Whether one is open about a column or JSON path, or anything inside it or holding it.

        The table that holds a column doesn't count.
        """
        found = self._resolve(key)
        return any(
            not isinstance(held, TableKey) and (within(found, held) or within(held, found))
            for held in self.held
        )

    def _root(self, document: Mapping[str, JsonValue]) -> bool:
        """Whether the file extends no other size, so it holds the shared settings."""
        return lookup(document, (EXTENDS,)) is None if self.open else self.extends is None

    def unread(self, existing: str) -> tuple[str, ...]:
        """What rendering would take out of ``existing`` that the survey has never seen.

        A column's rule under ``anonymize``, or a table in ``exclude.tables`` or
        ``structure_only``, whose subject has no decision or question at all. Drift
        proposes every entry of a file it reads, so such an entry is a hand edit made
        since, and taking it out would undo it without anyone deciding to.
        """
        document = read_document(existing, spec_file(self.name))
        if not self._root(document):
            return ()
        found: list[str] = []
        for setting in TABLE_LISTS:
            for name in strings(lookup(document, setting)):
                table = listed(name, self.table_parts, self.known)
                if table is not None and self._unrecorded(table):
                    found.append(f"{setting_name(setting)} {name}")
        written = lookup(document, ("anonymize",))
        for name, columns in written.items() if isinstance(written, dict) else ():
            table = owned_table(name, columns, self.table_parts, self.known)
            if table is None or not isinstance(columns, dict):
                continue
            found.extend(
                f"anonymize {name}.{column}"
                for column in columns
                if self._unrecorded(ColumnKey(table, ColumnName(column)))
            )
        return tuple(found)

    def _edged(self, document: Mapping[str, JsonValue]) -> bool:
        """Whether the size says what its fallbacks are, and there are some to write or remove."""
        if self.on_missing is None:
            return False
        written = lookup(document, ("subset", "edges"))
        return bool(self.on_missing) or (
            isinstance(written, dict) and any(fallback(policy) for policy in written.values())
        )

    def _edges(self, document: Mapping[str, JsonValue]) -> Item:
        """The size's fallbacks, after the ``follow: all`` references its file already has."""
        chosen = self.on_missing or {}
        written = lookup(document, ("subset", "edges"))
        kept = tuple(
            Item(name, policy)
            for name, policy in (written.items() if isinstance(written, dict) else ())
            if name not in chosen and not fallback(policy)
        )
        ours = (
            Item(name, {"on_missing": None if what is OnMissing.NULL else what.value})
            for name, what in sorted(chosen.items())
        )
        return Item("edges", Section((*kept, *ours)))

    def edits(self, document: Mapping[str, JsonValue]) -> tuple[Edit, ...]:
        """What the survey sets in a spec file whose settings are ``document``."""
        root = self._root(document)
        sized: tuple[Edit, ...] = (
            *(() if self.seeds is None else ((("subset", "seeds"), self.seeds),)),
            *(() if self.follow is None else ((("subset", "follow", "down"), self.follow),)),
            *(((("subset", "edges"), self._edges(document)),) if self._edged(document) else ()),
        )
        owned: tuple[Edit, ...] = (
            (EXCLUDE_TABLES, self._list(EXCLUDE_TABLES, self.exclude, document) if root else None),
            (
                STRUCTURE_ONLY,
                self._list(STRUCTURE_ONLY, self.structure_only, document) if root else None,
            ),
            *sized,
            (("subset", "virtual_fks"), self._virtual(document) if root else None),
            (("anonymize",), self._anonymize(document) if root else None),
            (("verify", "pii_scan", "allow"), self._allow(document) if root else None),
        )
        if not root and (self.open or self._holds(SizeKey(self.size))):
            owned = tuple(
                edit for edit in owned if edit[0][0] == "subset" and edit[0][1] != "virtual_fks"
            )
        hooks = self._hooks(document)
        if self.open:
            kept: tuple[Edit, ...] = ()  # the file's own extends stays as written
        else:
            kept = (((EXTENDS,), None if root else Item(EXTENDS, spec_file(str(self.extends)))),)
        return (
            *kept,
            (("name",), Item("name", self.name)),
            *owned,
            *(() if hooks is None else (hooks,)),
        )

    def _hooks(self, document: Mapping[str, JsonValue]) -> Edit | None:
        """The file's ``after_transform`` hooks without the statements accepted rules replace.

        None when no hook holds one, so the hooks stay as written, comments and all.
        """
        path = ("hooks", "after_transform")
        written = lookup(document, path)
        if not self.replaced or not isinstance(written, list):
            return None
        kept: list[JsonValue] = []
        for hook in written:
            script = hook.get("sql") if isinstance(hook, dict) else None
            left = script if isinstance(script, str) else None
            for statement in self.replaced:
                left = None if left is None else without_statement(left, statement)
            if isinstance(hook, dict) and left is not None and left != script:
                kept.append({**hook, "sql": left})
            elif left is not None or script is None:
                kept.append(hook)
        if kept == written:
            return None
        return (path, Item("after_transform", kept) if kept else None)

    def _written_tables(self, document: Mapping[str, JsonValue]) -> dict[SubjectKey, list[str]]:
        """The tables and patterns the file's table lists name, by current names."""
        found: dict[SubjectKey, list[str]] = {}
        for setting in TABLE_LISTS:
            for name in strings(lookup(document, setting)):
                key = listed(name, self.table_parts, self.known)
                if key is not None:
                    found.setdefault(self._resolve(key), []).append(name)
        return found

    def _list(
        self, path: tuple[str, ...], rendered: tuple[Item, ...], document: Mapping[str, JsonValue]
    ) -> Item | None:
        written = self._written_tables(document)
        held = {table for table in written if self._holds(table)}
        # A table in both lists is excluded, so its structure_only entry changes nothing.
        excluded: set[SubjectKey | None] = set()
        if path == STRUCTURE_ONLY:
            excluded = {item.subject for item in self.exclude}
        kept = [
            Item(None, name)
            for name in strings(lookup(document, path))
            if (table := listed(name, self.table_parts, self.known)) is None
            or self._resolve(table) in held | excluded
        ]
        items = (*kept, *(item for item in rendered if item.subject not in held))
        return Item(path[-1], Section(items, sequence=True)) if items else None

    def _twice(self, column: ColumnKey, rule: JsonValue) -> set[SubjectKey]:
        """The paths a column's rule writes twice that nobody has decided since."""
        found = {
            self._resolve(PathKey(column, normal_path(spellings[0])))
            for spellings in spelled_twice(rule)
        }
        return found - self.settled

    def _written_rules(
        self, written: JsonValue, names: set[str | None]
    ) -> tuple[list[Item], dict[str, list[Item]], dict[SubjectKey, _Partial]]:
        """What stays of the written ``anonymize``.

        Tables the survey can't hold, columns that stay whole, and the JSON
        paths that wait in each column written as a ``paths`` rule.
        """
        kept: list[Item] = []
        whole: dict[str, list[Item]] = {}
        partial: dict[SubjectKey, _Partial] = {}
        for name, columns in written.items() if isinstance(written, dict) else ():
            table = owned_table(name, columns, self.table_parts, self.known)
            if table is None:
                if name not in names:
                    kept.append(Item(name, columns))
                continue
            for column, rule in columns.items() if isinstance(columns, dict) else ():
                subject = self._resolve(ColumnKey(table, ColumnName(column)))
                as_written = Item(column, rule, (), subject)
                paths = _paths(rule)
                if paths is None or self._holds(subject):
                    if self._holds_rule(subject):
                        whole.setdefault(name, []).append(as_written)
                    continue
                named = ColumnKey(table, ColumnName(column))
                twice = self._twice(named, rule)
                held = tuple(
                    Item(spelling, value, (), path)
                    for spelling, value in paths.items()
                    if (path := _path_key(named, spelling, self._resolve)) is not None
                    and (self._holds_rule(path) or path in twice)
                )
                if held:
                    partial[subject] = (name, as_written, held)
        return kept, whole, partial

    def _anonymize(self, document: Mapping[str, JsonValue]) -> Item | None:
        """The ``anonymize`` setting: the survey's rules, and what stays as written.

        A column with a proposal or question open about it stays whole. In a
        column written as a ``paths`` rule, only the paths with one open, or
        written twice and not decided since, stay, and the others render.
        """
        names = {item.key for item in self.anonymize}
        kept, whole, partial = self._written_rules(lookup(document, ("anonymize",)), names)
        waiting = {item.subject for items in whole.values() for item in items}
        rendered: list[Item] = []
        for item in self.anonymize:
            if item.subject in waiting:
                continue
            value = item.value
            if not isinstance(value, Section):
                rendered.append(item)
                continue
            inner = [
                column
                for entry in value.items
                if entry.subject not in waiting
                and (column := self._column(entry, partial)) is not None
            ]
            inner.extend(
                _held_column(*partial.pop(subject)[1:])
                for subject in [subject for subject in partial if parent(subject) == item.subject]
            )
            inner.extend(whole.pop(str(item.key), []))
            if inner:
                rendered.append(Item(item.key, Section(tuple(inner)), item.comments, item.subject))
        for name, as_written, held in partial.values():
            whole.setdefault(name, []).append(_held_column(as_written, held))
        extra = [Item(name, Section(tuple(items))) for name, items in whole.items()]
        items = (*kept, *rendered, *extra)
        return Item("anonymize", Section(items)) if items else None

    def _column(self, entry: Item, partial: dict[SubjectKey, _Partial]) -> Item | None:
        """A rendered column, with the JSON paths that wait as written, taken out of ``partial``.

        None for a column whose every path waits on something the file doesn't write.
        """
        if entry.note or entry.subject is None:
            return entry
        found = partial.pop(entry.subject, None)
        paths = _rendered_paths(entry)
        if paths is None:
            # A whole-column rule can't sit beside paths that wait: the column stays as written.
            return entry if found is None else found[1]
        held = () if found is None else found[2]
        waiting = {item.subject for item in held}
        rendered = tuple(
            path
            for path in paths.items
            if path.subject not in waiting
            and not (isinstance(path.subject, PathKey) and self._holds_rule(path.subject))
        )
        if not any(not path.note for path in (*rendered, *held)):
            return None
        return replace(entry, value=Section((Item("paths", Section((*rendered, *held))),)))

    def _allow(self, document: Mapping[str, JsonValue]) -> Item | None:
        written = lookup(document, ("verify", "pii_scan", "allow"))
        names = {item.key for item in self.allow}
        kept: list[Item] = []
        waiting: set[SubjectKey] = set()
        entries = written.items() if isinstance(written, dict) else ()
        subjects = [
            None
            if (found := allow_subject(name, self.table_parts, self.known)) is None
            else self._resolve(found)
            for name, _ in entries
        ]
        for (name, value), subject in zip(entries, subjects, strict=True):
            if subject is not None and allowed_kinds(value) is not None:
                # One path allowed twice, spelled two ways, waits until someone decides it.
                twice = subjects.count(subject) > 1 and subject not in self.settled
                if not self._holds_rule(subject) and not twice:
                    continue
                waiting.add(subject)
            elif name in names:
                continue
            kept.append(Item(name, value))
        rendered = [item for item in self.allow if item.subject not in waiting]
        items = (*kept, *rendered)
        return Item("allow", Section(items)) if items else None

    def _virtual(self, document: Mapping[str, JsonValue]) -> Item | None:
        written = lookup(document, ("subset", "virtual_fks"))
        names = {item.key for item in self.relations}
        kept: list[Item] = []
        waiting: set[SubjectKey] = set()
        for name, value in written.items() if isinstance(written, dict) else ():
            found = virtual_reference(name, value, self.table_parts, self.known)
            if found is not None:
                if not self._holds(found[0]):
                    continue
                waiting.add(self._resolve(found[0]))
                kept.append(Item(name, value))
            elif name not in names:
                kept.append(Item(name, value))
        rendered = [item for item in self.relations if item.subject not in waiting]
        items = (*kept, *rendered)
        return Item("virtual_fks", Section(items)) if items else None

    def identity(self, where: tuple[str, ...], name: str) -> str | SubjectKey:
        """What an entry named ``name`` under ``where`` is about, written or rendered.

        A written entry and a rendered one with the same identity are about
        the same thing: a table by its current name, a JSON path whatever
        its spelling, an allow entry by its column or path, a reference
        whatever its spacing. Anything else is its own name.
        """
        found: SubjectKey | None = None
        match where:
            case ("exclude", "tables") | ("structure_only",):
                found = listed(name, self.table_parts, self.known)
            case ("anonymize",):
                found = table_key(name, self.table_parts, self.known)
            case ("anonymize", _, _, "paths"):
                try:
                    return normal_path(name)
                except SubjectKeyError:
                    return name
            case ("verify", "pii_scan", "allow"):
                found = allow_subject(name, self.table_parts, self.known)
            case ("subset", "virtual_fks"):
                return " -> ".join(_arrow_split(name))
            case _:
                return name
        return name if found is None else self._resolve(found)

    def _spelling(self, where: tuple[str, ...], written: str, rendered: str) -> bool:
        """Whether two names for one entry differ only in how they spell it, not what they name."""
        match where:
            case ("anonymize", _, _, "paths") | ("subset", "virtual_fks"):
                return True
            case ("verify", "pii_scan", "allow"):
                found = allow_subject(written, self.table_parts, self.known)
                return found is not None and found == allow_subject(
                    rendered, self.table_parts, self.known
                )
            case _:
                return False

    @staticmethod
    def _same(where: tuple[str, ...], written: JsonValue, rendered: JsonValue) -> bool:
        """Whether a written value means what a rendered one does, such as a default spelled out."""
        if written == rendered:
            return True
        match where:
            case ("anonymize", _) | ("anonymize", _, _, "paths"):
                try:
                    return _meaning(written) == _meaning(rendered)
                except ValidationError:
                    return False
            case ("subset", "virtual_fks"):
                return (written or {}) == (rendered or {})
            case _:
                return False

    def _arrange(self, item: Item, written: JsonValue, where: tuple[str, ...]) -> Item:
        """``item`` with its entries in ``written``'s order, new ones last, spelled as written.

        So rendering keeps the order a person gave a list or mapping, and the
        spelling of a JSON path or reference that means the same.
        """
        section = item.value
        if not isinstance(section, Section) or item.key is None:
            return item
        path = (*where, item.key)
        ranked: list[tuple[int, Item]] = []
        if section.sequence:
            names = [self.identity(path, value) for value in strings(written)]
            for entry in section.items:
                name = self.identity(path, str(_data(entry.value)))
                ranked.append((names.index(name) if name in names else len(names), entry))
        else:
            mapping = written if isinstance(written, dict) else {}
            keys = list(mapping)
            names = [self.identity(path, key) for key in keys]
            taken: set[int] = set()
            for entry in section.items:
                key = entry.key
                at = None if key is None else _match(names, taken, self.identity(path, key))
                if at is None or key is None:
                    ranked.append((len(keys), entry))
                    continue
                taken.add(at)
                spelled = keys[at]
                respelled = (
                    replace(entry, key=spelled)
                    if spelled != key and self._spelling(path, spelled, key)
                    else entry
                )
                if self._same(path, mapping[spelled], _data(respelled.value)):
                    # A value written another way that means the same stays as written.
                    respelled = replace(respelled, value=mapping[spelled])
                ranked.append((at, self._arrange(respelled, mapping[spelled], path)))
        ranked.sort(key=lambda pair: pair[0])
        arranged = Section(tuple(entry for _, entry in ranked), section.sequence)
        return replace(item, value=arranged)

    def _read(self, existing: str | None, *, own: bool) -> dict[str, JsonValue]:
        """The settings of the text rendering writes into; refuses a file of another spec's."""
        origin = spec_file(self.name)
        if existing is None:
            if self.open:
                message = (
                    f"{origin}: size {self.size} has no accepted decision, so it renders only"
                    " into its file, and there is none"
                )
                raise RenderError(message)
            return {}
        document = read_document(existing, origin)
        if own and document and document.get("name") != self.name:
            message = (
                f"{origin} holds the spec {document.get('name')!r}, not {self.name}, so the"
                " survey can't read what it says, and rendering would lose it; rename the"
                f" file, or set its name to {self.name}"
            )
            raise RenderError(message)
        return document

    def text(self, existing: str | None = None, *, own: bool = True) -> str:
        """The spec file's text: ``existing`` with the owned settings rendered, the rest as it was.

        With no existing file, the text holds only the owned settings. A size
        that extends another is then a complete spec; a size that doesn't
        still needs its sources and the rest written by hand. The file keeps
        its line endings, LF or CRLF.

        ``existing`` is the spec's own file unless ``own`` is False, when it
        is another spec's text to start from. Its own file, unless empty, must
        hold the spec by name: drift reads no other, so rendering over it would
        lose what it says without anyone deciding to.
        """
        origin = spec_file(self.name)
        document = self._read(existing, own=own)
        edits = tuple(
            (path, None if item is None else self._arrange(item, lookup(document, path), path[:-1]))
            for path, item in self.edits(document)
        )
        # A setting the file lacks, and the survey has nothing for, isn't written empty.
        edits = tuple(
            (
                path,
                None
                if item is not None and _empty(item) and lookup(document, path) is None
                else item,
            )
            for path, item in edits
        )
        expected = document
        for path, item in edits:
            expected = _set(expected, path, None if item is None else _data(item.value), ())
        if existing is not None:
            crlf = "\r\n" in existing and "\n" not in existing.replace("\r\n", "")
            newline = "\r\n" if crlf else "\n"
            lines = existing.split("\n")
            if lines[-1] == "":
                lines.pop()
            if crlf:
                lines = [line.removesuffix("\r") for line in lines]
            try:
                spliced = _Splice(self.identity).mapping(lines, 0, edits, ())
            except _UnspliceableError:
                pass
            else:
                text = "".join(f"{line}{newline}" for line in spliced)
                if _reads_as(text, expected):
                    return text
        items = [_whole(key, value, edits, ()) for key, value in expected.items()]
        text = "".join(f"{line}\n" for item in items for line in emit(_shown(item), 0))
        if not _reads_as(text, expected):
            message = (
                f"{origin}: the rendered spec doesn't read back as the settings it should hold,"
                " so it isn't written"
            )
            raise RenderError(message)
        return text


def _reads_as(text: str, expected: JsonValue) -> bool:
    """Whether spliced text reads as the settings it should hold.

    A layout the splice misreads, such as an alias of an anchor in a replaced
    setting, or a key written twice, reads otherwise or not at all.
    """
    try:
        return _json(yaml.safe_load(text)) == expected
    except yaml.YAMLError:
        return False


def without_statement(script: str, statement: str) -> str | None:
    """``script`` with ``statement`` and the semicolon after it taken out.

    None when nothing but comments, semicolons and space is left, so the
    hook goes. ``script`` comes back as it is when it doesn't hold the
    statement.
    """
    at = script.find(statement)
    if at < 0:
        return script
    rest = script[at + len(statement) :]
    after = rest.lstrip(" \t")
    if after.startswith(";"):
        rest = after[1:]
    left = script[:at] + rest.removeprefix("\n")
    if not _SQL_COMMENT.sub("", left).replace(";", "").strip():
        return None
    return left


def replaced_statements(state: State) -> tuple[str, ...]:
    """The hook statements accepted handling decisions replace, as their evidence cites them."""
    return tuple(
        dict.fromkeys(
            item.hook
            for record in state.accepted(Channel.HANDLING)
            for item in record.evidence
            if isinstance(item, HookEvidence)
        )
    )


def settled(state: State) -> frozenset[SubjectKey]:
    """The subjects someone decided after the last question about them was asked.

    Such a decision answers the question: it no longer holds what the file
    says, and a JSON path the file writes twice renders once, as decided.
    """
    asked: dict[SubjectKey, int] = {}
    for question in state.questions.values():
        if question.subject is not None:
            asked[question.subject] = max(asked.get(question.subject, 0), question.id)
    return frozenset(
        subject
        for (subject, _), seq in state.current.items()
        if state.decisions[seq].version > asked.get(subject, state.decisions[seq].version)
    )


def render(state: State) -> dict[SpecName, RenderedSpec]:
    """Every spec of the survey's pipeline, by name, from its accepted decisions.

    A size with an open proposal or question and no accepted decision renders
    too, as an open spec: only into its file, if it has one, whose own
    ``extends``, seeds and ``subset.follow`` stay as written.
    """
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
    relations = _relations(state)
    done = settled(state)
    held = frozenset(
        [record.subject for record in state.proposed()]
        + [
            record.subject
            for record in state.open_questions()
            if record.subject is not None and record.subject not in done
        ]
    )
    aliases, known = state.aliases, known_tables(state)
    recorded = frozenset(
        resolve_key(subject, aliases)
        for subject in (
            *(record.subject for record in state.decisions.values()),
            *(record.subject for record in state.questions.values()),
        )
        if subject is not None
    )
    replaced = replaced_statements(state)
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
            seeds=Item("seeds", seeds, (_line(record),), told=_told(record)),
            table_parts=state.header.table_parts,
            follow=Item("down", list(choice.follow)) if choice.follow is not None else None,
            on_missing=choice.on_missing,
            exclude=dispositions[Disposition.EXCLUDE] if shared else (),
            structure_only=dispositions[Disposition.STRUCTURE_ONLY] if shared else (),
            anonymize=anonymize if shared else (),
            allow=allow if shared else (),
            relations=relations if shared else (),
            held=held,
            recorded=recorded,
            settled=done,
            aliases=aliases,
            known=known,
            replaced=replaced,
        )
    for size in sorted({key.name for key in held if isinstance(key, SizeKey)} - sizes.keys()):
        name = spec_name(pipeline, size)
        rendered[name] = RenderedSpec(
            name=name,
            size=size,
            extends=None,
            seeds=None,
            table_parts=state.header.table_parts,
            exclude=dispositions[Disposition.EXCLUDE],
            structure_only=dispositions[Disposition.STRUCTURE_ONLY],
            anonymize=anonymize,
            allow=allow,
            relations=relations,
            held=held,
            recorded=recorded,
            settled=done,
            aliases=aliases,
            known=known,
            replaced=replaced,
            open=True,
        )
    return dict(sorted(rendered.items()))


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
                f"{record.named}: size {chain[-1]} extends size {choice.extends}, which has"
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
        if isinstance(record.subject, TableKey | PatternKey)
        and isinstance(record.choice, DispositionChoice)
    ]
    return {
        disposition: tuple(
            Item(None, _listed_name(subject), (_line(record),), subject, told=_told(record))
            for subject, record, given in records
            if given is disposition
        )
        for disposition in Disposition
    }


def _listed_name(subject: TableKey | PatternKey) -> str:
    return subject.glob if isinstance(subject, PatternKey) else table_name(subject)


def _relations(state: State) -> tuple[Item, ...]:
    items = [
        Item(
            virtual_name(record.subject, target),
            {} if when is None else {"when": when},
            (_line(record),),
            record.subject,
            told=_told(record),
        )
        for record in state.accepted(Channel.RELATIONS)
        if isinstance(record.subject, ColumnKey) and isinstance(record.choice, RelationsChoice)
        for target, when in record.choice.references
    ]
    return tuple(sorted(items, key=lambda item: str(item.key)))


def _rule(record: DecisionRecord) -> JsonValue | None:
    """The spec's rule for a handling decision, or None for one that keeps real values."""
    choice = record.choice
    if not isinstance(choice, HandlingChoice) or choice.rule is None:
        return None
    rule = choice.rule
    if isinstance(rule, ExpressionRule):
        # Only an expression takes a condition; the survey keeps it in the handling.
        rule = ExpressionRule(expression=rule.expression, where=choice.where)
    return _json(rule.model_dump(mode="json", exclude_defaults=True))


def scan_kinds(evidence: Iterable[Evidence]) -> tuple[str, ...]:
    """The kinds of scan finding a decision's evidence names: what its allow entry excuses."""
    found = {str(item.scan) for item in evidence if isinstance(item, ScanEvidence)}
    return tuple(sorted(found & SCAN_KINDS))


ALLOWING = frozenset({Method.FALSE_ALARM, Method.PUBLIC_DATA})
"""The methods whose scan evidence renders an ``allow`` entry."""

_KEPT: dict[Method | None, str] = {
    Method.FALSE_ALARM: "is a false alarm",
    Method.PUBLIC_DATA: "is public data",
}


def _kept(record: DecisionRecord) -> Item:
    what = _KEPT.get(_method(record), "keeps real values")
    return _note(f"{record.subject} {what}: {_line(record)}", told=_told(record))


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
                f"{record.named} gives all of {column} a rule, and {rules[0][1].named}"
                " one to a JSON path inside it; supersede one of them"
            )
            raise RenderError(message)
        return [*notes, Item(column.column, whole, (_line(record),), told=_told(record))]
    own = [] if record is None else [_kept(record)]
    if not rules:
        return [*own, *notes]
    entries = tuple(
        Item(path.path, rule, (_line(found),), path, told=_told(found))
        for path, found, rule in rules
    )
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
        kinds = scan_kinds(record.evidence) if _method(record) in ALLOWING else ()
        if kinds and isinstance(subject, ColumnKey | PathKey):
            entry: dict[str, JsonValue] = {kind: [ALLOW_ALL] for kind in kinds}
            reason = _reason(record)
            comment = _line(record) if reason is None else PUBLIC_DATA + _line(record)
            item = Item(allow_name(subject), entry, (comment,), subject, told=_told(record))
            allow.append(item)
    tables: dict[TableKey, list[Item]] = {}
    for column in sorted({*columns, *paths}, key=str):
        tables.setdefault(column.table, []).extend(
            Item(item.key, item.value, item.comments, column, told=item.told)
            for item in _column(column, columns.get(column), paths.get(column, []))
        )
    anonymize: list[Item] = []
    for table, items in sorted(tables.items(), key=lambda entry: str(entry[0])):
        if all(item.note for item in items):
            anonymize.extend(items)
        else:
            anonymize.append(Item(table_name(table), Section(tuple(items)), (), table))
    return tuple(anonymize), tuple(allow)


# Writing the owned settings into a spec file


class _UnspliceableError(Exception):
    """A file whose layout the splice can't follow, so it is written out again whole."""


_ORDERS: dict[tuple[str, ...], tuple[str, ...]] = {
    (): (EXTENDS, *Spec.model_fields),
    ("exclude",): tuple(Exclude.model_fields),
    ("subset",): tuple(Subset.model_fields),
    ("subset", "follow"): tuple(Follow.model_fields),
    ("verify",): tuple(Verify.model_fields),
    ("verify", "pii_scan"): tuple(PiiScan.model_fields),
}
_RENDERED = re.compile(r"#.* \(decision \d+(?:, unreviewed|, by policy/[a-z0-9_-]+)?\)")
# A plain key runs to its colon without backtracking; the spaces before the colon stay in
# the group, and reading the key as YAML drops them.
_KEY = re.compile(
    r"""("[^"]*+"|'[^']*+'|[^\s#"'\[\]{},&*!|>%@`?-][^:#]*+)[ \t]*+:(?:[ \t]++(.*+))?$"""
)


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


def _items(lines: list[str], indent: int) -> tuple[list[_Entry], list[str]]:
    """A block sequence's lines at ``indent``: its entries, and the lines after them."""
    entries: list[_Entry] = []
    pending: list[str] = []
    for line in lines:
        stripped = line.strip()
        depth = _depth(line)
        if not stripped or (stripped.startswith("#") and (depth <= indent or not entries)):
            pending.append(line)
            continue
        if depth == indent and (stripped == "-" or stripped.startswith(("- ", "-\t"))):
            entries.append(_Entry("", pending, [line]))
            pending = []
            continue
        if not entries or depth <= indent:
            raise _UnspliceableError
        entries[-1].lines.extend([*pending, line])
        pending = []
    return entries, pending


def _value(entry: _Entry, indent: int, *, sequence: bool) -> JsonValue:
    """The value an entry's lines hold: a mapping entry's value, or a sequence's item."""
    text = "\n".join(
        line[indent:] if _depth(line) >= indent else line.lstrip() for line in entry.lines
    )
    try:
        found = _json(yaml.safe_load(text))
    except (yaml.YAMLError, TypeError):
        found = None  # such as an alias of an anchor outside the entry
    if sequence and isinstance(found, list) and len(found) == 1:
        return found[0]
    if not sequence and isinstance(found, dict) and len(found) == 1:
        return next(iter(found.values()))
    raise _UnspliceableError


_CITED = re.compile(r" \(decision \d+(?:, unreviewed)?\)$")


def public_reasons(text: str) -> dict[str, str]:
    """The reason each ``verify.pii_scan.allow`` entry's comment gives for public data, by name.

    An entry is public data when a comment line above it starts ``public
    data:``. Its reason is the rest of the line, without the decision a
    rendering cites. A file whose layout the splice can't follow has none.
    """
    lines = text.splitlines()
    indent = 0
    try:
        for key in ("verify", "pii_scan", "allow"):
            _, entries, _ = _entries(lines, indent)
            entry = next((found for found in entries if found.key == key), None)
            lines = [] if entry is None else entry.lines[1:]
            content = [line for line in lines if _content((line,))]
            if not content:
                return {}
            indent = _depth(content[0])
        _, entries, _ = _entries(lines, indent)
    except _UnspliceableError:
        return {}
    reasons: dict[str, str] = {}
    for entry in entries:
        for line in entry.lead:
            comment = line.strip().removeprefix("#").strip()
            reason = _CITED.sub("", comment.removeprefix(PUBLIC_DATA)).strip()
            if comment.startswith(PUBLIC_DATA) and reason:
                reasons[entry.key] = reason
    return reasons


def _is_note(stripped: str) -> bool:
    """Whether a comment line is a note an earlier rendering wrote on a column's real values."""
    return (
        stripped.startswith("# ")
        and any(f" {what}: " in stripped for what in (*_KEPT.values(), "keeps real values"))
        and bool(_RENDERED.fullmatch(stripped))
    )


def _generated(line: str) -> bool:
    """Whether a line is an earlier rendering's comment on an entry, which a new one replaces."""
    stripped = line.strip()
    return bool(_RENDERED.fullmatch(stripped)) and not _is_note(stripped)


def _comment_lines(item: Item, indent: int) -> list[str]:
    return [f"{' ' * indent}# {_printable(comment)}" for comment in item.comments]


@dataclass(frozen=True, slots=True)
class _Splice:
    """Writes rendered settings into a file's lines, keeping every line it doesn't change."""

    identity: Callable[[tuple[str, ...], str], object]
    """What an entry under a setting is about, so a written and a rendered entry can match."""

    def mapping(
        self, lines: list[str], indent: int, edits: Sequence[Edit], where: tuple[str, ...]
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
                    entries.insert(at, _Entry(key, [], emit(_shown(wrapped), indent)))
            elif rest:
                if not self.descend(found, indent, (path, item), (*where, key)):
                    entries.remove(found)
            elif item is None:
                entries.remove(found)
            else:
                self.merge(found, indent, item, where, sequence=False)
        return [*head, *(line for entry in entries for line in (*entry.lead, *entry.lines)), *tail]

    def descend(self, entry: _Entry, indent: int, edit: Edit, where: tuple[str, ...]) -> bool:
        """Make ``edit`` inside ``entry``'s mapping; return whether anything is left in it."""
        first, body = entry.lines[0], entry.lines[1:]
        if _inline(first, indent):
            raise _UnspliceableError
        inner = next((_depth(line) for line in body if _content([line])), indent + 2)
        body = self.mapping(body, inner, [edit], where)
        entry.lines = [first, *body]
        return _content(body)

    def merge(
        self, entry: _Entry, indent: int, item: Item, where: tuple[str, ...], *, sequence: bool
    ) -> None:
        """Write ``item`` over ``entry``, a written entry about the same thing.

        A value that didn't change keeps its lines, and a mapping or list
        keeps the lines of each entry that didn't. The item's comment goes
        above it where its value changed, or where a person or agent gave the
        reasoning, unless the file already has it.
        """
        old = _value(entry, indent, sequence=sequence)
        new = _data(item.value)
        changed = old != new or (not sequence and entry.key != item.key)
        bare = replace(item, comments=())
        section = item.value
        first = entry.lines[0]
        if (
            not changed
            or entry.key != item.key
            or not isinstance(section, Section)
            or _inline(first, indent)
            or not isinstance(old, list if section.sequence else dict)
        ):
            if changed:
                entry.lines = emit(_shown(bare), indent)
        else:
            body = entry.lines[1:]
            inner = next((_depth(line) for line in body if _content([line])), indent + 2)
            merged = self.section(body, inner, section, (*where, str(item.key)))
            entry.lines = [first, *merged] if _content(merged) else emit(_shown(bare), indent)
        comments = _comment_lines(item, indent)
        if comments and (changed or item.told):
            present = {line.strip() for line in entry.lead}
            if not all(line.strip() in present for line in comments):
                lead = [line for line in entry.lead if not _generated(line)]
                entry.lead = [*lead, *comments]

    @staticmethod
    def _name(entry: _Entry, indent: int, *, sequence: bool) -> str:
        """A written entry's name: a mapping entry's key, or a list item's value."""
        return str(_value(entry, indent, sequence=True)) if sequence else entry.key

    def section(
        self, lines: list[str], indent: int, section: Section, where: tuple[str, ...]
    ) -> list[str]:
        """``lines``, the body of a written mapping or list, merged with a rendered one."""
        if section.sequence:
            head: list[str] = []
            entries, tail = _items(lines, indent)
        else:
            head, entries, tail = _entries(lines, indent)
        notes = {
            line.strip() for note in section.items if note.note for line in _comment_lines(note, 0)
        }
        present = {line.strip() for line in lines}
        rendered = [entry for entry in section.items if not entry.note]
        names = [_named(other) for other in rendered]
        identities = [self.identity(where, name) for name in names]
        used: set[int] = set()
        kept: list[_Entry] = []
        carried: list[str] = []
        for entry in entries:
            entry.lead = [*carried, *entry.lead]
            carried = []
            written = self._name(entry, indent, sequence=section.sequence)
            at = _match(identities, used, self.identity(where, written))
            if at is None:
                # A written entry the survey no longer renders goes, but the comments a person
                # wrote above it and inside it stay, for the entry after it.
                inside = [
                    f"{' ' * indent}{line.strip()}"
                    for line in entry.lines[1:]
                    if line.strip().startswith("#") and not _is_note(line.strip())
                ]
                carried = [line for line in (*entry.lead, *inside) if not _generated(line)]
                continue
            used.add(at)
            self.merge(entry, indent, rendered[at], where, sequence=section.sequence)
            kept.append(entry)
        added: list[str] = []
        position = 0
        for other in section.items:
            if other.note:
                comments = _comment_lines(other, indent)
                if other.told and not all(line.strip() in present for line in comments):
                    added.extend(comments)
                continue
            if position not in used:
                added.extend(emit(_shown(other), indent))
            position += 1
        body = [line for entry in kept for line in (*entry.lead, *entry.lines)]
        # A note an earlier rendering wrote at this level goes when the survey no longer has it.
        return [
            line
            for line in (*head, *body, *added, *carried, *tail)
            if _depth(line) != indent or not _is_note(line.strip()) or line.strip() in notes
        ]


def _match(identities: Sequence[object], taken: set[int], identity: object) -> int | None:
    """The first of ``identities`` not yet taken that is ``identity``, if one is.

    Two written spellings of one path both match it, in the file's order, so
    the first spelling is the one a decided path keeps.
    """
    return next(
        (
            index
            for index, found in enumerate(identities)
            if index not in taken and found == identity
        ),
        None,
    )


def _named(item: Item) -> str:
    """A rendered entry's name: a mapping entry's key, or a list item's value."""
    return str(_data(item.value)) if item.key is None else item.key


def _inline(line: str, indent: int) -> bool:
    """Whether a key's line holds its value too, as in ``key: {a: 1}``, rather than a block."""
    found = _KEY.match(line, indent)
    return found is not None and bool(found.group(2)) and not found.group(2).startswith("#")
