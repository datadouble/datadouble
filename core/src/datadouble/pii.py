# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Detectors for personal data that may have survived anonymization.

The PII scan reads text values from a restored golden image and flags any that
look like personal data. Values in reserved example domains and documentation
ranges, which the anonymizer generates, are not flagged. A value that is a JSON
object or array is parsed, and each value inside it is checked under its JSON
path, along with JSON strings that hold JSON themselves. A spec can allow
values on purpose with ``LIKE`` patterns per column or per JSON path.
"""

import ipaddress
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from enum import StrEnum

from pydantic import JsonValue

from datadouble.jsonpath import Element, Member, Path, Step, parse_path


class Detector(StrEnum):
    """Kinds of personal data the scan looks for."""

    EMAIL = "email"
    PAYMENT_CARD = "payment-card"
    US_SSN = "us-ssn"
    PHONE = "phone"
    IP_ADDRESS = "ip-address"
    PERSONAL_NAME = "personal-name"
    STREET_ADDRESS = "street-address"
    POSTCODE = "postcode"
    DATE_OF_BIRTH = "date-of-birth"
    POSSIBLE_PHONE = "possible-phone"


WARNINGS = frozenset(
    {
        Detector.PERSONAL_NAME,
        Detector.STREET_ADDRESS,
        Detector.POSTCODE,
        Detector.DATE_OF_BIRTH,
        Detector.POSSIBLE_PHONE,
    }
)
"""Kinds that warn rather than fail. Names, addresses, postcodes and dates of
birth are found by a JSON key's name, and the anonymizer's own fake values
look the same. A possible phone is ten bare digits in a field not named for a
phone, which is as often an identifier."""


_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
_RESERVED_SUFFIXES = (".example", ".test", ".invalid", ".localhost")
_CARD = re.compile(
    r"(?<![\w-])(?:\d{15,16}|\d{4}([ -])\d{4}\1\d{4}\1\d{4}|\d{4}([ -])\d{6}\2\d{5})"
    r"(?![\w-])"
)
_SSN = re.compile(r"(?<!\d)(\d{3})-(\d{2})-(\d{4})(?!\d)")
_PHONE = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)\s?|\d{3}[ .-])\d{3}[ .-]\d{4}(?!\d)"
)
_FICTIONAL_PHONE = re.compile(r"555[ .-]01\d\d$")
_E164 = re.compile(r"\+[1-9]\d{9,14}")
_BARE_NANP = re.compile(r"(?:\+?1)?[2-9]\d{2}([2-9]\d{2})(\d{4})")
_IPV4 = re.compile(r"(?<![\w.])(?<!\w/)\d{1,3}(?:\.\d{1,3}){3}(?!\w|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])[0-9A-Fa-f.]*:[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*(?![\w:])")
_LUHN_CARRY = 9
_SSN_INVALID_AREA = ("000", "666")


def _reserved_domain(domain: str) -> bool:
    domain = domain.lower()
    return (
        domain in _RESERVED_DOMAINS
        or any(domain.endswith("." + reserved) for reserved in _RESERVED_DOMAINS)
        or domain.endswith(_RESERVED_SUFFIXES)
    )


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > _LUHN_CARRY:
                digit -= _LUHN_CARRY
        total += digit
    return total % 10 == 0


_BRANDS: tuple[tuple[tuple[tuple[str, str], ...], range], ...] = (
    ((("4", "4"),), range(16, 17)),  # Visa
    ((("51", "55"), ("2221", "2720")), range(16, 17)),  # Mastercard
    ((("34", "34"), ("37", "37")), range(15, 16)),  # American Express
    ((("6011", "6011"), ("644", "649"), ("65", "65")), range(16, 17)),  # Discover
    ((("3528", "3589"),), range(16, 17)),  # JCB
    ((("36", "36"), ("38", "38"), ("300", "305")), range(16, 17)),  # Diners Club
)
"""Card brands' number prefixes, as ranges, and the 15- or 16-digit lengths counted.

Brands also issue 13-, 14- and 17- to 19-digit numbers, but those lengths are
rare or regional, and long numeric IDs share them; the scan leaves them to
locale packs (#188).
"""


def _brand(digits: str) -> bool:
    """Whether ``digits`` start with a card brand's prefix and have a length it issues."""
    return any(
        len(digits) in lengths and any(low <= digits[: len(low)] <= high for low, high in prefixes)
        for prefixes, lengths in _BRANDS
    )


def _card(match: str) -> bool:
    digits = re.sub(r"[ -]", "", match)
    return len(set(digits)) > 1 and _brand(digits) and _luhn(digits)


def _ssn(area: str, group: str, serial: str) -> bool:
    return (
        area not in _SSN_INVALID_AREA
        and not area.startswith("9")
        and group != "00"
        and serial != "0000"
    )


def _public_ip(text: str) -> bool:
    if not any(char.isdigit() for char in text):
        return False  # Hex words such as ``cafe::``.
    try:
        address = ipaddress.ip_address(text.rstrip("."))
    except ValueError:
        return False
    return address.is_global and not address.is_multicast


def _phone(value: str) -> bool:
    """Whether the whole of ``value`` is an E.164 number outside the fictional range."""
    value = value.strip()
    if not _E164.fullmatch(value):
        return False
    nanp = _BARE_NANP.fullmatch(value)
    if nanp is None:
        return not value.startswith("+1")  # +1 numbers must be valid NANP.
    return not _fictional(*nanp.groups())


def _fictional(exchange: str, line: str) -> bool:
    return exchange == "555" and line.startswith("01")


def _bare_phone(value: str) -> bool:
    """Whether the whole of ``value`` is an unformatted NANP number, not fictional."""
    nanp = _BARE_NANP.fullmatch(value.strip())
    return nanp is not None and not _fictional(*nanp.groups())


def detect(value: str) -> tuple[Detector, ...]:
    """Every kind of personal data ``value`` appears to contain."""
    found: list[Detector] = []
    if any(not _reserved_domain(m[1]) for m in _EMAIL.finditer(value)):
        found.append(Detector.EMAIL)
    if any(_card(m[0]) for m in _CARD.finditer(value)):
        found.append(Detector.PAYMENT_CARD)
    if any(_ssn(*m.groups()) for m in _SSN.finditer(value)):
        found.append(Detector.US_SSN)
    if _phone(value) or any(not _FICTIONAL_PHONE.search(m[0]) for m in _PHONE.finditer(value)):
        found.append(Detector.PHONE)
    if any(_public_ip(m[0]) for m in (*_IPV4.finditer(value), *_IPV6.finditer(value))):
        found.append(Detector.IP_ADDRESS)
    return tuple(found)


# Field names. A column or JSON key is split into lowercase words, so that
# ``firstName``, ``first_name`` and ``First-Name`` all read as ``first name``.

_PHONE_WORDS = frozenset(
    {"phone", "phones", "telephone", "tel", "mobile", "cellphone", "fax", "sms", "msisdn"}
)
_PERSON_WORDS = frozenset(
    {
        "person",
        "people",
        "contact",
        "customer",
        "user",
        "lead",
        "patient",
        "consumer",
        "member",
        "client",
        "employee",
        "staff",
        "owner",
        "author",
        "reviewer",
        "guest",
        "recipient",
        "sender",
        "applicant",
        "student",
        "subscriber",
    }
)
_NAMES = frozenset(
    {
        "firstname",
        "lastname",
        "middlename",
        "fullname",
        "givenname",
        "familyname",
        "surname",
        "forename",
        "maidenname",
        "fname",
        "lname",
    }
)
_KEYS: Mapping[Detector, frozenset[str]] = {
    Detector.STREET_ADDRESS: frozenset(
        {
            "address",
            "street",
            "streetaddress",
            "address1",
            "address2",
            "addressline1",
            "addressline2",
            "street1",
            "street2",
            "homeaddress",
            "mailingaddress",
            "postaladdress",
            "billingaddress",
            "shippingaddress",
        }
    ),
    Detector.POSTCODE: frozenset({"zip", "zipcode", "postcode", "postalcode"}),
    Detector.DATE_OF_BIRTH: frozenset({"dob", "birthdate", "dateofbirth", "birthday"}),
}
_PLACEHOLDERS = frozenset(
    {
        "n/a",
        "na",
        "none",
        "null",
        "nil",
        "unknown",
        "redacted",
        "removed",
        "anonymous",
        "anonymized",
        "hidden",
        "masked",
        "test",
        "tbd",
    }
)


def _words(name: str) -> tuple[str, ...]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return tuple(word for word in re.split(r"[^a-z0-9]+", spaced.lower()) if word)


def phone_field(name: str) -> bool:
    """Whether a column or JSON key's name says it holds a phone number."""
    words = _words(name)
    return any(word in _PHONE_WORDS for word in words) or "phonenumber" in "".join(words)


def _person_word(word: str) -> bool:
    return word in _PERSON_WORDS or word.removesuffix("s") in _PERSON_WORDS


def person_field(name: str) -> bool:
    """Whether a table, column or JSON key's name says it is about people."""
    return any(_person_word(word) for word in _words(name))


def _personal_key(name: str) -> bool:
    """Whether a key's own name says it holds personal data, so its siblings do too."""
    words = _words(name)
    return (
        "email" in words
        or phone_field(name)
        or "".join(words) in _NAMES
        or _key_based(name, person=False) is not None
    )


def _key_based(key: str, *, person: bool) -> Detector | None:
    """The kind a JSON key names. A bare ``name`` is a person's only with ``person``."""
    words = _words(key)
    joined = "".join(words)
    if joined in _NAMES or (
        len(words) > 1 and words[-1] == "name" and all(_person_word(w) for w in words[:-1])
    ):
        return Detector.PERSONAL_NAME
    if joined == "name":
        return Detector.PERSONAL_NAME if person else None
    return next((kind for kind, names in _KEYS.items() if joined in names), None)


def _real(value: str) -> bool:
    """Whether ``value`` is more than a placeholder: two or more distinct letters or digits."""
    value = value.strip().lower()
    return value not in _PLACEHOLDERS and len({c for c in value if c.isalnum()}) > 1


def detect_field(name: str, value: str) -> tuple[Detector, ...]:
    """What ``value`` appears to contain, given the field whose whole value it is.

    Beyond :func:`detect`, a whole value that is an unformatted NANP number is
    a phone number in a field named for a phone, and a possible phone, which
    warns, in any other field.
    """
    found = detect(value)
    if Detector.PHONE not in found and _bare_phone(value):
        found = (*found, Detector.PHONE if phone_field(name) else Detector.POSSIBLE_PHONE)
    return found


# JSON documents.

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_ITEM = "[*]"
_ANY = "*"
REPEATS = 10
"""Documents a key must appear in before a path names it."""
REPEATS_SHARE = 0.01
"""The share of a column's documents a key must also appear in."""
_KEY_LIMIT = 200_000

type Findings = Counter[tuple[str, Detector]]
"""Values flagged, by JSON path (empty for a whole value) and kind."""

type Allowed = Mapping[tuple[str, Detector | None], Iterable[re.Pattern[str]]]
"""Allow patterns by JSON path (empty for whole values) and the kind they
excuse (None for every kind)."""

EVERY = frozenset(Detector)

type _Path = tuple[str, ...]
"""A path as the report will name it: keys, ``*`` for a key that may not be
named, and ``[*]`` for any element."""

type _Where = tuple[str | tuple[int, int], ...]
"""A value's exact place in its document: each key, and each element's
position and its array's length, for matching allow paths."""


def _document(text: str) -> JsonValue:
    """The JSON object or array ``text`` holds, or None."""
    if not text.lstrip().startswith(("{", "[")):
        return None
    try:
        parsed: JsonValue = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict | list) else None


def _covers(pattern: Path, where: _Where) -> bool:
    """Whether an allow path, in ``paths`` rule syntax, names a value's place."""
    return len(pattern) == len(where) and all(
        _step(step, place) for step, place in zip(pattern, where, strict=True)
    )


def _step(step: Step, place: str | tuple[int, int]) -> bool:
    if isinstance(step, Member):
        return place == step.name
    if isinstance(step, Element):
        if not isinstance(place, tuple):
            return False
        index, length = place
        return index == (step.position if step.position >= 0 else length + step.position)
    return True  # Every member or element.


class ColumnScan:
    """The PII scan of one column's values, with findings by JSON path.

    A path names a key only when the key repeats: it appears in at least
    ``REPEATS`` of the column's documents and in ``REPEATS_SHARE`` of them.
    Any other key, such as a map keyed by user names, is ``*``, so the report
    never repeats data that was used as a key. Keys are counted as values are
    added, and paths are named at the end.
    """

    def __init__(self, table: str, column: str, allow: Allowed) -> None:
        """Scan values of ``table.column``, accepting ``allow``'s patterns."""
        self.column = column
        self.people = person_field(table) or person_field(column)
        self.whole = [
            (_excuses(kind), list(patterns)) for (path, kind), patterns in allow.items() if not path
        ]
        self.allow = [
            (parse_path(path), _excuses(kind), list(patterns))
            for (path, kind), patterns in allow.items()
            if path
        ]
        self.documents = 0
        self.keys: Counter[str] = Counter()
        self.found: Counter[tuple[_Path | None, Detector]] = Counter()

    def add(self, value: str) -> None:
        """Check one value.

        A whole value that an empty-path pattern for every kind matches is
        accepted as it is; one for a kind excuses that kind anywhere in it.
        """
        excused = frozenset(
            kind for kinds, patterns in self.whole if allowed(value, patterns) for kind in kinds
        )
        if excused == EVERY:
            return
        document = _document(value)
        if document is not None:
            walk = _Walk(self, excused)
            try:
                walk.node(document, (), (), self.column, person=self.people)
            except RecursionError:
                pass  # Too deep to walk: check it as one string instead.
            else:
                self.documents += 1
                self.keys.update(walk.keys)
                self.found.update(walk.found)
                if len(self.keys) > _KEY_LIMIT:
                    # Keys seen once can't repeat enough to name; dropping them only hides more.
                    self.keys = Counter({k: n for k, n in self.keys.items() if n > 1})
                return
        found = detect_field(self.column, value)
        self.found.update((None, kind) for kind in found if kind not in excused)

    def excused(self, value: str, where: _Where) -> frozenset[Detector]:
        """The kinds that allow patterns for the place ``where`` excuse in ``value``."""
        return frozenset(
            kind
            for pattern, kinds, patterns in self.allow
            if _covers(pattern, where) and allowed(value, patterns)
            for kind in kinds
        )

    def findings(self) -> Findings:
        """Counts by named path and kind."""
        named: Findings = Counter()
        for (path, kind), count in self.found.items():
            named[("" if path is None else self.name(path), kind)] += count
        return named

    def name(self, path: _Path) -> str:
        """A walked path as the report names it."""
        floor = max(REPEATS, REPEATS_SHARE * self.documents)
        return "$" + "".join(
            _ITEM
            if segment == _ITEM
            else f".{segment}"
            if segment != _ANY and self.keys[segment] >= floor
            else ".*"
            for segment in path
        )


class _Walk:
    """One document's walk: the keys it holds and what it appears to contain."""

    def __init__(self, scan: ColumnScan, excused: frozenset[Detector]) -> None:
        self.scan = scan
        self.excused = excused
        """Kinds a column-level pattern excuses throughout the document."""
        self.keys: set[str] = set()
        self.found: Counter[tuple[_Path | None, Detector]] = Counter()

    def record(self, path: _Path, kinds: Iterable[Detector], excused: frozenset[Detector]) -> None:
        self.found.update((path, k) for k in kinds if k not in excused and k not in self.excused)

    def node(self, node: JsonValue, path: _Path, where: _Where, key: str, *, person: bool) -> None:
        if isinstance(node, dict):
            self.members(node, path, where, key)
        elif isinstance(node, list):
            for position, child in enumerate(node):
                place = (position, len(node))
                self.node(child, (*path, _ITEM), (*where, place), key, person=person)
        elif isinstance(node, str):
            self.text(node, path, where, key, person=person)
        elif isinstance(node, int) and not isinstance(node, bool):
            text = str(node)
            self.record(path, _number(key, text), self.scan.excused(text, where))

    def members(self, node: dict[str, JsonValue], path: _Path, where: _Where, key: str) -> None:
        """An object's members. A key a detector flags, or that is no identifier, is ``*``."""
        person = self.scan.people or person_field(key) or any(_personal_key(k) for k in node)
        for member, child in node.items():
            flagged = detect(member)
            plain = _IDENTIFIER.fullmatch(member) is not None and not flagged
            if plain:
                self.keys.add(member)
            inner, place = (*path, member if plain else _ANY), (*where, member)
            if flagged:
                self.record(inner, flagged, self.scan.excused(member, place))
            self.node(child, inner, place, member, person=person)

    def text(self, value: str, path: _Path, where: _Where, key: str, *, person: bool) -> None:
        """A JSON string: a document of its own, or a value to check."""
        excused = self.scan.excused(value, where)
        if excused == EVERY:
            return
        document = _document(value)
        if document is not None:
            self.node(document, path, where, key, person=person)
            return
        found = detect_field(key, value)
        kind = _key_based(key, person=person)
        if kind is not None and _real(value):
            found = (*found, kind)
        self.record(path, found, excused)


def _excuses(kind: Detector | None) -> frozenset[Detector]:
    return EVERY if kind is None else frozenset({kind})


def _number(key: str, text: str) -> tuple[Detector, ...]:
    """A JSON integer: a phone number as a whole value, or a postcode by its key."""
    if _bare_phone(text):
        return (Detector.PHONE if phone_field(key) else Detector.POSSIBLE_PHONE,)
    if _key_based(key, person=False) is Detector.POSTCODE and _real(text):
        return (Detector.POSTCODE,)
    return ()


def like_pattern(pattern: str) -> re.Pattern[str]:
    r"""Compile a SQL ``LIKE`` pattern (``%``, ``_``, ``\`` escapes) to a regex."""
    out: list[str] = []
    chars = iter(pattern)
    for char in chars:
        if char == "\\":
            out.append(re.escape(next(chars, "\\")))
        elif char == "%":
            out.append(".*")
        elif char == "_":
            out.append(".")
        else:
            out.append(re.escape(char))
    return re.compile("".join(out), re.DOTALL)


def allowed(value: str, patterns: Iterable[re.Pattern[str]]) -> bool:
    """Whether ``value`` matches one of a column's allow patterns."""
    return any(pattern.fullmatch(value) for pattern in patterns)
