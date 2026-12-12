# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Signing people in to a refine session through their organization's OpenID Connect provider.

``refine serve --oidc FILE`` names a sign-in file: the provider's issuer, the
session's client id, the environment variable that holds its client secret,
and the people who may sign in, each with the actor and role they get. A
browser then signs in with the authorization-code flow and PKCE: the session
sends it to the provider, the provider sends it back with a code, and the
session trades the code for an ID token, checks the token's signature against
the provider's published keys, its issuer, audience, expiry and nonce, and
finds the person by the token's subject or verified email. The browser gets
the same short-lived sign-in a token's URL gives it, holding no token.

Only people the file lists get in, and only humans sign in this way: agents
keep their tokens. Nothing here reaches the provider until someone signs in,
so a provider that is down never stops a session from starting.
"""

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Self

import jwt
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from datadouble.survey.model import Actor, ActorId, ActorKind, Role
from datadouble.survey.tls import is_loopback

_PENDING_MINUTES = 10
"""How long a browser has to come back from the provider."""
_MOST_PENDING = 1000
"""Sign-ins under way at once; past that, the oldest are forgotten."""
_TIMEOUT = 10
"""Seconds a call to the provider may take."""
_MOST_BYTES = 1 << 20
_LEEWAY = 60
_MOST_HEADER = 8192
"""The longest encoded token header read, in characters; real ones are a few dozen."""
_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")
"""Seconds of clock difference with the provider an ID token's times allow."""
_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
"""The signatures an ID token may have: public-key ones only, never ``none`` or a shared secret."""


class OidcError(Exception):
    """A sign-in that failed, with the HTTP status and the API's error code to answer with."""

    def __init__(self, status: int, code: str, message: str) -> None:
        """A failure answered with ``status`` and ``code``."""
        self.status = status
        self.code = code
        super().__init__(message)


_HEADER = TypeAdapter(dict[str, JsonValue])


def token_header(token: str) -> dict[str, JsonValue]:
    """The header of a compact JWT, read only to choose the key and algorithm to verify it with.

    It is the token's first segment, base64url-encoded JSON, and nothing in it
    is trusted: the signature check that follows uses the algorithm only if the
    provider offers it and the session takes it.
    """
    segment, dot, _ = token.partition(".")
    if dot and len(segment) <= _MOST_HEADER and _SEGMENT.match(segment):
        padded = segment + "=" * (-len(segment) % 4)
        try:
            return _HEADER.validate_json(base64.urlsafe_b64decode(padded))
        except ValueError:
            pass
    message = "the ID token's header is not a base64url-encoded JSON object"
    raise OidcError(401, "unauthorized", message)


class OidcFileError(OidcError):
    """A sign-in file a session can't use."""

    def __init__(self, message: str) -> None:
        """A sign-in file refused with ``message``."""
        super().__init__(500, "oidc_file", message)


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class Person(_Model):
    """Someone who may sign in: who the provider says they are, and who they are in the survey."""

    subject: Annotated[str, Field(min_length=1, max_length=255)] | None = None
    """The ID token's ``sub``: the provider's own id for the person."""
    email: (
        Annotated[str, Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")] | None
    ) = None
    """An address the provider has verified for the person; matched without regard to case."""
    actor: ActorId | None = None
    """Who they act as in the survey; by default, their email in lower case."""
    role: Role = Role.CONTRIBUTOR

    @model_validator(mode="after")
    def _named(self) -> Self:
        if (self.subject is None) == (self.email is None):
            message = "a person is found by their subject or their email, and only one"
            raise ValueError(message)
        if self.actor is None and self.email is None:
            message = "a person found by their subject names the actor they act as"
            raise ValueError(message)
        return self

    @property
    def acts_as(self) -> Actor:
        """The actor the person's events name."""
        name = self.actor or (self.email or "").lower()
        return Actor(id=name, kind=ActorKind.HUMAN)


class SignInFile(_Model):
    """A sign-in file, as ``refine serve --oidc`` reads it."""

    issuer: Annotated[str, Field(min_length=1, max_length=1000)]
    """The provider's issuer URL; its discovery document is at
    ``/.well-known/openid-configuration`` under it."""
    client_id: Annotated[str, Field(min_length=1, max_length=255)]
    client_secret_env: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")] | None = None
    """The environment variable that holds the client secret; none for a public client."""
    redirect_url: Annotated[str, Field(min_length=1, max_length=1000)] | None = None
    """Where the provider sends a browser back: the session's ``/oidc/callback`` as the
    provider knows it. By default, the session's own address."""
    scopes: tuple[Annotated[str, Field(pattern=r"^[\x21-\x7e]{1,100}$")], ...] = (
        "openid",
        "email",
    )
    people: tuple[Person, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for url in (self.issuer, self.redirect_url):
            if url is not None:
                _check_url(url)
        if "openid" not in self.scopes:
            message = "scopes include openid"
            raise ValueError(message)
        actors = [person.acts_as.id for person in self.people]
        if len(set(actors)) != len(actors):
            message = "each person acts as an actor no other person does"
            raise ValueError(message)
        return self


def _check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    loopback = parts.hostname is not None and is_loopback(parts.hostname)
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        message = f"{url} is not an https URL; only a provider on loopback may use http"
        raise ValueError(message)


@dataclass(frozen=True, slots=True)
class Settings:
    """A sign-in file, read, with its client secret."""

    file: SignInFile
    credential: str | None
    """The client secret; none for a public client."""


def load(path: Path, environ: Mapping[str, str]) -> Settings:
    """Read the sign-in file at ``path``, and its client secret from ``environ``."""
    try:
        raw: object = yaml.safe_load(path.read_text(encoding="utf-8"))
        # Read as JSON reads it, so lists and role names take their types as an API body's do.
        file = SignInFile.model_validate_json(json.dumps(raw, default=str))
    except (OSError, yaml.YAMLError) as error:
        message = f"can't read the sign-in file {path}: {error}"
        raise OidcFileError(message) from None
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in item['loc']) or '(file)'}: {item['msg']}"
            for item in error.errors(include_url=False)
        )
        message = f"the sign-in file {path} is not valid: {problems}"
        raise OidcFileError(message) from None
    secret = None
    if file.client_secret_env is not None:
        secret = environ.get(file.client_secret_env)
        if not secret:
            message = (
                f"the sign-in file {path} reads its client secret from {file.client_secret_env},"
                " which is not set"
            )
            raise OidcFileError(message)
    return Settings(file, secret)


@dataclass(frozen=True, slots=True)
class Call:
    """A call to the provider: a GET, or with ``form``, a POST of the form."""

    url: str
    form: Mapping[str, str] | None = None
    headers: Mapping[str, str] = field(default_factory=dict[str, str])


type Fetch = Callable[[Call], bytes]
"""Makes a call to the provider and returns its body; raises :class:`OidcError` on failure."""


def fetch(call: Call) -> bytes:
    """Make ``call`` and return the body of its answer, at most 1 MiB."""
    data = None if call.form is None else urllib.parse.urlencode(call.form).encode()
    request = urllib.request.Request(  # noqa: S310 - the sign-in file names it; https or loopback
        call.url, data, dict(call.headers)
    )
    opener = urllib.request.urlopen
    try:
        with opener(request, timeout=_TIMEOUT) as answer:
            body: bytes = answer.read(_MOST_BYTES + 1)
    except urllib.error.HTTPError as error:
        message = f"the provider answered {call.url} with HTTP {error.code}"
        raise OidcError(502, "provider", message) from None
    except (urllib.error.URLError, OSError) as error:
        message = f"can't reach the provider at {call.url}: {error}"
        raise OidcError(502, "provider", message) from None
    if len(body) > _MOST_BYTES:
        message = f"the provider's answer from {call.url} is larger than 1 MiB"
        raise OidcError(502, "provider", message)
    return body


def _json(body: bytes, what: str) -> dict[str, JsonValue]:
    try:
        found: JsonValue = json.loads(body)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        message = f"the provider's {what} is not a JSON object"
        raise OidcError(502, "provider", message)
    return found


def _text(document: Mapping[str, JsonValue], name: str, what: str) -> str:
    value = document.get(name)
    if not isinstance(value, str) or not value:
        message = f"the provider's {what} has no {name}"
        raise OidcError(502, "provider", message)
    return value


@dataclass(frozen=True, slots=True)
class _Pending:
    binding: str
    """The digest of the secret the browser's cookie holds, so only that browser finishes."""
    verifier: str
    nonce: str
    redirect: str
    expires_at: dt.datetime


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Oidc:
    """A session's sign-in through its organization's provider. Safe to use from any thread."""

    def __init__(
        self,
        settings: Settings,
        fetcher: Fetch = fetch,
        clock: Callable[[], dt.datetime] = _now,
    ) -> None:
        """Sign people in as ``settings`` says, calling the provider with ``fetcher``."""
        self.settings = settings
        self._fetch = fetcher
        self._clock = clock
        self._mutex = threading.Lock()
        self._pending: dict[str, _Pending] = {}
        self._discovery: dict[str, JsonValue] | None = None
        self._keys: jwt.PyJWKSet | None = None

    def redirect_url(self, own: str) -> str:
        """Where the provider sends a browser back: the file's URL, or ``own``."""
        return self.settings.file.redirect_url or own

    def begin(self, redirect: str) -> tuple[str, str]:
        """Start a sign-in: the provider's URL to send the browser to, and its cookie's secret."""
        endpoint = _text(self._discovered(), "authorization_endpoint", "discovery document")
        state = secrets.token_urlsafe(32)
        binding = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        nonce = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": self.settings.file.client_id,
                "redirect_uri": redirect,
                "scope": " ".join(self.settings.file.scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge.rstrip(b"=").decode(),
                "code_challenge_method": "S256",
            }
        )
        with self._mutex:
            now = self._clock()
            ends = now + dt.timedelta(minutes=_PENDING_MINUTES)
            self._pending = {k: p for k, p in self._pending.items() if p.expires_at > now}
            while len(self._pending) >= _MOST_PENDING:
                del self._pending[next(iter(self._pending))]
            self._pending[state] = _Pending(_digest(binding), verifier, nonce, redirect, ends)
        joiner = "&" if urllib.parse.urlsplit(endpoint).query else "?"
        return f"{endpoint}{joiner}{query}", binding

    def finish(self, state: str, code: str, binding: str | None) -> Person:
        """Finish a sign-in the provider sent back with ``state`` and ``code``: who signed in."""
        with self._mutex:
            pending = self._pending.pop(state, None)
        if (
            pending is None
            or binding is None
            or not hmac.compare_digest(pending.binding, _digest(binding))
        ):
            message = (
                "this sign-in is not one this browser started here, or it was already used;"
                " start again at /oidc/sign-in"
            )
            raise OidcError(401, "unauthorized", message)
        if self._clock() >= pending.expires_at:
            message = "the sign-in took too long; start again at /oidc/sign-in"
            raise OidcError(401, "unauthorized", message)
        claims = self._verified(self._exchange(code, pending), pending.nonce)
        return self._person(claims)

    def _discovered(self) -> dict[str, JsonValue]:
        with self._mutex:
            known = self._discovery
        if known is not None:
            return known
        issuer = self.settings.file.issuer
        url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
        found = _json(self._fetch(Call(url)), "discovery document")
        if found.get("issuer") != issuer:
            message = f"the provider's discovery document names another issuer than {issuer}"
            raise OidcError(502, "provider", message)
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            try:
                _check_url(_text(found, name, "discovery document"))
            except ValueError as error:
                message = f"the provider's discovery document's {name}: {error}"
                raise OidcError(502, "provider", message) from None
        with self._mutex:
            self._discovery = found
        return found

    def _exchange(self, code: str, pending: _Pending) -> str:
        """Trade ``code`` for an ID token at the provider's token endpoint."""
        endpoint = _text(self._discovered(), "token_endpoint", "discovery document")
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect,
            "code_verifier": pending.verifier,
        }
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        }
        file = self.settings.file
        if self.settings.credential is None:
            form["client_id"] = file.client_id
        else:
            pair = f"{urllib.parse.quote(file.client_id, safe='')}:"
            pair += urllib.parse.quote(self.settings.credential, safe="")
            headers["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
        answer = _json(self._fetch(Call(endpoint, form, headers)), "token response")
        return _text(answer, "id_token", "token response")

    def _key(self, kid: str | None, *, refresh: bool) -> jwt.PyJWK:
        with self._mutex:
            keys = None if refresh else self._keys
        if keys is None:
            url = _text(self._discovered(), "jwks_uri", "discovery document")
            body = _json(self._fetch(Call(url)), "key set")
            try:
                keys = jwt.PyJWKSet.from_dict(body)
            except jwt.PyJWTError:
                message = "the provider's key set holds no key the session can use"
                raise OidcError(502, "provider", message) from None
            with self._mutex:
                self._keys = keys
        if kid is None and len(keys.keys) == 1:
            return keys.keys[0]
        try:
            return keys[kid or ""]
        except KeyError:
            if not refresh:
                return self._key(kid, refresh=True)
            message = "the ID token is signed with a key the provider doesn't publish"
            raise OidcError(401, "unauthorized", message) from None

    def _verified(self, token: str, nonce: str) -> dict[str, JsonValue]:
        """The claims of ``token``, once its signature, issuer, audience, times and nonce hold."""
        file = self.settings.file
        offered = self._discovered().get("id_token_signing_alg_values_supported")
        allowed = (
            _ALGORITHMS & {a for a in offered if isinstance(a, str)}
            if isinstance(offered, list)
            else {"RS256"}
        )
        try:
            header = token_header(token)
            algorithm = header.get("alg")
            if algorithm not in allowed:
                message = f"the ID token is signed with {algorithm}, which the session won't take"
                raise OidcError(401, "unauthorized", message)
            kid = header.get("kid")
            key = self._key(kid if isinstance(kid, str) else None, refresh=False)
            claims: dict[str, JsonValue] = jwt.decode(
                token,
                key.key,
                algorithms=[str(algorithm)],
                audience=file.client_id,
                issuer=file.issuer,
                leeway=_LEEWAY,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as error:
            message = f"the ID token doesn't hold: {error}"
            raise OidcError(401, "unauthorized", message) from None
        audience = claims.get("aud")
        if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != file.client_id:
            message = "the ID token names other audiences and was not issued to this session"
            raise OidcError(401, "unauthorized", message)
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(
            str(claims["nonce"]), nonce
        ):
            message = "the ID token's nonce is not the one this sign-in sent"
            raise OidcError(401, "unauthorized", message)
        return claims

    def _person(self, claims: Mapping[str, JsonValue]) -> Person:
        """The person the file lists for the token's subject, or for its verified email."""
        people = self.settings.file.people
        subject = claims.get("sub")
        for person in people:
            if person.subject is not None and person.subject == subject:
                return person
        email = claims.get("email")
        if isinstance(email, str) and claims.get("email_verified") is True:
            for person in people:
                if person.email is not None and person.email.casefold() == email.casefold():
                    return person
        message = (
            "the provider signed you in, but this session's sign-in file doesn't list you;"
            " ask the session's owner to add you"
        )
        raise OidcError(403, "forbidden", message)
