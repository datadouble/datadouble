# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Detectors for personal data that may have survived anonymization.

The PII scan reads text values from a restored golden image and flags any that
look like personal data. Values in reserved example domains and documentation
ranges, which the anonymizer generates, are not flagged. A value that is a JSON
object or array is parsed, and each value inside it is checked under its JSON
path, along with JSON strings that hold JSON themselves. A spec can allow
values on purpose with ``LIKE`` patterns per column or per JSON path.

What a phone number, a card number or a national identifier looks like
depends on the country, so those detectors come from the locale packs the
spec names (:mod:`datadouble.locales`).
"""

import ipaddress
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from functools import reduce

from pydantic import JsonValue

from datadouble.jsonpath import Element, Member, Path, Step, parse_path
from datadouble.locales import CardBrand, Detector, Finder, Hints, Pack, Phones, Span, luhn
from datadouble.locales.vocabulary import Words

WARNINGS = frozenset({Detector.POSTCODE, Detector.DATE_OF_BIRTH, Detector.POSSIBLE_PHONE})
"""Kinds that warn rather than fail. Postcodes and dates of birth are found by
a JSON key's name, and have no fictional range, so the anonymizer's own fakes
look the same. A possible phone is bare digits in a field not named for a
phone, which is as often an identifier."""


EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
"""An email, its domain the first group: any dotted domain, so the scan and the
``scrub`` rule that replaces emails in text agree on what one is. The
lookbehind starts a match only where a local part starts, which keeps long
runs of text without an ``@`` from taking quadratic time."""
_RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
_RESERVED_SUFFIXES = (".example", ".test", ".invalid", ".localhost")
_E164 = re.compile(r"\+[1-9]\d{9,14}")
_IPV4 = re.compile(r"(?<![\w.])(?<!\w/)\d{1,3}(?:\.\d{1,3}){3}(?!\w|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])[0-9A-Fa-f.]*:[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*(?![\w:])")
_TOKEN = re.compile(r"[^\W_]+")


def _reserved_domain(domain: str) -> bool:
    domain = domain.lower()
    return (
        domain in _RESERVED_DOMAINS
        or any(domain.endswith("." + reserved) for reserved in _RESERVED_DOMAINS)
        or domain.endswith(_RESERVED_SUFFIXES)
    )


_URL = re.compile(r"https?://([^/\s:?#]+)\S*")


def _reserved(value: str) -> bool:
    """Whether the whole of ``value`` is an email or URL in a reserved domain."""
    found = EMAIL.fullmatch(value) or _URL.fullmatch(value)
    return found is not None and _reserved_domain(found[1])


def _public_ip(text: str) -> bool:
    if not any(char.isdigit() for char in text):
        return False  # Hex words such as ``cafe::``.
    try:
        address = ipaddress.ip_address(text.rstrip("."))
    except ValueError:
        return False
    return address.is_global and not address.is_multicast


def _card_pattern(brands: Iterable[CardBrand]) -> re.Pattern[str]:
    """Runs of digits at the brands' lengths, bare or in their printed groups."""
    brands = tuple(brands)
    lengths = sorted({n for brand in brands for n in brand.lengths}, reverse=True)
    layouts = sorted({layout for brand in brands for layout in brand.layouts}, reverse=True)
    parts = [rf"\d{{{n}}}" for n in lengths]
    for index, (first, *rest) in enumerate(layouts):
        separator = f"s{index}"
        groups = f"(?P={separator})".join(rf"\d{{{n}}}" for n in rest)
        parts.append(rf"\d{{{first}}}(?P<{separator}>[ -]){groups}")
    return re.compile(r"(?<![\w-])(?:" + "|".join(parts) + r")(?![\w-])")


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


def _real(value: str) -> bool:
    """Whether ``value`` is more than a placeholder: two or more distinct letters or digits."""
    value = value.strip().lower()
    return value not in _PLACEHOLDERS and len({c for c in value if c.isalnum()}) > 1


class Detectors:
    """The scan's detectors, with the locale packs a spec names.

    Emails and IP addresses look the same everywhere. Phone numbers, card
    lengths, national identifiers and the words field names use come from
    the packs. A whole value in E.164 form, such as ``+442079460958``, is a
    phone number unless the pack for its country code says it is not
    assigned or is fictional; with no pack for its country, it always is.
    """

    def __init__(self, chosen: Iterable[Pack]) -> None:
        """Detect with the packs ``chosen``."""
        chosen = tuple(chosen)
        self.hints = reduce(Hints.__or__, (pack.hints for pack in chosen))
        self.cards = tuple(dict.fromkeys(brand for pack in chosen for brand in pack.cards))
        self._card = _card_pattern(self.cards)
        self.phones = tuple(pack.phones for pack in chosen)
        finders: dict[Detector, list[Finder]] = {}
        for pack in chosen:
            for kind, finder in pack.identifiers:
                finders.setdefault(kind, []).append(finder)
        self._finders = finders
        self._name_words = frozenset(
            word
            for pack in chosen
            for words in (
                pack.vocabulary.folded(Words.FIRST_NAMES),
                pack.vocabulary.folded(Words.SURNAMES),
                pack.name_words,
            )
            for word in words
        )
        self._street_words = frozenset(
            word
            for pack in chosen
            for words in (pack.vocabulary.folded(Words.STREETS), pack.street_words)
            for word in words
        )

    def detect(self, value: str) -> tuple[Detector, ...]:
        """Every kind of personal data ``value`` appears to contain."""
        return tuple(kind for kind, places in self._places(value) if any(True for _ in places))

    def _places(self, value: str) -> Iterator[tuple[Detector, Iterator[Span]]]:
        """Each kind, with where ``value`` appears to hold it."""
        yield (
            Detector.EMAIL,
            (m.span() for m in EMAIL.finditer(value) if not _reserved_domain(m[1])),
        )
        yield Detector.PAYMENT_CARD, self.card_numbers(value)
        for kind, finders in self._finders.items():
            yield kind, (span for finder in finders for span in finder(value))
        yield Detector.PHONE, self._phones(value)
        yield (
            Detector.IP_ADDRESS,
            (
                m.span()
                for m in (*_IPV4.finditer(value), *_IPV6.finditer(value))
                if _public_ip(m[0])
            ),
        )

    def cut(self, value: str, end: int, whole: Iterable[Span] = ()) -> int:
        """Where to end ``value``, at ``end`` or before, so that no finding is split.

        Part of a card number or an email is still personal, and no detector
        would find it. A finding that ends before the cut stays, for the scan
        to report, and one that starts after it goes. ``whole`` holds other
        places that a cut must not split.
        """
        spans = [*whole, *(span for _, places in self._places(value) for span in places)]
        if self.bare_phone(value):
            spans.append((0, len(value)))
        # Findings can overlap, so ending before one may split another that starts earlier.
        while split := [start for start, stop in spans if start < end < stop]:
            end = min(split)
        return end

    def card_numbers(self, value: str) -> Iterator[Span]:
        """Where ``value`` holds card numbers with an issued prefix, length and check digit."""
        return (m.span() for m in self._card.finditer(value) if self._is_card(m[0]))

    def _is_card(self, match: str) -> bool:
        digits = re.sub(r"[ -]", "", match)
        return (
            len(set(digits)) > 1
            and any(brand.issues(digits) for brand in self.cards)
            and luhn(digits)
        )

    def _plan(self, digits: str) -> Phones | None:
        """The numbering plan, among the packs', of an E.164 number's digits."""
        return next((p for p in self.phones if digits.startswith(p.country_code)), None)

    def _e164(self, value: str) -> bool:
        """Whether the whole of ``value`` is an E.164 number, outside the fictional ranges."""
        value = value.strip()
        if not _E164.fullmatch(value):
            return False
        digits = value[1:]
        plan = self._plan(digits)
        if plan is None:
            return True
        return plan.real(plan.after_code(digits[len(plan.country_code) :]))

    def _phones(self, value: str) -> Iterator[Span]:
        """Where text holds a phone number: all of it, or formatted ones some pack finds real.

        A formatted number written with a country code, such as ``+44 207 946 0958``,
        is judged by the pack for that country when the spec names one, even
        if another pack's format matched it.
        """
        if self._e164(value):
            yield 0, len(value)
        for phones in self.phones:
            for start, end in phones.in_text(value):
                found = value[start:end]
                digits = "".join(c for c in found if c.isdigit())
                plan = self._plan(digits) if found.startswith("+") else None
                if (
                    plan is None
                    or plan is phones
                    or plan.real(plan.after_code(digits[len(plan.country_code) :]))
                ):
                    yield start, end

    def bare_phone(self, value: str) -> bool:
        """Whether the whole of ``value`` is an unformatted phone number, not fictional."""
        return any(phones.bare(value) for phones in self.phones)

    def field(self, name: str, value: str) -> tuple[Detector, ...]:
        """What ``value`` appears to contain, given the field whose whole value it is.

        Beyond :meth:`detect`, a whole value that is an unformatted phone
        number is a phone number in a field named for a phone, and a possible
        phone, which warns, in any other field.
        """
        found = self.detect(value)
        if Detector.PHONE not in found and self.bare_phone(value):
            found = (*found, Detector.PHONE if self.phone_field(name) else Detector.POSSIBLE_PHONE)
        return found

    def phone_field(self, name: str) -> bool:
        """Whether a column or JSON key's name says it holds a phone number."""
        words = _words(name)
        return any(word in self.hints.phone for word in words) or "phonenumber" in "".join(words)

    def _person_word(self, word: str) -> bool:
        return word in self.hints.person or word.removesuffix("s") in self.hints.person

    def person_field(self, name: str) -> bool:
        """Whether a table, column or JSON key's name says it is about people."""
        return any(self._person_word(word) for word in _words(name))

    def personal_key(self, name: str) -> bool:
        """Whether a key's own name says it holds personal data, so its siblings do too."""
        words = _words(name)
        return (
            "email" in words
            or self.phone_field(name)
            or "".join(words) in self.hints.names
            or self.key_based(name, person=False) is not None
        )

    def key_based(self, key: str, *, person: bool) -> Detector | None:
        """The kind a JSON key names. A bare ``name`` is a person's only with ``person``."""
        words = _words(key)
        joined = "".join(words)
        if joined in self.hints.names or (
            len(words) > 1 and words[-1] == "name" and all(self._person_word(w) for w in words[:-1])
        ):
            return Detector.PERSONAL_NAME
        if joined == "name":
            return Detector.PERSONAL_NAME if person else None
        return next((kind for kind, names in self.hints.keys.items() if joined in names), None)

    def fictional(self, kind: Detector, value: str) -> bool:
        """Whether a name or street address is made only of the fakes' vocabulary.

        Every word must be in the vocabulary, or be one of the packs'
        titles, suffixes, street and unit words, or hold a digit, as house
        numbers and hashes do. A whole fake email or URL, in a reserved
        domain, passes too, as a mail library's ``{"name", "address"}``
        holds one. Other kinds have no fictional vocabulary.
        """
        if kind not in {Detector.PERSONAL_NAME, Detector.STREET_ADDRESS}:
            return False
        if _reserved(value.strip()):
            return True
        known = self._name_words if kind is Detector.PERSONAL_NAME else self._street_words
        return all(
            token.casefold() in known or any(c.isdigit() for c in token)
            for token in _TOKEN.findall(value)
        )

    def number(self, key: str, text: str) -> tuple[Detector, ...]:
        """A JSON integer: a phone number as a whole value, or a postcode by its key."""
        if self.bare_phone(text):
            return (Detector.PHONE if self.phone_field(key) else Detector.POSSIBLE_PHONE,)
        if self.key_based(key, person=False) is Detector.POSTCODE and _real(text):
            return (Detector.POSTCODE,)
        return ()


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

    def __init__(self, detectors: Detectors, table: str, column: str, allow: Allowed) -> None:
        """Scan values of ``table.column`` with ``detectors``, accepting ``allow``'s patterns."""
        self.detectors = detectors
        self.column = column
        self.people = detectors.person_field(table) or detectors.person_field(column)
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
        found = self.detectors.field(self.column, value)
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
            self.record(path, self.scan.detectors.number(key, text), self.scan.excused(text, where))

    def members(self, node: dict[str, JsonValue], path: _Path, where: _Where, key: str) -> None:
        """An object's members. A key a detector flags, or that is no identifier, is ``*``."""
        detectors = self.scan.detectors
        person = (
            self.scan.people
            or detectors.person_field(key)
            or any(detectors.personal_key(k) for k in node)
        )
        for member, child in node.items():
            flagged = detectors.detect(member)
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
        detectors = self.scan.detectors
        found = detectors.field(key, value)
        kind = detectors.key_based(key, person=person)
        if kind is not None and _real(value) and not detectors.fictional(kind, value):
            found = (*found, kind)
        self.record(path, found, excused)


def _excuses(kind: Detector | None) -> frozenset[Detector]:
    return EVERY if kind is None else frozenset({kind})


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
