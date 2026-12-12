# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Which text a column's character set can store, for sets that can't store every character.

A survey's trial of a rule counts the outputs a column's character set can't
store, and the plan refuses a ``fixed`` value its column can't store. Both
ask :func:`stores`.
"""

from collections.abc import Callable

_BMP = 0xFFFF


def _bmp(text: str) -> bool:
    return all(ord(char) <= _BMP for char in text)


def _codec(name: str) -> Callable[[str], bool]:
    def stores(text: str) -> bool:
        try:
            text.encode(name)
        except UnicodeEncodeError:
            return False
        return True

    return stores


_cp1252 = _codec("cp1252")
_LATIN1_EXTRA = frozenset("\x81\x8d\x8f\x90\x9d")
"""The five characters MySQL's latin1 stores that Windows-1252 leaves undefined."""


def _latin1(text: str) -> bool:
    """Whether MySQL's latin1 stores ``text``: Windows-1252, with its five gaps filled."""
    return all(char in _LATIN1_EXTRA or _cp1252(char) for char in text)


_CHARSETS: dict[str, Callable[[str], bool]] = {
    # MySQL, in its lower case. Its latin1 is Windows-1252, and its utf8 is utf8mb3.
    "latin1": _latin1,
    "ascii": _codec("ascii"),
    "utf8mb3": _bmp,
    "utf8": _bmp,
    "ucs2": _bmp,
    # PostgreSQL, in its upper case: a database's encoding.
    "LATIN1": _codec("latin-1"),
    "LATIN9": _codec("iso8859-15"),
    "WIN1252": _codec("cp1252"),
}
"""Character sets that can't store every character, as engines name them, and what each can
store. Names are matched exactly, since MySQL's ``utf8`` holds less than PostgreSQL's ``UTF8``.
Others aren't checked."""


def checker(charset: str | None) -> Callable[[str], bool] | None:
    """What ``charset`` can store, or None for a set that isn't checked."""
    return _CHARSETS.get(charset or "")
