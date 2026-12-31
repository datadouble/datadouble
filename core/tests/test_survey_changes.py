# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Changing, confirming and undoing decisions; sizes and table patterns; restart help."""

import datetime as dt
import json
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue, TypeAdapter
from starlette.requests import Request
from test_survey_adopt import CUSTOMERS, FIXTURES, NAMES, options
from test_survey_inquiries import Source
from test_survey_mcp import Tool, drive, listed_at, tool_object
from test_survey_serve import served
from test_survey_session import ANA, BEN, FAKE_EMAIL, MAPPER, NEW, NULLED, Rows

from datadouble.classify import Judged
from datadouble.names import ColumnName
from datadouble.spec import parse_spec
from datadouble.survey import session as sessions
from datadouble.survey.access import Grant
from datadouble.survey.keys import CodeKey, ColumnKey, PathKey, TableKey
from datadouble.survey.log import replay
from datadouble.survey.model import (
    Actor,
    Channel,
    CodeAdded,
    CodeUse,
    CodeUseFact,
    DecisionAccepted,
    DecisionConfirmed,
    DecisionProposed,
    DecisionRejected,
    DecisionReopened,
    DecisionStatus,
    DecisionSuperseded,
    DecisionSupported,
    DecisionUnconfirmed,
    Disposition,
    DispositionChoice,
    EventEvidence,
    FactContradicted,
    FactObserved,
    HandlingChoice,
    KeyContext,
    Method,
    QuestionAsked,
    RelationsChoice,
    Role,
    ShapeFact,
    VerdictFact,
    VolumeFact,
)
from datadouble.survey.pull import Session
from datadouble.survey.serve import AsOwner, application, state_document
from datadouble.survey.session import ACTOR, Ask, Caller, Choose, Propose, Refine
from datadouble.survey.source import connection_variables
from datadouble.survey.state import DecisionRecord, RefusedError, Review

EMAIL = "crm.contacts.email"
NAME = "crm.contacts.name"
LEADS = "crm.leads"
FAKE: dict[str, JsonValue] = {"channel": "handling", "method": "fake", "rule": {"faker": "email"}}
NULL: dict[str, JsonValue] = {"channel": "handling", "method": "null", "rule": {"null": {}}}
KEEP: dict[str, JsonValue] = {"channel": "disposition", "disposition": "keep"}
EXCLUDE: dict[str, JsonValue] = {"channel": "disposition", "disposition": "exclude"}


@dataclass(frozen=True, eq=False)
class R:
    """A value read from a JSON response, indexed and compared as the value it holds."""

    value: object

    def __getitem__(self, key: str | int) -> "R":
        if isinstance(key, int):
            return R(_LIST.validate_python(self.value)[key])
        return R(_OBJECT.validate_python(self.value)[key])

    def __eq__(self, other: object) -> bool:
        return self.value == (other.value if isinstance(other, R) else other)

    def __hash__(self) -> int:
        return hash(repr(self.value))

    def __format__(self, spec: str) -> str:
        return format(self.value, spec)

    def __iter__(self) -> Iterator["R"]:
        return iter([R(each) for each in _LIST.validate_python(self.value)])

    def __contains__(self, part: str) -> bool:
        return part in self.s

    @property
    def n(self) -> int:
        assert isinstance(self.value, int)
        return self.value

    @property
    def s(self) -> str:
        assert isinstance(self.value, str)
        return self.value


_OBJECT = TypeAdapter(dict[str, object])
_LIST = TypeAdapter(list[object])


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    yield started
    started.stop()


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, AsOwner(refine))) as found:
        yield found


def as_ben(request: Request) -> Grant:
    del request
    return Grant(BEN, Role.OWNER)


@pytest.fixture
def ben(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, as_ben)) as found:
        yield found


def version(client: httpx.Client, key: str) -> int:
    response = client.get(f"/subjects/{key}")
    return int(response.json()["version"]) if response.status_code == 200 else 0


def call(client: httpx.Client, path: str, key: str, status: int = 200, **body: object) -> R:
    response = client.post(path, json={"if_version": version(client, key), **body})
    assert response.status_code == status, response.text
    return R(response.json())


def choose(
    client: httpx.Client, key: str, choice: dict[str, JsonValue], status: int = 200, **body: object
) -> R:
    return call(client, "/changes", key, status, subject=key, choice=choice, **body)


def changes(client: httpx.Client, query: str = "") -> list[R]:
    response = client.get(f"/changes{query}")
    assert response.status_code == 200, response.text
    return list(R(response.json())["changes"])


def undo(client: httpx.Client, change: int, key: str, status: int = 200) -> R:
    return call(client, f"/changes/{change}/undo", key, status)


def propose(
    client: httpx.Client, key: str, choice: dict[str, JsonValue], rests_on: list[int] | None = None
) -> int:
    proposed = call(
        client,
        "/decisions",
        key,
        subject=key,
        choice=choice,
        reasoning="r",
        rests_on=rests_on or [],
    )
    return proposed["event"]["seq"].n


def current(client: httpx.Client, key: str) -> R:
    return read(client, f"/subjects/{key}")["current"]


def read(client: httpx.Client, path: str) -> R:
    response = client.get(path)
    assert response.status_code == 200, response.text
    return R(response.json())


def v(*found: R) -> tuple[object, ...]:
    """The values several JSON fields hold, to compare at once."""
    return tuple(each.value for each in found)


def review(record: DecisionRecord) -> Review | None:
    """A decision's review, read afresh after a write changed it."""
    return record.review


def types(written: R) -> list[str]:
    return [written["event"]["type"].s, *(event["type"].s for event in written["also"])]


def same_on_replay(refine: Refine) -> None:
    """The log replays to exactly the state the session holds."""
    again = replay(refine.survey.path)
    assert state_document(again.state, "x") == state_document(refine.state, "x")


# Changing a decision


def test_a_change_sets_a_subject_and_replaces_its_decision(
    client: httpx.Client, refine: Refine
) -> None:
    first = choose(client, EMAIL, FAKE)
    assert types(first) == ["decision.proposed", "decision.accepted"]
    made = first["event"]["seq"].n
    assert current(client, EMAIL) == {"handling": made}
    detail = read(client, f"/subjects/{EMAIL}")
    assert detail["decisions"][0]["reasoning"].value is None
    assert detail["decisions"][0]["review"] == "reviewed"
    # A decision that rests on it is flagged stale when a change replaces it.
    resting = propose(client, NAME, NULL, rests_on=[made])
    call(client, f"/decisions/{resting}/accept", NAME)
    second = choose(client, EMAIL, NULL, reasoning="nothing reads it")
    assert types(second) == [
        "decision.proposed",
        "decision.superseded",
        "decision.accepted",
        "decision.flagged_stale",
        "question.asked",
    ]
    assert second["also"][0]["by"] == second["event"]["seq"].n
    assert current(client, EMAIL) == {"handling": second["event"]["seq"]}
    assert second["version"] == version(client, EMAIL)
    refused = choose(client, EMAIL, NULL, 422)
    assert "already gives" in refused["message"]
    same_on_replay(refine)


def test_only_a_person_changes_a_decision(refine: Refine) -> None:
    body = json.dumps({"subject": EMAIL, "choice": FAKE, "if_version": 0})
    request = Choose.model_validate_json(body, context=KeyContext(2))
    with pytest.raises(RefusedError, match="agents propose, and people decide"):
        refine.choose(MAPPER, request)


def test_a_method_can_require_a_reason(
    client: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "REASONED", frozenset({Method.NULL}))
    refused = choose(client, EMAIL, NULL, 422)
    assert refused["message"] == "a null handling needs a reason: say why it is safe"
    choose(client, EMAIL, FAKE)
    proposal = propose(client, NAME, NULL)
    refused = call(client, f"/decisions/{proposal}/accept", NAME, 422)
    assert "needs a reason" in refused["message"]
    call(client, f"/decisions/{proposal}/accept", NAME, reasoning="the app never reads it")
    choose(client, LEADS, KEEP)


def test_public_data_s_reasoning_says_why_it_is_public(
    client: httpx.Client, refine: Refine
) -> None:
    public: dict[str, JsonValue] = {"channel": "handling", "method": "public_data"}
    needs = (
        "public_data keeps real values because they are public, so its reasoning must say why"
        " they are"
    )
    assert choose(client, NAME, public, 422)["message"] == needs
    assert choose(client, NAME, public, 422, reasoning="  ")["message"] == needs
    choose(client, NAME, public, reasoning="the firms   publish these names")
    # The same choice with another reason is a change: the reason is what makes it safe.
    choose(client, NAME, public, reasoning="the firms publish these names on their sites")
    refused = choose(
        client, NAME, public, 422, reasoning="the firms publish these names on their sites"
    )
    assert "already gives" in refused["message"]
    blank = call(client, "/decisions", EMAIL, 422, subject=EMAIL, choice=public, reasoning=" ")
    assert blank["message"] == needs
    proposal = propose(client, EMAIL, public)
    refused = call(client, f"/decisions/{proposal}/accept", EMAIL, 422)
    assert refused["message"] == needs
    call(client, f"/decisions/{proposal}/accept", EMAIL, reasoning="their published addresses")
    amended = call(
        client, f"/decisions/{proposal}/amend", EMAIL, 422, choice=public, reasoning="\n"
    )
    assert amended["message"] == needs
    same_on_replay(refine)


# Listing and undoing changes


def test_changes_are_undone_newest_first(client: httpx.Client, refine: Refine) -> None:
    first = choose(client, EMAIL, FAKE)["event"]["seq"].n
    second = choose(client, EMAIL, NULL)["event"]["seq"].n
    newest, oldest = changes(client)
    assert v(newest["id"], newest["kind"], newest["before"]) == (second, "change", "accepted")
    assert newest["replaced"] == {
        "decision": first,
        "choice": {**FAKE, "rule": newest["replaced"]["choice"]["rule"]},
    }
    assert newest["events"] == [second, second + 1, second + 2]
    assert v(newest["can_undo"], newest["undone_by"]) == (True, None)
    assert v(oldest["before"], oldest["can_undo"]) == ("unresolved", False)
    assert oldest["why_not"].s.startswith(f"a later change on {EMAIL} handling, by ")
    assert oldest["why_not"].s.endswith(" UTC, came after it; undo that first")
    refused = undo(client, first, EMAIL, 422)
    assert refused["message"].s.startswith("the change can't be undone: a later change on ")
    undone = undo(client, second, EMAIL)
    assert types(undone) == ["decision.superseded", "decision.accepted"]
    assert undone["event"]["undoes"] == second
    assert undone["also"][0]["decision"] == first
    assert current(client, EMAIL) == {"handling": first}
    newest, oldest = changes(client)
    assert v(newest["undone_by"], newest["can_undo"]) == (undone["event"]["seq"], False)
    assert newest["why_not"] == "it was already undone"
    assert oldest["can_undo"]
    undo(client, second, EMAIL, 422)
    undo(client, first, EMAIL)
    assert current(client, EMAIL) == {}
    assert refine.state.decisions[first].status is DecisionStatus.SUPERSEDED
    assert undo(client, 999, EMAIL, 404)["error"] == "not_found"
    same_on_replay(refine)


def test_accepting_rejecting_and_superseding_are_undone(
    client: httpx.Client, refine: Refine
) -> None:
    email = propose(client, EMAIL, FAKE)
    name = propose(client, NAME, NULL)
    leads = propose(client, LEADS, KEEP)
    call(client, f"/decisions/{email}/accept", EMAIL)
    call(client, f"/decisions/{name}/reject", NAME, reasoning="it holds no names")
    call(client, f"/decisions/{leads}/accept", LEADS)
    call(client, f"/decisions/{leads}/supersede", LEADS, reasoning="not sure")
    kinds = [v(each["kind"], each["decision"], each["before"]) for each in changes(client)]
    assert kinds == [
        ("supersede", leads, "accepted"),
        ("accept", leads, "proposed"),
        ("reject", name, "proposed"),
        ("accept", email, "proposed"),
    ]
    by_kind = {(each["kind"].s, each["decision"].n): each["id"].n for each in changes(client)}
    assert types(undo(client, by_kind["accept", email], EMAIL)) == ["decision.reopened"]
    assert current(client, EMAIL) == {}
    # The proposal is back as it was, waiting to be accepted again.
    returned = refine.state.decisions[email]
    assert (returned.status, returned.decided_by) == (DecisionStatus.PROPOSED, None)
    assert types(undo(client, by_kind["reject", name], NAME)) == ["decision.reopened"]
    reopened = refine.state.decisions[name]
    assert (reopened.status, reopened.decided_by) == (DecisionStatus.PROPOSED, None)
    assert types(undo(client, by_kind["supersede", leads], LEADS)) == ["decision.accepted"]
    back = refine.state.decisions[leads]
    assert (back.status, back.decided_by, back.superseded_by) == (
        DecisionStatus.ACCEPTED,
        ANA.actor,
        None,
    )
    assert current(client, LEADS) == {"disposition": leads}
    # Once the supersession is undone, the acceptance before it can be.
    (accepting,) = [c for c in changes(client) if c["id"] == by_kind["accept", leads]]
    assert accepting["can_undo"]
    same_on_replay(refine)


def test_a_session_moving_a_decision_on_blocks_its_undo(
    client: httpx.Client, refine: Refine
) -> None:
    leads = propose(client, LEADS, KEEP)
    call(client, f"/decisions/{leads}/accept", LEADS)
    refine.record(
        DecisionSuperseded(actor=ACTOR, subject=TableKey(("crm", "leads")), decision=leads)
    )
    (accepted,) = changes(client)
    assert accepted["why_not"] == "since then, the decision it made is superseded, not current"
    email = choose(client, EMAIL, FAKE)["event"]["seq"].n
    call(client, f"/decisions/{email}/supersede", EMAIL, reasoning="not sure")
    other = propose(client, EMAIL, NULL)
    refine.record(DecisionAccepted(actor=ACTOR, subject=column(EMAIL), decision=other))
    removed = changes(client)[0]
    assert removed["why_not"] == "since then, the decision it made was replaced by a newer one"
    # A person accepting a session's acceptance reviews it, which can't be undone.
    call(client, f"/decisions/{other}/accept", EMAIL)
    reviewed = changes(client)[0]
    assert v(reviewed["kind"], reviewed["before"]) == ("accept", "accepted")
    assert "already accepted, which can't be undone" in reviewed["why_not"]


def column(key: str) -> ColumnKey:
    table, name = key.rsplit(".", 1)
    return ColumnKey(TableKey(tuple(table.split("."))), ColumnName(name))


def test_only_the_maker_or_the_owner_undoes(
    client: httpx.Client, ben: httpx.Client, refine: Refine
) -> None:
    bens = choose(ben, EMAIL, FAKE)["event"]["seq"].n
    assert changes(client) == []
    (seen,) = changes(client, "?everyone=true")
    assert v(seen["actor"]["id"], seen["can_undo"]) == ("ben", True)
    anas = choose(client, NAME, NULL)["event"]["seq"].n
    theirs = [c for c in changes(ben, "?everyone=1") if c["id"] == anas]
    assert theirs[0]["why_not"] == (
        "only ana@example.com, who made it, or the session's owner can undo it"
    )
    refused = undo(ben, anas, NAME, 403)
    assert refused["error"] == "forbidden"
    undo(client, bens, EMAIL)
    assert refine.state.decisions[bens].status is DecisionStatus.SUPERSEDED


def test_a_plain_proposal_by_a_person_is_no_change(client: httpx.Client) -> None:
    propose(client, EMAIL, FAKE)
    assert changes(client) == []
    choose(client, NAME, FAKE)
    survey = read(client, "/survey")["version"].n
    closed = client.post("/close", json={"reasoning": "done", "if_version": survey})
    assert closed.status_code == 200, closed.text
    # Changes belong to the open session: with none open, there are none.
    assert changes(client) == []


# Adopted decisions and confirming


@pytest.fixture
def adopted(tmp_path: Path) -> Iterator[Refine]:
    specs = tmp_path / "specs"
    specs.mkdir()
    for name in NAMES:
        shutil.copyfile(FIXTURES / name, specs / name)
    started = Refine.start(tmp_path / "state", options(specs), None)
    yield started
    started.stop()


def test_an_adopted_decision_is_confirmed_and_unconfirmed(adopted: Refine) -> None:
    email = ColumnKey(CUSTOMERS, ColumnName("email"))
    record = adopted.state.decision(email, Channel.HANDLING)
    assert record is not None
    assert record.review is Review.ADOPTED
    with served(application(adopted, AsOwner(adopted))) as client:
        key = str(email)
        survey = read(client, "/survey")
        assert survey["unresolved"]["adopted"] == len(adopted.state.current)
        summary = read(client, f"/subjects/{key}")
        assert summary["adopted"] == [record.id]
        assert summary["live"][0]["review"] == "adopted"
        # The adoption's acceptances are how the session started, not changes.
        assert changes(client) == []
        again = call(client, f"/decisions/{record.id}/accept", key, 422)
        assert "a person confirms an adopted decision instead" in again["message"]
        confirmed = call(client, f"/decisions/{record.id}/confirm", key)
        assert types(confirmed) == ["decision.confirmed"]
        assert review(record) is Review.REVIEWED
        after = read(client, "/survey")["unresolved"]["adopted"]
        assert after == survey["unresolved"]["adopted"].n - 1
        twice = call(client, f"/decisions/{record.id}/confirm", key, 422)
        assert "already confirmed" in twice["message"]
        (change,) = changes(client)
        assert v(change["kind"], change["before"]) == ("confirm", "adopted")
        assert types(undo(client, change["id"].n, key)) == ["decision.unconfirmed"]
        assert review(record) is Review.ADOPTED
        call(client, f"/decisions/{record.id}/confirm", key)
        # A decision made in the session was never adopted, so it has nothing to confirm.
        made = choose(client, key, NULL)["event"]["seq"].n
        refused = call(client, f"/decisions/{made}/confirm", key, 422)
        assert "not an accepted decision adopted from a starting spec" in refused["message"]
        undone = [
            c for c in changes(client) if c["kind"] == "confirm" and c["undone_by"].value is None
        ]
        assert undone[0]["why_not"].s.startswith(f"a later change on {key} ")
        undo(client, made, key)
        adopted.record(DecisionSuperseded(actor=ACTOR, subject=email, decision=record.id))
        undone = [
            c for c in changes(client) if c["kind"] == "confirm" and c["undone_by"].value is None
        ]
        assert undone[0]["why_not"] == "since then, the decision it made is superseded"
    same_on_replay(adopted)


def test_the_rules_for_undo_events(refine: Refine) -> None:
    def proposed(subject: ColumnKey) -> int:
        request = Propose(
            subject=subject,
            choice=HandlingChoice(method=Method.KEEP_REAL),
            reasoning="r",
            if_version=refine.version(subject),
        )
        return refine.propose(MAPPER, request).event.seq

    email = column(EMAIL)
    decision = proposed(email)
    append = refine.survey.append
    actor = ANA.actor
    with pytest.raises(RefusedError, match="only an undo accepts a superseded decision"):
        append(DecisionAccepted(actor=actor, subject=email, decision=decision, undoes=1))
    with pytest.raises(RefusedError, match="isn't before it in the log"):
        append(DecisionAccepted(actor=actor, subject=email, decision=decision, undoes=99))
    with pytest.raises(RefusedError, match="only a rejected or accepted decision can be reopened"):
        append(DecisionReopened(actor=actor, subject=email, decision=decision, undoes=1))
    with pytest.raises(RefusedError, match="only a person can reopen a decision"):
        append(DecisionReopened(actor=ACTOR, subject=email, decision=decision, undoes=1))
    with pytest.raises(RefusedError, match="only a person can confirm a decision"):
        append(DecisionConfirmed(actor=ACTOR, subject=email, decision=decision))
    append(DecisionAccepted(actor=actor, subject=email, decision=decision))
    with pytest.raises(RefusedError, match="has no confirmation"):
        append(DecisionUnconfirmed(actor=actor, subject=email, decision=decision, undoes=1))
    append(DecisionSuperseded(actor=actor, subject=email, decision=decision))
    with pytest.raises(RefusedError, match="only an undo accepts a superseded decision"):
        append(DecisionAccepted(actor=actor, subject=email, decision=decision))
    other = proposed(email)
    append(DecisionAccepted(actor=actor, subject=email, decision=other))
    with pytest.raises(RefusedError, match="anyone else supersedes it first"):
        append(DecisionAccepted(actor=actor, subject=email, decision=decision, undoes=other))
    rejected = proposed(column(NAME))
    append(DecisionRejected(actor=actor, subject=column(NAME), decision=rejected, reasoning="r"))
    append(DecisionReopened(actor=actor, subject=column(NAME), decision=rejected, undoes=rejected))
    same_on_replay(refine)


def test_an_unconfirmed_decision_reads_as_adopted_again(adopted: Refine) -> None:
    email = ColumnKey(CUSTOMERS, ColumnName("email"))
    record = adopted.state.decision(email, Channel.HANDLING)
    assert record is not None
    append = adopted.survey.append
    actor = ANA.actor
    append(DecisionConfirmed(actor=actor, subject=email, decision=record.id))
    with pytest.raises(RefusedError, match="is already confirmed"):
        append(DecisionConfirmed(actor=actor, subject=email, decision=record.id))
    append(DecisionUnconfirmed(actor=actor, subject=email, decision=record.id, undoes=1))
    with pytest.raises(RefusedError, match="is not confirmed"):
        append(DecisionUnconfirmed(actor=actor, subject=email, decision=record.id, undoes=1))
    assert record.review is Review.ADOPTED
    assert adopted.state.unresolved().unreviewed == 0


# Sizes and table patterns


def test_sizes_are_added_and_removed(client: httpx.Client, refine: Refine) -> None:
    seeds = {"crm.contacts": "created_at > now() - interval '30 days'"}
    added = call(client, "/sizes", "size/qa", name="qa", seeds=seeds)
    assert types(added) == ["decision.proposed", "decision.accepted"]
    assert added["event"]["choice"] == {"channel": "sizes", "seeds": seeds}
    again = call(client, "/sizes", "size/qa", 422, name="qa")
    assert "already has size/qa; change its decision instead" in again["message"]
    orphan = call(client, "/sizes", "size/dev", 422, name="dev", extends="nope")
    assert "can't extend size/nope" in orphan["message"]
    dev = call(client, "/sizes", "size/dev", name="dev", extends="qa")["event"]["seq"].n
    removing = call(client, "/sizes/remove", "size/qa", 422, name="qa")
    assert removing["message"] == "size/dev extends size/qa; remove or change it first"
    adding = [c for c in changes(client) if c["subject"] == "size/qa"]
    assert adding[0]["why_not"] == "size/dev extends size/qa; remove or change it first"
    removed = call(client, "/sizes/remove", "size/dev", name="dev")
    assert types(removed) == ["decision.superseded"]
    assert call(client, "/sizes/remove", "size/dev", 404, name="dev")["error"] == "not_found"
    undo(client, removed["event"]["seq"].n, "size/dev")
    assert current(client, "size/dev") == {"sizes": dev}
    same_on_replay(refine)


def test_table_patterns_are_added_and_removed(client: httpx.Client) -> None:
    added = call(client, "/patterns", "pattern/tmp_*", glob="tmp_*", disposition="exclude")
    assert added["event"]["subject"] == "pattern/tmp_*"
    again = call(client, "/patterns", "pattern/tmp_*", 422, glob="tmp_*", disposition="exclude")
    assert "change its decision instead" in again["message"]
    keeping = call(client, "/patterns", "pattern/x_*", 422, glob="x_*", disposition="keep")
    assert "no pattern at all" in keeping["message"]
    plain = call(client, "/patterns", "pattern/x_*", 422, glob="plain", disposition="exclude")
    assert "has *, ? or [ in it" in plain["message"]
    call(client, "/patterns/remove", "pattern/tmp_*", glob="tmp_*")
    gone = call(client, "/patterns/remove", "pattern/tmp_*", 404, glob="tmp_*")
    assert gone["message"] == "pattern/tmp_* has no accepted decision to remove"


def test_a_pattern_preview_matches_as_a_build_does(client: httpx.Client, refine: Refine) -> None:
    written = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    contacts, leads = TableKey(("crm", "contacts")), TableKey(("crm", "leads"))
    for table in (contacts, TableKey(("crm", "tmp_keep")), TableKey(("crm", "tmp_old"))):
        refine.record(FactObserved(actor=ACTOR, subject=table, fact=VolumeFact(written=written)))
    refine.record(
        FactObserved(
            actor=ACTOR, subject=column("crm.leads.email"), fact=ShapeFact(sampled=1, nulls=0)
        )
    )
    call(client, "/sizes", "size/qa", name="qa", seeds={"CRM.Contacts": "1 = 1"})
    choose(client, "crm.leads.email", FAKE)
    choose(
        client,
        "crm.leads.notes",
        {"channel": "handling", "method": "shorten", "rule": {"shorten": {"characters": 80}}},
    )
    choose(client, "crm.tmp_keep", KEEP)
    proposal = propose(client, "crm.tmp_old", KEEP)
    refine.record(
        DecisionAccepted(actor=ACTOR, subject=TableKey(("crm", "tmp_old")), decision=proposal)
    )
    call(client, "/patterns", "pattern/tmp_o*", glob="tmp_o*", disposition="structure_only")
    everything = client.get("/patterns/preview", params={"glob": "*"}).json()
    assert everything["glob"] == "*"
    tables = {each["table"]: each for each in everything["tables"]}
    assert list(tables) == ["crm.contacts", "crm.leads", "crm.tmp_keep", "crm.tmp_old"]
    assert tables["crm.contacts"]["named"] == ["size/qa seeds it"]
    assert tables["crm.contacts"]["written"] == written.isoformat()
    assert tables["crm.leads"]["named"] == [
        "a rule anonymizes crm.leads.email",
        "a rule shortens crm.leads.notes",
    ]
    assert tables["crm.leads"]["written"] is None
    assert tables["crm.tmp_keep"]["named"][0].startswith("a person accepted keeping it")
    assert tables["crm.tmp_keep"]["disposition"] == "keep"
    assert tables["crm.tmp_old"]["named"] == []
    assert tables["crm.tmp_old"]["covered"]["glob"] == "tmp_o*"
    assert everything["kept_by_name"] == ["crm.contacts", "crm.leads", "crm.tmp_keep"]
    assert {str(leads), str(contacts)} <= set(tables)
    tmp = client.get("/patterns/preview", params={"glob": "crm.TMP_*"}).json()
    assert [each["table"] for each in tmp["tables"]] == ["crm.tmp_keep", "crm.tmp_old"]
    missing = client.get("/patterns/preview")
    assert (missing.status_code, missing.json()["error"]) == (422, "refused")
    plain = client.get("/patterns/preview", params={"glob": "contacts"})
    assert plain.status_code == 422


# What the web view needs to say about restarting


def test_restart_help_and_connection_variables(
    client: httpx.Client, refine: Refine, monkeypatch: pytest.MonkeyPatch
) -> None:
    survey = read(client, "/survey")
    assert v(survey["sources"], survey["restart_help"]) == ([], False)
    assert client.get("/restart-help").status_code == 404
    refine.restart_help = "# Restarting\n\nRun `kubectl rollout restart deploy/refine`.\n"
    refine.variables = {"crm": ("CRM_URL", "CRM_PASSWORD")}
    monkeypatch.setenv("CRM_URL", "postgres://secret@db/crm")
    monkeypatch.delenv("CRM_PASSWORD", raising=False)
    shown = client.get("/restart-help")
    assert shown.headers["content-type"] == "text/markdown; charset=utf-8"
    assert shown.text == refine.restart_help
    survey = read(client, "/survey")
    assert survey["restart_help"].value is True
    assert survey["sources"] == [
        {
            "name": "crm",
            "variables": [{"name": "CRM_URL", "set": True}, {"name": "CRM_PASSWORD", "set": False}],
        }
    ]
    assert "secret" not in client.get("/survey").text


def test_a_summary_says_what_the_newest_verdict_judged(
    client: httpx.Client, refine: Refine
) -> None:
    def judged() -> object:
        return read(client, f"/subjects/{EMAIL}")["judged"].value

    def verdict(kind: Judged) -> int:
        fact = VerdictFact(kind=kind, confidence=0.9, agreed=1, calls=1, model="judge")
        return refine.record(FactObserved(actor=ACTOR, subject=column(EMAIL), fact=fact)).seq

    refine.record(
        FactObserved(actor=ACTOR, subject=column(EMAIL), fact=ShapeFact(sampled=1, nulls=0))
    )
    assert judged() is None
    verdict(Judged.NONE)
    assert judged() == "none"
    newest = verdict(Judged.EMAIL)
    listed = R(client.get("/subjects").json())["subjects"]
    assert [each["judged"].value for each in listed] == ["email"]
    refine.record(FactContradicted(actor=ACTOR, subject=column(EMAIL), fact=newest))
    assert judged() == "none"


def test_a_summary_says_when_every_value_read_was_empty(
    client: httpx.Client, refine: Refine
) -> None:
    for shape, empty in (
        (ShapeFact(sampled=0, nulls=0), 0),
        (ShapeFact(sampled=3, nulls=1, blank=1), 0),
        (ShapeFact(sampled=3, nulls=1, blank=2), 3),
        (ShapeFact(sampled=3, nulls=1, blank=2, topped_up=5), 0),
    ):
        refine.record(FactObserved(actor=ACTOR, subject=column(EMAIL), fact=shape))
        assert read(client, f"/subjects/{EMAIL}")["empty"].value == empty


def test_a_table_summary_names_the_source_that_holds_it(
    client: httpx.Client, refine: Refine
) -> None:
    choose(client, "crm.contacts", {"channel": "disposition", "disposition": "keep"})
    choose(client, EMAIL, {"channel": "handling", "method": "keep_real"})

    def sources() -> dict[str, object]:
        listed = R(client.get("/subjects").json())["subjects"]
        return {str(each["key"].value): each["source"].value for each in listed}

    assert sources() == {"crm.contacts": None, EMAIL: None}
    # One source holds every table.
    refine.variables = {"crm": ("CRM_URL",)}
    assert sources() == {"crm.contacts": "crm", EMAIL: None}
    assert read(client, "/subjects/crm.contacts")["source"] == "crm"
    # With several, the session names what it read from their catalogs.
    refine.variables = {"crm": (), "billing": ()}
    assert sources() == {"crm.contacts": None, EMAIL: None}
    refine.table_sources = {TableKey(("crm", "contacts")): "billing"}
    assert sources() == {"crm.contacts": "billing", EMAIL: None}


def test_connection_variables_are_read_from_a_specs_sources() -> None:
    spec = parse_spec(
        "name: crm\nsources:\n"
        "  crm:\n    engine: fake\n    connection:\n      url: {env: CRM_URL}\n"
        "      options: [{env: CRM_TLS}, plain, {env: CRM_URL}]\n"
        "      password: {file: /run/secrets/crm}\n"
        "  billing:\n    engine: fake\n"
    )
    assert connection_variables(spec) == {"crm": ("CRM_URL", "CRM_TLS"), "billing": ()}


# Agents read changes and preview patterns over MCP


def test_an_agent_reads_changes_and_previews_patterns(refine: Refine) -> None:
    with served(application(refine, AsOwner(refine))) as client:
        choose(client, EMAIL, FAKE)

        async def steps(call: Tool) -> None:
            listed = tool_object(await call("list_changes", {}))
            assert [_object_kind(each) for each in listed_at(listed, "changes")] == ["change"]
            preview = tool_object(await call("preview_pattern", {"glob": "cont*"}))
            assert listed_at(preview, "kept_by_name") == ["crm.contacts"]

        drive(Session(str(client.base_url).rstrip("/")), steps)


def _object_kind(found: JsonValue) -> JsonValue:
    assert isinstance(found, dict)
    return found["kind"]


def test_a_change_with_no_reason_renders_saying_so(client: httpx.Client) -> None:
    call(client, "/sizes", "size/qa", name="qa", seeds={"crm.contacts": "1 = 1"})
    made = choose(client, EMAIL, FAKE)["event"]["seq"].n
    rendered = R(client.post("/render", json={}).json())["specs"]
    assert f"no reason given (decision {made})" in rendered[0]["text"]


def test_an_older_surveys_code_scans_still_open_and_arent_changes(
    client: httpx.Client, refine: Refine
) -> None:
    key = CodeKey("jobs", "1a2b")
    refine.survey.append(CodeAdded(actor=refine.owner, subject=key, reasoning="r"))
    refine.survey.append(
        FactObserved(
            actor=refine.owner,
            subject=ColumnKey(TableKey(("crm", "contacts")), ColumnName("email")),
            fact=CodeUseFact(code=key, path="a.rb", use=CodeUse.READ),
        )
    )
    assert changes(client) == []
    same_on_replay(refine)


def test_a_removed_pattern_asks_about_the_tables_it_left_undecided(
    client: httpx.Client, refine: Refine
) -> None:
    written = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    old, kept, other = (TableKey(("crm", name)) for name in ("tmp_old", "tmp_keep", "tmp_both"))
    for table in (old, kept, other):
        refine.record(FactObserved(actor=ACTOR, subject=table, fact=VolumeFact(written=written)))
    choose(client, "crm.tmp_keep", EXCLUDE)
    call(client, "/patterns", "pattern/tmp_*", glob="tmp_*", disposition="exclude")
    call(client, "/patterns", "pattern/*_both", glob="*_both", disposition="structure_only")
    removed = call(client, "/patterns/remove", "pattern/tmp_*", glob="tmp_*")
    # Only the table no other pattern covers and with no disposition of its own is asked about.
    (asked,) = [e for e in removed["also"] if e["type"] == "question.asked"]
    assert v(asked["subject"], asked["to"], asked["about"]) == (
        "crm.tmp_old",
        "ana@example.com",
        [removed["event"]["decision"].n],
    )
    assert "no longer covers crm.tmp_old" in asked["question"]
    (open_question,) = refine.state.open_questions()
    assert open_question.subject == old
    # Deciding the table answers the question.
    disposed = choose(client, "crm.tmp_old", KEEP)
    (answered,) = [e for e in disposed["also"] if e["type"] == "question.answered"]
    assert answered["question"] == asked["seq"]
    assert re.fullmatch(
        r"the disposition decision on crm\.tmp_old that ana@example\.com proposed at"
        r" [-\d]+ [:\d]+ UTC decides its disposition",
        str(answered["answer"].value),
    )
    assert refine.state.open_questions() == []
    # Undoing the removal would put the pattern back over a table a person kept with rows.
    refused = undo(client, removed["event"]["seq"].n, "pattern/tmp_*", 422)
    assert (
        "would exclude tables a person decided to keep with rows: crm.tmp_old" in refused["message"]
    )
    same_on_replay(refine)


def test_a_pattern_covering_an_asked_table_again_answers_the_question(
    client: httpx.Client, refine: Refine
) -> None:
    old = TableKey(("crm", "tmp_old"))
    refine.record(FactObserved(actor=ACTOR, subject=old, fact=VolumeFact()))
    call(client, "/patterns", "pattern/tmp_*", glob="tmp_*", disposition="exclude")
    removed = call(client, "/patterns/remove", "pattern/tmp_*", glob="tmp_*")
    assert [e["type"] for e in removed["also"]] == ["question.asked"]
    added = call(client, "/patterns", "pattern/tmp_o*", glob="tmp_o*", disposition="exclude")
    (answered,) = [e for e in added["also"] if e["type"] == "question.answered"]
    assert answered["answer"] == "table pattern pattern/tmp_o* covers it, with exclude"
    # A question someone else withdrew is not answered again.
    call(client, "/patterns/remove", "pattern/tmp_o*", glob="tmp_o*")
    # A decision on another table leaves the question open.
    choose(client, "crm.contacts", KEEP)
    (question,) = refine.state.open_questions()
    call(client, f"/questions/{question.id}/withdraw", "crm.tmp_old", reasoning="not needed")
    call(client, "/patterns", "pattern/tmp_ol*", glob="tmp_ol*", disposition="exclude")
    assert refine.state.open_questions() == []


def test_the_same_proposal_again_supports_the_open_one(
    client: httpx.Client, refine: Refine
) -> None:
    first = propose(client, "crm.contacts.email", FAKE)
    request = Propose(
        subject=column("crm.contacts.email"),
        choice=HandlingChoice.model_validate_json(json.dumps(FAKE)),
        reasoning="the code mails it",
        evidence=(EventEvidence(event=first),),
        if_version=refine.version(column("crm.contacts.email")),
    )
    supported = refine.propose(MAPPER, request)
    assert isinstance(supported.event, DecisionSupported)
    assert supported.event.decision == first
    record = refine.state.decisions[first]
    assert record.supporters == (MAPPER.actor,)
    assert len(refine.state.proposed()) == 1
    shown = read(client, f"/subjects/{EMAIL}")
    (decision,) = [d for d in shown["decisions"] if d["id"] == first]
    assert decision["supporters"] == [MAPPER.actor.model_dump(mode="json", exclude_none=True)]
    # Neither its proposer nor a supporter supports it twice.
    again = request.model_copy(update={"if_version": refine.version(column("crm.contacts.email"))})
    for caller in (MAPPER, Caller(refine.owner)):
        with pytest.raises(
            RefusedError,
            match=r"the handling decision on crm\.contacts\.email that .* already proposes this",
        ):
            refine.propose(caller, again)
    # A different choice is a proposal of its own.
    other = propose(client, "crm.contacts.email", NULL)
    assert other != first
    assert len(refine.state.proposed()) == 2
    same_on_replay(refine)


def test_the_rules_for_supporting_a_decision(refine: Refine) -> None:
    email = column("crm.contacts.email")
    request = Propose(
        subject=email, choice=HandlingChoice(method=Method.KEEP_REAL), reasoning="r", if_version=0
    )
    decision = refine.propose(MAPPER, request).event.seq
    append = refine.survey.append
    with pytest.raises(RefusedError, match="mapper already proposes the handling decision"):
        append(DecisionSupported(actor=MAPPER.actor, subject=email, decision=decision))
    append(DecisionSupported(actor=BEN.actor, subject=email, decision=decision))
    with pytest.raises(RefusedError, match="ben already proposes the handling decision"):
        append(DecisionSupported(actor=BEN.actor, subject=email, decision=decision))
    append(DecisionAccepted(actor=ANA.actor, subject=email, decision=decision))
    with pytest.raises(RefusedError, match="only a proposed decision can be supported"):
        append(DecisionSupported(actor=ANA.actor, subject=email, decision=decision))


def test_a_kept_table_and_a_pattern_that_takes_it_out_cant_both_stand(
    client: httpx.Client, refine: Refine
) -> None:
    for name in ("tmp_keep", "tmp_old"):
        refine.record(FactObserved(actor=ACTOR, subject=TableKey(("crm", name)), fact=VolumeFact()))
    # A person keeps a table with rows: a pattern over it is refused, naming it.
    choose(client, "crm.tmp_keep", KEEP)
    for disposition, verb in (("exclude", "exclude"), ("structure_only", "copy without rows")):
        refused = call(
            client, "/patterns", "pattern/tmp_*", 422, glob="tmp_*", disposition=disposition
        )
        assert refused["message"] == (
            f"pattern/tmp_* would {verb} tables a person decided to keep with rows: crm.tmp_keep;"
            " narrow the pattern, or change those decisions first"
        )
    # A narrower pattern that leaves it out is fine.
    call(client, "/patterns", "pattern/tmp_o*", glob="tmp_o*", disposition="structure_only")
    # The other way round: keeping a table a pattern covers is refused, naming the pattern,
    # whether by a change or by accepting a proposal.
    message = (
        "table pattern pattern/tmp_o* would copy without rows crm.tmp_old, so it can't be kept"
        " with rows; narrow or remove the pattern first"
    )
    assert choose(client, "crm.tmp_old", KEEP, 422)["message"] == message
    proposal = propose(client, "crm.tmp_old", KEEP)
    accepted = call(client, f"/decisions/{proposal}/accept", "crm.tmp_old", 422)
    assert accepted["message"] == message
    # A pattern's change to keep, or a table's to exclude, is never refused.
    choose(client, "crm.tmp_old", EXCLUDE)
    same_on_replay(refine)


def test_a_person_s_decision_answers_the_survey_s_question_about_it(
    client: httpx.Client, refine: Refine
) -> None:
    column = ColumnKey(TableKey(("crm", "contacts")), ColumnName("slogan"))
    table = TableKey(("crm", "old"))
    asked = {
        key: refine.record(
            QuestionAsked(actor=sessions.SURVEY_ACTOR, subject=key, question="what is it?")
        ).seq
        for key in (column, table)
    }
    request = Ask(subject=column, question="why?", reasoning="r", if_version=refine.version(column))
    ana = refine.ask(ANA, request).event.seq
    judged = refine.record(DecisionProposed(actor=ACTOR, subject=column, choice=NULLED)).seq
    refine.record(DecisionAccepted(actor=ACTOR, subject=column, decision=judged))
    assert refine.state.questions[asked[column]].answer is None
    choose(client, str(column), {"channel": "handling", "method": "keep_real"})
    answer = refine.state.questions[asked[column]].answer
    assert answer is not None
    assert answer.startswith("ana@example.com decided its handling: keep real (the handling")
    # A question a person asked stays open.
    assert refine.state.questions[ana].answer is None
    # A session's decision answers nothing; a person's confirmation of it does.
    proposed = refine.record(
        DecisionProposed(
            actor=ACTOR, subject=table, choice=DispositionChoice(disposition=Disposition.EXCLUDE)
        )
    ).seq
    refine.record(DecisionAccepted(actor=ACTOR, subject=table, decision=proposed))
    assert refine.state.questions[asked[table]].answer is None
    call(client, f"/decisions/{proposed}/confirm", str(table))
    assert "decided its disposition: exclude" in str(refine.state.questions[asked[table]].answer)
    # Undoing the decision leaves the answer, and a later undo answers nothing.
    again = refine.record(
        QuestionAsked(actor=sessions.SURVEY_ACTOR, subject=column, question="and now?")
    ).seq
    made = next(each for each in changes(client) if each["subject"].value == str(column))
    undo(client, made["id"].n, str(column))
    reinstated = refine.state.decision(column, Channel.HANDLING)
    assert reinstated is not None
    assert reinstated.id == judged
    assert refine.state.questions[asked[column]].answer is not None
    assert refine.state.questions[again].answer is None


def test_a_person_s_pick_answers_a_question_that_offers_choices(
    client: httpx.Client, refine: Refine
) -> None:
    column = ColumnKey(TableKey(("crm", "contacts")), ColumnName("payload"))
    doubled, judged, other = (PathKey(column, path) for path in ("$.a[*].b", "$.note", "$.c[*].d"))

    def asked(key: PathKey | ColumnKey, actor: Actor, choices: tuple[HandlingChoice, ...]) -> int:
        question = QuestionAsked(actor=actor, subject=key, question="which?", choices=choices)
        return refine.record(question).seq

    offered = (NULLED, FAKE_EMAIL)
    picked = asked(doubled, ACTOR, offered)
    plain = asked(column, ACTOR, ())
    survey = asked(judged, sessions.SURVEY_ACTOR, ())
    spec = asked(other, ACTOR, offered)
    person = refine.ask(
        ANA, Ask(subject=other, question="why?", reasoning="r", if_version=refine.version(other))
    ).event.seq
    detail = R(client.get(f"/subjects/{doubled}").json())
    assert detail["questions"][0]["choices"] == [
        json.loads(choice.model_dump_json(exclude_none=True)) for choice in offered
    ]
    listed = R(client.get(f"/subjects?under={column}").json())
    choosing = {str(each["key"].value): each["choosing"] for each in listed["subjects"]}
    assert choosing[str(doubled)] == 2
    assert choosing[str(column)] == 0
    # Picking one of the offered choices answers the question about that path.
    choose(client, str(doubled), NULLED.model_dump(mode="json"))
    answer = str(refine.state.questions[picked].answer)
    assert answer.startswith("ana@example.com decided its handling: null (the handling")
    # Keeping the column's real values leaves its paths' rules, and their questions, alone.
    choose(client, str(column), {"channel": "handling", "method": "keep_real"})
    assert refine.state.questions[survey].answer is None
    assert refine.state.questions[spec].answer is None
    # A question that offers no choice stays open.
    assert refine.state.questions[plain].answer is None
    # A spec can't give the column a rule beside its paths' rules, so the session refuses it.
    refused = choose(client, str(column), FAKE_EMAIL.model_dump(mode="json"), 422)
    assert f"while its JSON paths have rules ({doubled.path})" in refused["message"]
    # Once the paths keep real values, a rule for all of the column answers their questions.
    choose(client, str(doubled), {"channel": "handling", "method": "keep_real"})
    choose(client, str(column), FAKE_EMAIL.model_dump(mode="json"))
    for seq in (survey, spec):
        answer = str(refine.state.questions[seq].answer)
        assert answer.startswith(f"ana@example.com decided all of {column}: fake")
    # Questions people asked stay open.
    assert refine.state.questions[person].answer is None
    assert refine.state.questions[plain].answer is None
    same_on_replay(refine)


def test_shortening_a_column_leaves_the_questions_about_its_paths_open(
    client: httpx.Client, refine: Refine
) -> None:
    column = ColumnKey(TableKey(("crm", "contacts")), ColumnName("payload"))
    path = PathKey(column, "$.note")
    asked = {
        key: refine.record(
            QuestionAsked(actor=sessions.SURVEY_ACTOR, subject=key, question="what is it?")
        ).seq
        for key in (column, path)
    }
    cut: dict[str, JsonValue] = {"shorten": {"characters": 80}}
    choose(client, str(column), {"channel": "handling", "method": "shorten", "rule": cut})
    # The person decided the column, and said nothing of the personal data at its path.
    assert refine.state.questions[asked[column]].answer is not None
    assert refine.state.questions[asked[path]].answer is None
    both: dict[str, JsonValue] = {"scrub": ["email"], **cut}
    choose(client, str(column), {"channel": "handling", "method": "scrub", "rule": both})
    assert refine.state.questions[asked[path]].answer is not None
    same_on_replay(refine)


def test_a_column_takes_a_rule_for_all_of_it_or_for_its_paths_never_both(
    client: httpx.Client, refine: Refine
) -> None:
    column = ColumnKey(TableKey(("crm", "contacts")), ColumnName("payload"))
    first, second = (PathKey(column, path) for path in ("$.a", "$.b"))
    for path in (first, second):
        choose(client, str(path), NULLED.model_dump(mode="json"))
    refused = choose(client, str(column), FAKE_EMAIL.model_dump(mode="json"), 422)
    assert refused["message"] == (
        f"{column} can't have a rule for all of it while its JSON paths have rules ($.a and 1"
        " more): keep the paths' rules and leave the column as it is, or set those paths to"
        " keep real first"
    )
    assert refine.nesting(column, FAKE_EMAIL) == refused["message"]
    assert refine.nesting(first, FAKE_EMAIL) is None
    # Accepting someone's proposal is refused the same way.
    proposed = refine.record(DecisionProposed(actor=ACTOR, subject=column, choice=FAKE_EMAIL)).seq
    call(client, f"/decisions/{proposed}/accept", str(column), 422)
    for path in (first, second):
        choose(client, str(path), {"channel": "handling", "method": "keep_real"})
    choose(client, str(column), FAKE_EMAIL.model_dump(mode="json"))
    refused = choose(client, str(first), NULLED.model_dump(mode="json"), 422)
    assert f"{first} can't have a rule while {column} has one for all of it" in refused["message"]
    # Undoing back to a rule beside the other kind is refused the same way.
    choose(client, str(column), {"channel": "handling", "method": "keep_real"})
    choose(client, str(first), NULLED.model_dump(mode="json"))
    made = [each for each in changes(client) if each["subject"].value == str(column)]
    refused = undo(client, made[0]["id"].n, str(column), 422)
    assert "the change can't be undone: " in refused["message"]


def test_a_person_s_decision_closes_the_other_proposals_on_its_channel(
    client: httpx.Client, refine: Refine
) -> None:
    column = ColumnKey(TableKey(("crm", "contacts")), ColumnName("slogan"))
    other = refine.record(
        DecisionProposed(actor=sessions.SURVEY_ACTOR, subject=column, choice=FAKE_EMAIL)
    )
    same = refine.record(DecisionProposed(actor=ACTOR, subject=column, choice=NULLED)).seq
    parent = ColumnKey(TableKey(("crm", "accounts")), ColumnName("id"))
    linked = refine.record(
        DecisionProposed(actor=ACTOR, subject=column, choice=RelationsChoice(parent=parent))
    ).seq
    # A session's decision closes nothing.
    held = refine.record(DecisionProposed(actor=ACTOR, subject=column, choice=NULLED)).seq
    refine.record(DecisionAccepted(actor=ACTOR, subject=column, decision=held))
    assert refine.state.decisions[other.seq].status is DecisionStatus.PROPOSED
    assert refine.state.decisions[same].status is DecisionStatus.PROPOSED
    # A person's confirmation does: each proposal on the handling channel is
    # rejected, saying whether the person decided the same or otherwise.
    call(client, f"/decisions/{held}/confirm", str(column))
    otherwise = refine.state.decisions[other.seq]
    assert otherwise.status is DecisionStatus.REJECTED
    assert otherwise.decided_by == ACTOR
    rejections = {
        event.decision: event.reasoning
        for event in refine.survey.events
        if isinstance(event, DecisionRejected)
    }
    assert str(rejections[other.seq]).startswith("ana@example.com decided otherwise (the handling")
    assert str(rejections[same]).startswith("ana@example.com decided the same (the handling")
    # A proposal on another channel stays open.
    assert refine.state.decisions[linked].status is DecisionStatus.PROPOSED
    # A person's change closes a proposal made after the last decision.
    late = refine.record(
        DecisionProposed(actor=sessions.SURVEY_ACTOR, subject=column, choice=FAKE_EMAIL)
    )
    choose(client, str(column), {"channel": "handling", "method": "keep_real"})
    assert refine.state.decisions[late.seq].status is DecisionStatus.REJECTED
    same_on_replay(refine)


def test_accepting_a_proposal_over_the_current_decision_replaces_it(
    client: httpx.Client, refine: Refine
) -> None:
    choose(client, EMAIL, NULL)
    nulled = refine.state.decision(column(EMAIL), Channel.HANDLING)
    assert nulled is not None
    first = propose(client, EMAIL, NULL)
    request = Propose(
        subject=column(EMAIL),
        choice=HandlingChoice.model_validate_json(json.dumps(FAKE)),
        reasoning="the code mails it",
        rests_on=(first,),
        if_version=refine.version(column(EMAIL)),
    )
    proposal = refine.propose(MAPPER, request).event.seq
    accepted = call(client, f"/decisions/{proposal}/accept", EMAIL)
    assert types(accepted)[:3] == ["decision.proposed", "decision.superseded", "decision.accepted"]
    now = refine.state.decision(column(EMAIL), Channel.HANDLING)
    assert now is not None
    assert (now.choice, now.rests_on) == (
        HandlingChoice.model_validate_json(json.dumps(FAKE)),
        (first,),
    )
    assert now.reasoning == "the code mails it"
    assert refine.state.decisions[nulled.id].status is DecisionStatus.SUPERSEDED
    # Accepting it decided the channel, so the proposal is closed.
    assert refine.state.decisions[proposal].status is DecisionStatus.REJECTED
    # It is one change, and undoing it puts the old decision back.
    (made,) = [c for c in changes(client) if c["decision"].value == now.id]
    assert made["replaced"]["decision"].value == nulled.id
    undo(client, made["id"].n, EMAIL)
    back = refine.state.decision(column(EMAIL), Channel.HANDLING)
    assert back is not None
    assert back.id == nulled.id
    same_on_replay(refine)
