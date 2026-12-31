# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``us`` locale pack: the United States.

Phone numbers follow the North American Numbering Plan (NANP), whose
``555-0100`` to ``555-0199`` lines are fictional in every area code. The
national identifier is the Social Security number (SSN), which is never
issued with area number ``000``.
"""

import random
import re
from collections.abc import Iterator

from datadouble.locales.base import (
    CARDS,
    ENGLISH,
    ENGLISH_NAME_WORDS,
    ENGLISH_UNIT_WORDS,
    Detector,
    NationalId,
    Pack,
    Phones,
    Span,
)
from datadouble.locales.vocabulary import ENGLISH_VOCABULARY

_NATIONAL = re.compile(r"[2-9]\d{2}[2-9]\d{6}")
_FORMATTED = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)\s?|\d{3}[ .-])\d{3}[ .-]\d{4}(?!\d)"
)
_FORMATTED_FICTIONAL = re.compile(r"555[ .-]01\d\d$")
_SCRUB = re.compile(
    r"(?<![0-9])(?:[+]?1[-. ]?)?[(]?[2-9][0-9]{2}[)]?[-. ]?[0-9]{3}[-. ]?[0-9]{4}(?![0-9])"
)
"""A ten-digit number, after an optional ``1`` or ``+1``: optional
parentheses around the area code, and an optional ``-``, ``.`` or space
between the groups. Longer digit runs, such as twelve-digit identifiers, are
left alone."""
_SSN = re.compile(r"(?<!\d)(\d{3})-(\d{2})-(\d{4})(?!\d)")
_SSN_INVALID_AREA = ("000", "666")


def _valid(national: str) -> bool:
    return _NATIONAL.fullmatch(national) is not None


def _fictional(national: str) -> bool:
    return national[3:6] == "555" and national[6:8] == "01"


def _in_text(value: str) -> list[Span]:
    return [m.span() for m in _FORMATTED.finditer(value) if not _FORMATTED_FICTIONAL.search(m[0])]


def _fake_phone(rng: random.Random) -> str:
    return f"+1-{rng.randrange(200, 1000)}-555-01{rng.randrange(0, 100):02d}"


def _ssn(value: str) -> Iterator[Span]:
    """Where ``value`` holds an SSN in the ranges the SSA issues."""
    for found in _SSN.finditer(value):
        area, group, serial = found.groups()
        if (
            area not in _SSN_INVALID_AREA
            and not area.startswith("9")
            and group != "00"
            and serial != "0000"
        ):
            yield found.span()


def _fake_ssn(rng: random.Random) -> str:
    return f"000-{rng.randrange(1, 100):02d}-{rng.randrange(1, 10000):04d}"


_SUFFIXES = {
    "St": "street",
    "Ave": "avenue",
    "Rd": "road",
    "Blvd": "boulevard",
    "Ln": "lane",
    "Dr": "drive",
    "Ct": "court",
    "Pl": "place",
    "Ter": "terrace",
    "Cir": "circle",
    "Pkwy": "parkway",
    "Way": "way",
}
"""Street suffixes as fakes abbreviate them, and their full words."""

US = Pack(
    name="us",
    country="United States",
    faker_locale="en_US",
    phones=Phones(
        country_code="1",
        trunk="",
        digits=10,
        valid=_valid,
        fictional=_fictional,
        in_text=_in_text,
        scrub=_SCRUB,
        fake=_fake_phone,
    ),
    cards=CARDS,
    national_id=NationalId(Detector.US_SSN, _ssn, _fake_ssn),
    finders=(),
    hints=ENGLISH,
    name_words=ENGLISH_NAME_WORDS,
    street_suffixes=tuple(_SUFFIXES),
    street_words=frozenset(w.lower() for pair in _SUFFIXES.items() for w in pair)
    | ENGLISH_UNIT_WORDS,
    house_numbers=range(1, 10000),
    vocabulary=ENGLISH_VOCABULARY,
)
