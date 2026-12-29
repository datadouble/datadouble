# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Work claims: who is working on which subject, kept in memory and shown to everyone."""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from test_survey_budgets import START, ByHeader, Clock
from test_survey_inquiries import Source
from test_survey_serve import read_frames, served
from test_survey_session import NEW, Rows

from datadouble.names import ColumnName
from datadouble.survey.claims import TTL, ClaimedError, Claims, within
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.model import Actor, ActorKind, KeyContext
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import (
    Caller,
    ClaimSubject,
    ClosedError,
    Note,
    NotFoundError,
    Propose,
    Refine,
    ReleaseClaim,
)
from datadouble.survey.state import RefusedError

ANA = Actor(id="ana@example.com", kind=ActorKind.HUMAN)
MAPPER = Actor(
    id="mapper", kind=ActorKind.AGENT, model="claude-opus-5-5", sponsor="ana@example.com"
)
SCOUT = Actor(id="scout", kind=ActorKind.AGENT, model="claude-opus-5-5", sponsor="ana@example.com")
CONTACTS = TableKey(("crm", "contacts"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
LEADS = TableKey(("crm", "leads"))
PAYLOAD = ColumnKey(LEADS, ColumnName("payload"))


def test_a_claim_keeps_others_off_its_subject_and_everything_around_it() -> None:
    clock = Clock()
    claims = Claims(clock)
    made = claims.claim(MAPPER, CONTACTS, "mapping the contacts")
    assert made.expires == clock.at + TTL
    for key in (CONTACTS, EMAIL):
        with pytest.raises(ClaimedError) as raised:
            claims.claim(SCOUT, key, None)
        assert raised.value.claim == made
        assert str(raised.value) == (
            "mapper claimed crm.contacts at 2026-12-12T09:00:00+00:00, and the claim holds"
            " until 2026-12-12T09:30:00+00:00 unless they release it; work on something else,"
            " or ask them"
        )
    # A claim on a column keeps others off its table too.
    claims.claim(SCOUT, PAYLOAD, None)
    with pytest.raises(ClaimedError):
        claims.claim(MAPPER, LEADS, None)
    assert [claim.subject for claim in claims.live()] == [CONTACTS, PAYLOAD]


def test_claiming_again_renews_and_a_wider_claim_takes_in_the_claimants_own() -> None:
    clock = Clock()
    claims = Claims(clock)
    claims.claim(MAPPER, EMAIL, "the email column")
    clock.advance(minutes=20)
    again = claims.claim(MAPPER, EMAIL, None)
    assert (again.at, again.renewed, again.note) == (START, clock.at, "the email column")
    wider = claims.claim(MAPPER, CONTACTS, "the whole table")
    assert [claim.subject for claim in claims.live()] == [CONTACTS]
    assert claims.holding(EMAIL) == wider
    assert claims.holding(LEADS) is None


def test_a_claim_expires_unless_its_claimant_keeps_working() -> None:
    clock = Clock()
    claims = Claims(clock)
    claims.claim(MAPPER, CONTACTS, None)
    claims.claim(SCOUT, LEADS, None)
    clock.advance(minutes=25)
    # Work inside the subject renews the claimant's claim; someone else's work doesn't.
    assert claims.touch(MAPPER, EMAIL)
    assert not claims.touch(MAPPER, LEADS)
    assert not claims.touch(SCOUT, EMAIL)
    clock.advance(minutes=10)
    assert [claim.actor.id for claim in claims.live()] == ["mapper"]
    clock.advance(minutes=25)
    assert claims.live() == []
    # An expired claim is no obstacle.
    claims.claim(SCOUT, CONTACTS, None)


def test_a_claim_is_released_by_its_claimant_or_the_owner() -> None:
    claims = Claims(Clock())
    claims.claim(MAPPER, CONTACTS, None)
    with pytest.raises(RefusedError, match=r"mapper holds the claim on crm\.contacts"):
        claims.release(SCOUT, CONTACTS)
    assert claims.release(SCOUT, CONTACTS, anyone=True).actor == MAPPER
    with pytest.raises(LookupError, match=r"nobody holds a claim on crm\.contacts"):
        claims.release(MAPPER, CONTACTS)
    claims.claim(MAPPER, CONTACTS, None)
    assert claims.release(MAPPER, CONTACTS).subject == CONTACTS


def test_within_follows_a_key_up_to_its_table() -> None:
    assert within(EMAIL, CONTACTS)
    assert within(CONTACTS, CONTACTS)
    assert not within(CONTACTS, EMAIL)


# In the session


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    started.claims.now = clock = Clock()
    started.ledger.now = clock
    yield started
    started.stop()


def _clock(refine: Refine) -> Clock:
    clock = refine.claims.now
    assert isinstance(clock, Clock)
    return clock


def _claim(subject: str, note: str | None = None) -> ClaimSubject:
    body = {"subject": subject} if note is None else {"subject": subject, "note": note}
    return ClaimSubject.model_validate_json(json.dumps(body), context=KeyContext(2))


def test_the_claimants_writes_renew_the_claim(refine: Refine) -> None:
    refine.claim(Caller(MAPPER), _claim("crm.contacts", "mapping"))
    _clock(refine).advance(minutes=25)
    proposal = Propose.model_validate_json(
        json.dumps(
            {
                "subject": "crm.contacts.email",
                "choice": {"channel": "handling", "method": "fake", "rule": {"faker": "email"}},
                "reasoning": "r",
                "if_version": 0,
            }
        ),
        context=KeyContext(2),
    )
    refine.propose(Caller(MAPPER), proposal)
    (claim,) = refine.claims.live()
    assert claim.renewed == _clock(refine).at
    with pytest.raises(NotFoundError, match=r"nobody holds a claim on crm\.leads"):
        refine.release(
            Caller(MAPPER),
            ReleaseClaim.model_validate_json('{"subject": "crm.leads"}', context=KeyContext(2)),
        )
    refine.close(Caller(ANA), Note(reasoning="done", if_version=refine.version(None)))
    with pytest.raises(ClosedError):
        refine.claim(Caller(MAPPER), _claim("crm.leads"))


def test_a_restart_forgets_every_claim(tmp_path: Path) -> None:
    state = tmp_path / "state"
    first = Refine.start(state, NEW, Rows(Source()))
    first.claim(Caller(MAPPER), _claim("crm.contacts"))
    first.stop()
    second = Refine.start(state, NEW, Rows(Source()))
    try:
        assert second.claims.live() == []
    finally:
        second.stop()


# Over the API


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, ByHeader(refine))) as found:
        yield found


def _as(agent: str) -> dict[str, str]:
    return {"X-Agent": agent}


def test_claims_are_made_refused_shown_and_released_over_the_api(client: httpx.Client) -> None:
    made = client.post(
        "/claims", json={"subject": "crm.contacts", "note": "mapping"}, headers=_as("mapper")
    )
    assert made.status_code == 200, made.text
    claim = made.json()["claim"]
    assert claim == {
        "subject": "crm.contacts",
        "actor": {
            "id": "mapper",
            "kind": "agent",
            "model": "claude-opus-5-5",
            "sponsor": "ana@example.com",
        },
        "note": "mapping",
        "claimed_at": "2026-12-12T09:00:00+00:00",
        "renewed_at": "2026-12-12T09:00:00+00:00",
        "expires_at": "2026-12-12T09:30:00+00:00",
    }
    # A second agent asking for the subject, or a column in it, learns who holds it and until when.
    refused = client.post("/claims", json={"subject": "crm.contacts.email"}, headers=_as("scout"))
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "claimed"
    assert refused.json()["claim"] == claim
    assert client.get("/claims").json() == {"claims": [claim]}
    assert client.get("/survey").json()["claims"] == [claim]
    # A subject shows the claim that holds it, whether or not it has history of its own.
    for subject in ("crm.leads", "crm.contacts.email"):
        body = {"subject": subject, "question": "Who reads it?", "reasoning": "r", "if_version": 0}
        assert client.post("/questions", json=body).status_code == 200
    assert client.get("/subjects/crm.contacts.email").json()["claim"] == claim
    assert client.get("/subjects/crm.contacts").json()["claim"] == claim
    assert client.get("/subjects/crm.leads").json()["claim"] is None
    # Only the claimant, or the owner, releases a claim.
    other = client.post("/claims/release", json={"subject": "crm.contacts"}, headers=_as("scout"))
    assert other.status_code == 422, other.text
    released = client.post("/claims/release", json={"subject": "crm.contacts"})
    assert released.status_code == 200, released.text
    assert released.json()["released"] == claim
    gone = client.post("/claims/release", json={"subject": "crm.contacts"})
    assert gone.status_code == 404, gone.text


def test_the_event_stream_sends_claims_when_they_change(refine: Refine) -> None:
    with (
        served(application(refine, AsOwner(refine))) as client,
        client.stream("GET", "/events/stream", params={"since": 1}) as response,
    ):
        lines = response.iter_lines()
        refine.claim(Caller(MAPPER), _claim("crm.contacts"))
        (frame,) = read_frames(lines, 1)
        assert frame["event"] == "claims"
        assert "id" not in frame
        (claim,) = json.loads(frame["data"])["claims"]
        assert claim["subject"] == "crm.contacts"
        # An expiry is a change too: the stream sees it within a second.
        _clock(refine).advance(minutes=31)
        (expired,) = read_frames(lines, 1)
        assert json.loads(expired["data"]) == {"claims": []}


def test_the_event_stream_says_when_the_survey_is_pulled(refine: Refine) -> None:
    with (
        served(application(refine, AsOwner(refine))) as client,
        client.stream("GET", "/events/stream", params={"since": 1}) as response,
    ):
        lines = response.iter_lines()
        refine.pull(Caller(refine.owner))  # only a recorded pull counts
        refine.pull(Caller(refine.owner), record=True)
        (frame,) = read_frames(lines, 1)
        assert frame["event"] == "pulled"
        assert "id" not in frame
        assert json.loads(frame["data"])["pulled"]["by"] == refine.owner.id
        with client.stream("GET", "/events/stream", params={"since": 1}) as late:
            (first,) = read_frames(late.iter_lines(), 1)
        assert first == frame  # a stream opened after the pull starts with it
