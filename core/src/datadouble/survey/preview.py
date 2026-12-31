# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Row previews: a table's sampled rows with its rules applied, for a person deciding them.

Deciding a table's rules is easier with whole rows in view than one column
at a time. A preview samples rows from the source inside the boundary, as
inquiries do, applies the rules the caller chose, and sends the result. It
has two independent switches:

- **Values** (:class:`Values`): ``synthetic``, the default, replaces every
  value that would be real with a stand-in of the same shape; ``real`` sends
  the result as it is, and only a session started with
  ``--allow-real-preview`` serves it, to its owner.
- **Rules** (:class:`~datadouble.survey.model.PreviewRules`): ``none``,
  ``spec`` (the accepted decisions) or ``proposals`` (the accepted decisions
  with each open proposal accepted on top).

Rules run as the ``try_rule`` inquiry runs them, through
:func:`~datadouble.survey.inquiries.replaced`, so a preview shows what a
build makes. A stand-in is made from the value's class, as the survey's
profiling classes values: a locale pack's fake for an email, phone number,
card, national identifier, IP address or URL, or a fake the column's name
suggests for short text; a valid date or time for a date; and otherwise the
same characters with every letter and digit replaced. Stand-ins are keyed by
the sample, so a value keeps its stand-in as a person pages through the
sample and switches the rules.

A sample stays in the session's memory, inside the boundary, while a person
pages through it five rows at a time; the session keeps the last few.
"""

import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import string
import threading
import uuid
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import JsonValue

from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import Column, ColumnKind, Table
from datadouble.engine import EngineError, SampleMethod, SampleRow
from datadouble.names import ColumnName
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    FixedRule,
    FormatPreservingRule,
    HashRule,
    Locale,
    NullRule,
    PathRule,
    PathsRule,
    ShortenRule,
)
from datadouble.survey.inquiries import (
    InquiryError,
    Inside,
    TriedValueRule,
    find_table,
    replaced,
    rule_error,
    unique_replacements,
)
from datadouble.survey.keys import ColumnKey, PathKey, SubjectKey, TableKey
from datadouble.survey.model import (
    Channel,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    PreviewRules,
)
from datadouble.survey.profiling import (
    FAKERS,
    Scalar,
    ValueClass,
    describe_rule,
    hints,
    json_key,
)
from datadouble.survey.profiling import value_class as class_of
from datadouble.survey.session import (
    NoSourceError,
    NotFoundError,
    Refine,
    SourceUnreachableError,
)
from datadouble.survey.state import RefusedError, State

PAGE = 5
"""Rows a preview sends at a time."""
SAMPLE = 50
"""Rows a preview samples, which a person pages through."""
CAP = 4 * 1024 * 1024
"""Bytes of rows one preview response holds at most; values themselves are never cut."""
KEPT = 16
"""Samples the session keeps in memory, the most recently used."""


class Values(StrEnum):
    """Whether a preview sends stand-ins for real values, or real values."""

    SYNTHETIC = "synthetic"
    REAL = "real"


@dataclass(frozen=True, slots=True)
class Asked:
    """What a preview request asks for."""

    table: TableKey
    values: Values = Values.SYNTHETIC
    rules: PreviewRules = PreviewRules.SPEC
    sample: str | None = None
    """A sample an earlier preview took, to page through; None takes a new one."""
    offset: int = 0
    """The first row of the sample to send, from 0."""


def asked(subject: SubjectKey, query: Mapping[str, str]) -> Asked:
    """A preview request from its table and query parameters; refuse one that makes no sense."""
    if not isinstance(subject, TableKey):
        message = f"only a table has rows to preview, not {subject}"
        raise RefusedError(message)
    values = _choice(Values, "values", query.get("values", Values.SYNTHETIC))
    rules = _choice(PreviewRules, "rules", query.get("rules", PreviewRules.SPEC))
    offset = query.get("offset", "0")
    if not offset.isdigit():
        message = f"offset is a whole number, not {offset!r}"
        raise RefusedError(message)
    return Asked(subject, values, rules, query.get("sample"), int(offset))


def _choice[E: StrEnum](kind: type[E], name: str, text: str) -> E:
    try:
        return kind(text)
    except ValueError:
        choices = ", ".join(str(each) for each in kind)
        message = f"{name} is one of {choices}, not {text!r}"
        raise RefusedError(message) from None


@dataclass(frozen=True, slots=True)
class Shown:
    """A preview's answer, and how many rows of values it holds."""

    body: dict[str, JsonValue]
    rows: int


# Stand-ins


_CLASS_FAKES: Mapping[ValueClass, FakerKind] = {
    ValueClass.EMAIL: FakerKind.EMAIL,
    ValueClass.PHONE: FakerKind.PHONE_NUMBER,
    ValueClass.PAYMENT_CARD: FakerKind.CREDIT_CARD,
    ValueClass.US_SSN: FakerKind.NATIONAL_ID,
    ValueClass.IPV4: FakerKind.IPV4,
    ValueClass.IP_ADDRESS: FakerKind.IPV4,
    ValueClass.URL: FakerKind.URL,
}
"""The locale packs' fakes that stand in for values of each class."""

_NUMBERS = frozenset({ColumnKind.INTEGER, ColumnKind.DECIMAL, ColumnKind.FLOAT})
_TIMES = frozenset({ColumnKind.DATE, ColumnKind.TIMESTAMP, ColumnKind.TIME})
_DATED = re.compile(r"(\d{4})-\d{2}-\d{2}|\d{2}:\d{2}(:\d{2})?|\d")
_FIRST_DAY = 711858
"""1950-01-01, as an ordinal: stand-in dates fall between it and the end of 2030."""
_DAYS = 29585
_HOURS, _MINUTES = 24, 60
_ROUNDS = 8
"""Draws a stand-in gets at not being its value; a value with no letter or digit always is."""
_BOOLEANS = {"true": "false", "t": "f", "yes": "no", "y": "n", "1": "0", "on": "off"}
_PARTNERS = {**_BOOLEANS, **{no: yes for yes, no in _BOOLEANS.items()}}


_WORD = 1 << 64
_BYTE = 256


class _Draws:
    """Numbers drawn from a keyed digest, so the same value always draws the same ones."""

    def __init__(self, seed: bytes) -> None:
        self._seed = seed
        self._blocks = 0
        self._block = b""

    def _take(self, size: int) -> int:
        if len(self._block) < size:
            counter = self._blocks.to_bytes(8, "big")
            self._block = hashlib.sha256(self._seed + counter).digest()
            self._blocks += 1
        drawn, self._block = self._block[:size], self._block[size:]
        return int.from_bytes(drawn, "big")

    def number(self, below: int) -> int:
        """A number from 0 up to ``below``, which is at most 2**64."""
        return self._take(8) % below

    def choice[T](self, items: Sequence[T]) -> T:
        """One of ``items``, of which there are at most 256."""
        return items[self._take(1) * len(items) // _BYTE]


class StandIns:
    """Made-up values in the shape of real ones, keyed so a value always gets the same one."""

    def __init__(self, key: bytes, locales: Sequence[Locale]) -> None:
        """Stand-ins under ``key``, with fakes from the packs for ``locales``."""
        self._key = key
        self._fakes = Anonymizer(key, locales)
        self._round = 0
        """Which draw this is: a stand-in that came out as the value itself is drawn again."""

    def _random(self, purpose: str, value: str) -> "_Draws":
        message = f"{purpose}\x1f{self._round}\x1f{value}".encode()
        return _Draws(hmac.new(self._key, message, hashlib.sha256).digest())

    def value(self, column: Column, value: str) -> str:
        """A stand-in for one of ``column``'s values, in its shape, and never the value itself.

        A boolean is the exception: with two values to choose from, a stand-in
        that always differed would give the value away.
        """
        if column.kind is ColumnKind.BOOLEAN:
            return self.boolean(value)
        made = value
        for self._round in range(_ROUNDS):
            made = self._made(column, value)
            if made != value:
                break
        self._round = 0
        return made

    def _made(self, column: Column, value: str) -> str:
        if column.kind in _NUMBERS:
            return self.digits(value)
        if column.kind in _TIMES:
            return self.dated(value)
        if column.kind is ColumnKind.UUID:
            return self.uuid(value)
        document = _document(value)
        if document is not None:
            return json.dumps(self._json(document), ensure_ascii=False)
        suggested = [FAKERS[h] for h in hints(column.name, column.kind) if h in FAKERS]
        return self.text(value, suggested[0] if suggested else None)

    def text(self, value: str, suggested: FakerKind | None = None) -> str:
        """A stand-in for text: a fake for its class, or ``suggested`` for short text."""
        found = class_of(value)
        fake = _CLASS_FAKES.get(found) or (suggested if found is ValueClass.SHORT_TEXT else None)
        if fake is not None:
            try:
                return self._fakes.fake(fake, value)
            except AnonymizeError:
                pass
        if found is ValueClass.DATE:
            return self.dated(value)
        if found is ValueClass.NUMBER:
            return self.digits(value)
        return self.reshaped(value)

    def reshaped(self, value: str) -> str:
        """``value`` with each letter, in any script, an ASCII letter and each digit a digit."""
        rng = self._random("reshaped", value)
        out: list[str] = []
        for char in value:
            if char.isdigit():
                out.append(rng.choice(string.digits))
            elif char.isalpha():
                letter = rng.choice(string.ascii_lowercase)
                out.append(letter.upper() if char.isupper() else letter)
            else:
                out.append(char)
        return "".join(out)

    def digits(self, value: str) -> str:
        """``value`` with each digit replaced; a run starts with zero just when it did."""
        rng = self._random("digits", value)
        out: list[str] = []
        for at, char in enumerate(value):
            if char.isascii() and char.isdigit():
                if at == 0 or not value[at - 1].isdigit():
                    out.append("0" if char == "0" else rng.choice(string.digits[1:]))
                else:
                    out.append(rng.choice(string.digits))
            elif char.isdigit():
                out.append(rng.choice(string.digits))
            else:
                out.append(char)
        return "".join(out)

    def dated(self, value: str) -> str:
        """``value`` with valid dates and times for its own, and its other digits replaced."""
        rng = self._random("dated", value)

        def made(found: re.Match[str]) -> str:
            text = found.group(0)
            if found.group(1) is not None:
                return dt.date.fromordinal(_FIRST_DAY + rng.number(_DAYS)).isoformat()
            if ":" in text:
                parts = [rng.number(_HOURS), rng.number(_MINUTES), rng.number(_MINUTES)]
                return ":".join(f"{part:02d}" for part in parts[: text.count(":") + 1])
            return rng.choice(string.digits)

        return _DATED.sub(made, value)

    def boolean(self, value: str) -> str:
        """``value`` or its opposite, chosen at random, as the column spells them."""
        partner = _PARTNERS.get(value.strip().lower())
        if partner is None:
            return self.reshaped(value)
        chosen = self._random("boolean", value).choice([value.strip().lower(), partner])
        return chosen.upper() if value.isupper() else chosen

    def uuid(self, value: str) -> str:
        """A random UUID, spelled as ``value`` is."""
        try:
            uuid.UUID(value)
        except ValueError:
            return self.reshaped(value)
        draws = self._random("uuid", value)
        made = uuid.UUID(int=draws.number(_WORD) << 64 | draws.number(_WORD), version=4)
        text = str(made) if "-" in value else made.hex
        return text.upper() if value.isupper() else text

    def _json(self, value: JsonValue) -> JsonValue:
        """A stand-in for a JSON document: every leaf, and every key that looks like data."""
        if isinstance(value, dict):
            made: dict[str, JsonValue] = {}
            for key, item in value.items():
                name = key if json_key(key) == key else self.text(key)
                while name in made:
                    name += "_"
                made[name] = self._json(item)
            return made
        if isinstance(value, list):
            return [self._json(item) for item in value]
        return self._leaf(value)

    def _leaf(self, value: Scalar) -> JsonValue:
        match value:
            case bool():
                return self._random("boolean", str(value)).choice([True, False])
            case int():
                return int(self.digits(str(value)))
            case float():
                return float(self.digits(repr(value)))
            case str():
                return self.text(value)
            case _:
                return None


def _document(value: str) -> JsonValue:
    """``value`` parsed, when it is a JSON object or array; None otherwise."""
    if not value.lstrip().startswith(("{", "[")):
        return None
    try:
        found: JsonValue = json.loads(value)
    except ValueError:
        return None
    return found if isinstance(found, dict | list) else None


# Rules


@dataclass(frozen=True, slots=True)
class Handling:
    """What a column's rules do to it, for one rule mode."""

    method: str | None = None
    """The handling's method, ``paths`` for rules on JSON paths, or None for no rule."""
    rule: TriedValueRule | ExpressionRule | None = None
    """The rule that runs on each value; None keeps the value as it is."""

    def described(self) -> str:
        """The handling in words, as a column's header shows it."""
        match self.rule:
            case None:
                return "no rule" if self.method is None else self.method.replace("_", " ")
            case ExpressionRule():
                return "expression"
            case _:
                return describe_rule(self.rule)

    def json(self) -> dict[str, JsonValue]:
        """The handling as a preview's column shows it."""
        return {"method": self.method, "rule": self.described()}


_WHOLE = (FakerRule, HashRule, NullRule)
"""Rules that replace a whole value with one made from it: a synthetic preview runs
them on the real value, as a build does, since nothing of it is left."""

_MADE = (*_WHOLE, FixedRule, FormatPreservingRule)
"""Rules whose output holds nothing of what they read. Others leave some of a stand-in in
place (``scrub``, ``paths``, ``shorten``), or all of it (no rule), so their cells are marked."""


def _handling(choices: Mapping[SubjectKey, HandlingChoice], column: ColumnKey) -> Handling:
    """A column's handling from the handling choices on it and on its JSON paths.

    A rule on the whole column wins over rules on its paths, which a spec
    can't hold together.
    """
    whole = choices.get(column)
    if whole is not None and whole.rule is not None:
        return Handling(str(whole.method), whole.rule)
    paths: dict[str, PathRule] = {
        subject.path: choice.rule
        for subject, choice in sorted(choices.items(), key=lambda each: str(each[0]))
        if isinstance(subject, PathKey)
        and subject.column == column
        and choice.rule is not None
        and not isinstance(choice.rule, ExpressionRule | ShortenRule)
    }
    if paths:
        return Handling("paths", PathsRule(paths=paths))
    return Handling(None if whole is None else str(whole.method))


def _in_table(subject: SubjectKey, table: TableKey) -> bool:
    return (isinstance(subject, ColumnKey) and subject.table == table) or (
        isinstance(subject, PathKey) and subject.column.table == table
    )


@dataclass(frozen=True, slots=True)
class _Rules:
    """Each column's handling as the spec stands and with proposals on top, and the table's."""

    spec: dict[ColumnName, Handling]
    proposals: dict[ColumnName, Handling]
    disposition: Disposition | None
    proposed_disposition: Disposition | None

    @staticmethod
    def of(
        state: State, table: TableKey, columns: Sequence[Column], *, sensitive: bool
    ) -> "_Rules":
        accepted = {
            record.subject: record.choice
            for record in state.accepted(Channel.HANDLING)
            if _in_table(record.subject, table) and isinstance(record.choice, HandlingChoice)
        }
        proposed = dict(accepted)
        disposition = state.decision(table, Channel.DISPOSITION)
        covering = state.covering(table, case_sensitive=sensitive)
        spec_disposition: Disposition | None = None
        if disposition is not None and isinstance(disposition.choice, DispositionChoice):
            spec_disposition = disposition.choice.disposition
        elif covering is not None:
            spec_disposition = covering.disposition
        proposed_disposition = spec_disposition
        for record in sorted(state.proposed(), key=lambda each: each.id):
            subject = state.resolve(record.subject)
            if isinstance(record.choice, HandlingChoice) and _in_table(subject, table):
                proposed[subject] = record.choice
            if isinstance(record.choice, DispositionChoice) and subject == table:
                proposed_disposition = record.choice.disposition
        return _Rules(
            spec={c.name: _handling(accepted, ColumnKey(table, c.name)) for c in columns},
            proposals={c.name: _handling(proposed, ColumnKey(table, c.name)) for c in columns},
            disposition=spec_disposition,
            proposed_disposition=proposed_disposition,
        )

    def shown(self, mode: PreviewRules, column: ColumnName) -> Handling:
        match mode:
            case PreviewRules.NONE:
                return Handling()
            case PreviewRules.SPEC:
                return self.spec[column]
            case _:
                return self.proposals[column]

    def changed(self, column: ColumnName) -> bool:
        """Whether an open proposal changes the column's handling."""
        return self.proposals[column] != self.spec[column]


# Samples and cells


@dataclass(frozen=True, slots=True)
class _Sample:
    """Rows sampled from a table, kept in memory inside the boundary while a person pages."""

    id: str
    table: TableKey
    columns: tuple[Column, ...]
    rows: tuple[SampleRow, ...]
    method: SampleMethod
    locales: tuple[Locale, ...]
    key: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    """The key rules run with, fresh for each sample, so nothing matches a build's output."""

    def stand_ins(self) -> StandIns:
        """The sample's stand-ins, under a key of their own."""
        key = hmac.new(self.key, b"stand-ins", hashlib.sha256).digest()
        return StandIns(key, self.locales)


type _Cell = dict[str, JsonValue]


@dataclass
class _Cells:
    """Each cell of one column, for the rows being sent, under one handling."""

    sample: _Sample
    column: Column
    values: Values
    stand_ins: StandIns
    anonymizer: Anonymizer

    def _input(self, value: str, rule: object) -> str:
        """What a rule reads: the real value, or in a synthetic preview its stand-in.

        A rule that replaces a value whole reads the real value, as a build
        does; one that leaves some of it, and no rule at all, reads the stand-in.
        """
        if self.values is Values.REAL or isinstance(rule, _WHOLE):
            return value
        return self.stand_ins.value(self.column, value)

    def of(self, handling: Handling, at: Sequence[int]) -> list[_Cell]:
        """The cells of rows ``at`` under ``handling``."""
        rule = handling.rule
        kind = self.column.kind
        index = self.sample.columns.index(self.column)
        if isinstance(rule, ExpressionRule):
            return [{"value": None, "withheld": "expression"} for _ in at]
        unique: dict[str, str] | None = None
        if isinstance(rule, FakerRule) and rule.unique:
            # A build makes a unique rule's fakes for every value at once: here, the whole sample.
            inputs = [(row[index],) for row in self.sample.rows if row[index] is not None]
            made = unique_replacements(self.anonymizer, rule, kind, inputs)
            if not isinstance(made, dict):
                return [{"value": None, "error": str(made)} for _ in at]
            unique = made
        cells: list[_Cell] = []
        for row in at:
            original = self.sample.rows[row][index]
            if original is None:
                cells.append({"value": None})
                continue
            given = self._input(original, rule)
            value: str | None
            try:
                if rule is None:
                    value = given
                elif unique is not None:
                    value = unique[given]
                else:
                    value = replaced(self.anonymizer, rule, None, kind, given)
            except AnonymizeError as error:
                cells.append({"value": None, "error": str(rule_error(error))})
                continue
            cell: _Cell = {"value": value}
            if (
                self.values is Values.SYNTHETIC
                and value is not None
                and not isinstance(rule, _MADE)
            ):
                cell["stand_in"] = True
            cells.append(cell)
        return cells


class Previews:
    """A session's row previews, and the samples people are paging through."""

    def __init__(self, refine: Refine) -> None:
        """Previews of ``refine``'s source, through its inquirer."""
        self.refine = refine
        self._samples: OrderedDict[str, _Sample] = OrderedDict()
        self._lock = threading.Lock()

    def show(self, request: Asked, *, real_preview: bool) -> Shown:
        """The rows ``request`` asks for, with its rules applied, and how many rows were sent.

        ``real_preview`` says whether the caller may ask for real values, for
        the web view to show its switch.
        """
        sample = self._sample(request)
        with self.refine.reading() as state:
            table = state.resolve(request.table)
            rules = _Rules.of(
                state,
                table if isinstance(table, TableKey) else request.table,
                sample.columns,
                sensitive=self.refine.case_sensitive,
            )
        anonymizer = Anonymizer(sample.key, sample.locales)
        stand_ins = sample.stand_ins()
        cells = {
            column.name: _Cells(sample, column, request.values, stand_ins, anonymizer)
            for column in sample.columns
        }
        mode = request.rules
        at = range(request.offset, min(request.offset + PAGE, len(sample.rows)))
        columns: dict[ColumnName, list[_Cell]] = {}
        for column in sample.columns:
            shown = cells[column.name].of(rules.shown(mode, column.name), at)
            if mode is PreviewRules.PROPOSALS and rules.changed(column.name):
                before = cells[column.name].of(rules.spec[column.name], at)
                for cell, was in zip(shown, before, strict=True):
                    cell["before"] = was
            columns[column.name] = shown
        rows, sent, size = list[JsonValue](), 0, 0
        for place, row in enumerate(at):
            found: dict[str, JsonValue] = {
                "row": row + 1,
                "cells": [columns[column.name][place] for column in sample.columns],
            }
            length = len(json.dumps(found, ensure_ascii=False).encode())
            if size + length > CAP:
                if rows:
                    break
                found = {"row": row + 1, "omitted": True}
            else:
                sent += 1
            size += length
            rows.append(found)
        following = request.offset + len(rows)
        body: dict[str, JsonValue] = {
            "table": str(sample.table),
            "values": str(request.values),
            "rules": str(mode),
            "real_preview": real_preview,
            "sample": sample.id,
            "method": str(sample.method),
            "sampled": len(sample.rows),
            "offset": request.offset,
            "next": following if following < len(sample.rows) else None,
            "disposition": _disposition(rules, mode),
            "columns": [
                {
                    "name": column.name,
                    "kind": str(column.kind),
                    "type": column.type,
                    **rules.shown(mode, column.name).json(),
                    "proposed": rules.changed(column.name),
                    "generated": column.generated_from is not None,
                }
                for column in sample.columns
            ],
            "rows": rows,
        }
        return Shown(body, sent)

    def _sample(self, request: Asked) -> _Sample:
        """The sample ``request`` pages through, or a new one."""
        with self._lock:
            if request.sample is not None:
                found = self._samples.get(request.sample)
                if found is None or found.table != request.table:
                    message = (
                        f"{request.sample} is not a sample of {request.table} this session"
                        " still holds; take a new one by asking without sample"
                    )
                    raise NotFoundError(message)
                self._samples.move_to_end(found.id)
                return found
        taken = self.take(request.table)
        with self._lock:
            self._samples[taken.id] = taken
            while len(self._samples) > KEPT:
                self._samples.popitem(last=False)
        return taken

    def take(self, table: TableKey) -> _Sample:
        """A new sample of a table's rows, which nothing keeps."""
        inquirer = self.refine.inquirer
        if inquirer is None:
            message = (
                "this session has no source to preview; start it with one of the pipeline's"
                " specs to preview rows"
            )
            raise NoSourceError(message)
        try:
            with inquirer.inside(table) as inside:
                found = _table(inside, table)
                names = tuple(column.name for column in found.columns)
                try:
                    taken = inside.profile.sample(
                        found.name, names, SAMPLE, inside.estimate(found.name)
                    )
                except EngineError:
                    # An engine's own message can quote a value from a row.
                    message = f"sampling {found.name} failed or ran past the time limit"
                    raise InquiryError(message) from None
                return _Sample(
                    secrets.token_urlsafe(12),
                    table,
                    found.columns,
                    tuple(taken.rows),
                    taken.method,
                    tuple(inside.locales),
                )
        except InquiryError as error:
            raise RefusedError(str(error)) from None
        except EngineError:
            # Sampling is caught above, so this is connecting or reading the catalog. The
            # engine's message can name the host.
            message = f"the source that holds {table} can't be reached"
            raise SourceUnreachableError(message) from None


def _table(inside: Inside, key: TableKey) -> Table:
    found = find_table(inside.catalog, key)
    if found is None:
        message = f"{key} is not a table of the source"
        raise InquiryError(message)
    return found


def _disposition(rules: _Rules, mode: PreviewRules) -> JsonValue:
    match mode:
        case PreviewRules.NONE:
            return None
        case PreviewRules.SPEC:
            found = rules.disposition
        case _:
            found = rules.proposed_disposition
    return None if found is None else str(found)
