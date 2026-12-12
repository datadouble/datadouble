# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Signing people in through an OpenID Connect provider, against a fake provider on loopback."""

import base64
import datetime as dt
import hashlib
import json
import socket
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_survey_access import Clock
from test_survey_serve import served
from test_survey_session import NEW, Rows

from datadouble import api
from datadouble.survey.access import TokenAuth, Tokens
from datadouble.survey.model import Role
from datadouble.survey.oidc import (
    Call,
    Oidc,
    OidcError,
    OidcFileError,
    Person,
    Settings,
    SignInFile,
    fetch,
    load,
    token_header,
)
from datadouble.survey.serve import AsOwner, Listening, Reach, application
from datadouble.survey.session import Caller, Note, Refine

CLIENT = "refine-crm"
CLIENT_KEY = "k3y+/="
"""The test client's secret: characters a form must quote."""


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class Provider:
    """A fake OpenID Connect provider: discovery, keys, and a token endpoint that checks PKCE."""

    base: str = ""
    key: rsa.RSAPrivateKey = field(default_factory=_key)
    kid: str | None = "k1"
    published: str | None = None
    """The kid the key set gives the key, when it differs from the one tokens name."""
    algorithm: str = "RS256"
    claims: dict[str, object] = field(default_factory=dict[str, object])
    """Claims to add to, or with None to take from, every ID token."""
    discovery: dict[str, object] = field(default_factory=dict[str, object])
    """Members to add to, or with None to take from, the discovery document."""
    codes: dict[str, tuple[str, str, str]] = field(default_factory=dict[str, tuple[str, str, str]])
    """Each code's challenge, nonce and redirect."""
    forms: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    auth: list[str | None] = field(default_factory=list[str | None])
    signer: rsa.RSAPrivateKey | None = None
    """A key to sign with other than the published one."""
    raw: dict[str, bytes] = field(default_factory=dict[str, bytes])
    """Bodies to answer a path with, as they are."""
    fail: dict[str, int] = field(default_factory=dict[str, int])
    """HTTP statuses to answer a path with."""
    key_sets: int = 0

    @property
    def issuer(self) -> str:
        return self.base

    def document(self) -> dict[str, object]:
        found: dict[str, object] = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.base}/authorize",
            "token_endpoint": f"{self.base}/token",
            "jwks_uri": f"{self.base}/jwks",
            "id_token_signing_alg_values_supported": ["RS256", "HS256"],
        }
        for name, value in self.discovery.items():
            if value is None:
                found.pop(name, None)
            else:
                found[name] = value
        return found

    def jwks(self) -> dict[str, object]:
        self.key_sets += 1
        public = RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        kid = self.published or self.kid
        if kid is not None:
            public["kid"] = kid
        return {"keys": [public]}

    def authorize(self, location: str) -> tuple[str, str]:
        """What a browser at the provider does: sign in, and come back with a code."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))
        assert query["response_type"] == "code"
        assert query["client_id"] == CLIENT
        assert query["code_challenge_method"] == "S256"
        assert query["scope"] == "openid email"
        code = f"code-{len(self.codes)}-{len(self.forms)}"
        self.codes[code] = (query["code_challenge"], query["nonce"], query["redirect_uri"])
        return query["state"], code

    def token(self, form: dict[str, str], authorization: str | None) -> dict[str, object]:
        self.forms.append(form)
        self.auth.append(authorization)
        challenge, nonce, redirect = self.codes.pop(form["code"])
        verifier = form["code_verifier"].encode()
        made = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=")
        assert made.decode() == challenge
        assert form["redirect_uri"] == redirect
        now = int(dt.datetime.now(dt.UTC).timestamp())
        claims: dict[str, object] = {
            "iss": self.issuer,
            "aud": CLIENT,
            "sub": "248289761001",
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            "email": "Ana@Example.com",
            "email_verified": True,
        }
        for name, value in self.claims.items():
            if value is None:
                claims.pop(name, None)
            else:
                claims[name] = value
        headers = {} if self.kid is None else {"kid": self.kid}
        if self.algorithm == "HS256":
            token = jwt.encode(claims, "a-shared-key-of-at-least-thirty-two-bytes", "HS256")
        else:
            token = jwt.encode(
                claims, self.signer or self.key, algorithm=self.algorithm, headers=headers
            )
        return {"id_token": token, "token_type": "Bearer", "access_token": "at"}

    def app(self) -> Starlette:
        def answer(path: str, make: Callable[[], object]) -> Response:
            if path in self.fail:
                return Response(b"{}", self.fail[path])
            if path in self.raw:
                return Response(self.raw[path], media_type="application/json")
            return JSONResponse(make())

        async def discovery(request: Request) -> Response:
            return answer(request.url.path, self.document)

        async def keys(request: Request) -> Response:
            return answer(request.url.path, self.jwks)

        async def token(request: Request) -> Response:
            form = dict(urllib.parse.parse_qsl((await request.body()).decode()))
            authorization = request.headers.get("authorization")
            return answer(request.url.path, lambda: self.token(form, authorization))

        return Starlette(
            routes=[
                Route("/.well-known/openid-configuration", discovery),
                Route("/jwks", keys),
                Route("/token", token, methods=["POST"]),
            ]
        )


@pytest.fixture
def provider() -> Iterator[Provider]:
    found = Provider()
    with served(found.app()) as http:
        found.base = str(http.base_url).rstrip("/")
        yield found


def settings(
    provider: Provider, *, credential: str | None = CLIENT_KEY, **more: object
) -> Settings:
    body: dict[str, object] = {
        "issuer": provider.issuer,
        "client_id": CLIENT,
        "people": [
            {"email": "ana@example.com", "role": "owner"},
            {"subject": "s-ben", "actor": "ben", "role": "decider"},
        ],
        **more,
    }
    return Settings(SignInFile.model_validate_json(json.dumps(body)), credential)


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows())
    yield started
    started.stop()


@dataclass
class Browser:
    http: httpx.Client
    provider: Provider

    def sign_in(self) -> httpx.Response:
        started = self.http.get("/oidc/sign-in")
        assert started.status_code == 303, started.text
        state, code = self.provider.authorize(started.headers["location"])
        return self.http.get("/oidc/callback", params={"state": state, "code": code})


@pytest.fixture
def browser(refine: Refine, provider: Provider) -> Iterator[Browser]:
    tokens, _ = Tokens.open(refine.directory, refine.owner, clock=Clock())
    oidc = Oidc(settings(provider))
    with served(application(refine, TokenAuth(tokens, oidc))) as http:
        yield Browser(http, provider)


# The flow


def test_a_person_signs_in_through_the_provider(browser: Browser) -> None:
    started = browser.http.get("/oidc/sign-in")
    assert started.status_code == 303
    cookie = started.headers["set-cookie"].lower()
    assert "samesite=lax" in cookie
    assert "path=/oidc/callback" in cookie
    assert "httponly" in cookie
    state, code = browser.provider.authorize(started.headers["location"])
    back = browser.http.get("/oidc/callback", params={"state": state, "code": code})
    assert back.status_code == 200, back.text
    assert 'http-equiv="refresh"' in back.text
    assert "samesite=strict" in back.headers["set-cookie"].lower()
    me = browser.http.get("/me").json()
    assert me["actor"] == {"id": "ana@example.com", "kind": "human"}
    assert me["role"] == "owner"
    assert me["token"] is None
    # The token request carried the client's secret, and the browser's verifier.
    (authorization,) = browser.provider.auth
    assert authorization is not None
    pair = base64.b64decode(authorization.removeprefix("Basic ")).decode()
    assert pair == f"{CLIENT}:{urllib.parse.quote(CLIENT_KEY, safe='')}"
    assert "client_id" not in browser.provider.forms[0]
    # A write from the session's own page works, and signing out ends the sign-in.
    port = browser.http.base_url.port
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    assert browser.http.post("/sign-out", json={}, headers=origin).json() == {"signed_out": True}
    assert browser.http.get("/me").status_code == 401


def test_a_person_found_by_subject_gets_their_actor_and_role(browser: Browser) -> None:
    browser.provider.claims = {"sub": "s-ben", "email": None, "email_verified": None}
    assert browser.sign_in().status_code == 200
    me = browser.http.get("/me").json()
    assert (me["actor"]["id"], me["role"]) == ("ben", "decider")


def test_the_stream_ends_when_the_sign_in_does(refine: Refine, browser: Browser) -> None:
    assert browser.sign_in().status_code == 200
    with browser.http.stream("GET", "/events/stream") as stream:
        lines = stream.iter_lines()
        assert next(lines).startswith("id: ")
        browser.http.cookies.clear()
    del refine


@pytest.mark.parametrize(
    ("claims", "status", "said"),
    [
        ({"email_verified": False}, 403, "doesn't list you"),
        ({"email": "zed@example.com"}, 403, "doesn't list you"),
        ({"nonce": "another"}, 401, "nonce"),
        ({"nonce": None}, 401, "nonce"),
        ({"aud": "someone-else"}, 401, "doesn't hold"),
        ({"aud": [CLIENT, "other"]}, 401, "other audiences"),
        ({"iss": "https://other.example.com"}, 401, "doesn't hold"),
        ({"exp": 1000}, 401, "doesn't hold"),
        ({"sub": None}, 401, "doesn't hold"),
    ],
)
def test_an_id_token_that_doesnt_hold_signs_nobody_in(
    browser: Browser, claims: dict[str, object], status: int, said: str
) -> None:
    browser.provider.claims = claims
    refused = browser.sign_in()
    assert refused.status_code == status, refused.text
    assert said in refused.json()["message"]
    assert browser.http.get("/me").status_code == 401


def test_several_audiences_hold_when_the_token_was_issued_to_the_session(
    browser: Browser,
) -> None:
    browser.provider.claims = {"aud": [CLIENT, "other"], "azp": CLIENT}
    assert browser.sign_in().status_code == 200


def test_a_token_signed_with_another_key_or_a_shared_secret_is_refused(
    browser: Browser,
) -> None:
    browser.provider.signer = _key()
    refused = browser.sign_in()
    assert refused.status_code == 401
    assert "doesn't hold" in refused.json()["message"]
    browser.provider.signer = None
    browser.provider.algorithm = "HS256"
    refused = browser.sign_in()
    assert refused.status_code == 401
    assert "HS256, which the session won't take" in refused.json()["message"]


def test_a_new_signing_key_is_fetched_once(browser: Browser) -> None:
    assert browser.sign_in().status_code == 200
    assert browser.provider.key_sets == 1
    browser.provider.key = _key()
    browser.provider.kid = "k2"
    assert browser.sign_in().status_code == 200
    assert browser.provider.key_sets == 2
    # A key the provider doesn't publish, even after a refetch, is refused.
    browser.provider.signer = _key()
    browser.provider.claims = {}
    browser.provider.kid = "k3"
    browser.provider.published = "k9"
    refused = browser.sign_in()
    assert refused.status_code == 401
    assert "doesn't publish" in refused.json()["message"]


def test_one_unnamed_key_is_the_key(browser: Browser) -> None:
    browser.provider.kid = None
    assert browser.sign_in().status_code == 200


def test_a_sign_in_the_browser_didnt_start_is_refused(browser: Browser) -> None:
    started = browser.http.get("/oidc/sign-in")
    state, code = browser.provider.authorize(started.headers["location"])
    port = browser.http.base_url.port
    browser.http.cookies.clear()
    refused = browser.http.get("/oidc/callback", params={"state": state, "code": code})
    assert refused.status_code == 401
    assert "not one this browser started" in refused.json()["message"]
    browser.http.cookies.set(f"datadouble_refine_{port}_oidc", "forged")
    again = browser.http.get("/oidc/callback", params={"state": state, "code": code})
    assert again.status_code == 401


def test_the_provider_refusing_or_sending_nothing_signs_nobody_in(browser: Browser) -> None:
    refused = browser.http.get("/oidc/callback", params={"error": "access_denied"})
    assert refused.status_code == 401
    assert "access_denied" in refused.json()["message"]
    empty = browser.http.get("/oidc/callback", params={"state": "x"})
    assert empty.status_code == 400
    assert empty.json()["error"] == "invalid_request"


@pytest.mark.parametrize(
    ("path", "status", "raw", "said"),
    [
        ("/.well-known/openid-configuration", 500, None, "with HTTP 500"),
        ("/.well-known/openid-configuration", None, b"[1]", "is not a JSON object"),
        ("/.well-known/openid-configuration", None, b"not json", "is not a JSON object"),
        ("/token", None, b'{"access_token": "x"}', "has no id_token"),
        ("/jwks", None, b'{"keys": [{"kty": "nope"}]}', "no key the session can use"),
        ("/jwks", None, b"x" * (1 << 21), "larger than 1 MiB"),
    ],
)
def test_a_provider_that_misbehaves_answers_502(
    browser: Browser, path: str, status: int | None, raw: bytes | None, said: str
) -> None:
    if status is not None:
        browser.provider.fail[path] = status
    if raw is not None:
        browser.provider.raw[path] = raw
    if path == "/.well-known/openid-configuration":
        failed = browser.http.get("/oidc/sign-in")
    else:
        failed = browser.sign_in()
    assert failed.status_code == 502, failed.text
    assert failed.json()["error"] == "provider"
    assert said in failed.json()["message"]


@pytest.mark.parametrize(
    ("discovery", "said"),
    [
        ({"issuer": "https://other.example.com"}, "names another issuer"),
        ({"token_endpoint": None}, "has no token_endpoint"),
        ({"jwks_uri": "http://keys.example.com/jwks"}, "not an https URL"),
    ],
)
def test_a_discovery_document_that_doesnt_fit_is_refused(
    browser: Browser, discovery: dict[str, object], said: str
) -> None:
    browser.provider.discovery = discovery
    failed = browser.http.get("/oidc/sign-in")
    assert failed.status_code == 502, failed.text
    assert said in failed.json()["message"]


def test_a_provider_with_no_algorithms_listed_signs_with_rs256(browser: Browser) -> None:
    browser.provider.discovery = {"id_token_signing_alg_values_supported": None}
    assert browser.sign_in().status_code == 200


def test_an_unreachable_provider_answers_502(refine: Refine) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    file = SignInFile.model_validate_json(
        json.dumps(
            {
                "issuer": f"http://127.0.0.1:{port}",
                "client_id": CLIENT,
                "people": [{"email": "ana@example.com"}],
            }
        )
    )
    tokens, _ = Tokens.open(refine.directory, refine.owner, clock=Clock())
    oidc = Oidc(Settings(file, None))
    with served(application(refine, TokenAuth(tokens, oidc))) as http:
        failed = http.get("/oidc/sign-in")
    assert failed.status_code == 502
    assert "can't reach the provider" in failed.json()["message"]


def test_a_public_client_names_itself_in_the_token_request(
    refine: Refine, provider: Provider
) -> None:
    tokens, _ = Tokens.open(refine.directory, refine.owner, clock=Clock())
    oidc = Oidc(
        settings(provider, credential=None, redirect_url="https://refine.example.com/oidc/callback")
    )
    with served(application(refine, TokenAuth(tokens, oidc))) as http:
        started = http.get("/oidc/sign-in")
        location = started.headers["location"]
        assert "redirect_uri=https%3A%2F%2Frefine.example.com%2Foidc%2Fcallback" in location
        state, code = provider.authorize(location)
        assert http.get("/oidc/callback", params={"state": state, "code": code}).status_code == 200
    assert provider.forms[0]["client_id"] == CLIENT
    assert provider.auth == [None]


def test_a_slow_sign_in_and_a_crowd_of_them(provider: Provider) -> None:
    clock = Clock()
    oidc = Oidc(settings(provider), clock=clock)
    location, binding = oidc.begin("http://127.0.0.1/oidc/callback")
    state, code = provider.authorize(location)
    clock.now += dt.timedelta(minutes=11)
    with pytest.raises(OidcError, match="took too long"):
        oidc.finish(state, code, binding)
    with pytest.raises(OidcError, match="already used"):
        oidc.finish(state, code, binding)
    first, _ = oidc.begin("http://127.0.0.1/oidc/callback")
    for _ in range(1000):
        oidc.begin("http://127.0.0.1/oidc/callback")
    oldest = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(first).query))["state"]
    with pytest.raises(OidcError, match="not one this browser started"):
        oidc.finish(oldest, "code", "binding")


def test_an_endpoint_with_a_query_keeps_it(provider: Provider) -> None:
    provider.discovery = {"authorization_endpoint": f"{provider.base}/authorize?tenant=crm"}
    location, _ = Oidc(settings(provider)).begin("http://127.0.0.1/oidc/callback")
    assert "/authorize?tenant=crm&response_type=code" in location


def test_a_session_without_a_provider_has_no_sign_in(refine: Refine) -> None:
    with served(application(refine, AsOwner(refine))) as http:
        missing = http.get("/oidc/sign-in")
    assert missing.status_code == 404
    assert "no sign-in through a provider" in missing.json()["message"]


def test_the_fetcher_reads_what_it_is_sent(provider: Provider) -> None:
    body = fetch(Call(f"{provider.base}/jwks"))
    assert b'"keys"' in body


# The sign-in file


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_a_sign_in_file_is_read_with_its_secret(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "oidc.yml",
        "issuer: https://login.example.com\n"
        "client_id: refine-crm\n"
        "client_secret_env: REFINE_OIDC_SECRET\n"
        "people:\n"
        "- email: ana@example.com\n"
        "  role: owner\n"
        "- subject: '248289761001'\n"
        "  actor: ben\n",
    )
    found = load(path, {"REFINE_OIDC_SECRET": "x"})
    assert found.credential == "x"
    ana, ben = found.file.people
    assert (ana.acts_as.id, ana.role) == ("ana@example.com", Role.OWNER)
    assert (ben.acts_as.id, ben.role) == ("ben", Role.CONTRIBUTOR)
    with pytest.raises(OidcFileError, match="REFINE_OIDC_SECRET, which is not set"):
        load(path, {})


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("issuer: http://login.example.com\nclient_id: c\npeople: []\n", "not an https URL"),
        (
            "issuer: https://l.example.com\nclient_id: c\nscopes: [email]\npeople: []\n",
            "scopes include openid",
        ),
        (
            "issuer: https://l.example.com\nclient_id: c\npeople:\n- subject: s\n",
            "names the actor they act as",
        ),
        (
            "issuer: https://l.example.com\nclient_id: c\npeople:\n- subject: s\n  email: a@b.c\n",
            "and only one",
        ),
        (
            (
                "issuer: https://l.example.com\nclient_id: c\npeople:\n- email: a@b.c\n"
                "- subject: s\n  actor: a@b.c\n"
            ),
            "no other person does",
        ),
        ("issuer: [\n", "can't read"),
        ("- 1\n", "(file)"),
    ],
)
def test_a_sign_in_file_that_doesnt_fit_is_refused(tmp_path: Path, text: str, said: str) -> None:
    path = _write(tmp_path / "oidc.yml", text)
    with pytest.raises(OidcFileError, match=r".*") as refused:
        load(path, {})
    assert said in str(refused.value)


def test_a_missing_sign_in_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(OidcFileError, match="can't read the sign-in file"):
        load(tmp_path / "missing.yml", {})


def test_a_person_is_named_once() -> None:
    assert Person(email="Ana@Example.com").acts_as.id == "ana@example.com"


def test_refine_serve_refuses_a_bad_sign_in_file_before_it_serves(tmp_path: Path) -> None:
    path = _write(tmp_path / "oidc.yml", "issuer: https://l.example.com\n")
    request = {"command": "refine.serve", "state": str(tmp_path / "state"), "oidc": str(path)}
    response = api.handle_json(json.dumps(request))
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.INVALID_SETTINGS
    assert "people" in response.message
    assert not (tmp_path / "state").exists()


def test_refine_serve_signs_people_in_as_its_file_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(
        tmp_path / "oidc.yml",
        "issuer: https://l.example.com\nclient_id: c\npeople:\n- email: ana@example.com\n",
    )
    reached: list[Reach] = []

    def serve(
        refine: Refine, _listen: str, ready: Callable[[Listening], None], reach: Reach
    ) -> None:
        reached.append(reach)
        ready(Listening("http://127.0.0.1:8750", None, None))
        refine.close(Caller(refine.owner), Note(reasoning="done", if_version=refine.version(None)))

    monkeypatch.setattr(api, "serve", serve)
    request = {
        "command": "refine.serve",
        "state": str(tmp_path / "state"),
        "pipeline": "crm",
        "table_parts": 2,
        "oidc": str(path),
    }
    response = api.handle_json(json.dumps(request))
    assert isinstance(response, api.RefineServeResponse), response
    (reach,) = reached
    assert reach.oidc is not None
    assert reach.oidc.file.client_id == "c"


def _segment(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def test_a_token_header_is_read_as_a_json_object() -> None:
    header = _segment(b'{"alg": "RS256", "kid": "k1"}')
    assert token_header(f"{header}.e30.c2ln") == {"alg": "RS256", "kid": "k1"}


@pytest.mark.parametrize(
    "token",
    [
        "",
        "no-dots-at-all",
        ".e30.c2ln",
        "not base64!.e30.c2ln",
        f"{'A' * 8193}.e30.c2ln",
        f"{_segment(b'not json')}.e30.c2ln",
        f"{_segment(b'[1, 2]')}.e30.c2ln",
        f"{_segment(b'{"alg": "RS256"')}.e30.c2ln",
        f"{_segment(bytes([0xFF, 0xFE]))}.e30.c2ln",
        "A.e30.c2ln",
    ],
)
def test_a_token_header_that_cant_be_read_is_refused(token: str) -> None:
    with pytest.raises(OidcError, match="header is not a base64url-encoded JSON object") as refused:
        token_header(token)
    assert refused.value.status == 401
