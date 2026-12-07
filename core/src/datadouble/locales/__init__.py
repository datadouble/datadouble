# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Locale packs: what the PII scan and the fakers know about each country's data.

Personal data looks different from country to country. A UK mobile number,
a German IBAN and a US Social Security number each have their own shape, and
so do the ranges set aside for fiction that fakes are drawn from. A spec names
the packs for the countries its data comes from, in
``verify.pii_scan.locales``; the scan runs every pack named, and ``faker``
rules draw from the first unless a rule names another.

A pack is data and small detector functions (:class:`Pack`). Adding one means
adding a module beside ``us`` and ``gb``, a member of :class:`Locale`, and an
entry in ``PACKS``.
"""

from collections.abc import Iterable, Mapping

from datadouble.locales.base import (
    CARDS,
    ENGLISH,
    CardBrand,
    Detector,
    Finder,
    Hints,
    NationalId,
    Pack,
    Phones,
    Span,
    fake_card,
    luhn,
    luhn_check_digit,
)
from datadouble.locales.gb import GB
from datadouble.locales.us import US
from datadouble.spec import Locale

PACKS: Mapping[Locale, Pack] = {Locale.US: US, Locale.GB: GB}


def packs(locales: Iterable[Locale]) -> tuple[Pack, ...]:
    """The packs named, in order."""
    return tuple(PACKS[locale] for locale in locales)


__all__ = [
    "CARDS",
    "ENGLISH",
    "PACKS",
    "CardBrand",
    "Detector",
    "Finder",
    "Hints",
    "Locale",
    "NationalId",
    "Pack",
    "Phones",
    "Span",
    "fake_card",
    "luhn",
    "luhn_check_digit",
    "packs",
]
