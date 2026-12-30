# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Real rows for an agent: who may read them, what stays out, and values kept out of the survey."""

import dataclasses
import datetime as dt
import json
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import anyio
import httpx
import pytest
from mcp import Client
from mcp.client.client import ConnectMode
from mcp.client.context import ClientRequestContext
from mcp.server.elicitation import AcceptedElicitation, DeclinedElicitation
from mcp.server.mcpserver import Elicit
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ElicitRequestParams, ElicitResult, TextContent
from pydantic import JsonValue, TypeAdapter
from test_survey_inquiries import PEOPLE, Source
from test_survey_pull import running
from test_survey_serve import served
from test_survey_session import ANA, MAPPER, NEW, Rows

from datadouble import cli
from datadouble.catalog import Column, ColumnKind
from datadouble.classify import Judged
from datadouble.names import ColumnName
from datadouble.survey import mcp_server
from datadouble.survey.access import Grant
from datadouble.survey.authority import ROWS_LAST
from datadouble.survey.budgets import OverBudgetError
from datadouble.survey.keys import ColumnKey, PathKey, PolicyKey, TableKey, parse_key
from datadouble.survey.mcp_server import Approval, Yes, server
from datadouble.survey.model import (
    AgentGranted,
    Budget,
    ClientReport,
    CountFact,
    FactObserved,
    InquiryEnded,
    InquiryKind,
    InquiryOutcome,
    KeyContext,
    QuestionAsked,
    Role,
    RowsRead,
    StructureFact,
    SubjectRenamed,
    VerdictFact,
)
from datadouble.survey.pull import Session
from datadouble.survey.quotes import Quotes, Sent, key_words
from datadouble.survey.rows import (
    CAP,
    CUT,
    WITHHELD,
    Answered,
    ReadRows,
    answer,
    verdicts,
    withheld,
)
from datadouble.survey.serve import Reach, application
from datadouble.survey.session import (
    Ask,
    Caller,
    ClaimSubject,
    ForbiddenRowsError,
    GrantAgent,
    Inquire,
    Lock,
    Note,
    Propose,
    Refine,
    SetBudget,
    Written,
)
from datadouble.survey.state import RefusedError

TABLE = TableKey(("crm", "contacts"))
AGENT = Caller(MAPPER.actor, Role.CONTRIBUTOR)
PARTS = KeyContext(2)
_OBJECT = TypeAdapter(dict[str, JsonValue])
_STRINGS = TypeAdapter(list[str])
_ROWS = TypeAdapter(list[list[str | None]])


def soon(**given: float) -> dt.datetime:
    return dt.datetime.now(dt.UTC) + dt.timedelta(**given)


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    started.agent_rows = True
    yield started
    started.stop()


def allow(refine: Refine, *within: str, until: dt.datetime | None = None) -> int:
    given = {
        "agent": MAPPER.actor.id,
        "rows_until": (until or soon(hours=1)).isoformat(),
        "within": list(within),
        "reasoning": "it runs inside the boundary",
        "if_version": refine.version(None),
    }
    request = GrantAgent.model_validate_json(json.dumps(given), context=KeyContext(2))
    return refine.grant_agent(ANA, request).event.seq


class AsAgent:
    """Every request is the agent's."""

    def __call__(self, request: object) -> Grant:
        del request
        return Grant(AGENT, Role.CONTRIBUTOR)


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, AsAgent())) as found:
        yield found


def read(client: httpx.Client, status: int = 200, **given: JsonValue) -> dict[str, JsonValue]:
    body: dict[str, JsonValue] = {"subject": "crm.contacts", "client_reported": "asked", **given}
    response = client.post("/rows", json=body)
    assert response.status_code == status, response.text
    if status == 200:
        assert response.headers["cache-control"] == "no-store"
    return _OBJECT.validate_python(response.json())


# Who may


def test_an_agent_reads_real_rows_where_an_owner_lets_it(
    refine: Refine, client: httpx.Client
) -> None:
    assert "no owner lets" in str(read(client, 403)["message"])
    grant = allow(refine, "crm.contacts")
    version = refine.version(TABLE)
    found = read(client, columns=["name", "photo"], rows=3)
    assert found["columns"] == ["name"]
    assert _ROWS.validate_python(found["rows"]) == [[" ".join(person)] for person in PEOPLE[:3]]
    event = refine.survey.events[-1]
    assert isinstance(event, RowsRead)
    assert (event.columns, event.rows, event.grant) == (("name",), 3, grant)
    assert event.client_reported is ClientReport.ASKED
    assert "Zebediah" not in event.model_dump_json()
    assert refine.version(TABLE) == version
    # Another table, a column, and a column nobody has.
    read(client, 403, subject="crm.accounts")
    assert "only a table" in str(read(client, 422, subject="crm.contacts.name")["message"])
    assert "no column shoe" in str(read(client, 422, columns=["shoe"])["message"])


def nothing(refine: Refine) -> Answered:
    """An answer that sends no rows."""
    asked = ReadRows(subject=TABLE, client_reported=ClientReport.OPTION)
    with refine.reading() as state:
        return answer(TABLE, (), (), asked, verdicts(state, TABLE))


def test_a_grant_ends_when_its_owner_or_its_time_says(refine: Refine) -> None:
    grant = allow(refine)
    assert refine.reading_rows(AGENT, TABLE) == TABLE
    refine.revoke_grant(ANA, grant, Note(reasoning="done", if_version=refine.version(None)))
    # Revoked while the rows were being read: none are sent, and nothing is remembered.
    unsent = dataclasses.replace(nothing(refine), quotes=quotes("name", ["Ada Quill"]))
    with pytest.raises(ForbiddenRowsError, match="no owner lets"):
        refine.read_rows(AGENT, TABLE, unsent, ClientReport.OPTION)
    assert refine.sent.quoted("Ada Quill") is None
    with pytest.raises(ForbiddenRowsError, match="no owner lets"):
        refine.reading_rows(AGENT, TABLE)
    allow(refine, until=soon(hours=1))
    authority = refine.state.authority
    assert authority.reading(AGENT.actor.id, TABLE, soon(minutes=59)) is not None
    assert authority.reading(AGENT.actor.id, TABLE, soon(minutes=61)) is None


def test_a_read_names_the_grant_that_still_holds(refine: Refine) -> None:
    first, second = allow(refine), allow(refine, "crm.contacts")
    refine.reading_rows(AGENT, TABLE)
    refine.revoke_grant(ANA, first, Note(reasoning="done", if_version=refine.version(None)))
    event = refine.read_rows(AGENT, TABLE, nothing(refine), ClientReport.OPTION)
    assert isinstance(event, RowsRead)
    assert event.grant == second


@pytest.mark.parametrize(
    ("within", "covered"),
    [("crm.con*", True), ("crm", False), ("crm.leads", False), ("crm.contacts.name", False)],
)
def test_a_grant_covers_the_tables_its_globs_match(
    refine: Refine, within: str, *, covered: bool
) -> None:
    allow(refine, within)
    found = refine.state.authority.reading(AGENT.actor.id, TABLE, soon())
    assert (found is not None) is covered


def reopened(refine: Refine) -> Refine:
    started = Refine.start(refine.directory, NEW, Rows(Source()))
    started.agent_rows = True
    return started


def test_closing_the_session_ends_the_grant_and_a_restart_does_not(refine: Refine) -> None:
    allow(refine)
    refine.stop()
    again = reopened(refine)
    try:
        assert again.reading_rows(AGENT, TABLE) == TABLE
        again.close(ANA, Note(reasoning="done", if_version=again.version(None)))
    finally:
        again.stop()
    later = reopened(refine)
    try:
        with pytest.raises(ForbiddenRowsError, match="no owner lets"):
            later.reading_rows(AGENT, TABLE)
        allow(later)
        assert later.reading_rows(AGENT, TABLE) == TABLE
    finally:
        later.stop()


def test_a_grant_from_a_log_ends_within_a_week_too(refine: Refine) -> None:
    far = AgentGranted(actor=ANA.actor, agent="mapper", rows_until=soon(days=900))
    refine.survey.append(far)
    authority = refine.state.authority
    assert authority.reading("mapper", TABLE, soon(days=6)) is not None
    assert authority.reading("mapper", TABLE, soon(days=8)) is None


def test_a_renamed_table_is_read_by_its_current_name(refine: Refine, client: httpx.Client) -> None:
    people = TableKey(("crm", "people"))
    refine.survey.append(SubjectRenamed(actor=refine.actor, subject=people, old=TABLE))
    allow(refine, "crm.people")
    # The source has a crm.contacts, which the grant says nothing of.
    assert "crm.people is not a table" in str(read(client, 422)["message"])
    assert not any(isinstance(event, RowsRead) for event in refine.survey.events)


def test_a_session_started_without_the_option_sends_none(refine: Refine) -> None:
    allow(refine)
    refine.agent_rows = False
    with pytest.raises(ForbiddenRowsError, match="--allow-agent-rows"):
        refine.reading_rows(AGENT, TABLE)
    with pytest.raises(RefusedError, match="--allow-agent-rows"):
        allow(refine)


@pytest.mark.parametrize("until", [soon(hours=-1), soon(days=ROWS_LAST.days, hours=1)])
def test_a_grant_ends_within_a_week(refine: Refine, until: dt.datetime) -> None:
    with pytest.raises(RefusedError, match="7 days at most"):
        allow(refine, until=until)


def test_only_an_agent_reads_rows_and_only_of_a_table(refine: Refine) -> None:
    allow(refine)
    with pytest.raises(ForbiddenRowsError):
        refine.reading_rows(ANA, TABLE)
    given: dict[str, object] = {
        "columns": (),
        "rows": 1,
        "grant": 1,
        "client_reported": ClientReport.ASKED,
    }
    with pytest.raises(RefusedError, match="only an agent"):
        refine.survey.append(
            RowsRead.model_validate({**given, "actor": ANA.actor, "subject": TABLE})
        )
    column = ColumnKey(TABLE, ColumnName("name"))
    with pytest.raises(RefusedError, match="only a table"):
        refine.survey.append(
            RowsRead.model_validate({**given, "actor": AGENT.actor, "subject": column})
        )


def test_reading_rows_uses_the_agents_budget(refine: Refine) -> None:
    allow(refine)
    refine.set_budget(
        ANA,
        SetBudget(
            holder=AGENT.actor.id,
            budget=Budget(inquiries=1),
            reasoning="slowly",
            if_version=refine.version(None),
        ),
    )
    refine.reading_rows(AGENT, TABLE)
    with pytest.raises(OverBudgetError):
        refine.reading_rows(AGENT, TABLE)


# What stays out


def table_of(*named: tuple[str, ColumnKind]) -> tuple[Column, ...]:
    return tuple(
        Column(name=ColumnName(name), type="t", kind=kind, nullable=True) for name, kind in named
    )


def test_credentials_and_national_ids_are_withheld_whoever_asks(refine: Refine) -> None:
    text = ColumnKind.TEXT
    columns = table_of(
        ("password_hash", text),
        ("ssn", ColumnKind.INTEGER),
        ("photo", ColumnKind.BINARY),
        ("settings", ColumnKind.JSON),
        ("judged", text),
        ("inside", ColumnKind.JSON),
        ("cleared", text),
        ("name", text),
    )
    for name, path, kind in (
        ("judged", None, Judged.CREDENTIAL),
        ("inside", "$.a", Judged.PAYMENT_CARD),
        ("cleared", None, Judged.NONE),
    ):
        key = ColumnKey(TABLE, ColumnName(name))
        fact = VerdictFact(kind=kind, confidence=1, agreed=1, calls=1, model="m")
        subject = key if path is None else PathKey(key, path)
        refine.record(FactObserved(actor=refine.actor, subject=subject, fact=fact))
    typed = StructureFact(kind=ColumnKind.TEXT, type="text", nullable=True)
    named = ColumnKey(TABLE, ColumnName("name"))
    refine.record(FactObserved(actor=refine.actor, subject=TABLE, fact=CountFact(rows=1)))
    refine.record(FactObserved(actor=refine.actor, subject=named, fact=typed))
    row = ("x", "1", None, '{"db": {"api_key": "k"}}', "x", '{"a": 1}', "x", "Ada")
    found = withheld(columns, [row], verdicts(refine.state, TABLE))
    assert found == {"password_hash", "ssn", "photo", "settings", "judged", "inside"}


@pytest.mark.parametrize(
    "name",
    [
        "card_number",
        "cardNumber",
        "credit_card",
        "cc_num",
        "pan",
        "cvv",
        "iban",
        "account_number",
        "routing_number",
        "pwd",
        "pass",
        "pin",
        "userPin",
        "salt",
        "otp",
        "auth",
        "private_key",
        "mfa_seed",
        "security_answer",
        "session_id",
        "sin",
        "nino",
        "nhs_number",
        "cpf",
        "aadhaar",
        "drivers_license",
        "tax_id",
        "API key",
        "passwordHash",
    ],
)
def test_a_column_named_for_a_secret_is_withheld(name: str) -> None:
    assert withheld(table_of((name, ColumnKind.INTEGER)), [["1"]], {}) == {name}


@pytest.mark.parametrize("name", ["author", "company", "panel", "passenger", "business", "title"])
def test_a_column_that_only_sounds_like_one_is_read(name: str) -> None:
    assert withheld(table_of((name, ColumnKind.TEXT)), [["plain text"]], {}) == frozenset()


@pytest.mark.parametrize("kind", [ColumnKind.TEXT, ColumnKind.ARRAY, ColumnKind.OTHER])
@pytest.mark.parametrize(
    "value",
    [
        '"password"=>"x"',
        '{:password=>"x"}',
        's:8:"password";s:1:"x";',
        ":password: x",
        "password: x",
        "user=ada&password=x",
        "<password>x</password>",
        '{"user:password": "x"}',
        '{"aws/secret_key": "x"}',
        '{"inner": "{\\"cvv\\": 1}"}',
    ],
)
def test_a_text_that_names_a_secret_is_withheld_in_every_kind_of_column(
    kind: ColumnKind, value: str
) -> None:
    assert withheld(table_of(("attrs", kind)), [[None], [value]], {}) == {"attrs"}


def test_prose_that_only_mentions_one_is_read() -> None:
    value = "The author: Ada. Take the pin out, and pass the panel along."
    assert withheld(table_of(("body", ColumnKind.TEXT)), [[value]], {}) == frozenset()


def asking(rows: int = 20) -> ReadRows:
    return ReadRows(subject=TABLE, rows=rows, client_reported=ClientReport.ASKED)


def test_a_card_number_is_withheld_and_a_long_value_is_cut() -> None:
    long = "word " * 200
    split = "x" * (CUT - 8) + " 4111 1111 1111 1111"
    rows: list[list[str | None]] = [["4111 1111 1111 1111", long], [None, "short"], [split, "a"]]
    columns = table_of(("note", ColumnKind.TEXT), ("body", ColumnKind.TEXT))
    found = answer(TABLE, columns, rows, asking(), {})
    assert found.body["rows"] == [[WITHHELD, long[:CUT]], [None, "short"], [WITHHELD, "a"]]
    assert (found.columns, found.rows) == (("note", "body"), 3)


def test_an_answer_holds_only_so_many_bytes() -> None:
    rows = [["x" * CUT] * 100 for _ in range(50)]
    columns = table_of(*((f"c{n}", ColumnKind.TEXT) for n in range(100)))
    found = answer(TABLE, columns, rows, asking(50), {})
    assert 0 < found.rows < 50
    assert len(json.dumps(found.body["rows"])) <= CAP + 1000


# Values kept out of the survey


def quotes(
    name: str, values: Sequence[str | None], sent: int | None = None, *, personal: bool = False
) -> Quotes:
    column = ColumnName(name)
    told = frozenset({column}) if personal else frozenset[ColumnName]()
    count = len(values) if sent is None else sent
    return Quotes(TABLE, [column], count, [[value] for value in values], told)


def sent(name: str, *values: str | None, personal: bool = False) -> Sent:
    found = Sent()
    found.add(quotes(name, values, personal=personal))
    return found


NOTE = (
    "Ada Quill called on Monday about her overdue bill, reach her at ada@quill.example"
    " or (415) 867-5300"
)
CUT_SHORT = json.dumps({"to": {"name": "Ada Quill", "mail": "ada@quill.example"}, "x": "y " * 300})


@pytest.mark.parametrize(
    ("name", "value", "text"),
    [
        ("c", "Ada Quill", "Rows such as ada quill's are people"),
        ("c", "ADA QUILL", "one is Ada Quill"),
        ("c", "Ada Marie Quill", "one is Ada Quill"),
        ("c", "Ada M. Quill", "one is Ada M. Quill"),
        ("c", "For Ada Quill Order", "one is Ada Quill"),
        ("c", "Maria de Souza", "one is Maria de Souza"),
        ("c", "Ada Quill, 12 Lake Road", "one is Ada Quill"),
        ("c", NOTE, "it names Ada Quill"),
        ("c", NOTE, "it holds ada@quill.example"),
        ("c", NOTE, "it holds 415-867-5300"),
        ("c", "+1 415 867 5300", "it holds 4158675300"),
        ("c", "5550142", "it held 5550142 once"),
        ("c", "INV-20391", "one is inv-20391"),
        ("c", CUT_SHORT[:CUT], "names like Ada Quill"),
        ("c", CUT_SHORT[:CUT], "mail to ada@quill.example"),
        ("c", '{"ada@quill.example": {"opt": "in"}}', "one key is ada@quill.example"),
        ("c", '{"phone": 5550142999}', "it holds 5550142999"),
        ("c", '{"lastName": "Lee"}', "one is Lee"),
        ("c", '{"bad": "Ada Quill \\q"}', "one is Ada Quill"),
        ("last_name", "Lee", "one is Lee"),
        ("username", "adaquill", "one is adaquill"),
        ("address", "12 elm lane", "one lives at 12 Elm Lane"),
        (
            "c",
            "She rang twice about the late parcel and was cross",
            "notes: RANG twice about the parcel, rang twice about the late",
        ),
        ("c", "山田太郎は東京に住んでいます", "例は「田太郎は東京に住」です"),
    ],
)
def test_a_text_that_quotes_a_value_is_told(name: str, value: str, text: str) -> None:
    found = sent(name, value, None)
    assert found.quoted({"reasoning": text}) == f"crm.contacts.{name}"
    assert found.quoted({"choices": [{"why": text}]}) == f"crm.contacts.{name}"
    assert found.quoted({"subject": text, "count": 3}) is None


@pytest.mark.parametrize(
    ("name", "value", "text"),
    [
        ("status", "Active", "rows where status = 'Active'"),
        ("status", "Published", "Published copy"),
        ("status", "active", "holds active or 12"),
        ("n", "12345", "it has 12345 rows"),
        ("locale", "en_US", "a faker with the locale en_US"),
        ("made", "2024-01-01", "created_at >= '2024-01-01'"),
        ("made", "20240131", "from 20240131"),
        ("made", "2024-01-01 10:11:12.123+00", "at 2024-01-01 10:11:12"),
        ("format", "JSON", "It holds JSON documents"),
        ("label", "Email Address", "This holds an email address"),
        ("label", "Address1", "the column address1"),
        ("team", "Customer Service", "written by customer service staff"),
        ("url", "https://www.example.com", "links to https://www.example.com/about"),
        (
            "body",
            "Learn about the terms and conditions of the service in one of the many guides",
            "it is one of the many text columns with the terms and conditions of the service",
        ),
        ("first_name", "Mark", "Mark this as personal"),
        ("first_name", "Contact", "Contact the owner"),
        ("first_name", "Bo", "about bo"),
        ("first_name", "Al", ""),
        ("first_name", "bo", "it holds bo"),
        ("first_name", "", "it is empty"),
    ],
)
def test_ordinary_text_is_not_a_quote(name: str, value: str, text: str) -> None:
    assert sent(name, value, None).quoted({"reasoning": text}) is None


def test_a_column_judged_personal_gives_a_name_away_whole() -> None:
    assert sent("c", "Quill").quoted("a Quill") is None
    assert sent("c", "Quill", personal=True).quoted("a Quill") == "crm.contacts.c"
    kinds = {ColumnName("c"): {Judged.PERSON}}
    found = answer(TABLE, table_of(("c", ColumnKind.TEXT)), [["Quill"]], asking(), kinds)
    assert "=Quill" in found.quotes.known


def test_a_value_that_repeats_is_a_category_unless_it_tells_of_a_person() -> None:
    assert sent("team", "Blue Heron", "Blue Heron").quoted("such as Blue Heron") is None
    assert sent("team", "Blue Heron", "Red Kite").quoted("such as Blue Heron") is not None
    documents = [json.dumps({"team": "Blue Heron", "id": n}) for n in range(4)]
    assert sent("c", *documents).quoted("such as Blue Heron") is None
    mixed = [json.dumps({"team": "Blue Heron", "to": "Ada"})] * 3
    mixed.append('{"team": "Blue Heron", "lead": "Blue Heron"}')
    assert sent("c", *mixed).quoted("such as Blue Heron") == "crm.contacts.c"
    # An email, or a surname, tells of a person however often it appears.
    mail = "ada@quill.example"
    assert sent("c", mail, mail).quoted(mail) is not None
    assert sent("surname", "Quill", "Quill").quoted("a Quill") is not None


def test_the_rows_sampled_but_not_sent_show_what_repeats() -> None:
    values = ["Blue Heron", *["Blue Heron"] * 5, "Ada Quill"]
    found = Sent()
    found.add(quotes("team", values, 1))
    assert found.quoted("Blue Heron") is None
    assert found.quoted("Ada Quill") is None, "it was never sent"


def test_a_later_read_clears_what_proves_a_category() -> None:
    found = Sent()
    assert found.quoted("Blue Heron") is None
    found.add(quotes("team", ["Blue Heron"]))
    found.add(quotes("team", ["Blue Heron"]))
    assert found.quoted("Blue Heron") == "crm.contacts.team"
    found.add(quotes("owner", ["Blue Heron"]))
    found.add(quotes("team", ["Blue Heron"] * 4))
    assert found.quoted("Blue Heron") == "crm.contacts.owner"
    found.add(quotes("owner", ["Blue Heron"] * 4))
    assert found.quoted("Blue Heron") is None


def test_a_number_and_a_seeds_key_are_read_too() -> None:
    found = sent("c", "5550142999", "ada@quill.example")
    assert found.quoted({"rule": {"fixed": 5550142999}}) is not None
    assert found.quoted({"rule": {"fixed": None}, "rests_on": [5550142999]}) is None
    assert found.quoted({"seeds": {"ada@quill.example": "id > 1"}}) is not None
    assert found.quoted({"seeds": {"subject": "name = 'ada@quill.example'"}}) is not None


def test_a_name_the_survey_holds_may_be_written() -> None:
    found = sent("label", "Heron Lake", "Ada Quill")
    names = frozenset({key_words("heronLake")})
    assert found.quoted("the heron_lake column", lambda: names) is None
    assert found.quoted("the heron_lake of Ada Quill", lambda: names) == "crm.contacts.label"


def test_a_check_stays_fast_after_many_reads() -> None:
    found = Sent()
    for table in range(10):
        rows = [f"w{table}x{n} v{n}a alpha{n} beta{n}q gamma{n}" * 5 for n in range(500)]
        found.add(quotes("body", rows))
    started = time.perf_counter()
    assert found.quoted("nothing here matches at all " * 280) is None
    assert time.perf_counter() - started < 1


def propose(refine: Refine, subject: str, **choice: JsonValue) -> Written:
    given: dict[str, JsonValue] = {
        "subject": subject,
        "choice": {"channel": "handling", "method": "null", "rule": {"null": {}}, **choice},
        "reasoning": "they look like people",
        "if_version": refine.version(parse_key(subject, 2)),
    }
    return refine.propose(AGENT, Propose.model_validate_json(json.dumps(given), context=PARTS))


def test_the_session_refuses_an_agent_that_quotes_a_value(
    refine: Refine, client: httpx.Client
) -> None:
    allow(refine)
    read(client)
    given: dict[str, JsonValue] = {
        "subject": "crm.contacts.name",
        "question": "Is Zebediah Quarrington a customer?",
        "to": "role/decider",
        "reasoning": "they look like people",
        "if_version": 0,
    }
    refused = client.post("/questions", json=given)
    assert refused.status_code == 422
    assert "quotes a value read from crm.contacts.name" in refused.json()["message"]
    assert "Zebediah" not in refused.text
    claim = ClaimSubject(subject=TABLE, note="reading Zebediah Quarrington")
    with pytest.raises(RefusedError, match="quotes a value"):
        refine.claim(AGENT, claim)
    # A person may write what they like.
    refine.claim(ANA, claim)
    assert client.post("/questions", json={**given, "question": "Are these customers?"}).is_success


def test_a_new_subject_may_not_be_named_for_a_value(refine: Refine) -> None:
    refine.sent.add(quotes("name", ["Zebediah Quarrington"]))
    ask = Ask.model_validate_json(
        json.dumps(
            {
                "subject": "policy/zebediah-quarrington",
                "question": "Why?",
                "reasoning": "to know",
                "if_version": 0,
            }
        ),
        context=PARTS,
    )
    for write in (
        lambda: propose(refine, 'crm.contacts.profile:$["Zebediah Quarrington"]'),
        lambda: refine.ask(AGENT, ask),
        lambda: refine.claim(AGENT, ClaimSubject(subject=PolicyKey("zebediah-quarrington"))),
    ):
        with pytest.raises(RefusedError, match="quotes a value"):
            write()
    propose(refine, "crm.contacts.profile:$.to.name")
    with pytest.raises(RefusedError, match="quotes a value"):
        propose(refine, "crm.contacts.name", method="fixed", rule={"fixed": "Zebediah Quarrington"})
    # Once a person has written about the subject, an agent adds nothing by naming it.
    refine.ask(ANA, ask)
    refine.ask(AGENT, ask.model_copy(update={"if_version": refine.version(ask.subject)}))


def test_a_name_from_the_catalog_may_be_written(refine: Refine) -> None:
    refine.sent.add(quotes("label", ["Heron Quill", "Contacts Heron"]))
    with pytest.raises(RefusedError, match="quotes a value"):
        propose(refine, "crm.contacts.heron_quill")
    column = ColumnKey(TABLE, ColumnName("heron_quill"))
    count = CountFact(rows=1)
    refine.record(FactObserved(actor=refine.actor, subject=TABLE, fact=count))
    verdict = VerdictFact(kind=Judged.NONE, confidence=1, agreed=1, calls=1, model="m")
    refine.record(FactObserved(actor=refine.actor, subject=column, fact=verdict))
    propose(refine, "crm.contacts.heron_quill")


def test_a_question_to_a_locker_may_quote_the_locks_own_reason(refine: Refine) -> None:
    refine.sent.add(quotes("name", ["Zebediah Quarrington"]))
    placing = Lock(
        subject=TABLE,
        reasoning="Zebediah Quarrington settled this",
        if_version=refine.version(TABLE),
    )
    refine.lock(ANA, placing)
    asked = propose(refine, "crm.contacts.name").event
    assert isinstance(asked, QuestionAsked)
    assert "Zebediah" in asked.question
    with pytest.raises(RefusedError, match="quotes a value"):
        propose(refine, "crm.contacts.name", method="fixed", rule={"fixed": "Zebediah Quarrington"})


def test_an_inquiry_asked_before_a_read_is_still_answered(tmp_path: Path) -> None:
    rows = Rows(Source(), threading.Event())
    refine = Refine.start(tmp_path / "gated", NEW, rows)
    try:
        asking_first = Inquire(
            subject=ColumnKey(TABLE, ColumnName("name")),
            inquiry=InquiryKind.SHAPE,
            reasoning="are they names like Zebediah Quarrington?",
            if_version=0,
        )
        refine.inquire(AGENT, asking_first)
        refine.sent.add(quotes("name", ["Zebediah Quarrington"]))
        assert rows.gate is not None
        rows.gate.set()
        assert refine.wait_for_inquiries(10)
        ended = refine.survey.events[-1]
        assert isinstance(ended, InquiryEnded)
        assert ended.outcome is InquiryOutcome.ANSWERED
    finally:
        refine.stop()


def test_a_read_of_columns_named_like_a_value_is_recorded(refine: Refine) -> None:
    allow(refine)
    refine.sent.add(quotes("label", ["Heron Quill"]))
    named = dataclasses.replace(nothing(refine), columns=(ColumnName("heron_quill"),))
    assert isinstance(refine.read_rows(AGENT, TABLE, named, ClientReport.ASKED), RowsRead)


# Through MCP


def _drive(
    session: Session,
    said: ElicitResult | None,
    calls: int = 1,
    *,
    allow_rows: bool = False,
    mode: ConnectMode = "auto",
) -> tuple[list[str], list[str]]:
    """What the tool answered, and what the person was asked."""
    texts: list[str] = []
    asked: list[str] = []

    async def person(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
        del context
        assert said is not None
        asked.append(params.message)
        return said

    async def main() -> None:
        made = server(session, allow_rows=allow_rows)
        callback = None if said is None else person
        async with Client(made, elicitation_callback=callback, mode=mode) as mcp:
            for _ in range(calls):
                given = {"subject": "crm.contacts", "columns": ["name"], "rows": 1}
                result = await mcp.call_tool("read_rows", given)
                (content,) = result.content
                assert isinstance(content, TextContent)
                texts.append(content.text)

    anyio.run(main)
    return texts, asked


@pytest.fixture
def session(refine: Refine) -> Iterator[Session]:
    with running(refine, Reach(new_owner_token=True)) as where:
        assert where.owner_url is not None
        owner = {"Authorization": f"Bearer {where.owner_url.partition('?token=')[2]}"}
        body = {"holder": AGENT.actor.id, "kind": "agent", "model": "claude-opus-5-5"}
        issued = httpx.post(f"{where.url}/tokens", json=body, headers=owner)
        allow(refine)
        yield Session(where.url, issued.json()["token"])
        version = httpx.get(f"{where.url}/survey", headers=owner).json()["version"]
        closing = {"reasoning": "done", "if_version": version}
        assert httpx.post(f"{where.url}/close", json=closing, headers=owner).is_success


YES = ElicitResult(action="accept", content={"approve": True})


def _reports(refine: Refine) -> list[str]:
    return [str(e.client_reported) for e in refine.survey.events if isinstance(e, RowsRead)]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_the_person_at_the_client_is_asked_once(
    refine: Refine, session: Session, mode: ConnectMode
) -> None:
    """Under the protocol's newest version, which asks between calls, and older ones."""
    texts, asked = _drive(session, YES, calls=2, mode=mode)
    assert all("Zebediah" in text for text in texts)
    assert len(asked) == 1
    assert "real values, which may be personal data" in asked[0]
    assert _reports(refine) == ["asked", "asked"]


@pytest.mark.parametrize(
    ("said", "times"),
    [
        (ElicitResult(action="decline"), 1),
        (ElicitResult(action="accept", content={"approve": False}), 1),
        (ElicitResult(action="cancel"), 2),
    ],
)
def test_nothing_is_read_unless_they_say_yes(
    refine: Refine, session: Session, said: ElicitResult, times: int
) -> None:
    texts, asked = _drive(session, said, calls=2)
    assert all("didn't approve" in text for text in texts)
    assert len(asked) == times
    assert _reports(refine) == []


def test_a_client_that_cant_ask_needs_the_option(refine: Refine, session: Session) -> None:
    ((text,), _) = _drive(session, None)
    assert "can't ask the person" in text
    # The model reads this, so it doesn't say how to start the server otherwise.
    assert "--allow-rows" not in text
    assert _reports(refine) == []
    ((text,), _) = _drive(session, None, allow_rows=True)
    assert "Zebediah" in text
    assert _reports(refine) == ["option"]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("approve", [True, False])
def test_calls_made_together_ask_once_and_share_the_answer(
    refine: Refine, session: Session, mode: ConnectMode, *, approve: bool
) -> None:
    asked: list[str] = []
    texts: list[str] = []

    async def person(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
        del context
        asked.append(params.message)
        await anyio.sleep(0.2)
        return ElicitResult(action="accept", content={"approve": approve})

    async def main() -> None:
        async with Client(server(session), elicitation_callback=person, mode=mode) as mcp:

            async def call() -> None:
                given = {"subject": "crm.contacts", "columns": ["name"], "rows": 1}
                (content,) = (await mcp.call_tool("read_rows", given)).content
                assert isinstance(content, TextContent)
                texts.append(content.text)

            async with anyio.create_task_group() as calls:
                calls.start_soon(call)
                calls.start_soon(call)

    anyio.run(main)
    assert len(asked) == 1
    wanted = "Zebediah" if approve else "didn't approve"
    assert len(texts) == 2
    assert all(wanted in text for text in texts)
    assert _reports(refine) == (["asked", "asked"] if approve else [])


def test_a_no_ends_an_approval_and_a_call_obeys_its_own_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    yes = AcceptedElicitation(data=Yes(approve=True))

    async def main() -> None:
        # A question nobody answered in time is asked again.
        monkeypatch.setattr(mcp_server, "ASK_LASTS", 0.0)
        approval = Approval("http://127.0.0.1:1", given=False)
        assert isinstance(await approval.question(can_ask=lambda: True), Elicit)
        monkeypatch.setattr(mcp_server, "ASK_LASTS", 60.0)
        assert isinstance(await approval.question(can_ask=lambda: True), Elicit)
        # A third call waits only so long for the answer.
        monkeypatch.setattr(mcp_server, "ASK_WAIT", 0.01)
        with pytest.raises(ToolError, match="still being asked"):
            await approval.question(can_ask=lambda: True)
        assert approval.heard(yes) is ClientReport.ASKED
        known = await approval.question(can_ask=lambda: True)
        assert isinstance(known, Yes)
        assert approval.heard(AcceptedElicitation(data=known)) is ClientReport.ASKED
        # The first question's answer comes late, and is no.
        with pytest.raises(ToolError, match="didn't approve"):
            approval.heard(DeclinedElicitation())
        with pytest.raises(ToolError, match="didn't approve"):
            approval.heard(AcceptedElicitation(data=known))
        with pytest.raises(ToolError, match="didn't approve"):
            await approval.question(can_ask=lambda: True)

    anyio.run(main)


def test_the_model_cant_answer_for_the_person(refine: Refine, session: Session) -> None:
    async def main() -> str:
        async with Client(server(session)) as mcp:
            (tool,) = [t for t in (await mcp.list_tools()).tools if t.name == "read_rows"]
            assert set(tool.input_schema["properties"]) == {"subject", "columns", "rows"}
            said = {"action": "accept", "data": {"approve": True}}
            given = {"subject": "crm.contacts", "said": said}
            (content,) = (await mcp.call_tool("read_rows", given)).content
            assert isinstance(content, TextContent)
            return content.text

    assert "can't ask the person" in anyio.run(main)
    assert _reports(refine) == []


def test_the_command_line_takes_both_options(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--dry-run", "refine", "mcp", "--allow-rows"]) == 0
    assert json.loads(capsys.readouterr().out)["allow_rows"] is True
    argv = ["--dry-run", "refine", "serve", "--state", "s", "--allow-agent-rows"]
    assert cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["allow_agent_rows"] is True
