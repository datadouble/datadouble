# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import json
import re

import pytest
from pydantic import ValidationError

from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import ColumnKind
from datadouble.jsonpath import (
    Element,
    Every,
    Json,
    Member,
    Number,
    PathError,
    dumps,
    loads,
    number,
    parse_path,
    rewrite,
)
from datadouble.locales import packs
from datadouble.pii import Detectors
from datadouble.spec import FakerKind, FixedRule, Locale, PathsRule

KEY = b"k" * 32


def paths(rules: dict[str, object]) -> PathsRule:
    return PathsRule.model_validate_json(json.dumps({"paths": rules}))


@pytest.mark.parametrize(
    ("text", "steps"),
    [
        ("$", ()),
        ("$.Email", (Member("Email"),)),
        ("$.a.b-c", (Member("a"), Member("b-c"))),
        ('$["First Name"]', (Member("First Name"),)),
        ("$['x.y']", (Member("x.y"),)),
        ('$[""]', (Member(""),)),
        ("$.items[0].phone", (Member("items"), Element(0), Member("phone"))),
        ("$.items[-1]", (Member("items"), Element(-1))),
        ("$.items[*].*", (Member("items"), Every(), Every())),
    ],
)
def test_parse_path(text: str, steps: tuple[object, ...]) -> None:
    assert parse_path(text) == steps


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("Email", "must start with \\$"),
        ("$Email", "not understood at 'Email'"),
        ("$..Email", "not understood at '..Email'"),
        ("$.items[1:2]", "not understood"),
        ("$.a b", "not understood"),
    ],
)
def test_bad_paths(text: str, error: str) -> None:
    with pytest.raises(PathError, match=error):
        parse_path(text)


def test_loads_and_dumps_keep_numbers_and_text() -> None:
    document = loads('{"a":1.10,"b":[1e5, -0.5, 12345678901234567890],"c":"é","d":null,"e":true}')
    assert document == {
        "a": Number("1.10"),
        "b": [Number("1e5"), Number("-0.5"), 12345678901234567890],
        "c": "é",
        "d": None,
        "e": True,
    }
    assert dumps(document) == (
        '{"a": 1.10, "b": [1e5, -0.5, 12345678901234567890], "c": "é", "d": null, "e": true}'
    )
    with pytest.raises(ValueError, match="NaN is not JSON"):
        loads('{"a": NaN}')


def test_dumps_can_escape_everything_outside_ascii() -> None:
    document = loads('{"name": "Ren\\u00e9e \\ud83d\\ude00", "n\\u00e9": [1.0]}')
    assert document == {"name": "Renée \U0001f600", "né": [Number("1.0")]}
    assert dumps(document) == '{"name": "Renée \U0001f600", "né": [1.0]}'
    escaped = dumps(document, ascii_only=True)
    assert escaped == '{"name": "Ren\\u00e9e \\ud83d\\ude00", "n\\u00e9": [1.0]}'
    assert loads(escaped) == document


def test_number() -> None:
    assert number("0123", integer=True) == 123
    assert number("ab12", integer=True) == "ab12"
    assert number("4.25", integer=False) == Number("4.25")
    assert number("04.25", integer=False) == "04.25"


def test_rewrite_changes_only_what_exists() -> None:
    def shout(value: Json) -> Json:
        return value.upper() if isinstance(value, str) else value

    document: Json = {"a": {"b": "x"}, "list": ["p", "q"], "n": 1}
    for path in ("$.a.b", "$.missing.b", "$.a.b.c", "$.list[5]", "$.list[-1]", "$.n[0]", "$.n.*"):
        document = rewrite(document, parse_path(path), shout)
    assert document == {"a": {"b": "X"}, "list": ["p", "Q"], "n": 1}
    assert rewrite("whole", (), shout) == "WHOLE"
    assert rewrite({"a": "x", "b": "y"}, parse_path("$.*"), shout) == {"a": "X", "b": "Y"}


LEAD = json.dumps(
    {
        "FirstName": "Alice",
        "Email": "Alice@Example.NET",
        "Phone": "(217) 555-1234",
        "Zip": 62701,
        "Score": 4.5,
        "Address": {"Street": "12 Main St", "City": "Springfield"},
        "Contacts": [{"Email": "bob@example.net"}, {"Email": None}, {"Name": "Carol"}],
        "Extra": json.dumps({"referrer": "alice@example.net"}),
        "Opted": True,
    },
    separators=(",", ":"),
)


def test_paths_use_the_column_fakes() -> None:
    a = Anonymizer(KEY)
    rule = paths(
        {
            "$.Email": {"faker": "email"},
            "$.Phone": {"faker": "phone_number"},
            "$.Address.City": {"faker": "city"},
            "$.Contacts[*].Email": {"faker": "email"},
            "$.Extra": {"paths": {"$.referrer": {"faker": "email"}}},
            "$.Zip": {"format_preserving": {}},
            "$.Score": {"format_preserving": {}},
            "$.Opted": {"faker": "text"},
            "$.Missing": {"faker": "email"},
            "$.FirstName": {"null": {}},
        }
    )
    out = json.loads(a.rewrite_json(rule, LEAD))
    assert out["Email"] == a.fake(FakerKind.EMAIL, "Alice@Example.NET")
    assert out["Email"].lower() == a.fake(FakerKind.EMAIL, "alice@example.net")
    assert out["Phone"] == a.fake(FakerKind.PHONE_NUMBER, "(217) 555-1234")
    assert re.sub(r"\D", "", out["Phone"]) == a.fake(FakerKind.PHONE_NUMBER, "2175551234")
    assert out["Address"] == {"Street": "12 Main St", "City": a.fake(FakerKind.CITY, "Springfield")}
    assert out["Contacts"] == [
        {"Email": a.fake(FakerKind.EMAIL, "bob@example.net")},
        {"Email": None},
        {"Name": "Carol"},
    ]
    assert json.loads(out["Extra"]) == {"referrer": a.fake(FakerKind.EMAIL, "alice@example.net")}
    assert isinstance(out["Zip"], int)
    assert isinstance(out["Score"], float)
    assert out["Opted"] is True
    assert "Missing" not in out
    assert out["FirstName"] is None
    assert not Detectors(packs((Locale.US,))).detect(json.dumps(out))


def test_paths_rules_on_objects_and_documents_they_do_not_change() -> None:
    a = Anonymizer(KEY)
    nested = paths({"$.Address": {"paths": {"$.City": {"hash": {"length": 8}}}}})
    out = json.loads(a.rewrite_json(nested, LEAD))
    assert out["Address"]["City"] == a.hash("Springfield", 8, ColumnKind.TEXT)
    assert a.rewrite_json(paths({"$.Zip": {"paths": {"$.x": {"null": {}}}}}), LEAD) == LEAD
    untouched = '{"a" :  "kept",\n "b": 1.50}'
    assert a.rewrite_json(paths({"$.c": {"faker": "email"}}), untouched) == untouched
    for invalid in ("not json", "{'a': 1}", '{"a": NaN}', ""):
        assert a.rewrite_json(paths({"$.a": {"faker": "email"}}), invalid) == invalid
    assert a.rewrite_json(paths({"$": {"faker": "city"}}), '"Springfield"') == json.dumps(
        a.fake(FakerKind.CITY, "Springfield")
    )


def test_a_rewritten_document_keeps_its_escaping(monkeypatch: pytest.MonkeyPatch) -> None:
    a = Anonymizer(KEY)
    rule = paths({"$.Email": {"faker": "email"}})
    # Escaped text is all ASCII, so a column with a narrow character set holds it.
    escaped = '{"Email": "ren\\u00e9e@example.net", "Note": "Caf\\u00e9 \\ud83d\\ude00"}'
    out = a.rewrite_json(rule, escaped)
    assert out.isascii()
    assert "\\u00e9 \\ud83d\\ude00" in out
    assert json.loads(out)["Note"] == "Café \U0001f600"
    assert json.loads(out)["Email"] == a.fake(FakerKind.EMAIL, "renée@example.net")
    # Characters written as they are stay that way.
    raw = '{"Email": "renée@example.net", "Note": "Café \U0001f600"}'
    out = a.rewrite_json(rule, raw)
    assert '"Note": "Café \U0001f600"' in out
    # A document that escapes some characters escapes them all.
    mixed = '{"Email": "renée@example.net", "Note": "\\ud83d\\ude00"}'
    out = a.rewrite_json(rule, mixed)
    assert out.isascii()
    assert json.loads(out)["Note"] == "\U0001f600"

    def accented(*_args: object) -> str:
        return "zoë@example.com"

    # A fake outside ASCII is escaped in an ASCII document, and kept in the other.
    monkeypatch.setattr(a, "fake", accented)
    assert '"Email": "zo\\u00eb@example.com"' in a.rewrite_json(rule, escaped)
    assert '"Email": "zoë@example.com"' in a.rewrite_json(rule, raw)
    # A document whose escaped values no path changes keeps its exact text.
    assert a.rewrite_json(paths({"$.Missing": {"faker": "email"}}), escaped) == escaped


def test_paths_refuse_objects_under_value_rules() -> None:
    a = Anonymizer(KEY)
    with pytest.raises(AnonymizeError, match=r"JSON path \$.Address holds an object"):
        a.rewrite_json(paths({"$.Address": {"faker": "street_address"}}), LEAD)
    with pytest.raises(AnonymizeError, match=r"JSON path \$.Contacts holds an array"):
        a.rewrite_json(paths({"$.Contacts": {"hash": {}}}), LEAD)
    assert json.loads(a.rewrite_json(paths({"$.Contacts": {"null": {}}}), LEAD))["Contacts"] is None


def test_fixed_values_at_paths_and_in_columns() -> None:
    a = Anonymizer(KEY)
    document = '{"ip": "10.1.2.3", "n": 7, "on": false, "gone": null, "x": {"y": 1}, "r": 2.5}'
    rule = paths(
        {
            "$.ip": {"fixed": "192.0.2.1"},
            "$.n": {"fixed": 0},
            "$.on": {"fixed": True},
            "$.gone": {"fixed": "set"},
            "$.x": {"fixed": None},
            "$.r": {"fixed": 1.5},
            "$.missing": {"fixed": "new"},
        }
    )
    out = a.rewrite_json(rule, document)
    # Every value a path finds takes the value, as JSON; a null stays null, and a
    # member that isn't there stays missing.
    assert out == ('{"ip": "192.0.2.1", "n": 0, "on": true, "gone": null, "x": null, "r": 1.5}')
    column = a.mapping(FixedRule(fixed=8080), ColumnKind.TEXT, ["a", "b"], unique=False)
    assert column == {"a": "8080", "b": "8080"}
    with pytest.raises(AnonymizeError, match="fixed: null sets a column to null"):
        a.replacement(FixedRule(fixed=None), ColumnKind.TEXT, "a", 0)


def test_paths_through_the_mapping() -> None:
    a = Anonymizer(KEY)
    rule = paths({"$.Email": {"faker": "email"}})
    mapping = a.mapping(rule, ColumnKind.JSON, [LEAD, "plain"], unique=False)
    assert mapping["plain"] == "plain"
    assert json.loads(mapping[LEAD])["Email"] == a.fake(FakerKind.EMAIL, "Alice@Example.NET")


def test_paths_rules_are_checked_when_read() -> None:
    with pytest.raises(ValidationError, match="unique applies to whole columns"):
        paths({"$.a": {"faker": "email", "unique": True}})
    with pytest.raises(ValidationError, match="must start with"):
        paths({"a": {"faker": "email"}})
    with pytest.raises(ValidationError, match="expression"):
        paths({"$.a": {"expression": "'x'"}})


def test_hashes_at_paths_never_look_like_personal_data() -> None:
    a = Anonymizer(KEY)
    rule = paths({"$.token": {"hash": {"length": 16}}})
    # Under KEY, this value's first 16-character hash is all digits: a Visa number.
    out = json.loads(a.rewrite_json(rule, '{"token": "tok-20863"}'))
    assert out["token"] == a.hash("tok-20863", 16, ColumnKind.TEXT, attempt=1)


def test_duplicate_members_fail() -> None:
    a = Anonymizer(KEY)
    document = '{"note": "call 217-555-1234", "note": "nothing"}'
    with pytest.raises(AnonymizeError, match="names the same member twice"):
        a.rewrite_json(paths({"$.note": {"faker": "text"}}), document)
