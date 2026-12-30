# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The ``gb`` locale pack: the United Kingdom.

Phone numbers follow the UK numbering plan: ``+44`` or a ``0`` trunk prefix,
then ten digits. Ofcom sets aside ranges of 1,000 numbers for drama, such as
``07700 900000`` to ``07700 900999`` for mobiles and ``020 7946 0000`` to
``020 7946 0999`` for London. The national identifier is the National
Insurance number (NINO), never issued with the prefix ``QQ``. International
Bank Account Numbers (IBANs) are found for every country that issues them,
since UK data holds European accounts too.
"""

import random
import re
import string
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

_NATIONAL = re.compile(r"[1-35789]\d{8,9}")
"""A national number: ten digits, or nine for a few areas and freephone numbers."""
_FICTIONAL = (
    "7700900",
    "2079460",
    "1134960",
    "1144960",
    "1154960",
    "1164960",
    "1174960",
    "1184960",
    "1214960",
    "1314960",
    "1414960",
    "1514960",
    "1614960",
    "1632960",
    "1914980",
    "2896496",
    "2920180",
    "3069990",
    "8081570",
    "9098790",
)
"""Ofcom's drama ranges, as the first seven digits of the national number."""
_NUMBER = re.compile(
    r"(?<![\w+(.-])(?<!\d[ -])"
    r"(?:\+44[ -]?(?:\(0\)[ -]?|0)?|0044[ -]?|\(0|0)"
    r"(?:\d\)?[ -]?){8,9}\d(?!\d)",
)
"""A UK number: ``+44`` (with an optional ``0`` or ``(0)``), ``0044`` or
``0``, then nine or ten digits, with optional spaces, dashes and parentheses
between them. It may not follow a letter, digit, dot or dash, or a digit and
a space, so it doesn't start inside a run of other numbers, such as
``202-555-0166 077`` or the groups of an IBAN."""
_SEPARATORS = frozenset(" -()")
_NINO = re.compile(
    r"(?<![A-Za-z0-9])([A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z])"
    r" ?\d{2} ?\d{2} ?\d{2} ?[A-D](?![A-Za-z0-9])",
)
"""A NINO, in capitals as HMRC writes it: lower case matches too much prose."""
_NINO_UNUSED = frozenset({"BG", "GB", "KN", "NK", "NT", "TN", "ZZ"})
_IBAN = re.compile(r"(?<![A-Za-z0-9])(?=([A-Za-z]{2}\d{2}(?:[ -]?[A-Za-z0-9]{1,4}){2,8}))")
"""Where an IBAN may start: a country, two check digits, then letters and
digits, in one run or in groups split by spaces or dashes. Matches overlap,
so an IBAN after another code is still seen."""
_IBAN_LENGTHS = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22,
    "BR": 29, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "DO": 28, "EE": 20,
    "EG": 29, "ES": 24, "FI": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18,
    "GR": 27, "GT": 28, "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IS": 26, "IT": 27, "JO": 30,
    "KW": 30, "KZ": 20, "LB": 28, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "MC": 27, "MD": 24,
    "ME": 22, "MK": 19, "MR": 27, "MT": 31, "MU": 30, "NL": 18, "NO": 15, "PK": 24, "PL": 28,
    "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "SA": 24, "SE": 24, "SI": 19, "SK": 24,
    "SM": 27, "TN": 24, "TR": 26, "UA": 29, "VG": 24, "XK": 20,
}  # fmt: skip
"""Each IBAN country's IBAN length, from the SWIFT IBAN registry."""
_IBAN_REMAINDER = 97


def _valid(national: str) -> bool:
    return _NATIONAL.fullmatch(national) is not None


def _fictional(national: str) -> bool:
    return national.startswith(_FICTIONAL)


def _in_text(value: str) -> list[Span]:
    """Where text holds formatted UK numbers outside the drama ranges.

    Like the ``us`` pack, an unformatted run of digits in text is not counted:
    it is as often an identifier.
    """
    real: list[Span] = []
    for found in _NUMBER.finditer(value):
        text = found[0]
        international = text.startswith(("+", "00"))
        if not international and not _SEPARATORS & set(text):
            continue
        digits = "".join(c for c in text if c.isdigit())
        if text.startswith("+"):
            national = PHONES.after_code(digits[len(PHONES.country_code) :])
        elif international:
            national = digits[len("00" + PHONES.country_code) :]
        else:
            national = digits.removeprefix(PHONES.trunk)
        if PHONES.real(national):
            real.append(found.span())
    return real


def _fake_phone(rng: random.Random) -> str:
    return f"+44 7700 900{rng.randrange(0, 1000):03d}"


PHONES = Phones(
    country_code="44",
    trunk="0",
    digits=10,
    valid=_valid,
    fictional=_fictional,
    in_text=_in_text,
    scrub=_NUMBER,
    fake=_fake_phone,
)


def _nino(value: str) -> Iterator[Span]:
    """Where ``value`` holds a NINO with a prefix HMRC issues."""
    return (m.span() for m in _NINO.finditer(value) if m[1].upper() not in _NINO_UNUSED)


def _fake_nino(rng: random.Random) -> str:
    digits = " ".join(f"{rng.randrange(0, 100):02d}" for _ in range(3))
    return f"QQ {digits} {rng.choice('ABCD')}"


def iban_check(country: str, bban: str) -> int:
    """The check digits a valid IBAN of ``country`` and ``bban`` has."""
    moved = bban + country + "00"
    number = int("".join(str(int(char, 36)) for char in moved))
    return _IBAN_REMAINDER + 1 - number % _IBAN_REMAINDER


def _iban(value: str) -> Iterator[Span]:
    """Where ``value`` holds an IBAN of a country's length and with valid check digits.

    In grouped form the IBAN ends where a group does, so words after it,
    such as ``EUR``, don't hide it.
    """
    for found in _IBAN.finditer(value):
        compact = ""
        end = found.start(1)
        for group in re.split(r"[ -]", found[1]):
            compact += group.upper()
            end += len(group)
            country = compact[:2]
            if _IBAN_LENGTHS.get(country) == len(compact):
                if iban_check(country, compact[4:]) == int(compact[2:4]):
                    yield found.start(1), end
                break
            end += 1


def _fake_iban(rng: random.Random) -> str:
    """A UK IBAN whose check digits are wrong on purpose, so no bank account has it."""
    bank = "".join(rng.choice(string.ascii_uppercase) for _ in range(4))
    bban = bank + "".join(rng.choice(string.digits) for _ in range(14))
    valid = iban_check("GB", bban)
    check = rng.choice([n for n in range(100) if n != valid])
    compact = f"GB{check:02d}{bban}"
    return " ".join(compact[i : i + 4] for i in range(0, len(compact), 4))


_SUFFIXES = (
    "Road",
    "Street",
    "Lane",
    "Close",
    "Avenue",
    "Drive",
    "Gardens",
    "Way",
    "Crescent",
    "Grove",
    "Place",
    "Court",
    "Mews",
    "Terrace",
    "Row",
)
"""The words fake UK street addresses end with."""
_ABBREVIATED = frozenset({"rd", "st", "ln", "cl", "ave", "dr", "gdns", "cres", "gr", "pl", "ct"})

GB = Pack(
    name="gb",
    country="United Kingdom",
    faker_locale="en_GB",
    phones=PHONES,
    cards=CARDS,
    national_id=NationalId(Detector.GB_NINO, _nino, _fake_nino),
    finders=((Detector.IBAN, _iban),),
    hints=ENGLISH,
    name_words=ENGLISH_NAME_WORDS,
    street_suffixes=_SUFFIXES,
    street_words=frozenset(s.lower() for s in _SUFFIXES) | _ABBREVIATED | ENGLISH_UNIT_WORDS,
    house_numbers=range(1, 300),
    vocabulary=ENGLISH_VOCABULARY,
    iban=_fake_iban,
)
