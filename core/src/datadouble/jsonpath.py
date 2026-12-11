# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""JSON documents and the paths ``paths`` rules use to find values in them.

A path is a small subset of JSONPath: ``$`` for the whole document, then
``.name`` or ``["name"]`` for an object's member, ``[0]`` for an array's
element (``[-1]`` counts from the end), and ``.*`` or ``[*]`` for every member
or element. Datadouble rewrites documents value by value, so the parser keeps
each number's exact text, and the writer changes nothing a rule did not touch
beyond spacing.
"""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Number:
    """A JSON number that is not an integer, kept as its exact text."""

    text: str


type Json = bool | int | Number | str | list[Json] | dict[str, Json] | None
"""A parsed JSON value. Integers are Python ints; other numbers keep their text."""


@dataclass(frozen=True, slots=True)
class Member:
    """An object's member, by name."""

    name: str


@dataclass(frozen=True, slots=True)
class Element:
    """An array's element, by position; negative positions count from the end."""

    position: int


@dataclass(frozen=True, slots=True)
class Every:
    """Every member of an object, or every element of an array."""


type Step = Member | Element | Every
type Path = tuple[Step, ...]

_STEP = re.compile(
    r"""\.(?P<name>[^.\[\]\s'"*]+)"""
    r"""|\.(?P<dot_star>\*)"""
    r"""|\[(?:(?P<position>-?\d+)|(?P<star>\*)|"(?P<double>[^"]*)"|'(?P<single>[^']*)')\]"""
)
_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_INTEGER = re.compile(r"-?\d+")


class DuplicateMemberError(Exception):
    """A JSON object that names the same member twice.

    JSON parsers keep one of the values, so a rule could never see the other.
    """


class PathError(ValueError):
    """A path outside the supported subset of JSONPath."""


def parse_path(text: str) -> Path:
    """The steps of a path such as ``$.contacts[*].email``."""
    if not text.startswith("$"):
        message = f"JSON path {text!r} must start with $"
        raise PathError(message)
    steps: list[Step] = []
    position = 1
    while position < len(text):
        found = _STEP.match(text, position)
        if found is None:
            message = (
                f"JSON path {text!r} is not understood at {text[position:]!r}; use .name,"
                ' ["name"], [0], [*] or .*'
            )
            raise PathError(message)
        if found["position"] is not None:
            steps.append(Element(int(found["position"])))
        elif found["star"] is not None or found["dot_star"] is not None:
            steps.append(Every())
        else:
            steps.append(Member(found["name"] or found["double"] or found["single"] or ""))
        position = found.end()
    return tuple(steps)


def loads(text: str) -> Json:
    """Parse a JSON document, keeping every non-integer number's text.

    Raises ``ValueError`` for text that is not JSON, including ``NaN`` and
    ``Infinity``, which JSON does not have, and ``DuplicateMemberError`` for an
    object that names a member twice.
    """
    document: Json = json.loads(
        text,
        parse_float=Number,
        parse_constant=_refuse_constant,
        object_pairs_hook=_members,
    )
    return document


def _members(pairs: list[tuple[str, Json]]) -> dict[str, Json]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise DuplicateMemberError
    return members


def _refuse_constant(name: str) -> None:
    message = f"{name} is not JSON"
    raise ValueError(message)


def dumps(value: Json, *, ascii_only: bool = False) -> str:
    r"""Write a document with standard spacing (``", "`` and ``": "``), numbers as read.

    With ``ascii_only``, characters outside ASCII are written as ``\uXXXX``
    escapes, a character beyond the first 65,536 as a pair of them, so the
    text stays ASCII. Otherwise they are written as they are.
    """
    if isinstance(value, Number):
        return value.text
    if isinstance(value, list):
        return "[" + ", ".join(dumps(item, ascii_only=ascii_only) for item in value) + "]"
    if isinstance(value, dict):
        members = (
            f"{dumps(name, ascii_only=ascii_only)}: {dumps(item, ascii_only=ascii_only)}"
            for name, item in value.items()
        )
        return "{" + ", ".join(members) + "}"
    return json.dumps(value, ensure_ascii=ascii_only)


def number(text: str, *, integer: bool) -> Json:
    """``text`` as a JSON number when it reads as one of the kind replaced, else as a string."""
    if integer:
        return int(text) if _INTEGER.fullmatch(text) else text
    return Number(text) if _NUMBER.fullmatch(text) else text


def rewrite(document: Json, path: Path, change: Callable[[Json], Json]) -> Json:
    """``document`` with ``change`` applied to every value ``path`` finds.

    Values the path does not reach, because a member or element is missing or
    a step meets the wrong kind of value, stay as they are.
    """
    if not path:
        return change(document)
    for container, key in _parents(document, path):
        if isinstance(container, list) and isinstance(key, int):
            container[key] = change(container[key])
        if isinstance(container, dict) and isinstance(key, str):
            container[key] = change(container[key])
    return document


def _parents(document: Json, path: Path) -> Iterator[tuple[Json, str | int]]:
    """Each container holding a value ``path`` reaches, with that value's key."""
    *leading, last = path
    containers: list[Json] = [document]
    for step in leading:
        containers = [child for container in containers for _, child in _children(container, step)]
    for container in containers:
        for key, _ in _children(container, last):
            yield container, key


def _children(value: Json, step: Step) -> list[tuple[str | int, Json]]:
    match value, step:
        case dict(), Member(name=name) if name in value:
            return [(name, value[name])]
        case dict(), Every():
            return list(value.items())
        case list(), Element(position=position) if -len(value) <= position < len(value):
            return [(position % len(value), value[position])]
        case list(), Every():
            return list(enumerate(value))
        case _:
            return []
