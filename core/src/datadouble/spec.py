# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The spec: what to extract, how to anonymize it, and where images go.

Specs are written in YAML or JSON and parsed once, at the boundary, into the
frozen models below. :func:`spec_schema` publishes the same models as a JSON
Schema, so the two formats cannot disagree.
"""

import datetime as dt
import hashlib
import json
import os
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

import yaml
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from datadouble.jsonpath import parse_path
from datadouble.names import (
    DEFAULT_GROUP,
    EngineName,
    FileDigest,
    GroupName,
    SourceName,
    SpecName,
    check_name,
)


class SpecError(Exception):
    """A spec that cannot be read or does not validate."""

    def __init__(self, message: str, details: tuple[tuple[str, str], ...] = ()) -> None:
        """Keep the per-field problems alongside the summary."""
        super().__init__(message)
        self.details = details


class _Model(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", use_attribute_docstrings=True
    )


class StrictLevel(StrEnum):
    """How strict mode treats tables, columns and requirements that differ from the catalog lock.

    - ``off``: warn about new tables, new columns, changed columns and new
      requirements.
    - ``tables``: fail on new tables and new requirements, and warn about new
      and changed columns.
    - ``columns``: fail on new tables, new columns, changed columns and new
      requirements. This is the default.

    Requirements are the extensions, plugins and modules a source uses.
    """

    OFF = "off"
    TABLES = "tables"
    COLUMNS = "columns"


class ObjectLevel(StrEnum):
    """How strict mode treats one kind of object that differs from the catalog lock.

    - ``off``: compare nothing, unless a difference breaks something.
    - ``warn``: name each new, changed or removed object. This is the default.
    - ``fail``: fail the plan on any difference.
    """

    OFF = "off"
    WARN = "warn"
    FAIL = "fail"


class StrictKind(StrEnum):
    """The kinds of thing strict mode has a setting for."""

    DATA = "data"
    FUNCTIONS = "functions"
    VIEWS = "views"
    TRIGGERS = "triggers"
    TYPES = "types"
    SEQUENCES = "sequences"
    EVENTS = "events"


_STRICT_ORDER: dict[StrictLevel | ObjectLevel, int] = {
    StrictLevel.OFF: 0,
    StrictLevel.TABLES: 1,
    StrictLevel.COLUMNS: 2,
    ObjectLevel.OFF: 0,
    ObjectLevel.WARN: 1,
    ObjectLevel.FAIL: 2,
}


def _yaml_off(value: object) -> object:
    # YAML 1.1 reads `off` as false.
    return "off" if value is False else value


class Strict(_Model):
    """Strict mode's level for each kind of catalog object.

    Strict mode compares the source's catalog with the catalog lock, and warns
    or fails on what differs. Each kind has its own level. Kinds left
    out take their defaults.

    Some differences fail the plan whatever the levels: a removed table or
    column, a table whose keys changed, a removed requirement or one at
    another version, and any difference that breaks something.
    """

    data: StrictLevel = StrictLevel.COLUMNS
    """Strict mode's level for tables, columns and requirements: ``off``,
    ``tables`` or ``columns``."""
    functions: ObjectLevel = ObjectLevel.WARN
    """Strict mode's level for functions, procedures and packages of routines:
    ``off``, ``warn`` or ``fail``."""
    views: ObjectLevel = ObjectLevel.WARN
    """Strict mode's level for views and materialized views: ``off``, ``warn``
    or ``fail``."""
    triggers: ObjectLevel = ObjectLevel.WARN
    """Strict mode's level for triggers: ``off``, ``warn`` or ``fail``."""
    types: ObjectLevel = ObjectLevel.WARN
    """Strict mode's level for user-defined types and domains: ``off``,
    ``warn`` or ``fail``."""
    sequences: ObjectLevel = ObjectLevel.WARN
    """Strict mode's level for sequences: ``off``, ``warn`` or ``fail``."""
    events: ObjectLevel = ObjectLevel.WARN
    """Strict mode's level for scheduled events, such as MySQL's: ``off``,
    ``warn`` or ``fail``."""

    @field_validator("*", mode="before")
    @classmethod
    def _off(cls, value: object) -> object:
        return _yaml_off(value)

    def level(self, kind: StrictKind) -> StrictLevel | ObjectLevel:
        """The level set for ``kind``."""
        level: StrictLevel | ObjectLevel = getattr(self, kind.value)
        return level

    def weaker(self, required: "Strict") -> tuple[StrictKind, ...]:
        """The kinds whose level here is less strict than ``required``'s."""
        return tuple(
            kind
            for kind in StrictKind
            if _STRICT_ORDER[self.level(kind)] < _STRICT_ORDER[required.level(kind)]
        )

    def failing(self) -> bool:
        """Whether any kind of object is set to ``fail``."""
        return any(self.level(kind) is ObjectLevel.FAIL for kind in StrictKind)

    @classmethod
    def lowest(cls) -> "Strict":
        """Every kind at ``off``: what a build without a catalog lock compared."""
        off = ObjectLevel.OFF
        return cls(
            data=StrictLevel.OFF,
            functions=off,
            views=off,
            triggers=off,
            types=off,
            sequences=off,
            events=off,
        )


class StrictOverrides(_Model):
    """Levels a request sets over the spec's ``strict``, for the kinds it names."""

    data: StrictLevel | None = None
    functions: ObjectLevel | None = None
    views: ObjectLevel | None = None
    triggers: ObjectLevel | None = None
    types: ObjectLevel | None = None
    sequences: ObjectLevel | None = None
    events: ObjectLevel | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _off(cls, value: object) -> object:
        return _yaml_off(value)

    def over(self, strict: Strict) -> Strict:
        """``strict`` with these levels in place of its own."""
        return strict.model_copy(update=self.model_dump(exclude_none=True))


def _strict_mapping(value: object) -> object:
    match value:
        case str() | False:
            message = (
                "`strict` is a mapping of levels per kind, such as `strict: {data: tables}`; "
                "kinds left out take their defaults"
            )
            raise ValueError(message)
        case _:
            return value


class Strategy(StrEnum):
    """How the planner computes the subset. The subsetting design explains both strategies.

    - ``auto``: nested queries when the selection graph has no cycle, the
      engine can run them, and no reference joins two sources. Keys
      otherwise. This is the default.
    - ``nested``: strategy A. One nested query per table, pushed down to the
      source.
    - ``keys``: strategy B. Collect keys, compute the closure of rows to copy,
      then fetch the rows by key.
    """

    AUTO = "auto"
    NESTED = "nested"
    KEYS = "keys"


class Unselected(StrEnum):
    """What happens to a kept table that no seed or followed reference selects.

    - ``fail``: fail the plan, naming each such table. This is the default.
    - ``none``: copy none of the table's rows, and warn.
    - ``all``: copy every row of the table.
    """

    FAIL = "fail"
    NONE = "none"
    ALL = "all"


class ImageFormat(StrEnum):
    """The golden image formats.

    - ``physical``: the engine's own on-disk form. It is the fastest to clone
      and start, but it is tied to the server version.
    - ``logical``: a portable export, which restores into other server
      versions.
    """

    PHYSICAL = "physical"
    LOGICAL = "logical"


class OnMissing(StrEnum):
    """What to do with a reference whose parent row is not followed.

    - ``null``: set the referencing columns to null.
    - ``stub``: insert a placeholder parent row.
    - ``drop``: leave the referencing row out.
    """

    NULL = "null"
    STUB = "stub"
    DROP = "drop"


class FakerKind(StrEnum):
    """The kinds of fake value the ``faker`` strategy generates."""

    FIRST_NAME = "first_name"
    LAST_NAME = "last_name"
    NAME = "name"
    EMAIL = "email"
    USER_NAME = "user_name"
    PHONE_NUMBER = "phone_number"
    STREET_ADDRESS = "street_address"
    CITY = "city"
    POSTCODE = "postcode"
    COMPANY = "company"
    IPV4 = "ipv4"
    URL = "url"
    TEXT = "text"
    DATE_OF_BIRTH = "date_of_birth"
    NATIONAL_ID = "national_id"
    IBAN = "iban"
    CREDIT_CARD = "credit_card"


class Locale(StrEnum):
    """The locale packs: what the PII scan and the fakers know about one country's data."""

    US = "us"
    """The United States."""
    GB = "gb"
    """The United Kingdom."""


# Secrets are referred to, never written into specs.


class EnvSecret(_Model):
    """A secret read from an environment variable, written ``{env: NAME}``."""

    env: str = Field(min_length=1)
    """The environment variable that holds the secret. Must not be empty."""


class FileSecret(_Model):
    """A secret read from a file, such as a mounted Kubernetes Secret, written ``{file: PATH}``."""

    file: Path
    """The path of the file that holds the secret."""


type SecretRef = Annotated[
    EnvSecret | FileSecret,
    Field(
        description=(
            "A reference to a secret, so that the spec never holds the secret itself. "
            "`{env: NAME}` reads it from an environment variable, and `{file: PATH}` "
            "reads it from a file."
        )
    ),
]


class Source(_Model):
    """One server to copy from.

    Datadouble checks the fields below. The engine adapter checks the settings
    inside ``connection`` and ``server``, since only it knows their fields. Its
    README lists them.
    """

    engine: EngineName
    """The engine adapter that reads this source, such as ``postgres``. Every
    source of a spec must use the same one."""
    connection: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    """Where the server is and what to read. The engine adapter checks these
    settings."""
    image: str | None = None
    """The vendor image that working databases and engine tools run in. By
    default, the engine adapter picks the official image for the newest
    source's version. Either every source gives the same image, or none does.
    Images are filed under the working server's compatibility line, so an image
    of a newer line than the source's makes images of that line."""
    server: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    """Settings for the engine's working servers, such as PostgreSQL's
    ``shared_preload_libraries``. The engine adapter checks them. Every source
    must give the same settings, because one working server holds every source."""


class Follow(_Model):
    """Which references to follow down, from parent rows to their child rows.

    Parents of copied rows are always copied. Children are copied only along
    the edges listed here.
    """

    down: tuple[str, ...] = ()
    """Child edges to follow, each written ``parent -> child``. Write
    ``parent -> child.column`` to name the referencing column."""


class EdgePolicy(_Model):
    """What to do with one reference, keyed ``child.column -> parent`` in ``subset.edges``.

    Give exactly one of ``follow: all`` or ``on_missing``.
    """

    follow: Literal["all"] | None = None
    """``all`` copies every row of the parent table, not only the referenced
    ones. Give this or ``on_missing``, not both."""
    on_missing: OnMissing | None = None
    """What to do when the referenced parent row is not followed: ``null``,
    ``stub`` or ``drop``. Give this or ``follow: all``, not both."""

    @field_validator("on_missing", mode="before")
    @classmethod
    def _yaml_null(cls, value: object) -> object:
        # `on_missing: null` in YAML is a null value, not the string "null".
        # Defaults are not validated, so None here was written explicitly.
        return OnMissing.NULL.value if value is None else value

    @model_validator(mode="after")
    def _exactly_one(self) -> "EdgePolicy":
        if (self.follow is None) == (self.on_missing is None):
            message = "give exactly one of `follow: all` or `on_missing`"
            raise ValueError(message)
        return self


class VirtualForeignKey(_Model):
    """A reference the schema does not declare.

    In ``subset.virtual_fks``, each is keyed ``child.column -> parent``.
    Subsetting follows it like a declared foreign key, for every row or only
    for the rows ``when`` selects.
    """

    when: str | None = None
    """A condition on the child row, in the source's own query language. The
    reference holds only for rows that match it, such as
    ``subject_type = 'Post'`` for a polymorphic reference. Without it, the
    reference holds for every row."""


class JailerSubset(_Model):
    """A subset designed in Jailer's GUI, which Datadouble reads again on every run.

    The Jailer compatibility page explains what Datadouble takes from it.
    """

    model: Path
    """The Jailer extraction model, a ``.jm`` file."""
    datamodel: Path
    """The Jailer data model folder that the model was designed against."""


class Subset(_Model):
    """Which rows to copy.

    You give starting conditions, called seeds, and say which references to
    follow. The planner derives every other table's rows from them. Instead,
    ``jailer`` can name a subset designed in Jailer.
    """

    as_of: AwareDatetime | None = None
    """The anchor time that conditions refer to as ``:as_of``, with a time
    zone. The plan resolves it once, so every query uses the same time.
    Defaults to the moment the generation started, to the second, which
    resuming keeps. For ``datadouble plan`` alone, the moment it runs. So by
    default a window such as the last ten days moves forward with each build.
    Set it only to copy the same window every time, as for a test or demo
    copy."""
    strategy: Strategy = Strategy.AUTO
    """How the planner computes the subset: ``auto``, ``nested`` or ``keys``.
    The ``--strategy`` option overrides it."""
    seeds: dict[str, str] = Field(default_factory=dict[str, str])
    """Starting conditions, in the source's own query language, by table. Keys
    are table names or globs, such as ``"*": "TRUE"``. A table's own name wins
    over a glob."""
    follow: Follow = Follow()
    """Which references to follow down from parent rows to child rows, listed
    under ``down``. Parents of copied rows are always copied."""
    edges: dict[str, EdgePolicy] = Field(default_factory=dict[str, EdgePolicy])
    """What to do with particular references, keyed ``child.column -> parent``:
    copy every parent row with ``follow: all``, or fall back with
    ``on_missing``."""
    virtual_fks: dict[str, VirtualForeignKey] = Field(default_factory=dict[str, VirtualForeignKey])
    """References the schema does not declare, keyed ``child.column -> parent``.
    Subsetting follows them like declared foreign keys."""
    unselected: Unselected | None = None
    """What happens to a kept table that no seed or followed reference selects:
    ``fail``, ``none`` or ``all``. Defaults to ``fail``. With ``jailer``, a
    table that Jailer doesn't reach keeps no rows, as with ``none``."""
    jailer: JailerSubset | None = None
    """A subset designed in Jailer. It replaces ``seeds``, ``follow``,
    ``edges``, ``virtual_fks`` and ``unselected``, so a spec cannot give both."""

    @model_validator(mode="after")
    def _one_source(self) -> "Subset":
        if self.jailer is not None and (
            self.seeds
            or self.follow.down
            or self.edges
            or self.virtual_fks
            or self.unselected is not None
        ):
            message = (
                "a subset from Jailer cannot also have seeds, follow, edges, virtual_fks "
                "or unselected; change the Jailer model, or import it "
                "(datadouble import-jailer) and edit that"
            )
            raise ValueError(message)
        return self


class FakerRule(_Model):
    """Replace each value with a deterministic fake value, such as ``{faker: email}``.

    The same input gets the same fake value of a kind in every table, so joins
    on the column still match. In a ``unique`` column, a value whose fake
    collides with another's gets a different one.
    """

    faker: FakerKind
    """The kind of fake value to generate, such as ``name`` or ``email``."""
    locale: Locale | None = None
    """The locale pack the fake comes from, such as ``gb``. Defaults to the
    first pack in ``verify.pii_scan.locales``, and must be one of those."""
    unique: bool = False
    """Whether every fake value in the column must be different. The generator
    retries until it finds an unused value, or fails the run."""


class HashOptions(_Model):
    """Options for the ``hash`` strategy."""

    length: int = Field(default=16, ge=8, le=64)
    """How many hexadecimal characters the hash has, from 8 to 64. In integer
    columns, the hash is a 32-bit integer instead."""


class HashRule(_Model):
    """Replace each value with a keyed hash, so equal inputs stay equal."""

    hash: HashOptions
    """Options for the hash. Write ``{}`` to take the defaults."""


class NullOptions(_Model):
    """The ``null`` strategy has no options, so it is written ``null: {}``."""


class NullRule(_Model):
    """Set each value to null."""

    null: NullOptions
    """No options: write ``{}``."""


class FormatPreservingOptions(_Model):
    """Options for the ``format_preserving`` strategy."""

    luhn: bool = False
    """Whether to keep the Luhn check digit valid, as card numbers need."""


class FormatPreservingRule(_Model):
    """Replace digits with digits and letters with letters, so each value keeps its shape."""

    format_preserving: FormatPreservingOptions
    """Options for the strategy. Write ``{}`` to take the defaults."""


type FixedValue = Annotated[
    bool | int | Annotated[float, Field(allow_inf_nan=False)] | str | None,
    Field(union_mode="left_to_right"),
]
"""A value ``fixed`` writes: a string, number, boolean or null."""


class FixedRule(_Model):
    """Replace each value with one value, the same in every row, such as ``fixed: "0.0.0.0"``.

    The plan checks the value against the column's kind and type. A text
    column takes any value, as its text; an integer column, an integer; a
    decimal or float column, a number; a boolean column, ``true`` or
    ``false``; a date column, a date such as ``"2001-02-03"``; and a
    timestamp column, a date and time without a time zone, such as
    ``"2001-02-03 04:05:06"``. The value must fit the column's length,
    precision and character set, and a column in a unique index cannot take
    it. ``fixed: null`` is the same as ``null: {}``. Rows whose value is null
    keep it, as with every strategy but ``null`` and ``expression``.
    """

    fixed: FixedValue
    """The value: a string, number, boolean or ``null``. Inside a JSON path,
    it is written as that JSON value."""


class ExpressionRule(_Model):
    """Replace each value with an engine-native expression over the row.

    A ``where`` condition can limit the change to some rows.
    """

    expression: str = Field(min_length=1)
    """The new value, as an expression in the engine's own language, such as
    SQL for PostgreSQL. Must not be empty."""
    where: str | None = None
    """A condition in the engine's own language. Only rows that match it
    change. Without it, every row changes."""


class ScrubKind(StrEnum):
    """The kinds of personal data the ``scrub`` strategy finds in text."""

    EMAIL = "email"
    PHONE_NUMBER = "phone_number"
    CREDIT_CARD = "credit_card"
    NATIONAL_ID = "national_id"
    PERSON = "person"
    ADDRESS = "address"


MODEL_KINDS = frozenset({ScrubKind.PERSON, ScrubKind.ADDRESS})
"""The scrub kinds only a span model finds; the model runs only for rules that list one."""


class ShortenOptions(_Model):
    """How much of a text to keep."""

    characters: int = Field(ge=1)
    """How many characters to keep from the start of each value, such as
    ``500``. They are characters, not bytes, so a cut never splits one. Each
    is a Unicode code point, so a cut can part a letter from its combining
    accent, or the emoji joined to make one."""


class ShortenRule(_Model):
    """Keep the start of long text and drop the rest.

    It makes a copy smaller, and **it doesn't anonymize**: the text it keeps
    is real. Strict mode, the PII scan and the survey treat the column as one
    with no anonymization rule. If the text can hold personal data, use
    ``scrub`` with ``shorten`` beside it instead.

    It applies to text columns. A ``json`` column can't take it, since a
    document cut short is not JSON. Neither can a column in a unique index, or
    the members of a Redis set, since two values can start the same. The cut
    comes after every other rule on the table, so an ``expression`` reads the
    whole text.
    """

    shorten: ShortenOptions
    """How much to keep."""


class ScrubRule(_Model):
    """Replace the personal data found inside text, and keep the rest of it.

    Patterns find emails, phone numbers, card numbers and national IDs. A span
    model, from the machine's model list, finds people's names and addresses,
    and runs only when the rule lists ``person`` or ``address``. Each value
    found gets the fake its faker kind gives the same value in a column of its
    own, from the locale pack whose format it has. Emails are found as the PII
    scan finds them. Text that comes out longer than its column holds is cut
    to fit, keeping its start and ending before any fake the cut would split.
    With ``shorten`` beside it, the rule also makes the copy smaller.
    """

    scrub: tuple[ScrubKind, ...] = Field(min_length=1)
    """What to find and replace: any of ``email``, ``phone_number``,
    ``credit_card``, ``national_id``, ``person`` and ``address``. Phone
    numbers are found in the formats of every pack in
    ``verify.pii_scan.locales``. Card numbers and national IDs are found with
    the PII scan's own detectors for those packs. Each of those gets a fake
    from the pack whose format it has. ``person`` and ``address`` are found by
    a span model and get fictional names and street addresses from the first
    pack. The model reads about 6,000 characters a second on a CPU, so list
    them only for columns that hold names or addresses."""
    model: str | None = Field(default=None, min_length=1)
    """The name of the model, in the machine's model list, that finds
    ``person`` and ``address``. By default the one ``survey.model`` names,
    or else the list's first entry. It must be a span model, such as one of
    kind ``builtin``. A name the machine doesn't list fails the plan;
    Datadouble never falls back to another model. Only a rule that lists
    ``person`` or ``address`` can name one."""
    shorten: ShortenOptions | None = None
    """How many characters of the scrubbed text to keep, as ``characters``.
    The whole text is scrubbed before it is cut, so a cut never hides
    personal data from ``scrub``. It ends before any fake it would split, and
    before personal data of a kind ``scrub`` doesn't list.
    Without it, the whole text stays."""

    @model_validator(mode="after")
    def _model_needs_a_model_kind(self) -> "ScrubRule":
        if self.model is not None and not MODEL_KINDS.intersection(self.scrub):
            message = (
                "model names the span model that finds person and address, and this rule"
                " lists neither; remove model, or list person or address"
            )
            raise ValueError(message)
        return self

    def model_kinds(self) -> frozenset[ScrubKind]:
        """The kinds this rule lists that only a span model finds."""
        return MODEL_KINDS.intersection(self.scrub)


class PathsRule(_Model):
    """Rewrite values inside a JSON document, each path with its own rule.

    Only values that exist change. A value that is not valid JSON stays as
    it is. A rewritten document longer than its column holds fails the run,
    since a document cut short is not JSON.
    """

    paths: dict[str, "PathRule"] = Field(min_length=1)
    """Each JSON path, such as ``$.email`` or ``$.contacts[*].phone``, and the
    rule for the values it finds. A path starts with ``$`` and continues with
    ``.name``, ``["name"]``, ``[0]``, ``[*]`` or ``.*``."""

    @field_validator("paths")
    @classmethod
    def _paths(cls, value: dict[str, "PathRule"]) -> dict[str, "PathRule"]:
        for path, rule in value.items():
            parse_path(path)
            if isinstance(rule, FakerRule) and rule.unique:
                message = f"{path}: unique applies to whole columns, not to values in JSON"
                raise ValueError(message)
            if isinstance(rule, ScrubRule) and rule.shorten is not None:
                message = f"{path}: shorten applies to whole columns, not to values in JSON"
                raise ValueError(message)
        return value


type PathRule = Annotated[
    FakerRule | HashRule | NullRule | FormatPreservingRule | FixedRule | ScrubRule | PathsRule,
    Field(
        union_mode="left_to_right",
        description=(
            "The rule for the values one JSON path finds. It names exactly one strategy: "
            "`faker`, `hash`, `null`, `format_preserving`, `fixed`, `scrub` or, for a string "
            "or object holding JSON, `paths`."
        ),
    ),
]


type Rule = Annotated[
    FakerRule
    | HashRule
    | NullRule
    | FormatPreservingRule
    | FixedRule
    | ExpressionRule
    | ScrubRule
    | PathsRule
    | ShortenRule,
    Field(
        union_mode="left_to_right",
        description=(
            "One column's rule. It names exactly one strategy: `faker`, `hash`, `null`, "
            "`format_preserving`, `fixed`, `expression`, `scrub`, `paths` or `shorten`. "
            "All of them anonymize except `shorten`, which keeps the start of the real text. "
            "`scrub` can have a `shorten` beside it."
        ),
    ),
]


def shortens(rule: Rule | None) -> bool:
    """Whether ``rule`` cuts text short, alone or after scrubbing it."""
    return isinstance(rule, ShortenRule) or (
        isinstance(rule, ScrubRule) and rule.shorten is not None
    )


def anonymizes(rule: Rule) -> bool:
    """Whether ``rule`` protects personal data; ``shorten`` alone keeps real text, so it doesn't.

    Ask this, never whether a column has a rule, wherever a rule counts as
    the column's privacy.
    """
    return not isinstance(rule, ShortenRule)


class Hook(_Model):
    """A native script run before load, such as one that sets server settings or adds extensions."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    """A short name for the hook, such as ``seed test accounts``. A refine
    session shows it wherever it shows the hook."""
    sql: str = Field(min_length=1)
    """The script, in the engine's own language. Must not be empty."""


class TransformHook(_Model):
    """A native script run after the column rules, which declares the columns it rewrites."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    """A short name for the hook, such as ``blank shipping addresses``. A
    refine session shows it wherever it shows the hook."""
    sql: str = Field(min_length=1)
    """The script, in the engine's own language. Must not be empty."""
    rewrites: tuple[str, ...] = ()
    """The columns the script rewrites, as ``table.column``. The plan fails if
    one names a column the source doesn't have, and the transform stage
    records them. Datadouble takes the list on trust, and ``verify`` checks
    the result."""


class Hooks(_Model):
    """Native scripts run around load and transform.

    Not every engine supports hooks. The plan fails if a spec gives
    hooks to an engine that doesn't.
    """

    before_load: tuple[Hook, ...] = ()
    """Scripts run in each working database before the copied data is loaded."""
    after_transform: tuple[TransformHook, ...] = ()
    """Scripts run after every column rule, and before ``package`` and
    ``verify``, so verification covers what they change."""


class SelectorKind(StrEnum):
    """The kinds of thing a spec selects by pattern.

    The kinds of object are the ones ``strict`` has a level for, so
    ``functions`` covers procedures and packages of routines, and ``views``
    covers materialized views.
    """

    NAMESPACES = "namespaces"
    TABLES = "tables"
    FUNCTIONS = "functions"
    VIEWS = "views"
    TRIGGERS = "triggers"
    TYPES = "types"
    SEQUENCES = "sequences"
    EVENTS = "events"
    REQUIREMENTS = "requirements"


class Patterns(_Model):
    """Patterns listed under the kinds of thing they select."""

    def by_kind(self) -> dict[SelectorKind, tuple[str, ...]]:
        """The patterns of each kind this model has a list for."""
        return {}

    def entries(self) -> tuple[tuple[SelectorKind, str], ...]:
        """Every pattern with its kind, in the order of the kinds."""
        lists = self.by_kind()
        return tuple((kind, pattern) for kind in SelectorKind for pattern in lists.get(kind, ()))


class Objects(Patterns):
    """Objects that code outside Datadouble expects in an image, by kind.

    Each entry is a name or a glob, matched from the right like a table name.
    Where routines are overloaded, an entry may add the argument types as the
    catalog spells them: ``public.total(integer)``. A PostgreSQL trigger's name
    is ``table.trigger``, as in ``orders.audit``. An entry that matches no
    object fails the plan.
    """

    functions: tuple[str, ...] = ()
    """Functions, procedures and packages of routines."""
    views: tuple[str, ...] = ()
    """Views and materialized views."""
    triggers: tuple[str, ...] = ()
    """Triggers."""
    types: tuple[str, ...] = ()
    """User-defined types."""
    sequences: tuple[str, ...] = ()
    """Sequences."""
    events: tuple[str, ...] = ()
    """Scheduled events."""

    def by_kind(self) -> dict[SelectorKind, tuple[str, ...]]:
        """The patterns of each kind this model has a list for."""
        return {
            SelectorKind.FUNCTIONS: self.functions,
            SelectorKind.VIEWS: self.views,
            SelectorKind.TRIGGERS: self.triggers,
            SelectorKind.TYPES: self.types,
            SelectorKind.SEQUENCES: self.sequences,
            SelectorKind.EVENTS: self.events,
        }


class Selection(Patterns):
    """Tables and objects chosen by pattern, by kind.

    Each kind lists globs matched from the right, part by part. A pattern may
    leave out leading parts, and ``*`` stays within one part. A routine's
    pattern may add its argument types as the catalog spells them:
    ``public.total(integer)``.
    """

    namespaces: tuple[str, ...] = ()
    """Namespaces, such as PostgreSQL's schemas or MySQL's databases. Each
    pattern selects every table and object in a matching namespace: ``audit``
    is the namespace ``audit`` wherever it is, and ``shop.*`` is every schema
    of PostgreSQL's database ``shop``. An engine whose tables have no
    namespaces fails the plan."""
    tables: tuple[str, ...] = ()
    """Tables. ``audit.*`` is every table in a namespace ``audit``."""
    functions: tuple[str, ...] = ()
    """Functions, procedures and packages of routines."""
    views: tuple[str, ...] = ()
    """Views and materialized views."""
    triggers: tuple[str, ...] = ()
    """Triggers. A PostgreSQL trigger's name is ``table.trigger``."""
    types: tuple[str, ...] = ()
    """User-defined types."""
    sequences: tuple[str, ...] = ()
    """Sequences."""
    events: tuple[str, ...] = ()
    """Scheduled events."""

    def by_kind(self) -> dict[SelectorKind, tuple[str, ...]]:
        """The patterns of each kind this model has a list for."""
        return {
            SelectorKind.NAMESPACES: self.namespaces,
            SelectorKind.TABLES: self.tables,
            SelectorKind.FUNCTIONS: self.functions,
            SelectorKind.VIEWS: self.views,
            SelectorKind.TRIGGERS: self.triggers,
            SelectorKind.TYPES: self.types,
            SelectorKind.SEQUENCES: self.sequences,
            SelectorKind.EVENTS: self.events,
        }


class Exclude(Selection):
    """What copies leave out, by kind.

    Everything an entry matches is absent from every image. A kept table or
    object that needs something excluded fails the plan, which names both.
    Views over an excluded table and foreign-key constraints into it are left
    out with it, and the plan lists them. An entry that matches nothing is
    not an error.
    """

    requirements: tuple[str, ...] = ()
    """Requirements the sources use that copies go without, by name.
    Requirements are extensions, plugins and modules. Anything that uses an
    excluded requirement must be excluded too: the plan fails for a table the
    requirement makes and for an object the catalog says uses it, and the
    build fails for anything else."""

    def by_kind(self) -> dict[SelectorKind, tuple[str, ...]]:
        """The patterns of each kind this model has a list for."""
        return {**super().by_kind(), SelectorKind.REQUIREMENTS: self.requirements}


EVERYTHING = Selection(
    tables=("*",),
    functions=("*",),
    views=("*",),
    triggers=("*",),
    types=("*",),
    sequences=("*",),
    events=("*",),
)
"""Every table and object: what the default image group includes."""


class PulledRows(StrEnum):
    """Which rows of a table a standalone group pulls into its image.

    - ``referenced``: the rows that the image's rows reference, plus the rows
      that reference them where the spec follows references down. This is the
      default.
    - ``all``: every row of the source table.
    - ``none``: no rows, only the table's structure.
    """

    REFERENCED = "referenced"
    ALL = "all"
    NONE = "none"


class ImageGroup(_Model):
    """One image built from the shared extract.

    The image holds the tables that the group's ``include`` patterns match.
    """

    include: Selection
    """The tables and objects in the image, by kind. At least one pattern is
    needed."""
    requires: tuple[GroupName, ...] = ()
    """Other groups that this group's references may point into. A reference
    from this group to rows in another group fails the plan unless that group
    is listed here, directly or through a listed group's own ``requires``, or
    the reference has ``on_missing: null``. A reference with ``on_missing:
    stub`` or ``drop`` cannot leave its group at all. Each listed group must
    be a group in ``images``. A standalone group cannot have any."""
    standalone: bool = False
    """Whether the image must work on its own. If true, package planning pulls
    into the image whatever its tables and objects need from outside the
    group."""
    objects: Objects = Objects()
    """Objects that code outside Datadouble expects in this image, by kind,
    such as the function ``public.uuid_generate_v4``. They join the image's
    closure, the set of everything the image must contain."""
    rows: dict[str, PulledRows] = Field(default_factory=dict[str, PulledRows])
    """Which rows a standalone group pulls in, in place of the default
    ``referenced``. Keys are a table name or glob, or a reference
    ``child.column -> parent``, which wins over a table key. Values are
    ``referenced``, ``all`` or ``none``. Needs ``standalone: true``."""

    @field_validator("include")
    @classmethod
    def _some(cls, value: Selection) -> Selection:
        if not value.entries():
            message = "`include` needs at least one pattern"
            raise ValueError(message)
        return value

    @model_validator(mode="after")
    def _alone(self) -> "ImageGroup":
        if self.standalone and self.requires:
            message = "a standalone group works on its own, so it cannot also have `requires`"
            raise ValueError(message)
        if self.rows and not self.standalone:
            message = "`rows` says what a standalone group pulls in; set `standalone: true`"
            raise ValueError(message)
        return self


class AccountPrivileges(StrEnum):
    """The privileges of a copy account.

    - ``all``: every privilege, with the grant option. On PostgreSQL, this is
      a superuser. This is the default.
    - ``read``: ``SELECT`` on the image's data, plus what the engine gives
      every user.
    """

    ALL = "all"
    READ = "read"


class CopyAccount(_Model):
    """An account that every copy of a physical image carries, so consumers can log in over TCP."""

    user: str = Field(min_length=1)
    """The account's user name. Must not be empty."""
    password: Annotated[str, Field(min_length=1)] | SecretRef
    """The account's password: plain text, since copies hold no personal
    data, or a secret reference."""
    privileges: AccountPrivileges = AccountPrivileges.ALL
    """What the account may do: ``all`` (every privilege, with the grant
    option) or ``read`` (``SELECT`` on the image's data)."""


class Package(_Model):
    """Which image formats to produce, and the database accounts built into physical images."""

    formats: tuple[ImageFormat, ...] | None = Field(default=None, min_length=1)
    """The image formats to produce: ``physical``, ``logical`` or both. If
    given, the list must not be empty. Defaults to every format the engine
    supports. The ``--format`` option overrides it. Neither applies to the
    spec's ``files``, which are built in every format the ``files`` engine
    supports."""
    accounts: tuple[CopyAccount, ...] = ()
    """Database accounts built into physical images, for consumers that serve
    them with the engine's own image. None by default."""


class LayoutVariable(StrEnum):
    """A variable in a ``layout`` template, written ``%{name}``.

    - ``spec``: the spec's name.
    - ``group``: the image group.
    - ``engine``: the engine, such as ``mysql``.
    - ``line``: the image line's version, such as ``8.4``.
    - ``version``: the exact server version that built the image, such as ``8.4.11``.
    - ``time``: the build's start time in UTC, such as ``20261205T190134Z``.
    - ``id``: the generation ID.
    - ``directory``: the generation's directory, in ``file`` only.
    - ``file``: the fixed part of each file's name, at the end of ``file`` only.
    """

    SPEC = "spec"
    GROUP = "group"
    ENGINE = "engine"
    LINE = "line"
    VERSION = "version"
    TIME = "time"
    ID = "id"
    DIRECTORY = "directory"
    FILE = "file"


LayoutPart = str | LayoutVariable
"""A piece of a parsed ``layout`` template: literal text, or a variable."""

_LAYOUT_VARIABLE = re.compile(r"%\{([^}]*)\}")
_LAYOUT_LITERAL = re.compile(r"[A-Za-z0-9._-]*")
_DIRECTORY_VARIABLES = frozenset(LayoutVariable) - {LayoutVariable.DIRECTORY, LayoutVariable.FILE}


def layout_parts(template: str, allowed: frozenset[LayoutVariable]) -> tuple[LayoutPart, ...]:
    """A ``layout`` template's literal text and variables, in order.

    Raises :class:`ValueError` for a variable not in ``allowed``, and for literal
    text with characters a store key can't hold.
    """

    def literal(text: str) -> list[LayoutPart]:
        if not _LAYOUT_LITERAL.fullmatch(text):
            message = (
                f"{template!r} has the text {text!r} outside its variables; only letters,"
                " digits, `.`, `_` and `-` may appear there"
            )
            raise ValueError(message)
        return [text] if text else []

    parts: list[LayoutPart] = []
    position = 0
    for match in _LAYOUT_VARIABLE.finditer(template):
        parts.extend(literal(template[position : match.start()]))
        name = match.group(1)
        if name not in {variable.value for variable in allowed}:
            known = ", ".join(f"%{{{v}}}" for v in LayoutVariable if v in allowed)
            message = f"{template!r} uses the unknown variable %{{{name}}}; it may use {known}"
            raise ValueError(message)
        parts.append(LayoutVariable(name))
        position = match.end()
    parts.extend(literal(template[position:]))
    return tuple(parts)


class Layout(_Model):
    """How each generation's directory and files are named in the stores.

    Each template is text with variables written ``%{name}``:

    - ``%{spec}``: the spec's name.
    - ``%{group}``: the image group.
    - ``%{engine}``: the engine, such as ``mysql``.
    - ``%{line}``: the image line's version, such as ``8.4``.
    - ``%{version}``: the exact server version that built the image, such as ``8.4.11``.
    - ``%{time}``: the build's start time in UTC, such as ``20261205T190134Z``.
    - ``%{id}``: the generation ID.
    - ``%{directory}``: the directory's final name, in ``file`` only.
    - ``%{file}``: the fixed part of each file's name, at the end of ``file``.

    Text outside the variables may hold only letters, digits, ``.``, ``_`` and
    ``-``. In a variable's value, any other character becomes ``_``.

    The build renders both templates once, when it packages a generation, and
    records the names in the image's summary. ``%{time}`` comes from the
    generation ID, so the directory and every file in it show the same time,
    however long the files take to write. Every later reader, such as
    ``promote``, ``fetch`` and ``prune``, uses the recorded names, so a spec
    whose layout changes still reads the generations it named before.
    """

    directory: str = "%{time}-%{version}"
    """The name of each generation's directory in its image line, such as
    ``20261205T190134Z-8.4.11``. It may use ``%{spec}``, ``%{group}``,
    ``%{engine}``, ``%{line}``, ``%{version}``, ``%{time}`` and ``%{id}``,
    and must use ``%{time}`` or ``%{id}``, so each generation has a directory of
    its own. If another generation in the line already has the name, as when
    two builds start in the same second, the build adds a dash and the ID's
    last four hex digits, or failing that, the whole ID."""
    file: str = "%{file}"
    """The name of each file in a generation's directory. It must end with
    ``%{file}``, the fixed part of each name: ``logical.tar.gz``,
    ``physical.tar.gz``, ``summary.json``, ``verify.json`` and
    ``sigstore.json``. The text before it is shared by every file of the
    generation. It may use the same variables as ``directory``, and also
    ``%{directory}``, the directory's final name."""

    @field_validator("directory")
    @classmethod
    def _directory(cls, value: str) -> str:
        if value in {"", ".", ".."}:
            message = f"{value!r} cannot name a directory"
            raise ValueError(message)
        parts = layout_parts(value, _DIRECTORY_VARIABLES)
        if not any(part in {LayoutVariable.TIME, LayoutVariable.ID} for part in parts):
            message = (
                f"{value!r} must use %{{time}} or %{{id}}, so that each generation gets a"
                " directory of its own in every store"
            )
            raise ValueError(message)
        return value

    @field_validator("file")
    @classmethod
    def _file(cls, value: str) -> str:
        parts = layout_parts(value, frozenset(LayoutVariable))
        if not parts or parts[-1] is not LayoutVariable.FILE:
            message = f"{value!r} must end with %{{file}}, the fixed part of each file's name"
            raise ValueError(message)
        if any(part is LayoutVariable.FILE for part in parts[:-1]):
            message = f"{value!r} may use %{{file}} only once, at its end"
            raise ValueError(message)
        return value

    def directory_parts(self) -> tuple[LayoutPart, ...]:
        """The parsed ``directory`` template."""
        return layout_parts(self.directory, _DIRECTORY_VARIABLES)

    def prefix_parts(self) -> tuple[LayoutPart, ...]:
        """The parsed ``file`` template without its closing ``%{file}``."""
        return layout_parts(self.file, frozenset(LayoutVariable))[:-1]


CHUNK_ROWS = 10_000
"""The rows one anonymizing statement changes at most, unless the spec says otherwise."""


class Transform(_Model):
    """How ``transform`` applies the anonymization rules."""

    chunk_rows: int = Field(default=CHUNK_ROWS, ge=1)
    """The rows each anonymizing statement changes at most, for tables whose
    primary key is a single integer column that no rule changes. Each chunk
    commits on its own. Other tables are anonymized in one statement."""


FILES_NAMESPACE = "files"
"""The namespace of a ``files`` section's tables: ``files.avatars`` is the
top-level directory ``avatars``."""


class PiiScan(_Model):
    """Which countries' personal data the PII scan looks for, and values it accepts on purpose."""

    locales: tuple[Locale, ...] = Field(default=(Locale.US,), min_length=1)
    """The locale packs to scan with, one per country the data comes from,
    such as ``[us, gb]``. Each pack adds its country's phone numbers,
    national identifiers and card lengths to the scan. The first pack is
    also the one ``faker`` rules draw their fakes from, unless a rule names
    another. Defaults to `[us]`. Must not be empty or name a pack twice."""

    @field_validator("locales")
    @classmethod
    def _once(cls, value: tuple[Locale, ...]) -> tuple[Locale, ...]:
        twice = sorted({locale for locale in value if value.count(locale) > 1})
        if twice:
            message = f"names {', '.join(twice)} more than once"
            raise ValueError(message)
        return value

    allow: dict[str, tuple[str, ...] | dict[str, tuple[str, ...]]] = Field(
        default_factory=dict[str, tuple[str, ...] | dict[str, tuple[str, ...]]]
    )
    """``LIKE`` patterns of values the scan accepts, by column, such as
    ``users.email: ["%@company.com"]``. For values inside JSON documents, the
    key adds the JSON path, in the syntax of ``paths`` rules, such as
    ``events.payload$.user.email`` as the report names it. A list of
    patterns excuses every kind of finding; a mapping from kinds to patterns,
    such as ``payment-card: ["%"]``, excuses only those kinds. A value that a
    detector flags and no pattern covers still fails verification. Keys under
    ``files.``, such as ``files.documents.content``, apply to the spec's
    ``files`` when it has them, so a table in a namespace named ``files``
    can't be named that way."""


class Assertion(_Model):
    """A native query that must return no rows for the image to pass verification."""

    name: str = Field(min_length=1)
    """The assertion's name, as the verification report shows it. Must not be
    empty."""
    sql: str = Field(min_length=1)
    """The query, in the engine's own language. Any row it returns fails
    verification. Must not be empty."""
    files: bool = False
    """Whether the assertion checks the spec's ``files`` instead of its
    sources. Its ``sql`` is then GNU ``find`` tests, such as ``-name
    '*.log'``, and every file they choose anywhere in the tree fails
    verification."""


class SurveySettings(_Model):
    """Which model a survey and refine sessions judge or label values with (decision 181)."""

    model: str | None = Field(default=None, min_length=1)
    """The name of the model, in the machine's model list, that judges or labels sampled
    values when a survey profiles the source, and answers a refine session's
    ``verdict`` and ``example`` inquiries. ``scrub`` rules that list ``person`` or
    ``address`` use it too, unless they name their own ``model``. The list is the file
    ``DATADOUBLE_MODELS`` names, never the spec, so the spec only names an
    entry and the machine decides what it is. By
    default the list's first entry is used, and without a list the
    built-in model. A name the machine doesn't list fails the run; Datadouble
    never falls back to another model."""


class Verify(_Model):
    """Verification settings, beyond the checks that always run."""

    pii_scan: PiiScan = PiiScan()
    """The locale packs the PII scan uses, under ``locales``, and values it
    accepts on purpose, under ``allow``."""
    assertions: tuple[Assertion, ...] = ()
    """Native queries that must return no rows."""

    def split(self) -> "tuple[Verify, Verify]":
        """The settings for the sources' images, and those for the files'.

        In the files', no assertion is marked ``files``: in the files build,
        the tree is the source.
        """
        files = {
            key: patterns
            for key, patterns in self.pii_scan.allow.items()
            if key.split(".", 1)[0].casefold() == FILES_NAMESPACE
        }
        sources = {
            key: patterns for key, patterns in self.pii_scan.allow.items() if key not in files
        }
        return (
            Verify(
                pii_scan=PiiScan(locales=self.pii_scan.locales, allow=sources),
                assertions=tuple(a for a in self.assertions if not a.files),
            ),
            Verify(
                pii_scan=PiiScan(locales=self.pii_scan.locales, allow=files),
                assertions=tuple(
                    a.model_copy(update={"files": False}) for a in self.assertions if a.files
                ),
            ),
        )


type AdapterSettings = Annotated[
    dict[str, dict[str, JsonValue]],
    Field(
        description=(
            "One adapter and its settings, as a mapping with a single key that names the "
            "adapter, such as `{s3: {bucket: ...}}`. The adapter checks its own settings, "
            "and its README lists them."
        )
    ),
]


def _one_adapter(value: AdapterSettings) -> AdapterSettings:
    if len(value) != 1:
        message = "name exactly one adapter, as a mapping with a single key"
        raise ValueError(message)
    return value


class CosignSigning(_Model):
    """Signing with cosign.

    Give exactly one of ``key``, to sign with a key pair, or ``keyless: true``,
    to sign with the CI system's identity.
    """

    key: SecretRef | None = None
    """The private key, in cosign's encrypted format, as a secret reference.
    Its password comes from the ``COSIGN_PASSWORD`` environment variable."""
    keyless: bool = False
    """Whether to sign without a key, through the CI system's identity token.
    GitHub Actions and GitLab jobs get one, so ``ci init`` refuses a keyless
    ``build`` job on other systems."""
    transparency_log: bool = True
    """Whether to record signatures in the transparency log. Turn it off only
    where the log cannot be reached."""

    @model_validator(mode="after")
    def _one_way(self) -> "CosignSigning":
        if (self.key is None) != self.keyless:
            message = "give exactly one of `key` or `keyless: true`"
            raise ValueError(message)
        return self


class Signing(_Model):
    """How ``store`` signs images."""

    cosign: CosignSigning
    """Sign with cosign, using a key pair or the CI system's identity."""


class CosignTrust(_Model):
    """Which cosign signatures ``promote`` and ``fetch`` accept.

    Give either ``public_key``, for key-pair signatures, or both ``identity``
    and ``issuer``, for keyless signatures.
    """

    public_key: SecretRef | None = None
    """For key-pair signatures: the public key that signatures must verify
    against, as a secret reference."""
    identity: str | None = None
    """For keyless signatures: the signer's certificate identity, matched
    exactly. Give ``issuer`` with it."""
    issuer: str | None = None
    """For keyless signatures: the OpenID Connect (OIDC) issuer, matched
    exactly. Give ``identity`` with it."""
    transparency_log: bool = True
    """Whether to require a transparency log entry. Turn it off only for
    signatures made without one."""

    @model_validator(mode="after")
    def _one_way(self) -> "CosignTrust":
        keyless = self.identity is not None and self.issuer is not None
        partial = (self.identity is None) != (self.issuer is None)
        if partial or (self.public_key is None) != keyless:
            message = "give either `public_key`, or both `identity` and `issuer`"
            raise ValueError(message)
        return self


class Trust(_Model):
    """The signatures images must carry to cross into non-production."""

    cosign: CosignTrust
    """Accept cosign signatures made with a given key or identity."""


class Promote(_Model):
    """Where ``promote`` copies verified images, and what it requires of them."""

    to: tuple[AdapterSettings, ...] = Field(min_length=1)
    """The export stores, one adapter each, such as ``{filesystem: ...}`` or
    ``{s3: ...}``. At least one is needed. A filesystem store's ``mode``
    (``"0640"`` by default) decides who can read the files, such as a web
    server that serves them. Each store also gets an index of its images per
    group, ``<spec>/<group>/index.json``. Stores that cannot list keys, like
    ``http``, are read through that index."""
    channel: str = "latest"
    """The channel ``promote`` points at each image it copies to the export
    stores. A channel name is 1 to 63 lowercase letters, digits, ``-`` or
    ``_``, starting with a letter or digit."""
    strict: Strict = Strict()
    """The least strict level, per kind, that an image may have been built
    with. ``promote`` refuses an image built with a lower level. By default,
    ``data: columns`` and ``warn`` for each kind of object."""

    @field_validator("strict", mode="before")
    @classmethod
    def _strict(cls, value: object) -> object:
        return _strict_mapping(value)

    @field_validator("to")
    @classmethod
    def _stores(cls, value: tuple[AdapterSettings, ...]) -> tuple[AdapterSettings, ...]:
        return tuple(_one_adapter(entry) for entry in value)

    @field_validator("channel")
    @classmethod
    def _channel(cls, value: str) -> str:
        return check_name("channel", value)


class Fetch(_Model):
    """Where ``fetch`` reads images from, and where it keeps them."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        validate_by_name=True,
        use_attribute_docstrings=True,
    )

    source: AdapterSettings = Field(alias="from")
    """The export store to read, as one adapter: ``{filesystem: ...}``,
    ``{s3: ...}`` or ``{http: ...}``. The ``http`` store reads from a web
    server that serves the export store. It is read-only, and reads the index
    that ``promote`` writes."""
    staging: Path
    """The staging directory that ``fetch`` unpacks images into, for
    ``replicate`` to copy from."""
    channel: str = "latest"
    """The export stores' channel to fetch. A channel name is 1 to 63
    lowercase letters, digits, ``-`` or ``_``, starting with a letter or
    digit."""
    staging_channel: str = "active"
    """The channel in staging that ``fetch`` points at each new image.
    ``replicate`` copies from it, and ``activate`` moves it. It follows the
    same naming rules as ``channel``."""
    format: ImageFormat | None = None
    """Which image format to fetch: ``physical`` or ``logical``. Defaults to
    ``physical``, or to ``logical`` for an engine that makes only logical
    images, such as ``salesforce``."""
    engine_version: str | None = None
    """Which compatibility line's images to fetch, such as ``8.4`` (not
    ``8.4.13``). Defaults to the newest line."""
    keep: int = Field(default=3, ge=1)
    """How many generations staging keeps, so ``activate`` can roll back to
    them. At least 1."""

    @field_validator("source")
    @classmethod
    def _store(cls, value: AdapterSettings) -> AdapterSettings:
        return _one_adapter(value)

    @field_validator("channel", "staging_channel")
    @classmethod
    def _channels(cls, value: str) -> str:
        return check_name("channel", value)


class ReplicateMode(StrEnum):
    """How ``replicate`` decides how many copies to make.

    - ``pool``: keep a number of unclaimed copies of the active generation
      ready. This is the default.
    - ``on-demand``: make copies for a named requester.
    """

    POOL = "pool"
    ON_DEMAND = "on-demand"


class Replicate(_Model):
    """How copies are made from staging."""

    using: AdapterSettings
    """The replicate adapter that makes the copies, such as
    ``{docker-volume: {...}}``. Its README lists its settings."""
    mode: ReplicateMode = ReplicateMode.POOL
    """How ``replicate`` decides how many copies to make: ``pool`` or
    ``on-demand``."""
    size: int = Field(default=2, ge=1)
    """In pool mode, how many unclaimed copies to keep ready. In on-demand
    mode, how many copies each owner gets. At least 1."""
    expires_hours: int = Field(default=24, ge=1)
    """How many hours an on-demand copy lives before ``release --expired``
    removes it. At least 1."""

    @field_validator("using")
    @classmethod
    def _adapter(cls, value: AdapterSettings) -> AdapterSettings:
        return _one_adapter(value)


class Retention(_Model):
    """What ``prune`` keeps.

    An image line is one image group's images for one engine version, such as
    ``postgres-18``. For each image line, ``prune`` keeps the newest ``keep``
    generations, anything built within ``keep_days``, and whatever a channel
    points at. It never removes a channel's target. In the build's work
    directory, it keeps the spec's newest ``keep`` generations' directories,
    failed ones included, and any started within ``keep_days``.

    With ``keep_older_servers`` false, a line also loses every generation that
    an older server built than built its newest generation, even within
    ``keep`` and ``keep_days``; a channel's target still stays.
    """

    keep: int = Field(default=3, ge=1)
    """How many of the newest generations each image line keeps. At least 1.
    In staging, ``fetch.keep`` applies instead."""
    keep_days: int = Field(default=7, ge=0)
    """Keep every generation built within this many days. 0 or more."""
    keep_versions: int = Field(default=2, ge=1)
    """How many of a group's newest engine versions keep their generations,
    counted for each engine apart, so a files line is never an old version of
    the database's. Older versions keep only their channels' targets, and lose
    their unclaimed pool copies. At least 1."""
    keep_older_servers: bool = True
    """Keep generations an older server built. When false, ``prune`` removes from
    each image line every generation whose server version (compared by its
    numbers, so 8.4.9 is older than 8.4.13) is older than that of the line's
    newest generation by build time, even within ``keep`` and ``keep_days``. It
    never removes a channel's target, and the newest generation is never older
    than itself, so a downgraded server never loses the newest image. It
    applies to the stores, the export stores and staging (``prune --target
    staging``), and not to the work directory."""


class Secrets(_Model):
    """Secrets the run needs, by reference."""

    anonymization_key: SecretRef | None = None
    """The key that seeds deterministic anonymization, as a secret reference.
    Without it, Datadouble generates a random key for each generation."""


class NotifyOn(StrEnum):
    """The outcomes of a generated CI job that send a notification.

    - ``failure``: the job failed.
    - ``warning``: the job finished with warnings.
    - ``recovery``: the job succeeded, and its previous run did not (it
      failed, warned or was aborted).

    ``notify.when`` is ``[failure]`` by default.
    """

    FAILURE = "failure"
    WARNING = "warning"
    RECOVERY = "recovery"


class WebhookFormat(StrEnum):
    """The JSON body a webhook receives.

    - ``json``: every field (``spec``, ``job``, ``outcome``, ``recovered``,
      ``generation``, ``error``, ``run_url``) and a ``text`` line built from
      them, for a receiver written for Datadouble.
    - ``chat``: only ``{"text": ...}``, for chat incoming webhooks (Google
      Chat, Slack, Mattermost, Rocket.Chat). Google Chat refuses any other
      key, so it needs ``chat``.

    ``format`` is ``json`` by default.
    """

    JSON = "json"
    CHAT = "chat"


class Webhook(_Model):
    """A URL that Datadouble posts a JSON summary of the job's outcome to."""

    url: SecretRef
    """The webhook's URL, as a secret reference, since the URL usually carries
    its credential."""
    format: WebhookFormat = WebhookFormat.JSON
    """The body to post: ``json`` (every field and a ``text`` line) or
    ``chat`` (only ``text``, for chat incoming webhooks)."""


class WebhookTarget(_Model):
    """A webhook target, such as ``{webhook: {url: {env: ALERTS_WEBHOOK}}}``."""

    webhook: Webhook
    """The webhook to post to."""


class Email(_Model):
    """Mail sent by the CI system's own mechanism, where it has one."""

    to: tuple[Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+$")], ...] = Field(min_length=1)
    """The addresses to mail. At least one is needed."""


class EmailTarget(_Model):
    """An email target, such as ``{email: {to: [data-team@example.com]}}``."""

    email: Email
    """The mail to send."""


type NotifyTarget = Annotated[
    WebhookTarget | EmailTarget,
    Field(description="Where one notification goes: `{webhook: ...}` or `{email: ...}`."),
]


class Notify(_Model):
    """Notifications for generated CI jobs that fail, warn or recover (decisions 125, 142).

    Notifications live in the spec rather than in ``ci init``'s options, so
    generating the jobs again keeps them.
    """

    when: tuple[NotifyOn, ...] = Field(default=(NotifyOn.FAILURE,), min_length=1)
    """The outcomes that send a notification: ``failure``, ``warning``,
    ``recovery``, or any of them together. Defaults to ``[failure]``."""
    to: tuple[NotifyTarget, ...] = Field(min_length=1)
    """Where notifications go, one target each: ``{webhook: ...}`` or
    ``{email: ...}``. At least one is needed."""

    def sends(self, outcome: str, *, recovered: bool = False) -> bool:
        """Whether a job ending with ``outcome`` notifies; ``recovered`` for a recovery."""
        if recovered and NotifyOn.RECOVERY in self.when:
            return True
        return outcome in {str(kind) for kind in self.when}

    @property
    def recovers(self) -> bool:
        """Whether a webhook hears of recoveries, so jobs record their outcomes (decision 142)."""
        return NotifyOn.RECOVERY in self.when and bool(self.webhooks())

    def webhooks(self) -> tuple[Webhook, ...]:
        """The webhook targets, in order."""
        return tuple(t.webhook for t in self.to if isinstance(t, WebhookTarget))

    def emails(self) -> tuple[str, ...]:
        """Every address the email targets name, in order, without repeats."""
        found = [a for t in self.to if isinstance(t, EmailTarget) for a in t.email.to]
        return tuple(dict.fromkeys(found))


class PathsFrom(_Model):
    """A template that builds file paths from a table's columns.

    For example, ``path: "documents/{customer_id}/{file_name}"`` builds a path
    from two columns. ``match``, if given, is a regular expression applied to
    the result, whose first group is the path. Use it for values such as URLs.
    """

    table: str
    """The table whose selected rows hold the file paths."""
    path: str = Field(min_length=1)
    """A template that builds a value from the row's columns, such as
    ``documents/{customer_id}/{file_name}``. Without ``match``, the value is the
    path, relative to the tree's root. Must not be empty."""
    match: str | None = None
    """A regular expression applied to the value ``path`` builds. Its first
    group is the path. Use it for values such as URLs."""


FILES = EngineName("files")
"""The engine that copies a ``files`` section's tree."""
FILES_SOURCE = SourceName("files")
"""The name of the ``files`` section's build's one source."""


class Files(_Model):
    """A file tree that the source's rows refer to, copied beside them (decision 97).

    The ``files`` engine adapter reads the tree. Each top-level directory is a
    table, and ``select`` gives each one ``find`` tests. Every top-level
    directory must be selected or excluded.
    """

    connection: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    """Where the tree is and how to read it. The ``files`` adapter checks these
    settings."""
    select: dict[str, str] = Field(default_factory=dict[str, str])
    """The ``find`` tests that choose each top-level directory's files, such as
    ``-type f -mtime -30``."""
    exclude: tuple[str, ...] = ()
    """Top-level directories to leave out."""
    paths_from: str | PathsFrom | None = None
    """Which files the source's selected rows reference, relative to the
    tree's root. Either a ``table.column`` that holds paths, or a template
    with ``table``, ``path`` and optionally ``match``."""
    cleanup: tuple[str, ...] = ()
    """Shell commands run in the root of the tree's working copy during
    ``transform``, before the image is packaged and verified, such as one that
    removes EXIF data."""
    image: str | None = None
    """The container image that the cleanup commands run in. Defaults to a
    Debian image."""


class Spec(_Model):
    """A complete spec, which describes one pipeline."""

    model_config = ConfigDict(title="Datadouble spec")

    name: SpecName
    """The spec's name, the first part of every image's identity. It is 1 to
    63 lowercase letters, digits, ``-`` or ``_``, starting with a letter or
    digit."""
    sources: dict[SourceName, Source] = Field(min_length=1)
    """The servers to copy from, by name. At least one is needed, and every
    source uses the same engine. All sources' databases go into one working
    server, so their names must not collide. Each source is read under its own
    snapshot. Source names follow the same rules as the spec's name."""
    exclude: Exclude = Exclude()
    """What every image leaves out, by kind: ``namespaces``, ``tables``,
    ``functions``, ``views``, ``triggers``, ``types``, ``sequences``,
    ``events`` and ``requirements``. For example, ``tables: ["audit.*"]`` is
    every table in a namespace ``audit``, and ``namespaces: [audit]`` is every
    table and object in it."""
    structure_only: tuple[str, ...] = ()
    """Tables copied without their rows, as globs matched from the right."""
    case_sensitive: bool = False
    """Whether table and column names match case-sensitively."""
    strict: Strict = Strict()
    """How strict mode treats differences from the catalog lock, as a mapping
    of levels per kind. ``data`` takes ``off``, ``tables`` or ``columns``.
    ``functions``, ``views``, ``triggers``, ``types``, ``sequences`` and
    ``events`` take ``off``, ``warn`` or ``fail``. Kinds left out take their
    defaults."""
    subset: Subset = Subset()
    """Which rows to copy: seeds, the references to follow, and what to do
    with the references not followed."""
    anonymize: dict[str, dict[str, Rule]] = Field(default_factory=dict[str, dict[str, Rule]])
    """Rules, by table and then by column. Each rule uses one strategy:
    ``faker``, ``hash``, ``null``, ``format_preserving``, ``fixed``,
    ``expression``, ``scrub`` or ``paths``, which anonymize, or ``shorten``,
    which only makes the copy smaller."""
    transform: Transform = Transform()
    """How ``transform`` applies the anonymization rules: the rows each
    statement changes at most, as ``chunk_rows``."""
    hooks: Hooks = Hooks()
    """Native scripts run before load and after transform."""
    files: Files | None = None
    """A file tree copied with the rows, as a second source."""
    images: dict[GroupName, ImageGroup] = Field(
        default_factory=lambda: {DEFAULT_GROUP: ImageGroup(include=EVERYTHING)}
    )
    """The images built from one extract, by group name. Defaults to one
    group, ``all``, that holds every table and object. Group names follow the
    same rules as the spec's name."""
    objects: Objects = Objects()
    """Objects that code outside Datadouble expects in every image, by kind,
    such as the view ``reporting.daily``. They join each image's closure."""
    package: Package = Package()
    """The image formats to produce, and the database accounts built into physical images."""
    verify: Verify = Verify()
    """Checks every image must pass. Each format of each image must restore,
    and its row counts and references must match. The PII scan, which runs on
    the first format that restores, must find nothing it doesn't allow, and
    every assertion must return no rows. This section sets the PII
    scan's allowed values and the assertions. Allowed values under ``files.``
    and assertions with ``files: true`` apply to the spec's ``files``, and
    the rest to its sources."""
    survey: SurveySettings = SurveySettings()
    """Which model a survey, and a refine session's inquiries, judge or label values with."""
    runtime: AdapterSettings | None = None
    """Where engine software runs, from extract on: ``{docker: {...}}`` or
    ``{kubernetes: {...}}``. Extract and the stages after it need it, except
    for an engine that runs no containers, such as ``salesforce``. A model
    server, such as one a ``scrub`` rule starts, still needs it. The
    ``kubernetes`` runtime reaches another cluster through ``kubeconfig``, a
    secret reference. It starts pods in the namespace given by ``namespace``.
    Without it, pods start where ``kubectl`` would put them: inside a cluster,
    the namespace of Datadouble's own pod, and otherwise the kubeconfig
    context's namespace."""
    store: tuple[dict[str, dict[str, JsonValue]], ...] = ()
    """Where the build stores images, one adapter each: ``{filesystem: ...}`` or
    ``{s3: ...}``. The filesystem store takes ``path``, a directory, and
    ``mode``, an octal string that defaults to ``"0640"``. Every file it writes
    gets ``mode``, whatever the umask. Directories it creates get ``mode`` plus
    the search bit wherever it has the read bit (``0750`` for ``0640``). Modes
    that let anyone but the owner write, or that don't let the owner read and
    write, are refused."""
    layout: Layout = Layout()
    """How each generation's directory and files are named in the stores, as
    ``directory`` and ``file`` templates. By default a generation's directory
    is named for its start time and server version, such as
    ``20261205T190134Z-8.4.11``, and its files have their fixed names, such as
    ``summary.json``."""
    signing: Signing | None = None
    """How the build signs its images."""
    trust: Trust | None = None
    """Which signatures ``promote`` and ``fetch`` accept."""
    promote: Promote | None = None
    """The export stores that ``promote`` copies verified images to, and what
    it requires of them."""
    fetch: Fetch | None = None
    """Where ``fetch`` reads promoted images, and the staging directory it
    fills."""
    replicate: Replicate | None = None
    """How copies are made: the adapter, the mode (pool or on-demand), and how
    many."""
    announce: tuple[AdapterSettings, ...] = ()
    """Where copies are announced to consumers, one adapter each:
    ``{dotenv: ...}``, ``{ci-outputs: {}}``, ``{vault: ...}`` or
    ``{k8s-secret: {}}``. The ``k8s-secret`` adapter writes Secrets in the
    namespace given by ``namespace``, and otherwise where ``kubectl`` would
    put them, as the ``kubernetes`` runtime does."""
    prune: Retention = Retention()
    """What ``prune`` keeps: how many generations, for how many days, and how
    many engine versions."""
    secrets: Secrets = Secrets()
    """Secrets the build needs, by reference."""
    notify: Notify | None = None
    """Notifications for generated CI jobs that fail, warn or recover: webhooks and email."""

    @property
    def engine(self) -> EngineName:
        """The engine every source uses."""
        return next(iter(self.sources.values())).engine

    @property
    def source_verify(self) -> Verify:
        """The ``verify`` settings for the sources' images; the files build gets the rest."""
        return self.verify if self.files is None else self.verify.split()[0]

    @property
    def working(self) -> Source:
        """The first source, whose ``image`` and ``server`` every source shares."""
        return next(iter(self.sources.values()))

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: dict[SourceName, Source]) -> dict[SourceName, Source]:
        for name in value:
            check_name("source name", name)
        first_name, first = next(iter(value.items()))
        for name, source in value.items():
            if source.engine != first.engine:
                message = (
                    f"every source must use one engine: source {first_name} is {first.engine}"
                    f" and source {name} is {source.engine}"
                )
                raise ValueError(message)
            for setting in ("image", "server"):
                if getattr(source, setting) != getattr(first, setting):
                    message = (
                        f"sources {first_name} and {name} give different `{setting}` settings;"
                        " one working server holds every source, so give each the same one"
                    )
                    raise ValueError(message)
        return value

    def files_spec(self) -> "Spec | None":
        """The spec of the ``files`` section's build, sharing this one's images and storage."""
        if self.files is None:
            return None
        files = self.files
        return Spec(
            name=self.name,
            sources={
                FILES_SOURCE: Source(engine=FILES, connection=files.connection, image=files.image)
            },
            exclude=Exclude(tables=files.exclude),
            case_sensitive=self.case_sensitive,
            # Every top-level directory must be selected or excluded instead.
            strict=Strict(data=StrictLevel.OFF),
            subset=Subset(as_of=self.subset.as_of, seeds=files.select),
            hooks=Hooks(after_transform=tuple(TransformHook(sql=line) for line in files.cleanup)),
            # File trees have no objects for a group to declare, and no
            # namespaces: each top-level directory is a table.
            images={
                name: group.model_copy(
                    update={
                        "objects": Objects(),
                        "include": Selection(tables=group.include.tables),
                    }
                )
                for name, group in self.images.items()
            },
            # The files engine makes the formats it can; accounts belong to the source's
            # physical images.
            package=Package(),
            verify=self.verify.split()[1],
            runtime=self.runtime,
            store=self.store,
            layout=self.layout,
            signing=self.signing,
            secrets=self.secrets,
        )

    @model_validator(mode="after")
    def _files_assertions(self) -> "Spec":
        if self.files is None:
            for assertion in self.verify.assertions:
                if assertion.files:
                    message = (
                        f"assertion {assertion.name!r} checks files, but the spec has no `files`"
                    )
                    raise ValueError(message)
        return self

    @field_validator("runtime")
    @classmethod
    def _runtime(cls, value: AdapterSettings | None) -> AdapterSettings | None:
        return None if value is None else _one_adapter(value)

    @field_validator("announce")
    @classmethod
    def _announcers(cls, value: tuple[AdapterSettings, ...]) -> tuple[AdapterSettings, ...]:
        return tuple(_one_adapter(entry) for entry in value)

    @field_validator("strict", mode="before")
    @classmethod
    def _strict(cls, value: object) -> object:
        return _strict_mapping(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: SpecName) -> SpecName:
        return SpecName(check_name("spec name", value))

    @field_validator("images")
    @classmethod
    def _groups(cls, value: dict[GroupName, ImageGroup]) -> dict[GroupName, ImageGroup]:
        if not value:
            message = "list at least one image group, or leave `images` out"
            raise ValueError(message)
        for name, group in value.items():
            check_name("image group", name)
            for required in group.requires:
                if required not in value:
                    message = f"group {name!r} requires {required!r}, which is not defined"
                    raise ValueError(message)
        return value

    @field_validator("store")
    @classmethod
    def _stores(
        cls, value: tuple[dict[str, dict[str, JsonValue]], ...]
    ) -> tuple[dict[str, dict[str, JsonValue]], ...]:
        for entry in value:
            if len(entry) != 1:
                message = "each store is a mapping with one key, the store kind"
                raise ValueError(message)
        return value


def _plain(value: object) -> object:
    # YAML turns unquoted timestamps into datetimes; the models parse ISO text.
    if isinstance(value, dt.date):
        return value.isoformat()
    message = f"unsupported value {value!r}"
    raise TypeError(message)


EXTENDS = "extends"
"""The top-level key that names the specs a spec file extends."""

_DOCUMENT = TypeAdapter(JsonValue)


def _document(text: str, origin: str) -> JsonValue:
    """YAML or JSON text as plain JSON values."""
    try:
        raw: object = yaml.safe_load(text)
    except yaml.YAMLError as error:
        message = f"{origin} is not valid YAML or JSON: {error}"
        raise SpecError(message) from None
    try:
        return _DOCUMENT.validate_json(json.dumps(raw, default=_plain))
    except TypeError as error:
        message = f"{origin} holds a value that has no JSON form: {error}"
        raise SpecError(message) from None


def _by_kind(setting: str, example: str) -> str:
    return (
        f"`{setting}` is a mapping from a kind to its patterns, such as `{example}`;"
        " list each pattern under its kind"
    )


def _other_shapes(document: JsonValue) -> tuple[tuple[str, str], ...]:
    """Settings written as a list where the spec has a mapping by kind, and a source's ``omit``.

    The schema's own message for these only names the type it expected. These
    say what to write.
    """
    if not isinstance(document, dict):
        return ()
    found: list[tuple[str, str]] = []
    if isinstance(document.get("exclude"), list):
        found.append(("exclude", _by_kind("exclude", "tables: [audit.*]")))
    if isinstance(document.get("objects"), list):
        found.append(("objects", _by_kind("objects", "functions: [public.total]")))
    images = document.get("images")
    for name, group in images.items() if isinstance(images, dict) else ():
        if not isinstance(group, dict):
            continue
        if isinstance(group.get("include"), list):
            found.append((f"images.{name}.include", _by_kind("include", "tables: [billing.*]")))
        if isinstance(group.get("objects"), list):
            found.append(
                (f"images.{name}.objects", _by_kind("objects", "functions: [public.total]"))
            )
    sources = document.get("sources")
    omit = (
        "a source has no `omit`; list the requirements the copies leave out under the spec's"
        " `exclude.requirements`"
    )
    found.extend(
        (f"sources.{name}.omit", omit)
        for name, source in (sources.items() if isinstance(sources, dict) else ())
        if isinstance(source, dict) and "omit" in source
    )
    return tuple(found)


def _validated(document: JsonValue, origin: str) -> Spec:
    shapes = _other_shapes(document)
    if shapes:
        message = f"{origin} does not match the spec schema: {len(shapes)} problem(s)"
        raise SpecError(message, shapes)
    try:
        return Spec.model_validate_json(json.dumps(document))
    except ValidationError as error:
        details = tuple(
            (".".join(str(part) for part in problem["loc"]) or "(spec)", problem["msg"])
            for problem in error.errors(include_url=False)
        )
        message = f"{origin} does not match the spec schema: {error.error_count()} problem(s)"
        raise SpecError(message, details) from None


def parse_spec(text: str, *, origin: str = "spec") -> Spec:
    """Parse a spec from YAML or JSON text (JSON is valid YAML).

    Text has no directory to find other files in, so a spec that extends
    others is refused here; :func:`read_spec` reads one from its file.
    """
    document = _document(text, origin)
    if isinstance(document, dict) and EXTENDS in document:
        message = (
            f"{origin} extends other specs, which only a spec read from its file can do:"
            " their paths are relative to its directory"
        )
        raise SpecError(message)
    return _validated(document, origin)


class SpecLayer(_Model):
    """One file a spec was read from."""

    path: PurePosixPath
    """The file's path from the spec's directory, as written: symbolic links keep their names."""
    digest: FileDigest
    """The SHA-256 of the file's bytes, as ``sha256:`` and the hex digest."""


@dataclass(frozen=True, slots=True)
class LoadedSpec:
    """A spec read from its file, with every file it extends."""

    spec: Spec
    layers: tuple[SpecLayer, ...]
    """Every file the spec was read from, in the order they merged: the spec's own file last."""
    document: dict[str, JsonValue]
    """The merged spec as written, before defaults, without ``extends``."""
    directory: Path
    """The spec's directory, which every layer's path is relative to."""


def merge_documents(base: dict[str, JsonValue], over: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """``over`` merged onto ``base``: mappings key by key, recursively; anything else replaces."""
    merged = dict(base)
    for key, value in over.items():
        earlier = merged.get(key)
        if isinstance(earlier, dict) and isinstance(value, dict):
            merged[key] = merge_documents(earlier, value)
        else:
            merged[key] = value
    return merged


_MAX_LINKS = 40
"""How many symbolic links a path to a spec may pass through, as in Linux."""


def _climbs_out(start: PurePosixPath, target: Path) -> bool:
    """Whether ``target``, followed from ``start`` inside a directory, ever leaves it."""
    depth = len(start.parts)
    for part in target.parts:
        depth += {"..": -1, ".": 0}.get(part, 1)
        if depth < 0:
            return True
    return False


def _lexical(path: Path) -> Path:
    """``path`` made absolute and normalized as written, without following symbolic links."""
    return Path(os.path.normpath(path.absolute()))


@dataclass(frozen=True, slots=True)
class _Layer:
    path: Path
    """The file's lexical path: absolute, normalized, symbolic links not followed."""
    real: Path
    """The file's real path, which identifies it however it is named."""


@dataclass(frozen=True, slots=True)
class _Placed:
    layer: SpecLayer
    document: dict[str, JsonValue]
    """The file's own settings, without ``extends``."""


class _Layers:
    """Places a spec file and the files it extends in merge order: each after its parents.

    Files are named by their lexical paths, so a symbolic link keeps its own
    name and a relative path in it is relative to the link's directory. A
    file is identified by its real path, so it is placed once, however many
    files extend it and by whatever names. A file must be inside the spec's
    directory as written, and so must every symbolic link on the way to it:
    each link's target is relative and stays inside the directory.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.placed: dict[Path, _Placed] = {}

    def relative(self, path: Path) -> PurePosixPath:
        return PurePosixPath(path.relative_to(self.directory).as_posix())

    def link_out(self, path: Path) -> str | None:
        """The first symbolic link on the way to ``path`` that leaves the spec's directory.

        ``path`` is lexical and inside the directory. Each link inside the
        directory is followed one step at a time, as written. A link whose
        target is absolute, or leads out of the directory even to come back,
        would break once the directory is somewhere else, as in a CI job.
        """
        rest = list(path.relative_to(self.directory).parts)
        current = self.directory
        links = 0
        while rest:
            current = current / rest.pop(0)
            if not current.is_symlink():
                continue
            links += 1
            if links > _MAX_LINKS:
                return None  # A loop of links: reading the file fails and says so.
            target = current.readlink()
            if target.is_absolute() or _climbs_out(self.relative(current).parent, target):
                return f"{self.relative(current)} -> {target}"
            landing = _lexical(current.parent / target)
            rest = [*landing.relative_to(self.directory).parts, *rest]
            current = self.directory
        return None

    def parents(self, layer: _Layer, extends: JsonValue) -> tuple[_Layer, ...]:
        """The files ``extends`` names, checked to be inside the spec's directory."""
        origin = self.relative(layer.path)
        listed = extends if isinstance(extends, list) else [extends]
        names = [name for name in listed if isinstance(name, str) and name]
        if len(names) != len(listed):
            message = f"{origin}: `{EXTENDS}` takes a path, or a list of paths, to other specs"
            raise SpecError(message)
        found: list[_Layer] = []
        for name in names:
            if Path(name).is_absolute():
                message = (
                    f"{origin} extends {name}, an absolute path; give a path relative to {origin}"
                )
                raise SpecError(message)
            parent = _lexical(layer.path.parent / name)
            if not parent.is_relative_to(self.directory):
                message = (
                    f"{origin} extends {name}, which is outside {self.directory}, the directory"
                    " of the spec being read; the specs a spec extends live in its directory"
                )
                raise SpecError(message)
            if (link := self.link_out(parent)) is not None:
                message = (
                    f"{origin} extends {name}, which leads through the symbolic link {link},"
                    f" out of {self.directory}, the directory of the spec being read; the specs a"
                    " spec extends live in its directory, so copy the file in instead of linking it"
                )
                raise SpecError(message)
            found.append(_Layer(path=parent, real=parent.resolve()))
        return tuple(found)

    def place(self, layer: _Layer, chain: tuple[_Layer, ...]) -> None:
        """Place the file's parents, left to right, then the file, unless it is placed already."""
        reals = [step.real for step in chain]
        if layer.real in reals:
            steps = (*chain[reals.index(layer.real) :], layer)
            cycle = " -> ".join(str(self.relative(step.path)) for step in steps)
            message = f"specs extend each other in a cycle: {cycle}"
            raise SpecError(message)
        if layer.real in self.placed:
            return
        origin = self.relative(layer.path)
        try:
            data = layer.path.read_bytes()
        except OSError as error:
            message = f"cannot read {layer.path}: {error.strerror}"
            raise SpecError(message) from None
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            message = f"{origin} is not UTF-8 text"
            raise SpecError(message) from None
        document = _document(text, str(origin))
        if document is None:
            document = {}
        if not isinstance(document, dict):
            message = f"{origin} is not a mapping of spec settings"
            raise SpecError(message)
        own = dict(document)
        if EXTENDS in own:
            for parent in self.parents(layer, own.pop(EXTENDS)):
                self.place(parent, (*chain, layer))
        digest = FileDigest("sha256:" + hashlib.sha256(data).hexdigest())
        self.placed[layer.real] = _Placed(SpecLayer(path=origin, digest=digest), own)

    def merged(self) -> dict[str, JsonValue]:
        """Every placed file's own settings, merged in the order they were placed."""
        merged: dict[str, JsonValue] = {}
        for placed in self.placed.values():
            merged = merge_documents(merged, placed.document)
        return merged


def read_layers(path: Path) -> dict[PurePosixPath, dict[str, JsonValue]]:
    """Each file :func:`read_spec` would merge, in that order, with its own settings as written.

    Nothing checks the settings, which may be only part of a spec. The files
    are named by their paths from the directory of ``path``.
    """
    lexical = _lexical(path)
    reader = _Layers(lexical.parent)
    reader.place(_Layer(path=lexical, real=lexical.resolve()), ())
    return {placed.layer.path: placed.document for placed in reader.placed.values()}


def read_spec(path: Path) -> LoadedSpec:
    """Read a spec file, merged with the specs it extends, and validate the result once.

    Each file's ``extends`` names other spec files, by paths relative to that
    file. Every one must be inside the directory of ``path`` as written, and
    so must each symbolic link on the way to it. Paths are recorded as written. The
    files merge in one order, each file once and after all the files it
    extends, which come left to right: mappings merge key by key, and any
    other value replaces the one before it.
    """
    lexical = _lexical(path)
    reader = _Layers(lexical.parent)
    spec_file = _Layer(path=lexical, real=lexical.resolve())
    reader.place(spec_file, ())
    document = reader.merged()
    layered = len(reader.placed) > 1
    origin = f"{path} with the specs it extends" if layered else str(path)
    spec = _validated(document, origin)
    taken = [
        str(placed.layer.path)
        for real, placed in reader.placed.items()
        if real != spec_file.real and placed.document.get("name") == spec.name
    ]
    if taken:
        message = (
            f"{path} has the name {spec.name}, which {', '.join(taken)} also has; give it a"
            f" name of its own with `name`, so its images are not filed under {spec.name}"
        )
        raise SpecError(message)
    return LoadedSpec(
        spec=spec,
        layers=tuple(placed.layer for placed in reader.placed.values()),
        document=document,
        directory=reader.directory,
    )


def load_spec(path: Path) -> Spec:
    """Read and parse a spec file, merged with the specs it extends."""
    return read_spec(path).spec


def spec_schema() -> dict[str, JsonValue]:
    """The JSON Schema for specs."""
    schema: dict[str, JsonValue] = Spec.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    # Read before validation, so it is not a field of the model.
    properties = _PROPERTIES.validate_python(schema["properties"])
    schema["properties"] = {EXTENDS: _EXTENDS_SCHEMA, **properties}
    return schema


_PROPERTIES: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


_EXTENDS_SCHEMA: dict[str, JsonValue] = {
    "anyOf": [
        {"type": "string", "minLength": 1},
        {"type": "array", "items": {"type": "string", "minLength": 1}},
    ],
    "title": "Extends",
    "description": (
        "Other spec files this one builds on, as a path or a list of paths relative to this"
        " file. Each must be inside the directory of the spec being run. Their settings merge"
        " left to right, then this file's: mappings merge key by key, and any other value,"
        " lists included, replaces the one before it. A file that several files extend merges"
        " once, before all of them. Only the merged spec is checked, and its `name` must differ"
        " from every name the other files give."
    ),
}
