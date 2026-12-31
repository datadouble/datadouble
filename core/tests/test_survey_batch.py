# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Accepting what waits inside a table, schema or database at once: a batch."""

import dataclasses
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue
from starlette.requests import Request
from test_survey_changes import (
    R,
    call,
    changes,
    choose,
    read,
    review,
    same_on_replay,
    undo,
    v,
)
from test_survey_mcp import AGENT, Tool, drive, tool_object
from test_survey_policies import adopt, judged
from test_survey_pull import running
from test_survey_serve import served
from test_survey_session import ANA, BEN, FAKE_EMAIL, MAPPER, NEW, NULLED, Rows

from datadouble.classify import Judged
from datadouble.names import ColumnName
from datadouble.spec import ShortenOptions, ShortenRule
from datadouble.survey import batch as batching
from datadouble.survey.access import Grant
from datadouble.survey.keys import ColumnKey, PathKey, PolicyKey, SubjectKey, TableKey
from datadouble.survey.log import replay
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    Choice,
    DecisionAccepted,
    DecisionFlaggedStale,
    DecisionProposed,
    DecisionStatus,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    FactObserved,
    HandlingChoice,
    Method,
    PolicyChoice,
    RelationsChoice,
    Role,
    Selector,
    ShapeFact,
    VerdictFact,
)
from datadouble.survey.pull import Session
from datadouble.survey.serve import AsOwner, Listening, Reach, application, state_document
from datadouble.survey.session import (
    ACTOR,
    AcceptBatch,
    AddPattern,
    Ask,
    Caller,
    ClosedError,
    GrantRole,
    Lock,
    Propose,
    Refine,
)
from datadouble.survey.state import DecisionRecord, Review

CONTACTS = TableKey(("crm", "contacts"))
LEADS = TableKey(("crm", "leads"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
NAME = ColumnKey(CONTACTS, ColumnName("name"))
PHONE = ColumnKey(CONTACTS, ColumnName("phone"))
NOTES = ColumnKey(CONTACTS, ColumnName("notes"))
SOURCE = ColumnKey(LEADS, ColumnName("source"))
KEEP_REAL = HandlingChoice(method=Method.KEEP_REAL)
PUBLIC = HandlingChoice(method=Method.PUBLIC_DATA)
CUT = HandlingChoice(method=Method.SHORTEN, rule=ShortenRule(shorten=ShortenOptions(characters=80)))
KEEP = DispositionChoice(disposition=Disposition.KEEP)
REVIEWER = Caller(
    Actor(id="reviewer", kind=ActorKind.AGENT, model="claude-opus", sponsor="ana@example.com")
)


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows())
    yield started
    started.stop()


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, AsOwner(refine))) as found:
        yield found


def session_accepts(refine: Refine, key: SubjectKey, choice: Choice) -> int:
    """A decision the session proposed and accepted itself, which no person has looked at."""
    proposed = refine.record(
        DecisionProposed(actor=ACTOR, subject=key, choice=choice, reasoning="the judge says so")
    )
    refine.record(DecisionAccepted(actor=ACTOR, subject=key, decision=proposed.seq))
    return proposed.seq


def proposes(refine: Refine, caller: Caller, key: SubjectKey, choice: Choice) -> int:
    request = Propose(subject=key, choice=choice, reasoning="r", if_version=refine.version(key))
    return refine.propose(caller, request).event.seq


def verdict(refine: Refine, key: SubjectKey, kind: Judged) -> int:
    fact = VerdictFact(kind=kind, confidence=0.9, agreed=1, calls=1, model="judge")
    return refine.record(FactObserved(actor=ACTOR, subject=key, fact=fact)).seq


def asks(refine: Refine, key: SubjectKey) -> None:
    request = Ask(
        subject=key, question="What is it?", reasoning="r", if_version=refine.version(key)
    )
    refine.ask(ANA, request)


def seed(refine: Refine) -> dict[str, int]:
    """A survey with something of every kind waiting in database crm."""
    return {
        "email": session_accepts(refine, EMAIL, FAKE_EMAIL),
        "name": proposes(refine, MAPPER, NAME, NULLED),
        "phone": verdict(refine, PHONE, Judged.NONE),
        "notes": verdict(refine, NOTES, Judged.EMAIL),
        "source": refine.record(
            FactObserved(actor=ACTOR, subject=SOURCE, fact=ShapeFact(sampled=1, nulls=0))
        ).seq,
    }


def owner_of(where: Listening) -> httpx.Client:
    """A client that acts as the session's owner, with the token its start printed."""
    assert where.owner_url is not None
    secret = where.owner_url.partition("?token=")[2]
    return httpx.Client(
        base_url=where.url, headers={"Authorization": f"Bearer {secret}"}, timeout=10
    )


def binding(record: DecisionRecord) -> bool:
    """Whether a decision is a person's, read afresh after a write changed it."""
    return record.binding


def accept(client: httpx.Client, status: int = 200, **body: JsonValue) -> R:
    response = client.post("/accept", json=body)
    assert response.status_code == status, response.text
    return R(response.json())


def subjects(side: R) -> list[tuple[object, object]]:
    return [(item["subject"].value, item["action"].value) for item in side["items"]]


def skipped(plan: R) -> list[tuple[object, object]]:
    return [(skip["subject"].value, skip["why"].value) for skip in plan["skipped"]]


def test_a_batch_accepts_and_confirms_what_waits_in_a_database(
    client: httpx.Client, refine: Refine
) -> None:
    seeded = seed(refine)
    asks(refine, SOURCE)
    preview = accept(client, scope="crm", dry_run=True)
    plan = preview["plan"]
    assert preview["dry_run"].value is True
    assert v(plan["level"], plan["confirm"], plan["filter"]) == ("database", "crm", None)
    assert subjects(plan["proposals"]) == [(str(NAME), "accept")]
    assert plan["proposals"]["kinds"] == {"handling/null": 1}
    assert subjects(plan["unreviewed"]) == [
        ("crm.contacts", "keep"),
        (str(EMAIL), "confirm"),
        (str(PHONE), "keep"),
        ("crm.leads", "keep"),
    ]
    assert plan["unreviewed"]["kinds"] == {
        "disposition/keep": 2,
        "handling/fake": 1,
        "handling/keep_real": 1,
    }
    assert v(plan["unreviewed"]["count"], plan["unreviewed"]["keeps_real"]) == (4, 1)
    assert skipped(plan) == [(str(NOTES), "needs_handling"), (str(SOURCE), "question")]
    assert "the judge read it as email" in plan["skipped"][0]["reason"]
    # Nothing is written by a preview.
    assert refine.state.seq == plan["seq"]
    # A database needs its name typed, and something to accept.
    refused = accept(client, 422, scope="crm", proposals=True)
    assert "type its name, crm, as confirm" in refused["message"]
    accept(client, 422, scope="crm", proposals=True, confirm="shop")
    nothing = accept(client, 422, scope="crm", confirm="crm")
    assert nothing["message"] == "say what to accept: proposals, unreviewed decisions, or both"
    written = accept(
        client,
        scope="crm",
        proposals=True,
        unreviewed=True,
        confirm="crm",
        reasoning="read the pass",
        digest=plan["digest"].s,
    )
    first = written["change"].n
    events = [written["event"], *written["also"]]
    assert [event["type"].value for event in events] == [
        "decision.accepted",
        "decision.proposed",
        "decision.accepted",
        "decision.confirmed",
        "decision.proposed",
        "decision.accepted",
        "decision.proposed",
        "decision.accepted",
    ]
    for event in events:
        assert event["batch"] == {"first": first, "scope": "crm"}
        assert event["actor"]["id"] == ANA.actor.id
        assert event["reasoning"] == "read the pass"
    state = refine.state
    assert state.decisions[seeded["name"]].decided_by == ANA.actor
    email = state.decisions[seeded["email"]]
    assert (email.review, email.decided_by) == (Review.REVIEWED, ACTOR)
    phone = state.decision(PHONE, Channel.HANDLING)
    assert phone is not None
    assert phone.choice == KEEP_REAL
    assert read(client, f"/subjects/{EMAIL}")["unreviewed"] == []
    # Changes shows the batch as one entry, and its undo takes all of it back.
    (change,) = changes(client)
    assert v(change["kind"], change["subject"], change["before"]) == ("batch", "crm", "waiting")
    batch = change["batch"]
    assert v(batch["accepted"], batch["confirmed"], batch["kept"]) == (1, 1, 3)
    assert batch["items"][0]["subject"] == str(NAME)
    assert change["can_undo"].value is True
    undone = undo(client, first, "crm")
    assert [event["type"].value for event in [undone["event"], *undone["also"]]] == [
        "decision.reopened",
        "decision.superseded",
        "decision.unconfirmed",
        "decision.superseded",
        "decision.superseded",
    ]
    assert all(event["undoes"] == first for event in [undone["event"], *undone["also"]])
    assert state.decisions[seeded["email"]].review is Review.UNREVIEWED
    assert state.decision(PHONE, Channel.HANDLING) is None
    assert state.decision(NAME, Channel.HANDLING) is None
    # The proposal it accepted waits again, as it did before the batch.
    assert state.decisions[seeded["name"]].status is DecisionStatus.PROPOSED
    (change,) = changes(client)
    assert change["why_not"] == "it was already undone"
    same_on_replay(refine)


def test_a_table_or_a_name_filter_narrows_a_batch(client: httpx.Client, refine: Refine) -> None:
    seed(refine)
    table = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert v(table["level"], table["confirm"]) == ("table", None)
    assert [s for s, _ in subjects(table["unreviewed"])] == ["crm.contacts", str(EMAIL), str(PHONE)]
    filtered = accept(client, scope="crm.contacts", filter="*email*", dry_run=True)["plan"]
    assert filtered["filter"] == "*email*"
    assert subjects(filtered["unreviewed"]) == [(str(EMAIL), "confirm")]
    assert filtered["proposals"]["count"] == 0
    # A blank filter is no filter.
    blank = accept(client, scope="crm.contacts", filter=" ", dry_run=True)["plan"]
    assert blank["filter"].value is None
    # Only what was ticked is written: here the proposals, without typing a name.
    written = accept(client, scope="crm.contacts", proposals=True)
    assert [written["event"]["type"].value, *(e["type"].value for e in written["also"])] == [
        "decision.accepted"
    ]
    nothing = accept(client, 422, scope="crm.contacts", proposals=True)
    assert nothing["message"] == "nothing inside crm.contacts waits as proposals a batch accepts"
    filtered = accept(client, scope="crm.contacts", unreviewed=True, filter="email")
    assert filtered["event"]["batch"]["filter"] == "email"


def test_a_glob_that_reaches_a_whole_database_needs_its_name(
    client: httpx.Client, refine: Refine
) -> None:
    seed(refine)
    verdict(refine, ColumnKey(TableKey(("shop", "orders")), ColumnName("note")), Judged.NONE)
    plan = accept(client, scope="crm.*", dry_run=True)["plan"]
    assert v(plan["level"], plan["confirm"]) == ("database", "crm")
    one = accept(client, scope="crm.lead*", dry_run=True)["plan"]
    assert v(one["level"], one["confirm"]) == ("schema", None)
    wide = accept(client, 422, scope="*", dry_run=True)
    assert wide["message"] == (
        "* reaches more than one database (crm, shop); a batch accepts within one database,"
        " so narrow it"
    )


def test_schemas_set_the_levels_of_a_three_part_survey(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", dataclasses.replace(NEW, table_parts=3), Rows())
    try:
        for table in ("contacts", "leads"):
            key = ColumnKey(TableKey(("crm", "public", table)), ColumnName("id"))
            verdict(refine, key, Judged.NONE)
        verdict(refine, ColumnKey(TableKey(("crm", "audit", "log")), ColumnName("id")), Judged.NONE)

        def level(scope: str) -> tuple[str, str | None]:
            asked = AcceptBatch(scope=scope, dry_run=True)
            found = refine.accept_batch(ANA, asked).plan
            return found.level, found.name

        assert level("crm") == ("database", "crm")
        assert level("crm.public") == ("schema", None)
        assert level("crm.public.*") == ("schema", None)
        assert level("crm.public.contacts") == ("table", None)
        assert level("crm.public.contacts.id") == ("table", None)
        assert level("crm.*") == ("database", "crm")
    finally:
        refine.stop()


def test_a_survey_of_one_part_names_types_the_pipeline(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", dataclasses.replace(NEW, table_parts=1), Rows())
    try:
        for table in ("contacts", "leads"):
            verdict(refine, ColumnKey(TableKey((table,)), ColumnName("id")), Judged.NONE)
        found = refine.accept_batch(ANA, AcceptBatch(scope="*", dry_run=True)).plan
        assert (found.level, found.name) == ("database", "crm")
        found = refine.accept_batch(ANA, AcceptBatch(scope="contacts", dry_run=True)).plan
        assert (found.level, found.name) == ("table", None)
    finally:
        refine.stop()


def test_a_batch_skips_what_it_mustn_t_decide(client: httpx.Client, refine: Refine) -> None:
    # A stale decision: one the session accepted, resting on a fact that changed.
    fact = refine.record(
        FactObserved(actor=ACTOR, subject=EMAIL, fact=ShapeFact(sampled=1, nulls=0))
    ).seq
    proposed = refine.record(
        DecisionProposed(
            actor=ACTOR, subject=EMAIL, choice=FAKE_EMAIL, rests_on=(fact,), reasoning="r"
        )
    )
    refine.record(DecisionAccepted(actor=ACTOR, subject=EMAIL, decision=proposed.seq))
    refine.record(
        DecisionFlaggedStale(
            actor=ACTOR, subject=EMAIL, decision=proposed.seq, cause=fact, reasoning="r"
        )
    )
    # Two proposals compete for one column.
    proposes(refine, MAPPER, NAME, NULLED)
    proposes(refine, REVIEWER, NAME, KEEP_REAL)
    # A proposal over a person's decision.
    phone = ColumnKey(CONTACTS, ColumnName("phone"))
    call(
        client,
        "/changes",
        str(phone),
        subject=str(phone),
        choice={"channel": "handling", "method": "keep_real"},
    )
    proposes(refine, MAPPER, phone, NULLED)
    # A public_data proposal, which needs a reason to accept.
    city = ColumnKey(CONTACTS, ColumnName("city"))
    proposes(refine, MAPPER, city, PUBLIC.model_copy())
    # A keep a table pattern overrides.
    refine.add_pattern(
        ANA,
        AddPattern(glob="tmp_*", disposition=Disposition.EXCLUDE, if_version=0, reasoning="r"),
    )
    temp = TableKey(("crm", "tmp_log"))
    proposes(refine, MAPPER, temp, KEEP)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert skipped(plan) == [
        (str(city), "needs_reason"),
        (str(EMAIL), "stale"),
        (str(NAME), "competing"),
        (str(phone), "decided"),
    ]
    assert (
        plan["skipped"][2]["reason"] == "2 proposals compete for its handling; pick one on its own"
    )
    reasoned = accept(client, scope="crm.contacts", reasoning="published", dry_run=True)["plan"]
    assert subjects(reasoned["proposals"]) == [(str(city), "accept")]
    assert reasoned["proposals"]["keeps_real"] == 1
    tmp = accept(client, scope=str(temp), dry_run=True)["plan"]
    assert skipped(tmp) == [(str(temp), "refused")]
    assert "table pattern pattern/tmp_* would exclude" in tmp["skipped"][0]["reason"]


def test_a_batch_leaves_alone_what_the_caller_doesn_t_decide_or_a_lock_holds(
    refine: Refine,
) -> None:
    proposes(refine, MAPPER, NAME, NULLED)
    proposes(refine, MAPPER, SOURCE, NULLED)
    proposes(refine, MAPPER, EMAIL, FAKE_EMAIL)
    verdict(refine, PHONE, Judged.NONE)
    refine.lock(ANA, Lock(subject=PHONE, reasoning="settled", if_version=refine.version(PHONE)))
    survey = refine.version(None)
    refine.grant_role(
        ANA,
        GrantRole(
            holder="ben",
            role=Role.DECIDER,
            within=("crm.contacts",),
            reasoning="r",
            if_version=survey,
        ),
    )
    refine.lock(ANA, Lock(subject=EMAIL, reasoning="settled", if_version=refine.version(EMAIL)))

    def as_ben(request: Request) -> Grant:
        del request
        return Grant(BEN, Role.CONTRIBUTOR)

    with served(application(refine, as_ben)) as ben:
        plan = accept(ben, scope="crm", dry_run=True)["plan"]
        assert subjects(plan["proposals"]) == [(str(NAME), "accept")]
        assert skipped(plan) == [
            (str(EMAIL), "locked"),
            (str(PHONE), "locked"),
            ("crm.leads", "no_grant"),
            (str(SOURCE), "no_grant"),
        ]
        assert plan["skipped"][2]["reason"] == "ben doesn't decide here"
        assert "holds its handling as it is" in plan["skipped"][0]["reason"]


def test_only_a_person_accepts_a_batch(refine: Refine) -> None:
    proposes(refine, MAPPER, NAME, NULLED)

    def as_agent(request: Request) -> Grant:
        del request
        return Grant(MAPPER, Role.CONTRIBUTOR)

    with served(application(refine, as_agent)) as agent:
        # An agent previews what a person who decides would accept.
        plan = accept(agent, scope="crm.contacts", dry_run=True)["plan"]
        assert subjects(plan["proposals"]) == [(str(NAME), "accept")]
        refused = accept(agent, 403, scope="crm.contacts", proposals=True)
        assert refused["message"] == (
            "mapper may only preview a batch (dry_run); agents propose, and people accept"
        )


def test_a_batch_is_refused_when_what_it_would_write_changed_after_the_preview(
    client: httpx.Client, refine: Refine
) -> None:
    proposes(refine, MAPPER, NAME, NULLED)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    proposes(refine, MAPPER, EMAIL, FAKE_EMAIL)
    refused = accept(client, 422, scope="crm.contacts", proposals=True, digest=plan["digest"].s)
    assert refused["message"] == (
        "what a batch would write in crm.contacts is no longer what your preview showed;"
        " something changed since, so preview the batch again"
    )
    accept(client, scope="crm.contacts", proposals=True)


def test_a_batch_is_refused_when_a_subject_waits_without_its_own_version_moving(
    client: httpx.Client, refine: Refine
) -> None:
    verdict(refine, PHONE, Judged.NONE)
    excluded: dict[str, JsonValue] = {"channel": "disposition", "disposition": "exclude"}
    choose(client, str(CONTACTS), excluded)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert plan["unreviewed"]["count"] == 0
    # Someone sets the table back to being kept: its phone column now waits for a keep,
    # though nothing on the column itself moved.
    (change,) = changes(client)
    undo(client, change["id"].n, str(CONTACTS))
    version = refine.version(PHONE)
    again = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert subjects(again["unreviewed"]) == [(str(CONTACTS), "keep"), (str(PHONE), "keep")]
    assert again["digest"] != plan["digest"]
    accept(client, 422, scope="crm.contacts", unreviewed=True, digest=plan["digest"].s)
    assert refine.version(PHONE) == version
    accept(client, scope="crm.contacts", unreviewed=True, digest=again["digest"].s)


def test_a_batch_keep_rests_on_the_verdict_it_follows(client: httpx.Client, refine: Refine) -> None:
    read = verdict(refine, PHONE, Judged.NONE)
    accept(client, scope="crm.contacts", unreviewed=True)
    kept = refine.state.decision(PHONE, Channel.HANDLING)
    assert kept is not None
    assert kept.rests_on == (read,)
    # A newer verdict makes the keep stale, as it does a keep a person chose on their own.
    judged(refine, PHONE, Judged.EMAIL)
    assert kept.stale == (read,)


def test_a_policy_may_still_decide_what_a_batch_kept(client: httpx.Client, refine: Refine) -> None:
    verdict(refine, PHONE, Judged.NONE)
    session_accepts(refine, EMAIL, KEEP_REAL)
    session_accepts(refine, NAME, NULLED)
    accept(client, scope="crm.contacts", unreviewed=True)
    state = refine.state
    records = {
        key: state.decision(key, channel)
        for key, channel in (
            (CONTACTS, Channel.DISPOSITION),
            (PHONE, Channel.HANDLING),
            (EMAIL, Channel.HANDLING),
            (NAME, Channel.HANDLING),
        )
    }
    # A keep a batch confirmed or chose is the silence a policy decides; any other choice binds.
    assert {str(key): binding(record) for key, record in records.items() if record} == {
        str(CONTACTS): False,
        str(PHONE): False,
        str(EMAIL): False,
        str(NAME): True,
    }
    policy = PolicyKey("nulled")
    nulls = PolicyChoice(
        statement="Phones and emails are nulled.",
        selector=Selector(columns=("phone", "email")),
        decides=NULLED,
    )
    adopt(refine, policy, nulls)
    for key in (PHONE, EMAIL):
        decided = state.decision(key, Channel.HANDLING)
        assert decided is not None
        assert decided.policy == policy
    # A person's own confirmation of a keep still binds it.
    single = session_accepts(refine, SOURCE, KEEP_REAL)
    call(client, f"/decisions/{single}/confirm", str(SOURCE))
    assert binding(state.decisions[single])


def test_a_batch_takes_only_what_the_view_shows(client: httpx.Client, refine: Refine) -> None:
    seed(refine)
    shown = accept(client, scope="crm", show=["proposed"], dry_run=True)["plan"]
    assert subjects(shown["proposals"]) == [(str(NAME), "accept")]
    assert v(shown["unreviewed"]["count"], shown["skipped"]) == (0, [])
    # A table with no history of its own didn't change since the session opened.
    since = accept(client, scope="crm", changed="session", dry_run=True)["plan"]
    assert str(CONTACTS) not in [subject for subject, _ in subjects(since["unreviewed"])]
    assert (str(EMAIL), "confirm") in subjects(since["unreviewed"])
    # Before any pull, everything with history changed since the last one.
    unpulled = accept(client, scope="crm", changed="pull", dry_run=True)["plan"]
    assert subjects(unpulled["unreviewed"]) == subjects(since["unreviewed"])
    refine.pull(ANA, record=True)
    session_accepts(refine, NOTES, KEEP_REAL)
    pulled = accept(client, scope="crm", changed="pull", dry_run=True)["plan"]
    assert subjects(pulled["unreviewed"]) == [(str(NOTES), "confirm")]
    assert pulled["proposals"]["count"] == 0
    accept(client, 422, scope="crm", show=["nothing"], dry_run=True)


def test_a_closed_session_writes_no_batch(refine: Refine) -> None:
    proposes(refine, MAPPER, NAME, NULLED)
    refine.stop()
    asked = AcceptBatch(scope="crm.contacts", proposals=True)
    assert refine.accept_batch(ANA, AcceptBatch(scope="crm.contacts", dry_run=True)).written is None
    with pytest.raises(ClosedError, match="the session is closed"):
        refine.accept_batch(ANA, asked)


def test_a_batch_can_t_be_undone_once_something_in_it_moved_on(
    client: httpx.Client, refine: Refine
) -> None:
    seeded = seed(refine)
    written = accept(client, scope="crm.contacts", proposals=True, unreviewed=True)
    first = written["change"].n
    # A later change on one of its subjects is undone first.
    later = call(
        client,
        "/changes",
        str(PHONE),
        subject=str(PHONE),
        choice={"channel": "handling", "method": "null", "rule": {"null": {}}},
    )
    (_, batch) = changes(client)
    assert batch["why_not"].s.startswith(f"a later change on {PHONE} handling, by ana@example.com")
    undo(client, later["event"]["seq"].n, str(PHONE))
    # The session moving a decision on keeps it from being undone too.
    refine.record(
        DecisionSuperseded(actor=ACTOR, subject=NAME, decision=seeded["name"], reasoning="r")
    )
    batch = next(each for each in changes(client) if each["kind"] == "batch")
    assert (
        batch["why_not"]
        == f"on {NAME}, since then, the decision it made is superseded, not current"
    )
    refused = undo(client, first, "crm", 422)
    assert "the change can't be undone: on crm.contacts.name" in refused["message"]


def test_a_confirmation_undone_after_the_decision_was_accepted_again(
    client: httpx.Client, refine: Refine
) -> None:
    fact = refine.record(
        FactObserved(actor=ACTOR, subject=EMAIL, fact=ShapeFact(sampled=1, nulls=0))
    ).seq
    email = refine.record(
        DecisionProposed(
            actor=ACTOR, subject=EMAIL, choice=FAKE_EMAIL, rests_on=(fact,), reasoning="r"
        )
    ).seq
    refine.record(DecisionAccepted(actor=ACTOR, subject=EMAIL, decision=email))
    first = accept(client, scope=str(EMAIL), unreviewed=True)["change"].n
    assert refine.state.decisions[email].review is Review.REVIEWED
    # A stale flag, and the session's acceptance again, make it the session's once more.
    refine.record(
        DecisionFlaggedStale(actor=ACTOR, subject=EMAIL, decision=email, cause=fact, reasoning="r")
    )
    refine.record(DecisionAccepted(actor=ACTOR, subject=EMAIL, decision=email))
    (change,) = changes(client)
    assert change["why_not"] == f"on {EMAIL}, since then, the decision it made was accepted again"
    assert undo(client, first, "crm", 422)["error"] == "refused"


def test_a_person_confirms_a_decision_the_session_accepted_on_its_own(
    client: httpx.Client, refine: Refine
) -> None:
    email = session_accepts(refine, EMAIL, FAKE_EMAIL)
    record = refine.state.decisions[email]
    assert not binding(record)
    confirmed = call(client, f"/decisions/{email}/confirm", str(EMAIL))
    assert confirmed["event"]["type"] == "decision.confirmed"
    assert "batch" not in json.dumps(confirmed["event"].value)
    assert review(record) is Review.REVIEWED
    # A person's confirmation makes it theirs: no policy replaces it.
    assert binding(record)
    (change,) = changes(client)
    assert v(change["kind"], change["before"]) == ("confirm", "unreviewed")
    undo(client, change["id"].n, str(EMAIL))
    assert review(record) is Review.UNREVIEWED
    # A person's own decision has nothing to confirm.
    mine = proposes(refine, ANA, NAME, NULLED)
    call(client, f"/decisions/{mine}/accept", str(NAME))
    refused = call(client, f"/decisions/{mine}/confirm", str(NAME), 422)
    assert "or one a session or an agent accepted" in refused["message"]
    same_on_replay(refine)


def test_a_json_path_waits_like_a_column(client: httpx.Client, refine: Refine) -> None:
    profile = ColumnKey(CONTACTS, ColumnName("profile"))
    city = PathKey(profile, "$.city")
    verdict(refine, city, Judged.NONE)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    # The column holds JSON paths, so its paths wait instead of it.
    assert subjects(plan["unreviewed"]) == [("crm.contacts", "keep"), (str(city), "keep")]
    call(
        client,
        "/changes",
        str(profile),
        subject=str(profile),
        choice={"channel": "handling", "method": "keep_real"},
    )
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert subjects(plan["unreviewed"]) == [("crm.contacts", "keep")]


def test_a_batch_gives_a_column_or_its_paths_a_rule_never_both(
    client: httpx.Client, refine: Refine
) -> None:
    profile = ColumnKey(CONTACTS, ColumnName("profile"))
    city = PathKey(profile, "$.city")
    phone = ColumnKey(CONTACTS, ColumnName("phone"))
    for key in (phone, profile, city):
        proposes(refine, MAPPER, key, NULLED)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert subjects(plan["proposals"]) == [(str(phone), "accept"), (str(profile), "accept")]
    reasons = [
        str(each["reason"].value) for each in plan["skipped"] if each["subject"] == str(city)
    ]
    assert reasons[0].startswith(f"the batch also gives {profile} a rule")


def test_a_batch_leaves_a_cut_alone_unless_the_judge_cleared_its_column(
    client: httpx.Client, refine: Refine
) -> None:
    """Shortened text is real text, so accepting everything at once must not wave it through."""
    phone = ColumnKey(CONTACTS, ColumnName("phone"))
    for key in (NAME, phone, NOTES):
        proposes(refine, MAPPER, key, CUT)
    verdict(refine, phone, Judged.FREE_TEXT)
    verdict(refine, NOTES, Judged.NONE)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert subjects(plan["proposals"]) == [(str(NOTES), "accept")]
    reasons = {str(each["subject"].value): each["reason"].value for each in plan["skipped"]}
    assert reasons[str(NAME)] == (
        "shortening it keeps real text, and nobody has judged it; decide it on its own"
    )
    assert reasons[str(phone)] == (
        "shortening it keeps real text, and the judge read it as free text; decide it on its own"
    )
    assert all(each["why"].value == "needs_handling" for each in plan["skipped"])
    # What it does accept, it counts among the columns that keep real values.
    assert plan["proposals"]["keeps_real"].value == 1


def shortened_profile(refine: Refine) -> tuple[ColumnKey, PathKey]:
    """A column the judge cleared, with a suggestion to shorten it, and a path inside it."""
    profile = ColumnKey(CONTACTS, ColumnName("profile"))
    verdict(refine, profile, Judged.NONE)
    proposes(refine, MAPPER, profile, CUT)
    return profile, PathKey(profile, "$.city")


def test_a_rule_for_a_path_goes_before_a_cut_on_its_column(
    client: httpx.Client, refine: Refine
) -> None:
    profile, city = shortened_profile(refine)
    verdict(refine, city, Judged.PERSON)
    proposes(refine, MAPPER, city, NULLED)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert subjects(plan["proposals"]) == [(str(city), "accept")]
    assert skipped(plan) == [(str(profile), "needs_handling")]
    (reason,) = [each["reason"].value for each in plan["skipped"]]
    assert reason == (
        "shortening it would leave no room for a rule at $.city, and it has one, or a"
        " suggestion of one; decide it on its own"
    )


@pytest.mark.parametrize(
    ("kind", "goes"),
    [
        (Judged.PERSON, False),
        (Judged.UNCLEAR, False),
        (Judged.USER_TEXT, False),
        (Judged.NONE, True),
    ],
)
def test_a_path_that_may_need_a_rule_holds_off_a_cut(
    client: httpx.Client, refine: Refine, kind: Judged, *, goes: bool
) -> None:
    profile, city = shortened_profile(refine)
    verdict(refine, city, kind)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert ((str(profile), "accept") in subjects(plan["proposals"])) is goes
    assert ((str(profile), "needs_handling") in skipped(plan)) is not goes


def test_a_path_a_person_keeps_real_leaves_room_for_a_cut(
    client: httpx.Client, refine: Refine
) -> None:
    profile, city = shortened_profile(refine)
    verdict(refine, city, Judged.PERSON)
    keep = {"channel": "handling", "method": "keep_real"}
    call(client, "/changes", str(city), subject=str(city), choice=keep)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert (str(profile), "accept") in subjects(plan["proposals"])


def test_a_batch_confirms_no_cut_it_would_not_accept(client: httpx.Client, refine: Refine) -> None:
    for key in (NAME, NOTES):
        session_accepts(refine, key, CUT)
    verdict(refine, NAME, Judged.PERSON)
    verdict(refine, NOTES, Judged.NONE)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert (str(NOTES), "confirm") in subjects(plan["unreviewed"])
    assert (str(NAME), "needs_handling") in skipped(plan)


def test_a_cut_a_batch_accepted_gives_way_to_a_policy_that_anonymizes(
    client: httpx.Client, refine: Refine
) -> None:
    verdict(refine, NOTES, Judged.NONE)
    proposes(refine, MAPPER, NOTES, CUT)
    accept(client, scope="crm.contacts", proposals=True)
    assert not binding(refine.state.decisions[refine.state.current[NOTES, Channel.HANDLING]])
    verdict(refine, NOTES, Judged.PERSON)
    nulls = PolicyChoice(
        statement="Personal text goes.",
        selector=Selector(verdicts=(Judged.PERSON,)),
        decides=NULLED,
    )
    adopt(refine, PolicyKey("nulled"), nulls)
    decided = refine.state.decision(NOTES, Channel.HANDLING)
    assert decided is not None
    assert decided.choice == NULLED


def test_a_path_in_a_shortened_column_still_waits(client: httpx.Client, refine: Refine) -> None:
    profile = ColumnKey(CONTACTS, ColumnName("profile"))
    city = PathKey(profile, "$.city")
    verdict(refine, city, Judged.PERSON)
    cut = CUT.model_dump(mode="json", exclude_none=True)
    call(client, "/changes", str(profile), subject=str(profile), choice=cut)
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert (str(city), "needs_handling") in skipped(plan)


def test_a_table_left_out_needs_no_handling_for_its_columns(
    client: httpx.Client, refine: Refine
) -> None:
    verdict(refine, PHONE, Judged.NONE)
    verdict(refine, SOURCE, Judged.PERSON)
    call(
        client,
        "/changes",
        "crm.contacts",
        subject="crm.contacts",
        choice={"channel": "disposition", "disposition": "exclude"},
    )
    refine.add_pattern(
        ANA, AddPattern(glob="lead*", disposition=Disposition.STRUCTURE_ONLY, if_version=0)
    )
    plan = accept(client, scope="crm", dry_run=True)["plan"]
    assert plan["unreviewed"]["count"] == 0
    assert plan["skipped"].value == []


def test_what_waits_in_an_excluded_table_counts_as_excluded(
    client: httpx.Client, refine: Refine
) -> None:
    seed(refine)
    session_accepts(refine, SOURCE, KEEP_REAL)
    call(
        client,
        "/changes",
        "crm.contacts",
        subject="crm.contacts",
        choice={"channel": "disposition", "disposition": "exclude"},
    )
    refine.add_pattern(ANA, AddPattern(glob="lead*", disposition=Disposition.EXCLUDE, if_version=0))
    waiting: list[JsonValue] = ["question", "stale", "proposed", "unresolved", "unreviewed"]
    hidden = accept(client, scope="crm", show=waiting, dry_run=True)["plan"]
    assert v(hidden["proposals"]["count"], hidden["unreviewed"]["count"]) == (0, 0)
    shown = accept(client, scope="crm", show=[*waiting, "excluded"], dry_run=True)["plan"]
    assert subjects(shown["proposals"]) == [(str(NAME), "accept")]
    assert (str(SOURCE), "confirm") in subjects(shown["unreviewed"])


def test_a_rewritten_column_and_an_unjudged_one(
    client: httpx.Client, refine: Refine, monkeypatch: pytest.MonkeyPatch
) -> None:
    refine.record(FactObserved(actor=ACTOR, subject=PHONE, fact=ShapeFact(sampled=1, nulls=0)))
    verdict(refine, NOTES, Judged.NONE)
    monkeypatch.setattr(refine, "rewritten", lambda: {NOTES: ()})
    plan = accept(client, scope="crm.contacts", dry_run=True)["plan"]
    assert subjects(plan["unreviewed"]) == [("crm.contacts", "keep")]
    assert skipped(plan) == [(str(PHONE), "needs_handling")]
    assert plan["skipped"][0]["reason"] == "nobody has judged it; choose a handling"


@pytest.mark.parametrize(
    ("wanted", "key", "matched"),
    [
        ("", "crm.contacts", True),
        ("EMAIL", "crm.contacts.email", True),
        ("phone", "crm.contacts.email", False),
        ("orders*", "shop.orders_2024", True),
        ("orders*", "shop.past_orders", False),
        ("*email*", "crm.contacts.email_sent", True),
        ("orders.*", "shop.orders.id", True),
        ("[x]", "crm.[x]", True),
        ("lead?.id", "crm.leads.id", True),
    ],
)
def test_the_name_filter_matches_as_the_schema_tree_does(
    wanted: str, key: str, matched: bool
) -> None:
    assert batching.name_matches(wanted, key) is matched


def test_an_item_names_its_kind_as_a_grant_does() -> None:
    relations = RelationsChoice(parent=ColumnKey(TableKey(("crm", "accounts")), ColumnName("id")))
    assert batching.Item(EMAIL, batching.Action.ACCEPT, relations, 1).kind == "relations"
    assert not batching.Item(EMAIL, batching.Action.ACCEPT, relations, 1).keeps_real
    assert batching.Item(EMAIL, batching.Action.KEEP, PUBLIC, None).keeps_real
    wrong = HandlingChoice(method=Method.FALSE_ALARM)
    assert batching.Item(EMAIL, batching.Action.ACCEPT, wrong, 1).keeps_real


def test_inside_holds_what_a_scope_names_and_what_sits_in_it() -> None:
    path = PathKey(EMAIL, "$.a")
    assert batching.inside(path, "crm")
    assert batching.inside(path, "crm.contacts")
    assert batching.inside(path, str(EMAIL))
    assert batching.inside(path, "crm.cont*")
    assert not batching.inside(path, "crm.leads")
    assert not batching.inside(path, "crm.contact")
    assert not batching.inside(PathKey(EMAIL, "$.a"), "shop*")


def test_a_survey_written_before_batches_loads_and_takes_one(tmp_path: Path) -> None:
    log = Path(__file__).parent / "fixtures" / "survey" / "crm-0.2.0.jsonl"
    assert "batch" not in log.read_text()
    state = tmp_path / "state"
    state.mkdir()
    shutil.copyfile(log, state / "events.jsonl")
    found = replay(state / "events.jsonl")
    reviews = sorted(str(record.review) for record in found.state.decisions.values())
    assert reviews == ["None", "reviewed", "unreviewed"]
    refine = Refine.start(state, NEW, Rows())
    try:
        assert state_document(refine.state, "x") == state_document(found.state, "x")
        asked = AcceptBatch(scope="crm.contacts", proposals=True, unreviewed=True)
        assert refine.accept_batch(ANA, asked).written is not None
        assert all(record.reviewed for record in refine.state.decisions.values())
        same_on_replay(refine)
    finally:
        refine.stop()


def test_an_agent_previews_a_batch_through_its_tool(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW, Rows())
    proposes(refine, MAPPER, NAME, NULLED)
    with running(refine, Reach(new_owner_token=True)) as where, owner_of(where) as owner:
        issued = owner.post(
            "/tokens", json={"holder": AGENT, "kind": "agent", "model": "claude-opus-5-5"}
        )
        token = issued.json()["token"]

        async def steps(tool: Tool) -> None:
            found = tool_object(await tool("preview_batch", {"scope": "crm.contacts"}))
            plan = found["plan"]
            assert isinstance(plan, dict)
            assert json.dumps(plan["proposals"]).count(str(NAME)) == 1
            assert found["dry_run"] is True

        drive(Session(where.url, token), steps)
        version = owner.get("/survey").json()["version"]
        closed = owner.post("/close", json={"reasoning": "done", "if_version": version})
        assert closed.status_code == 200, closed.text
    assert all(
        record.status is DecisionStatus.PROPOSED for record in refine.state.decisions.values()
    )
