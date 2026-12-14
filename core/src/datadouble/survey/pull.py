# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Moving a survey out of a refine session: ``datadouble refine pull``.

A pull fetches the session's log as written, checks its hash chain, and
writes three things into a directory, usually the driver's checkout of the
pipeline's specs:

- ``<pipeline>.survey/events.jsonl``, the log, byte for byte;
- ``<pipeline>.survey/state.json``, what the log says now
  (:func:`~datadouble.survey.serve.state_document`);
- each spec the survey renders, ``<pipeline>-<size>.yml``, rendered into the
  file already there so its hand-written lines stay.

Every file is written whole or not at all. A pull refuses to replace a log
that the session's doesn't continue, so it never throws away events. The
session never sees the checkout or any git credentials: the driver commits
what a pull wrote.
"""

import hashlib
import http.client
import json
import os
import ssl
import string
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import IO, override

from pydantic import JsonValue, TypeAdapter, ValidationError

from datadouble.survey.log import EVENTS, replay, write_atomically
from datadouble.survey.render import render, spec_file
from datadouble.survey.serve import state_document
from datadouble.survey.state import SurveyError

SUFFIX = ".survey"
"""A committed survey's directory is the pipeline's name with this suffix."""

STATE = "state.json"
"""The file beside a committed survey's log that says what the log says now."""

URL_VARIABLE, TOKEN_VARIABLE = "DATADOUBLE_REFINE_URL", "DATADOUBLE_REFINE_TOKEN"
"""The environment variables a client reads a session's URL, and its token for it, from."""

FINGERPRINT_VARIABLE = "DATADOUBLE_REFINE_FINGERPRINT"
"""The environment variable a client reads the session's certificate fingerprint from."""

_SHA256_HEX = 64

_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])

_TIMEOUT = 120
"""Seconds a client waits for a session's answer."""


class PullError(SurveyError):
    """A pull the session refused, or that couldn't reach it."""


class RefusedError(PullError):
    """A call the session answered with an error: its status and the JSON body explaining it."""

    def __init__(self, message: str, status: int, said: dict[str, JsonValue]) -> None:
        """Say ``message``, for a call answered with ``status`` and the body ``said``."""
        super().__init__(message)
        self.status = status
        self.said = said


def parse_fingerprint(text: str) -> bytes:
    """The SHA-256 digest a fingerprint such as ``AB:CD:...`` names, colons and case aside."""
    digits = text.strip().removeprefix("SHA256:").replace(":", "").lower()
    if len(digits) != _SHA256_HEX or not set(digits) <= set(string.hexdigits.lower()):
        message = (
            "a certificate fingerprint is the session's SHA-256 fingerprint as it printed it,"
            f" 32 pairs of hex digits such as AB:CD:..., not {text!r}"
        )
        raise PullError(message)
    return bytes.fromhex(digits)


def shown_url(url: str) -> str:
    """``url`` as a message may show it: without user, password, query or fragment.

    A token pasted into a URL, such as an owner URL's ``?token=``, never reaches a message.
    """
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.rpartition("@")[2]
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, "", ""))


def check_url(url: str) -> None:
    """Refuse a session URL that carries a token or a password, as some clients must."""
    parts = urllib.parse.urlsplit(url)
    if parts.query or parts.fragment or "@" in parts.netloc:
        message = (
            "give the session's address alone, such as https://survey-host:8750, and its token"
            " with --token or DATADOUBLE_REFINE_TOKEN, not in the URL"
        )
        raise PullError(message)


def _shown(digest: bytes) -> str:
    text = digest.hex().upper()
    return ":".join(text[i : i + 2] for i in range(0, len(text), 2))


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect: following one would send the token wherever it points."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        del msg
        reason = (
            f"it answered with a redirect to {shown_url(newurl)}, which datadouble never follows"
            " with a token; use the session's own URL"
        )
        raise urllib.error.HTTPError(req.full_url, code, reason, headers, fp)


class _Call(urllib.request.Request):
    """A request to a refine session, whose URL :meth:`Session.find` checked is HTTP(S)."""


def _pinned(pin: bytes) -> type[http.client.HTTPSConnection]:
    """An HTTPS connection class that trusts exactly the certificate whose digest is ``pin``."""

    class Pinned(http.client.HTTPSConnection):
        def connect(self) -> None:
            super().connect()
            der = self.sock.getpeercert(binary_form=True) or b""
            found = hashlib.sha256(der).digest()
            if found != pin:
                self.sock.close()
                message = (
                    f"the session's certificate has the SHA-256 fingerprint {_shown(found)},"
                    f" not {_shown(pin)}; check the fingerprint the session printed"
                )
                raise ssl.SSLCertVerificationError(message)

    return Pinned


def _unchecked_context() -> ssl.SSLContext:
    """A client TLS context for :class:`_Pinned`, which turns its checks off.

    The certificate is pinned by its SHA-256 fingerprint, which is stronger than
    hostname checking. Sonar reports the hostname check here, where the context is made.
    """
    return ssl.create_default_context()  # NOSONAR - certificate pinned by SHA-256 fingerprint


class _Pinned(urllib.request.HTTPSHandler):
    """Opens HTTPS URLs through a connection pinned to one certificate."""

    def __init__(self, pin: bytes) -> None:
        # The context below checks nothing, so it must never exist without a pin.
        if len(pin) != hashlib.sha256().digest_size:
            message = f"a certificate pin is a 32-byte SHA-256 digest, not {len(pin)} bytes"
            raise ValueError(message)
        # The pin checks the certificate itself, so the usual chain and name checks are off:
        # a session's self-signed certificate has no authority to chain to.
        context = _unchecked_context()
        context.check_hostname = False  # NOSONAR - the SHA-256 pin replaces the name check
        context.verify_mode = ssl.CERT_NONE  # NOSONAR - the pin is checked before any request
        super().__init__(context=context)
        self.pin = pin
        self.pinned = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_pinned(self.pin), req, context=self.pinned)


@dataclass(frozen=True, slots=True)
class Session:
    """Where a refine session is, the token to call it with, and its certificate's digest."""

    url: str
    token: str | None = None
    pin: bytes | None = None
    """The SHA-256 digest of the session's certificate, to trust it and only it."""

    @classmethod
    def find(
        cls,
        url: str | None,
        token: str | None,
        fingerprint: str | None = None,
        *,
        bare: bool = False,
    ) -> "Session":
        """The session ``url`` names, else ``DATADOUBLE_REFINE_URL``; the same for the rest.

        With a ``fingerprint`` (or ``DATADOUBLE_REFINE_FINGERPRINT``), an HTTPS
        session is trusted when its certificate has that SHA-256 fingerprint,
        such as the self-signed one a session prints; without one, its
        certificate must chain to an authority this machine trusts. With ``bare``, a URL
        that carries a token or a password is refused (:func:`check_url`).
        """
        found = url or os.environ.get(URL_VARIABLE)
        if not found:
            message = f"name the refine session's URL, with --url or {URL_VARIABLE}"
            raise PullError(message)
        if bare:
            check_url(found)
        if urllib.parse.urlsplit(found).scheme not in {"http", "https"}:
            message = (
                f"a refine session's URL starts with http:// or https://, not {shown_url(found)!r}"
            )
            raise PullError(message)
        pinned = fingerprint or os.environ.get(FINGERPRINT_VARIABLE)
        if pinned and urllib.parse.urlsplit(found).scheme != "https":
            message = (
                "a certificate fingerprint pins an https:// session, and"
                f" {shown_url(found)} is plain HTTP, where the token would cross the network"
                " unencrypted; use the session's https:// URL, or drop the fingerprint for a"
                " session on loopback"
            )
            raise PullError(message)
        return cls(
            found.rstrip("/"),
            token or os.environ.get(TOKEN_VARIABLE) or None,
            None if not pinned else parse_fingerprint(pinned),
        )

    def call(self, path: str, body: JsonValue = None) -> bytes:
        """GET ``path``, or POST ``body`` to it, and return the answer's bytes.

        A POST always carries a JSON body, as the session requires.
        """
        handlers: list[urllib.request.BaseHandler] = [_NoRedirects()]
        if self.pin is not None:
            handlers.append(_Pinned(self.pin))
        opener = urllib.request.build_opener(*handlers)
        headers = {"Accept": "application/json, application/x-ndjson"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token}"
        request = _Call(f"{self.url}{path}", data, headers)
        try:
            with opener.open(request, timeout=_TIMEOUT) as answer:
                found: bytes = answer.read()
                return found
        except urllib.error.HTTPError as error:
            raise _refused(shown_url(self.url), error) from None
        except urllib.error.URLError as error:
            message = f"can't reach the refine session at {shown_url(self.url)}: {error.reason}"
            raise PullError(message) from None
        except (OSError, http.client.HTTPException) as error:
            # A timeout, a reset or a connection closed mid-answer, after the request was sent.
            reason = str(error) or type(error).__name__
            message = f"can't reach the refine session at {shown_url(self.url)}: {reason}"
            raise PullError(message) from None

    def json(self, path: str, body: JsonValue = None) -> dict[str, JsonValue]:
        """The JSON object the session answers ``path`` with."""
        try:
            return _OBJECT.validate_json(self.call(path, body))
        except ValidationError:
            message = (
                f"the refine session at {shown_url(self.url)} didn't answer {path} with an object"
            )
            raise PullError(message) from None


def _refused(url: str, error: urllib.error.HTTPError) -> RefusedError:
    try:
        said = _OBJECT.validate_json(error.read())
        reason = str(said["message"])
    except (ValidationError, KeyError):
        said = {}
        reason = str(error.reason)
    message = f"the refine session at {url} refused ({error.code}): {reason}"
    return RefusedError(message, error.code, said)


@dataclass(frozen=True, slots=True)
class Pulled:
    """What a pull wrote."""

    survey: Path
    """The survey's directory, ``<pipeline>.survey``."""
    pipeline: str
    seq: int
    """The last event the pull took."""
    specs: tuple[Path, ...]
    """The spec files it rendered."""
    closed: bool
    """Whether the pull closed the session."""


def pull(
    session: Session, to: Path, close: str | None = None, pipeline: str | None = None
) -> Pulled:
    """Fetch the session's survey and write it, and the specs it renders, into ``to``.

    With ``close``, the reasoning, close the session first and take the log as
    the session closed it: closing is a session's last pull. ``pipeline``, when
    given, is the pipeline the session must hold (:func:`check_pipeline`);
    with ``close``, it is checked before the session closes.
    """
    if close is None:
        data = session.call("/survey/events.jsonl?record=true")
    else:
        survey = session.json("/survey")
        check_pipeline(str(survey["pipeline"]), to, pipeline)
        body: JsonValue = {"reasoning": close, "if_version": survey["version"]}
        data = str(session.json("/close?pull=true", body)["log"]).encode()
    origin = f"{session.url}/survey/events.jsonl"
    return write(data, to, origin=origin, closed=close is not None, pipeline=pipeline)


def check_pipeline(found: str, to: Path, expected: str | None) -> None:
    """Refuse to write ``found``'s survey into ``to`` when it looks like the wrong session.

    With ``expected``, the session's survey must be that pipeline's. Without
    it, ``to`` must not hold other pipelines' surveys and none of ``found``'s:
    a checkout of other pipelines suggests the URL names the wrong session.
    """
    if expected is not None:
        if found != expected:
            message = (
                f"the session holds the {found} survey, not {expected}'s; check the session's URL"
            )
            raise PullError(message)
        return
    others = sorted(
        path.name.removesuffix(SUFFIX)
        for path in to.glob(f"*{SUFFIX}")
        if path.is_dir() and path.name != f"{found}{SUFFIX}"
    )
    if others and not (to / f"{found}{SUFFIX}").exists():
        message = (
            f"the session holds the {found} survey, but {to} holds surveys of"
            f" {', '.join(others)} and none of {found}; check the session's URL, or pull"
            f" with --pipeline {found} to add it here"
        )
        raise PullError(message)


def write(
    data: bytes, to: Path, *, origin: str, closed: bool = False, pipeline: str | None = None
) -> Pulled:
    """Check the log ``data`` came from ``origin``, and write it and what it renders into ``to``.

    Nothing is written unless the whole log replays, it is the pipeline
    :func:`check_pipeline` expects, every spec renders, and the log already in
    ``to`` is one the new log continues.
    """
    done = replay(origin, data)
    if done.dropped is not None:
        message = f"the survey log from {origin} ends in an incomplete line; pull again"
        raise PullError(message)
    state = done.state
    check_pipeline(state.header.pipeline, to, pipeline)
    pipeline = state.header.pipeline
    directory = to / f"{pipeline}{SUFFIX}"
    log = directory / EVENTS
    if log.exists() and not data.startswith(log.read_bytes()):
        message = (
            f"{log} holds events the session's survey doesn't: the session didn't start from it."
            " Commit or move it aside first, or pull into another directory"
        )
        raise PullError(message)
    texts: dict[Path, str] = {}
    unread: list[str] = []
    for name, spec in render(state).items():
        path = to / spec_file(name)
        existing = path.read_text(encoding="utf-8") if path.exists() else None
        if existing is not None or not spec.open:
            texts[path] = spec.text(existing)
        if existing is not None:
            unread.extend(f"{path.name}: {entry}" for entry in spec.unread(existing))
    if unread:
        message = (
            f"the survey has no decision about {'; '.join(unread)}, so the pull would take"
            " it out of the spec without anyone deciding to. A hand edit made since the"
            " session read the spec files becomes a proposal only when a session opens with"
            " them: propose the same in the session, or take the entry out, and pull again"
        )
        raise PullError(message)
    summary = state_document(state, done.last)
    directory.mkdir(parents=True, exist_ok=True)
    write_atomically(log, data)
    write_atomically(directory / STATE, summary)
    for path, text in texts.items():
        write_atomically(path, text.encode())
    return Pulled(directory, pipeline, state.seq, tuple(texts), closed)
