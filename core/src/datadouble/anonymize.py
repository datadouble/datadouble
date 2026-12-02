# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Replacement values for the strategies that work value by value.

Faker, hash, format-preserving, scrub and paths rules map each distinct
original value to a replacement here, in the Datadouble process; the engine adapter then applies
the mapping in one native update per table. Every replacement is keyed by the
run's anonymization key, so the same input gets the same output in every
table and every image group of a build, and nothing about the original can be
recovered without the key.

A faker value is seeded from the input after normalizing it for its kind, so
``Alice@Example.com`` and ``alice@example.com`` get the same fake email, and
``(217) 555-1234`` and ``2175551234`` the same fake phone number. The fake is
then shaped like the input: upper case for upper case, lower case for lower
case, and a ten-digit phone number keeps its layout.

Generated emails, URLs, phone numbers and IP addresses use reserved example
domains and documentation ranges, so the PII scan does not mistake them for
real data.
"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Iterable
from functools import partial
from typing import assert_never

from faker import Faker

from datadouble.catalog import ColumnKind
from datadouble.jsonpath import (
    DuplicateMemberError,
    Json,
    dumps,
    loads,
    number,
    parse_path,
    rewrite,
)
from datadouble.pii import detect
from datadouble.spec import (
    FakerKind,
    FakerRule,
    FormatPreservingRule,
    HashRule,
    NullRule,
    PathRule,
    PathsRule,
    ScrubKind,
    ScrubRule,
)

_MAX_ATTEMPTS = 100
_INT32_MAX = 2**31 - 1
_LUHN_CARRY = 9
_NANP_DIGITS = 10
_NANP_PREFIXED = 11
_PHONE_PUNCTUATION = frozenset("+()-. ")
_WHITESPACE = re.compile(r"\s+")
_CASEFOLDED = frozenset(
    {
        FakerKind.FIRST_NAME,
        FakerKind.LAST_NAME,
        FakerKind.NAME,
        FakerKind.USER_NAME,
        FakerKind.STREET_ADDRESS,
        FakerKind.CITY,
        FakerKind.POSTCODE,
        FakerKind.COMPANY,
    }
)
"""Kinds whose values are equal when they differ only in case and spacing."""
_CASED = _CASEFOLDED | {FakerKind.EMAIL}
"""Kinds whose fakes follow the input's case."""
_EMAIL_IN_TEXT = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+[.][A-Za-z]{2,}")
"""An email. The lookbehind starts a match only where a local part starts,
which keeps long runs of text without an ``@`` from taking quadratic time."""
_PHONE_IN_TEXT = re.compile(
    r"(?<![0-9])(?:[+]?1[-. ]?)?[(]?[2-9][0-9]{2}[)]?[-. ]?[0-9]{3}[-. ]?[0-9]{4}(?![0-9])"
)
"""A North American ten-digit number, after an optional ``1`` or ``+1``:
optional parentheses around the area code, and an optional ``-``, ``.`` or
space between the groups. Longer digit runs, such as twelve-digit
identifiers, are left alone."""
_SCRUBBED: tuple[tuple[ScrubKind, re.Pattern[str], FakerKind], ...] = (
    (ScrubKind.EMAIL, _EMAIL_IN_TEXT, FakerKind.EMAIL),
    (ScrubKind.PHONE_NUMBER, _PHONE_IN_TEXT, FakerKind.PHONE_NUMBER),
)
"""Emails come first, so the digits of an address are replaced with it."""


class AnonymizeError(Exception):
    """Replacement values that cannot be generated as the rules require."""


type ValueRule = FakerRule | HashRule | FormatPreservingRule | ScrubRule | PathsRule
"""Rules whose replacements are computed here, value by value."""


def new_key() -> bytes:
    """A random anonymization key, for runs whose spec does not supply one."""
    return secrets.token_bytes(32)


class Anonymizer:
    """Computes replacements under one anonymization key."""

    def __init__(self, key: bytes, locale: str = "en_US") -> None:
        """Use ``key`` for every replacement; ``locale`` picks Faker's data."""
        self._key = key
        self._faker = Faker(locale)

    def _digest(self, *parts: str) -> bytes:
        message = "\x1f".join(parts).encode()
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def _seed(self, *parts: str) -> int:
        return int.from_bytes(self._digest(*parts)[:8], "big")

    def fake(self, kind: FakerKind, value: str, attempt: int = 0) -> str:
        """A fake value of ``kind`` for ``value``; ``attempt`` varies it on collisions.

        Inputs that normalize alike get the same fake, shaped like each input.
        """
        generated = self._generate(kind, normalized(kind, value), attempt)
        return shaped(kind, value, generated)

    def _generate(self, kind: FakerKind, key: str, attempt: int) -> str:
        fake = self._faker
        fake.seed_instance(self._seed("faker", kind, str(attempt), key))
        generators: dict[FakerKind, Callable[[], str]] = {
            FakerKind.FIRST_NAME: fake.first_name,
            FakerKind.LAST_NAME: fake.last_name,
            FakerKind.NAME: fake.name,
            FakerKind.EMAIL: lambda: f"{fake.user_name()}@{fake.safe_domain_name()}",
            FakerKind.USER_NAME: fake.user_name,
            FakerKind.PHONE_NUMBER: lambda: (
                f"+1-{fake.random_int(200, 999)}-555-01{fake.random_int(0, 99):02d}"
            ),
            FakerKind.STREET_ADDRESS: fake.street_address,
            FakerKind.CITY: fake.city,
            FakerKind.POSTCODE: fake.postcode,
            FakerKind.COMPANY: fake.company,
            FakerKind.IPV4: lambda: f"192.0.2.{fake.random_int(1, 254)}",
            FakerKind.URL: lambda: f"https://{fake.safe_domain_name()}/{fake.slug()}",
            FakerKind.TEXT: lambda: fake.sentence(nb_words=8),
            FakerKind.DATE_OF_BIRTH: lambda: fake.date_of_birth(
                minimum_age=18, maximum_age=90
            ).isoformat(),
        }
        return generators[kind]()

    def hash(self, value: str, length: int, kind: ColumnKind, attempt: int = 0) -> str:
        """A keyed hash of ``value``: hex text, or a non-negative 32-bit integer."""
        digest = self._digest("hash", str(attempt), value)
        if kind is ColumnKind.INTEGER:
            return str(int.from_bytes(digest, "big") % _INT32_MAX)
        return digest.hex()[:length]

    def preserve_format(self, value: str, *, luhn: bool, attempt: int = 0) -> str:
        """Replace digits with digits and letters with letters of the same case."""
        stream = self._digest("format", str(attempt), value)
        while len(stream) < len(value):
            stream += hashlib.sha256(stream).digest()
        out: list[str] = []
        for char, byte in zip(value, stream, strict=False):
            if char.isascii() and char.isdigit():
                out.append(str(byte % 10))
            elif char.isascii() and char.isalpha():
                base = ord("a") if char.islower() else ord("A")
                out.append(chr(base + byte % 26))
            else:
                out.append(char)
        result = "".join(out)
        return _with_luhn_check(result) if luhn else result

    def replacement(self, rule: ValueRule, kind: ColumnKind, value: str, attempt: int) -> str:
        """The replacement ``rule`` gives ``value`` on a given attempt."""
        match rule:
            case FakerRule():
                return self.fake(rule.faker, value, attempt)
            case HashRule():
                return self.hash(value, rule.hash.length, kind, attempt)
            case FormatPreservingRule():
                luhn = rule.format_preserving.luhn
                return self.preserve_format(value, luhn=luhn, attempt=attempt)
            case ScrubRule():
                return self.scrub(rule.scrub, value)
            case PathsRule():
                return self.rewrite_json(rule, value)
            case _:
                assert_never(rule)

    def scrub(self, kinds: Iterable[ScrubKind], value: str) -> str:
        """``value`` with each email or phone number of ``kinds`` replaced by its fake."""
        wanted = frozenset(kinds)
        for kind, pattern, faker in _SCRUBBED:
            if kind in wanted:
                value = pattern.sub(partial(self._fake_match, faker), value)
        return value

    def _fake_match(self, kind: FakerKind, found: re.Match[str]) -> str:
        return self.fake(kind, found[0])

    def rewrite_json(self, rule: PathsRule, value: str) -> str:
        """``value`` with each path's values replaced; text that is not JSON stays as it is.

        A document no path changes keeps its exact text. One that changes is
        written with standard spacing, its numbers as they were.
        """
        try:
            document = loads(value)
        except DuplicateMemberError:
            message = (
                "a JSON document names the same member twice, so a path could miss one of "
                "its values; use null on the column, or clean the duplicates at the source"
            )
            raise AnonymizeError(message) from None
        except ValueError:
            return value
        before = dumps(document)
        after = dumps(self._rewrite_document(rule, document))
        return value if after == before else after

    def _rewrite_document(self, rule: PathsRule, document: Json) -> Json:
        for path, inner in rule.paths.items():
            document = rewrite(document, parse_path(path), partial(self._at, path, inner))
        return document

    def _at(self, path: str, rule: PathRule, found: Json) -> Json:
        """What ``rule`` makes of the value ``path`` found."""
        if isinstance(rule, NullRule):
            return None
        if found is None or isinstance(found, bool):
            return found
        if isinstance(rule, PathsRule):
            return self._nested(rule, found)
        if isinstance(found, dict | list):
            held = "an object" if isinstance(found, dict) else "an array"
            message = (
                f"JSON path {path} holds {held}; give a path to the values inside it, or use null"
            )
            raise AnonymizeError(message)
        if isinstance(found, str):
            return self._clean(rule, ColumnKind.TEXT, found)
        integer = isinstance(found, int)
        text = str(found) if isinstance(found, int) else found.text
        kind = ColumnKind.INTEGER if integer else ColumnKind.TEXT
        return number(self._clean(rule, kind, text), integer=integer)

    def _clean(self, rule: ValueRule, kind: ColumnKind, value: str) -> str:
        """The first replacement the PII scan passes, as ``mapping`` makes for hashes."""
        attempt = 0
        replacement = self.replacement(rule, kind, value, attempt)
        while isinstance(rule, HashRule) and detect(replacement):
            attempt += 1
            replacement = self.replacement(rule, kind, value, attempt)
        return replacement

    def _nested(self, rule: PathsRule, found: Json) -> Json:
        """A ``paths`` rule inside another: on a string holding JSON, or on an object or array."""
        if isinstance(found, str):
            return self.rewrite_json(rule, found)
        if isinstance(found, dict | list):
            return self._rewrite_document(rule, found)
        return found

    def mapping(
        self, rule: ValueRule, kind: ColumnKind, values: Iterable[str], *, unique: bool
    ) -> dict[str, str]:
        """Replacements for distinct ``values``; with ``unique``, no two share one."""
        result: dict[str, str] = {}
        taken: set[str] = set()
        for value in sorted(set(values)):
            for attempt in range(_MAX_ATTEMPTS):
                replacement = self.replacement(rule, kind, value, attempt)
                # A hash is meant to look like nothing; hex text can still hold a
                # digit run the PII scan reads as a card number, so try again.
                if isinstance(rule, HashRule) and detect(replacement):
                    continue
                if not unique or replacement not in taken:
                    break
            else:
                message = (
                    f"could not find a unique replacement after {_MAX_ATTEMPTS} attempts; "
                    "the rule produces too few distinct values for this column"
                )
                raise AnonymizeError(message)
            taken.add(replacement)
            result[value] = replacement
        return result


def normalized(kind: FakerKind, value: str) -> str:
    """The form of ``value`` a fake of ``kind`` is seeded from.

    Emails are trimmed and case-folded. Phone numbers keep their digits, less
    a leading North American ``1``. Names, addresses and companies are
    trimmed, case-folded and have their spacing collapsed. Other kinds use
    the value as it is.
    """
    if kind is FakerKind.EMAIL:
        return value.strip().casefold()
    if kind is FakerKind.PHONE_NUMBER:
        digits = _digits(value)
        if len(digits) == _NANP_PREFIXED and digits.startswith("1"):
            return digits[1:]
        return digits or value.strip().casefold()
    if kind in _CASEFOLDED:
        return _WHITESPACE.sub(" ", value.strip()).casefold()
    return value


def shaped(kind: FakerKind, value: str, fake: str) -> str:
    """``fake`` in the shape of ``value``: its case, and a phone number's layout."""
    if kind is FakerKind.PHONE_NUMBER:
        return _phone_layout(value, fake)
    if kind in _CASED:
        letters = [char for char in value if char.isalpha() and char.lower() != char.upper()]
        if letters and all(char.isupper() for char in letters):
            return fake.upper()
        if letters and all(char.islower() for char in letters):
            return fake.lower()
    return fake


def _digits(value: str) -> str:
    return "".join(char for char in value if char.isascii() and char.isdigit())


def _phone_layout(value: str, fake: str) -> str:
    """The fake's ten digits in the input's places, when the input is only a phone number.

    The input must have ten digits, or 1 and ten, and nothing but ``+``,
    parentheses, ``-``, ``.`` and spaces between them. Anything else, such as
    a name beside the number, gets the generated fake whole.
    """
    if any(
        not (char.isascii() and char.isdigit()) and char not in _PHONE_PUNCTUATION for char in value
    ):
        return fake
    digits = _digits(value)
    if len(digits) == _NANP_PREFIXED and digits.startswith("1"):
        skip = 1
    elif len(digits) == _NANP_DIGITS:
        skip = 0
    else:
        return fake
    replacements = iter(_digits(fake)[-_NANP_DIGITS:])
    out: list[str] = []
    for char in value:
        if char.isascii() and char.isdigit():
            if skip:
                skip -= 1
                out.append(char)
            else:
                out.append(next(replacements))
        else:
            out.append(char)
    return "".join(out)


def _with_luhn_check(digits_and_more: str) -> str:
    """Set the last digit so the digits pass the Luhn check, as card numbers do."""
    positions = [i for i, c in enumerate(digits_and_more) if c.isascii() and c.isdigit()]
    if not positions:
        return digits_and_more
    digits = [int(digits_and_more[i]) for i in positions[:-1]]
    total = 0
    for index, digit in enumerate(reversed(digits)):
        doubled = digit * 2 if index % 2 == 0 else digit
        total += doubled - _LUHN_CARRY if doubled > _LUHN_CARRY else doubled
    check = (10 - total % 10) % 10
    chars = list(digits_and_more)
    chars[positions[-1]] = str(check)
    return "".join(chars)
