# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import json
import re
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import pytest

from datadouble.anonymize import AnonymizeError, Anonymizer, ValueRule, new_key, normalized
from datadouble.catalog import ColumnKind, Limit, LimitUnit
from datadouble.locales import PACKS, Detector, packs
from datadouble.pii import (
    REPEATS,
    WARNINGS,
    Allowed,
    ColumnScan,
    Detectors,
    Findings,
    allowed,
    like_pattern,
)
from datadouble.secrets import SecretError, resolve_secret
from datadouble.spec import (
    EnvSecret,
    FakerKind,
    FakerRule,
    FileSecret,
    FormatPreservingOptions,
    FormatPreservingRule,
    HashOptions,
    HashRule,
    Locale,
    PathsRule,
    ScrubKind,
    ScrubRule,
)

KEY = b"k" * 32
US = Detectors(packs((Locale.US,)))
detect = US.detect
detect_field = US.field


FAKES = [
    (locale, kind)
    for locale, pack in PACKS.items()
    for kind in FakerKind
    if kind is not FakerKind.IBAN or pack.iban is not None
]
"""Every faker kind of every pack."""


@pytest.mark.parametrize(("locale", "kind"), FAKES)
def test_fake_values_are_deterministic_and_keyed(locale: Locale, kind: FakerKind) -> None:
    one, two = Anonymizer(KEY, (locale,)), Anonymizer(KEY, (locale,))
    assert one.fake(kind, "alice") == two.fake(kind, "alice")
    other = Anonymizer(b"x" * 32, (locale,))
    values = {other.fake(kind, f"v{i}") for i in range(20)} | {one.fake(kind, "alice")}
    assert len(values) > 1
    assert Detectors(packs((locale,))).detect(one.fake(kind, "alice")) == ()


def test_fake_values_look_right() -> None:
    a = Anonymizer(KEY)
    assert a.fake(FakerKind.EMAIL, "x").split("@")[1] in {
        "example.com",
        "example.net",
        "example.org",
    }
    assert a.fake(FakerKind.PHONE_NUMBER, "x").startswith("+1-")
    assert a.fake(FakerKind.IPV4, "x").startswith("192.0.2.")
    assert a.fake(FakerKind.URL, "x").startswith("https://example.")
    assert len(a.fake(FakerKind.DATE_OF_BIRTH, "x")) == 10
    assert a.fake(FakerKind.FIRST_NAME, "x") != a.fake(FakerKind.FIRST_NAME, "x", attempt=1)


@pytest.mark.parametrize(
    ("kind", "inputs"),
    [
        (FakerKind.EMAIL, ["alice@example.net", "Alice@Example.NET", "  alice@example.net "]),
        (FakerKind.PHONE_NUMBER, ["2175551234", "(217) 555-1234", "+1 217.555.1234"]),
        (FakerKind.LAST_NAME, ["Smith", "SMITH", " smith "]),
        (FakerKind.STREET_ADDRESS, ["12 Main St", "12  MAIN  ST"]),
    ],
)
def test_inputs_that_normalize_alike_share_a_fake(kind: FakerKind, inputs: list[str]) -> None:
    a = Anonymizer(KEY)
    fakes = {normalized(kind, a.fake(kind, value), PACKS[Locale.US]) for value in inputs}
    assert len(fakes) == 1


def test_exact_kinds_are_not_normalized() -> None:
    a = Anonymizer(KEY)
    us = PACKS[Locale.US]
    assert normalized(FakerKind.URL, " https://A.example/ ", us) == " https://A.example/ "
    assert a.fake(FakerKind.TEXT, "Hello") != a.fake(FakerKind.TEXT, "hello")


def test_fakes_follow_the_input_case() -> None:
    a = Anonymizer(KEY)
    upper = a.fake(FakerKind.EMAIL, "ALICE@EXAMPLE.NET")
    assert upper == upper.upper()
    assert upper.lower() == a.fake(FakerKind.EMAIL, "alice@example.net")
    assert a.fake(FakerKind.FIRST_NAME, "alice").islower()
    assert a.fake(FakerKind.FIRST_NAME, "ALICE").isupper()
    assert a.fake(FakerKind.FIRST_NAME, "Alice")[0].isupper()
    assert not detect(upper)


@pytest.mark.parametrize(
    ("value", "pattern"),
    [
        ("2175551234", r"[2-9]\d\d55501\d\d"),
        ("(217) 555-1234", r"\([2-9]\d\d\) 555-01\d\d"),
        ("217.555.1234", r"[2-9]\d\d\.555\.01\d\d"),
        ("+1 217 555 1234", r"\+1 [2-9]\d\d 555 01\d\d"),
        ("12175551234", r"1[2-9]\d\d55501\d\d"),
        ("+44 20 7946 0958", r"\+1-[2-9]\d\d-555-01\d\d"),
        ("unknown", r"\+1-[2-9]\d\d-555-01\d\d"),
        ("Alice cell 217-555-1234", r"\+1-[2-9]\d\d-555-01\d\d"),
        ("2175551234 (mobile)", r"\+1-[2-9]\d\d-555-01\d\d"),
    ],
)
def test_phone_numbers_keep_their_layout(value: str, pattern: str) -> None:
    fake = Anonymizer(KEY).fake(FakerKind.PHONE_NUMBER, value)
    assert re.fullmatch(pattern, fake)
    assert not detect(fake)


def test_hash() -> None:
    a = Anonymizer(KEY)
    assert a.hash("x", 12, ColumnKind.TEXT) == Anonymizer(KEY).hash("x", 12, ColumnKind.TEXT)
    assert len(a.hash("x", 12, ColumnKind.TEXT)) == 12
    number = int(a.hash("x", 12, ColumnKind.INTEGER))
    assert 0 <= number < 2**31
    assert a.hash("x", 12, ColumnKind.TEXT) != a.hash("x", 12, ColumnKind.TEXT, attempt=1)


def test_hashes_never_look_like_personal_data() -> None:
    a = Anonymizer(KEY)
    # Under KEY, this value's first 16-character hash is all digits: a Visa number.
    first = a.hash("tok-20863", 16, ColumnKind.TEXT)
    assert detect(first) == (Detector.PAYMENT_CARD,)
    rule = HashRule(hash=HashOptions(length=16))
    mapping = a.mapping(rule, ColumnKind.TEXT, ["tok-20863"], unique=False)
    assert mapping["tok-20863"] == a.hash("tok-20863", 16, ColumnKind.TEXT, attempt=1)
    assert not detect(mapping["tok-20863"])


def test_format_preserving() -> None:
    a = Anonymizer(KEY)
    out = a.preserve_format("Ab-12 cD/" + "9" * 40, luhn=False)
    assert len(out) == 49
    assert out[0].isupper()
    assert out[1].islower()
    assert out[2] == "-"
    assert out[3:5].isdigit()
    assert out[5] == " "
    assert out[8] == "/"
    card = a.preserve_format("4111 1111 1111 1111", luhn=True)
    assert detect(card) == (Detector.PAYMENT_CARD,)
    assert a.preserve_format("no digits", luhn=True).replace(" ", "").isalpha()


def test_mapping_unique_and_shared() -> None:
    a = Anonymizer(KEY)
    rule = FakerRule(faker=FakerKind.FIRST_NAME)
    values = [f"name{i}" for i in range(300)]
    mapping = a.mapping(rule, ColumnKind.TEXT, values, unique=True)
    assert len(set(mapping.values())) == 300
    assert mapping == a.mapping(rule, ColumnKind.TEXT, reversed(values), unique=True)
    plain = a.mapping(
        HashRule(hash=HashOptions(length=8)), ColumnKind.TEXT, ["a", "a", "b"], unique=False
    )
    assert set(plain) == {"a", "b"}
    fpe = a.mapping(
        FormatPreservingRule(format_preserving=FormatPreservingOptions()),
        ColumnKind.TEXT,
        ["12"],
        unique=False,
    )
    assert fpe["12"].isdigit()


def test_mapping_fails_when_values_run_out() -> None:
    class Constant(Anonymizer):
        def replacement(self, rule: ValueRule, kind: ColumnKind, value: str, attempt: int) -> str:
            return "same-1"

    rule = HashRule(hash=HashOptions())
    with pytest.raises(AnonymizeError, match="unique replacement"):
        Constant(KEY).mapping(rule, ColumnKind.TEXT, ["a", "b"], unique=True)
    assert Constant(KEY).mapping(rule, ColumnKind.TEXT, ["a", "b"], unique=False) == {
        "a": "same-1",
        "b": "same-1",
    }


def test_hashes_always_hold_a_digit() -> None:
    class Lettered(Anonymizer):
        def hash(self, value: str, length: int, kind: ColumnKind, attempt: int = 0) -> str:
            return "deadbeef" if attempt == 0 else f"dead{attempt}eef"

    rule = HashRule(hash=HashOptions(length=8))
    assert Lettered(KEY).mapping(rule, ColumnKind.TEXT, ["a"], unique=False) == {"a": "dead1eef"}
    inside = PathsRule.model_validate_json('{"paths": {"$.n": {"hash": {"length": 8}}}}')
    assert Lettered(KEY).rewrite_json(inside, '{"n": "Ann"}') == '{"n": "dead1eef"}'


def test_new_key() -> None:
    first, second = new_key(), new_key()
    assert len(first) == 32
    assert first != second


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("mary.smith@sakilacustomer.org", (Detector.EMAIL,)),
        ("write to jo@example.com or a@b.test", ()),
        ("x@sub.example.org", ()),
        ("card 4111 1111 1111 1111 ok", (Detector.PAYMENT_CARD,)),
        ("4111-1111-1111-1112", ()),
        ("4111111111111111", (Detector.PAYMENT_CARD,)),
        ("3782 822463 10005", (Detector.PAYMENT_CARD,)),
        ("4111 1111-1111 1111", ()),
        ("0000000000000000", ()),
        ("5555555555554444 371449635398431 6011111111111117", (Detector.PAYMENT_CARD,)),
        ("3530111333300000 30569309025904", (Detector.PAYMENT_CARD,)),
        ("2223003122003222", (Detector.PAYMENT_CARD,)),
        ("site 1234567890123452 ad 7992739871300", ()),
        ("4111111111111111110 4222222222222 30569309025904", ()),
        ("41111111111111111", ()),
        ("abc4111111111111111 4111111111111111x id_4111111111111111", ()),
        ("ssn 123-45-6789", (Detector.US_SSN,)),
        ("123-45-6789", (Detector.US_SSN,)),
        ("000-12-3456 666-12-3456 900-12-3456 123-00-4567 123-45-0000", ()),
        ("call (617) 222-3344", (Detector.PHONE,)),
        ("+44 617.222.3344", (Detector.PHONE,)),
        ("+1-617-555-0142", ()),
        ("6172223344", ()),
        ("+16172223344", (Detector.PHONE,)),
        ("+16175550142", ()),
        ("+442079460958", (Detector.PHONE,)),
        ("film 2006-02-15", ()),
        ("from 8.8.8.8 at 10:20:30", (Detector.IP_ADDRESS,)),
        ("http://8.8.8.8:8080/", (Detector.IP_ADDRESS,)),
        ("0.0.0.0 127.0.0.1 10.0.0.1 172.16.0.1 192.168.1.1 192.0.2.7", ()),
        ("198.51.100.7 203.0.113.7 100.64.0.1 169.254.0.1 224.0.0.1", ()),
        ("version 1.2.3.4.5, v1.2.3.4 and 300.1.1.1", ()),
        ("2606:4700::1111", (Detector.IP_ADDRESS,)),
        ("::ffff:8.8.8.8", (Detector.IP_ADDRESS,)),
        ("::ffff:10.0.0.1", ()),
        ("Mozilla/5.0 Chrome/120.0.0.0 Safari/537.36", ()),
        ("cafe:: and abc::def", ()),
        ("+1000000000", ()),
        ("2001:db8::1 ::1 fe80::1 fd00::1 ::", ()),
        ("at 12:30:45, MAC 00:1a:2b:3c:4d:5e, std::vector", ()),
    ],
)
def test_detect(value: str, expected: tuple[Detector, ...]) -> None:
    assert detect(value) == expected


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("phone", "6172223344", (Detector.PHONE,)),
        ("mobileNumber", "16172223344", (Detector.PHONE,)),
        ("cell_phone", " 6172223344 ", (Detector.PHONE,)),
        ("phone", "6175550142", ()),
        ("phone", "1172223344", ()),
        ("phone", "call 6172223344", ()),
        ("order_id", "6172223344", (Detector.POSSIBLE_PHONE,)),
        ("cellar", "6172223344", (Detector.POSSIBLE_PHONE,)),
        ("cell_id", "6172223344", (Detector.POSSIBLE_PHONE,)),
        ("order_id", "1172223344", ()),
        ("phone", "x@realmail.net", (Detector.EMAIL,)),
    ],
)
def test_detect_field(name: str, value: str, expected: tuple[Detector, ...]) -> None:
    assert detect_field(name, value) == expected


def scan(
    column: str,
    *values: str,
    allow: Mapping[str, list[re.Pattern[str]]] | None = None,
    kinds: Allowed | None = None,
    table: str = "events",
    copies: int = REPEATS,
    detectors: Detectors = US,
) -> Findings:
    """Findings for a column holding ``copies`` of each value, counted once each."""
    every: Allowed = {(path, None): patterns for path, patterns in (allow or {}).items()}
    scanner = ColumnScan(detectors, table, column, {**every, **(kinds or {})})
    for value in values:
        for _ in range(copies):
            scanner.add(value)
    return Counter({key: count // copies for key, count in scanner.findings().items()})


def test_scan_whole_values() -> None:
    assert scan("phone", "6172223344") == {("", Detector.PHONE): 1}
    assert scan("order_id", "6172223344") == {("", Detector.POSSIBLE_PHONE): 1}
    assert scan("body", "{not json") == {}
    assert scan("body", '"x@realmail.net"') == {("", Detector.EMAIL): 1}
    assert scan("body", "x@realmail.net", allow={"": [like_pattern("%@realmail.net")]}) == {}


def test_scan_json_documents() -> None:
    document = {
        "user": {
            "firstName": "Ann",
            "last_name": "N/A",
            "Email": "ann@realmail.net",
            "phones": ["6172223344", 6172223345, "6175550142"],
            "zip": "60601",
            "postcode": 60601,
            "ip": "8.8.8.8",
            "address": {"street": "12 Elm St", "city": "Springfield"},
            "dob": "xxxx",
        },
        "payload": json.dumps({"contact": {"email": "bo@realmail.net"}}),
        "by_email": {"cy@realmail.net": {"seen": 1}},
        "Odd Key": [{"birthDate": "1990-01-01"}],
        "order": {"ref": "6172223344", "id": 6172223346},
        "flag": True,
    }
    assert scan("data", json.dumps(document)) == {
        ("$.user.firstName", Detector.PERSONAL_NAME): 1,
        ("$.user.Email", Detector.EMAIL): 1,
        ("$.user.phones[*]", Detector.PHONE): 2,
        ("$.user.zip", Detector.POSTCODE): 1,
        ("$.user.postcode", Detector.POSTCODE): 1,
        ("$.user.ip", Detector.IP_ADDRESS): 1,
        ("$.user.address.street", Detector.STREET_ADDRESS): 1,
        ("$.payload.contact.email", Detector.EMAIL): 1,
        ("$.by_email.*", Detector.EMAIL): 1,
        ("$.*[*].birthDate", Detector.DATE_OF_BIRTH): 1,
        ("$.order.ref", Detector.POSSIBLE_PHONE): 1,
        ("$.order.id", Detector.POSSIBLE_PHONE): 1,
    }


@pytest.mark.parametrize(
    ("table", "document", "personal"),
    [
        ("products", {"name": "Widget", "sku": "w-1"}, False),
        ("customers", {"name": "Ann Lee"}, True),
        ("events", {"customer": {"name": "Ann Lee"}}, True),
        ("events", {"contacts": [{"name": "Ann Lee"}]}, True),
        ("events", {"item": {"name": "Ann Lee", "email": "ann@example.com"}}, True),
        ("events", {"item": {"name": "Ann Lee", "phone": "+1-617-555-0100"}}, True),
        ("events", {"item": {"name": "Widget", "sku": "w-1"}}, False),
        ("events", {"customer_name": "Ann Lee"}, True),
        ("events", {"product_name": "Ann Lee"}, False),
    ],
)
def test_a_bare_name_needs_a_person(table: str, document: object, personal: bool) -> None:
    found = scan("data", json.dumps(document), table=table)
    assert any(kind is Detector.PERSONAL_NAME for _, kind in found) is personal


def test_paths_name_only_keys_that_repeat() -> None:
    def document(user: str) -> str:
        return json.dumps({"by_user": {user: {"ip": "8.8.8.8"}}})

    keyed = [document(f"user{i}") for i in range(20)]
    assert scan("data", *keyed, copies=1) == {("$.by_user.*.ip", Detector.IP_ADDRESS): 20}
    scanner = ColumnScan(US, "events", "data", {})
    for _ in range(REPEATS):
        scanner.add(document("jsmith"))
    for i in range(REPEATS * 100):
        scanner.add(json.dumps({"by_user": {}, "ip": i}))
    # jsmith appears in ten documents, but under 1% of them.
    assert scanner.findings() == {("$.by_user.*.ip", Detector.IP_ADDRESS): REPEATS}


def test_paths_forget_keys_seen_once_when_there_are_too_many() -> None:
    scanner = ColumnScan(US, "events", "data", {})
    for i in range(200_001):
        scanner.keys[f"k{i}"] = 1
    scanner.keys["ip"] = 5
    scanner.add(json.dumps({"x": 1}))
    assert scanner.keys == {"ip": 5}


def test_scan_checks_too_deep_documents_whole() -> None:
    deep = "[" * 5000 + '"x@realmail.net"' + "]" * 5000
    assert scan("body", deep) == {("", Detector.EMAIL): 1}


def test_scan_allows_by_json_path() -> None:
    document = json.dumps(
        {
            "user": {"email": "ann@company.com", "phone": "6172223344", "fax": 6172223345},
            "by_email": {"cy@realmail.net": 1},
            "payload": json.dumps({"email": "bo@company.com"}),
        }
    )
    allow = {
        "$.user.email": [like_pattern("%@company.com")],
        "$.*.phone": [like_pattern("617%")],
        "$.user.fax": [like_pattern("617%")],
        "$.by_email.*": [like_pattern("%@realmail.net")],
        "$.payload.email": [like_pattern("%@company.com")],
        "$.user[*]": [like_pattern("%")],
    }
    assert scan("data", document, allow=allow) == {}
    assert scan("data", document, allow={"": [like_pattern("%")]}) == {}


def test_allow_paths_take_the_paths_rule_syntax() -> None:
    document = json.dumps(
        {
            "phones": ["6172223344", "6172223345", "6172223346"],
            "first name": "x@realmail.net",
            "ips": {"a": "8.8.8.8", "b": "8.8.4.4"},
        }
    )
    allow = {
        "$.phones[0]": [like_pattern("%")],
        "$.phones[-1]": [like_pattern("%")],
        '$["first name"]': [like_pattern("%")],
        "$.ips.*": [like_pattern("8.8.%")],
    }
    assert scan("data", document, allow=allow) == {("$.phones[*]", Detector.PHONE): 1}
    assert (
        scan("data", document, allow={"$.ips[0]": [like_pattern("%")]})[
            ("$.ips.a", Detector.IP_ADDRESS)
        ]
        == 1
    )
    assert scan("data", document, allow={"$.phones[5]": [like_pattern("%")]}) == {
        ("$.phones[*]", Detector.PHONE): 3,
        ("$.*", Detector.EMAIL): 1,
        ("$.*", Detector.PERSONAL_NAME): 1,
        ("$.ips.a", Detector.IP_ADDRESS): 1,
        ("$.ips.b", Detector.IP_ADDRESS): 1,
    }
    assert scan("data", document, allow={"$.*[*]": [like_pattern("617%")]}) == {
        ("$.*", Detector.EMAIL): 1,
        ("$.*", Detector.PERSONAL_NAME): 1,
        ("$.ips.a", Detector.IP_ADDRESS): 1,
        ("$.ips.b", Detector.IP_ADDRESS): 1,
    }


def test_scan_allows_by_kind() -> None:
    document = json.dumps({"SiteId": "4111111111111111", "contact": "x@realmail.net"})
    site: Allowed = {("$.SiteId", Detector.PAYMENT_CARD): [like_pattern("%")]}
    assert scan("data", document, kinds=site) == {("$.contact", Detector.EMAIL): 1}
    wrong_kind: Allowed = {("$.SiteId", Detector.EMAIL): [like_pattern("%")]}
    assert ("$.SiteId", Detector.PAYMENT_CARD) in scan("data", document, kinds=wrong_kind)
    column: Allowed = {("", Detector.PAYMENT_CARD): [like_pattern("%")]}
    assert scan("data", document, kinds=column) == {("$.contact", Detector.EMAIL): 1}
    assert scan("card", "4111111111111111", kinds=column) == {}
    keys: Allowed = {("$.*", Detector.EMAIL): [like_pattern("%")]}
    assert scan("data", json.dumps({"a@realmail.net": 6172223344}), kinds=keys) == {
        ("$.*", Detector.POSSIBLE_PHONE): 1
    }


@pytest.mark.parametrize("locale", list(PACKS))
def test_fake_values_pass_the_scan_except_as_warnings(locale: Locale) -> None:
    a = Anonymizer(KEY, (locale,))
    values = {kind: a.fake(kind, "alice") for each, kind in FAKES if each is locale}
    found = scan("data", json.dumps(values), detectors=Detectors(packs((locale,))))
    assert {kind for _, kind in found} <= WARNINGS


def test_like_patterns() -> None:
    company = like_pattern("%@company.com")
    assert allowed("ops@company.com", [company])
    assert not allowed("ops@company.co", [company])
    assert like_pattern("a_c").fullmatch("abc")
    assert like_pattern(r"100\%").fullmatch("100%")
    assert not like_pattern(r"100\%").fullmatch("1000")
    assert like_pattern("x\\").fullmatch("x\\")
    assert not allowed("x", [])


def test_secrets(tmp_path: Path) -> None:
    assert resolve_secret(EnvSecret(env="K"), {"K": "v"}) == "v"
    with pytest.raises(SecretError, match="K is not set"):
        resolve_secret(EnvSecret(env="K"), {"K": ""})
    path = tmp_path / "key"
    path.write_text("value\n", encoding="utf-8")
    assert resolve_secret(FileSecret(file=path)) == "value"
    with pytest.raises(SecretError, match="cannot read secret file"):
        resolve_secret(FileSecret(file=tmp_path / "missing"))


NOTE = (
    "Call Alice at (217) 555-1234 or 217.555.9876, or write to Alice@Example.NET. "
    "Order 123456789012 shipped 2024-05-01; ref 2175551234x."
)


def test_scrub_replaces_emails_and_phone_numbers_in_text() -> None:
    a = Anonymizer(KEY)
    both = (ScrubKind.EMAIL, ScrubKind.PHONE_NUMBER)
    out = a.scrub(both, NOTE)
    assert out.startswith("Call Alice at ")
    assert a.fake(FakerKind.PHONE_NUMBER, "(217) 555-1234") in out
    assert a.fake(FakerKind.PHONE_NUMBER, "217.555.9876") in out
    assert a.fake(FakerKind.EMAIL, "alice@example.net").upper() not in out
    assert a.fake(FakerKind.EMAIL, "Alice@Example.NET") in out
    assert "Order 123456789012 shipped 2024-05-01;" in out
    assert "ref 2175551234x." not in out
    assert not detect(out)
    assert a.scrub((ScrubKind.EMAIL,), NOTE).count("555-1234") == 1
    assert "Alice@Example.NET" in a.scrub((ScrubKind.PHONE_NUMBER,), NOTE)
    assert a.scrub(both, "nothing to see") == "nothing to see"
    for stored in ("+12175551234", "12175551234", "+1 (217) 555-1234"):
        scrubbed = a.scrub(both, f"tel {stored}.")
        assert scrubbed == f"tel {a.fake(FakerKind.PHONE_NUMBER, stored)}."
        assert scrubbed[4] == stored[0]
    assert a.scrub(both, "id 312175551234") == "id 312175551234"


def test_scrubbing_long_text_without_an_address_is_fast() -> None:
    blob = "a" * 200_000
    started = time.perf_counter()
    assert Anonymizer(KEY).scrub((ScrubKind.EMAIL,), blob) == blob
    assert time.perf_counter() - started < 2


def test_scrub_through_the_mapping_and_inside_json() -> None:
    a = Anonymizer(KEY)
    rule = ScrubRule(scrub=(ScrubKind.PHONE_NUMBER,))
    mapping = a.mapping(rule, ColumnKind.TEXT, ["call 2175551234", "none"], unique=False)
    assert mapping == {
        "call 2175551234": "call " + a.fake(FakerKind.PHONE_NUMBER, "2175551234"),
        "none": "none",
    }
    inside = PathsRule.model_validate_json('{"paths": {"$.note": {"scrub": ["email"]}}}')
    rewritten = a.rewrite_json(inside, '{"note": "mail bob@example.net today"}')
    assert rewritten == json.dumps(
        {"note": f"mail {a.fake(FakerKind.EMAIL, 'bob@example.net')} today"}
    )


def test_limits_measure_and_cut_on_whole_characters() -> None:
    text = "a\u00e9\U0001f600b"
    characters = Limit(size=2, unit=LimitUnit.CHARACTERS)
    utf8 = Limit(size=4, unit=LimitUnit.BYTES)
    utf16 = Limit(size=3, unit=LimitUnit.UTF16_UNITS)
    assert [limit.length(text) for limit in (characters, utf8, utf16)] == [4, 8, 5]
    assert str(utf8) == "4 bytes"
    assert characters.cut(text) == "a\u00e9"
    # Neither cut splits the emoji: its four UTF-8 bytes or its two UTF-16 units.
    assert utf8.cut(text) == "a\u00e9"
    assert utf16.cut(text) == "a\u00e9"
    assert utf8.cut("ab") == "ab"
    assert utf16.fits("ab")
    assert not utf8.fits(text)


def test_replacements_are_cut_to_fit_their_column() -> None:
    a = Anonymizer(KEY)
    scrub = ScrubRule(scrub=(ScrubKind.EMAIL,))
    full = "x" * 20 + " a@b.co"
    limit = Limit(size=len(full), unit=LimitUnit.BYTES)
    found = a.replacements(scrub, ColumnKind.TEXT, [full, "short"], unique=False, limit=limit)
    whole = a.scrub(scrub.scrub, full)
    assert len(whole) > len(full)
    # The cut would split the fake email, so it ends before it: neither the
    # original address nor part of its fake is left.
    assert found.values == {full: "x" * 20 + " ", "short": "short"}
    assert not US.detect(found.values[full])
    assert found.cut == 1
    # A value no rule changes stays whole, though it is as long as the column allows.
    untouched = a.replacements(scrub, ColumnKind.TEXT, [full[:20]], unique=False, limit=limit)
    assert untouched == ({full[:20]: full[:20]}, 0)
    # Without a limit, nothing is cut.
    assert a.mapping(scrub, ColumnKind.TEXT, [full], unique=False) == {full: whole}


def test_a_cut_keeps_whole_fakes_before_the_one_it_would_split() -> None:
    a = Anonymizer(KEY)
    kinds = (ScrubKind.EMAIL,)
    text = "to a@b.co and c@d.co"
    whole, fakes = a.scrubbed(kinds, text)
    first, second = fakes
    assert whole[second[0] : second[1]] == a.fake(FakerKind.EMAIL, "c@d.co")
    scrub = ScrubRule(scrub=kinds)
    for size in range(second[0] + 1, second[1]):
        limit = Limit(size=size, unit=LimitUnit.CHARACTERS)
        found = a.replacements(scrub, ColumnKind.TEXT, [text], unique=False, limit=limit)
        assert found.values[text] == whole[: second[0]]
        assert whole[first[0] : first[1]] in found.values[text]
        assert not US.detect(found.values[text])


@pytest.mark.parametrize("email", ["x@host.com-2", "x@host.c0m", "x@host.c", "x@10.0.0.1"])
def test_scrub_replaces_every_email_the_scan_finds(email: str) -> None:
    text = f"write to {email} today"
    assert US.detect(text) == (Detector.EMAIL,)
    scrubbed = Anonymizer(KEY).scrub((ScrubKind.EMAIL,), text)
    assert email not in scrubbed
    assert not US.detect(scrubbed)


def test_a_fake_email_cut_to_fit_keeps_its_domain() -> None:
    a = Anonymizer(KEY)
    rule = FakerRule(faker=FakerKind.EMAIL)
    whole = a.fake(FakerKind.EMAIL, "someone@example.net")
    name, _, domain = whole.partition("@")
    limit = Limit(size=len(domain) + 3, unit=LimitUnit.CHARACTERS)
    found = a.replacements(
        rule, ColumnKind.TEXT, ["someone@example.net"], unique=False, limit=limit
    )
    assert found == ({"someone@example.net": f"{name[:2]}@{domain}"}, 1)


def test_a_cut_fake_the_scan_would_flag_fails() -> None:
    class Short(Anonymizer):
        def fake(
            self, kind: FakerKind, value: str, attempt: int = 0, locale: Locale | None = None
        ) -> str:
            return "x@example.com"

    rule = FakerRule(faker=FakerKind.EMAIL)
    limit = Limit(size=11, unit=LimitUnit.CHARACTERS)
    message = "a fake email cut to the 11 characters the column holds would look like real data"
    with pytest.raises(AnonymizeError, match=re.escape(message)):
        Short(KEY).replacements(rule, ColumnKind.TEXT, ["a@b.co"], unique=False, limit=limit)


def test_unique_fakes_stay_unique_once_cut() -> None:
    a = Anonymizer(KEY)
    rule = FakerRule(faker=FakerKind.EMAIL)
    values = [f"user{i}@example.net" for i in range(20)]
    limit = Limit(size=6, unit=LimitUnit.CHARACTERS)
    found = a.replacements(rule, ColumnKind.TEXT, values, unique=True, limit=limit)
    assert len(set(found.values.values())) == 20
    assert all(len(fake) <= 6 for fake in found.values.values())
    assert found.cut == 20


def test_hashes_are_checked_after_their_cut() -> None:
    class Lettered(Anonymizer):
        def hash(self, value: str, length: int, kind: ColumnKind, attempt: int = 0) -> str:
            return "beef1234" if attempt == 0 else f"{attempt}eefdead"

    rule = HashRule(hash=HashOptions(length=8))
    limit = Limit(size=4, unit=LimitUnit.CHARACTERS)
    found = Lettered(KEY).replacements(rule, ColumnKind.TEXT, ["a"], unique=False, limit=limit)
    assert found == ({"a": "1eef"}, 1)


def test_a_json_document_that_outgrows_its_column_fails() -> None:
    a = Anonymizer(KEY)
    rule = PathsRule.model_validate_json('{"paths": {"$.e": {"faker": "email"}}}')
    document = '{"e": "a@b.co"}'
    limit = Limit(size=len(document), unit=LimitUnit.BYTES)
    rewritten = a.rewrite_json(rule, document)
    message = (
        f"a rewritten JSON document is {len(rewritten)} bytes long, more than the"
        f" {len(document)} bytes the column holds"
    )
    with pytest.raises(AnonymizeError, match=re.escape(message)):
        a.replacements(rule, ColumnKind.TEXT, [document], unique=False, limit=limit)
    roomy = Limit(size=len(rewritten), unit=LimitUnit.BYTES)
    found = a.replacements(rule, ColumnKind.TEXT, [document], unique=False, limit=roomy)
    assert found == ({document: rewritten}, 0)
