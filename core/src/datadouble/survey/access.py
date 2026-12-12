# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Who may call a refine session: tokens, the roles they carry, and the check every request passes.

A session's owner gets a token when the session first starts, printed in an
owner URL. The owner issues tokens to other people and to agents through the
API, lists them and revokes them. A token is a random secret; the session
keeps only its SHA-256 digest, in ``tokens.json`` in the state directory,
so tokens survive a restart and a copy of the directory gives none away.

A token carries a role (:class:`~datadouble.survey.model.Role`): an
**owner** may do everything, a **decider** may also accept, reject and
supersede decisions and place locks, and a **contributor** may read, propose,
ask, answer, run inquiries and add code. The survey's role grants add to a
person's role within the subjects they name. An agent's token is always a
contributor's, and works only while the person it acts for, its sponsor,
holds a live token.

A person may also sign a browser in through the organization's OpenID
Connect provider (:mod:`datadouble.survey.oidc`), with the actor and role the
session's sign-in file gives them; such a sign-in holds no token.
"""

import datetime as dt
import hashlib
import hmac
import json
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator
from starlette.requests import Request

from datadouble.survey.model import Actor, ActorId, ActorKind, ModelName, Role
from datadouble.survey.oidc import Oidc
from datadouble.survey.session import Caller, NotFoundError
from datadouble.survey.state import RefusedError, SurveyError
from datadouble.survey.tls import write_private

TOKENS = "tokens.json"
"""The file, in a state directory, of the digests of a session's tokens."""

COOKIE = "datadouble_refine"
"""How the cookie a browser signs in with is named, before its port: see :func:`cookie_name`."""

PREFIX = "ddr_"
"""How every token starts, so secret scanners and people can tell one when they see it."""

BROWSER_PREFIX = "ddb_"
"""How every browser sign-in starts: the credential a browser's cookie holds."""

BROWSER_HOURS = 12
"""How long a browser stays signed in, at most; never longer than its token lasts."""

_ID_LENGTH = 16
_DAY_HOURS = 24
_MOST_HOURS = 90 * _DAY_HOURS
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_UNKNOWN = "the token is not one this session issued"


class AuthError(Exception):
    """A request the authorization hook turns away, with its HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        """A refusal with ``status``, 401 or 403. The message never quotes a token."""
        self.status = status
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Grant:
    """Who a request's caller is, what they may do, and the token that says so."""

    caller: Caller
    role: Role
    token: "TokenRecord | None" = None
    browser: str | None = None
    """The id of the browser sign-in the request came with, if it came with one."""


def cookie_name(request: Request) -> str:
    """The cookie a browser signs in to the session at ``request``'s address with.

    Browsers don't keep cookies apart by port, so every server on a host
    would see one cookie name; the port in the name keeps two sessions on one
    machine from overwriting each other's sign-ins.
    """
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    return f"{COOKIE}_{port}"


class Authorize(Protocol):
    """The hook every request passes through: it says who the caller is, or refuses them."""

    def __call__(self, request: Request) -> Grant:
        """The caller of ``request`` and their role; raise :class:`AuthError` to refuse it."""
        ...


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class TokenRecord(_Model):
    """A token as the session keeps it: everything but the secret, which only its holder has."""

    id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    """The SHA-256 of the token's secret."""
    actor: Actor
    """Who the token acts as; every event its holder writes names this actor."""
    role: Role
    issued_by: ActorId
    issued_at: dt.datetime
    expires_at: dt.datetime | None = None
    """When it stops working; never, for the owner's own token."""
    revoked_at: dt.datetime | None = None
    founding: bool = False
    """The owner's token, made when the session first started."""

    def live(self, now: dt.datetime) -> bool:
        """Whether the token works at ``now``."""
        return self.revoked_at is None and (self.expires_at is None or now < self.expires_at)

    def shown(self, now: dt.datetime) -> JsonValue:
        """The record as the API shows it: no digest."""
        fields: dict[str, JsonValue] = json.loads(
            self.model_dump_json(exclude={"digest"}, exclude_none=True)
        )
        return {**fields, "live": self.live(now)}


class _File(_Model):
    format_version: Literal[1] = 1
    tokens: tuple[TokenRecord, ...] = ()


class Issue(_Model):
    """A token to issue: who holds it, their role and how long it lasts."""

    holder: ActorId
    """The person's login or address, or the agent's name."""
    kind: ActorKind
    """``human`` or ``agent``."""
    model: ModelName | None = None
    """The model an agent runs on."""
    sponsor: ActorId | None = None
    """The person an agent acts for, who must hold a live token; by default, the issuer."""
    role: Role = Role.CONTRIBUTOR
    expires_in_hours: Annotated[int, Field(ge=1, le=_MOST_HOURS)] = 7 * _DAY_HOURS

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.kind not in {ActorKind.HUMAN, ActorKind.AGENT}:
            message = "a token is a person's (human) or an agent's (agent)"
            raise ValueError(message)
        if self.kind is ActorKind.HUMAN and (self.model or self.sponsor):
            message = "a person's token names no model and no sponsor"
            raise ValueError(message)
        if self.kind is ActorKind.AGENT and not self.model:
            message = "an agent's token names the model the agent runs on"
            raise ValueError(message)
        if self.kind is ActorKind.AGENT and self.role is not Role.CONTRIBUTOR:
            message = (
                "an agent's token is a contributor's: agents propose, and people decide,"
                " close the session and issue tokens; an owner's grant lets an agent accept"
                " some kinds of decision"
            )
            raise ValueError(message)
        return self


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


_DUMMY = _digest("")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class TokenError(SurveyError):
    """A token file a session can't read."""


@dataclass(frozen=True, slots=True)
class _Browser:
    """A browser's sign-in: a short-lived credential standing in for a token in a cookie."""

    digest: str
    source: str | Actor
    """The id of the token it was made from, whose revoking ends it; or the person the
    organization's provider vouched for."""
    expires_at: dt.datetime
    role: Role = Role.CONTRIBUTOR
    """The role a provider's sign-in carries; a token's sign-in carries the token's."""


_SIGNED_OUT = "the browser's sign-in is not one this session made, or it has ended"


class Tokens:
    """A session's tokens, kept as digests in its state directory. Safe to use from any thread."""

    def __init__(
        self, path: Path, records: tuple[TokenRecord, ...], clock: Callable[[], dt.datetime]
    ) -> None:
        """Wrap ``path`` and its records; use :meth:`open`."""
        self.path = path
        self._records = {record.id: record for record in records}
        self._clock = clock
        self._mutex = threading.Lock()
        self._browsers: dict[str, _Browser] = {}
        """Browser sign-ins, kept in memory only: a restart signs every browser out."""

    @classmethod
    def open(
        cls,
        directory: Path,
        owner: Actor,
        *,
        renew: bool = False,
        clock: Callable[[], dt.datetime] = _now,
    ) -> tuple[Self, str | None]:
        """The tokens of ``directory``, and the owner's new token if this made one.

        The owner gets a token the first time, when ``renew`` asks for a new
        one (revoking the old), and when the session's owner has changed.
        """
        path = directory / TOKENS
        records: tuple[TokenRecord, ...] = ()
        if path.exists():
            try:
                records = _File.model_validate_json(path.read_bytes()).tokens
            except ValidationError:
                message = f"{path} is not a refine session's token file; move it away to start over"
                raise TokenError(message) from None
        tokens = cls(path, records, clock)
        founding = [r for r in records if r.founding and r.live(clock())]
        if founding and not renew and founding[0].actor == owner:
            return tokens, None
        with tokens._mutex:
            now = clock()
            for record in founding:
                tokens._records[record.id] = record.model_copy(update={"revoked_at": now})
            secret, _ = tokens._make(owner, Role.OWNER, owner.id, None, founding=True)
            tokens._save()
        return tokens, secret

    def _make(
        self,
        actor: Actor,
        role: Role,
        issued_by: str,
        expires_at: dt.datetime | None,
        *,
        founding: bool = False,
    ) -> tuple[str, TokenRecord]:
        ident = secrets.token_hex(_ID_LENGTH // 2)
        secret = secrets.token_urlsafe(32)
        record = TokenRecord(
            id=ident,
            digest=_digest(secret),
            actor=actor,
            role=role,
            issued_by=issued_by,
            issued_at=self._clock(),
            expires_at=expires_at,
            founding=founding,
        )
        self._records[ident] = record
        return f"{PREFIX}{ident}_{secret}", record

    def _save(self) -> None:
        records = tuple(self._records.values())
        text = _File(tokens=records).model_dump_json(indent=2, exclude_none=True)
        write_private(self.path, text.encode() + b"\n")

    def records(self) -> tuple[TokenRecord, ...]:
        """Every token, live or not, in the order they were issued."""
        with self._mutex:
            return tuple(self._records.values())

    def now(self) -> dt.datetime:
        """The time by the tokens' clock."""
        return self._clock()

    def _holds(self, person: str, now: dt.datetime) -> bool:
        """Whether ``person`` holds a live token of their own."""
        return any(
            r.actor.id == person and r.actor.kind is ActorKind.HUMAN and r.live(now)
            for r in self._records.values()
        )

    def issue(self, grant: Grant, request: Issue) -> tuple[str, TokenRecord]:
        """Issue a token, returning it and its record. The token is never shown again."""
        issuer = grant.caller.actor
        with self._mutex:
            now = self._clock()
            if request.kind is ActorKind.HUMAN:
                actor = Actor(id=request.holder, kind=request.kind)
            else:
                sponsor = request.sponsor or issuer.id
                if not self._holds(sponsor, now):
                    message = (
                        f"{sponsor} holds no live token, so can't sponsor an agent; issue the"
                        " person a token first"
                    )
                    raise RefusedError(message)
                actor = Actor(
                    id=request.holder, kind=request.kind, model=request.model, sponsor=sponsor
                )
            expires = now + dt.timedelta(hours=request.expires_in_hours)
            made = self._make(actor, request.role, issuer.id, expires)
            self._save()
            return made

    def revoke(self, ident: str) -> TokenRecord:
        """Revoke a token; the owner's own token is replaced by restarting with a new one."""
        with self._mutex:
            record = self._records.get(ident)
            if record is None:
                message = f"{ident} is not a token of this session"
                raise NotFoundError(message)
            if record.founding:
                message = (
                    "the owner's own token can't be revoked through the API; serve the session"
                    " again with --new-owner-token to replace it"
                )
                raise RefusedError(message)
            if record.revoked_at is None:
                record = record.model_copy(update={"revoked_at": self._clock()})
                self._records[ident] = record
                self._save()
            for browser in [b for b, made in self._browsers.items() if made.source == ident]:
                del self._browsers[browser]
            return record

    def check(self, token: str) -> Grant:
        """The grant ``token`` carries, or :class:`AuthError` if it carries none.

        The secret is compared with its digest in constant time, and no error
        quotes the token.
        """
        ident, _, secret = token.removeprefix(PREFIX).partition("_")
        with self._mutex:
            record = self._records.get(ident) if token.startswith(PREFIX) else None
            matched = hmac.compare_digest(
                _digest(secret), _DUMMY if record is None else record.digest
            )
            if record is None or not matched:
                raise AuthError(401, _UNKNOWN)
            return self._grant(record, self._clock())

    def _grant(self, record: TokenRecord, now: dt.datetime, browser: str | None = None) -> Grant:
        """The grant ``record`` carries at ``now``; call it holding the mutex."""
        ident = record.id
        if record.revoked_at is not None:
            message = f"token {ident} was revoked; ask the session's owner for a new one"
            raise AuthError(401, message)
        if not record.live(now):
            message = f"token {ident} has expired; ask the session's owner for a new one"
            raise AuthError(401, message)
        sponsor = record.actor.sponsor
        if sponsor is not None and not self._holds(sponsor, now):
            message = f"token {ident} acts for {sponsor}, who no longer holds a live token"
            raise AuthError(401, message)
        return Grant(Caller(record.actor, record.role), record.role, record, browser)

    def sign_in(self, token: str) -> tuple[str, dt.datetime]:
        """A browser sign-in for ``token``, and when it ends.

        The browser's cookie holds this credential, never the token itself.
        It lasts :data:`BROWSER_HOURS` at most, never past the token's own
        expiry, and ends when the token is revoked or the browser signs out.
        """
        self.check(token)
        with self._mutex:
            record = self._records[token.removeprefix(PREFIX).partition("_")[0]]
            now = self._clock()
            ends = now + dt.timedelta(hours=BROWSER_HOURS)
            if record.expires_at is not None:
                ends = min(ends, record.expires_at)
            return self._browser(_Browser("", record.id, ends))

    def sign_in_as(self, actor: Actor, role: Role) -> tuple[str, dt.datetime]:
        """A browser sign-in for a person the organization's provider vouched for, and its end.

        It holds no token: it lasts :data:`BROWSER_HOURS` and ends when the
        browser signs out or the session restarts.
        """
        with self._mutex:
            ends = self._clock() + dt.timedelta(hours=BROWSER_HOURS)
            return self._browser(_Browser("", actor, ends, role))

    def _browser(self, made: _Browser) -> tuple[str, dt.datetime]:
        """Keep a new sign-in like ``made``, with a secret of its own; call it holding the mutex."""
        ident = secrets.token_hex(_ID_LENGTH // 2)
        secret = secrets.token_urlsafe(32)
        self._browsers[ident] = _Browser(_digest(secret), made.source, made.expires_at, made.role)
        return f"{BROWSER_PREFIX}{ident}_{secret}", made.expires_at

    def check_browser(self, credential: str) -> Grant:
        """The grant a browser's sign-in carries, while it and its token both still work."""
        ident, _, secret = credential.removeprefix(BROWSER_PREFIX).partition("_")
        with self._mutex:
            known = self._browsers.get(ident) if credential.startswith(BROWSER_PREFIX) else None
            matched = hmac.compare_digest(
                _digest(secret), _DUMMY if known is None else known.digest
            )
            if known is None or not matched:
                raise AuthError(401, f"{_SIGNED_OUT}; open the session's URL with ?token= again")
            return self._browser_grant(ident, known)

    def _browser_grant(self, ident: str, known: _Browser) -> Grant:
        now = self._clock()
        if now >= known.expires_at:
            del self._browsers[ident]
            raise AuthError(401, f"{_SIGNED_OUT}; open the session's URL with ?token= again")
        if isinstance(known.source, Actor):
            return Grant(Caller(known.source, known.role), known.role, None, ident)
        return self._grant(self._records[known.source], now, ident)

    def sign_out(self, grant: Grant) -> None:
        """End the browser sign-in ``grant`` came with, if it came with one."""
        with self._mutex:
            if grant.browser is not None:
                self._browsers.pop(grant.browser, None)

    def recheck(self, grant: Grant) -> None:
        """Raise :class:`AuthError` if ``grant`` no longer holds: for a request that runs on.

        Its token may have been revoked or have expired since, its agent's
        sponsor may hold no live token any more, and its browser sign-in may
        have ended. A grant with neither a token nor a browser sign-in, from a
        session without tokens, always holds.
        """
        with self._mutex:
            if grant.browser is not None:
                known = self._browsers.get(grant.browser)
                if known is None:
                    raise AuthError(401, _SIGNED_OUT)
                self._browser_grant(grant.browser, known)
            elif grant.token is not None:
                self._grant(self._records[grant.token.id], self._clock())


@dataclass(frozen=True, slots=True)
class TokenAuth:
    """The authorization hook of a session with tokens.

    A request carries its token as ``Authorization: Bearer <token>``, or, from
    a browser, a sign-in made from a token (:meth:`Tokens.sign_in`) in the
    session's cookie (:func:`cookie_name`). A browser's write must also come from
    the session's own page: its ``Origin`` must name the host it was sent to.
    """

    tokens: Tokens
    oidc: Oidc | None = None
    """How people also sign in through the organization's provider, if they may."""

    def __call__(self, request: Request) -> Grant:
        """The caller of ``request``, from its token."""
        header = request.headers.get("authorization")
        if header is not None:
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                message = "the Authorization header takes the form: Bearer <token>"
                raise AuthError(401, message)
            return self.tokens.check(token.strip())
        cookie = request.cookies.get(cookie_name(request))
        if cookie is None:
            message = (
                "this session needs a token: send Authorization: Bearer <token>, or open the"
                " URL with ?token= that the session's owner gave you"
            )
            raise AuthError(401, message)
        grant = self.tokens.check_browser(cookie)
        if request.method not in _SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is None or urlsplit(origin).netloc != request.headers.get("host"):
                message = (
                    "a write that carries the session's cookie must come from the session's own"
                    " page; other clients send their token in the Authorization header"
                )
                raise AuthError(403, message)
        return grant
