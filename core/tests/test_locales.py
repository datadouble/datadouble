# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Locale packs: each pack's detectors, its fakes, and how packs combine."""

import json
import re
from dataclasses import replace

import pytest
from test_planner import planned, problems

from datadouble import anonymize, planner
from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import ColumnKind
from datadouble.locales import CARDS, PACKS, CardBrand, Detector, Locale, luhn, packs
from datadouble.locales.gb import iban_check
from datadouble.locales.vocabulary import ENGLISH_VOCABULARY, Words
from datadouble.pii import REPEATS, WARNINGS, ColumnScan, Detectors
from datadouble.spec import (
    MODEL_KINDS,
    FakerKind,
    FakerRule,
    HashOptions,
    HashRule,
    ScrubKind,
    SpecError,
    parse_spec,
)

KEY = b"k" * 32
US = Detectors(packs((Locale.US,)))
GB = Detectors(packs((Locale.GB,)))
BOTH = Detectors(packs((Locale.US, Locale.GB)))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("+447911123456", (Detector.PHONE,)),
        ("call +44 7911 123456 today", (Detector.PHONE,)),
        ("mobile 07911 123456", (Detector.PHONE,)),
        ("07911-123-456", (Detector.PHONE,)),
        ("office (020) 7123 4567", (Detector.PHONE,)),
        ("+44 (0)20 7123 4567", (Detector.PHONE,)),
        ("+44 7700 900123", ()),
        ("+4407911123456", (Detector.PHONE,)),
        ("+44800123456", (Detector.PHONE,)),
        ("ring 0044 7911 123456", (Detector.PHONE,)),
        ("ring 0044 7700 900123", ()),
        ("01632 960123 or +44 1632 960123", ()),
        ("2 07911 123456", ()),
        ("07700 900123", ()),
        ("020 7946 0958", ()),
        ("+442079460958", ()),
        ("0113 496 0123 or 0161 496 0999", ()),
        ("ref 07911123456", ()),
        ("+44 6123 456789", ()),
        ("AB 12 34 56 C", (Detector.GB_NINO,)),
        ("nino AB123456C", (Detector.GB_NINO,)),
        ("ab 12 34 56 c, or meet at 10 30 00 A", ()),
        ("QQ123456C GB123456A DA123456A AB123456E AB1234567C", ()),
        ("GB82 WEST 1234 5698 7654 32", (Detector.IBAN,)),
        ("iban GB82WEST12345698765432.", (Detector.IBAN,)),
        ("DE89 3704 0044 0532 0130 00", (Detector.IBAN,)),
        ("Pay ES91 2100 0418 4502 0005 1332 EUR on 1 May", (Detector.IBAN,)),
        ("es91 2100 0418 4502 0005 1332", (Detector.IBAN,)),
        ("ES91-2100-0418-4502-0005-1332", (Detector.IBAN,)),
        ("AB12 GB82 WEST 1234 5698 7654 32", (Detector.IBAN,)),
        ("GB83WEST12345698765432 GB82WEST1234569876543 XX82WEST12345698765432", ()),
        ("4111 1111 1111 1111", (Detector.PAYMENT_CARD,)),
        ("123-45-6789 and (617) 222-3344", ()),
        ("+16175550142", (Detector.PHONE,)),
    ],
)
def test_gb_detectors(value: str, expected: tuple[Detector, ...]) -> None:
    assert GB.detect(value) == expected


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("mobile", "07911123456", (Detector.PHONE,)),
        ("mobile", "447911123456", (Detector.PHONE,)),
        ("mobile", "+447911123456", (Detector.PHONE,)),
        ("order_ref", "07911123456", (Detector.POSSIBLE_PHONE,)),
        ("mobile", "07700900123", ()),
        ("mobile", "7911123456", ()),
        ("mobile", "+17911123456", (Detector.PHONE,)),
        ("mobile", "0791112345x", ()),
    ],
)
def test_gb_bare_numbers(name: str, value: str, expected: tuple[Detector, ...]) -> None:
    assert GB.field(name, value) == expected


@pytest.mark.parametrize(
    ("value", "us", "both"),
    [
        # A pack judges numbers written with its country code, whichever format matched.
        ("+442079460958", (Detector.PHONE,), ()),
        ("+44 207 946 0958", (Detector.PHONE,), ()),
        ("+44 617.222.3344", (Detector.PHONE,), ()),
        ("+44 207 123 4567", (Detector.PHONE,), (Detector.PHONE,)),
        ("123-45-6789 AB 12 34 56 C", (Detector.US_SSN,), (Detector.US_SSN, Detector.GB_NINO)),
        ("+1 617 555 0142", (), ()),
    ],
)
def test_packs_combine(value: str, us: tuple[Detector, ...], both: tuple[Detector, ...]) -> None:
    assert US.detect(value) == us
    assert BOTH.detect(value) == both


def test_packs_share_card_brands_once() -> None:
    assert BOTH.cards == CARDS


def test_a_pack_adds_card_lengths() -> None:
    union_pay = CardBrand("UnionPay", (("62", "62"),), frozenset({19}), ((4, 4, 4, 4, 3),))
    regional = replace(PACKS[Locale.GB], cards=(*CARDS, union_pay))
    detectors = Detectors((PACKS[Locale.US], regional))
    long_card = "6212345678901234569"
    assert GB.detect(long_card) == ()
    assert detectors.detect(long_card) == (Detector.PAYMENT_CARD,)
    assert detectors.detect("6212 3456 7890 1234 569") == (Detector.PAYMENT_CARD,)
    assert detectors.detect("4111 1111 1111 1111") == (Detector.PAYMENT_CARD,)


def test_iban_check_digits() -> None:
    assert iban_check("GB", "WEST12345698765432") == 82
    assert iban_check("DE", "370400440532013000") == 89


@pytest.mark.parametrize(
    ("value", "pattern"),
    [
        ("07911 123456", r"07700 900\d{3}"),
        ("+44 7911 123456", r"\+44 7700 900\d{3}"),
        ("447911123456", r"447700900\d{3}"),
        ("(020) 7123 4567", r"\(077\) 0090 0\d{3}"),
        ("+44 (0)20 7123 4567", r"\+44 \(0\)77 0090 0\d{3}"),
        ("0207 123 4567", r"0770 090 0\d{3}"),
        ("(617) 222-3344", r"\+44 7700 900\d{3}"),
        ("unknown", r"\+44 7700 900\d{3}"),
    ],
)
def test_gb_phone_fakes_keep_their_layout(value: str, pattern: str) -> None:
    fake = Anonymizer(KEY, (Locale.GB, Locale.US)).fake(FakerKind.PHONE_NUMBER, value)
    assert re.fullmatch(pattern, fake)
    assert BOTH.detect(fake) == ()
    assert BOTH.field("phone", fake) == ()


def test_gb_phone_numbers_written_differently_share_a_fake() -> None:
    a = Anonymizer(KEY, (Locale.GB,))
    fakes = {
        a.fake(FakerKind.PHONE_NUMBER, value)[-3:]
        for value in ("07911 123456", "+44 7911 123456", "447911123456", "07911123456")
    }
    assert len(fakes) == 1
    london = ("020 7123 4567", "+44 20 7123 4567", "+44 (0)20 7123 4567", "+44 020 7123 4567")
    assert len({a.fake(FakerKind.PHONE_NUMBER, value)[-3:] for value in london}) == 1


def test_every_packs_fakes_pass_every_packs_scan() -> None:
    a = Anonymizer(KEY, (Locale.US, Locale.GB))
    note = " ".join(
        a.fake(kind, f"{kind} {i}", locale=locale)
        for i in range(40)
        for locale, pack in PACKS.items()
        for kind in FakerKind
        if kind is not FakerKind.IBAN or pack.iban is not None
    )
    assert BOTH.detect(note) == ()
    for text in (
        "202-555-1234 020 7123 4567",
        "202-555-1234 0161 496 0000",
        "(202) 555-1234, 07911 123456 / +44 7911 123456",
        "617.222.3344 0044 7911 123456",
    ):
        scrubbed = a.scrub((ScrubKind.PHONE_NUMBER,), text)
        assert BOTH.detect(scrubbed) == (), scrubbed


@pytest.mark.parametrize(
    ("locale", "value", "pattern"),
    [
        (Locale.GB, "AB 12 34 56 C", r"QQ \d\d \d\d \d\d [A-D]"),
        (Locale.GB, "ab123456c", r"qq\d{6}[a-d]"),
        (Locale.US, "123-45-6789", r"000-\d\d-\d{4}"),
        (Locale.US, "123456789", r"000\d{6}"),
    ],
)
def test_national_id_fakes(locale: Locale, value: str, pattern: str) -> None:
    a = Anonymizer(KEY, (locale,))
    fake = a.fake(FakerKind.NATIONAL_ID, value)
    assert re.fullmatch(pattern, fake)
    assert BOTH.detect(fake) == ()
    compact = re.sub(r"[ -]", "", value).upper()
    assert a.fake(FakerKind.NATIONAL_ID, compact) == re.sub(r"[ -]", "", fake).upper()


def test_iban_fakes_have_wrong_check_digits() -> None:
    a = Anonymizer(KEY, (Locale.GB,))
    for index in range(50):
        fake = a.fake(FakerKind.IBAN, f"GB82 WEST 1234 5698 7654 {index:02d}")
        assert re.fullmatch(r"GB\d\d [A-Z]{4} \d{4} \d{4} \d{4} \d\d", fake)
        compact = fake.replace(" ", "")
        assert iban_check("GB", compact[4:]) != int(compact[2:4])
        assert GB.detect(fake) == ()
    assert " " not in a.fake(FakerKind.IBAN, "GB82WEST12345698765432")


def test_a_pack_without_ibans_has_no_iban_fakes() -> None:
    with pytest.raises(AnonymizeError, match="the us locale pack has no iban fakes"):
        Anonymizer(KEY).fake(FakerKind.IBAN, "GB82WEST12345698765432")
    rule = FakerRule(faker=FakerKind.IBAN, locale=Locale.GB)
    mapping = Anonymizer(KEY).mapping(
        rule, ColumnKind.TEXT, ["DE89370400440532013000"], unique=True
    )
    assert mapping["DE89370400440532013000"].startswith("GB")


def test_a_rule_names_its_pack() -> None:
    a = Anonymizer(KEY, (Locale.US, Locale.GB))
    rule = FakerRule(faker=FakerKind.PHONE_NUMBER, locale=Locale.GB)
    assert a.replacement(rule, ColumnKind.TEXT, "07911 123456", 0).startswith("07700 900")
    default = FakerRule(faker=FakerKind.PHONE_NUMBER)
    assert a.replacement(default, ColumnKind.TEXT, "07911 123456", 0).startswith("+1-")


def test_scrub_finds_every_packs_numbers() -> None:
    a = Anonymizer(KEY, (Locale.US, Locale.GB))
    note = "Ring 07911 123456 or (617) 222-3344, or +44 207 946 0958 from abroad."
    out = a.scrub((ScrubKind.PHONE_NUMBER,), note)
    assert a.fake(FakerKind.PHONE_NUMBER, "07911 123456", locale=Locale.GB) in out
    assert a.fake(FakerKind.PHONE_NUMBER, "(617) 222-3344") in out
    assert a.fake(FakerKind.PHONE_NUMBER, "+44 207 946 0958", locale=Locale.GB) in out
    assert out.startswith("Ring 07700 900")
    assert BOTH.detect(out) == ()
    us_only = Anonymizer(KEY).scrub((ScrubKind.PHONE_NUMBER,), note)
    assert "07911 123456" in us_only


CARD_NUMBERS = (
    "4111 1111 1111 1111",
    "5555-5555-5555-4444",
    "378282246310005",
    "3782 822463 10005",
    "6011111111111117",
    "3530 1113 3330 0000",
)
"""Test card numbers in the brands' printed and bare forms."""
NATIONAL_IDS = {
    Locale.US: ("123-45-6789", "219-09-9999"),
    Locale.GB: ("AB 12 34 56 C", "CE987654B"),
}
"""National identifiers in each pack's issued ranges."""
NATIONAL_KINDS = {Locale.US: Detector.US_SSN, Locale.GB: Detector.GB_NINO}
PATTERN_KINDS = tuple(k for k in ScrubKind if k not in MODEL_KINDS)
"""The kinds scrub finds without a model."""


@pytest.mark.parametrize("locales", [(Locale.US,), (Locale.GB,), (Locale.US, Locale.GB)])
def test_scrub_replaces_cards_and_national_ids_so_the_scan_passes(
    locales: tuple[Locale, ...],
) -> None:
    detectors = Detectors(packs(locales))
    ids = [(locale, value) for locale in locales for value in NATIONAL_IDS[locale]]
    values = ["ann@realmail.net", "617-222-3344", *CARD_NUMBERS, *(value for _, value in ids)]
    if Locale.GB in locales:
        values.append("07911 123456")
    text = "Ticket: " + "; ".join(f"item {value}" for value in values) + "."
    kinds = {Detector.EMAIL, Detector.PHONE, Detector.PAYMENT_CARD}
    assert set(detectors.detect(text)) == kinds | {NATIONAL_KINDS[locale] for locale in locales}
    a = Anonymizer(KEY, locales)
    out = a.scrub(PATTERN_KINDS, text)
    assert detectors.detect(out) == (), out
    assert out.startswith("Ticket: item ")
    assert out.count("; item ") == len(values) - 1
    for card in CARD_NUMBERS:
        assert card not in out
        assert a.fake(FakerKind.CREDIT_CARD, card) in out
    for locale, value in ids:
        assert value not in out
        assert a.fake(FakerKind.NATIONAL_ID, value, locale=locale) in out


def test_scrub_replaces_only_the_kinds_it_lists() -> None:
    a = Anonymizer(KEY, (Locale.US, Locale.GB))
    text = "card 4111 1111 1111 1111, ssn 123-45-6789, nino AB 12 34 56 C"
    cards = a.scrub((ScrubKind.CREDIT_CARD,), text)
    assert "4111 1111 1111 1111" not in cards
    assert cards.endswith("ssn 123-45-6789, nino AB 12 34 56 C")
    ids = a.scrub((ScrubKind.NATIONAL_ID,), text)
    assert ids.startswith("card 4111 1111 1111 1111, ssn 000-")
    assert "nino QQ " in ids
    # Numbers the scan doesn't count are left alone: a wrong check digit, a
    # never-issued area, a lower-case NINO.
    kept = "4111 1111 1111 1112, 000-12-3456, ab 12 34 56 c"
    assert a.scrub(PATTERN_KINDS, kept) == kept


def test_scrub_replaces_emails_before_the_numbers_beside_them() -> None:
    a = Anonymizer(KEY, (Locale.US, Locale.GB))
    for text in ("(212) 555-0123john@gmail.com", "020 7946 0958bob@gmail.com"):
        out = a.scrub(PATTERN_KINDS, text)
        assert "gmail" not in out
        assert BOTH.detect(out) == (), out


def test_scrubbed_cards_and_national_ids_are_deterministic() -> None:
    kinds = PATTERN_KINDS
    a = Anonymizer(KEY, (Locale.US, Locale.GB))
    text = "card 4111 1111 1111 1111, ssn 123-45-6789, nino AB 12 34 56 C"
    out = a.scrub(kinds, text)
    assert Anonymizer(KEY, (Locale.US, Locale.GB)).scrub(kinds, text) == out
    assert Anonymizer(b"j" * 32, (Locale.US, Locale.GB)).scrub(kinds, text) != out
    # The same values written another way get the same digits.
    other = a.scrub(kinds, "4111-1111-1111-1111 / 123-45-6789 / AB123456C")
    assert re.sub(r"\D", "", other) == re.sub(r"\D", "", out)
    # A value in text gets the fake it gets in a column of its own.
    rule = FakerRule(faker=FakerKind.CREDIT_CARD)
    column = a.mapping(rule, ColumnKind.TEXT, ["4111111111111111"], unique=True)
    assert a.scrub(kinds, "card 4111111111111111.") == f"card {column['4111111111111111']}."
    assert column["4111111111111111"] == re.sub(r"\D", "", other)[:16]


def test_credit_card_fakes_fail_the_luhn_check_and_keep_their_layout() -> None:
    a = Anonymizer(KEY)
    for card in CARD_NUMBERS:
        fake = a.fake(FakerKind.CREDIT_CARD, card)
        assert re.sub(r"\d", "0", fake) == re.sub(r"\d", "0", card)
        digits = re.sub(r"\D", "", fake)
        assert not luhn(digits)
        assert any(brand.issues(digits) for brand in CARDS)
        assert US.detect(fake) == ()
    for index in range(200):
        digits = a.fake(FakerKind.CREDIT_CARD, str(4000_0000_0000_0000 + index))
        assert len(digits) == 16
        assert not luhn(digits)
    loose = a.fake(FakerKind.CREDIT_CARD, "card ending 1111")
    assert loose.isdigit()
    assert len(loose) in {15, 16}


def test_a_pack_without_national_ids_or_cards_has_no_such_fakes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bare = replace(PACKS[Locale.US], national_id=None, cards=())
    monkeypatch.setattr(anonymize, "PACKS", {**PACKS, Locale.US: bare})
    a = Anonymizer(KEY)
    for kind in (FakerKind.NATIONAL_ID, FakerKind.CREDIT_CARD):
        with pytest.raises(AnonymizeError, match=f"the us locale pack has no {kind} fakes"):
            a.fake(kind, "123-45-6789")
    text = "ssn 123-45-6789"
    assert a.scrub((ScrubKind.NATIONAL_ID,), text) == text


def test_scrub_needs_a_pack_that_finds_each_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    bare = replace(PACKS[Locale.US], national_id=None, cards=())
    monkeypatch.setattr(planner, "PACKS", {**PACKS, Locale.US: bare})
    body = "anonymize:\n  users:\n    note:\n      scrub: [email, credit_card, national_id]\n"
    assert problems(body) == tuple(
        f"public.users.note: scrub cannot find {kind}: no locale pack in"
        f" verify.pii_scan.locales (us) has a detector for it; list one that has, such as gb"
        for kind in ("credit_card", "national_id")
    )
    listed = body + "verify:\n  pii_scan:\n    locales: [us, gb]\n"
    assert len(planned(listed).anonymization) == 1
    fakers = (
        "anonymize:\n  users:\n    note:\n      faker: credit_card\n"
        "    name:\n      faker: national_id\n"
    )
    assert problems(fakers) == (
        "public.users.note: the us locale pack has no card brands; name one that has, such as gb",
        "public.users.name: the us locale pack has no national IDs; name one that has, such as gb",
    )


def test_hashes_avoid_every_packs_detectors() -> None:
    rule = HashRule(hash=HashOptions(length=23))
    us, gb = Anonymizer(KEY), Anonymizer(KEY, (Locale.GB,))
    # Under KEY, this value's first 23-character hash is a valid IBAN of the UAE.
    value = "tok-119155"
    assert GB.detect(gb.hash(value, 23, ColumnKind.TEXT)) == (Detector.IBAN,)
    assert us.mapping(rule, ColumnKind.TEXT, [value], unique=False) == {
        value: gb.hash(value, 23, ColumnKind.TEXT)
    }
    assert gb.mapping(rule, ColumnKind.TEXT, [value], unique=False) == {
        value: gb.hash(value, 23, ColumnKind.TEXT, attempt=1)
    }


def test_spec_locales() -> None:
    spec = parse_spec("name: shop\nsources: {app: {engine: postgres}}\n")
    assert spec.verify.pii_scan.locales == (Locale.US,)
    for body, problem in (
        ("[fr]", "Input should be 'us' or 'gb'"),
        ("[]", "at least 1 item"),
        ("[us, gb, us]", "names us more than once"),
    ):
        with pytest.raises(SpecError) as caught:
            parse_spec(
                "name: shop\nsources: {app: {engine: postgres}}\n"
                f"verify: {{pii_scan: {{locales: {body}}}}}\n"
            )
        assert any(problem in message for _, message in caught.value.details), caught.value


def test_the_plan_records_the_packs() -> None:
    assert planned().locales == (Locale.US,)
    result = planned(
        """
verify:
  pii_scan:
    locales: [gb, us]
anonymize:
  users:
    email:
      faker: iban
    note:
      paths:
        $.phone:
          faker: phone_number
          locale: us
"""
    )
    assert result.locales == (Locale.GB, Locale.US)


def test_the_plan_checks_each_rules_pack() -> None:
    assert problems(
        """
anonymize:
  users:
    email:
      faker: iban
    note:
      paths:
        $.phone:
          faker: phone_number
          locale: gb
        $.n:
          null: {}
"""
    ) == (
        "public.users.email: the us locale pack has no IBANs; name one that has, such as gb",
        (
            "public.users.note: the gb locale pack is not in verify.pii_scan.locales (us); "
            "add it there, so the scan knows its fakes"
        ),
    )


def name_scan(locales: tuple[Locale, ...], *documents: object) -> set[tuple[str, Detector]]:
    """What a column of JSON documents is flagged for, in a table of customers."""
    scanner = ColumnScan(Detectors(packs(locales)), "customers", "profile", {})
    for document in documents:
        for _ in range(REPEATS):
            scanner.add(json.dumps(document))
    return set(scanner.findings())


@pytest.mark.parametrize("locale", list(PACKS))
def test_name_and_address_fakes_pass_the_scan_under_their_keys(locale: Locale) -> None:
    a = Anonymizer(KEY, (locale,))
    documents = [
        {
            "first_name": a.fake(FakerKind.FIRST_NAME, f"First{i}"),
            "lastName": a.fake(FakerKind.LAST_NAME, f"LAST{i}"),
            "full_name": a.fake(FakerKind.NAME, f"name {i}"),
            "name": a.fake(FakerKind.NAME, f"Name {i}"),
            "user_name": a.fake(FakerKind.USER_NAME, f"user{i}"),
            "address": a.fake(FakerKind.STREET_ADDRESS, f"{i} Main St"),
            "street": a.fake(FakerKind.STREET_ADDRESS, f"{i} HIGH STREET"),
        }
        for i in range(300)
    ]
    assert name_scan((locale,), *documents) == set()


def test_names_and_addresses_outside_the_vocabulary_fail() -> None:
    first, surname, street = (ENGLISH_VOCABULARY.words(name)[0] for name in Words)
    passing = {
        "first_name": first.upper(),
        "full_name": f"Dr. {first} {surname} Jr.",
        "contact_name": f"Mr and Mrs {surname.lower()}",
        "last_name": "a1b2c3d4e5f6",
        "address": f"12B {street} Ave, Apt 4",
        "street": f"{street} Avenue",
        "address_line2": "Unit 7",
        "address2": f"{first}.{surname}@example.org".lower(),
        "billing_address": "https://example.com/billing",
        "zip": "60601",
    }
    assert name_scan((Locale.US,), passing) == {("$.zip", Detector.POSTCODE)}
    failing = {
        "first_name": "Mary",
        "full_name": f"{first} O'Brien",
        "last_name": "deadbeef",
        "address": f"12 {street} Gardens",
        "street": "12 Main St",
    }
    assert name_scan((Locale.US,), failing) == {
        ("$.first_name", Detector.PERSONAL_NAME),
        ("$.full_name", Detector.PERSONAL_NAME),
        ("$.last_name", Detector.PERSONAL_NAME),
        ("$.address", Detector.STREET_ADDRESS),
        ("$.street", Detector.STREET_ADDRESS),
    }
    # Each pack's street words: Gardens is a UK street suffix.
    assert ("$.address", Detector.STREET_ADDRESS) not in name_scan(
        (Locale.US, Locale.GB), {"address": f"12 {street} Gardens"}
    )
    assert Detector.PERSONAL_NAME not in WARNINGS
    assert Detector.STREET_ADDRESS not in WARNINGS


def test_the_vocabulary() -> None:
    lists = {name: ENGLISH_VOCABULARY.words(name) for name in Words}
    assert {name: len(found) for name, found in lists.items()} == {
        Words.FIRST_NAMES: 4000,
        Words.SURNAMES: 6000,
        Words.STREETS: 2000,
    }
    every = [word.casefold() for found in lists.values() for word in found]
    assert len(set(every)) == len(every)
    assert all(
        re.fullmatch(r"[A-Z][a-z]{3,10}", word) for found in lists.values() for word in found
    )
    assert all(list(found) == sorted(found) for found in lists.values())
    assert not {"mary", "john", "smith", "garcia", "oak", "main"} & set(every)


def test_allowances_name_kinds_of_listed_packs() -> None:
    assert problems(
        """
verify:
  pii_scan:
    allow:
      users.email:
        gb-nino: ["%"]
"""
    ) == (
        (
            "verify.pii_scan.allow.users.email: the scan reports gb-nino only with the gb locale"
            " pack, which verify.pii_scan.locales does not list"
        ),
    )
    result = planned(
        """
verify:
  pii_scan:
    locales: [us, gb]
    allow:
      users.email:
        iban: ["%"]
"""
    )
    assert [a.kind for a in result.pii_allow] == [Detector.IBAN]
