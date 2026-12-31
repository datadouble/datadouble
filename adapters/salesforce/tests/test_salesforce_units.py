# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Salesforce adapter's parts, against the fake org and recorded cassettes."""

import datetime as dt
import io
import json
import tarfile
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import httpx
import pytest

from datadouble import api
from datadouble.catalog import (
    Catalog,
    CatalogLock,
    Column,
    ColumnKind,
    Limit,
    LimitUnit,
    Requirement,
    RequirementKind,
    Table,
    VersionFrom,
)
from datadouble.engine import (
    Described,
    EngineError,
    ProfileTimeoutError,
    SampleMethod,
    Tooling,
    Transformation,
    Typed,
)
from datadouble.locales import packs
from datadouble.names import ColumnName, ColumnRef, EngineName, GroupName, SourceName, TableName
from datadouble.pii import Detectors
from datadouble.planner import (
    Fixup,
    Plan,
    PlanError,
    PlannedGroup,
    PlannedRule,
    PlanOptions,
    SourceCatalog,
    plan,
)
from datadouble.registry import installed
from datadouble.run import Run, RunOptions, Stage
from datadouble.settings import SettingsError
from datadouble.spec import (
    ExpressionRule,
    Hook,
    ImageFormat,
    Locale,
    NullOptions,
    NullRule,
    ShortenOptions,
    ShortenRule,
    StrictLevel,
    StrictOverrides,
    TransformHook,
    parse_spec,
)
from datadouble.subset import (
    AllOf,
    AllRows,
    AnyNull,
    AnyOf,
    Condition,
    Edge,
    EdgeMode,
    NoRows,
    Predicate,
    SelectedBy,
    ValuesIn,
    when_of,
)
from datadouble.survey.profiling import Hint, profile
from datadouble.survey.profiling import Options as ProfilingOptions
from datadouble_salesforce import FAKE_URL, SalesforceEngine
from datadouble_salesforce import engine as engine_entry
from datadouble_salesforce import profile as profile_module
from datadouble_salesforce import record as recorder
from datadouble_salesforce import source as source_module
from datadouble_salesforce.cassettes import (
    EXAMPLE_HOST,
    EXAMPLE_ORG_ID,
    Cassette,
    CassetteError,
    Interaction,
    RecordingTransport,
    ReplayTransport,
    scrub,
)
from datadouble_salesforce.fake import (
    FakeField,
    FakeOrg,
    FakeTransport,
    FakeUser,
    add_person_accounts,
    sample_org,
)
from datadouble_salesforce.org import (
    FieldDescription,
    ObjectDescription,
    ObjectSummary,
    Record,
    RefusedError,
    RestOrg,
)
from datadouble_salesforce.profile import SalesforceProfile
from datadouble_salesforce.soql import (
    SoqlError,
    datetime_literal,
    literal,
    translate,
    where,
    wheres,
)
from datadouble_salesforce.source import (
    MIRRORS,
    Objects,
    RecordType,
    SalesforceSource,
    StoredColumn,
    derived,
    hidden_fields,
    kind,
    matches,
    namespace,
    typed,
    unfit,
)
from datadouble_salesforce.working import SalesforceWorking

if TYPE_CHECKING:
    from pydantic import JsonValue

CASSETTE = Path(__file__).parent / "cassettes" / "org.json"
HIDDEN_CASSETTE = Path(__file__).parent / "cassettes" / "org-hidden.json"
# What the cassettes were recorded from: the objects, the custom object and
# its reference to Account, the managed package, and the fields field-level
# security hid for the hidden cassette.
OBJECTS = ("Account", "Contact", "Opportunity", "Case")
# What the committed cassettes recorded: the org's custom object and its
# reference to Account, its managed package, and the fields field-level
# security hid once the recording user's permission sets were removed.
CUSTOM = "Subscription__c"
CUSTOM_REFERENCE = "Account__c"
PACKAGE = "dlrs"
HIDDEN = (
    "Account.Active_Subscription_Total__c",
    "Contact.BuyerAttributes",
    "Contact.DoNotCall",
    "Contact.GenderIdentity",
    "Contact.HasOptedOutOfEmail",
    "Contact.HasOptedOutOfFax",
    "Contact.Pronouns",
)
AS_OF = dt.datetime(2026, 1, 2, 3, 4, 5, 6000, tzinfo=dt.UTC)
ACCOUNT = TableName.of("Account")
CONTACT = TableName.of("Contact")


@contextmanager
def _org(path: Path, transport: httpx.BaseTransport | None = None) -> Generator[RestOrg]:
    headers = {"Authorization": "Bearer fake"}
    used = transport or FakeTransport(FakeOrg(path))
    with httpx.Client(base_url=FAKE_URL, headers=headers, transport=used) as client:
        yield RestOrg(client, poll_seconds=0.0)


@pytest.fixture
def org(tmp_path: Path) -> Iterator[RestOrg]:
    """A client of the sample fake org."""
    sample_org(tmp_path / "org.sqlite")
    with _org(tmp_path / "org.sqlite") as client:
        yield client


# SOQL


def test_literals() -> None:
    assert literal(None) == "null"
    assert literal(value=True) == "true"
    assert literal(value=False) == "false"
    assert literal(7) == "7"
    assert literal(1.5) == "1.500000"
    assert literal("O'Brien \\ co") == "'O\\'Brien \\\\ co'"
    assert datetime_literal(AS_OF) == "2026-01-02T03:04:05.006Z"


def test_conditions_render_as_soql() -> None:
    assert where(AllRows(), AS_OF) is None
    assert where(NoRows(), AS_OF) == "Id = null"
    assert (
        where(Predicate("CreatedDate <= :as_of"), AS_OF)
        == "CreatedDate <= 2026-01-02T03:04:05.006Z"
    )
    assert where(ValuesIn((ColumnName("Id"),), frozenset()), AS_OF) == "Id = null"
    assert (
        where(ValuesIn((ColumnName("Id"),), frozenset({("b",), ("a",)})), AS_OF)
        == "Id IN ('a', 'b')"
    )
    pair = ValuesIn((ColumnName("A"), ColumnName("B")), frozenset({(1, None), (2, True)}))
    assert where(pair, AS_OF) == "(A = 1 AND B = null) OR (A = 2 AND B = true)"
    assert where(AnyNull((ColumnName("A"), ColumnName("B"))), AS_OF) == "A = null OR B = null"
    assert where(AnyOf((Predicate("A = 1"), AllRows())), AS_OF) is None
    assert where(AnyOf((Predicate("A = 1"), Predicate("B = 2"))), AS_OF) == "(A = 1) OR (B = 2)"
    assert where(AllOf((Predicate("A = 1"), AllRows())), AS_OF) == "A = 1"
    assert where(AllOf(()), AS_OF) is None
    assert where(AnyOf(()), AS_OF) == "Id = null"
    with pytest.raises(EngineError, match="nested selections"):
        where(SelectedBy((ColumnName("A"),), ACCOUNT, (ColumnName("Id"),)), AS_OF)
    with pytest.raises(EngineError, match="no SOQL literal"):
        where(ValuesIn((ColumnName("Id"),), frozenset({(b"x",)})), AS_OF)


def test_a_bare_boolean_is_every_record_or_none() -> None:
    ids = ValuesIn((ColumnName("Id"),), frozenset({("a",)}))
    newer = Predicate("A > 1")
    for text in ("TRUE", "true", " True\n"):
        assert where(Predicate(text), AS_OF) is None
        assert where(AnyOf((Predicate(text), ids)), AS_OF) is None
        assert where(AllOf((Predicate(text), ids)), AS_OF) == "Id IN ('a')"
    for text in ("FALSE", "false"):
        assert where(Predicate(text), AS_OF) == "Id = null"
        assert where(AnyOf((Predicate(text), ids)), AS_OF) == "Id IN ('a')"
        assert where(AllOf((Predicate(text), ids)), AS_OF) == "Id = null"
        both = AllOf((newer, AnyOf((Predicate(text), ids, AnyNull((ColumnName("B"),))))))
        assert where(both, AS_OF) == "(A > 1) AND ((Id IN ('a')) OR (B = null))"
    assert wheres(AnyOf((Predicate("TRUE"), ids)), AS_OF, 5) == [None]
    # Only the whole condition: anything longer is the spec's own SOQL.
    assert where(Predicate("Flag = TRUE"), AS_OF) == "Flag = TRUE"


def test_the_anchor_can_be_moved_back_by_days() -> None:
    assert where(Predicate("CreatedDate >= :as_of - 30 days"), AS_OF) == (
        "CreatedDate >= 2025-12-03T03:04:05.006Z"
    )
    assert where(Predicate("A >= :as_of-1 day AND B <= :as_of"), AS_OF) == (
        "A >= 2026-01-01T03:04:05.006Z AND B <= 2026-01-02T03:04:05.006Z"
    )


def test_long_conditions_are_split() -> None:
    values = frozenset((f"{n:018d}",) for n in range(100))
    condition = AllOf(
        (Predicate("A = 1"), AnyOf((ValuesIn((ColumnName("Id"),), values), NoRows())))
    )
    parts = wheres(condition, AS_OF, 1000)
    assert len(parts) > 1
    assert all(part is not None and len(part) <= 1000 for part in parts)
    assert sum(str(part).count("'") for part in parts) == 200
    assert wheres(AllRows(), AS_OF, 10) == [None]
    with pytest.raises(EngineError, match="longer than SOQL allows"):
        wheres(Predicate("A = 1 AND B = 2"), AS_OF, 5)
    with pytest.raises(EngineError, match="longer than SOQL allows"):
        wheres(ValuesIn((ColumnName("Id"),), frozenset({("abcdef",)})), AS_OF, 5)


FIELDS = {"account": {"id": "Id", "name": "Name", "score": "Score", "flag": "Flag"}}


def _translate(query: str) -> tuple[str, tuple[object, ...]]:
    translated = translate(query, lambda name: FIELDS.get(name.lower()))
    return translated.sql, translated.parameters


def test_soql_translates_to_sqlite() -> None:
    sql, parameters = _translate(
        "select id, NAME from Account where (Name = 'a\\'b' or Name != null) and not Score < 1.5"
        " and Flag = TRUE and Name like 'x%' and Id in ('1', '2') and Id not in (3)"
        " order by Name desc, Id limit 5"
    )
    assert sql == (
        'SELECT "Id", "Name" FROM "Account" WHERE ("Name" = ? COLLATE NOCASE OR "Name" IS NOT NULL)'
        ' AND NOT ("Score" < ?) AND "Flag" = ? AND "Name" LIKE ? ESCAPE \'\\\' AND'
        ' "Id" COLLATE NOCASE IN (?, ?) AND "Id" NOT IN (?) ORDER BY "Name" DESC, "Id" LIMIT 5'
    )
    assert parameters == ("a'b", 1.5, 1, "x%", "1", "2", 3)
    _, parameters = _translate(
        "SELECT Id FROM Account WHERE Name = null AND Name > 2026-01-02T03:04:05+01:00"
        " AND Name < 2026-01-02 AND Name = 'tab\\there' AND Flag = false"
    )
    assert parameters == ("2026-01-02T02:04:05.000Z", "2026-01-02", "tab\there", 0)


@pytest.mark.parametrize(
    ("query", "problem"),
    [
        ("SELECT Id FROM Account WHERE Name = ~", "at character"),
        ("SELECT Id FROM Nothing", "no object Nothing"),
        ("SELECT Owner.Name FROM Account", "relationship fields"),
        ("SELECT Missing FROM Account", "no field Missing"),
        ("SELECT Id FROM Account WHERE Name = )", "expected a value"),
        ("SELECT Id FROM Account WHERE Name NOT = 'x'", "NOT must come before"),
        ("SELECT Id FROM Account WHERE Name < null", "null compares only"),
        ("SELECT Id FROM Account LIMIT 5 extra", "unexpected text"),
        ("SELECT Id FROM Account WHERE (TRUE)", "a boolean is not a condition"),
        ("SELECT Id FROM Account WHERE", "expected name"),
        ("SELECT FROM Account", "expected FROM"),
    ],
)
def test_soql_outside_the_subset(query: str, problem: str) -> None:
    with pytest.raises(SoqlError, match=problem):
        _translate(query)


# The fake org and the client


def test_the_client_reads_the_fake(org: RestOrg) -> None:
    assert "62.0" in org.versions()
    names = {summary.name for summary in org.objects()}
    assert {"Account", "AccountHistory", "AppMenuItem"} <= names
    contact = org.describe("Contact")
    assert {f.name for f in contact.fields} >= {"Id", "AccountId", "Email"}
    rows = list(org.query("SELECT Id, HasOptedOutOfEmail FROM Contact"))
    assert len(rows) == 60
    assert {type(row["HasOptedOutOfEmail"]) for row in rows} == {bool}
    exported = list(org.export("SELECT Id, Phone FROM Contact WHERE Phone = null"))
    assert exported == []


def test_queries_and_exports_page(tmp_path: Path) -> None:
    sample_org(tmp_path / "org.sqlite")
    transport = FakeTransport(FakeOrg(tmp_path / "org.sqlite"), page=7)
    with _org(tmp_path / "org.sqlite", transport) as client:
        assert len(list(client.query("SELECT Id FROM Contact"))) == 60
        exported = list(client.export("SELECT Id, AnnualRevenue FROM Account"))
    assert len(exported) == 30
    assert exported[1]["AnnualRevenue"] == "10000.5"


def test_the_fake_fails_as_salesforce_does(tmp_path: Path, org: RestOrg) -> None:
    with pytest.raises(EngineError, match="describing Nothing failed with HTTP 404: NOT_FOUND"):
        org.describe("Nothing")
    with pytest.raises(EngineError, match="HTTP 400: MALFORMED_QUERY"):
        list(org.query("SELECT Id FROM Account WHERE ~"))
    chosen = "SELECT Id FROM Account WHERE "
    for bare in ("TRUE", "(FALSE)", "Name = 'x' OR TRUE"):
        with pytest.raises(EngineError, match="querying failed with HTTP 400: MALFORMED_QUERY"):
            list(org.query(chosen + bare))
        with pytest.raises(
            EngineError, match="starting an export failed with HTTP 400: INVALIDJOB"
        ):
            list(org.export(chosen + bare))
    with pytest.raises(EngineError, match="HTTP 400: INVALID_FIELD"):
        list(org.query("SELECT Id FROM Account WHERE Nothing__c = 1"))
    with pytest.raises(EngineError, match="the export ended Failed"):
        list(org.export("SELECT Id FROM Account WHERE Nothing__c = 1"))
    with pytest.raises(EngineError, match="HTTP 400: INVALID_TYPE"):
        list(org.tooling_query("SELECT Id FROM ApexClass"))
    with pytest.raises(EngineError, match="HTTP 404: NOT_FOUND"):
        org.describe("Account/limits")
    transport = FakeTransport(FakeOrg(tmp_path / "org.sqlite"))
    authorized = {"Authorization": "Bearer fake"}
    with httpx.Client(base_url=FAKE_URL, headers=authorized, transport=transport) as client:
        assert client.get("/elsewhere").status_code == 404
    with (
        httpx.Client(base_url=FAKE_URL, transport=transport) as client,
        pytest.raises(EngineError, match="HTTP 401: INVALID_SESSION_ID"),
    ):
        RestOrg(client).versions()


def _canned(*responses: httpx.Response) -> httpx.MockTransport:
    queue = list(responses)
    return httpx.MockTransport(lambda _: queue.pop(0))


def test_client_failures() -> None:
    def broken(_: httpx.Request) -> httpx.Response:
        message = "refused"
        raise httpx.ConnectError(message)

    with (
        httpx.Client(base_url=FAKE_URL, transport=httpx.MockTransport(broken)) as client,
        pytest.raises(EngineError, match="listing the API versions failed: ConnectError"),
    ):
        RestOrg(client).versions()
    plain = httpx.Response(500, text="not json")
    started = httpx.Response(200, json={"id": "j1", "state": "UploadComplete"})
    failed = httpx.Response(200, json={"id": "j1", "state": "Failed"})
    transport = _canned(plain, started, failed)
    with httpx.Client(base_url=FAKE_URL, transport=transport) as client:
        org = RestOrg(client, poll_seconds=0.0)
        with pytest.raises(EngineError, match=r"failed with HTTP 500$"):
            org.versions()
        with pytest.raises(EngineError, match="the export ended Failed"):
            list(org.export("SELECT Id FROM Account"))


# Cassettes


def test_recordings_replay(tmp_path: Path) -> None:
    sample_org(tmp_path / "org.sqlite")
    recording = RecordingTransport(FakeTransport(FakeOrg(tmp_path / "org.sqlite"), page=40))
    with _org(tmp_path / "org.sqlite", recording) as client:
        first = list(client.export("SELECT Id FROM Contact"))
    cassette = scrub(recording.cassette(), FAKE_URL)
    (tmp_path / "cassette.json").write_text(cassette.text(), "utf-8")
    replay = ReplayTransport(Cassette.read(tmp_path / "cassette.json"))
    with _org(tmp_path / "org.sqlite", replay) as replayed:
        assert list(replayed.export("SELECT Id FROM Contact")) == first
        # Requests that repeat get their last recorded response again.
        assert list(replayed.export("SELECT Id FROM Contact")) == first
        with pytest.raises(EngineError, match="listing the API versions failed: CassetteError"):
            replayed.versions()
    with pytest.raises(CassetteError, match="no response to GET /services/data/"):
        ReplayTransport(cassette).handle_request(httpx.Request("GET", f"{FAKE_URL}/services/data/"))


def test_the_committed_cassette_replays() -> None:
    replay = ReplayTransport(Cassette.read(CASSETTE))
    with httpx.Client(base_url="https://" + EXAMPLE_HOST, transport=replay) as client:
        org = RestOrg(client, poll_seconds=0.0)
        exercised = recorder.exercise(SalesforceSource(org, "62.0", (*OBJECTS, CUSTOM)))
    assert exercised.catalog.tables
    for table in exercised.catalog.tables:
        assert table.primary_key == (ColumnName("Id"),)
        assert exercised.queried[table.name.name] == exercised.exported[table.name.name]
    # The org's customizations: a custom object referring to Account, and a
    # managed package.
    (custom,) = (t for t in exercised.catalog.tables if t.name.name == CUSTOM)
    assert {(fk.columns, fk.target.name) for fk in custom.foreign_keys} >= {
        ((ColumnName(CUSTOM_REFERENCE),), "Account")
    }
    assert {(r.kind, r.name) for r in exercised.catalog.requirements} >= {
        (RequirementKind.PACKAGE, PACKAGE)
    }
    # Fields the org derives are left out; an account's Name names itself and is kept.
    columns = {t.name.name: {c.name for c in t.columns} for t in exercised.catalog.tables}
    assert "Name" not in columns["Contact"]
    assert {"FirstName", "LastName", "CreatedDate"} <= columns["Contact"]
    assert columns["Case"].isdisjoint(MIRRORS["Case"] | {"CaseNumber"})
    assert "Fiscal" not in columns["Opportunity"]
    assert "Name" in columns["Account"]


def test_the_hidden_cassette_fails() -> None:
    replay = ReplayTransport(Cassette.read(HIDDEN_CASSETTE))
    with httpx.Client(base_url="https://" + EXAMPLE_HOST, transport=replay) as client:
        org = RestOrg(client, poll_seconds=0.0)
        source = SalesforceSource(org, "62.0", (*OBJECTS, CUSTOM))
        with pytest.raises(EngineError) as failure:
            source.catalog()
    assert f"hides {len(HIDDEN)} field(s)" in str(failure.value)
    assert f": {', '.join(HIDDEN)};" in str(failure.value)


def test_the_scrubber_removes_credentials_hosts_and_org_ids() -> None:
    session = "00D5e000000AbCdEAG!AQ4AQNotARealSessionJustAShape.x_y-z"
    instance = "https://example-dev-ed.my.salesforce.com"
    login = json.dumps(
        {
            "access_token": session,
            "instance_url": instance,
            "id": "https://login.salesforce.com/id/00D5e000000AbCdEAG/0055e000001XyZaAAK",
            "signature": "c2lnbmF0dXJl",
            "refresh_token": "5Aep861NotARealRefreshToken",
        }
    )
    synthetic = Cassette(
        interactions=(
            Interaction(
                method="POST",
                url="/services/oauth2/token",
                body="grant_type=refresh_token&refresh_token=5Aep861NotARealRefreshToken",
                status=200,
                headers={
                    "content-type": "application/json",
                    "set-cookie": "sid=00D5e000000AbCd!AQ4AQOther; domain=.salesforce.com",
                    "authorization": f"Bearer {session}",
                },
                response=login,
            ),
            Interaction(
                method="GET",
                url="/services/data/v62.0/query/?q=SELECT+Id+FROM+Organization+WHERE+Id+%3D+%2700D5e000000AbCd%27",
                body="",
                status=200,
                headers={"Sforce-Locator": "null"},
                response=json.dumps(
                    {
                        "records": [
                            {
                                "attributes": {
                                    "url": f"{instance}/services/data/v62.0/sobjects"
                                    "/Organization/00D5e000000AbCdEAG"
                                },
                                "Id": "00D5e000000AbCdEAG",
                                "sessionId": "00D5e000000AbCd!AQ4AQOther",
                                "LoginUrl": "https://example-dev-ed.lightning.force.com/one",
                            }
                        ]
                    }
                ),
            ),
        )
    )
    cleaned = scrub(synthetic, instance, ("5Aep861NotARealRefreshToken",))
    text = cleaned.model_dump_json()
    for secret in (
        session,
        "AQ4AQ",
        "5Aep861",
        "c2lnbmF0dXJl",
        "example-dev-ed",
        "salesforce.com",
        "force.com",
        "00D5e000000AbCd",
        "sid=",
    ):
        assert secret not in text, secret
    assert EXAMPLE_HOST in text
    assert EXAMPLE_ORG_ID in text
    assert EXAMPLE_ORG_ID[:15] in text
    assert cleaned.interactions[0].headers == {"content-type": "application/json"}
    assert cleaned.interactions[1].headers == {"Sforce-Locator": "null"}
    # Without an instance URL or secrets, the patterns still apply.
    assert scrub(synthetic, "", ("",)).model_dump_json().count("salesforce.com") == 0


def test_the_recorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert recorder.main(["--fake", "--objects", "Case"]) == 0
    output = capsys.readouterr()
    assert "over 1 objects" in output.err
    assert Cassette.model_validate_json(output.out).interactions
    # sf org display redacts the token, which sf org auth show-access-token prints.
    display = {
        "status": 0,
        "result": {
            "accessToken": "[REDACTED]",
            "instanceUrl": "https://example-dev-ed.my.salesforce.com",
            "id": "00D5e000000AbCdEAG",
        },
    }
    token = {"status": 0, "result": {"accessToken": "00D5e000000AbCdEAG!AQ4AQSecret"}}
    monkeypatch.setattr("sys.stdin", io.StringIO('{"result": {"accessToken": "secret-ish"}}'))
    assert recorder.main([]) == 2
    assert "secret-ish" not in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO('{"result": {}} ["not", "a", "login"]'))
    assert recorder.main([]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{json.dumps(display)}\n{json.dumps(token)}\n"))

    def transport(**_: object) -> FakeTransport:
        return FakeTransport(sample_org(tmp_path / "org.sqlite"))

    monkeypatch.setattr(httpx, "HTTPTransport", transport)

    def no_wait(_seconds: float) -> None:
        pass

    # A real org's Bulk jobs are polled every two seconds; the fake's need no wait.
    monkeypatch.setattr("datadouble_salesforce.org.time.sleep", no_wait)
    assert recorder.main(["--objects", "Lead"]) == 0
    text = capsys.readouterr().out
    assert "AQ4AQSecret" not in text
    assert "00D5e000000AbCdEAG" not in text


# The source


def test_catalog_choices() -> None:
    assert kind("email") is ColumnKind.TEXT
    assert kind("reference") is ColumnKind.OTHER
    assert kind("currency") is ColumnKind.DECIMAL
    assert kind("anyType") is ColumnKind.OTHER
    every = {"queryable": True, "retrieveable": True, "replicateable": True}
    assert unfit(ObjectSummary(name="Account", **every)) is None
    # Whether the user may create records doesn't matter.
    assert unfit(ObjectSummary(name="Account", **every | {"createable": False})) is None
    assert unfit(ObjectSummary(name="Account", **every | {"replicateable": False}))
    assert unfit(ObjectSummary(name="AccountFeed", **every))
    assert unfit(ObjectSummary(name="Setting__mdt", **every))
    assert matches("Account", ())
    assert matches("Acme__Thing__c", ("Acme__*",))
    assert not matches("Account", ("Acme__*",))


def test_a_read_only_user_gets_the_objects_anyone_can_create(tmp_path: Path) -> None:
    fake = sample_org(tmp_path / "org.sqlite")
    with _org(tmp_path / "org.sqlite") as client:
        as_admin = SalesforceSource(client, "62.0", ()).catalog().names()
    fake.connect_as(FakeUser.READ_ONLY)
    with _org(tmp_path / "org.sqlite") as client:
        assert not any(s.createable for s in client.objects())
        read_only = SalesforceSource(client, "62.0", ()).catalog().names()
    assert read_only == as_admin
    assert {ACCOUNT, CONTACT} <= set(read_only)
    # Record types can be replicated but never created.
    assert TableName.of("RecordType") not in read_only


def test_each_objects_pattern_must_keep_an_object(tmp_path: Path) -> None:
    fake = sample_org(tmp_path / "org.sqlite")
    fake.connect_as(FakeUser.READ_ONLY)
    with _org(tmp_path / "org.sqlite") as client:
        patterns = ("Account", "RecordType", "Account*", "AccountHistory", "Nothing__c")
        with pytest.raises(EngineError) as failure:
            SalesforceSource(client, "62.0", patterns).catalog()
    message = str(failure.value)
    assert message.startswith("each pattern in sources.<name>.connection.objects must keep")
    assert "'Account' keeps" not in message
    # A pattern that keeps one object can leave out others.
    assert "'Account*'" not in message
    assert "'RecordType' keeps no object: RecordType can never be created" in message
    assert "'AccountHistory' keeps no object: AccountHistory is a history" in message
    assert "'Nothing__c' matches no object the connecting user can see" in message


def test_derived_fields() -> None:
    # As Salesforce answers: JSON, which the strict model reads.
    description = ObjectDescription.model_validate_json(
        json.dumps(
            {
                "name": "Contact",
                "fields": [
                    {"name": "Id", "type": "id"},
                    {"name": "FirstName", "type": "string", "compoundFieldName": "Name"},
                    {"name": "LastName", "type": "string", "compoundFieldName": "Name"},
                    {
                        "name": "Name",
                        "type": "string",
                        "compoundFieldName": None,
                        "createable": False,
                    },
                    {"name": "Score__c", "type": "double", "calculated": True},
                    {"name": "Number__c", "type": "string", "autoNumber": True},
                    {"name": "Title", "type": "string", "compoundFieldName": "Title"},
                    {"name": "CreatedDate", "type": "datetime", "nillable": False},
                ],
            }
        )
    )
    assert derived(description) == {"Name", "Score__c", "Number__c"}
    # A compound field that names itself is stored, as an account's Name is with
    # Person Accounts on, whether or not the user may set it.
    for createable in (True, False):
        account = ObjectDescription.model_validate_json(
            json.dumps(
                {
                    "name": "Account",
                    "fields": [
                        {
                            "name": "FirstName",
                            "type": "string",
                            "compoundFieldName": "Name",
                            "createable": createable,
                        },
                        {
                            "name": "Name",
                            "type": "string",
                            "compoundFieldName": "Name",
                            "createable": createable,
                        },
                    ],
                }
            )
        )
        assert derived(account) == frozenset()


@pytest.mark.parametrize("user", list(FakeUser))
def test_person_accounts_keep_the_account_name_and_need_a_rule_on_it(
    tmp_path: Path, user: FakeUser
) -> None:
    fake = sample_org(tmp_path / "org.sqlite")
    people = add_person_accounts(fake)
    # A read-only user can't set the name fields, so createable says nothing.
    fake.connect_as(user)
    with _org(tmp_path / "org.sqlite") as client:
        source = SalesforceSource(client, "62.0", ("Account", "Contact"))
        catalog = source.catalog()
        account = catalog.table(ACCOUNT)
        assert account is not None
        name = next(c for c in account.columns if c.name == "Name")
        assert name.derived_from == (
            ColumnName("Salutation"),
            ColumnName("FirstName"),
            ColumnName("LastName"),
        )
        # A contact's Name can't be set, so it is still left out.
        contact = catalog.table(CONTACT)
        assert contact is not None
        assert "Name" not in {c.name for c in contact.columns}
        names = {r["Id"]: r["Name"] for r in client.query("SELECT Id, Name FROM Account")}
        assert [names[i] for i in people] == ["Grace Hopper", "Alan Turing"]
    sources = (SourceCatalog(name=SourceName("app"), catalog=catalog, server_version="62.0"),)
    base = (
        "name: crm\nsources:\n  app:\n    engine: salesforce\n    connection:\n"
        "      fake: x\nsubset:\n  unselected: all\nstore:\n  - filesystem:\n"
        "      path: /tmp/store\nanonymize:\n  Account:\n    FirstName:\n"
        "      faker: first_name\n"
    )
    options = PlanOptions(strict=StrictOverrides(data=StrictLevel.OFF))
    capabilities = SalesforceEngine().capabilities()
    with pytest.raises(PlanError) as caught:
        plan(parse_spec(base), sources, None, capabilities, options)
    assert (
        "Account.Name is built from FirstName on some rows, so it holds their real values"
        " there; give it a rule that anonymizes too"
    ) in caught.value.problems
    ruled = base + "    Name:\n      faker: name\n"
    assert plan(parse_spec(ruled), sources, None, capabilities, options).anonymization


def test_the_catalog_leaves_out_derived_fields(org: RestOrg) -> None:
    catalog = SalesforceSource(org, "62.0", ("Account", "Contact", "Case")).catalog()
    columns = {t.name.name: {c.name for c in t.columns} for t in catalog.tables}
    assert columns["Contact"].isdisjoint({"Name", "Greeting__c"})
    assert {"FirstName", "LastName", "CreatedDate"} <= columns["Contact"]
    assert columns["Case"].isdisjoint({"CaseNumber", "ContactEmail"})
    assert {"Subject", "ContactId"} <= columns["Case"]
    assert {"Name", "CreatedDate"} <= columns["Account"]
    assert "BillingAddress" not in columns["Account"]


def test_exported_values_are_typed() -> None:
    def column(kind_: ColumnKind) -> StoredColumn:
        return StoredColumn(name=ColumnName("F"), type=str(kind_), kind=kind_)

    assert typed("", column(ColumnKind.TEXT)) is None
    assert typed("TRUE", column(ColumnKind.BOOLEAN)) is True
    assert typed("12", column(ColumnKind.INTEGER)) == 12
    assert typed("1.5", column(ColumnKind.FLOAT)) == 1.5
    assert typed("1.50", column(ColumnKind.DECIMAL)) == "1.50"
    with pytest.raises(EngineError, match="an exported value of F is not a boolean"):
        typed("yes", column(ColumnKind.BOOLEAN))
    with pytest.raises(EngineError, match="is not a integer"):
        typed("x", column(ColumnKind.INTEGER))


def test_the_source(org: RestOrg) -> None:
    source = SalesforceSource(org, "62.0", ())
    assert source.server_version() == "62.0"
    with pytest.raises(EngineError, match=r"does not offer API version 9\.0; its latest is 64\.0"):
        SalesforceSource(org, "9.0", ()).server_version()
    with source.snapshot(AS_OF) as snapshot:
        assert snapshot.project(ACCOUNT, NoRows(), (ColumnName("Id"),)) == set()
        pairs = set(
            snapshot.project(CONTACT, AllRows(), (ColumnName("accountid"), ColumnName("Id")))
        )
        assert len(pairs) == 60
        assert any(pair[0] is None for pair in pairs)


def test_packages_without_a_namespace(tmp_path: Path) -> None:
    fake = FakeOrg(tmp_path / "org.sqlite")
    fake.add_package("", "Unmanaged Things", "2")
    fake.add_package("", "", "1")
    with _org(tmp_path / "org.sqlite") as org:
        requirements = SalesforceSource(org, "62.0", ()).catalog().requirements
    assert [(r.name, r.version) for r in requirements] == [("Unmanaged Things", "2.0.0")]


def test_a_user_who_cant_list_packages_gets_their_namespaces(tmp_path: Path) -> None:
    fake = sample_org(tmp_path / "org.sqlite")
    fake.connect_as(FakeUser.READ_ONLY)
    unknown = Requirement(
        kind=RequirementKind.PACKAGE, name="dd_ratings", version_from=VersionFrom.UNKNOWN
    )
    with _org(tmp_path / "org.sqlite") as client:
        with pytest.raises(EngineError, match="INVALID_TYPE"):
            list(
                client.tooling_query(
                    "SELECT SubscriberPackage.Name FROM InstalledSubscriberPackage"
                )
            )
        assert SalesforceSource(client, "62.0", ()).catalog().requirements == (unknown,)
        # The spec can give the versions, and name packages no object or field shows.
        given = SalesforceSource(
            client, "62.0", (), package_versions={"dd_ratings": "1.4.0", "acme": "2.0.1"}
        ).catalog()
        # Only objects and fields in the catalog count.
        narrowed = SalesforceSource(client, "62.0", ("Account",)).catalog()
    assert given.requirements == (
        Requirement(
            kind=RequirementKind.PACKAGE,
            name="acme",
            version="2.0.1",
            version_from=VersionFrom.SPEC,
        ),
        unknown.model_copy(update={"version": "1.4.0", "version_from": VersionFrom.SPEC}),
    )
    assert narrowed.requirements == ()
    assert namespace("dd_ratings__Score__c") == "dd_ratings"
    assert namespace("Score__c") is None
    assert namespace("Account") is None


def test_package_versions_must_agree_with_the_listed_packages(tmp_path: Path) -> None:
    sample_org(tmp_path / "org.sqlite")
    with _org(tmp_path / "org.sqlite") as client:
        agreed = SalesforceSource(client, "62.0", (), package_versions={"dd_ratings": "1.4.0"})
        assert agreed.catalog().requirements == (
            Requirement(kind=RequirementKind.PACKAGE, name="dd_ratings", version="1.4.0"),
        )
        wrong = {"dd_ratings": "1.5.0", "acme": "1.0.0"}
        with pytest.raises(EngineError) as failure:
            SalesforceSource(client, "62.0", (), package_versions=wrong).catalog()
    assert str(failure.value) == (
        "sources.<name>.connection.package_versions disagrees with the org's installed"
        " packages: acme is not installed; dd_ratings is at version 1.4.0, not 1.5.0"
    )


def test_other_refusals_of_the_package_list_fail(tmp_path: Path) -> None:
    sample_org(tmp_path / "org.sqlite")
    fake = FakeTransport(FakeOrg(tmp_path / "org.sqlite"))

    def refusing(request: httpx.Request) -> httpx.Response:
        if "InstalledSubscriberPackage" in request.url.params.get("q", ""):
            return httpx.Response(403, json=[{"errorCode": "INSUFFICIENT_ACCESS"}])
        return fake.handle_request(request)

    with (
        _org(tmp_path / "org.sqlite", httpx.MockTransport(refusing)) as client,
        pytest.raises(RefusedError, match="HTTP 403: INSUFFICIENT_ACCESS"),
    ):
        SalesforceSource(client, "62.0", ("Account",)).catalog()


# The engine


def test_the_recorder_records_a_failing_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = recorder.Target(FAKE_URL, "fake", "62.0", 0.0)
    hiding = FakeTransport(_hiding(tmp_path / "org.sqlite"))
    recording, result = recorder.record(hiding, target, ("Contact",), catalog_only=True)
    assert isinstance(result, EngineError)
    assert "Contact.Pronouns" in str(result)
    assert recording.interactions
    with pytest.raises(EngineError, match=r"Contact\.Pronouns"):
        recorder.record(hiding, target, ("Contact",))
    _, result = recorder.record(
        hiding, target, ("Contact",), frozenset({"Contact.Pronouns"}), catalog_only=True
    )
    assert isinstance(result, recorder.Exercised)
    assert result.queried == {}

    def sample_hiding(path: Path) -> FakeOrg:
        org = sample_org(path)
        org.add_field("Contact", FakeField("Pronouns", "picklist", hidden=True))
        return org

    monkeypatch.setattr(recorder, "sample_org", sample_hiding)
    assert recorder.main(["--fake", "--objects", "Contact", "--catalog-only"]) == 0
    output = capsys.readouterr()
    assert "recorded the catalog failing" in output.err
    assert "Contact.Pronouns" in output.err
    assert Cassette.model_validate_json(output.out).interactions
    assert recorder.main(["--fake", "--objects", "Contact", "--hidden", "Contact.Pronouns"]) == 0
    assert "over 1 objects" in capsys.readouterr().err


def _hiding(path: Path) -> FakeOrg:
    """A fake org whose user cannot see two fields, with an internal one too."""
    org = FakeOrg(path)
    org.add_object(
        "Account",
        (
            FakeField("Name", nillable=False),
            FakeField("Total__c", "currency", hidden=True),
            FakeField("CompareName", internal=True),
        ),
    )
    org.add_object(
        "Contact",
        (FakeField("LastName", nillable=False), FakeField("Pronouns", "picklist", hidden=True)),
    )
    org.add_object("Lead", (FakeField("Company"),))
    return org


def test_hidden_fields_fail_the_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _hiding(tmp_path / "org.sqlite")
    with _org(tmp_path / "org.sqlite") as client:
        with pytest.raises(
            EngineError,
            match=r"hides 2 field\(s\).*: Account\.Total__c, Contact\.Pronouns; grant",
        ):
            SalesforceSource(client, "62.0", ()).catalog()
        with pytest.raises(EngineError, match=r"hides 1 field\(s\).*: Contact\.Pronouns;"):
            SalesforceSource(client, "62.0", (), frozenset({"Account.Total__c"})).catalog()
        accepted = frozenset({"Account.Total__c", "Contact.Pronouns"})
        catalog = SalesforceSource(client, "62.0", (), accepted).catalog()
        # Accepted hidden fields and internal ones are left out of the catalog.
        columns = {f"{t.name.name}.{c.name}" for t in catalog.tables for c in t.columns}
        assert columns == {
            "Account.Id",
            "Account.Name",
            "Contact.Id",
            "Contact.LastName",
            "Lead.Id",
            "Lead.Company",
        }
        # Objects are named in chunks, with the same answer.
        monkeypatch.setattr(source_module, "FIELD_CHUNK", 1)
        assert hidden_fields(client, tuple(client.describe(n) for n in ("Account", "Lead"))) == {
            "Account.Total__c"
        }
        # A hidden field cannot be queried, as in Salesforce.
        with pytest.raises(EngineError, match="HTTP 400"):
            list(client.query("SELECT Pronouns FROM Contact"))
        # Field definitions list every field; permissions skip internal and
        # required ones.
        defined = list(
            client.tooling_query(
                "SELECT EntityDefinition.QualifiedApiName, QualifiedApiName FROM FieldDefinition"
                " WHERE EntityDefinition.QualifiedApiName IN ('Account')"
            )
        )
        assert {str(d["QualifiedApiName"]) for d in defined} == {
            "Id",
            "Name",
            "Total__c",
            "CompareName",
        }
        granted = list(
            client.query(
                "SELECT Field FROM FieldPermissions WHERE Field IN"
                " ('Account.Total__c', 'Account.CompareName', 'Account.Id')"
            )
        )
        assert [g["Field"] for g in granted] == ["Account.Total__c"]


class _Asked(httpx.BaseTransport):
    """Passes requests to a fake, keeping the Tooling API queries it was asked."""

    def __init__(self, org: FakeOrg) -> None:
        self.inner = FakeTransport(org)
        self.tooling: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if "/tooling/query/" in request.url.path:
            self.tooling.append(request.url.params["q"])
        return self.inner.handle_request(request)

    def field_queries(self) -> list[str]:
        """The queries of FieldDefinition, as the objects each names."""
        return [q.split(" IN ")[1] for q in self.tooling if "FROM FieldDefinition" in q]


def _wide(fields: int, *, internal: bool = False) -> tuple[FakeField, ...]:
    return tuple(FakeField(f"F{n}__c", internal=internal) for n in range(fields))


def test_a_catalog_of_over_2000_fields(tmp_path: Path) -> None:
    org = FakeOrg(tmp_path / "org.sqlite")
    for name in ("A__c", "B__c", "C__c", "D__c"):
        org.add_object(name, (*_wide(600), FakeField("Secret__c", hidden=True)), custom=True)
    org.add_object("E__c", (FakeField("Note__c"),), custom=True)
    asked = _Asked(org)
    with _org(tmp_path / "org.sqlite", asked) as client:
        # Salesforce answers with one batch of definitions, or refuses.
        with pytest.raises(RefusedError, match="HTTP 400: EXCEEDED_ID_LIMIT"):
            list(
                client.tooling_query(
                    "SELECT EntityDefinition.QualifiedApiName, QualifiedApiName"
                    " FROM FieldDefinition WHERE EntityDefinition.QualifiedApiName IN"
                    " ('A__c', 'B__c', 'C__c', 'D__c')"
                )
            )
        asked.tooling.clear()
        with pytest.raises(EngineError, match=r"hides 4 field\(s\).*: A__c\.Secret__c, B__c"):
            SalesforceSource(client, "62.0", ()).catalog()
        assert asked.field_queries() == ["('A__c')", "('B__c')", "('C__c')", "('D__c', 'E__c')"]
        hidden = frozenset(f"{name}__c.Secret__c" for name in "ABCD")
        catalog = SalesforceSource(client, "62.0", (), hidden).catalog()
    assert sum(len(t.columns) for t in catalog.tables) == 4 * 601 + 2


def test_a_group_with_more_fields_than_described_is_halved(tmp_path: Path) -> None:
    org = FakeOrg(tmp_path / "org.sqlite")
    for name in ("A__c", "B__c", "C__c"):
        org.add_object(name, _wide(800, internal=True), custom=True)
    asked = _Asked(org)
    with _org(tmp_path / "org.sqlite", asked) as client:
        assert len(SalesforceSource(client, "62.0", ()).catalog().tables) == 3
        assert asked.field_queries() == ["('A__c', 'B__c', 'C__c')", "('A__c')", "('B__c', 'C__c')"]
    # One object alone can't be halved.
    refusal = httpx.Response(400, json=[{"errorCode": "EXCEEDED_ID_LIMIT", "message": ""}])
    with (
        _org(tmp_path / "org.sqlite", _canned(refusal)) as client,
        pytest.raises(RefusedError, match="EXCEEDED_ID_LIMIT"),
    ):
        hidden_fields(client, (ObjectDescription(name="D__c", fields=()),))


def test_connections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = SalesforceEngine()
    assert engine.owner
    monkeypatch.setenv("SF_URL", "https://org.example.com")
    monkeypatch.setenv("SF_TOKEN", "not-a-token")
    real: dict[str, JsonValue] = {
        "instance_url": {"env": "SF_URL"},
        "access_token": {"env": "SF_TOKEN"},
    }
    with engine.connect(real) as session:
        assert isinstance(session, SalesforceSource)
    with pytest.raises(SettingsError, match="access_token"):
        engine.connect({"instance_url": {"env": "SF_URL"}}).__enter__()
    with pytest.raises(SettingsError, match="api_version"):
        engine.connect({"fake": "x", "api_version": "v62"}).__enter__()
    with pytest.raises(EngineError, match="does not exist"):
        engine.connect({"fake": str(tmp_path / "missing.sqlite")}).__enter__()
    with pytest.raises(SettingsError, match="hidden"):
        engine.connect({**real, "hidden": ["Pronouns"]}).__enter__()
    sample_org(tmp_path / "org.sqlite")
    fake: dict[str, JsonValue] = {"fake": str(tmp_path / "org.sqlite"), "hidden": ["Contact.X"]}
    with engine.connect(fake) as session:
        assert isinstance(session, SalesforceSource)
        assert session.hidden == frozenset({"Contact.X"})
    tooling = Tooling(runtime=installed().runtime("docker", {}), image="vendor/x:1")
    with pytest.raises(EngineError, match=r"sources\.<name>\.image does not apply"):
        engine.working(tmp_path, tooling, "62.0")
    with pytest.raises(EngineError, match="no server to start"):
        engine.server(tmp_path, None)
    assert isinstance(installed().engines["salesforce"](), SalesforceEngine)
    assert isinstance(engine_entry(), SalesforceEngine)


# Working copies


def _working(tmp_path: Path) -> tuple[SalesforceWorking, Path]:
    """A working copy of Account and Contact, with a contact whose account is missing."""
    extract = tmp_path / "extract"
    (extract / "records").mkdir(parents=True)
    columns = [
        {"name": "Id", "type": "id", "kind": "other"},
        {"name": "AccountId", "type": "reference", "kind": "other"},
        {"name": "Kind", "type": "string", "kind": "text"},
        {"name": "Score", "type": "currency", "kind": "decimal"},
    ]
    no_namespace: list[str] = []
    objects = {
        "api_version": "62.0",
        "objects": [
            {
                "table": {"namespace": no_namespace, "name": "Account"},
                "columns": columns[:1],
                "records": 1,
            },
            {
                "table": {"namespace": no_namespace, "name": "Contact"},
                "columns": columns,
                "records": 3,
            },
        ],
        "record_types": [
            {"id": "012a", "object": "Account", "developer_name": "Customer"},
            {"id": "012b", "object": "Lead", "developer_name": "Inbound"},
        ],
    }
    (extract / "objects.json").write_text(json.dumps(objects))
    (extract / "records" / "Account.jsonl").write_text('{"Id":"a1"}\n')
    (extract / "records" / "Contact.jsonl").write_text(
        '{"Id":"c1","AccountId":"a1","Kind":"x","Score":"1.50"}\n'
        '{"Id":"c2","AccountId":"a2","Kind":"y","Score":null}\n'
        '{"Id":"c3","AccountId":"a3","Kind":"x","Score":"2"}\n'
    )
    return SalesforceWorking(tmp_path / "scratch"), extract


def _plan() -> Plan:
    """A plan, which loading takes but does not need."""
    columns = (Column(name=ColumnName("Id"), type="id", kind=ColumnKind.OTHER, nullable=False),)
    table = Table(name=ACCOUNT, columns=columns, primary_key=(ColumnName("Id"),))
    catalog = Catalog(engine=EngineName("salesforce"), tables=(table,))
    spec = parse_spec(
        "name: crm\nsources: {app: {engine: salesforce, connection: {fake: x}}}\n"
        "subset: {seeds: {Account: 'Id != null'}}\nstore: [{filesystem: {path: /tmp/store}}]\n"
    )
    options = PlanOptions(strict=StrictOverrides(data=StrictLevel.OFF))
    sources = (SourceCatalog(name=SourceName("app"), catalog=catalog, server_version="62.0"),)
    return plan(spec, sources, None, SalesforceEngine().capabilities(), options)


def _group(*fixups: Fixup) -> PlannedGroup:
    return PlannedGroup(
        name=GroupName("all"),
        tables=(ACCOUNT, CONTACT),
        requires=(),
        omitted_references=(),
        fixups=fixups,
    )


def _edge(when: str | None = None, columns: tuple[str, ...] = ("AccountId",)) -> Edge:
    return Edge(
        name="Contact.AccountId",
        child=CONTACT,
        columns=tuple(map(ColumnName, columns)),
        parent=ACCOUNT,
        parent_columns=(ColumnName("Id"),),
        when=when,
    )


def test_fixups(tmp_path: Path) -> None:
    working, extract = _working(tmp_path)
    assert working.server_version() == "1.0"
    assert working.available() is None
    working.close()
    planned = _plan()
    nulled = _group(Fixup(edge=_edge("Kind = 'y'"), mode=EdgeMode.NULL, parent_present=True))
    counts = working.load(planned, nulled, (extract,), tmp_path / "nulled", ())
    assert {c.table.name: c.rows for c in counts} == {"Account": 1, "Contact": 3}
    # With every parent missing, TRUE stubs each one referred to, and FALSE none.
    for when, accounts in (("TRUE", 3), ("false", 1)):
        chosen = _group(Fixup(edge=_edge(when), mode=EdgeMode.STUB, parent_present=False))
        counts = working.load(planned, chosen, (extract,), tmp_path / when, ())
        assert {c.table.name: c.rows for c in counts} == {"Account": accounts, "Contact": 3}
    stubbed = _group(Fixup(edge=_edge(), mode=EdgeMode.STUB, parent_present=False))
    counts = working.load(planned, stubbed, (extract,), tmp_path / "stubbed", ())
    assert {c.table.name: c.rows for c in counts} == {"Account": 3, "Contact": 3}
    transformation = Transformation(rules=(), mapper=lambda _r, _v: {}, hooks=())
    working.transform(stubbed, tmp_path / "stubbed", tmp_path / "copy", transformation)
    working.package(tmp_path / "copy", ImageFormat.LOGICAL, tmp_path / "image")
    with working.restore(tmp_path / "image", ImageFormat.LOGICAL, tmp_path / "restored") as image:
        assert image.counts([ACCOUNT, CONTACT, TableName.of("Lead")]) == {
            ACCOUNT: 3,
            CONTACT: 3,
            TableName.of("Lead"): 0,
        }
        assert image.orphans(_edge()) == 0
        assert image.orphans(_edge("Kind = 'x'")) == 0
        assert sorted(map(str, image.text_values(ColumnRef(CONTACT, ColumnName("Score"))))) == [
            "1.5",
            "2",
        ]
        assert image.failing_rows("SELECT Id FROM Contact WHERE kind = 'X'") == 2
        with pytest.raises(EngineError, match="an assertion: no object Lead"):
            image.failing_rows("SELECT Id FROM Lead")
        with pytest.raises(EngineError, match="a `when` predicate on Contact"):
            image.orphans(_edge("Missing = 1"))
    lines = (tmp_path / "image" / "records" / "Contact.jsonl").read_text().splitlines()
    assert json.loads(lines[0]) == {"Id": "c1", "AccountId": "a1", "Kind": "x", "Score": "1.5"}
    # The image names the record types of its objects, and only theirs.
    image_objects = Objects.model_validate_json((tmp_path / "image" / "objects.json").read_bytes())
    assert image_objects.record_types == (
        RecordType(id="012a", object="Account", developer_name="Customer"),
    )


def test_shortened_text_keeps_whole_characters(tmp_path: Path) -> None:
    working, extract = _working(tmp_path)
    records = extract / "records" / "Contact.jsonl"
    records.write_text(records.read_text().replace('"x"', '"ab\N{GRINNING FACE}cd"'))
    working.load(_plan(), _group(), (extract,), tmp_path / "loaded", ())
    rule = PlannedRule(
        column=ColumnRef(CONTACT, ColumnName("Kind")),
        kind=ColumnKind.TEXT,
        type="string",
        rule=ShortenRule(shorten=ShortenOptions(characters=3)),
    )
    asked: list[PlannedRule] = []

    def mapper(planned: PlannedRule, _values: Iterable[str]) -> Mapping[str, str]:
        asked.append(planned)
        return {}

    transformation = Transformation(rules=(rule,), mapper=mapper, hooks=())
    working.transform(_group(), tmp_path / "loaded", tmp_path / "copy", transformation)
    working.package(tmp_path / "copy", ImageFormat.LOGICAL, tmp_path / "image")
    lines = (tmp_path / "image" / "records" / "Contact.jsonl").read_text("utf-8").splitlines()
    assert [json.loads(line)["Kind"] for line in lines] == [
        "ab\N{GRINNING FACE}",
        "y",
        "ab\N{GRINNING FACE}",
    ]
    # SQLite cuts the text itself, so no value is asked about.
    assert asked == []


def test_working_copies_refuse_what_they_cannot_do(tmp_path: Path) -> None:
    working, extract = _working(tmp_path)
    planned = _plan()
    hook = Hook(sql="SELECT 1")
    with pytest.raises(EngineError, match="does not run hooks"):
        working.load(planned, _group(), (extract,), tmp_path / "a", (hook,))
    pair = _edge(columns=("AccountId", "Kind"))
    bad = _group(Fixup(edge=pair, mode=EdgeMode.NULL, parent_present=True))
    with pytest.raises(EngineError, match="names one field and the parent's Id"):
        working.load(planned, bad, (extract,), tmp_path / "b", ())
    elsewhere = Edge(
        name="Contact.OwnerId",
        child=CONTACT,
        columns=(ColumnName("AccountId"),),
        parent=TableName.of("User"),
        parent_columns=(ColumnName("Id"),),
    )
    stub = _group(Fixup(edge=elsewhere, mode=EdgeMode.STUB, parent_present=False))
    with pytest.raises(EngineError, match="stub parents need User"):
        working.load(planned, stub, (extract,), tmp_path / "c", ())
    working.load(planned, _group(), (extract,), tmp_path / "d", ())
    expression = PlannedRule(
        column=ColumnRef(CONTACT, ColumnName("Kind")),
        kind=ColumnKind.TEXT,
        type="string",
        rule=ExpressionRule(expression="'x'"),
    )
    nulling = expression.model_copy(update={"rule": NullRule(null=NullOptions())})
    cases: list[tuple[tuple[PlannedRule, ...], tuple[TransformHook, ...], str]] = [
        ((), (TransformHook(sql="SELECT 1"),), "does not run hooks"),
        ((nulling, expression), (), "no expression rules"),
    ]
    for rules, hooks, problem in cases:
        with pytest.raises(EngineError, match=problem):
            working.transform(
                _group(),
                tmp_path / "d",
                tmp_path / "e",
                Transformation(rules=rules, mapper=lambda _r, _v: {}, hooks=hooks),
            )
    for action in (
        lambda: working.package(tmp_path / "d", ImageFormat.PHYSICAL, tmp_path / "f"),
        lambda: working.restore(tmp_path / "d", ImageFormat.PHYSICAL, tmp_path / "g").__enter__(),
    ):
        with pytest.raises(EngineError, match="only logical images"):
            action()


def test_the_extract(tmp_path: Path, org: RestOrg, monkeypatch: pytest.MonkeyPatch) -> None:
    source = SalesforceSource(org, "62.0", ("Account", "Contact"))
    spec = parse_spec(
        "name: crm\nsources: {app: {engine: salesforce, connection: {fake: x}}}\n"
        "subset: {seeds: {Account: \"Industry = 'Retail'\"}, unselected: none}\n"
        "store: [{filesystem: {path: /tmp/store}}]\n"
    )
    capabilities = SalesforceEngine().capabilities()
    sources = (
        SourceCatalog(name=SourceName("app"), catalog=source.catalog(), server_version="62.0"),
    )
    planned = plan(
        spec, sources, None, capabilities, PlanOptions(strict=StrictOverrides(data=StrictLevel.OFF))
    )
    ids = frozenset((f"001{n:012d}AAA",) for n in range(1, 31))
    retail = Predicate("Industry = 'Retail'")
    overlapping = AnyOf((ValuesIn((ColumnName("Id"),), ids), retail))
    selections: dict[TableName, Condition] = {ACCOUNT: overlapping, CONTACT: NoRows()}
    monkeypatch.setattr(source_module, "BULK_LIMIT", 400)
    tooling = Tooling(runtime=installed().runtime("docker", {}))
    with source.snapshot(AS_OF) as snapshot:
        result = snapshot.extract(planned, selections, tmp_path / "extract", tooling)
    assert {c.table.name: c.rows for c in result.counts} == {"Account": 30, "Contact": 0}
    assert result.server_version == "62.0"
    # Record types are named, for a loader to map: the extracted objects' only.
    extracted = Objects.model_validate_json((tmp_path / "extract" / "objects.json").read_bytes())
    # A managed package's record type is told apart from the org's of the same name.
    assert [(r.object, r.namespace, r.developer_name) for r in extracted.record_types] == [
        ("Account", None, "Customer"),
        ("Account", None, "Partner"),
        ("Account", "dd_ratings", "Partner"),
    ]
    named = {r.id for r in extracted.record_types}
    accounts = (tmp_path / "extract" / "records" / "Account.jsonl").read_text().splitlines()
    assert {json.loads(line)["RecordTypeId"] for line in accounts} < named
    FakeOrg(tmp_path / "org.sqlite").add_field("Contact", FakeField("Nickname"))
    with (
        source.snapshot(AS_OF) as snapshot,
        pytest.raises(EngineError, match="Contact's fields changed"),
    ):
        snapshot.extract(planned, selections, tmp_path / "again", tooling)


# Profiling for a survey


def _spec(
    tmp_path: Path,
    seeds: str = "",
    *,
    objects: str = "Account, Contact, Opportunity, Task",
    rest: str = "",
) -> Path:
    path = tmp_path / "crm.yml"
    path.write_text(
        "name: crm\n"
        "sources:\n"
        "  app:\n"
        "    engine: salesforce\n"
        "    connection:\n"
        f"      fake: {tmp_path / 'org.sqlite'}\n"
        f"      objects: [{objects}]\n"
        + (f"subset:\n  seeds:\n{seeds}" if seeds else "")
        + rest
        + "store:\n"
        "  - filesystem:\n"
        f"      path: {tmp_path / 'store'}\n",
        encoding="utf-8",
    )
    return path


def _handled(command: str, spec: Path, **fields: object) -> api.Response:
    request = {"command": command, "spec": str(spec), **fields}
    return api.handle_json(json.dumps(request), installed())


def _built(spec: Path, work: Path) -> dict[str, int]:
    """Lock and build ``spec``, and count the records in its image, by object."""
    locked = _handled("lock", spec)
    assert isinstance(locked, api.LockResponse), locked
    built = _handled("run", spec, stages=[s.value for s in Stage], work=str(work))
    assert isinstance(built, api.RunResponse), built
    assert not built.result.failed()
    (objects,) = work.glob("*/*/transform/*/db/objects.json")
    listed = Objects.model_validate_json(objects.read_bytes())
    return {o.table.name: o.records for o in listed.objects}


@pytest.mark.parametrize(
    ("seeds", "problem"),
    [
        (
            '    Account: "Industry ="\n    "*": "TRUE"\n',
            r"Account: Salesforce refuses its seed in subset\.seeds \(MALFORMED_QUERY\)",
        ),
        (
            '    Opportunity: "Nothing__c = 1"\n    "*": "TRUE"\n',
            r"Opportunity: Salesforce refuses its seed in subset\.seeds \(INVALID_FIELD\)",
        ),
    ],
)
def test_a_malformed_seed_is_named(tmp_path: Path, seeds: str, problem: str) -> None:
    sample_org(tmp_path / "org.sqlite")
    spec = parse_spec(_spec(tmp_path, seeds).read_text(encoding="utf-8"))
    options = RunOptions(stages=tuple(Stage), work=tmp_path / "work")
    with SalesforceEngine().connect(spec.sources[SourceName("app")].connection) as session:
        lock = CatalogLock.of(session.catalog())
    with pytest.raises(EngineError, match=problem) as error:
        Run(spec, lock, installed(), options).execute()
    assert "Nothing__c" not in str(error.value)


def test_the_settings_a_refused_query_is_about_are_named(org: RestOrg) -> None:
    columns = (ColumnName("Id"),)
    edge = Edge(
        name="virtual: Task.WhoId -> Contact",
        child=TableName.of("Task"),
        columns=(ColumnName("WhoId"),),
        parent=CONTACT,
        parent_columns=columns,
        when="WhoId LIKE",
        virtual=True,
    )
    good, bad = Predicate("Subject != null", "its seed"), Predicate("Subject", "its other seed")
    with SalesforceSource(org, "62.0", ()).snapshot(AS_OF) as snapshot:
        with pytest.raises(
            EngineError,
            match=r"Task: Salesforce refuses the `when` of the reference virtual: Task\.WhoId ->"
            r" Contact \(MALFORMED_QUERY\); it must be",
        ):
            snapshot.project(edge.child, AllOf((good, *when_of(edge))), columns)
        with pytest.raises(EngineError, match=r"a condition \(M.*\) and its other seed \(M"):
            snapshot.project(edge.child, AnyOf((Predicate("~"), good, bad)), columns)
        with pytest.raises(EngineError, match=r"Task: Salesforce refuses its other seed \(M"):
            snapshot.project(
                edge.child, AnyOf((bad, ValuesIn(columns, frozenset({("a",)})))), columns
            )
        # Nothing the spec says is wrong: the query's own error stands.
        with pytest.raises(RefusedError, match="querying failed with HTTP 400: INVALID_FIELD"):
            snapshot.project(edge.child, good, (ColumnName("Missing"),))
        assert snapshot.project(edge.child, Predicate("FALSE"), columns) == set()
        assert len(set(snapshot.project(edge.child, Predicate("true"), columns))) == 20


@pytest.mark.parametrize(
    ("status", "code"), [(401, "INVALID_SESSION_ID"), (403, "REQUEST_LIMIT_EXCEEDED")]
)
def test_a_refusal_about_the_request_blames_no_setting(
    org: RestOrg, monkeypatch: pytest.MonkeyPatch, status: int, code: str
) -> None:
    def refused(_soql: str) -> NoReturn:
        action = "querying"
        raise RefusedError(action, status, (code,))

    monkeypatch.setattr(org, "query", refused)
    seed = Predicate("Subject", "its seed")
    with (
        SalesforceSource(org, "62.0", ()).snapshot(AS_OF) as snapshot,
        pytest.raises(RefusedError, match=f"querying failed with HTTP {status}: {code}"),
    ):
        snapshot.project(TableName.of("Task"), seed, (ColumnName("Id"),))


def test_a_surveys_own_spec_builds(tmp_path: Path) -> None:
    sample_org(tmp_path / "org.sqlite")
    start = _spec(tmp_path)
    specs = tmp_path / "specs"
    state = tmp_path / "state"
    surveyed = _handled(
        "survey",
        start,
        state=str(state),
        specs=str(specs),
        pipeline="crm",
    )
    assert isinstance(surveyed, api.SurveyResponse), surveyed
    rendered = specs / "crm-all.yml"
    assert "TRUE" in rendered.read_text(encoding="utf-8")
    assert _built(rendered, tmp_path / "all") == {
        "Account": 30,
        "Contact": 60,
        "Opportunity": 40,
        "Task": 20,
    }
    # A size the survey proposes extends it, and seeds some objects with FALSE.
    small = specs / "crm-small.yml"
    small.write_text(
        "name: crm-small\n"
        "extends: crm-all.yml\n"
        "subset:\n"
        "  seeds:\n"
        '    Account: "CreatedDate <= 2024-01-03T00:00:00Z"\n'
        '    Contact: "FALSE"\n'
        '    Opportunity: "FALSE"\n'
        '    Task: "FALSE"\n'
        "  follow:\n"
        "    down:\n"
        "      - Account -> Contact\n",
        encoding="utf-8",
    )
    counted = _built(small, tmp_path / "small")
    assert (counted["Opportunity"], counted["Task"]) == (0, 0)
    assert counted["Account"] == 3
    assert 0 < counted["Contact"] < 60


def test_the_catalog_spells_text_fields_with_their_length(tmp_path: Path) -> None:
    org = FakeOrg(tmp_path / "org.sqlite")
    fields = (
        FakeField("Code__c", length=8),
        FakeField("Phone", "phone"),
        FakeField("Born", "date"),
        FakeField("AccountId", "reference", reference_to=("Account",)),
    )
    org.add_object("Contact", fields)
    with _org(tmp_path / "org.sqlite") as client:
        (table,) = SalesforceSource(client, "62.0", ()).catalog().tables
    columns = {str(c.name): c for c in table.columns}
    assert {name: c.type for name, c in columns.items()} == {
        "Id": "id",
        "Code__c": "string(8)",
        "Phone": "phone(40)",
        "Born": "date",
        "AccountId": "reference",
    }
    limit = SalesforceEngine().capabilities().limit
    assert limit(columns["Code__c"]) == Limit(size=8, unit=LimitUnit.UTF16_UNITS)
    assert limit(columns["Phone"]) == Limit(size=40, unit=LimitUnit.UTF16_UNITS)
    assert limit(columns["Born"]) is None
    assert limit(columns["AccountId"]) is None
    # As in an org, an emoji takes two of a field's units.
    org.insert("Contact", {"Code__c": "\U0001f600" * 4})
    with pytest.raises(ValueError, match=r"STRING_TOO_LONG: Contact\.Code__c"):
        org.insert("Contact", {"Code__c": "\U0001f600" * 4 + "a"})


_SHORT = (
    FakeField("Born_Text__c", length=8),
    FakeField("Nickname__c", length=5),
    FakeField("Email__c", "email", length=20),
)


def test_fakes_fit_the_fields_they_go_in(tmp_path: Path) -> None:
    org = FakeOrg(tmp_path / "org.sqlite")
    org.add_object("Contact", _SHORT)
    kinds = ("SobjectType", "NamespacePrefix", "DeveloperName")
    org.add_object("RecordType", map(FakeField, kinds), createable=False)
    for n in range(20):
        record = {
            "Born_Text__c": f"{n + 1:02d}08{1950 + n}",
            "Nickname__c": f"Ada{n}",
            "Email__c": f"a{n}@example.com",
        }
        org.insert("Contact", record)
    rules = (
        "anonymize:\n"
        "  Contact:\n"
        "    Born_Text__c:\n"
        "      faker: date_of_birth\n"
        "    Nickname__c:\n"
        "      faker: first_name\n"
        "    Email__c:\n"
        "      faker: email\n"
    )
    spec = _spec(tmp_path, '    Contact: "TRUE"\n', objects="Contact", rest=rules)
    _built(spec, tmp_path / "work")
    (path,) = (tmp_path / "work").glob("*/*/package/*/logical.tar.gz")
    with tarfile.open(path) as archive:
        (name,) = (n for n in archive.getnames() if n.endswith("Contact.jsonl"))
        opened = archive.extractfile(name)
        assert opened is not None
        records = [json.loads(line) for line in opened.read().splitlines()]
    assert len(records) == 20
    # Another org takes every record.
    target = FakeOrg(tmp_path / "target.sqlite")
    target.add_object("Contact", _SHORT)
    for record in records:
        target.insert("Contact", record)
        assert dt.datetime.strptime(record["Born_Text__c"], "%d%m%Y").replace(tzinfo=dt.UTC)
        assert record["Email__c"].partition("@")[2].startswith("example.")
    # A value that isn't a date gives its fake no layout, and the run says where.
    org.insert("Contact", {"Born_Text__c": "unknown"})
    failed = _handled("run", spec, stages=[s.value for s in Stage], work=str(tmp_path / "failed"))
    assert isinstance(failed, api.ErrorResponse)
    assert "Contact.Born_Text__c: a fake date is 10 UTF-16 code units long" in failed.message


def test_the_profile(org: RestOrg, monkeypatch: pytest.MonkeyPatch) -> None:
    source = SalesforceSource(org, "62.0", ("Account", "Contact", "Case", "Opportunity"))
    created = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)
    opportunity = TableName.of("Opportunity")
    case = TableName.of("Case")
    with source.profile(30) as profile:
        stats = {s.table.name: s for s in profile.stats()}
        assert {name: s.rows for name, s in stats.items()} == {
            "Account": 30,
            "Case": 25,
            "Contact": 60,
            "Opportunity": 40,
        }
        assert stats["Contact"].indexed == (ColumnName("CreatedDate"),)
        assert stats["Opportunity"].indexed == ()
        columns = (ColumnName("FirstName"), ColumnName("Id"), ColumnName("HasOptedOutOfEmail"))
        newest = profile.sample(CONTACT, columns, 3, 60)
        assert newest.method is SampleMethod.NEWEST
        assert [row[1] for row in newest.rows] == [f"003{n:012d}AAA" for n in (60, 59, 58)]
        assert newest.rows[0][2] in {"true", "false"}
        whole = profile.sample(ACCOUNT, (ColumnName("Name"),), 50, 30)
        assert (whole.method, len(whole.rows)) == (SampleMethod.WHOLE, 30)
        first = profile.sample(opportunity, (ColumnName("Amount"),), 5, None)
        assert (first.method, first.rows[0]) == (SampleMethod.FIRST, ("1500.25",))
        # Only odd-numbered contacts have a partner: the newest four of them.
        assert profile.present(CONTACT, ColumnName("Partner__c"), 4, 60) == [
            "Frances Thompson",
            "Barbara Thompson",
            "Alan Allen",
            "Ada Allen",
        ]
        # Long text can't be filtered on, so empty values are dropped after reading.
        assert len(profile.present(case, ColumnName("Description"), 3, 25)) == 3
        assert profile.counts_since(
            CONTACT, ColumnName("CreatedDate"), (created + dt.timedelta(hours=30), created)
        ) == (30, 60)
        assert profile.newest(CONTACT, ColumnName("CreatedDate")) == created + dt.timedelta(
            hours=59
        )
        with pytest.raises(EngineError, match=r"Case\.Subject does not hold times"):
            profile.newest(case, ColumnName("Subject"))
        assert profile.matched(case, ColumnName("AccountId"), ACCOUNT, ColumnName("Id"), 5) == (
            5,
            5,
        )
        assert profile.matched(CONTACT, ColumnName("Partner__c"), ACCOUNT, ColumnName("Id"), 5) == (
            5,
            0,
        )
        account, name = ColumnName("AccountId"), ColumnName("Partner__c")
        ada = Typed(account, name, "Ada Allen")
        assert profile.equals(ada) == "Partner__c = 'Ada Allen'"
        assert profile.equals(Typed(account, name, "O'Neil\\")) == r"Partner__c = 'O\'Neil\\'"
        assert profile.matched(CONTACT, ada, ACCOUNT, ColumnName("Id"), 5) == (1, 1)
        nobody = Typed(account, name, "Nobody")
        assert profile.matched(CONTACT, nobody, ACCOUNT, ColumnName("Id"), 5) == (0, 0)
        assert profile.since(ColumnName("CreatedDate"), 30) == "CreatedDate >= :as_of - 30 days"
        # Contacts reference accounts by number % 30, and every tenth has none.
        assert profile.parents_since(
            CONTACT,
            ColumnName("CreatedDate"),
            ColumnName("AccountId"),
            (created, created + dt.timedelta(hours=45)),
        ) == (27, 14)
        assert isinstance(profile, Described)
        notes = profile.notes(CONTACT)
        partner = notes[ColumnName("Partner__c")]
        assert (partner.label, partner.description) == (
            "Spouse Name",
            "Who to invite with the contact to events.",
        )
        # Derived fields are not in the catalog, so they have no notes either.
        assert ColumnName("Name") not in notes
        industry = profile.notes(ACCOUNT)[ColumnName("Industry")]
        assert (industry.values, industry.listed) == (("Technology", "Retail", "Energy"), True)
        assert not partner.listed
        # A sample with more fields than fit in one query is read in parts.
        everything = tuple(c.name for c in source.catalog().tables[2].columns)
        assert source.catalog().tables[2].name == CONTACT
        whole_contacts = profile.sample(CONTACT, everything, 60, 60)
        monkeypatch.setattr(profile_module, "REST_LIMIT", 120)
        assert profile.sample(CONTACT, everything, 60, 60) == whole_contacts


def test_a_wide_sample_reads_the_same_records_in_every_part(
    org: RestOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = SalesforceSource(org, "62.0", ("Account", "Contact")).catalog()
    contacts = catalog.table(CONTACT)
    assert contacts is not None
    everything = tuple(c.name for c in contacts.columns)
    queries: list[str] = []
    reading = org.query
    newest = next(iter(reading("SELECT Id FROM Contact ORDER BY CreatedDate DESC LIMIT 1")))
    gone = str(newest["Id"])
    at_once = SalesforceProfile(org, catalog).sample(CONTACT, everything, 10, None)

    def vanishing(soql: str) -> Iterator[Record]:
        """The newest contact is deleted once the first part has been read."""
        queries.append(soql)
        return (r for r in reading(soql) if len(queries) == 1 or r["Id"] != gone)

    monkeypatch.setattr(org, "query", vanishing)
    monkeypatch.setattr(profile_module, "REST_LIMIT", 400)
    sample = SalesforceProfile(org, catalog).sample(CONTACT, everything, 10, None)
    # The first part chose the newest ten; the others read those ten by Id.
    assert len(queries) > 1
    assert all(" WHERE Id IN (" in q and "LIMIT" not in q for q in queries[1:])
    at = everything.index(ColumnName("Id"))
    assert sample.rows == [row for row in at_once.rows if row[at] != gone]
    assert len(sample.rows) == 9


class _Trickle(httpx.SyncByteStream):
    """An answer sent a few bytes at a time, each read well within any read timeout."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __iter__(self) -> Iterator[bytes]:
        for start in range(0, len(self.body), 4):
            yield self.body[start : start + 4]


def test_a_limited_query_has_one_deadline_for_all_its_reads_and_pages() -> None:
    clock = [0.0]

    def ticking() -> float:
        """Each look at the clock finds a second gone."""
        clock[0] += 1
        return clock[0]

    def page(request: httpx.Request) -> httpx.Response:
        last = "page=2" in str(request.url)
        body = json.dumps(
            {
                "totalSize": 2,
                "done": last,
                "nextRecordsUrl": None if last else "/services/data/v62.0/query/next?page=2",
                "records": [{"attributes": {}, "Id": "001A"}],
            }
        ).encode()
        return httpx.Response(200, stream=_Trickle(body), headers={"Content-Type": "text/json"})

    with _org(Path("unused"), httpx.MockTransport(page)) as slow:
        client = RestOrg(slow.client, poll_seconds=0.0, clock=ticking)
        # Unlimited, it reads both pages.
        assert len(list(client.query("SELECT Id FROM Account"))) == 2
        # Each of the body's reads is quick, but together they take too long.
        with pytest.raises(ProfileTimeoutError, match="querying ran past the time limit"):
            list(client.limited(10).query("SELECT Id FROM Account"))
        # Time for the first page, not for both: the query's pages share its deadline.
        clock[0] = 0.0
        assert next(client.limited(10_000).query("SELECT Id FROM Account")) == {"Id": "001A"}
        one_page = int(clock[0])
        clock[0] = 0.0
        first = client.limited(one_page + 2).query("SELECT Id FROM Account")
        assert next(first) == {"Id": "001A"}
        with pytest.raises(ProfileTimeoutError):
            list(first)


def test_profiling_is_time_limited() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        message = "slow"
        raise httpx.ReadTimeout(message, request=request)

    with _org(Path("unused"), httpx.MockTransport(slow)) as client:
        with pytest.raises(ProfileTimeoutError, match="querying ran past the time limit"):
            list(client.limited(5).query("SELECT Id FROM Account"))
        with pytest.raises(EngineError, match="querying failed: ReadTimeout") as failure:
            list(client.query("SELECT Id FROM Account"))
        assert not isinstance(failure.value, ProfileTimeoutError)


def test_a_get_that_times_out_is_sent_again() -> None:
    sent: list[str] = []
    stalls = [2]

    def stalling(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        if stalls[0] > 0:
            stalls[0] -= 1
            message = "stalled"
            raise httpx.ReadTimeout(message, request=request)
        return httpx.Response(200, json={"totalSize": 0, "done": True, "records": []})

    with _org(Path("unused"), httpx.MockTransport(stalling)) as client:
        # Twice more, unlimited or within the deadline.
        assert list(client.query("SELECT Id FROM Account")) == []
        assert sent == ["GET"] * 3
        stalls[0], sent[:] = 2, []
        assert list(client.limited(60).query("SELECT Id FROM Account")) == []
        assert sent == ["GET"] * 3
        # Not a third time.
        stalls[0], sent[:] = 3, []
        with pytest.raises(EngineError, match="querying failed: ReadTimeout"):
            list(client.query("SELECT Id FROM Account"))
        assert sent == ["GET"] * 3

    times = [0.0, 1.0]

    def jumping() -> float:
        """The deadline is set at 0, the request sent at 1, and its timeout seen at 100."""
        return times.pop(0) if times else 100.0

    with _org(Path("unused"), httpx.MockTransport(stalling)) as plain:
        # Nor once the deadline has passed.
        client = RestOrg(plain.client, poll_seconds=0.0, clock=jumping)
        stalls[0], sent[:] = 3, []
        with pytest.raises(ProfileTimeoutError, match="querying ran past the time limit"):
            list(client.limited(5).query("SELECT Id FROM Account"))
        assert sent == ["GET"]


def test_a_post_that_times_out_is_not_sent_again() -> None:
    sent: list[str] = []

    def stalling(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        message = "stalled"
        raise httpx.ReadTimeout(message, request=request)

    with (
        _org(Path("unused"), httpx.MockTransport(stalling)) as client,
        pytest.raises(EngineError, match="failed: ReadTimeout"),
    ):
        list(client.export("SELECT Id FROM Account"))
    assert sent == ["POST"]


def test_a_survey_profiles_an_org(tmp_path: Path) -> None:
    sample_org(tmp_path / "org.sqlite")
    spec = parse_spec(
        "name: crm\n"
        "sources:\n"
        "  app:\n"
        "    engine: salesforce\n"
        "    connection:\n"
        f"      fake: {tmp_path / 'org.sqlite'}\n"
        "      objects: [Account, Contact, Opportunity]\n"
        "store:\n"
        "  - filesystem:\n"
        f"      path: {tmp_path / 'store'}\n"
    )
    found = profile(spec, installed(), ProfilingOptions(work=tmp_path / "work"))
    tables = {t.table: t for t in found.bundle.tables}
    contacts = tables["Contact"]
    assert (contacts.rows, contacts.sampled, contacts.sampling) == (60, 60, SampleMethod.WHOLE)
    assert contacts.time is not None
    assert contacts.time.column == "CreatedDate"
    columns = {c.column: c for c in contacts.columns}
    # Partner__c says nothing by its name; its label says it holds a name.
    assert columns[ColumnName("Partner__c")].hints == (Hint.NAME,)
    # A stage, chosen from a picklist, holds no name, whatever its field is called.
    assert "StageName" not in {c.column for c in tables["Opportunity"].columns}
    assert not found.bundle.skipped


class _Answering(RestOrg):
    """An org whose queries by key also answer with a record they didn't ask for."""

    def __init__(self, org: RestOrg, extra: Record) -> None:
        super().__init__(org.client, poll_seconds=0.0)
        self.extra = extra

    def query(self, soql: str) -> Iterator[Record]:
        yield from super().query(soql)
        if " IN (" in soql:
            yield self.extra


def test_only_a_restricted_picklist_is_listed(tmp_path: Path) -> None:
    # An unrestricted picklist takes any text through the API, so it can hold people's
    # names, and the survey must still read hints from its name and label.
    fake = sample_org(tmp_path / "org.sqlite")
    fake.add_field(
        "Contact",
        FakeField(
            "Referring_Physician__c",
            "picklist",
            picklist=("Dr. Example",),
            restricted=False,
            label="Referring Physician Name",
        ),
    )
    with _org(tmp_path / "org.sqlite") as client:
        catalog = SalesforceSource(client, "62.0", ("Account", "Contact")).catalog()
        profile = SalesforceProfile(client, catalog)
        physician = profile.notes(CONTACT)[ColumnName("Referring_Physician__c")]
        industry = profile.notes(ACCOUNT)[ColumnName("Industry")]
    assert (physician.label, physician.listed) == ("Referring Physician Name", False)
    assert industry.listed
    unrestricted = FieldDescription.model_validate(
        {"name": "Kind", "type": "multipicklist", "restrictedPicklist": False}
    )
    assert profile_module.notes(unrestricted) is None


def test_profiling_reads_odd_values_and_answers(tmp_path: Path) -> None:
    assert profile_module.text({"a": 1}) == '{"a": 1}'
    assert profile_module.text(["é"]) == '["é"]'
    plain = FieldDescription.model_validate({"name": "Code", "type": "string"})
    assert profile_module.notes(plain) is None
    fake = sample_org(tmp_path / "org.sqlite")
    with pytest.raises(SoqlError, match=r"not a COUNT_DISTINCT\(\) query"):
        fake.count_distinct("SELECT Id FROM Contact")
    fake.add_field("Contact", FakeField("Nickname"))
    nickname = ColumnName("Nickname")
    with _org(tmp_path / "org.sqlite") as client:
        catalog = SalesforceSource(client, "62.0", ("Account", "Contact")).catalog()
        profile = SalesforceProfile(client, catalog)
        # A column no record fills has no newest value, and nothing to match.
        assert profile.newest(CONTACT, nickname) is None
        assert profile.matched(CONTACT, nickname, ACCOUNT, ColumnName("Id"), 5) == (0, 0)
        # Fewer distinct values than asked for: 54 contacts refer to 27 accounts.
        account_id = ColumnName("AccountId")
        assert profile.matched(CONTACT, account_id, ACCOUNT, ColumnName("Id"), 100) == (27, 27)
        # A parent record without the key holds none of the values.
        answering = SalesforceProfile(_Answering(client, {"Name": "No key"}), catalog)
        assert answering.matched(CONTACT, account_id, ACCOUNT, ColumnName("Id"), 5) == (5, 5)


def test_a_wide_sample_reads_by_id_only_the_records_it_chose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = sample_org(tmp_path / "org.sqlite")
    fake.add_object("Empty__c", (FakeField(f"Field{n:02d}__c") for n in range(20)), custom=True)
    empty = TableName.of("Empty__c")
    monkeypatch.setattr(profile_module, "REST_LIMIT", 400)
    with _org(tmp_path / "org.sqlite") as client:
        catalog = SalesforceSource(client, "62.0", ("Contact", "Empty__c")).catalog()
        wide = catalog.table(empty)
        contacts = catalog.table(CONTACT)
        assert wide is not None
        assert contacts is not None
        # An object without records has none for the later parts to read.
        columns = tuple(c.name for c in wide.columns)
        assert SalesforceProfile(client, catalog).sample(empty, columns, 5, 0).rows == []
        # A record the first part didn't choose is left out, even if Salesforce sends it.
        everything = tuple(c.name for c in contacts.columns)
        chosen = SalesforceProfile(client, catalog).sample(CONTACT, everything, 5, None)
        answering = SalesforceProfile(_Answering(client, {"Id": "003000000000999AAA"}), catalog)
        assert answering.sample(CONTACT, everything, 5, None) == chosen


def test_a_request_past_its_deadline_is_not_sent() -> None:
    times = [0.0]
    sent: list[httpx.Request] = []

    def jumping() -> float:
        """The deadline is set at 0; by the time the request would be sent it is 100."""
        return times.pop(0) if times else 100.0

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"totalSize": 0, "done": True, "records": []})

    with _org(Path("unused"), httpx.MockTransport(answer)) as plain:
        client = RestOrg(plain.client, poll_seconds=0.0, clock=jumping)
        with pytest.raises(ProfileTimeoutError, match="querying ran past the time limit"):
            list(client.limited(5).query("SELECT Id FROM Account"))
    assert sent == []


# The seed data for a development org


def test_the_seed_data_looks_real_and_is_complete() -> None:
    folder = Path(__file__).parent / "org"
    saved: set[str] = set()
    # Orgs' duplicate rules refuse records that look alike.
    seen: set[tuple[str, str]] = set()
    standard = json.loads((folder / "plan.json").read_text("utf-8"))
    # The plan for an org with the Subscription__c custom object adds a step.
    custom = json.loads((folder / "plan-subscriptions.json").read_text("utf-8"))
    assert custom[: len(standard)] == standard
    for step in custom:
        for name in step["files"]:
            records = json.loads((folder / name).read_text("utf-8"))["records"]
            assert len(records) <= 200, "sf data import tree loads at most 200 records a file"
            for record in records:
                assert record["attributes"]["type"] == step["sobject"]
                references = {v[1:] for v in record.values() if isinstance(v, str) and v[:1] == "@"}
                # A reference names a record an earlier step saved.
                assert references <= saved, record
                # The org stands in for a source: its contact details must look
                # like personal data, as Salesforce's own sample records do.
                for field in ("Email", "Phone"):
                    if field in record:
                        assert Detectors(packs((Locale.US,))).detect(record[field]), record[field]
                values = dict(record)
                if "FirstName" in record:
                    values["Name"] = f"{record['FirstName']} {record['LastName']}"
                for field in ("Name", "Phone", "Website", "Email"):
                    if field in values:
                        assert (field, values[field]) not in seen, values[field]
                        seen.add((field, values[field]))
            if step["saveRefs"]:
                saved |= {record["attributes"]["referenceId"] for record in records}
