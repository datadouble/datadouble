# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Moving a survey in and out of a refine session: ``refine open`` and ``refine pull``."""

import io
import json
import re
import shutil
import socket
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import yaml
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route
from test_survey_render import ANA as ANA_ACTOR
from test_survey_render import DEV, FAKE_EMAIL, MAPPER, QA, REFINE
from test_survey_serve import NULLING, event, get, number, served, write

from datadouble import api, cli
from datadouble.names import ColumnName, SpecName
from datadouble.outcome import ExitCode
from datadouble.spec import FakerKind, FakerRule
from datadouble.survey import serve as serving
from datadouble.survey.access import AuthError, Grant
from datadouble.survey.keys import ColumnKey, SizeKey, TableKey
from datadouble.survey.log import EVENTS, BrokenLogError, Survey, replay, write_atomically
from datadouble.survey.model import (
    ActorKind,
    DecisionAccepted,
    DecisionProposed,
    HandlingChoice,
    Method,
    Role,
    SessionMode,
    SessionOpened,
    SizesChoice,
)
from datadouble.survey.pull import STATE, PullError, Session, parse_fingerprint, pull
from datadouble.survey.pull import write as write_survey
from datadouble.survey.serve import AsOwner, Listening, Reach, application, state_document
from datadouble.survey.session import Caller, Note, Options, Refine
from datadouble.survey.state import SurveyError
from datadouble.survey.tls import TlsOptions, generated

ANA = "ana@example.com"
NEW = Options(owner=ANA, pipeline=SpecName("crm"), table_parts=2)
EMAIL = "crm.contacts.email"
NAME = "crm.contacts.last_name"


def _url(client: httpx.Client) -> str:
    return str(client.base_url).rstrip("/")


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


# The round trip


def test_a_survey_round_trips_through_open_edits_and_pull(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "crm-qa.yml").write_text(QA, encoding="utf-8")
    (checkout / "crm-dev.yml").write_text(DEV, encoding="utf-8")
    first = Refine.start(
        tmp_path / "one",
        Options(owner=ANA, pipeline=SpecName("crm"), table_parts=2, specs=checkout),
    )
    for record in first.state.proposed():
        note = Note(reasoning="as the file says", if_version=first.version(record.subject))
        first.accept(Caller(first.owner), record.id, note)
    with served(application(first, AsOwner(first))) as client:
        assert get(client, "/survey")["pulled"].value is None
        proposed = event(write(client, "/decisions", NAME, subject=NAME, choice=NULLING))
        write(client, f"/decisions/{proposed['seq']}/accept", NAME)
        write(client, "/questions", None, question="Which sizes do we need?")
        pulled = pull(Session(_url(client)), checkout)
        survey = checkout / "crm.survey"
        log = (survey / EVENTS).read_bytes()
        assert log == (tmp_path / "one" / EVENTS).read_bytes()
        seen = get(client, "/survey")["pulled"]
        assert number(seen["seq"]) == first.state.seq == pulled.seq
        assert seen["by"] == ANA
    first.stop()
    assert (pulled.survey, pulled.pipeline, pulled.closed) == (survey, "crm", False)
    assert sorted(path.name for path in pulled.specs) == ["crm-dev.yml", "crm-qa.yml"]
    qa = (checkout / "crm-qa.yml").read_text(encoding="utf-8")
    assert "# The CRM pipeline's QA copy. Hand-written before the survey." in qa
    assert "\n    last_name:\n" in qa
    assert "  crm:  # the CRM's MySQL replica\n" in qa
    assert sorted(p.name for p in survey.iterdir()) == [EVENTS, STATE]
    held = json.loads((survey / STATE).read_text(encoding="utf-8"))
    assert (held["pipeline"], held["seq"], held["session"]["owner"]) == ("crm", pulled.seq, ANA)
    assert held["subjects"][NAME]["current"] == {"handling": proposed["seq"]}
    assert [q["question"] for q in held["questions"]][-1] == "Which sizes do we need?"
    notes: list[str] = []
    second = Refine.start(tmp_path / "two", Options(owner="ben", survey=survey), log=notes.append)
    try:
        # The session was open when it was pulled, so the new one carries it on.
        assert (tmp_path / "two" / EVENTS).read_bytes() == log
        assert second.owner.id == ANA
        again = state_document(second.state, replay(tmp_path / "two" / EVENTS).last)
        assert again == (survey / STATE).read_bytes()
        assert notes == [
            f"started the state directory from {survey / EVENTS}, at event {pulled.seq}"
        ]
    finally:
        second.stop()
    # Pulling again into the same checkout changes nothing.
    third = Refine.start(tmp_path / "two", Options(owner="ben"))
    with served(application(third, AsOwner(third))) as client:
        pull(Session(_url(client)), checkout)
    third.stop()
    assert (survey / EVENTS).read_bytes() == log
    assert (checkout / "crm-qa.yml").read_text(encoding="utf-8") == qa


def test_closing_is_the_last_pull(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    ended: list[bool] = []
    with served(
        application(refine, AsOwner(refine), on_close=lambda: ended.append(True))
    ) as client:
        write(client, "/decisions", EMAIL, subject=EMAIL, choice=NULLING)
        pulled = pull(Session(_url(client)), tmp_path, close="done for today")
    refine.stop()
    assert ended == [True]
    assert pulled.closed
    log = tmp_path / "crm.survey" / EVENTS
    assert log.read_bytes() == (tmp_path / "state" / EVENTS).read_bytes()
    assert _lines(log)[-1]["type"] == "session.closed"
    assert json.loads((tmp_path / "crm.survey" / STATE).read_text())["session"] is None
    # A closed survey opens a new session, whose log goes on from the pulled one.
    again = Refine.start(tmp_path / "two", Options(owner="ben", survey=tmp_path / "crm.survey"))
    again.stop()
    longer = (tmp_path / "two" / EVENTS).read_bytes()
    assert longer.startswith(log.read_bytes())
    assert _lines(tmp_path / "two" / EVENTS)[-1]["owner"] == "ben"


# Opening a committed survey


@pytest.fixture
def committed(tmp_path: Path) -> Path:
    """A committed survey with a decision in it, from a session that was then stopped."""
    refine = Refine.start(tmp_path / "first", NEW)
    with served(application(refine, AsOwner(refine))) as client:
        write(client, "/decisions", EMAIL, subject=EMAIL, choice=NULLING)
        pull(Session(_url(client)), tmp_path)
    refine.stop()
    return tmp_path / "crm.survey"


def test_a_state_directory_ahead_of_the_survey_carries_on(tmp_path: Path, committed: Path) -> None:
    state = tmp_path / "state"
    first = Refine.start(state, Options(owner=ANA, survey=committed))
    first.close(Caller(first.owner), Note(reasoning="done", if_version=first.version(None)))
    first.stop()
    ahead = (state / EVENTS).read_bytes()
    notes: list[str] = []
    again = Refine.start(state, Options(owner=ANA, survey=committed), log=notes.append)
    again.stop()
    assert (state / EVENTS).read_bytes().startswith(ahead)
    said = f"the state directory's survey continues {committed / EVENTS} to event 3;"
    assert notes == [f"{said} carrying on from the state directory's"]


def test_a_state_directory_behind_the_survey_catches_up(tmp_path: Path, committed: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    lines = (committed / EVENTS).read_bytes().splitlines(keepends=True)
    (state / EVENTS).write_bytes(b"".join(lines[:2]) + b'{"seq": 3, "cut')
    refine = Refine.start(state, Options(owner=ANA, survey=committed))
    refine.stop()
    assert (state / EVENTS).read_bytes() == (committed / EVENTS).read_bytes()
    # Opening it again finds the same log, and says nothing.
    notes: list[str] = []
    Refine.start(state, Options(owner=ANA, survey=committed), log=notes.append).stop()
    assert notes == []
    assert (state / EVENTS).read_bytes() == (committed / EVENTS).read_bytes()


def test_a_file_is_replaced_whole_or_not_at_all(tmp_path: Path) -> None:
    taken = tmp_path / "taken"
    (taken / "inside").mkdir(parents=True)
    with pytest.raises(OSError, match="taken"):
        write_atomically(taken, b"text")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["taken"]


def test_a_state_directory_that_disagrees_is_refused(tmp_path: Path, committed: Path) -> None:
    state = tmp_path / "state"
    other = Refine.start(state, NEW)
    other.stop()
    before = (state / EVENTS).read_bytes()
    with pytest.raises(SurveyError, match="disagree: neither continues the other"):
        Refine.start(state, Options(owner=ANA, survey=committed))
    assert (state / EVENTS).read_bytes() == before
    # The lock went with the refusal.
    Refine.start(state, NEW).stop()


def test_a_survey_that_cant_be_opened_is_refused(tmp_path: Path, committed: Path) -> None:
    with pytest.raises(SurveyError, match=r"holds no survey: it has no events\.jsonl"):
        Refine.start(tmp_path / "a", Options(owner=ANA, survey=tmp_path / "missing.survey"))
    (committed / EVENTS).write_bytes((committed / EVENTS).read_bytes() + b'{"seq"')
    with pytest.raises(SurveyError, match="ends in an incomplete line, which a pull never"):
        Refine.start(tmp_path / "b", Options(owner=ANA, survey=committed))
    lines = (committed / EVENTS).read_bytes().splitlines(keepends=True)
    (committed / EVENTS).write_bytes(lines[0] + lines[2])
    with pytest.raises(BrokenLogError, match="is broken at event 1"):
        Refine.start(tmp_path / "c", Options(owner=ANA, survey=committed))
    assert not (tmp_path / "c" / EVENTS).exists()


# Pull's refusals


def test_a_pull_refuses_to_drop_events_it_doesnt_have(tmp_path: Path, committed: Path) -> None:
    refine = Refine.start(tmp_path / "other", NEW)
    before = (committed / EVENTS).read_bytes()
    with (
        served(application(refine, AsOwner(refine))) as client,
        pytest.raises(PullError, match="holds events"),
    ):
        pull(Session(_url(client)), tmp_path)
    refine.stop()
    assert (committed / EVENTS).read_bytes() == before


def test_a_pull_refuses_a_torn_log(tmp_path: Path, committed: Path) -> None:
    data = (committed / EVENTS).read_bytes()
    shutil.rmtree(committed)
    with pytest.raises(PullError, match="ends in an incomplete line; pull again"):
        write_survey(data + b'{"seq"', tmp_path, origin="http://127.0.0.1:8750")
    assert not committed.exists()


def test_a_pull_renders_a_size_still_open_only_into_its_file(tmp_path: Path) -> None:
    log = tmp_path / "log" / EVENTS
    log.parent.mkdir()
    email = ColumnKey(TableKey(("crm", "contacts")), ColumnName("email"))
    with Survey.create(log, SpecName("crm"), 2) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA))
        for subject, choice in (
            (email, FAKE_EMAIL),
            (SizeKey("qa"), SizesChoice(seeds={"*": "TRUE"})),
            (SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "FALSE"})),
        ):
            survey.append(DecisionProposed(actor=MAPPER, subject=subject, choice=choice))
        survey.append(DecisionAccepted(actor=ANA_ACTOR, subject=email, decision=2))
    written = "name: crm-qa\nsubset:\n  seeds:\n    crm.contacts: id < 100\n"
    (tmp_path / "crm-qa.yml").write_text(written, encoding="utf-8")
    pulled = write_survey(log.read_bytes(), tmp_path, origin="http://127.0.0.1:8750")
    assert [path.name for path in pulled.specs] == ["crm-qa.yml"]
    assert not (tmp_path / "crm-dev.yml").exists()
    assert (tmp_path / "crm-qa.yml").read_text(encoding="utf-8") == written + (
        "anonymize:\n"
        "  crm.contacts:\n"
        "    # no reason given (decision 2)\n"
        "    email:\n"
        "      faker: email\n"
    )


@pytest.mark.parametrize("decided", [False, True], ids=["open", "decided"])
def test_a_pull_refuses_to_take_out_a_rule_written_by_hand_since_the_session_read_its_spec(
    tmp_path: Path, decided: bool
) -> None:
    log = tmp_path / "log" / EVENTS
    log.parent.mkdir()
    contacts = TableKey(("crm", "contacts"))
    email, nickname = (
        ColumnKey(contacts, ColumnName("email")),
        ColumnKey(contacts, ColumnName("nickname")),
    )
    with Survey.create(log, SpecName("crm"), 2) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA))
        for subject, choice in (
            (email, FAKE_EMAIL),
            (SizeKey("all"), SizesChoice(seeds={"*": "TRUE"})),
        ):
            survey.append(DecisionProposed(actor=MAPPER, subject=subject, choice=choice))
        survey.append(DecisionAccepted(actor=ANA_ACTOR, subject=email, decision=2))
        if decided:
            survey.append(DecisionAccepted(actor=ANA_ACTOR, subject=SizeKey("all"), decision=3))
    spec = tmp_path / "crm-all.yml"
    spec.write_text("name: crm-all\nsubset:\n  seeds:\n    '*': 'TRUE'\n", encoding="utf-8")
    origin = "http://127.0.0.1:8750"
    write_survey(log.read_bytes(), tmp_path, origin=origin)
    # Someone adds a rule by hand after the session read the spec files, so drift never saw it.
    edited = spec.read_text(encoding="utf-8") + "    nickname:\n      faker: first_name\n"
    assert yaml.safe_load(edited)["anonymize"]["crm.contacts"]["nickname"] == {
        "faker": "first_name"
    }
    spec.write_text(edited, encoding="utf-8")
    with pytest.raises(PullError, match=r"crm-all\.yml: anonymize crm\.contacts\.nickname"):
        write_survey(log.read_bytes(), tmp_path, origin=origin)
    assert spec.read_text(encoding="utf-8") == edited
    # Once the session holds a proposal for it, the rule stays until someone decides.
    first_name = HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.FIRST_NAME))
    with Survey.open(log) as survey:
        survey.append(DecisionProposed(actor=MAPPER, subject=nickname, choice=first_name))
    write_survey(log.read_bytes(), tmp_path, origin=origin)
    assert spec.read_text(encoding="utf-8") == edited


def test_a_pull_finds_its_session_in_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    seen: list[str | None] = []

    def authorize(request: Request) -> Grant:
        seen.append(request.headers.get("authorization"))
        return Grant(Caller(refine.owner), Role.OWNER)

    with served(application(refine, authorize)) as client:
        monkeypatch.setenv("DATADOUBLE_REFINE_URL", f"{_url(client)}/")
        monkeypatch.setenv("DATADOUBLE_REFINE_TOKEN", "s3cret")
        out = io.StringIO()
        code = cli.main(["refine", "pull", "--to", str(tmp_path)], stdin=io.StringIO(), stdout=out)
        assert code == ExitCode.SUCCESS, out.getvalue()
        assert seen == ["Bearer s3cret"]
        seen.clear()
        out = io.StringIO()
        argv = ["refine", "pull", "--url", _url(client), "--token", "other", "--close", "done"]
        code = cli.main([*argv, "--to", str(tmp_path)], stdin=io.StringIO(), stdout=out)
        assert code == ExitCode.SUCCESS, out.getvalue()
        assert seen == ["Bearer other", "Bearer other"]
    refine.stop()
    assert out.getvalue() == (
        f"pulled the crm survey at event 2 into {tmp_path / 'crm.survey'}\n"
        "the session is closed; commit what the pull wrote\n"
    )


@contextmanager
def running(refine: Refine, reach: Reach) -> Generator[Listening]:
    """Serve ``refine`` as ``refine serve`` does, tokens and all, until a test closes it."""
    found: list[Listening] = []
    ready = threading.Event()

    def listening(where: Listening) -> None:
        found.append(where)
        ready.set()

    server = threading.Thread(
        target=serving.serve, args=(refine, "127.0.0.1:0", listening), kwargs={"reach": reach}
    )
    server.start()
    try:
        assert ready.wait(10)
        yield found[0]
    finally:
        server.join(10)
        refine.stop()
    assert not server.is_alive()


def _owner_token(where: Listening) -> str:
    assert where.owner_url is not None
    return where.owner_url.partition("?token=")[2]


def _pull(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(["refine", "pull", *argv], stdin=io.StringIO(), stdout=out)
    return code, out.getvalue()


def test_a_pull_passes_a_real_sessions_checks_with_its_token(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    with running(refine, Reach(new_owner_token=True)) as where:
        code, out = _pull("--url", where.url, "--to", str(tmp_path))
        assert code != ExitCode.SUCCESS
        assert "refused (401)" in out
        token = _owner_token(where)
        code, out = _pull("--url", where.url, "--token", token, "--to", str(tmp_path))
        assert code == ExitCode.SUCCESS, out
        assert refine.last_pull is not None
        assert refine.last_pull.by == ANA
        argv = ("--url", where.url, "--token", token, "--close", "done", "--to", str(tmp_path))
        code, out = _pull(*argv)
        assert code == ExitCode.SUCCESS, out
    log = tmp_path / "crm.survey" / EVENTS
    assert log.read_bytes() == (tmp_path / "state" / EVENTS).read_bytes()
    assert _lines(log)[-1]["type"] == "session.closed"


def test_a_pull_trusts_a_self_signed_session_by_its_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = generated(tmp_path / "made", "127.0.0.1")
    refine = Refine.start(tmp_path / "state", NEW)
    reach = Reach(TlsOptions(made.cert, made.key), new_owner_token=True)
    with running(refine, reach) as where:
        assert where.url.startswith("https://")
        token = _owner_token(where)
        base = ("--url", where.url, "--token", token, "--to", str(tmp_path))
        # Without the fingerprint, a self-signed certificate isn't trusted.
        code, out = _pull(*base)
        assert code != ExitCode.SUCCESS
        assert "can't reach the refine session" in out
        assert "certificate verify failed" in out
        wrong = ":".join(["AB"] * 32)
        code, out = _pull(*base, "--fingerprint", wrong)
        assert code != ExitCode.SUCCESS
        assert f"has the SHA-256 fingerprint {made.fingerprint}, not {wrong}" in out
        monkeypatch.setenv("DATADOUBLE_REFINE_FINGERPRINT", made.fingerprint.lower())
        code, out = _pull(*base, "--close", "done")
        assert code == ExitCode.SUCCESS, out
    assert (tmp_path / "crm.survey" / EVENTS).read_bytes() == (
        tmp_path / "state" / EVENTS
    ).read_bytes()


@pytest.mark.parametrize("text", ["AB:CD", "SHA256:" + "zz" * 32, ""])
def test_a_fingerprint_is_32_pairs_of_hex_digits(text: str) -> None:
    if text:
        with pytest.raises(PullError, match="32 pairs of hex digits"):
            parse_fingerprint(text)
    else:
        assert Session.find("https://127.0.0.1:1", None, text).pin is None


def test_pull_says_why_it_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATADOUBLE_REFINE_URL", raising=False)
    found = api.handle(api.RefinePullRequest(command=api.Command.REFINE_PULL))
    assert isinstance(found, api.ErrorResponse)
    assert found.message == "name the refine session's URL, with --url or DATADOUBLE_REFINE_URL"
    with pytest.raises(PullError, match="starts with http:// or https://, not 'file:///etc'"):
        Session.find("file:///etc", None)
    with pytest.raises(PullError, match=r"can't reach the refine session at http://127\.0\.0\.1:1"):
        pull(Session("http://127.0.0.1:1"), tmp_path)
    refine = Refine.start(tmp_path / "state", NEW)

    def refuse(request: Request) -> Grant:
        del request
        raise AuthError(401, "this session needs a token")

    with served(application(refine, refuse)) as client:
        message = f"the refine session at {_url(client)} refused (401): this session needs a token"
        with pytest.raises(PullError, match=re.escape(message)):
            pull(Session(_url(client)), tmp_path)
    with (
        served(application(refine, AsOwner(refine))) as client,
        pytest.raises(PullError, match=r"refused \(404\): Not Found"),
    ):
        pull(Session(f"{_url(client)}/elsewhere"), tmp_path)
    refine.stop()


def test_pull_wants_objects_from_the_session(tmp_path: Path) -> None:
    async def listed(request: Request) -> JSONResponse:
        del request
        return JSONResponse([])

    with (
        served(Starlette(routes=[Route("/survey", listed)])) as client,
        pytest.raises(PullError, match="didn't answer /survey with an object"),
    ):
        pull(Session(_url(client)), tmp_path, close="done")


# The command line


def _dry(*argv: str) -> dict[str, object]:
    out = io.StringIO()
    code = cli.main(["--dry-run", "refine", *argv], stdin=io.StringIO(""), stdout=out)
    assert code == ExitCode.SUCCESS
    found: dict[str, object] = json.loads(out.getvalue())
    return found


def test_the_command_line_makes_open_and_pull_requests() -> None:
    opened = _dry(
        "open", "--survey", "crm.survey", "--state", "s", "--owner", "ana", "--queue", "5"
    )
    assert opened == {
        "command": "refine.open",
        "survey": "crm.survey",
        "state": "s",
        "owner": "ana",
        "queue": 5,
    }
    argv = ("pull", "--url", "http://127.0.0.1:8750", "--token", "t", "--to", "specs")
    assert _dry(*argv, "--close", "done", "--pipeline", "crm") == {
        "command": "refine.pull",
        "url": "http://127.0.0.1:8750",
        "token": "t",
        "to": "specs",
        "close": "done",
        "pipeline": "crm",
    }
    assert _dry("pull") == {"command": "refine.pull"}


def test_refine_open_serves_the_survey_it_opened(
    tmp_path: Path, committed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Refine] = []

    def serve(
        refine: Refine, _listen: str, ready: Callable[[Listening], None], _reach: Reach
    ) -> None:
        opened.append(refine)
        ready(Listening("http://127.0.0.1:8750", None, None))

    monkeypatch.setattr(api, "serve", serve)
    out = io.StringIO()
    argv = ["--json", "refine", "open", "--survey", str(committed), "--state", str(tmp_path / "s")]
    assert cli.main(argv, stdin=io.StringIO(), stdout=out) == ExitCode.SUCCESS
    answer = json.loads(out.getvalue())
    assert (answer["command"], answer["seq"], answer["closed"]) == ("refine.open", 2, False)
    (refine,) = opened
    assert refine.owner.kind is ActorKind.HUMAN
    with Survey.open(tmp_path / "s" / EVENTS) as survey:
        assert survey.state.seq == 2


@pytest.mark.parametrize("pin", [b"", b"x" * 31, b"x" * 33])
def test_an_unchecked_tls_context_needs_a_whole_pin(pin: bytes) -> None:
    # The pinned connection turns the usual certificate checks off, so it needs a whole pin.
    with pytest.raises(ValueError, match="32-byte SHA-256 digest"):
        Session("https://127.0.0.1:1", pin=pin).call("/survey")


def test_a_fingerprint_refuses_plain_http() -> None:
    fingerprint = ":".join(["AB"] * 32)
    with pytest.raises(PullError, match="pins an https:// session"):
        Session.find("http://127.0.0.1:8750", "ddr_x", fingerprint)


def test_a_pull_follows_no_redirect(tmp_path: Path) -> None:
    seen: list[str | None] = []

    async def elsewhere(request: Request) -> JSONResponse:
        seen.append(request.headers.get("authorization"))
        return JSONResponse({})

    async def moved(request: Request) -> RedirectResponse:
        del request
        return RedirectResponse(target, status_code=302)

    with served(Starlette(routes=[Route("/{rest:path}", elsewhere)])) as other:
        target = f"{_url(other)}/survey/events.jsonl"
        app = Starlette(routes=[Route("/survey/events.jsonl", moved)])
        with served(app) as client, pytest.raises(PullError, match="refused \\(302\\)") as found:
            pull(Session(_url(client), "ddr_secret"), tmp_path)
    assert f"a redirect to {target}, which datadouble never follows with a token" in str(
        found.value
    )
    assert seen == []


def test_only_a_pull_that_asks_is_recorded(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    with served(application(refine, AsOwner(refine))) as client:
        assert client.get("/survey/events.jsonl").status_code == 200
        assert client.head("/survey/events.jsonl?record=true").status_code == 200
        assert get(client, "/survey")["pulled"].value is None
        pull(Session(_url(client)), tmp_path)
        assert number(get(client, "/survey")["pulled"]["seq"]) == 1
    refine.stop()


def test_a_pull_refuses_another_pipelines_session(tmp_path: Path) -> None:
    refine = Refine.start(tmp_path / "state", NEW)
    with served(application(refine, AsOwner(refine))) as client:
        session = Session(_url(client))
        with pytest.raises(PullError, match="holds the crm survey, not shop's"):
            pull(session, tmp_path, pipeline="shop")
        with pytest.raises(PullError, match="holds the crm survey, not shop's"):
            pull(session, tmp_path, close="done", pipeline="shop")
        # The refused close closed nothing.
        assert not refine.closed
        assert not (tmp_path / "crm.survey").exists()
        (tmp_path / "shop.survey").mkdir()
        (tmp_path / "web.survey").mkdir()
        message = r"holds surveys of shop, web and none of crm; check the session's URL"
        with pytest.raises(PullError, match=message):
            pull(session, tmp_path)
        assert not (tmp_path / "crm.survey").exists()
        pull(session, tmp_path, pipeline="crm")
        # Once the directory holds crm's survey too, a pull needs no --pipeline.
        pull(session, tmp_path)
    refine.stop()


def test_a_url_in_a_message_carries_no_token() -> None:
    with pytest.raises(PullError) as found:
        Session.find("ftp://ana:secret@host/x?token=ddr_x#frag", None)
    assert "'ftp://host/x'" in str(found.value)
    fingerprint = ":".join(["AB"] * 32)
    with pytest.raises(PullError) as pinned:
        Session.find("http://ana:secret@host:8750/?token=ddr_x", None, fingerprint)
    assert "and http://host:8750/ is plain HTTP" in str(pinned.value)


@contextmanager
def _raw(answer: bytes) -> Generator[str]:
    """A server that reads a request, sends ``answer`` as it is, and hangs up."""
    listening = socket.create_server(("127.0.0.1", 0))

    def once() -> None:
        connection, _ = listening.accept()
        with connection:
            connection.recv(65536)
            if answer:
                connection.sendall(answer)

    thread = threading.Thread(target=once)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listening.getsockname()[1]}"
    finally:
        thread.join(10)
        listening.close()


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (b"", "Remote end closed connection without response"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{}", "IncompleteRead"),
    ],
)
def test_a_connection_that_breaks_cant_reach_the_session(answer: bytes, reason: str) -> None:
    with _raw(answer) as url, pytest.raises(PullError) as found:
        Session(url, "ddr_secret").call("/survey")
    assert str(found.value).startswith(f"can't reach the refine session at {url}: ")
    assert reason in str(found.value)
    assert "ddr_secret" not in str(found.value)
