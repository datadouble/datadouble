# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What a locale pack holds, and the parts several packs share.

A pack gathers what the PII scan and the fakers know about one country's
personal data: its phone numbering plan and the fictional numbers in it, the
card lengths issued there, its national identifiers, the words its field
names use, and the vocabulary its fakes are drawn from.
"""

import random
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum

from datadouble.locales.vocabulary import Vocabulary


class Detector(StrEnum):
    """Kinds of personal data the scan looks for."""

    EMAIL = "email"
    PAYMENT_CARD = "payment-card"
    US_SSN = "us-ssn"
    GB_NINO = "gb-nino"
    IBAN = "iban"
    PHONE = "phone"
    IP_ADDRESS = "ip-address"
    PERSONAL_NAME = "personal-name"
    STREET_ADDRESS = "street-address"
    POSTCODE = "postcode"
    DATE_OF_BIRTH = "date-of-birth"
    POSSIBLE_PHONE = "possible-phone"


_LUHN_CARRY = 9


def luhn_check_digit(payload: str) -> int:
    """The digit that, after ``payload``, passes the Luhn check."""
    total = 0
    for index, char in enumerate(reversed(payload)):
        digit = int(char)
        if index % 2 == 0:
            digit *= 2
            if digit > _LUHN_CARRY:
                digit -= _LUHN_CARRY
        total += digit
    return (10 - total % 10) % 10


def luhn(digits: str) -> bool:
    """Whether ``digits`` pass the Luhn check, as card numbers do."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > _LUHN_CARRY:
                digit -= _LUHN_CARRY
        total += digit
    return total % 10 == 0


@dataclass(frozen=True)
class CardBrand:
    """A card brand's number prefixes, as ranges, and the lengths the scan counts."""

    name: str
    prefixes: tuple[tuple[str, str], ...]
    lengths: frozenset[int]
    layouts: tuple[tuple[int, ...], ...] = ()
    """Groups of digits the number is printed in, with spaces or dashes, such
    as 4-4-4-4. The bare digits are always counted."""

    def issues(self, digits: str) -> bool:
        """Whether ``digits`` start with one of the prefixes and have a counted length."""
        return len(digits) in self.lengths and any(
            low <= digits[: len(low)] <= high for low, high in self.prefixes
        )


def fake_card(rng: random.Random, brands: Iterable[CardBrand], length: int) -> str:
    """A card number that starts with a brand's prefix and fails the Luhn check.

    It has ``length`` digits when a brand issues that length, and a brand's
    own length otherwise. No issued card has a wrong check digit, and the
    scan counts a number as a card only when its check digit is right.
    """
    brands = tuple(brands)
    fitting = [brand for brand in brands if length in brand.lengths]
    brand = rng.choice(fitting or brands)
    if not fitting:
        length = min(brand.lengths)
    low, high = rng.choice(brand.prefixes)
    payload = str(rng.randint(int(low), int(high))).zfill(len(low))
    payload += "".join(str(rng.randrange(10)) for _ in range(length - 1 - len(payload)))
    wrong = (luhn_check_digit(payload) + rng.randrange(1, 10)) % 10
    return payload + str(wrong)


_SIXTEEN = frozenset({16})
_FOUR_BY_FOUR = ((4, 4, 4, 4),)

CARDS = (
    CardBrand("Visa", (("4", "4"),), _SIXTEEN, _FOUR_BY_FOUR),
    CardBrand("Mastercard", (("51", "55"), ("2221", "2720")), _SIXTEEN, _FOUR_BY_FOUR),
    CardBrand("American Express", (("34", "34"), ("37", "37")), frozenset({15}), ((4, 6, 5),)),
    CardBrand(
        "Discover", (("6011", "6011"), ("644", "649"), ("65", "65")), _SIXTEEN, _FOUR_BY_FOUR
    ),
    CardBrand("JCB", (("3528", "3589"),), _SIXTEEN, _FOUR_BY_FOUR),
    CardBrand("Diners Club", (("36", "36"), ("38", "38"), ("300", "305")), _SIXTEEN, _FOUR_BY_FOUR),
)
"""The international brands at the lengths they issue everywhere: 16 digits,
and 15 for American Express.

Brands also issue 13-, 14- and 17- to 19-digit numbers, but those lengths are
rare or regional, and long numeric IDs share them. A pack for a region where
they are common adds them as brands of its own.
"""


@dataclass(frozen=True)
class Phones:
    """A country's phone numbering plan, as the scan and the fakers need it."""

    country_code: str
    """The E.164 country code, such as ``1`` or ``44``."""
    trunk: str
    """The prefix dialled before a national number within the country, such
    as ``0``, or empty."""
    digits: int
    """How many digits a national number usually has, after the country code
    or trunk prefix: the length fakes, layouts and bare numbers use."""
    valid: Callable[[str], bool]
    """Whether a national number, of any length, is one the plan assigns."""
    fictional: Callable[[str], bool]
    """Whether a valid national number is in a range set aside for fiction."""
    in_text: Callable[[str], Iterable["Span"]]
    """Where text holds formatted numbers that are outside the fictional ranges."""
    scrub: re.Pattern[str]
    """The numbers the ``scrub`` strategy finds in text and replaces."""
    fake: Callable[[random.Random], str]
    """A fictional number, written in full with the country code."""

    def national(self, digits: str) -> str | None:
        """The national number in ``digits``, written after the country code or trunk prefix.

        Where the plan has no trunk prefix, as in North America, the national
        number may also stand alone.
        """
        prefixes = dict.fromkeys((self.country_code + self.trunk, self.country_code, self.trunk))
        for prefix in prefixes:
            if len(digits) == len(prefix) + self.digits and digits.startswith(prefix):
                return digits[len(prefix) :]
        return None

    def after_code(self, digits: str) -> str:
        """The national number in the digits after the country code.

        People often keep the trunk prefix after the country code, as in
        ``+44 (0)20 ...`` or ``+4407911 ...``, so it is dropped.
        """
        if self.trunk and digits.startswith(self.trunk):
            return digits[len(self.trunk) :]
        return digits

    def real(self, national: str) -> bool:
        """Whether a national number is one the plan assigns, outside the fictional ranges."""
        return self.valid(national) and not self.fictional(national)

    def bare(self, value: str) -> bool:
        """Whether the whole of ``value`` is an unformatted number, not fictional.

        The digits may follow ``+`` and the country code, the country code
        alone, or the trunk prefix, or stand alone where the plan has no
        trunk prefix.
        """
        value = value.strip()
        if value.startswith("+"):
            value = value[1:]
            if not value.startswith(self.country_code):
                return False
        if not value.isascii() or not value.isdigit():
            return False
        national = self.national(value)
        return national is not None and self.real(national)


@dataclass(frozen=True)
class Hints:
    """The words field names use for personal data, in one language.

    A column or JSON key is split into lowercase words, so that
    ``firstName``, ``first_name`` and ``First-Name`` all read as ``first name``.
    """

    phone: frozenset[str]
    """Words that say a field holds a phone number."""
    person: frozenset[str]
    """Words that say a table, column or key is about people."""
    names: frozenset[str]
    """Keys, with their words joined, that hold a person's name."""
    keys: Mapping[Detector, frozenset[str]]
    """Keys, with their words joined, that hold other personal data, by kind."""

    def __or__(self, other: "Hints") -> "Hints":
        """Both sets of words."""
        kinds = {*self.keys, *other.keys}
        return Hints(
            phone=self.phone | other.phone,
            person=self.person | other.person,
            names=self.names | other.names,
            keys={
                kind: self.keys.get(kind, frozenset()) | other.keys.get(kind, frozenset())
                for kind in kinds
            },
        )


ENGLISH = Hints(
    phone=frozenset(
        {"phone", "phones", "telephone", "tel", "mobile", "cellphone", "fax", "sms", "msisdn"}
    ),
    person=frozenset(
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
    ),
    names=frozenset(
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
    ),
    keys={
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
    },
)
"""Field names in English, which every pack for an English-speaking country uses."""

ENGLISH_NAME_WORDS = frozenset(
    {"mr", "mrs", "ms", "mx", "miss", "dr", "prof", "sir", "dame", "jr", "sr", "ii", "iii", "iv"}
    | {"and"}
)
"""Titles, suffixes and the connector a name may hold in English."""
ENGLISH_UNIT_WORDS = frozenset(
    {"apt", "apartment", "unit", "suite", "ste", "flat", "floor", "fl", "no"}
)
"""Words for a unit or flat within a building, in English."""


type Span = tuple[int, int]
"""Where a value starts and ends in text, as ``re.Match.span`` gives it."""

type Finder = Callable[[str], Iterator[Span]]
"""Where text holds values of one kind, outside the fictional ranges."""

type Generator = Callable[[random.Random], str]
"""A fictional value, drawn with the random source given."""


@dataclass(frozen=True)
class NationalId:
    """A country's national identifier: how the scan finds it, and its fakes."""

    kind: Detector
    """The kind the scan reports it as, such as ``us-ssn``."""
    find: Finder
    """Where text holds an identifier in the ranges the country issues."""
    fake: Generator
    """An identifier in a range the country never issues, for the
    ``national_id`` faker and ``scrub``."""


@dataclass(frozen=True)
class Pack:
    """Everything about personal data that depends on the country it comes from."""

    name: str
    """The pack's name in specs, such as ``us``."""
    country: str
    """The country it covers, for documentation and messages."""
    faker_locale: str
    """The Faker locale fakes without a vocabulary of their own come from."""
    phones: Phones
    cards: tuple[CardBrand, ...]
    """The card brands and lengths the scan counts."""
    national_id: NationalId | None
    """The country's national identifier, if it has one."""
    finders: tuple[tuple[Detector, Finder], ...]
    """Account numbers and other identifiers the scan looks for in text."""
    hints: Hints
    name_words: frozenset[str]
    """Titles, suffixes and connectors a fake name may sit beside, such as
    ``Dr`` or ``Jr``, lower case."""
    street_suffixes: tuple[str, ...]
    """The words fake street addresses end with, such as ``St`` or ``Road``."""
    street_words: frozenset[str]
    """Every word a street address may hold beside a street name, such as
    ``avenue`` or ``apt``, lower case."""
    house_numbers: range
    """The house numbers fake street addresses start with."""
    vocabulary: Vocabulary
    """The fictional words fake names and street names come from."""
    iban: Generator | None = None
    """A fictional IBAN, for the ``iban`` faker, where the country has them."""

    @property
    def identifiers(self) -> tuple[tuple[Detector, Finder], ...]:
        """Every identifier the scan looks for in text: the national one, then the finders'."""
        own = () if self.national_id is None else ((self.national_id.kind, self.national_id.find),)
        return (*own, *self.finders)
