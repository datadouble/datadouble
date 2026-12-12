# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Reaching a refine session: tokens, roles, the browser's cookie, and TLS."""

import datetime as dt
import ipaddress
import json
import socket
import ssl
import stat
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from pydantic import TypeAdapter
from test_survey_inquiries import Source
from test_survey_serve import EMAIL, HANDLING, served
from test_survey_session import NEW, Rows

from datadouble.survey import serve as serving
from datadouble.survey import tls as tlsing
from datadouble.survey.access import (
    COOKIE,
    PREFIX,
    TOKENS,
    AuthError,
    Grant,
    TokenAuth,
    TokenError,
    Tokens,
)
from datadouble.survey.model import Actor, ActorKind, Role
from datadouble.survey.serve import AsOwner, Listening, application
from datadouble.survey.session import Caller, Refine
from datadouble.survey.tls import TlsError, TlsOptions, encryption, fingerprint, generated

type Json = dict[str, object]

START = dt.datetime(2026, 12, 11, 9, 0, tzinfo=dt.UTC)
ANA = Actor(id="ana@example.com", kind=ActorKind.HUMAN)
EVERY = str(ipaddress.IPv4Address(0))
"""``0.0.0.0``: every address."""


@dataclass
class Clock:
    now: dt.datetime = field(default=START)

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    yield started
    started.wait_for_inquiries(10)
    started.stop()


@dataclass
class Session:
    """A served session with tokens, its owner's token, and its clock."""

    http: httpx.Client
    tokens: Tokens
    owner: str
    clock: Clock

    def call(
        self, method: str, path: str, token: str | None, body: Json | None = None
    ) -> httpx.Response:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        if body is None and method == "POST":
            body = {}
        return self.http.request(method, path, json=body, headers=headers)

    def issue(self, status: int = 201, **body: object) -> Json:
        response = self.call("POST", "/tokens", self.owner, body)
        assert response.status_code == status, response.text
        found: Json = response.json()
        return found

    def write(self, path: str, token: str, version: int, status: int = 200, **body: object) -> Json:
        sent: Json = {"reasoning": "as the code shows", "if_version": version, **body}
        response = self.call("POST", path, token, sent)
        assert response.status_code == status, response.text
        found: Json = response.json()
        return found


@pytest.fixture
def session(refine: Refine) -> Iterator[Session]:
    clock = Clock()
    tokens, secret = Tokens.open(refine.directory, refine.owner, clock=clock)
    assert secret is not None
    with served(application(refine, TokenAuth(tokens))) as http:
        yield Session(http, tokens, secret, clock)


def _text(value: object) -> str:
    assert isinstance(value, str)
    return value


_OBJECT = TypeAdapter(dict[str, object])


def _object(value: object) -> Json:
    return _OBJECT.validate_python(value)


def _record(found: Json) -> Json:
    return _object(found["record"])


# The owner's token


def test_the_owners_token_is_made_once_and_kept_as_a_digest(tmp_path: Path) -> None:
    clock = Clock()
    tokens, secret = Tokens.open(tmp_path, ANA, clock=clock)
    assert secret is not None
    assert secret.startswith("ddr_")
    path = tmp_path / TOKENS
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert secret.split("_", 2)[2] not in path.read_text()
    (record,) = json.loads(path.read_text())["tokens"]
    assert (record["founding"], record["role"], record["actor"]) == (
        True,
        "owner",
        {"id": "ana@example.com", "kind": "human"},
    )
    assert "expires_at" not in record
    assert tokens.check(secret).caller.actor == ANA
    # Opened again, as a restart does: the same token still works, and none is made.
    again, none = Tokens.open(tmp_path, ANA, clock=clock)
    assert none is None
    assert again.check(secret).role == "owner"
    # A new owner token revokes the old one.
    renewed, fresh = Tokens.open(tmp_path, ANA, renew=True, clock=clock)
    assert fresh is not None
    assert renewed.check(fresh).caller.actor == ANA
    with pytest.raises(AuthError, match="was revoked"):
        renewed.check(secret)
    # A session with a new owner gives the new owner a token of their own.
    ben = Actor(id="ben", kind=ActorKind.HUMAN)
    moved, theirs = Tokens.open(tmp_path, ben, clock=clock)
    assert theirs is not None
    assert moved.check(theirs).caller.actor == ben
    with pytest.raises(AuthError, match="was revoked"):
        moved.check(fresh)


def test_a_token_file_that_isnt_one_stops_the_session(tmp_path: Path) -> None:
    (tmp_path / TOKENS).write_text('{"tokens": "everyone"}')
    with pytest.raises(TokenError, match="is not a refine session's token file"):
        Tokens.open(tmp_path, ANA)


# Refusals


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({}, "this session needs a token: send Authorization: Bearer <token>"),
        ({"Authorization": "Basic YW5hOnB3"}, "takes the form: Bearer <token>"),
        ({"Authorization": "Bearer"}, "takes the form: Bearer <token>"),
        ({"Authorization": "Bearer not-a-token"}, "not one this session issued"),
        ({"Authorization": "Bearer ddr_0000000000000000_guess"}, "not one this session issued"),
    ],
)
def test_a_caller_without_a_good_token_is_refused(
    session: Session, headers: dict[str, str], message: str
) -> None:
    response = session.http.get("/survey", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer realm="datadouble refine"'
    assert response.json()["error"] == "unauthorized"
    assert message in response.json()["message"]
    for value in headers.values():
        secret = value.partition(" ")[2]
        assert not secret or secret not in response.text


def test_a_wrong_secret_for_a_real_token_is_refused(session: Session) -> None:
    ident = session.owner.split("_")[1]
    response = session.call("GET", "/me", f"ddr_{ident}_wrong")
    assert response.status_code == 401
    assert "not one this session issued" in response.json()["message"]
    assert "wrong" not in response.text


# Roles


def test_a_contributor_proposes_but_doesnt_decide(session: Session) -> None:
    issued = session.issue(holder="ben@example.com", kind="human")
    ben = _text(issued["token"])
    assert _record(issued)["role"] == "contributor"
    assert "digest" not in _record(issued)
    me = session.call("GET", "/me", ben).json()
    assert (me["actor"], me["role"]) == ({"id": "ben@example.com", "kind": "human"}, "contributor")
    # The audit actor comes from the token.
    proposed = session.write("/decisions", ben, 0, subject=EMAIL, choice=HANDLING)
    event = _object(proposed["event"])
    assert event["actor"] == {"id": "ben@example.com", "kind": "human"}
    seq = event["seq"]
    version = proposed["version"]
    assert isinstance(version, int)
    for path in (f"/decisions/{seq}/accept", f"/decisions/{seq}/reject"):
        refused = session.write(path, ben, version, 403)
        assert refused["error"] == "forbidden"
        assert "is a contributor at crm.contacts.email, and only a decider may" in _text(
            refused["message"]
        )
    session.write(f"/decisions/{seq}/supersede", ben, version, 403)
    session.write("/close", ben, 1, 403)
    # Adding a code base reads the server's files and its credentials, so only an owner may.
    session.write("/code", ben, 0, 403, name="web-app", location="/srv/web-app")
    session.write("/code/web-app/remove", ben, 0, 403)
    assert session.call("GET", "/tokens", ben).status_code == 403
    assert (
        session.call("POST", "/tokens", ben, {"holder": "eve", "kind": "human"}).status_code == 403
    )
    session.write(f"/decisions/{seq}/accept", session.owner, version)


def test_the_owner_lists_and_revokes_tokens(session: Session) -> None:
    ben = session.issue(holder="ben@example.com", kind="human", role="owner", expires_in_hours=1)
    ident = _text(_record(ben)["id"])
    listed = session.call("GET", "/tokens", session.owner).json()["tokens"]
    assert [(t["actor"]["id"], t["role"], t["live"]) for t in listed] == [
        ("ana@example.com", "owner", True),
        ("ben@example.com", "owner", True),
    ]
    assert all("digest" not in t for t in listed)
    assert listed[1]["expires_at"] == "2026-12-11T10:00:00Z"
    revoked = session.call("POST", f"/tokens/{ident}/revoke", session.owner)
    assert revoked.status_code == 200
    assert revoked.json()["record"]["live"] is False
    again = session.call("POST", f"/tokens/{ident}/revoke", session.owner)
    assert again.json()["record"]["revoked_at"] == revoked.json()["record"]["revoked_at"]
    refused = session.call("GET", "/survey", _text(ben["token"]))
    assert refused.status_code == 401
    assert f"token {ident} was revoked" in refused.json()["message"]
    founding = session.owner.split("_")[1]
    kept = session.call("POST", f"/tokens/{founding}/revoke", session.owner)
    assert kept.status_code == 422
    assert "--new-owner-token" in kept.json()["message"]
    missing = session.call("POST", "/tokens/abcdefabcdefabcd/revoke", session.owner)
    assert missing.status_code == 404


def test_a_token_stops_working_when_it_expires(session: Session) -> None:
    ben = _text(session.issue(holder="ben", kind="human", expires_in_hours=2)["token"])
    session.clock.now = START + dt.timedelta(hours=1, minutes=59)
    assert session.call("GET", "/survey", ben).status_code == 200
    session.clock.now = START + dt.timedelta(hours=2)
    expired = session.call("GET", "/survey", ben)
    assert expired.status_code == 401
    assert "has expired" in expired.json()["message"]


def test_an_agent_acts_for_its_sponsor_while_the_sponsor_holds_a_token(session: Session) -> None:
    mine = session.issue(holder="helper", kind="agent", model="gpt-5.4")
    assert _record(mine)["actor"] == {
        "id": "helper",
        "kind": "agent",
        "model": "gpt-5.4",
        "sponsor": "ana@example.com",
    }
    ben = session.issue(holder="ben", kind="human")
    theirs = session.issue(holder="scout", kind="agent", model="claude-x", sponsor="ben")
    scout = _text(theirs["token"])
    written = session.write("/decisions", scout, 0, subject=EMAIL, choice=HANDLING)
    event = _object(written["event"])
    assert event["actor"] == {"id": "scout", "kind": "agent", "model": "claude-x", "sponsor": "ben"}
    session.write("/close", scout, 1, 403)
    session.call("POST", f"/tokens/{_text(_record(ben)['id'])}/revoke", session.owner)
    orphaned = session.call("GET", "/survey", scout)
    assert orphaned.status_code == 401
    assert "acts for ben, who no longer holds a live token" in orphaned.json()["message"]
    refused = session.issue(422, holder="other", kind="agent", model="m", sponsor="ben")
    assert "ben holds no live token, so can't sponsor an agent" in _text(refused["message"])


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({"holder": "helper", "kind": "agent", "model": "m", "role": "owner"}, "a contributor's"),
        ({"holder": "helper", "kind": "agent"}, "names the model the agent runs on"),
        ({"holder": "ben", "kind": "human", "model": "m"}, "names no model and no sponsor"),
        ({"holder": "session/x", "kind": "session"}, "a person's (human) or an agent's"),
        ({"holder": "ben", "kind": "human", "expires_in_hours": 0}, "greater than or equal"),
        ({"holder": "Ben Smith", "kind": "human"}, "should match pattern"),
    ],
)
def test_a_token_that_cant_be_issued(session: Session, body: Json, problem: str) -> None:
    refused = session.issue(422, **body)
    assert refused["error"] == "invalid_request"
    assert problem in json.dumps(refused["details"])


# The browser


def test_a_browser_keeps_its_token_in_a_cookie(session: Session) -> None:
    http = session.http
    opened = http.get(f"/events?since=1&token={session.owner}")
    assert opened.status_code == 303
    assert opened.headers["location"] == "/events?since=1"
    assert opened.headers["cache-control"] == "no-store"
    assert opened.headers["referrer-policy"] == "no-referrer"
    cookie = opened.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" not in cookie
    assert http.get("/me").json()["role"] == "owner"
    with http.stream("GET", "/events/stream?since=0") as stream:
        assert stream.status_code == 200
        assert next(stream.iter_lines()) == "id: 1"
    body = {"subject": EMAIL, "choice": HANDLING, "reasoning": "r", "if_version": 0}
    forged = http.post("/decisions", json=body)
    assert forged.status_code == 403
    assert "must come from the session's own page" in forged.json()["message"]
    elsewhere = http.post("/decisions", json=body, headers={"Origin": "https://elsewhere.example"})
    assert elsewhere.status_code == 403
    own = f"http://{http.base_url.netloc.decode()}"
    assert http.post("/decisions", json=body, headers={"Origin": own}).status_code == 200


def test_a_browser_with_a_bad_token_gets_no_cookie(session: Session) -> None:
    refused = session.http.get("/?token=ddr_nope")
    assert refused.status_code == 401
    assert "set-cookie" not in refused.headers
    assert COOKIE not in session.http.cookies


def test_an_embedded_api_without_tokens_has_no_token_endpoints(refine: Refine) -> None:
    with served(application(refine, AsOwner(refine))) as http:
        assert http.get("/me").json() == {
            "actor": {"id": "ana@example.com", "kind": "human"},
            "role": "owner",
            "granted": {"roles": [], "agents": []},
            "token": None,
        }
        for response in (
            http.get("/tokens"),
            http.get("/?token=x"),
            http.post("/tokens/x/revoke", json={}),
        ):
            assert response.status_code == 404
            assert "has no tokens" in response.json()["message"]


# The guard: host, origin and body type, before any token


def test_a_request_naming_another_host_is_refused(session: Session) -> None:
    port = session.http.base_url.port
    for name in ("localhost", "127.0.0.1", "[::1]"):
        headers = {"Host": f"{name}:{port}", "Authorization": f"Bearer {session.owner}"}
        response = session.http.get("/me", headers=headers)
        assert response.status_code == 200, name
    for host in ("rebound.example.com", f"rebound.example.com:{port}", "10.1.2.3", "[::1"):
        # Refused before the token is read, so even a good token doesn't help.
        response = session.http.get(
            "/me", headers={"Host": host, "Authorization": f"Bearer {session.owner}"}
        )
        assert response.status_code == 421, host
        assert response.json()["error"] == "misdirected"
        assert session.owner not in response.text


def test_a_request_from_another_sites_page_is_refused(session: Session) -> None:
    own = f"http://{session.http.base_url.netloc.decode()}"
    bearer = {"Authorization": f"Bearer {session.owner}"}
    assert session.http.get("/me", headers={**bearer, "Origin": own}).status_code == 200
    for origin in ("https://attacker.example", "null", own.replace("http:", "https:")):
        response = session.http.get("/me", headers={**bearer, "Origin": origin})
        assert response.status_code == 403, origin
        assert "another site's page" in response.json()["message"]
    # Without a token too: the guard answers first.
    assert (
        session.http.get("/me", headers={"Origin": "https://attacker.example"}).status_code == 403
    )


def test_a_post_without_a_json_body_is_refused(session: Session) -> None:
    body = json.dumps({"subject": EMAIL, "choice": HANDLING, "reasoning": "r", "if_version": 0})
    bearer = {"Authorization": f"Bearer {session.owner}"}
    for media in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None):
        headers = bearer if media is None else {**bearer, "Content-Type": media}
        response = session.http.post("/decisions", content=body, headers=headers)
        assert response.status_code == 415, media
        assert response.json()["error"] == "unsupported_media_type"
    typed = {**bearer, "Content-Type": "Application/JSON; charset=utf-8"}
    assert session.http.post("/decisions", content=body, headers=typed).status_code == 200


def test_the_guard_applies_with_the_test_authorizer_too(refine: Refine) -> None:
    with served(application(refine, AsOwner(refine))) as http:
        assert http.get("/me", headers={"Host": "rebound.example.com"}).status_code == 421
        assert http.get("/me", headers={"Origin": "https://attacker.example"}).status_code == 403
        assert (
            http.post("/close", content=b"{}", headers={"Content-Type": "text/plain"}).status_code
            == 415
        )


def test_beyond_loopback_any_address_is_a_known_host(refine: Refine) -> None:
    guard = serving.guard_for(EVERY)
    with served(application(refine, AsOwner(refine), guard=guard)) as http:
        assert http.get("/me", headers={"Host": "10.1.2.3:8750"}).status_code == 200
        assert http.get("/me", headers={"Host": "[fd00::5]:8750"}).status_code == 200
        assert http.get("/me", headers={"Host": "rebound.example.com"}).status_code == 421


def test_a_session_answers_to_its_own_names() -> None:
    loopback = serving.guard_for("127.0.0.1", ("Tunnel.Example.com",))
    assert not loopback.any_address
    assert loopback.names == {"localhost", "127.0.0.1", "::1", "tunnel.example.com"}
    every = serving.guard_for(EVERY)
    assert every.any_address
    assert {socket.gethostname().lower(), socket.getfqdn().lower(), EVERY} <= every.names
    named = serving.guard_for("refine.example.com")
    assert named.any_address
    assert any(name == "refine.example.com" for name in named.names)


# TLS


def test_loopback_serves_plain_http_and_beyond_it_a_generated_certificate(tmp_path: Path) -> None:
    said: list[str] = []
    assert encryption(TlsOptions(), "127.0.0.1", tmp_path, said.append) is None
    assert encryption(TlsOptions(), "localhost", tmp_path, said.append) is None
    made = encryption(TlsOptions(), EVERY, tmp_path, said.append)
    assert made is not None
    assert made.generated
    assert made.cert == tmp_path / "tls" / "cert.pem"
    assert stat.S_IMODE(made.key.stat().st_mode) == 0o600
    assert made.fingerprint == fingerprint(made.cert)
    assert len(made.fingerprint.split(":")) == 32
    # Kept across restarts, so the fingerprint stays the same.
    again = encryption(TlsOptions(), "10.1.2.3", tmp_path, said.append)
    assert again is not None
    assert again.fingerprint == made.fingerprint
    named = encryption(TlsOptions(), "refine.example.com", tmp_path, said.append)
    assert named is not None
    assert said == []


def test_a_session_on_every_address_shows_this_machines_name() -> None:
    assert serving.shown_host(EVERY) == socket.gethostname()
    assert serving.shown_host("::") == socket.gethostname()
    assert serving.shown_host("::1") == "[::1]"
    assert serving.shown_host("refine.example.com") == "refine.example.com"


def test_a_generated_certificate_names_the_host_and_is_made_again_near_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = generated(tmp_path, "10.1.2.3")
    loaded = x509.load_pem_x509_certificate(first.cert.read_bytes())
    names = loaded.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    assert {str(a) for a in names.get_values_for_type(x509.IPAddress)} >= {
        "10.1.2.3",
        "127.0.0.1",
        "::1",
    }
    monkeypatch.setattr(tlsing, "_RENEW", dt.timedelta(days=400))
    second = generated(tmp_path, "refine.example.com")
    assert second.fingerprint != first.fingerprint
    renewed = x509.load_pem_x509_certificate(second.cert.read_bytes()).extensions
    san = renewed.get_extension_for_class(x509.SubjectAlternativeName).value
    assert any(name == "refine.example.com" for name in san.get_values_for_type(x509.DNSName))


def test_plain_http_beyond_loopback_warns(tmp_path: Path) -> None:
    said: list[str] = []
    assert encryption(TlsOptions(plain=True), "127.0.0.1", tmp_path, said.append) is None
    assert said == []
    assert encryption(TlsOptions(plain=True), EVERY, tmp_path, said.append) is None
    (warning,) = said
    assert warning.startswith("WARNING: serving plain HTTP on 0.0.0.0, beyond loopback")
    assert not (tmp_path / "tls").exists()


def test_a_given_certificate_is_checked(tmp_path: Path) -> None:
    made = generated(tmp_path / "made", "127.0.0.1")
    given = encryption(TlsOptions(made.cert, made.key), "127.0.0.1", tmp_path, print)
    assert given is not None
    assert (given.generated, given.fingerprint) == (False, made.fingerprint)
    other = generated(tmp_path / "other", "127.0.0.1")
    cases = [
        (TlsOptions(cert=made.cert), "--tls-cert and --tls-key go together"),
        (TlsOptions(key=made.key), "--tls-cert and --tls-key go together"),
        (TlsOptions(made.cert, made.key, plain=True), "--no-tls serves plain HTTP"),
        (TlsOptions(made.cert, other.key), "aren't a PEM certificate and its key"),
        (TlsOptions(tmp_path / "missing.pem", made.key), "no such file or directory"),
    ]
    for options, error in cases:
        with pytest.raises(TlsError, match=error):
            encryption(options, EVERY, tmp_path, print)


def test_a_session_serves_tls_with_a_certificate(refine: Refine, tmp_path: Path) -> None:
    made = generated(tmp_path / "made", "127.0.0.1")
    ready = threading.Event()
    found: list[Listening] = []

    def listening(where: Listening) -> None:
        found.append(where)
        ready.set()

    options = TlsOptions(made.cert, made.key)
    server = threading.Thread(
        target=serving.serve,
        args=(refine, "127.0.0.1:0", listening),
        kwargs={"reach": serving.Reach(options, new_owner_token=True)},
    )
    server.start()
    assert ready.wait(10)
    (where,) = found
    assert where.url.startswith("https://127.0.0.1:")
    assert where.encryption is not None
    assert where.encryption.fingerprint == made.fingerprint
    assert where.owner_url is not None
    trust = ssl.create_default_context(cafile=made.cert)
    with httpx.Client(base_url=where.url, verify=trust, timeout=10) as http:
        opened = http.get(where.owner_url.removeprefix(where.url))
        assert opened.status_code == 303
        assert "secure" in opened.headers["set-cookie"].lower()
        token = where.owner_url.partition("?token=")[2]
        closed = http.post(
            "/close",
            json={"reasoning": "done", "if_version": 1},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert closed.status_code == 200
    server.join(10)
    assert not server.is_alive()


# A stream re-checks its token


def _stream_ends(session: Session, token: str, end: Callable[[], None]) -> list[str]:
    """Open the event stream with ``token``, run ``end``, and read until the stream ends."""
    headers = {"Authorization": f"Bearer {token}"}
    lines: list[str] = []
    with session.http.stream("GET", "/events/stream?since=0", headers=headers) as stream:
        assert stream.status_code == 200
        found = stream.iter_lines()
        lines.append(next(found))
        end()
        lines.extend(found)
    return lines


def test_a_stream_ends_when_its_token_is_revoked(session: Session) -> None:
    ben = session.issue(holder="ben@example.com", kind="human")
    ident = _text(_record(ben)["id"])

    def revoke() -> None:
        session.call("POST", f"/tokens/{ident}/revoke", session.owner)

    lines = _stream_ends(session, _text(ben["token"]), revoke)
    assert lines[0] == "id: 1"
    assert ": the token no longer works; the stream ends" in lines


def test_a_stream_ends_when_its_token_expires(session: Session) -> None:
    ben = _text(session.issue(holder="ben", kind="human", expires_in_hours=1)["token"])

    def later() -> None:
        session.clock.now = START + dt.timedelta(hours=1)

    assert ": the token no longer works; the stream ends" in _stream_ends(session, ben, later)


def test_an_agents_stream_ends_when_its_sponsor_loses_their_token(session: Session) -> None:
    ben = session.issue(holder="ben@example.com", kind="human")
    agent = session.issue(holder="helper", kind="agent", model="gpt-5.4", sponsor="ben@example.com")
    ident = _text(_record(ben)["id"])

    def revoke() -> None:
        session.call("POST", f"/tokens/{ident}/revoke", session.owner)

    lines = _stream_ends(session, _text(agent["token"]), revoke)
    assert ": the token no longer works; the stream ends" in lines


# The browser's sign-in


def _sign_in(session: Session, token: str) -> httpx.Response:
    opened = session.http.get(f"/me?token={token}")
    assert opened.status_code == 303
    return opened


def test_a_browsers_cookie_is_named_for_the_port_and_holds_no_token(session: Session) -> None:
    opened = _sign_in(session, session.owner)
    port = session.http.base_url.port
    (name,) = session.http.cookies.keys()
    assert name == f"datadouble_refine_{port}"
    value = session.http.cookies[name]
    assert value.startswith("ddb_")
    # The secret can hold "_", so check it whole, never a piece of it.
    secret = session.owner.removeprefix(PREFIX).partition("_")[2]
    assert secret not in value
    assert session.owner not in value
    assert "max-age=43200" in opened.headers["set-cookie"].lower()
    assert session.http.get("/me").json()["role"] == "owner"
    # The sign-in is no token: it doesn't work as one.
    assert session.call("GET", "/me", value).status_code == 401


def test_a_browsers_sign_in_ends_with_its_token(session: Session) -> None:
    ben = session.issue(holder="ben@example.com", kind="human", expires_in_hours=24)
    _sign_in(session, _text(ben["token"]))
    assert session.http.get("/me").json()["actor"]["id"] == "ben@example.com"
    ident = _text(_record(ben)["id"])
    session.call("POST", f"/tokens/{ident}/revoke", session.owner)
    ended = session.http.get("/me")
    assert ended.status_code == 401
    assert "sign-in is not one this session made, or it has ended" in ended.json()["message"]


def test_a_browsers_sign_in_expires_before_its_token(session: Session) -> None:
    ben = _text(session.issue(holder="ben", kind="human", expires_in_hours=2)["token"])
    opened = _sign_in(session, ben)
    # It lasts no longer than the token does.
    assert "max-age=7200" in opened.headers["set-cookie"].lower()
    _sign_in(session, session.owner)
    session.clock.now = START + dt.timedelta(hours=12)
    assert session.http.get("/me").status_code == 401
    # The token itself still works.
    assert session.call("GET", "/me", session.owner).status_code == 200


def test_a_browser_signs_out(session: Session) -> None:
    _sign_in(session, session.owner)
    port = session.http.base_url.port
    value = session.http.cookies[f"datadouble_refine_{port}"]
    own = f"http://{session.http.base_url.netloc.decode()}"
    out = session.http.post("/sign-out", json={}, headers={"Origin": own})
    assert out.json() == {"signed_out": True}
    session.http.cookies.set(f"datadouble_refine_{port}", value)
    assert session.http.get("/me").status_code == 401
    bearer = session.call("POST", "/sign-out", session.owner)
    assert bearer.json() == {"signed_out": False}


def test_an_embedded_api_signs_nobody_out(refine: Refine) -> None:
    with served(application(refine, AsOwner(refine))) as http:
        assert http.post("/sign-out", json={}).json() == {"signed_out": False}


def test_a_stream_from_a_browser_ends_when_it_signs_out(session: Session) -> None:
    _sign_in(session, session.owner)
    with session.http.stream("GET", "/events/stream?since=0") as stream:
        found = stream.iter_lines()
        assert next(found) == "id: 1"
        session.tokens.sign_out(
            session.tokens.check_browser(
                session.http.cookies[f"datadouble_refine_{session.http.base_url.port}"]
            )
        )
        assert ": the token no longer works; the stream ends" in list(found)


# A proxy that serves TLS


def test_a_page_through_a_tls_proxy_may_call_the_session(refine: Refine) -> None:
    guard = serving.guard_for("127.0.0.1", ("refine.example.com",))
    with served(application(refine, AsOwner(refine), guard=guard)) as http:
        proxied = {"Host": "refine.example.com", "Origin": "https://refine.example.com"}
        assert http.get("/me", headers=proxied).status_code == 200
        other = {"Host": "refine.example.com", "Origin": "https://attacker.example"}
        assert http.get("/me", headers=other).status_code == 403
        # Only names given with --allow-host: loopback's own https origin is still refused.
        port = http.base_url.port
        local = {"Host": f"127.0.0.1:{port}", "Origin": f"https://127.0.0.1:{port}"}
        assert http.get("/me", headers=local).status_code == 403


def test_a_browser_behind_a_tls_proxy_gets_a_secure_cookie(refine: Refine) -> None:
    tokens, secret = Tokens.open(refine.directory, refine.owner)
    assert secret is not None
    guard = serving.guard_for("127.0.0.1", ("refine.example.com",))
    with served(application(refine, TokenAuth(tokens), guard=guard)) as http:
        opened = http.get(f"/me?token={secret}", headers={"Host": "refine.example.com"})
        assert opened.status_code == 303
        assert "secure" in opened.headers["set-cookie"].lower()


# A generated certificate and its key


def test_a_generated_key_that_isnt_its_certificates_is_refused(tmp_path: Path) -> None:
    made = generated(tmp_path, "127.0.0.1")
    other = generated(tmp_path / "other", "127.0.0.1")
    made.key.write_bytes(other.key.read_bytes())
    with pytest.raises(TlsError, match="doesn't belong to the certificate beside it"):
        generated(tmp_path, "127.0.0.1")
    made.key.write_text("not a key", encoding="ascii")
    with pytest.raises(TlsError, match="doesn't belong to the certificate beside it"):
        generated(tmp_path, "127.0.0.1")


def test_a_grant_without_a_token_always_holds(session: Session) -> None:
    session.tokens.recheck(Grant(Caller(ANA), Role.OWNER))
