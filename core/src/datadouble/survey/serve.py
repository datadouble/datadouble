# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's HTTP API: an ASGI application over :class:`~datadouble.survey.session.Refine`.

The API is built on Starlette and served by uvicorn. Every request passes
through one authorization hook, which says who the caller is; until a
session has tokens, every caller is the session's owner, and a session
listens on the loopback interface only. ``docs/refine-api.md`` lists the
endpoints.

Reads return the state as JSON. Writes take a JSON body with ``reasoning``
and ``if_version``, and return the event they wrote, the events the session
wrote because of it, and the subject's new version. A stale ``if_version``
gets ``409`` and the events the caller missed. ``GET /events/stream`` sends
every event as a server-sent event whose id is its sequence number, so a
watcher that reconnects with ``Last-Event-ID`` or ``since`` misses nothing.
"""

import asyncio
import contextlib
import ipaddress
import json
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from datadouble.survey.keys import SubjectKey, SubjectKeyError, parent, parse_key
from datadouble.survey.model import DecisionStatus, Event, KeyContext
from datadouble.survey.render import RenderError, SpecFileError
from datadouble.survey.session import (
    AddCode,
    Amend,
    Ask,
    Caller,
    ClosedError,
    Inquire,
    NoSourceError,
    Note,
    NotFoundError,
    Propose,
    QueueFullError,
    Refine,
    Reply,
    SessionError,
    StaleVersionError,
    Supersede,
    Written,
    json_of,
)
from datadouble.survey.state import (
    DecisionRecord,
    FactRecord,
    InquiryRecord,
    QuestionRecord,
    QuestionStatus,
    RefusedError,
    State,
    SubjectRecord,
)

DEFAULT_LISTEN = "127.0.0.1:8750"
_HIGHEST_PORT = 65535
"""Where a session listens unless told otherwise."""

_QUIET = 15
"""Seconds an event stream waits without events before it sends a comment to keep it open."""


class AuthError(Exception):
    """A request the authorization hook turns away, with its HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        """A refusal with ``status``, 401 or 403."""
        self.status = status
        super().__init__(message)


class Authorize(Protocol):
    """The hook every request passes through: it says who the caller is, or refuses them."""

    def __call__(self, request: Request) -> Caller:
        """The caller of ``request``; raise :class:`AuthError` to refuse it."""
        ...


@dataclass(frozen=True, slots=True)
class AsOwner:
    """Every caller is the session's owner: the hook for a session without tokens."""

    refine: Refine

    def __call__(self, request: Request) -> Caller:
        """The owner, whoever asks."""
        del request
        return Caller(self.refine.owner)


class ListenError(SessionError):
    """An address a session can't listen on."""


def parse_listen(text: str) -> tuple[str, int]:
    """The host and port of ``HOST:PORT``; the host must be a loopback address for now."""
    host, colon, port = text.rpartition(":")
    host = host.removeprefix("[").removesuffix("]")
    if not colon or not host or not port.isdigit() or int(port) > _HIGHEST_PORT:
        message = f"--listen takes HOST:PORT, such as {DEFAULT_LISTEN}, not {text!r}"
        raise ListenError(message)
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        message = (
            f"a session listens on a loopback address only, such as 127.0.0.1, not {host}:"
            " until sessions have tokens, anyone who can reach the port acts as the owner"
        )
        raise ListenError(message)
    return host, int(port)


# JSON views of the state


def _dump(model: BaseModel) -> JsonValue:
    data: JsonValue = json.loads(model.model_dump_json(exclude_none=True))
    return data


def _key(key: SubjectKey | None) -> str | None:
    return None if key is None else str(key)


def _noun(key: SubjectKey) -> str:
    return type(key).__name__.removesuffix("Key").lower()


def _fact(record: FactRecord) -> JsonValue:
    return {
        "id": record.id,
        "subject": str(record.subject),
        "fact": _dump(record.fact),
        "actor": _dump(record.actor),
        "at": record.at.isoformat(),
        "contradicted": record.contradicted,
    }


def _decision(record: DecisionRecord) -> JsonValue:
    return {
        "id": record.id,
        "subject": str(record.subject),
        "channel": str(record.channel),
        "status": str(record.status),
        "choice": _dump(record.choice),
        "proposed_by": _dump(record.proposed_by),
        "decided_by": None if record.decided_by is None else _dump(record.decided_by),
        "reviewed": record.reviewed,
        "reasoning": record.reasoning,
        "rests_on": list(record.rests_on),
        "evidence": [_dump(item) for item in record.evidence],
        "stale": list(record.stale),
        "superseded_by": record.superseded_by,
        "version": record.version,
    }


def _question(record: QuestionRecord) -> JsonValue:
    return {
        "id": record.id,
        "subject": _key(record.subject),
        "question": record.question,
        "asked_by": _dump(record.asked_by),
        "to": record.to,
        "about": list(record.about),
        "status": str(record.status),
        "answer": record.answer,
    }


def _inquiry(record: InquiryRecord, answer: BaseModel | None) -> JsonValue:
    return {
        "id": record.id,
        "subject": str(record.subject),
        "inquiry": str(record.kind),
        "asked": json_of(record.asked),
        "status": "running" if record.outcome is None else str(record.outcome),
        "ended": record.ended,
        "facts": list(record.facts),
        "error": record.error,
        "answer": None if answer is None else _dump(answer),
    }


_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})


def _unresolved(state: State, record: SubjectRecord) -> bool:
    """Whether the subject has a proposed or stale decision, or an open question."""
    for seq in record.decisions:
        decision = state.decisions[seq]
        if decision.status is DecisionStatus.PROPOSED or (
            decision.stale and decision.status in _LIVE
        ):
            return True
    return any(state.questions[seq].status is QuestionStatus.OPEN for seq in record.questions)


def _summary(state: State, record: SubjectRecord) -> JsonValue:
    decisions = [state.decisions[seq] for seq in record.decisions]
    current = {
        str(channel): seq for (key, channel), seq in state.current.items() if key == record.key
    }
    return {
        "key": str(record.key),
        "kind": _noun(record.key),
        "parent": _key(parent(record.key)),
        "version": record.version,
        "aliases": [str(alias) for alias in record.aliases],
        "fact_count": len(record.facts),
        "current": dict(sorted(current.items())),
        "proposed": [d.id for d in decisions if d.status is DecisionStatus.PROPOSED],
        "stale": [d.id for d in decisions if d.stale and d.status in _LIVE],
        "unreviewed": [
            d.id for d in decisions if d.status is DecisionStatus.ACCEPTED and not d.reviewed
        ],
        "questions": [
            seq for seq in record.questions if state.questions[seq].status is QuestionStatus.OPEN
        ],
        "inquiries": [seq for seq in record.inquiries if state.inquiries[seq].outcome is None],
        "unresolved": _unresolved(state, record),
    }


def _within(key: SubjectKey, outer: SubjectKey) -> bool:
    current: SubjectKey | None = key
    while current is not None:
        if current == outer:
            return True
        current = parent(current)
    return False


def _written(refine: Refine, written: Written) -> JsonValue:
    return {
        "event": json_of(written.event),
        "also": [json_of(event) for event in written.also],
        "version": refine.version(written.event.subject),
    }


def _error(status: int, code: str, message: str, **more: JsonValue) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, **more}, status_code=status)


def _sse(event: Event) -> str:
    data = event.model_dump_json(exclude_none=True)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {data}\n\n"


_FAILURES: tuple[tuple[type[Exception], int, str], ...] = (
    (NotFoundError, 404, "not_found"),
    (ClosedError, 410, "closed"),
    (NoSourceError, 503, "no_source"),
    (QueueFullError, 429, "too_many_inquiries"),
    (RefusedError, 422, "refused"),
    (SubjectKeyError, 422, "refused"),
    (RenderError, 422, "refused"),
    (SpecFileError, 422, "refused"),
)


def _failed(error: Exception) -> JSONResponse:
    """The response for a request that failed in a way the API explains."""
    if isinstance(error, AuthError):
        return _error(error.status, "unauthorized", str(error))
    if isinstance(error, StaleVersionError):
        missed: list[JsonValue] = [json_of(event) for event in error.missed]
        return _error(
            409,
            "stale_version",
            str(error),
            subject=_key(error.subject),
            version=error.version,
            events=missed,
        )
    if isinstance(error, ValidationError):
        details: list[JsonValue] = [
            {
                "location": ".".join(str(part) for part in item["loc"]) or "(body)",
                "problem": item["msg"],
            }
            for item in error.errors(include_url=False)
        ]
        return _error(422, "invalid_request", "the request is not valid", details=details)
    status, code = next((s, c) for kind, s, c in _FAILURES if isinstance(error, kind))
    return _error(status, code, str(error))


_EXPLAINED: tuple[type[Exception], ...] = (
    AuthError,
    StaleVersionError,
    ValidationError,
    *(kind for kind, _, _ in _FAILURES),
)


class _Render(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    files: dict[str, str] = Field(default_factory=dict[str, str])
    """Spec files' current texts, by name, to render into; a file not given renders alone."""


type _Handler = Callable[[Request, Caller], Awaitable[Response]]


class _Api:
    def __init__(self, refine: Refine, authorize: Authorize, stopping: Callable[[], bool]) -> None:
        self.refine = refine
        self.authorize = authorize
        self.stopping = stopping
        self.closed: Callable[[], None] = lambda: None

    @property
    def context(self) -> KeyContext:
        return KeyContext(self.refine.state.header.table_parts)

    def endpoint(self, handler: _Handler) -> Callable[[Request], Awaitable[Response]]:
        async def answered(request: Request) -> Response:
            try:
                caller = self.authorize(request)
                return await handler(request, caller)
            except _EXPLAINED as error:
                return _failed(error)

        return answered

    def _subject(self, request: Request) -> SubjectKey:
        return parse_key(request.path_params["key"], self.refine.state.header.table_parts)

    @staticmethod
    def _number(request: Request, name: str, default: int | None = None) -> int:
        text = request.query_params.get(name)
        if text is None:
            if default is None:
                text = request.path_params[name]
            else:
                return default
        if not str(text).isdigit():
            message = f"{name} is a whole number, not {text!r}"
            raise RefusedError(message)
        return int(text)

    async def _body[M: BaseModel](self, request: Request, kind: type[M]) -> M:
        raw = await request.body()
        return kind.model_validate_json(raw or b"{}", context=self.context)

    # Reads

    async def survey(self, request: Request, caller: Caller) -> Response:
        del request, caller
        with self.refine.reading() as state:
            header = state.header
            unresolved = state.unresolved()
            session = state.session
            body: JsonValue = {
                "pipeline": header.pipeline,
                "table_parts": header.table_parts,
                "created_at": header.created_at.isoformat(),
                "seq": state.seq,
                "version": self.refine.version(None),
                "session": None
                if session is None
                else {
                    "opened": session.opened,
                    "owner": session.owner,
                    "mode": str(session.mode),
                    "at": session.at.isoformat(),
                },
                "closed": self.refine.closed,
                "unresolved": {
                    "proposed": unresolved.proposed,
                    "stale": unresolved.stale,
                    "questions": unresolved.questions,
                    "unreviewed": unresolved.unreviewed,
                },
                "subjects": len(state.subjects),
                "code": dict(sorted(state.code.items())),
                "rendered": {
                    str(name): {"event": event.seq, "digest": event.digest}
                    for name, event in sorted(state.rendered.items())
                },
                "inquiries": [record.id for record in state.running()],
                "source": self.refine.inquirer is not None,
            }
        return JSONResponse(body)

    async def subjects(self, request: Request, caller: Caller) -> Response:
        del caller
        unresolved = request.query_params.get("unresolved") in {"1", "true", "yes"}
        under_text = request.query_params.get("under")
        with self.refine.reading() as state:
            under = None
            if under_text is not None:
                under = state.resolve(parse_key(under_text, state.header.table_parts))
            found = [
                _summary(state, record)
                for record in state.walk()
                if (under is None or _within(record.key, under))
                and (not unresolved or _unresolved(state, record))
            ]
        return JSONResponse({"subjects": found})

    async def subject(self, request: Request, caller: Caller) -> Response:
        del caller
        key = self._subject(request)
        with self.refine.reading() as state:
            record = state.subject(key)
            if record is None:
                message = f"{key} has no history in the survey"
                raise NotFoundError(message)
            body: JsonValue = {
                **_as_dict(_summary(state, record)),
                "events": list(record.events),
                "facts": [_fact(state.facts[seq]) for seq in record.facts],
                "decisions": [_decision(state.decisions[seq]) for seq in record.decisions],
                "questions": [_question(state.questions[seq]) for seq in record.questions],
                "inquiries": [
                    _inquiry(state.inquiries[seq], self.refine.answer_of(seq))
                    for seq in record.inquiries
                ],
            }
        return JSONResponse(body)

    async def events(self, request: Request, caller: Caller) -> Response:
        del caller
        since = self._number(request, "since", 0)
        limit = self._number(request, "limit", 1000)
        found = self.refine.since(since, limit)
        with self.refine.reading() as state:
            seq = state.seq
        return JSONResponse({"events": [json_of(event) for event in found], "seq": seq})

    async def stream(self, request: Request, caller: Caller) -> Response:
        del caller
        header = request.headers.get("last-event-id")
        since = self._number(request, "since", int(header) if header and header.isdigit() else 0)
        return StreamingResponse(
            self._streamed(since),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def _streamed(self, since: int) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def woken() -> None:
            # A write can come after the server's loop has closed; nobody is watching then.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

        undo = self.refine.subscribe(woken)
        sent = since
        quiet = 0
        try:
            while True:
                wake.clear()
                # Read the stop first: close writes its last events before it sets closed, so
                # the events read after a stop is seen include them.
                ending = self.refine.closed or self.refine.stopped or self.stopping()
                for event in self.refine.since(sent):
                    yield _sse(event)
                    sent = event.seq
                if ending:
                    return
                try:
                    await asyncio.wait_for(wake.wait(), timeout=1)
                except TimeoutError:
                    quiet += 1
                    if quiet >= _QUIET:
                        quiet = 0
                        yield ": the session is still here\n\n"
        finally:
            undo()

    async def inquiry(self, request: Request, caller: Caller) -> Response:
        del caller
        seq = self._number(request, "id")
        with self.refine.reading() as state:
            record = state.inquiries.get(seq)
            if record is None:
                message = f"{seq} is not an inquiry"
                raise NotFoundError(message)
            body = _inquiry(record, self.refine.answer_of(seq))
        return JSONResponse(body)

    async def render(self, request: Request, caller: Caller) -> Response:
        del caller
        given = await self._body(request, _Render)
        texts = await run_in_threadpool(self.refine.render, given.files)
        return JSONResponse({"specs": [{"file": f, "text": t} for f, t in texts.items()]})

    # Writes

    async def _wrote(self, write: Callable[[], Written], status: int = 200) -> Response:
        written = await run_in_threadpool(write)
        return JSONResponse(_written(self.refine, written), status_code=status)

    async def propose(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Propose)
        return await self._wrote(lambda: self.refine.propose(caller, body))

    async def amend(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Amend)
        return await self._wrote(lambda: self.refine.amend(caller, seq, body))

    async def accept(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Note)
        return await self._wrote(lambda: self.refine.accept(caller, seq, body))

    async def reject(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Note)
        return await self._wrote(lambda: self.refine.reject(caller, seq, body))

    async def supersede(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Supersede)
        return await self._wrote(lambda: self.refine.supersede(caller, seq, body))

    async def ask(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Ask)
        return await self._wrote(lambda: self.refine.ask(caller, body))

    async def answer(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Reply)
        return await self._wrote(lambda: self.refine.answer(caller, seq, body))

    async def withdraw(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Note)
        return await self._wrote(lambda: self.refine.withdraw(caller, seq, body))

    async def inquire(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Inquire)
        return await self._wrote(lambda: self.refine.inquire(caller, body), status=202)

    async def code(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, AddCode)
        return await self._wrote(lambda: self.refine.add_code(caller, body))

    async def close(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Note)
        response = await self._wrote(lambda: self.refine.close(caller, body))
        self.closed()
        return response


def _as_dict(value: JsonValue) -> Mapping[str, JsonValue]:
    return value if isinstance(value, dict) else {}


def application(
    refine: Refine,
    authorize: Authorize | None = None,
    *,
    stopping: Callable[[], bool] = lambda: False,
    on_close: Callable[[], None] = lambda: None,
) -> Starlette:
    """The session's HTTP API, as an ASGI application.

    ``authorize`` says who each request's caller is; by default, the owner.
    ``stopping`` tells event streams the server is shutting down, and
    ``on_close`` runs after a person closes the session.
    """
    api = _Api(refine, authorize or AsOwner(refine), stopping)
    api.closed = on_close
    get, post = ["GET"], ["POST"]
    routes = [
        Route("/survey", api.endpoint(api.survey), methods=get),
        Route("/subjects", api.endpoint(api.subjects), methods=get),
        Route("/subjects/{key:path}", api.endpoint(api.subject), methods=get),
        Route("/events", api.endpoint(api.events), methods=get),
        Route("/events/stream", api.endpoint(api.stream), methods=get),
        Route("/decisions", api.endpoint(api.propose), methods=post),
        Route("/decisions/{id}/amend", api.endpoint(api.amend), methods=post),
        Route("/decisions/{id}/accept", api.endpoint(api.accept), methods=post),
        Route("/decisions/{id}/reject", api.endpoint(api.reject), methods=post),
        Route("/decisions/{id}/supersede", api.endpoint(api.supersede), methods=post),
        Route("/questions", api.endpoint(api.ask), methods=post),
        Route("/questions/{id}/answer", api.endpoint(api.answer), methods=post),
        Route("/questions/{id}/withdraw", api.endpoint(api.withdraw), methods=post),
        Route("/inquiries", api.endpoint(api.inquire), methods=post),
        Route("/inquiries/{id}", api.endpoint(api.inquiry), methods=get),
        Route("/code", api.endpoint(api.code), methods=post),
        Route("/render", api.endpoint(api.render), methods=post),
        Route("/close", api.endpoint(api.close), methods=post),
    ]
    return Starlette(routes=routes)


def serve(
    refine: Refine,
    listen: str = DEFAULT_LISTEN,
    ready: Callable[[str], None] = lambda _: None,
) -> None:
    """Serve ``refine``'s API on ``listen`` until a person closes the session or a signal stops it.

    ``ready`` gets the session's URL once it listens. Port 0 picks a free port.
    """
    host, port = parse_listen(listen)
    servers: list[uvicorn.Server] = []

    def stopping() -> bool:
        return any(server.should_exit for server in servers)

    def closed() -> None:
        for server in servers:
            server.should_exit = True

    app = application(refine, stopping=stopping, on_close=closed)
    config = uvicorn.Config(
        app, lifespan="off", log_config=None, access_log=False, timeout_graceful_shutdown=5
    )
    server = uvicorn.Server(config)
    servers.append(server)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listening = socket.create_server((host, port), family=family)
    bound = listening.getsockname()[1]
    shown = f"[{host}]" if ":" in host else host
    ready(f"http://{shown}:{bound}")
    with contextlib.suppress(KeyboardInterrupt):
        server.run(sockets=[listening])
