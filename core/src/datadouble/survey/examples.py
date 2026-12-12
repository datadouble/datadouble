# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Checking a judge's synthetic example against the values sampled for its subject.

The judge is told to invent every part of an example and copy nothing from
the rows it reads. :func:`too_close` checks that it did, before the example
leaves the session: it compares the example with each value sampled from
the subject, by a rule for the kind of value the example explains.

- **Every kind:** the example may not be a sampled value, ignoring case
  and runs of spaces.
- **Names** (``person``): nor within a small edit distance of one, a
  quarter of the longer one's length.
- **Emails:** nor at a domain a sampled address uses, unless the domain is
  one reserved for examples, such as ``example.com`` or a ``.test`` name.
- **Phone numbers, national IDs and payment cards:** nor share a run of
  digits with a sampled value longer than half the example's digits, when
  that is at least four.

The comparison runs inside the boundary, and says only whether the example
passed. Nothing here logs or returns a value.
"""

import re
from collections.abc import Iterable
from typing import Final

from datadouble.classify import Judged

NAME_DISTANCE: Final = 4
"""A name is too close when its edit distance is at most the longer one's length over this."""
DIGIT_RUN: Final = 4
"""The fewest digits a shared run must have to count."""
RESERVED_DOMAINS: Final = frozenset({"example.com", "example.net", "example.org"})
"""Domains reserved for examples (RFC 2606), which never identify anyone."""
RESERVED_SUFFIXES: Final = (".example", ".test", ".invalid", ".localhost")
"""Top-level names reserved for examples and tests (RFC 2606)."""
_DIGITED: Final = frozenset({Judged.PHONE_NUMBER, Judged.NATIONAL_ID, Judged.PAYMENT_CARD})
_SPACES = re.compile(r"\s+")


def _normal(text: str) -> str:
    return _SPACES.sub(" ", text).strip().casefold()


def _distance(left: str, right: str, most: int) -> int:
    """The edit distance between two strings, or ``most + 1`` once it must exceed ``most``."""
    if abs(len(left) - len(right)) > most:
        return most + 1
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        if min(current) > most:
            return most + 1
        previous = current
    return previous[-1]


def _near_name(example: str, value: str) -> bool:
    most = max(len(example), len(value)) // NAME_DISTANCE
    return _distance(example, value, most) <= most


def _domain(text: str) -> str | None:
    local, at, domain = text.rpartition("@")
    return domain.strip().casefold().rstrip(".") if at and local and domain.strip() else None


def _reserved(domain: str) -> bool:
    return (
        domain in RESERVED_DOMAINS
        or any(domain.endswith(f".{name}") for name in RESERVED_DOMAINS)
        or domain.endswith(RESERVED_SUFFIXES)
    )


def _digits(text: str) -> str:
    return "".join(character for character in text if character.isdigit())


def _longest_run(left: str, right: str) -> int:
    """The length of the longest run of characters the two strings share."""
    best = 0
    previous = [0] * (len(right) + 1)
    for a in left:
        current = [0]
        for j, b in enumerate(right, 1):
            run = previous[j - 1] + 1 if a == b else 0
            current.append(run)
            best = max(best, run)
        previous = current
    return best


def too_close(kind: Judged, example: str, sampled: Iterable[str]) -> bool:
    """Whether ``example`` is too close to any of the ``sampled`` values to leave the session."""
    mine = _normal(example)
    domain = _domain(mine) if kind is Judged.EMAIL else None
    digits = _digits(mine) if kind in _DIGITED else ""
    shared = max(len(digits) // 2 + 1, DIGIT_RUN)
    for value in sampled:
        theirs = _normal(value)
        if theirs == mine:
            return True
        if kind is Judged.PERSON and _near_name(mine, theirs):
            return True
        if domain is not None and not _reserved(domain) and _domain(theirs) == domain:
            return True
        if len(digits) >= shared and _longest_run(digits, _digits(theirs)) >= shared:
            return True
    return False
