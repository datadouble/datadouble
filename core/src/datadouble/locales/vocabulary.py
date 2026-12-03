# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The fictional vocabulary that fake names and street addresses come from.

Fake emails use ``example.com`` and fake phone numbers a fictional range, so
the PII scan can tell them from real ones. Names and street addresses have no
such range, so Datadouble makes one: generated, pronounceable first names,
surnames and street names, none of which is on the public name lists
``scripts/vocabulary.py`` filters against. The files in ``data/`` are that
script's output; don't edit them by hand.

Each locale pack names its vocabulary. The ``us`` and ``gb`` packs share
:data:`ENGLISH_VOCABULARY`.
"""

from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib.resources import files


class Words(StrEnum):
    """A vocabulary's lists."""

    FIRST_NAMES = "first_names"
    SURNAMES = "surnames"
    STREETS = "streets"


@cache
def _words(directory: str, name: Words) -> tuple[str, ...]:
    path = files("datadouble.locales").joinpath(directory, f"{name}.txt")
    return tuple(path.read_text(encoding="utf-8").split())


@cache
def _folded(directory: str, name: Words) -> frozenset[str]:
    return frozenset(word.casefold() for word in _words(directory, name))


@dataclass(frozen=True)
class Vocabulary:
    """One set of fictional lists, in a directory beside this module."""

    directory: str

    def words(self, name: Words) -> tuple[str, ...]:
        """A list's words, capitalized, as fakes use them."""
        return _words(self.directory, name)

    def folded(self, name: Words) -> frozenset[str]:
        """A list's words, case-folded, as the scan compares them."""
        return _folded(self.directory, name)


ENGLISH_VOCABULARY = Vocabulary("data")
"""English-sounding words, filtered against US Census name lists and Faker's
name lists."""
