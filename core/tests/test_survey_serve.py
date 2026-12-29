# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's HTTP API: reads, writes, conflicts, the event stream, and restarts."""

import dataclasses
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import uvicorn
from pydantic import JsonValue, TypeAdapter
from starlette.applications import Starlette
from starlette.requests import Request
from test_survey_code import commit
from test_survey_inquiries import Source
from test_survey_render import DEV, QA, as_document
from test_survey_session import NEW, Rows

from datadouble.catalog import ColumnKind
from datadouble.names import ColumnName, SpecName
from datadouble.survey import serve as serving
from datadouble.survey.access import AuthError, Grant
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.log import EVENTS
from datadouble.survey.model import Actor, ActorKind, Event, FactObserved, StructureFact
from datadouble.survey.serve import AsOwner, ListenError, Listening, application, parse_listen
from datadouble.survey.session import ACTOR, Caller, Note, Options, Refine

type Json = dict[str, object]
type Frame = dict[str, str]


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    yield started
    started.wait_for_inquiries(10)
    started.stop()


@contextmanager
def served(app: Starlette) -> Generator[httpx.Client]:
    """Serve ``app`` on a free loopback port, with a client for it."""
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_config=None))
    listening = socket.create_server(("127.0.0.1", 0))
    port = listening.getsockname()[1]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listening]})
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, AsOwner(refine))) as found:
        yield found


@dataclass(frozen=True, eq=False)
class J:
    """A value read from a JSON response, compared as the value it holds."""

    value: object

    def __getitem__(self, key: str) -> "J":
        return J(_OBJECT.validate_python(self.value)[key])

    def __eq__(self, other: object) -> bool:
        return self.value == (other.value if isinstance(other, J) else other)

    def __hash__(self) -> int:
        return hash(self.value)

    def __format__(self, spec: str) -> str:
        return format(self.value, spec)


_OBJECT = TypeAdapter(dict[str, object])
_LIST = TypeAdapter(list[object])


def items(found: J) -> list[J]:
    return [J(value) for value in _LIST.validate_python(found.value)]


def text(found: J) -> str:
    assert isinstance(found.value, str)
    return found.value


def number(found: J) -> int:
    assert isinstance(found.value, int)
    return found.value


def get(client: httpx.Client, path: str, status: int = 200) -> J:
    response = client.get(path)
    assert response.status_code == status, response.text
    return J(response.json())


def post(client: httpx.Client, path: str, body: Mapping[str, object], status: int = 200) -> J:
    response = client.post(path, json=body)
    assert response.status_code == status, response.text
    return J(response.json())


def version(client: httpx.Client, key: str | None) -> int:
    if key is None:
        return number(get(client, "/survey")["version"])
    response = client.get(f"/subjects/{key}")
    return number(J(response.json())["version"]) if response.status_code == 200 else 0


def write(client: httpx.Client, path: str, key: str | None, status: int = 200, **body: object) -> J:
    return post(
        client,
        path,
        {"reasoning": "as the code shows", "if_version": version(client, key), **body},
        status,
    )


def event(written: J) -> J:
    return written["event"]


HANDLING: Json = {"channel": "handling", "method": "fake", "rule": {"faker": "email"}}
NULLING: Json = {"channel": "handling", "method": "null", "rule": {"null": {}}}
EMAIL = "crm.contacts.email"
ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))


# Reads


def test_the_survey_and_its_subjects_read_back(client: httpx.Client) -> None:
    survey = get(client, "/survey")
    assert survey["pipeline"] == "crm"
    assert survey["session"] == {
        "opened": 1,
        "owner": "ana@example.com",
        "mode": "refine",
        "at": (survey["session"])["at"],
    }
    assert survey["source"].value is True
    # A session with no judge pass says so.
    assert survey["judge_pass"].value is None
    proposed = write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING)
    seq = number(event(proposed)["seq"])
    assert proposed["version"] == seq
    write(
        client,
        "/decisions",
        "crm.leads",
        subject="crm.leads",
        choice={"channel": "disposition", "disposition": "keep"},
    )
    asked = write(client, "/inquiries", EMAIL, 202, subject=EMAIL, inquiry="distinct")
    inquiry = number(event(asked)["seq"])
    listed = get(client, "/subjects?unresolved=true&under=crm.contacts")
    keys = [s["key"] for s in items(listed["subjects"])]
    assert keys == [EMAIL]
    everything = get(client, "/subjects")
    assert {s["key"] for s in items(everything["subjects"])} == {EMAIL, "crm.leads"}
    assert get(client, "/subjects?under=crm.orders") == {"subjects": [], "covered": {}}
    # A table with no history of its own, under which a column has some, reads as empty.
    table = get(client, "/subjects/crm.contacts")
    assert table["kind"] == "table"
    assert table["version"] == 0
    assert table["parent"].value is None
    assert items(table["facts"]) == []
    assert table["current"] == {}
    detail = get(client, f"/subjects/{EMAIL}")
    assert detail["kind"] == "column"
    assert detail["parent"] == "crm.contacts"
    assert detail["proposed"] == [seq]
    assert detail["unresolved"].value is True
    (decision,) = items(detail["decisions"])
    assert decision["proposed_by"] == {"id": "ana@example.com", "kind": "human"}
    assert decision["status"] == "proposed"
    status = get(client, f"/inquiries/{inquiry}")
    assert status["inquiry"] == "distinct"
    assert status["status"] in {"running", "answered"}


def test_an_answered_inquiry_shows_its_facts_and_answer(
    client: httpx.Client, refine: Refine
) -> None:
    asked = write(client, "/inquiries", EMAIL, 202, subject=EMAIL, inquiry="shape")
    seq = number(event(asked)["seq"])
    refine.wait_for_inquiries(10)
    status = get(client, f"/inquiries/{seq}")
    assert status["status"] == "answered"
    assert status["error"].value is None
    (fact,) = items(status["facts"])
    assert (status["answer"])["inquiry"] == "shape"
    detail = get(client, f"/subjects/{EMAIL}")
    (found,) = items(detail["facts"])
    assert found["id"] == fact
    assert (found["fact"])["fact"] == "shape"
    assert items(detail["inquiries"])[0]["status"] == "answered"
    assert detail["fact_count"] == 1


def test_events_read_since_a_sequence_number(client: httpx.Client) -> None:
    for column in ("email", "name", "city"):
        key = f"crm.contacts.{column}"
        write(client, "/decisions", key, subject=key, choice=NULLING)
    found = get(client, "/events?since=2&limit=2")
    assert [e["seq"] for e in items(found["events"])] == [3, 4]
    assert found["seq"] == 4
    assert get(client, "/events")["seq"] == 4


# Writes


def test_a_decisions_life_through_the_api(client: httpx.Client) -> None:
    seq = number(event(write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING))["seq"])
    amended = write(client, f"/decisions/{seq}/amend", EMAIL, choice=NULLING)
    assert event(amended)["type"] == "decision.amended"
    write(client, f"/decisions/{seq}/accept", EMAIL)
    resting = "crm.contacts.name"
    other = number(
        event(
            write(client, "/decisions", resting, subject=resting, choice=NULLING, rests_on=[seq])
        )["seq"]
    )
    rival = number(event(write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING))["seq"])
    superseded = write(client, f"/decisions/{seq}/supersede", EMAIL, by=rival)
    flagged, asked = items(superseded["also"])
    assert (flagged["type"].value, flagged["decision"].value, flagged["cause"].value) == (
        "decision.flagged_stale",
        other,
        seq,
    )
    assert (asked["type"].value, asked["to"].value) == ("question.asked", "ana@example.com")
    assert event(write(client, f"/decisions/{rival}/reject", EMAIL))["type"] == "decision.rejected"
    detail = get(client, f"/subjects/{resting}")
    assert detail["stale"] == [other]
    assert get(client, "/survey")["unresolved"] == {
        "proposed": 1,
        "stale": 1,
        "questions": 1,
        "unreviewed": 0,
        "adopted": 0,
    }


def test_questions_and_code_through_the_api(client: httpx.Client) -> None:
    asked = write(client, "/questions", None, question="Which sizes do we need?")
    seq = number(event(asked)["seq"])
    open_ones = items(get(client, "/survey")["questions"])
    answered = write(client, f"/questions/{seq}/answer", None, answer="QA and dev.")
    assert event(answered)["answer"] == "QA and dev."
    assert [each["question"] for each in open_ones] == ["Which sizes do we need?"]
    assert get(client, "/survey")["questions"] == []
    other = event(write(client, "/questions", EMAIL, subject=EMAIL, question="Sent?", to="ben"))
    withdrawn = write(client, f"/questions/{other['seq']}/withdraw", EMAIL)
    assert event(withdrawn)["type"] == "question.withdrawn"


def test_code_bases_through_the_api(refine: Refine, client: httpx.Client, tmp_path: Path) -> None:
    contacts = TableKey(("crm", "contacts"))
    for column in ("email", "name"):
        refine.record(
            FactObserved(
                actor=ACTOR,
                subject=ColumnKey(contacts, ColumnName(column)),
                fact=StructureFact(kind=ColumnKind.TEXT, type="text", nullable=True),
            )
        )
    assert get(client, "/code") == {"code": [], "coverage": {"unread": [], "excluded_used": []}}
    repository = tmp_path / "web-app"
    first = commit(repository, {"db/mail.sql": "SELECT email FROM crm.contacts;\n"})
    added = write(
        client,
        "/code",
        f"code/web-app@{first[:12]}",
        name="web-app",
        location=f"file://{repository}",
        paths=["db/"],
        credentials=None,
    )
    assert event(added)["type"] == "code.added"
    assert {text(use["subject"]) for use in items(added["also"])} == {"crm.contacts", EMAIL}
    (base,) = items(get(client, "/code")["code"])
    assert base["name"] == "web-app"
    assert base["revision"] == first[:12]
    assert base["pinned"] == "commit"
    assert base["paths"] == ["db/"]
    assert len(items(base["uses"])) == 2
    for table, disposition in (("crm.leads", "keep"), ("crm.contacts", "exclude")):
        seq = number(
            event(
                write(
                    client,
                    "/decisions",
                    table,
                    subject=table,
                    choice={"channel": "disposition", "disposition": disposition},
                )
            )["seq"]
        )
        write(client, f"/decisions/{seq}/accept", table)
    # A kept table no code reads, and an excluded one some code does, are worth a look.
    assert get(client, "/code")["coverage"] == {
        "unread": ["crm.leads"],
        "excluded_used": [{"table": "crm.contacts", "code": ["web-app"]}],
    }
    key = text(base["key"])
    recorded = write(
        client,
        "/code/uses",
        key,
        subject=key,
        uses=[{"subject": f"{EMAIL[:-5]}name", "path": "app/a.rb", "line": 3, "use": "read"}],
    )
    assert event(recorded)["type"] == "fact.observed"
    same = write(client, "/code/web-app/rescan", key)
    assert same["event"].value is None
    assert same["key"] == key
    newer = commit(repository, {"db/mail.sql": "SELECT name FROM crm.contacts;\n"})
    moved = write(client, "/code/web-app/rescan", key)
    assert event(moved)["type"] == "code.updated"
    assert get(client, "/survey")["code"] == {"web-app": newer[:12]}
    removed = write(client, "/code/web-app/remove", f"code/web-app@{newer[:12]}")
    assert event(removed)["type"] == "code.removed"
    write(client, "/code/web-app/rescan", None, 404)
    refused = write(client, "/code", None, 422, name="jobs", location="jobs")
    assert "neither a git URL" in text(refused["message"])


def test_render_previews_the_specs(client: httpx.Client) -> None:
    assert post(client, "/render", {}) == {"specs": []}
    size = "size/qa"
    seq = number(
        event(
            write(
                client,
                "/decisions",
                size,
                subject=size,
                choice={"channel": "sizes", "seeds": {"crm.contacts": "id < 100"}},
            )
        )["seq"]
    )
    write(client, f"/decisions/{seq}/accept", size)
    hand = "name: crm-qa\nsources: {crm: {engine: mysql}}\n"
    (spec,) = items(post(client, "/render", {"files": {"crm-qa.yml": hand}})["specs"])
    assert spec["file"] == "crm-qa.yml"
    assert "crm.contacts: id < 100" in text(spec["text"])
    response = client.post("/render", headers={"Content-Type": "application/json"})
    assert response.status_code == 200


def test_closing_ends_the_session_for_writes(refine: Refine) -> None:
    closed: list[bool] = []
    with served(
        application(refine, AsOwner(refine), on_close=lambda: closed.append(True))
    ) as client:
        written = write(client, "/close", None)
        assert event(written)["type"] == "session.closed"
        assert closed == [True]
        gone = write(client, "/decisions", EMAIL, 410, subject=EMAIL, choice=HANDLING)
        assert gone["error"] == "closed"
        assert get(client, "/survey")["closed"].value is True


# Refusals


def test_a_stale_write_gets_409_and_what_it_missed(client: httpx.Client) -> None:
    seq = number(event(write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING))["seq"])
    stale = post(
        client,
        f"/decisions/{seq}/accept",
        {"reasoning": "fine", "if_version": 0},
        409,
    )
    assert stale["error"] == "stale_version"
    assert stale["subject"] == EMAIL
    assert stale["version"] == seq
    assert [e["seq"] for e in items(stale["events"])] == [seq]


@pytest.mark.parametrize(
    ("path", "body", "status", "error"),
    [
        ("/decisions/99/accept", {"reasoning": "r", "if_version": 0}, 404, "not_found"),
        ("/decisions", {"subject": EMAIL, "choice": HANDLING}, 422, "invalid_request"),
        (
            "/decisions",
            {"subject": "crm", "choice": HANDLING, "reasoning": "r", "if_version": 0},
            422,
            "invalid_request",
        ),
        ("/decisions/x/accept", {"reasoning": "r", "if_version": 0}, 422, "refused"),
        (
            "/inquiries",
            {"subject": EMAIL, "inquiry": "count", "reasoning": "r", "if_version": 0},
            422,
            "refused",
        ),
    ],
)
def test_requests_the_api_refuses(
    client: httpx.Client, path: str, body: Mapping[str, object], status: int, error: str
) -> None:
    assert post(client, path, body, status)["error"] == error


def test_reads_the_api_refuses(client: httpx.Client) -> None:
    assert get(client, "/subjects/crm.nowhere", 404)["error"] == "not_found"
    assert get(client, '/subjects/crm."open', 422)["error"] == "refused"
    assert get(client, "/inquiries/7", 404)["error"] == "not_found"
    assert (
        get(client, "/events?since=last", 422)["message"] == "since is a whole number, not 'last'"
    )
    invalid = post(client, "/decisions", {"subject": EMAIL}, 422)
    details = items(invalid["details"])
    assert {d["location"] for d in details} >= {"choice", "reasoning", "if_version"}
    broken = client.post("/questions", content=b"[", headers={"Content-Type": "application/json"})
    assert broken.status_code == 422
    assert broken.json()["details"][0]["location"] == "(body)"


@dataclass
class Progress:
    """A background pass that reports how far it has got."""

    def report(self) -> JsonValue:
        return {"state": "running", "tables": 3, "judged": 1}


def test_the_survey_reports_its_judge_pass(refine: Refine) -> None:
    refine.background = Progress()
    with served(application(refine, AsOwner(refine))) as found:
        assert get(found, "/survey")["judge_pass"] == {"state": "running", "tables": 3, "judged": 1}


def test_a_session_without_a_source_answers_503(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    with served(application(refine, AsOwner(refine))) as client:
        body = {"subject": EMAIL, "inquiry": "shape", "reasoning": "r", "if_version": 0}
        assert post(client, "/inquiries", body, 503)["error"] == "no_source"
        assert get(client, "/survey")["source"].value is False
    refine.stop()


def test_every_request_passes_the_authorization_hook(refine: Refine) -> None:
    seen: list[str] = []

    def nobody(request: Request) -> Grant:
        seen.append(request.url.path)
        message = "a token is needed"
        raise AuthError(401, message)

    with served(application(refine, nobody)) as client:
        assert get(client, "/survey", 401) == {
            "error": "unauthorized",
            "message": "a token is needed",
        }
        post(client, "/close", {"reasoning": "r", "if_version": 1}, 401)
    assert seen == ["/survey", "/close"]
    owner = AsOwner(refine)(Request({"type": "http"})).caller
    assert (owner.actor.id, owner.actor.kind) == ("ana@example.com", ActorKind.HUMAN)


# Listening


@pytest.mark.parametrize(
    ("text", "host", "port"),
    [
        ("127.0.0.1:8750", "127.0.0.1", 8750),
        ("[::1]:0", "::1", 0),
        ("localhost:9", "localhost", 9),
        ("0.0.0.0:8750", str(ipaddress.IPv4Address(0)), 8750),
        ("crm.example.com:443", "crm.example.com", 443),
    ],
)
def test_a_session_listens_on_any_address(text: str, host: str, port: int) -> None:
    assert parse_listen(text) == (host, port)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("8750", "--listen takes HOST:PORT"),
        ("127.0.0.1:http", "--listen takes HOST:PORT"),
        ("127.0.0.1:70000", "--listen takes HOST:PORT"),
        (":8750", "--listen takes HOST:PORT"),
    ],
)
def test_a_session_refuses_other_addresses(text: str, error: str) -> None:
    with pytest.raises(ListenError, match=error):
        parse_listen(text)


# The event stream


def read_frames(lines: Iterator[str], count: int) -> list[Frame]:
    found: list[Frame] = []
    frame: Frame = {}
    for line in lines:
        if line.startswith(":"):
            found.append({"comment": line})
        elif not line:
            if frame:
                found.append(frame)
                frame = {}
        else:
            name, _, value = line.partition(": ")
            frame[name] = value
        if len(found) == count:
            break
    return found


def test_a_closed_sessions_stream_ends_after_its_last_event(
    client: httpx.Client, refine: Refine
) -> None:
    write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING)
    write(client, "/close", None)
    with client.stream("GET", "/events/stream", headers={"Last-Event-ID": "1"}) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = read_frames(response.iter_lines(), 10)
    assert [(f["id"], f["event"]) for f in frames] == [
        ("2", "decision.proposed"),
        ("3", "session.closed"),
    ]
    assert json.loads(frames[0]["data"])["subject"] == EMAIL
    with client.stream("GET", "/events/stream?since=2") as response:
        assert [f["id"] for f in read_frames(response.iter_lines(), 10)] == ["3"]
    assert refine.closed


def test_a_stream_sends_what_a_close_wrote_while_it_read(
    refine: Refine, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = 0
    since = refine.since

    def closing(seq: int, limit: int | None = None) -> list[Event]:
        nonlocal reads
        found = since(seq, limit)
        reads += 1
        if reads == 1:
            # A person closes the session just after the stream read the log.
            refine.close(ANA, Note(reasoning="done", if_version=refine.version(None)))
        return found

    monkeypatch.setattr(refine, "since", closing)
    with (
        served(application(refine, AsOwner(refine))) as client,
        client.stream("GET", "/events/stream", params={"since": 1}) as response,
    ):
        frames = read_frames(response.iter_lines(), 10)
    assert [f["event"] for f in frames] == ["session.closed"]


def test_too_many_inquiries_get_429(tmp_path: Path) -> None:
    rows = Rows(gate=threading.Event())
    options = dataclasses.replace(NEW, workers=1, queue=0)
    refine = Refine.start(tmp_path / "state", options, rows)
    with served(application(refine, AsOwner(refine))) as client:
        write(client, "/inquiries", EMAIL, 202, subject=EMAIL, inquiry="shape")
        refused = write(client, "/inquiries", EMAIL, 429, subject=EMAIL, inquiry="shape")
        assert refused["error"] == "too_many_inquiries"
    assert rows.gate is not None
    rows.gate.set()
    refine.wait_for_inquiries(10)
    refine.stop()


def test_a_live_session_streams_events_as_they_are_written(
    refine: Refine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serving, "_QUIET", 2)
    urls: list[Listening] = []
    ready = threading.Event()

    def listening(found: Listening) -> None:
        urls.append(found)
        ready.set()

    server = threading.Thread(target=serving.serve, args=(refine, "127.0.0.1:0", listening))
    server.start()
    assert ready.wait(10)
    (found,) = urls
    assert found.encryption is None
    assert found.owner_url is not None
    token = found.owner_url.partition("?token=")[2]
    with (
        httpx.Client(
            base_url=found.url, timeout=10, headers={"Authorization": f"Bearer {token}"}
        ) as http,
        http.stream("GET", "/events/stream", params={"since": 1}) as stream,
    ):
        lines = stream.iter_lines()
        assert read_frames(lines, 1) == [{"comment": ": the session is still here"}]
        body = {"subject": EMAIL, "choice": HANDLING, "reasoning": "r", "if_version": 0}
        assert http.post("/decisions", json=body).status_code == 200
        (frame,) = read_frames(lines, 1)
        assert (frame["id"], frame["event"]) == ("2", "decision.proposed")
        closed = http.post("/close", json={"reasoning": "done", "if_version": 1})
        assert closed.status_code == 200
        (last,) = read_frames(lines, 1)
        assert last["event"] == "session.closed"
    server.join(10)
    assert not server.is_alive()


# A session process, killed and restarted


def _start(state: Path, *more: str) -> tuple[subprocess.Popen[str], str, list[str]]:
    """Start a session process; its URL, and what it wrote until it said how to reach it."""
    command = [sys.executable, "-m", "datadouble.cli", "refine", "serve", "--state", str(state)]
    process = subprocess.Popen(
        [*command, "--listen", "127.0.0.1:0", *more],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    said: list[str] = []
    assert process.stderr is not None
    url = ""
    for line in process.stderr:
        said.append(line)
        if " at http://" in line:
            url = line.split(" at ")[1].split(",")[0]
        if url and ("owner URL" in line):
            return process, url, said
    process.wait(10)
    pytest.fail(f"the session didn't start: {''.join(said)}")


def test_a_killed_session_restarts_where_its_log_ends(tmp_path: Path) -> None:
    state = tmp_path / "state"
    first, url, said = _start(
        state, "--pipeline", "crm", "--table-parts", "2", "--owner", "ana@example.com"
    )
    (owner_url,) = [line.split("keep it secret: ")[1].strip() for line in said if "?token=" in line]
    assert owner_url.startswith(f"{url}/?token=ddr_")
    bearer = {"Authorization": f"Bearer {owner_url.partition('?token=')[2]}"}
    with httpx.Client(base_url=url, timeout=10) as anonymous:
        # Served from the command line, even on loopback, every request needs a token.
        assert anonymous.get("/survey").status_code == 401
        assert anonymous.post("/close", json={"reasoning": "r", "if_version": 1}).status_code == 401
    with httpx.Client(base_url=url, timeout=10, headers=bearer) as http:
        for column in ("email", "name"):
            key = f"crm.contacts.{column}"
            body: Json = {"subject": key, "choice": NULLING, "reasoning": "r", "if_version": 0}
            assert http.post("/decisions", json=body).status_code == 200
        seen = http.get("/events").json()["seq"]
    second = subprocess.run(
        [
            sys.executable,
            "-m",
            "datadouble.cli",
            "refine",
            "serve",
            "--state",
            str(state),
            "--listen",
            "127.0.0.1:0",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert second.returncode != 0
    assert "another refine session is running on" in second.stdout
    assert "ana@example.com's, started " in second.stdout
    assert f" on {url} (process {first.pid})" in second.stdout
    os.kill(first.pid, signal.SIGKILL)
    first.wait(10)
    # The kill came in the middle of a write: half a line, never acknowledged.
    with (state / EVENTS).open("ab") as log:
        log.write(b'{"seq":4,"at":"2026-12-11T09:00:00Z","actor":{"id":"ana@ex')
    again, url, said = _start(state)
    assert not any("?token=" in line for line in said)
    # The owner's token survives the restart.
    with httpx.Client(base_url=url, timeout=10, headers=bearer) as http:
        assert http.get("/survey").json()["seq"] == seen
        with http.stream("GET", "/events/stream", headers={"Last-Event-ID": str(seen)}) as stream:
            lines = stream.iter_lines()
            city: Json = {
                "subject": "crm.contacts.city",
                "choice": NULLING,
                "reasoning": "r",
                "if_version": 0,
            }
            assert http.post("/decisions", json=city).status_code == 200
            (frame,) = read_frames(lines, 1)
            assert frame["id"] == str(seen + 1)
            assert (
                http.post("/close", json={"reasoning": "done", "if_version": 1}).status_code == 200
            )
    output, errors = again.communicate(timeout=30)
    assert again.returncode == 0, errors
    assert "dropped an incomplete last line" in "".join(said)
    assert output.strip() == f"refine session on crm closed, at event {seen + 2}"
    written = (state / EVENTS).read_bytes().split(b"\n")
    assert written[-1] == b""
    assert [json.loads(line)["seq"] for line in written[1:-1]] == list(range(1, seen + 3))


# Starting from hand-written specs


def test_a_survey_from_hand_written_specs_renders_them_again(tmp_path: Path) -> None:
    files = {"crm-qa.yml": QA, "crm-dev.yml": DEV}
    (tmp_path / "specs").mkdir()
    for name, written in files.items():
        (tmp_path / "specs" / name).write_text(written, encoding="utf-8")
    specs = tmp_path / "specs"
    options = Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, specs=specs)
    refine = Refine.start(tmp_path / "state", options)
    with served(application(refine, AsOwner(refine))) as client:
        found = get(client, "/subjects?unresolved=true")
        subjects = items(found["subjects"])
        assert subjects
        assert all(s["proposed"] or s["questions"] for s in subjects)
        for subject in subjects:
            key = text(subject["key"])
            for seq in map(number, items(subject["proposed"])):
                detail = get(client, f"/subjects/{key}")
                (decision,) = [d for d in items(detail["decisions"]) if d["id"] == seq]
                if decision["proposed_by"] == {"id": "session/refine", "kind": "session"}:
                    # A rule a hook statement could be changes the file, so it stays proposed.
                    assert text(items(decision["evidence"])[0]["hook"]).startswith("UPDATE ")
                    continue
                assert decision["proposed_by"] == {"id": "unknown", "kind": "unknown"}
                channel = (decision["choice"])["channel"]
                current = [
                    d["id"]
                    for d in items(detail["decisions"])
                    if d["status"] == "accepted" and (d["choice"])["channel"] == channel
                ]
                for old in current:
                    write(client, f"/decisions/{old}/supersede", key, by=seq)
                write(client, f"/decisions/{seq}/accept", key)
        rendered = post(client, "/render", {"files": files})
        assert sorted(text(spec["file"]) for spec in items(rendered["specs"])) == sorted(files)
        for spec in items(rendered["specs"]):
            name = text(spec["file"])
            (tmp_path / "hand").mkdir(exist_ok=True)
            (tmp_path / "rendered").mkdir(exist_ok=True)
            (tmp_path / "hand" / name).write_text(files[name])
            (tmp_path / "rendered" / name).write_text(text(spec["text"]))
        for name in files:
            assert as_document(tmp_path / "rendered" / name) == as_document(
                tmp_path / "hand" / name
            )
    assert sorted(p.name for p in (tmp_path / "state").iterdir()) == [EVENTS, "session.lock"]
    refine.stop()
