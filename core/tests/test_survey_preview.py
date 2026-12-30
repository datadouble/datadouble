# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Row previews: sampled rows with rules applied, stand-ins for real values, and real ones."""

import datetime as dt
import json
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import httpx
import pytest
from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request
from test_survey_inquiries import CONTACTS, ROWS, SECRETS, Source, column
from test_survey_serve import served
from test_survey_session import ANA, BEN, MAPPER, NEW, Rows, accept, propose

from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import ColumnKind
from datadouble.engine import EngineError
from datadouble.names import ColumnName
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    FormatPreservingOptions,
    FormatPreservingRule,
    HashOptions,
    HashRule,
    Locale,
    NullOptions,
    NullRule,
    ScrubKind,
    ScrubRule,
)
from datadouble.survey import preview as previewing
from datadouble.survey.access import Grant
from datadouble.survey.inquiries import Inside
from datadouble.survey.keys import ColumnKey, PathKey, PatternKey, SubjectKey, TableKey
from datadouble.survey.model import (
    DecisionAccepted,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    Method,
    PreviewRules,
    PreviewViewed,
    Role,
)
from datadouble.survey.preview import CAP, PAGE, Asked, StandIns, Values, asked
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import Note, Refine
from datadouble.survey.state import RefusedError

TABLE = TableKey(("crm", "contacts"))


def col(name: str) -> ColumnKey:
    return ColumnKey(TABLE, ColumnName(name))


def handling(method: Method, rule: object = None, where: str | None = None) -> HandlingChoice:
    given = {"method": str(method), "rule": rule, "where": where}
    return HandlingChoice.model_validate_json(json.dumps(given))


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    yield started
    started.wait_for_inquiries(10)
    started.stop()


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, AsOwner(refine))) as found:
        yield found


type Body = dict[str, object]


def preview(
    client: httpx.Client, table: str = "crm.contacts", status: int = 200, **query: object
) -> Body:
    response = client.get(f"/preview/{table}", params={k: str(v) for k, v in query.items()})
    assert response.status_code == status, response.text
    return _OBJECT.validate_python(response.json())


_OBJECT = TypeAdapter(dict[str, object])
_OBJECTS = TypeAdapter(list[dict[str, object]])


def rows(body: Body) -> list[dict[str, object]]:
    return _OBJECTS.validate_python(body["rows"])


def columns(body: Body) -> list[dict[str, object]]:
    return _OBJECTS.validate_python(body["columns"])


def cells(body: Body, name: str) -> list[dict[str, object]]:
    at = [c["name"] for c in columns(body)].index(name)
    return [_OBJECTS.validate_python(row["cells"])[at] for row in rows(body)]


def header(body: Body, name: str) -> dict[str, object]:
    return next(c for c in columns(body) if c["name"] == name)


def values(body: Body, name: str) -> list[object]:
    return [cell["value"] for cell in cells(body, name)]


BORN = {str(row["born"]) for row in ROWS[CONTACTS]}
"""The fixture's birth dates, all in one decade: a stand-in date can fall on another row's
by chance, so each row's own is checked apart (``born_apart``)."""


def leaks(body: Body) -> list[str]:
    text = json.dumps(body, ensure_ascii=False)
    found = [secret for secret in SECRETS if secret in text and secret not in BORN]
    return found + born_apart(body)


def born_apart(body: Body) -> list[str]:
    """The birth dates a preview sent as they are, row by row."""
    at = [c["name"] for c in columns(body)].index("born")
    found: list[str] = []
    for row in rows(body):
        real = ROWS[CONTACTS][_INT.validate_python(row["row"]) - 1]["born"]
        cell = _OBJECTS.validate_python(row.get("cells", []))
        if cell and cell[at]["value"] == real:
            found.append(str(real))
    return found


_INT = TypeAdapter(int)


# Synthetic values


def test_a_synthetic_preview_sends_stand_ins_in_the_shape_of_real_values(
    client: httpx.Client,
) -> None:
    body = preview(client, rules="none")
    assert leaks(body) == []
    assert (body["values"], body["rules"], body["real_preview"]) == ("synthetic", "none", False)
    assert (body["sampled"], body["offset"], body["next"], body["method"]) == (12, 0, 5, "whole")
    assert body["disposition"] is None
    assert [row["row"] for row in rows(body)] == [1, 2, 3, 4, 5]
    assert header(body, "email") == {
        "name": "email",
        "kind": "text",
        "type": "varchar(80)",
        "method": None,
        "rule": "no rule",
        "proposed": False,
        "generated": False,
    }
    for cell in cells(body, "name") + cells(body, "profile"):
        assert cell["stand_in"] is True
    assert all(cell == {"value": None} for cell in cells(body, "photo"))
    emails = values(body, "email")
    assert all(isinstance(e, str) and e.endswith((".com", ".org", ".net")) for e in emails)
    for made, real in zip(values(body, "born"), ROWS[CONTACTS], strict=False):
        assert isinstance(made, str)
        assert len(made) == len(str(real["born"]))
        dt.date.fromisoformat(made)
    for made, real in zip(values(body, "age"), ROWS[CONTACTS], strict=False):
        assert isinstance(made, str)
        assert len(made) == len(str(real["age"]))
        assert made[0] != "0"
    profile = values(body, "profile")[0]
    assert isinstance(profile, str)
    document = json.loads(profile)
    assert set(document) == {"contact", "motto"}
    assert set(document["contact"]) == {"email", "phones"}
    assert "@" in document["contact"]["email"]
    # A value keeps its stand-in when the rules switch.
    again = preview(client, rules="spec", sample=body["sample"])
    assert values(again, "name") == values(body, "name")


def test_more_rows_page_through_the_same_sample(client: httpx.Client) -> None:
    first = preview(client)
    sample = first["sample"]
    second = preview(client, sample=sample, offset=PAGE)
    assert [row["row"] for row in rows(second)] == [6, 7, 8, 9, 10]
    assert second["next"] == 10
    last = preview(client, sample=sample, offset=10)
    assert [row["row"] for row in rows(last)] == [11, 12]
    assert last["next"] is None
    assert preview(client, sample=sample, offset=40)["rows"] == []
    assert preview(client)["sample"] != sample


def test_the_spec_and_proposals_rules(refine: Refine, client: httpx.Client) -> None:
    accept(refine, propose(refine, col("email"), handling(Method.FAKE, {"faker": "email"})))
    accept(refine, propose(refine, col("notes"), handling(Method.NULL, {"null": {}})))
    accept(refine, propose(refine, col("nickname"), handling(Method.HASH, {"hash": {}})))
    accept(refine, propose(refine, col("short"), handling(Method.KEEP_REAL)))
    accept(refine, propose(refine, col("account_id"), handling(Method.FALSE_ALARM)))
    accept(refine, propose(refine, col("name"), handling(Method.FIXED, {"fixed": "Someone"})))
    phones = PathKey(col("profile"), "$.contact.phones[*]")
    accept(refine, propose(refine, phones, handling(Method.FAKE, {"faker": "phone_number"})))
    propose(refine, col("city"), handling(Method.FORMAT_PRESERVING, {"format_preserving": {}}))
    propose(refine, col("notes"), handling(Method.HASH, {"hash": {}}))
    accept(refine, propose(refine, TABLE, DispositionChoice(disposition=Disposition.KEEP)))
    propose(refine, TABLE, DispositionChoice(disposition=Disposition.STRUCTURE_ONLY))

    spec = preview(client)
    assert leaks(spec) == []
    assert spec["disposition"] == "keep"
    assert header(spec, "email")["rule"] == "faker `email`"
    assert header(spec, "email")["method"] == "fake"
    assert all("stand_in" not in c and "@" in str(c["value"]) for c in cells(spec, "email"))
    assert values(spec, "notes") == [None] * 5
    assert cells(spec, "name") == [{"value": "Someone"}] * 5  # nothing stands in for a real value
    assert all(len(str(v)) == HashOptions().length for v in values(spec, "nickname"))
    assert header(spec, "short")["rule"] == "keep real"
    assert all(c["stand_in"] is True for c in cells(spec, "short"))
    assert header(spec, "account_id")["rule"] == "false alarm"
    assert header(spec, "profile") | {"proposed": None} == header(spec, "profile") | {
        "method": "paths",
        "rule": "paths (`$.contact.phones[*]`)",
        "proposed": None,
    }
    assert all(c["stand_in"] is True for c in cells(spec, "profile"))
    assert header(spec, "city")["proposed"] is True
    assert header(spec, "city")["rule"] == "no rule"

    proposals = preview(client, rules="proposals", sample=spec["sample"])
    assert leaks(proposals) == []
    assert proposals["disposition"] == "structure_only"
    assert header(proposals, "city")["rule"] == "format_preserving"
    for cell in cells(proposals, "city"):
        assert "stand_in" not in cell
        before = _OBJECT.validate_python(cell["before"])
        assert before["stand_in"] is True
        assert len(str(before["value"])) == len(str(cell["value"]))
    assert all(len(str(c["value"])) == HashOptions().length for c in cells(proposals, "notes"))
    assert all(c["before"] == {"value": None} for c in cells(proposals, "notes"))
    assert all("before" not in c for c in cells(proposals, "email"))

    none = preview(client, rules="none", sample=spec["sample"])
    assert none["disposition"] is None
    assert header(none, "email")["rule"] == "no rule"


def test_shortened_text_stays_marked_as_standing_in_for_real_text(
    refine: Refine, client: httpx.Client
) -> None:
    cut = handling(Method.SHORTEN, {"shorten": {"characters": 2}})
    accept(refine, propose(refine, col("city"), cut))
    body = preview(client)
    assert leaks(body) == []
    assert header(body, "city")["rule"] == "shorten to 2 characters, not anonymized"
    assert all(c["stand_in"] is True and len(str(c["value"])) <= 2 for c in cells(body, "city"))


def test_a_pattern_gives_a_table_its_disposition(refine: Refine, client: httpx.Client) -> None:
    excluded = DispositionChoice(disposition=Disposition.EXCLUDE)
    accept(refine, propose(refine, PatternKey("crm.cont*"), excluded))
    assert preview(client)["disposition"] == "exclude"


def test_a_column_rule_wins_over_rules_on_its_paths(refine: Refine, client: httpx.Client) -> None:
    phones = PathKey(col("profile"), "$.contact.phones[*]")
    accept(refine, propose(refine, phones, handling(Method.NULL, {"null": {}})))
    # A person can't decide both now; a log from before the session refused it holds both.
    whole = propose(refine, col("profile"), handling(Method.NULL, {"null": {}}))
    refine.record(DecisionAccepted(actor=refine.actor, subject=col("profile"), decision=whole))
    body = preview(client)
    assert header(body, "profile")["rule"] == "null"
    assert values(body, "profile") == [None] * 5


def test_rules_a_preview_cant_run(refine: Refine, client: httpx.Client) -> None:
    expression = handling(Method.EXPRESSION, {"expression": "upper(city)"})
    accept(refine, propose(refine, col("city"), expression))
    iban = handling(Method.FAKE, {"faker": "iban"})
    accept(refine, propose(refine, col("nickname"), iban))
    unique = handling(Method.FAKE, {"faker": "iban", "unique": True})
    accept(refine, propose(refine, col("name"), unique))
    body = preview(client)
    assert header(body, "city")["rule"] == "expression"
    assert all(c == {"value": None, "withheld": "expression"} for c in cells(body, "city"))
    assert all(c == {"value": None, "error": "no_fakes"} for c in cells(body, "nickname"))
    assert all(c == {"value": None, "error": "no_fakes"} for c in cells(body, "name"))


def test_a_unique_rule_makes_its_fakes_for_the_whole_sample(
    refine: Refine, client: httpx.Client
) -> None:
    unique = handling(Method.FAKE, {"faker": "city", "unique": True})
    accept(refine, propose(refine, col("city"), unique))
    first = preview(client)
    more = preview(client, sample=first["sample"], offset=PAGE)
    cities = values(first, "city") + values(more, "city")
    assert len(set(cities)) == len(cities)
    assert leaks(first) == []


def test_a_row_past_the_cap_is_left_for_later(
    client: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = preview(client)
    one = len(json.dumps(rows(first)[0], ensure_ascii=False).encode())
    monkeypatch.setattr(previewing, "CAP", one + 10)
    capped = preview(client, sample=first["sample"])
    assert len(rows(capped)) == 1
    assert capped["next"] == 1
    monkeypatch.setattr(previewing, "CAP", 10)
    omitted = preview(client, sample=first["sample"])
    assert omitted["rows"] == [{"row": 1, "omitted": True}]
    assert omitted["next"] == 1
    assert CAP == 4 * 1024 * 1024


# Real values


def test_real_values_need_the_flag(refine: Refine, client: httpx.Client) -> None:
    refused = preview(client, values="real", status=403)
    assert refused["error"] == "forbidden"
    assert "--allow-real-preview" in str(refused["message"])
    assert not any(isinstance(e, PreviewViewed) for e in refine.survey.events)


def test_the_owner_sees_real_values_and_each_view_is_recorded(
    refine: Refine, client: httpx.Client
) -> None:
    refine.real_preview = True
    assert preview(client)["real_preview"] is True
    before = refine.version(TABLE)
    response = client.get("/preview/crm.contacts", params={"values": "real", "rules": "none"})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"
    body = response.json()
    assert values(body, "name") == [row["name"] for row in ROWS[CONTACTS][:PAGE]]
    assert all("stand_in" not in cell for cell in cells(body, "name"))
    (viewed,) = [e for e in refine.survey.events if isinstance(e, PreviewViewed)]
    assert (viewed.subject, viewed.rules, viewed.rows, viewed.actor) == (
        TABLE,
        PreviewRules.NONE,
        PAGE,
        ANA.actor,
    )
    line = json.dumps(viewed.model_dump(mode="json"))
    assert not [secret for secret in SECRETS if secret in line]
    # A preview leaves the table's version alone, so it makes no write stale.
    assert refine.version(TABLE) == before
    synthetic = client.get("/preview/crm.contacts")
    assert "pragma" not in synthetic.headers


def test_only_the_owner_sees_real_values(refine: Refine) -> None:
    refine.real_preview = True

    def ben(request: Request) -> Grant:
        del request
        return Grant(BEN, Role.OWNER)

    with served(application(refine, ben)) as client:
        assert preview(client)["real_preview"] is False
        refused = preview(client, values="real", status=403)
        assert "only the session's owner, ana@example.com" in str(refused["message"])


def test_a_closed_session_sends_no_real_values(refine: Refine) -> None:
    refine.real_preview = True
    refine.close(ANA, Note(reasoning="done", if_version=refine.version(None)))
    with served(application(refine, AsOwner(refine))) as client:
        assert preview(client, values="real", status=410)["error"] == "closed"
        assert preview(client)["rows"]


def test_a_real_view_replays_and_is_refused_from_anyone_but_a_person(
    refine: Refine, tmp_path: Path
) -> None:
    refine.real_preview = True
    seq = refine.viewed(ANA, TABLE, PreviewRules.SPEC, 3).seq
    refine.stop()
    reopened = Refine.start(tmp_path / "state", NEW)
    try:
        assert isinstance(reopened.survey.events[seq - 1], PreviewViewed)
        assert reopened.state.subject(TABLE) is None
        with pytest.raises(RefusedError, match="only a person views real rows"):
            reopened.state.check(
                PreviewViewed(
                    seq=reopened.state.seq + 1,
                    actor=MAPPER.actor,
                    subject=TABLE,
                    rules=PreviewRules.NONE,
                    rows=1,
                )
            )
        with pytest.raises(RefusedError, match="only a table is previewed"):
            reopened.state.check(
                PreviewViewed(
                    seq=reopened.state.seq + 1,
                    actor=ANA.actor,
                    subject=col("email"),
                    rules=PreviewRules.NONE,
                    rows=1,
                )
            )
    finally:
        reopened.stop()


# Requests a preview refuses


def test_requests_a_preview_refuses(client: httpx.Client) -> None:
    assert preview(client, values="maybe", status=422)["error"] == "refused"
    assert "rules is one of none, spec, proposals" in str(
        preview(client, rules="all", status=422)["message"]
    )
    assert preview(client, offset="-1", status=422)["error"] == "refused"
    assert preview(client, "crm.contacts.email", status=422)["error"] == "refused"
    assert preview(client, sample="gone", status=404)["error"] == "not_found"
    sample = preview(client)["sample"]
    assert preview(client, "crm.leads", sample=sample, status=404)["error"] == "not_found"
    missing = preview(client, "crm.missing", status=422)
    assert missing["message"] == "crm.missing is not a table of the source"


def test_a_failed_sample_quotes_nothing(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW, Rows(Source(slow=True)))
    try:
        with served(application(refine, AsOwner(refine))) as client:
            body = preview(client, status=422)
            assert body["message"] == ("sampling crm.contacts failed or ran past the time limit")
    finally:
        refine.stop()


def test_a_source_that_cannot_be_reached_says_only_that(tmp_path: Path) -> None:
    class Away:
        def inside(self, subject: SubjectKey) -> AbstractContextManager[Inside]:
            message = f"no route to db.internal.example for {subject}"
            raise EngineError(message)

    refine = Refine.start(tmp_path / "state", NEW, Away())
    try:
        with served(application(refine, AsOwner(refine))) as client:
            body = preview(client, status=503)
            assert body["error"] == "source_unreachable"
            assert body["message"] == "the source that holds crm.contacts can't be reached"
    finally:
        refine.stop()


def test_a_session_without_a_source_previews_nothing(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    try:
        with served(application(refine, AsOwner(refine))) as client:
            assert preview(client, status=503)["error"] == "no_source"
    finally:
        refine.stop()


def test_the_session_keeps_the_latest_samples(
    client: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(previewing, "KEPT", 1)
    first = preview(client)["sample"]
    preview(client, "crm.leads")
    assert preview(client, sample=first, status=404)["error"] == "not_found"


def test_asking_reads_the_query() -> None:
    assert asked(TABLE, {}) == Asked(TABLE)
    wanted = asked(TABLE, {"values": "real", "rules": "none", "sample": "s", "offset": "5"})
    assert wanted == Asked(TABLE, Values.REAL, PreviewRules.NONE, "s", 5)


# Stand-ins


@pytest.fixture
def stand_ins() -> StandIns:
    return StandIns(b"s" * 32, (Locale.US,))


def test_stand_ins_keep_a_values_shape(stand_ins: StandIns) -> None:
    text = column("note", ColumnKind.TEXT, "text")
    assert stand_ins.value(text, "José 東京 #12") != "José 東京 #12"
    made = stand_ins.value(text, "José 東京 #12")
    assert made.isascii()
    assert made[4] == " "
    assert made.endswith(made[-3:])
    assert "#" in made
    assert stand_ins.value(text, "José 東京 #12") == made
    assert stand_ins.value(text, "-- / --") == "-- / --"
    assert "example" in stand_ins.text("someone@quarrington-mail.net")
    assert stand_ins.text("https://quarrington.net/x").startswith("https://")
    assert stand_ins.text("10.20.30.40").startswith("192.0.2.")
    assert stand_ins.text("2021-03-04") != "2021-03-04"
    assert stand_ins.text("12345").isdigit()
    assert len(stand_ins.text("(415) 867-5309")) == len("(415) 867-5309")
    city = column("city", ColumnKind.TEXT, "text")
    assert stand_ins.value(city, "Quarringtonville") != "Quarringtonville"


def test_stand_ins_for_each_kind_of_column(stand_ins: StandIns) -> None:
    flag = column("active", ColumnKind.BOOLEAN, "bool")
    assert stand_ins.value(flag, "true") in {"true", "false"}
    assert stand_ins.value(flag, "T") in {"T", "F"}
    assert stand_ins.value(flag, "maybe") != "maybe"
    key = column("key", ColumnKind.UUID, "uuid")
    hyphened = stand_ins.value(key, "6F9619FF-8B86-D011-B42D-00C04FC964FF")
    assert hyphened.isupper()
    assert uuid.UUID(hyphened).version == 4
    bare = stand_ins.value(key, "6f9619ff8b86d011b42d00c04fc964ff")
    assert len(bare) == 32
    assert "-" not in bare
    assert stand_ins.value(key, "not-a-uuid") != "not-a-uuid"
    stamp = column("at", ColumnKind.TIMESTAMP, "timestamp")
    made = stand_ins.value(stamp, "2024-02-29T23:59:58.123+05:30")
    dt.datetime.fromisoformat(made[:19])
    assert len(made) == len("2024-02-29T23:59:58.123+05:30")
    clock = column("at", ColumnKind.TIME, "time")
    assert len(stand_ins.value(clock, "07:15")) == len("07:15")
    amount = column("amount", ColumnKind.DECIMAL, "numeric")
    assert stand_ins.value(amount, "-0.50")[:3] == "-0."
    assert stand_ins.value(amount, "١٢").isascii()


def test_stand_ins_for_json(stand_ins: StandIns) -> None:
    document = column("doc", ColumnKind.JSON, "json")
    text = json.dumps(
        {
            "someone@quarrington-mail.net": {"on": True, "n": 42, "x": 1.5, "none": None},
            "list": ["Zebediah", 7],
            "6f9619ff8b86d011": 1,
            "6f9619ff8b86d011_": 2,
        }
    )
    made = json.loads(stand_ins.value(document, text))
    assert "list" in made
    assert "someone@quarrington-mail.net" not in made
    assert len(made) == 4
    inner = next(v for k, v in made.items() if "@" in k)
    assert set(inner) == {"on", "n", "x", "none"}
    assert isinstance(inner["on"], bool)
    assert isinstance(inner["n"], int)
    assert isinstance(inner["x"], float)
    assert inner["none"] is None
    assert made["list"][0] != "Zebediah"
    assert stand_ins.value(document, "{not json") != "{not json"
    assert stand_ins.value(document, '"Zebediah"') != '"Zebediah"'


def test_stand_in_keys_never_collide(stand_ins: StandIns, monkeypatch: pytest.MonkeyPatch) -> None:
    def key(*_: object) -> str:
        return "key"

    monkeypatch.setattr(stand_ins, "text", key)
    document = column("doc", ColumnKind.JSON, "json")
    made = json.loads(stand_ins.value(document, '{"key": 1, "6f9619ff8b86d011": 2}'))
    assert set(made) == {"key", "key_"}


def test_a_fake_a_pack_lacks_falls_back_to_the_values_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: object) -> str:
        message = "no such fakes"
        raise AnonymizeError(message)

    monkeypatch.setattr(Anonymizer, "fake", refuse)
    made = StandIns(b"s" * 32, (Locale.US,)).text("someone@quarrington-mail.net")
    assert "@" in made
    assert "quarrington" not in made


def test_rules_the_preview_runs_in_its_own_words() -> None:
    assert previewing.Handling().described() == "no rule"
    assert previewing.Handling("keep_real").described() == "keep real"
    scrub = ScrubRule(scrub=(ScrubKind.EMAIL,))
    assert previewing.Handling("scrub", scrub).described() == "scrub `email`"
    for rule in (
        FakerRule(faker=FakerKind.EMAIL),
        HashRule(hash=HashOptions()),
        NullRule(null=NullOptions()),
        FormatPreservingRule(format_preserving=FormatPreservingOptions()),
        ExpressionRule(expression="1"),
    ):
        assert previewing.Handling("x", rule).json()["rule"]
    with pytest.raises(ValidationError):
        PreviewViewed(actor=ANA.actor, subject=TABLE, rules=PreviewRules.NONE, rows=-1)
