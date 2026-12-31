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
case, and a ten-digit phone number or a date keeps its layout.

Generated emails, URLs, phone numbers, national identifiers and IP
addresses use reserved example domains, fictional ranges and documentation
ranges, so the PII scan does not mistake them for real data. Names and
street addresses come from a fictional vocabulary, for the same reason.
Phone numbers, national identifiers, IBANs and street suffixes come from a
locale pack: the first one the spec names, unless a rule names another. Card
numbers start with a brand's prefix and fail the Luhn check, which no issued
card does.

A ``scrub`` rule that lists ``person`` or ``address`` has a span model, from
the machine's model list, find them (decision 184). Every distinct value of
the column goes to the model in batches before any is replaced, the model
answers with offsets and kinds only, and each name or address it marks gets
the ``name`` or ``street_address`` fake of the same text, so it matches a
``faker`` rule's fake of the same value anywhere in the build.

A replacement longer than its column's limit, which the engine adapter gives
through the plan, is cut to fit: :meth:`Anonymizer.replacements` keeps its
longest start that fits, never part of a fake, and counts the values it cut. A ``paths`` document
cut short would not be JSON, so one that does not fit fails instead.
"""

import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from itertools import chain
from typing import TYPE_CHECKING, NamedTuple, assert_never

from faker import Faker

from datadouble import progress
from datadouble.catalog import ColumnKind, Limit
from datadouble.classify import Classifier, ClassifyError, Kind
from datadouble.dates import laid_out
from datadouble.fixed import FixedValueError, stored
from datadouble.jsonpath import (
    DuplicateMemberError,
    Json,
    Number,
    dumps,
    loads,
    number,
    parse_path,
    rewrite,
)
from datadouble.locales import PACKS, Pack, Phones, Span, fake_card, luhn_check_digit, packs
from datadouble.locales.vocabulary import Words
from datadouble.pii import EMAIL, Detectors
from datadouble.spec import (
    MODEL_KINDS,
    FakerKind,
    FakerRule,
    FixedRule,
    FormatPreservingRule,
    HashRule,
    Locale,
    NullRule,
    PathRule,
    PathsRule,
    ScrubKind,
    ScrubRule,
    ShortenRule,
)

if TYPE_CHECKING:
    import random

_MAX_ATTEMPTS = 100
_INT32_MAX = 2**31 - 1
_PHONE_PUNCTUATION = frozenset("+()-. ")
_CARD_SEPARATORS = frozenset(" -")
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
_CODES = frozenset({FakerKind.NATIONAL_ID, FakerKind.IBAN})
"""Kinds written in groups, whose values are equal without their spaces and dashes."""
_CODE_SEPARATORS = re.compile(r"[\s-]+")
_CASED = _CASEFOLDED | _CODES | {FakerKind.EMAIL}
"""Kinds whose fakes follow the input's case."""


class AnonymizeError(Exception):
    """Replacement values that cannot be generated as the rules require."""


def _fixed(rule: FixedRule, kind: ColumnKind) -> str:
    """A fixed value's text, as a column of ``kind`` stores it."""
    if rule.fixed is None:
        message = "fixed: null sets a column to null, as the null rule does, and makes no text"
        raise AnonymizeError(message)
    try:
        return stored(rule.fixed, kind)
    except FixedValueError as error:
        message = f"the fixed value doesn't fit: the column {error}"
        raise AnonymizeError(message) from None


type ValueRule = (
    FakerRule | HashRule | FormatPreservingRule | FixedRule | ScrubRule | PathsRule | ShortenRule
)
"""Rules whose replacements can be computed here, value by value.

An engine that can cut text itself applies a ``shorten`` rule without asking for
replacements. The rest, and a refine session trying the rule, ask here.
"""

type Models = Callable[[str], Classifier]
"""The span model a scrub rule names, started on first use and kept for the run."""

_ASKED = tuple(Kind)
"""What scrub asks the span model for: all its kinds, as a survey does, so places
it marks as locations are not taken for people."""
_MODEL_FAKES = {Kind.PERSON: FakerKind.NAME, Kind.ADDRESS: FakerKind.STREET_ADDRESS}
_BATCH_CHARACTERS = 50_000
"""About how much text one call to the span model reads: some eight seconds on a CPU."""
_BATCH_VALUES = 256

type _Found = tuple[int, int, Kind]


class Replacements(NamedTuple):
    """Each distinct value's replacement, and how many were cut to fit the column."""

    values: dict[str, str]
    cut: int


def new_key() -> bytes:
    """A random anonymization key, for runs whose spec does not supply one."""
    return secrets.token_bytes(32)


class Anonymizer:
    """Computes replacements under one anonymization key."""

    def __init__(
        self, key: bytes, locales: Iterable[Locale] = (Locale.US,), models: Models | None = None
    ) -> None:
        """Use ``key`` for every replacement, and the packs for ``locales``.

        Fakes come from the first pack unless a rule names another. Scrubbing
        finds the phone numbers of every pack, and hashes avoid anything the
        packs' detectors would flag. ``models`` gives the span model a scrub
        rule names, for ``person`` and ``address``.
        """
        self._key = key
        self._locales = tuple(locales)
        self._detectors = Detectors(packs(self._locales))
        self._fakers: dict[str, Faker] = {}
        self._models = models
        self._spans: dict[tuple[str, str], tuple[_Found, ...]] = {}
        """What each model found in each text, for the values being replaced now."""
        self._pending: set[tuple[str, str]] | None = None
        """While collecting, the texts a model has yet to read, by model."""

    def _digest(self, *parts: str) -> bytes:
        message = "\x1f".join(parts).encode()
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def _seed(self, *parts: str) -> int:
        return int.from_bytes(self._digest(*parts)[:8], "big")

    def fake(
        self, kind: FakerKind, value: str, attempt: int = 0, locale: Locale | None = None
    ) -> str:
        """A fake value of ``kind`` for ``value``; ``attempt`` varies it on collisions.

        The fake comes from the pack for ``locale``, or the first pack. Inputs
        that normalize alike get the same fake, shaped like each input.
        """
        pack = PACKS[locale or self._locales[0]]
        generated = self._generate(kind, normalized(kind, value, pack), attempt, pack)
        return shaped(kind, value, generated, pack)

    def _faker(self, pack: Pack) -> Faker:
        if pack.faker_locale not in self._fakers:
            self._fakers[pack.faker_locale] = Faker(pack.faker_locale)
        return self._fakers[pack.faker_locale]

    def _generate(self, kind: FakerKind, key: str, attempt: int, pack: Pack) -> str:
        fake = self._faker(pack)
        fake.seed_instance(self._seed("faker", kind, str(attempt), key))
        rng: random.Random = fake.random

        def pick(name: Words) -> str:
            return rng.choice(pack.vocabulary.words(name))

        def user_name() -> str:
            return f"{pick(Words.FIRST_NAMES)}.{pick(Words.SURNAMES)}".lower()

        generators: dict[FakerKind, Callable[[], str]] = {
            FakerKind.FIRST_NAME: lambda: pick(Words.FIRST_NAMES),
            FakerKind.LAST_NAME: lambda: pick(Words.SURNAMES),
            FakerKind.NAME: lambda: f"{pick(Words.FIRST_NAMES)} {pick(Words.SURNAMES)}",
            FakerKind.EMAIL: lambda: f"{user_name()}@{fake.safe_domain_name()}",
            FakerKind.USER_NAME: user_name,
            FakerKind.PHONE_NUMBER: lambda: pack.phones.fake(rng),
            FakerKind.STREET_ADDRESS: lambda: (
                f"{rng.choice(pack.house_numbers)} {pick(Words.STREETS)}"
                f" {rng.choice(pack.street_suffixes)}"
            ),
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
        if pack.national_id is not None:
            generators[FakerKind.NATIONAL_ID] = partial(pack.national_id.fake, rng)
        if pack.cards:
            generators[FakerKind.CREDIT_CARD] = partial(fake_card, rng, pack.cards, len(key))
        if pack.iban is not None:
            generators[FakerKind.IBAN] = partial(pack.iban, rng)
        generator = generators.get(kind)
        if generator is None:
            message = f"the {pack.name} locale pack has no {kind} fakes; name a pack that does"
            raise AnonymizeError(message)
        return generator()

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
                made = self.fake(rule.faker, value, attempt, rule.locale)
            case HashRule():
                made = self.hash(value, rule.hash.length, kind, attempt)
            case FormatPreservingRule():
                luhn = rule.format_preserving.luhn
                made = self.preserve_format(value, luhn=luhn, attempt=attempt)
            case FixedRule():
                made = _fixed(rule, kind)
            case ScrubRule():
                made = self._scrubbed(rule, value)[0]
            case PathsRule():
                made = self.rewrite_json(rule, value)
            case ShortenRule():
                made = value[: rule.shorten.characters]
            case _:
                assert_never(rule)
        return made

    def scrub(self, kinds: Iterable[ScrubKind], value: str, model: str | None = None) -> str:
        """``value`` with each piece of personal data of ``kinds`` replaced."""
        return self.scrubbed(kinds, value, model)[0]

    def _scrubbed(self, rule: ScrubRule, value: str) -> tuple[str, tuple[Span, ...]]:
        """What a scrub rule makes of ``value``, with where each fake sits in it.

        The whole text is scrubbed before ``shorten`` cuts it: a cut made first
        could leave half an email, which no pattern finds. The cut comes before
        a fake it would split, as :meth:`_fitted`'s does, and before anything
        the PII scan finds in the whole text, of a kind the rule doesn't list:
        half a card number would stay, and verification would no longer see it.
        """
        text, fakes = self.scrubbed(rule.scrub, value, rule.model)
        if rule.shorten is None or len(text) <= rule.shorten.characters:
            return text, fakes
        end = self._detectors.cut(text, rule.shorten.characters, fakes)
        return text[:end], tuple(span for span in fakes if span[1] <= end)

    def scrubbed(
        self, kinds: Iterable[ScrubKind], value: str, model: str | None = None
    ) -> tuple[str, tuple[Span, ...]]:
        """``value`` scrubbed, with where each fake sits in it.

        Each value found gets its fake. Emails are found as the PII scan finds
        them, and go first, so the digits of an address go with it. Phone
        numbers and national IDs are found with every pack's patterns, and
        each gets a fake from the pack that found it. Card numbers are found
        as the PII scan finds them. Names and addresses are found by the span
        model ``model`` and get fakes from the first pack. Where two of those
        matches overlap, the one that starts first wins, then the longer.
        """
        wanted = frozenset(kinds)
        emails = (
            [(m.start(), m.end()) for m in EMAIL.finditer(value)]
            if ScrubKind.EMAIL in wanted
            else []
        )
        found = sorted(
            [(start, end, FakerKind.EMAIL, None) for start, end in emails]
            + [
                (span[0], span[1], kind, locale)
                for kind, locale, span in chain(
                    self._found(wanted, value), self._modelled(wanted, value, model)
                )
                if not any(span[0] < end and start < span[1] for start, end in emails)
            ],
            key=lambda item: (item[0], -item[1]),
        )
        out: list[str] = []
        spans: list[Span] = []
        done = 0
        length = 0
        for start, end, kind, locale in found:
            if start < done:
                continue
            fake = self.fake(kind, value[start:end], locale=locale)
            length += start - done
            spans.append((length, length + len(fake)))
            length += len(fake)
            out.extend((value[done:start], fake))
            done = end
        out.append(value[done:])
        return "".join(out), tuple(spans)

    def _found(
        self, wanted: frozenset[ScrubKind], value: str
    ) -> Iterator[tuple[FakerKind, Locale | None, Span]]:
        """Each number of the ``wanted`` kinds in ``value``: its faker kind, pack and place."""
        if ScrubKind.CREDIT_CARD in wanted:
            for span in self._detectors.card_numbers(value):
                yield FakerKind.CREDIT_CARD, None, span
        for locale in self._locales:
            pack = PACKS[locale]
            if ScrubKind.PHONE_NUMBER in wanted:
                for match in pack.phones.scrub.finditer(value):
                    yield FakerKind.PHONE_NUMBER, locale, match.span()
            if ScrubKind.NATIONAL_ID in wanted and pack.national_id is not None:
                for span in pack.national_id.find(value):
                    yield FakerKind.NATIONAL_ID, locale, span

    def _modelled(
        self, wanted: frozenset[ScrubKind], value: str, model: str | None
    ) -> Iterator[tuple[FakerKind, Locale | None, Span]]:
        """Each name or address the span model finds in ``value``, if ``wanted``."""
        asked = {Kind(kind.value) for kind in wanted & MODEL_KINDS}
        if not asked:
            return
        if model is None:
            message = (
                "scrub lists person or address, but the rule names no model to find them;"
                " plan the rule, so it names an entry of the machine's model list"
            )
            raise AnonymizeError(message)
        for start, end, kind in self._model_spans(model, value):
            if kind in asked:
                trimmed = _trimmed(value, start, end)
                if trimmed is not None:
                    yield _MODEL_FAKES[kind], None, trimmed

    def _model_spans(self, model: str, value: str) -> tuple[_Found, ...]:
        """What ``model`` finds in ``value``: from the batch read earlier, or read now."""
        key = (model, value)
        found = self._spans.get(key)
        if found is not None:
            return found
        if self._pending is not None:
            self._pending.add(key)
            return ()
        self._read(model, [value])
        return self._spans[key]

    def _read(self, model: str, texts: list[str]) -> None:
        """Have ``model`` read ``texts`` in batches, keeping what it finds in each.

        Progress counts values and never shows one. An answer the model gets
        wrong, such as a span outside its text, fails the run: a name it
        meant to mark would otherwise stay.
        """
        if self._models is None:
            message = f"scrub needs model {model!r}, and this run has no span models to start"
            raise AnonymizeError(message)
        try:
            classifier = self._models(model)
        except ClassifyError as error:
            message = f"scrub needs model {model!r}, which didn't start: {error}"
            raise AnonymizeError(message) from None
        characters = sum(len(text) for text in texts)
        many = len(texts) > 1
        if many:
            progress.step(
                f"finding names and addresses with model {model}: {len(texts)} values,"
                f" {characters} characters"
            )
        done = 0
        began = time.monotonic()
        for batch in _batches(texts):
            try:
                answer = classifier.classify(batch, _ASKED)
            except ClassifyError as error:
                message = (
                    f"model {model!r} failed after reading {done} of {len(texts)} values: {error}"
                )
                raise AnonymizeError(message) from None
            if answer.dropped:
                message = (
                    f"model {model!r} gave {answer.dropped} answer(s) that aren't spans of its"
                    " text, so scrub can't tell what it found; check the model's server"
                )
                raise AnonymizeError(message)
            for text, spans in zip(batch, answer.spans, strict=True):
                self._spans[(model, text)] = tuple((s.start, s.end, s.kind) for s in spans)
            done += len(batch)
            if many:
                progress.count(done, progress.Unit.VALUES)
        if many:
            progress.note(
                f"model {model} read {len(texts)} values, {characters} characters,"
                f" in {progress.duration(time.monotonic() - began)}"
            )

    def _prefetch(self, rule: ValueRule, values: Iterable[str]) -> None:
        """Have the span models read every text ``rule`` will scrub in ``values``, in batches.

        A text a model has read already isn't read again.

        A ``paths`` rule is run once without a model to collect the strings
        its scrub rules reach; nothing it makes then is kept.
        """
        if not _uses_model(rule):
            return
        self._pending = set()
        try:
            for value in values:
                if isinstance(rule, ScrubRule):
                    if rule.model is not None:
                        self._pending.add((rule.model, value))
                else:
                    self.replacement(rule, ColumnKind.TEXT, value, 0)
            pending = self._pending
        finally:
            self._pending = None
        by_model: dict[str, list[str]] = {}
        for model, text in sorted(pending - self._spans.keys()):
            by_model.setdefault(model, []).append(text)
        for model, texts in by_model.items():
            self._read(model, texts)

    def rewrite_json(self, rule: PathsRule, value: str) -> str:
        r"""``value`` with each path's values replaced; text that is not JSON stays as it is.

        A document no path changes keeps its exact text. One that changes is
        written with standard spacing, its numbers as they were. When the
        document was all ASCII, as text that escapes other characters as
        ``\uXXXX`` is, the rewritten one escapes them too, fakes included, so
        a column whose character set holds only some characters still takes it.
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
        # A document that escapes any character keeps every character escaped, so a
        # writer that escapes only some of them still gets text its column can store.
        ascii_only = value.isascii() or "\\u" in value
        before = dumps(document, ascii_only=ascii_only)
        after = dumps(self._rewrite_document(rule, document), ascii_only=ascii_only)
        return value if after == before else after

    def _rewrite_document(self, rule: PathsRule, document: Json) -> Json:
        for path, inner in rule.paths.items():
            document = rewrite(document, parse_path(path), partial(self._at, path, inner))
        return document

    def _at(self, path: str, rule: PathRule, found: Json) -> Json:
        """What ``rule`` makes of the value ``path`` found."""
        if isinstance(rule, NullRule) or found is None:
            return None
        if isinstance(rule, FixedRule):
            fixed = rule.fixed
            return Number(json.dumps(fixed)) if isinstance(fixed, float) else fixed
        if isinstance(found, bool):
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
        while isinstance(rule, HashRule) and self._unsafe_hash(replacement):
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

    def _unsafe_hash(self, replacement: str) -> bool:
        """Whether a hash needs another attempt.

        A hash is meant to look like nothing, but hex text can hold a digit
        run the PII scan reads as a card number, or letters that read as an
        IBAN. Hex text without a digit could also be read as a name, which
        the scan only accepts from the fakes' vocabulary.
        """
        return bool(self._detectors.detect(replacement)) or not any(
            char.isdigit() for char in replacement
        )

    def mapping(
        self, rule: ValueRule, kind: ColumnKind, values: Iterable[str], *, unique: bool
    ) -> dict[str, str]:
        """Replacements for distinct ``values``; with ``unique``, no two share one."""
        return self.replacements(rule, kind, values, unique=unique, limit=None).values

    def replacements(
        self,
        rule: ValueRule,
        kind: ColumnKind,
        values: Iterable[str],
        *,
        unique: bool,
        limit: Limit | None,
    ) -> Replacements:
        """Replacements for distinct ``values`` that fit ``limit``; with ``unique``, all distinct.

        A replacement longer than ``limit`` is cut to its longest start that
        fits, so the cut keeps only replaced text, never any of the original.
        A ``paths`` rule's document cannot be cut and still be JSON, nor a
        date and still be a date, so one that does not fit fails. A value its
        rule leaves as it was fits already, since the column holds it.
        """
        result: dict[str, str] = {}
        taken: set[str] = set()
        cut = 0
        distinct = sorted(set(values))
        # A cut asked for after the whole text (Transformation.steps) reads the same values
        # again, so what a model found in them is kept until other values come.
        kept = set(distinct)
        self._spans = {key: spans for key, spans in self._spans.items() if key[1] in kept}
        self._prefetch(rule, distinct)
        for value in distinct:
            for attempt in range(_MAX_ATTEMPTS):
                fakes: tuple[Span, ...] = ()
                if isinstance(rule, ScrubRule):
                    replacement, fakes = self._scrubbed(rule, value)
                else:
                    replacement = self.replacement(rule, kind, value, attempt)
                fitted = self._fitted(rule, value, replacement, fakes, limit)
                if isinstance(rule, HashRule) and self._unsafe_hash(fitted):
                    continue
                if not unique or fitted not in taken:
                    break
            else:
                message = (
                    f"could not find a unique replacement after {_MAX_ATTEMPTS} attempts; "
                    "the rule produces too few distinct values for this column"
                )
                raise AnonymizeError(message)
            cut += fitted != replacement
            taken.add(fitted)
            result[value] = fitted
        return Replacements(result, cut)

    def _fitted(
        self,
        rule: ValueRule,
        value: str,
        replacement: str,
        fakes: tuple[Span, ...],
        limit: Limit | None,
    ) -> str:
        """``replacement`` cut to fit ``limit``, never through a fake.

        Part of a fake can look like real data, such as ``someone@example.c``,
        so a cut never keeps one. Scrubbed text is cut before the fake the cut
        would split. A fake email keeps its reserved domain and loses the end
        of its name. Another whole fake is cut, and if the PII scan would
        flag what is left, the run fails. A ``paths`` document cut short would
        not be JSON, nor a date cut short a date, so those that do not fit
        fail too.
        """
        if limit is None or replacement == value or limit.fits(replacement):
            return replacement
        if isinstance(rule, FakerRule) and rule.faker is FakerKind.DATE_OF_BIRTH:
            message = (
                f"a fake date is {limit.length(replacement)} {limit.unit} long, more than the"
                f" {limit} the column holds, and a date cut short is not a date; the value it"
                " replaces isn't a date whose layout it could take, so use null or"
                " format_preserving on the column, or widen it"
            )
            raise AnonymizeError(message)
        if isinstance(rule, PathsRule):
            message = (
                f"a rewritten JSON document is {limit.length(replacement)} {limit.unit} long,"
                f" more than the {limit} the column holds, and a document cut short is not"
                " JSON; widen the column, or use null on it"
            )
            raise AnonymizeError(message)
        fitted = limit.cut(replacement)
        for start, end in fakes:
            if start < len(fitted) < end:
                return fitted[:start]
        if isinstance(rule, FakerRule):
            if rule.faker is FakerKind.EMAIL:
                fitted = _shortened_email(replacement, limit) or fitted
            if self._detectors.detect(fitted):
                message = (
                    f"a fake {rule.faker} cut to the {limit} the column holds would look like"
                    " real data to the PII scan; widen the column, or use another rule on it"
                )
                raise AnonymizeError(message)
        return fitted


def _uses_model(rule: ValueRule | PathRule) -> bool:
    """Whether ``rule``, or a rule inside it, is a scrub rule that lists a model kind."""
    if isinstance(rule, PathsRule):
        return any(_uses_model(inner) for inner in rule.paths.values())
    return isinstance(rule, ScrubRule) and bool(rule.model_kinds())


def _batches(texts: list[str]) -> Iterator[list[str]]:
    """``texts``, never empty, in batches of about :data:`_BATCH_CHARACTERS`.

    Each batch holds at least one text, so a text longer than a batch goes alone.
    """
    batch: list[str] = []
    size = 0
    for text in texts:
        if batch and (size + len(text) > _BATCH_CHARACTERS or len(batch) == _BATCH_VALUES):
            yield batch
            batch, size = [], 0
        batch.append(text)
        size += len(text)
    yield batch


def _trimmed(value: str, start: int, end: int) -> Span | None:
    """A model's span without the spaces at its ends; None if nothing else is left."""
    while start < end and value[start].isspace():
        start += 1
    while end > start and value[end - 1].isspace():
        end -= 1
    return (start, end) if start < end else None


def _shortened_email(email: str, limit: Limit) -> str | None:
    """``email`` with the end of its name cut to fit ``limit``; None if its domain cannot fit."""
    name, at, domain = email.rpartition("@")
    for keep in range(len(name) - 1, 0, -1):
        shortened = name[:keep] + at + domain
        if limit.fits(shortened):
            return shortened
    return None


def normalized(kind: FakerKind, value: str, pack: Pack) -> str:
    """The form of ``value`` a fake of ``kind`` is seeded from.

    Emails are trimmed and case-folded. Phone numbers keep their digits, less
    the country code or trunk prefix of the pack's numbering plan. National
    identifiers and IBANs lose their spaces and dashes and are case-folded.
    Names, addresses and companies are trimmed, case-folded and have their
    spacing collapsed. Other kinds use the value as it is.
    """
    if kind is FakerKind.EMAIL:
        return value.strip().casefold()
    if kind is FakerKind.PHONE_NUMBER:
        digits = _digits(value)
        return pack.phones.national(digits) or digits or value.strip().casefold()
    if kind is FakerKind.CREDIT_CARD:
        return _digits(value) or value.strip().casefold()
    if kind in _CODES:
        return _CODE_SEPARATORS.sub("", value).casefold()
    if kind in _CASEFOLDED:
        return _WHITESPACE.sub(" ", value.strip()).casefold()
    return value


def shaped(kind: FakerKind, value: str, fake: str, pack: Pack) -> str:
    """``fake`` in the shape of ``value``: its case, its layout or its spacing."""
    if kind is FakerKind.PHONE_NUMBER:
        return _phone_layout(value, fake, pack.phones)
    if kind is FakerKind.CREDIT_CARD:
        return _card_layout(value, fake)
    if kind is FakerKind.DATE_OF_BIRTH:
        return laid_out(value, dt.date.fromisoformat(fake))
    if kind in _CODES and not _CODE_SEPARATORS.search(value.strip()):
        fake = _CODE_SEPARATORS.sub("", fake)
    if kind in _CASED:
        letters = [char for char in value if char.isalpha() and char.lower() != char.upper()]
        if letters and all(char.isupper() for char in letters):
            return fake.upper()
        if letters and all(char.islower() for char in letters):
            return fake.lower()
    return fake


def _digits(value: str) -> str:
    return "".join(char for char in value if char.isascii() and char.isdigit())


def _phone_layout(value: str, fake: str, phones: Phones) -> str:
    """The fake's national digits in the input's places, when the input is only a phone number.

    The input must be a national number of the pack's plan, alone or after
    its country code or trunk prefix, with nothing but ``+``, parentheses,
    ``-``, ``.`` and spaces between the digits. The prefix stays as written.
    Anything else, such as a name beside the number, gets the generated fake
    whole.
    """
    if any(
        not (char.isascii() and char.isdigit()) and char not in _PHONE_PUNCTUATION for char in value
    ):
        return fake
    digits = _digits(value)
    if phones.national(digits) is None:
        return fake
    skip = len(digits) - phones.digits
    replacements = iter(_digits(fake)[-phones.digits :])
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


def _card_layout(value: str, fake: str) -> str:
    """The fake's digits in the input's places, when the input is only a card number.

    The input must have as many digits as the fake, with nothing but spaces
    and dashes between them. Anything else gets the fake's bare digits.
    """
    if len(_digits(value)) != len(fake) or any(
        not (char.isascii() and char.isdigit()) and char not in _CARD_SEPARATORS for char in value
    ):
        return fake
    digits = iter(fake)
    return "".join(next(digits) if char.isdigit() else char for char in value)


def _with_luhn_check(digits_and_more: str) -> str:
    """Set the last digit so the digits pass the Luhn check, as card numbers do."""
    positions = [i for i, c in enumerate(digits_and_more) if c.isascii() and c.isdigit()]
    if not positions:
        return digits_and_more
    payload = "".join(digits_and_more[i] for i in positions[:-1])
    chars = list(digits_and_more)
    chars[positions[-1]] = str(luhn_check_digit(payload))
    return "".join(chars)
