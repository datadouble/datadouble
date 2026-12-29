# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's HTTP API: an ASGI application over :class:`~datadouble.survey.session.Refine`.

The API is built on Starlette and served by uvicorn. Every request passes
through one authorization hook, which says who the caller is and what their
role lets them do (:mod:`datadouble.survey.access`); :func:`serve` always
checks tokens, on any address. ``docs/refine-api.md`` lists the endpoints.

Reads return the state as JSON. Writes take a JSON body with ``reasoning``
and ``if_version``, and return the event they wrote, the events the session
wrote because of it, and the subject's new version. A stale ``if_version``
gets ``409`` and the events the caller missed. ``GET /events/stream`` sends
every event as a server-sent event whose id is its sequence number, so a
watcher that reconnects with ``Last-Event-ID`` or ``since`` misses nothing.
It also sends the live work claims, as a ``claims`` message with no id,
whenever they change.

The session also serves its web view: ``GET /`` and ``GET /ui/{name}`` send
the page built from ``core/ui`` and the files it loads, which read and write
through the same API.
"""

import asyncio
import contextlib
import datetime as dt
import ipaddress
import json
import math
import os
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from http import HTTPStatus
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Route

from datadouble.survey import batch as batching
from datadouble.survey import rights, seeding
from datadouble.survey.access import (
    AuthError,
    Authorize,
    Grant,
    Issue,
    TokenAuth,
    Tokens,
    cookie_name,
)
from datadouble.survey.assistant import Assist, NoPlannerError, PlanFailedError, assist
from datadouble.survey.authority import AgentRecord, LockRecord, RoleRecord
from datadouble.survey.budgets import WINDOW, OverBudgetError, Spend
from datadouble.survey.changes import Change
from datadouble.survey.claims import Claim, ClaimedError
from datadouble.survey.hooks import HookEntry, entry_json, rewritten_json
from datadouble.survey.keys import (
    ColumnKey,
    SubjectKey,
    SubjectKeyError,
    TableKey,
    parent,
    parse_key,
)
from datadouble.survey.model import (
    ActorKind,
    Batch,
    Channel,
    CodeUseFact,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    Event,
    HookEvidence,
    KeyContext,
    Role,
    VerdictFact,
)
from datadouble.survey.oidc import Oidc, OidcError, Settings
from datadouble.survey.patterns import Matched, preview
from datadouble.survey.preview import Previews, Values, asked
from datadouble.survey.render import RenderError, SpecFileError
from datadouble.survey.session import (
    SURVEY_ACTOR,
    AcceptBatch,
    AddCode,
    AddPattern,
    AddSize,
    Amend,
    Ask,
    Caller,
    Choose,
    ClaimSubject,
    ClosedError,
    Decide,
    GrantAgent,
    GrantRole,
    Inquire,
    Lock,
    NoSourceError,
    Note,
    NotFoundError,
    Propose,
    Pull,
    QueueFullError,
    ReadingKey,
    RecordUses,
    Refine,
    ReleaseClaim,
    RemovePattern,
    RemoveSize,
    Reply,
    Rescanned,
    SessionError,
    SetBudget,
    SourceUnreachableError,
    StaleVersionError,
    Supersede,
    Written,
    json_of,
)
from datadouble.survey.state import (
    Coverage,
    DecisionRecord,
    FactRecord,
    InquiryRecord,
    QuestionRecord,
    QuestionStatus,
    RefusedError,
    Review,
    State,
    SubjectRecord,
)
from datadouble.survey.tls import Encryption, TlsOptions, encryption, is_loopback

DEFAULT_LISTEN = "127.0.0.1:8750"
"""Where a session listens unless told otherwise."""
_HIGHEST_PORT = 65535

_QUIET = 15
"""Seconds an event stream waits without events before it sends a comment to keep it open."""


LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
"""The names a session on loopback answers to."""


class GuardError(Exception):
    """A request the guard turns away before its token is read: wrong host, origin or body type."""

    def __init__(self, status: int, code: str, message: str) -> None:
        """A refusal with ``status`` and the API's error ``code``."""
        self.status = status
        self.code = code
        super().__init__(message)


def _host_name(header: str) -> str | None:
    try:
        return urlsplit(f"//{header}").hostname
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Guard:
    """What every request must pass before its token is read, whoever the caller is.

    - Its ``Host`` names the session: one of ``names``, or with
      ``any_address``, any IP address. A web page that has a name of its own
      resolve to the session (DNS rebinding) is refused, since its requests
      name the page's host.
    - An ``Origin``, when present, is the session's own: a page on another
      site can't call the API from a browser.
    - A ``POST`` has a JSON body, so a page can't send one in a form or a
      ``no-cors`` fetch, which need no preflight.
    """

    names: frozenset[str] = LOOPBACK_NAMES
    any_address: bool = False
    proxied: frozenset[str] = frozenset()
    """Names given with ``--allow-host``. A proxy in front of the session may serve them over
    HTTPS while it talks plain HTTP to the session, so a browser's ``Origin`` for them may be
    ``https://`` with the same host."""

    def __call__(self, request: Request) -> None:
        """Refuse ``request`` with :class:`GuardError` unless it passes."""
        host = request.headers.get("host", "")
        name = _host_name(host)
        if name is None or not self._known(name):
            message = (
                "the request's Host doesn't name this session; reach it at the address it"
                " printed, or start it with --allow-host for another name"
            )
            raise GuardError(421, "misdirected", message)
        origin = request.headers.get("origin")
        if origin is not None and origin.lower() not in self._origins(request, host):
            message = "the request comes from another site's page, which may not call the session"
            raise GuardError(403, "forbidden", message)
        if request.method == "POST":
            media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
            if media != "application/json":
                message = "a POST's body is JSON, sent with Content-Type: application/json"
                raise GuardError(415, "unsupported_media_type", message)

    def _origins(self, request: Request, host: str) -> set[str]:
        """The origins a page of this session has, seen in a request to ``host``."""
        own = {f"{request.url.scheme}://{host}".lower()}
        if _host_name(host) in self.proxied:
            own.add(f"https://{host}".lower())
        return own

    def behind_proxy(self, request: Request) -> bool:
        """Whether ``request`` names a host a TLS proxy may serve (``--allow-host``)."""
        return _host_name(request.headers.get("host", "")) in self.proxied

    def _known(self, name: str) -> bool:
        if name in self.names:
            return True
        if not self.any_address:
            return False
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return False
        return True


@dataclass(frozen=True, slots=True)
class AsOwner:
    """Every caller is the session's owner: a seam for tests, which pass it explicitly.

    Nothing that serves a session uses it: :func:`serve` always checks tokens.
    """

    refine: Refine

    def __call__(self, request: Request) -> Grant:
        """The owner, whoever asks."""
        del request
        return Grant(Caller(self.refine.owner), Role.OWNER)


class ListenError(SessionError):
    """An address a session can't listen on."""


def parse_listen(text: str) -> tuple[str, int]:
    """The host and port of ``HOST:PORT``, such as ``0.0.0.0:8750`` or ``[::1]:0``."""
    host, colon, port = text.rpartition(":")
    host = host.removeprefix("[").removesuffix("]")
    if not colon or not host or not port.isdigit() or int(port) > _HIGHEST_PORT:
        message = f"--listen takes HOST:PORT, such as {DEFAULT_LISTEN}, not {text!r}"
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
        "supporters": [_dump(actor) for actor in record.supporters],
        "decided_by": None if record.decided_by is None else _dump(record.decided_by),
        "reviewed": record.reviewed,
        "review": None if record.review is None else str(record.review),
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
        "choices": [_dump(choice) for choice in record.choices],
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


def _claim(claim: Claim) -> JsonValue:
    return {
        "subject": str(claim.subject),
        "actor": _dump(claim.actor),
        "note": claim.note,
        "claimed_at": claim.at.isoformat(),
        "renewed_at": claim.renewed.isoformat(),
        "expires_at": claim.expires.isoformat(),
    }


def _claims(refine: Refine) -> JsonValue:
    return [_claim(claim) for claim in refine.claims.live()]


def _over(error: OverBudgetError | None) -> JsonValue:
    if error is None:
        return None
    return {
        "limit": str(error.spend),
        "allowed": error.allowed,
        "used": error.used,
        "resets_at": None if error.resets is None else error.resets.isoformat(),
    }


def _budgets(refine: Refine) -> JsonValue:
    """Each actor's budget, what it used in the last hour, and the default."""
    with refine.reading() as state:
        budgets = dict(state.budgets)
    default = budgets.get(None)
    named = {actor for actor in budgets if actor is not None}
    found: list[JsonValue] = []
    for actor in sorted(named | set(refine.ledger.actors()) | {SURVEY_ACTOR.id}):
        budget = refine.budget_of(actor)
        used = refine.ledger.used(actor)
        source = "own" if actor in named else None if budget is None else "default"
        found.append(
            {
                "actor": actor,
                "budget": None if budget is None else _dump(budget),
                "from": source,
                "used": {str(spend): used[spend] for spend in Spend},
                "over": _over(refine.ledger.over(actor, budget)),
            }
        )
    return {
        "window": int(WINDOW.total_seconds()),
        "default": None if default is None else _dump(default),
        "actors": found,
    }


def _role_grant(record: RoleRecord) -> JsonValue:
    return {
        "id": record.id,
        "holder": record.holder,
        "role": str(record.role),
        "within": list(record.within),
        "by": _dump(record.by),
        "at": record.at.isoformat(),
        "revoked": record.revoked,
    }


def _agent_grant(record: AgentRecord) -> JsonValue:
    return {
        "id": record.id,
        "agent": record.agent,
        "accept": [str(kind) for kind in record.accept],
        "lock": record.lock,
        "within": list(record.within),
        "by": _dump(record.by),
        "at": record.at.isoformat(),
        "revoked": record.revoked,
    }


def _lock(record: LockRecord) -> JsonValue:
    return {
        "id": record.id,
        "subject": _key(record.subject),
        "decision": record.decision,
        "policy": record.policy,
        "by": _dump(record.by),
        "agents": record.agents,
        "reasoning": record.reasoning,
        "at": record.at.isoformat(),
        "lifted": record.lifted,
    }


def _access(state: State, *, live: bool) -> JsonValue:
    """The survey's role grants, agents' grants and locks; only those that hold, with ``live``."""
    authority = state.authority
    return {
        "roles": [
            _role_grant(r) for r in authority.roles.values() if not live or r.revoked is None
        ],
        "agents": [
            _agent_grant(r) for r in authority.agents.values() if not live or r.revoked is None
        ],
        "locks": [_lock(r) for r in authority.locks.values() if not live or r.lifted is None],
    }


_LIVE = frozenset({DecisionStatus.PROPOSED, DecisionStatus.ACCEPTED})
_TRUE = frozenset({"1", "true", "yes"})


def _unresolved(state: State, record: SubjectRecord) -> bool:
    """Whether the subject has a proposed or stale decision, or an open question."""
    for seq in record.decisions:
        decision = state.decisions[seq]
        if decision.status is DecisionStatus.PROPOSED or (
            decision.stale and decision.status in _LIVE
        ):
            return True
    return any(state.questions[seq].status is QuestionStatus.OPEN for seq in record.questions)


def _judged(state: State, record: SubjectRecord) -> JsonValue:
    """The kind the subject's newest verdict that still holds gives it; None without one."""
    kinds = [
        found.fact.kind
        for found in (state.facts[seq] for seq in sorted(record.facts))
        if found.contradicted is None and isinstance(found.fact, VerdictFact)
    ]
    return str(kinds[-1]) if kinds else None


def _brief(record: DecisionRecord, at: str) -> JsonValue:
    """A live decision in brief: what it chooses, who last acted on it and when."""
    by = record.decided_by or record.proposed_by
    return {
        "id": record.id,
        "channel": str(record.channel),
        "status": str(record.status),
        "choice": _dump(record.choice),
        "by": _dump(by),
        "at": at,
        "reviewed": record.reviewed,
        "review": None if record.review is None else str(record.review),
        "stale": bool(record.stale),
    }


type _Currents = Mapping[SubjectKey, Mapping[str, int]]


def _currents(state: State) -> _Currents:
    """Each subject's current decision on each channel, read once for a whole response."""
    found: dict[SubjectKey, dict[str, int]] = {}
    for (key, channel), seq in state.current.items():
        found.setdefault(key, {})[str(channel)] = seq
    return found


def _current_of(state: State, record: SubjectRecord) -> _Currents:
    """One subject's current decisions, from its own decisions alone: no scan of the state."""
    found: dict[str, int] = {}
    for seq in record.decisions:
        channel = state.decisions[seq].channel
        if state.current.get((record.key, channel)) == seq:
            found[str(channel)] = seq
    return {record.key: found}


_Rewritten = Mapping[ColumnKey, tuple[HookEntry, ...]]
"""The hooks that declare they rewrite each column."""


def _summary(
    state: State,
    record: SubjectRecord,
    currents: _Currents,
    when: Callable[[int], str],
    rewritten: _Rewritten,
) -> dict[str, JsonValue]:
    decisions = [state.decisions[seq] for seq in record.decisions]
    current = currents.get(record.key, {})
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
        "unreviewed": [d.id for d in decisions if d.review is Review.UNREVIEWED],
        "adopted": [d.id for d in decisions if d.review is Review.ADOPTED],
        "questions": [
            seq for seq in record.questions if state.questions[seq].status is QuestionStatus.OPEN
        ],
        "choosing": max(
            (
                len(state.questions[seq].choices)
                for seq in record.questions
                if state.questions[seq].status is QuestionStatus.OPEN
            ),
            default=0,
        ),
        "inquiries": [seq for seq in record.inquiries if state.inquiries[seq].outcome is None],
        "unresolved": _unresolved(state, record),
        "judged": _judged(state, record),
        "live": [_brief(d, when(d.version)) for d in decisions if d.status in _LIVE],
        "locks": [lock.id for lock in state.authority.locks_at(state, record.key)],
        "rewritten_by": _rewritten_by(record.key, rewritten),
    }


def _rewritten_by(key: SubjectKey, rewritten: _Rewritten) -> JsonValue:
    """The hooks that declare they rewrite a column, which so handle it."""
    entries = rewritten.get(key, ()) if isinstance(key, ColumnKey) else ()
    return [rewritten_json(entry) for entry in entries]


def _coverage(found: Coverage | None) -> JsonValue:
    """The table pattern a table takes its disposition from, if any."""
    if found is None:
        return None
    return {
        "pattern": str(found.pattern),
        "glob": found.pattern.glob,
        "disposition": str(found.disposition),
        "decision": found.decision,
    }


def _table_of(key: SubjectKey) -> TableKey | None:
    """The table a subject is, or is in; None for a subject outside the data."""
    current: SubjectKey | None = key
    while current is not None and not isinstance(current, TableKey):
        current = parent(current)
    return current


def _covered(state: State, keys: Iterable[SubjectKey], *, case_sensitive: bool) -> JsonValue:
    """Each table of ``keys``, or that holds one, that a table pattern covers."""
    found: dict[str, JsonValue] = {}
    for table in sorted({t for key in keys if (t := _table_of(key)) is not None}):
        coverage = state.covering(table, case_sensitive=case_sensitive)
        if coverage is not None:
            found[str(table)] = _coverage(coverage)
    return found


def _unrecorded(key: SubjectKey, rewritten: _Rewritten) -> JsonValue:
    """A subject with no history of its own, such as a table only its columns' facts name."""
    return {
        "key": str(key),
        "kind": _noun(key),
        "parent": _key(parent(key)),
        "version": 0,
        "aliases": [],
        "fact_count": 0,
        "current": {},
        "proposed": [],
        "stale": [],
        "unreviewed": [],
        "adopted": [],
        "questions": [],
        "choosing": 0,
        "inquiries": [],
        "unresolved": False,
        "judged": None,
        "live": [],
        "locks": [],
        "rewritten_by": _rewritten_by(key, rewritten),
        "events": [],
        "facts": [],
        "decisions": [],
    }


def _held(state: State, record: SubjectRecord, currents: _Currents) -> JsonValue:
    """What holds for a subject now: its facts, live decisions and open questions."""
    current: JsonValue = dict(currents.get(record.key, {}))
    return {
        "kind": _noun(record.key),
        "parent": _key(parent(record.key)),
        "version": record.version,
        "aliases": [str(alias) for alias in record.aliases],
        "current": current,
        "facts": [
            _fact(state.facts[seq]) for seq in record.facts if state.facts[seq].contradicted is None
        ],
        "decisions": [
            _decision(state.decisions[seq])
            for seq in record.decisions
            if state.decisions[seq].status in _LIVE
        ],
        "questions": [
            _question(state.questions[seq])
            for seq in record.questions
            if state.questions[seq].status is QuestionStatus.OPEN
        ],
    }


def state_document(state: State, last: str) -> bytes:
    """``state.json``: what a survey's log says now, for readers and diffs.

    It holds the header, the last event and the hash of its line (``last``),
    the open session, the counts of what is unresolved, code revisions and
    renderings, and for each subject its facts that aren't contradicted, its
    proposed and accepted decisions, and its open questions. Keys are sorted
    and lists are in log order, so the same log always gives the same bytes.
    """
    header = state.header
    unresolved = state.unresolved()
    session = state.session
    currents = _currents(state)
    document: JsonValue = {
        "format_version": header.format_version,
        "pipeline": header.pipeline,
        "table_parts": header.table_parts,
        "created_at": header.created_at.isoformat(),
        "seq": state.seq,
        "last": last,
        "session": None
        if session is None
        else {
            "opened": session.opened,
            "owner": session.owner,
            "mode": str(session.mode),
            "at": session.at.isoformat(),
        },
        "unresolved": {
            "proposed": unresolved.proposed,
            "stale": unresolved.stale,
            "questions": unresolved.questions,
            "unreviewed": unresolved.unreviewed,
            "adopted": unresolved.adopted,
        },
        "code": dict(sorted(state.code.items())),
        "rendered": {
            str(name): {"event": event.seq, "digest": event.digest}
            for name, event in state.rendered.items()
        },
        "questions": [
            _question(record) for record in state.open_questions() if record.subject is None
        ],
        "subjects": {str(record.key): _held(state, record, currents) for record in state.walk()},
        "access": _access(state, live=True),
    }
    text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
    return f"{text}\n".encode()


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


def _hooks(refine: Refine) -> JsonValue:
    """Every hook of the session's spec files, as checked, with the judge's readings."""
    readings = refine.readings()
    with refine.reading() as state:
        cited: dict[str, list[int]] = {}
        for record in state.decisions.values():
            for item in record.evidence:
                if isinstance(item, HookEvidence):
                    cited.setdefault(item.hook, []).append(record.id)
        hooks: list[JsonValue] = []
        for entry in refine.hooks:
            reading = readings.get(ReadingKey(entry.file, entry.stage, entry.number))
            found = _as_dict(entry_json(entry))
            hooks.append(
                {
                    **found,
                    "proposals": [
                        {
                            "statement": proposal.statement,
                            "subject": str(proposal.column),
                            "choice": proposal.choice.model_dump(mode="json", exclude_none=True),
                            "decisions": list(cited.get(proposal.statement, [])),
                            "state": _hook_state(state, proposal.statement, proposal.column),
                            "refused": refine.nesting(proposal.column, proposal.choice),
                        }
                        for proposal in entry.proposals
                    ],
                    "judge": None
                    if reading is None
                    else {
                        "state": reading.state,
                        "columns": [str(key) for key in reading.columns],
                        "model": reading.model,
                    },
                }
            )
    return {"hooks": hooks}


def _hook_state(state: State, statement: str, column: ColumnKey) -> str:
    """What became of a hook statement the session proposed as a rule.

    ``replaced`` when the column's accepted rule cites it, so rendering takes
    it out of its hook; ``open`` while a proposal citing it waits; ``kept``
    otherwise, when the hook runs it as written.
    """
    cites = HookEvidence(hook=statement)
    current = state.decision(column, Channel.HANDLING)
    if current is not None and cites in current.evidence:
        return "replaced"
    found = state.subject(state.resolve(column))
    waiting = any(
        state.decisions[seq].status is DecisionStatus.PROPOSED
        and cites in state.decisions[seq].evidence
        for seq in (() if found is None else found.decisions)
    )
    return "open" if waiting else "kept"


def _code_bases(state: State, *, case_sensitive: bool) -> JsonValue:
    """Every code base, its live uses, and the tables whose disposition its uses question."""
    uses: dict[str, list[JsonValue]] = {name: [] for name in state.bases}
    used: dict[TableKey | None, set[str]] = {}
    for record in state.facts.values():
        fact = record.fact
        # A removed code base's uses are all contradicted, so every live use's base is here.
        if not isinstance(fact, CodeUseFact) or record.contradicted is not None:
            continue
        uses[fact.code.name].append(
            {
                "fact": record.id,
                "subject": str(record.subject),
                "path": fact.path,
                "line": fact.line,
                "use": str(fact.use),
            }
        )
        used.setdefault(_table_of(record.subject), set()).add(fact.code.name)
    bases: list[JsonValue] = []
    for name, base in sorted(state.bases.items()):
        added = base.added
        bases.append(
            {
                "name": name,
                "key": str(base.key),
                "revision": base.key.revision,
                "pinned": None if added.pinned is None else str(added.pinned),
                "location": added.location,
                "ref": added.ref,
                "paths": list(added.paths),
                "credentials": added.credentials,
                "added": added.seq,
                "scanned": base.scanned.isoformat(),
                "uses": uses[name],
            }
        )
    unread: list[JsonValue] = []
    excluded: list[JsonValue] = []
    tables = sorted((key for key in state.subjects if isinstance(key, TableKey)), key=str)
    for table in tables if state.bases else ():
        disposition = _disposition(state, table, case_sensitive=case_sensitive)
        if disposition is Disposition.KEEP and table not in used:
            unread.append(str(table))
        if disposition is Disposition.EXCLUDE and table in used:
            names: list[JsonValue] = [*sorted(used[table])]
            excluded.append({"table": str(table), "code": names})
    return {"code": bases, "coverage": {"unread": unread, "excluded_used": excluded}}


def _disposition(state: State, table: TableKey, *, case_sensitive: bool) -> Disposition | None:
    record = state.decision(table, Channel.DISPOSITION)
    if record is not None and isinstance(record.choice, DispositionChoice):
        return record.choice.disposition
    covered = state.covering(table, case_sensitive=case_sensitive)
    return None if covered is None else covered.disposition


def _rescanned(refine: Refine, result: Written | Rescanned) -> JsonValue:
    if isinstance(result, Written):
        return _written(refine, result)
    return {"event": None, "also": [], "version": result.version, "key": str(result.key)}


def _error(status: int, code: str, message: str, **more: JsonValue) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, **more}, status_code=status)


def _sse(event: Event) -> str:
    data = event.model_dump_json(exclude_none=True)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {data}\n\n"


_FAILURES: tuple[tuple[type[Exception], int, str], ...] = (
    (rights.ForbiddenError, 403, "forbidden"),
    (rights.LockedError, 423, "locked"),
    (NotFoundError, 404, "not_found"),
    (ClosedError, 410, "closed"),
    (NoSourceError, 503, "no_source"),
    (SourceUnreachableError, 503, "source_unreachable"),
    (NoPlannerError, 503, "no_model"),
    (PlanFailedError, 502, "model"),
    (QueueFullError, 429, "too_many_inquiries"),
    (RefusedError, 422, "refused"),
    (SubjectKeyError, 422, "refused"),
    (RenderError, 422, "refused"),
    (SpecFileError, 422, "refused"),
)


def _held_back(error: ClaimedError | OverBudgetError) -> JSONResponse:
    """A claim another actor holds, or an inquiry over its actor's budget."""
    if isinstance(error, ClaimedError):
        return _error(409, "claimed", str(error), claim=_claim(error.claim))
    over = _as_dict(_over(error))
    refused = _error(429, "over_budget", str(error), actor=error.actor, **over)
    if error.resets is not None:
        wait = (error.resets - dt.datetime.now(dt.UTC)).total_seconds()
        refused.headers["Retry-After"] = str(max(math.ceil(wait), 1))
    return refused


def _failed(error: Exception) -> JSONResponse:
    """The response for a request that failed in a way the API explains."""
    if isinstance(error, GuardError | OidcError):
        return _error(error.status, error.code, str(error))
    if isinstance(error, AuthError):
        unknown = error.status == HTTPStatus.UNAUTHORIZED
        refused = _error(error.status, "unauthorized" if unknown else "forbidden", str(error))
        if unknown:
            refused.headers["WWW-Authenticate"] = 'Bearer realm="datadouble refine"'
        return refused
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
    if isinstance(error, ClaimedError | OverBudgetError):
        return _held_back(error)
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
    GuardError,
    OidcError,
    AuthError,
    StaleVersionError,
    ClaimedError,
    OverBudgetError,
    ValidationError,
    *(kind for kind, _, _ in _FAILURES),
)


class _Render(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    files: dict[str, str] = Field(default_factory=dict[str, str])
    """Spec files' current texts, by name, to render into; a file not given renders alone."""


type _Handler = Callable[[Request, Caller], Awaitable[Response]]


# The web view

UI_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self';"
    " connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none';"
    " frame-ancestors 'none'"
)
"""The Content-Security-Policy of the web view's files: its own files only, no inline script."""

_MEDIA = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


@dataclass(frozen=True, slots=True)
class Asset:
    """One of the web view's files, as it is served."""

    body: bytes
    media_type: str
    etag: str


def ui_assets() -> dict[str, Asset]:
    """The web view's files by name, from the ``page`` directory in the package.

    ``make page`` builds them from ``core/ui``, and every released package has
    them. A checkout nobody built them in has none.
    """
    found: dict[str, Asset] = {}
    page = files("datadouble.survey").joinpath("page")
    if not page.is_dir():
        return found
    for entry in page.iterdir():
        media = _MEDIA.get(Path(entry.name).suffix)
        if media is not None and entry.is_file():
            body = entry.read_bytes()
            found[entry.name] = Asset(body, media, f'"{sha256(body).hexdigest()[:32]}"')
    return found


def _served(request: Request, asset: Asset) -> Response:
    headers = {
        "Content-Security-Policy": UI_CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-cache",
        "ETag": asset.etag,
    }
    if request.headers.get("if-none-match") == asset.etag:
        return Response(status_code=304, headers=headers)
    return Response(asset.body, media_type=asset.media_type, headers=headers)


_NO_TOKENS = "this session has no tokens: every caller acts as its owner"

_NOT_KEPT = {"Cache-Control": "no-store", "Pragma": "no-cache", "Expires": "0"}
"""Headers that tell a browser and any proxy not to keep a response: a real preview's."""

_CALLBACK = "/oidc/callback"
"""Where the organization's provider sends a browser back."""

_OIDC_SECONDS = 600
"""How long the cookie that ties a provider's sign-in to its browser lasts."""

_SIGNED_IN = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
    '<meta http-equiv="refresh" content="0; url=/"><title>Signed in</title></head>'
    '<body><p>Signed in. <a href="/">Open the survey</a>.</p></body></html>'
)

type _Page = Callable[[Request], Awaitable[Response]]


def _oidc_cookie(request: Request) -> str:
    """The cookie that ties a sign-in through the provider to the browser that started it."""
    return f"{cookie_name(request)}_oidc"


class _Api:
    def __init__(
        self,
        refine: Refine,
        authorize: Authorize,
        tokens: Tokens | None,
        guard: Guard,
        stopping: Callable[[], bool],
    ) -> None:
        self.refine = refine
        self.oidc = authorize.oidc if isinstance(authorize, TokenAuth) else None
        self.authorize = authorize
        self.guard = guard
        self.tokens = tokens
        self.stopping = stopping
        self.closed: Callable[[], None] = lambda: None
        self.assets = ui_assets()
        self.previews = Previews(refine)

    @property
    def context(self) -> KeyContext:
        return KeyContext(self.refine.state.header.table_parts)

    def endpoint(
        self, handler: _Handler, needs: Role = Role.CONTRIBUTOR
    ) -> Callable[[Request], Awaitable[Response]]:
        async def answered(request: Request) -> Response:
            try:
                self.guard(request)
                if request.method == "GET" and "token" in request.query_params:
                    return self._welcome(request)
                grant = self.authorize(request)
                caller = Caller(grant.caller.actor, grant.role)
                with self.refine.reading() as state:
                    role = rights.role_at(state, caller, None)
                if not role.covers(needs):
                    message = (
                        f"{grant.caller.actor.id} is a {role}, and only an {needs} may"
                        f" {request.method} {request.url.path}"
                    )
                    raise AuthError(403, message)
                request.state.grant = grant
                return await handler(request, caller)
            except _EXPLAINED as error:
                return _failed(error)

        return answered

    def page(self, name: str | None = None) -> Callable[[Request], Awaitable[Response]]:
        """An endpoint for the web view's file ``name``, or the one its path names.

        The files hold nothing about the survey, so they need no token: the
        page asks the API who the caller is, and explains how to sign in when
        the answer is no one. The guard still checks every request, and a
        ``?token=`` signs the browser in, as on any other path.
        """

        async def answered(request: Request) -> Response:
            try:
                self.guard(request)
                if "token" in request.query_params:
                    return self._welcome(request)
                wanted = name or request.path_params["name"]
                asset = self.assets.get(wanted)
                if asset is None:
                    message = (
                        f"the web view has no file {wanted!r}"
                        if self.assets
                        else "this checkout has no web view yet: build it with `make page`"
                    )
                    raise NotFoundError(message)
                return _served(request, asset)
            except _EXPLAINED as error:
                return _failed(error)

        return answered

    def _welcome(self, request: Request) -> Response:
        """A browser opening a URL with ``?token=``: sign it in with a cookie, off the URL.

        The cookie holds a short-lived sign-in made from the token, not the token.
        """
        if self.tokens is None:
            raise NotFoundError(_NO_TOKENS)
        credential, ends = self.tokens.sign_in(request.query_params["token"])
        url = request.url.remove_query_params("token")
        target = url.path + (f"?{url.query}" if url.query else "")
        return self._signed_in(request, RedirectResponse(target, status_code=303), credential, ends)

    def _signed_in(
        self, request: Request, response: Response, credential: str, ends: dt.datetime
    ) -> Response:
        """``response``, setting the cookie that holds a browser's sign-in ``credential``."""
        tokens = self._tokens()
        response.set_cookie(
            cookie_name(request),
            credential,
            max_age=max(int((ends - tokens.now()).total_seconds()), 0),
            path="/",
            httponly=True,
            secure=request.url.scheme == "https" or self.guard.behind_proxy(request),
            samesite="strict",
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    # Signing in through the organization's provider

    def _oidc(self) -> Oidc:
        if self.oidc is None:
            message = "this session takes no sign-in through a provider; sign in with a token"
            raise NotFoundError(message)
        return self.oidc

    def oidc_page(self, step: Callable[[Request], Awaitable[Response]]) -> _Page:
        """An endpoint of the provider's sign-in: it needs no token, only the guard."""

        async def answered(request: Request) -> Response:
            try:
                self.guard(request)
                return await step(request)
            except _EXPLAINED as error:
                return _failed(error)

        return answered

    async def oidc_start(self, request: Request) -> Response:
        """Send the browser to the provider, with a cookie that ties the sign-in to it."""
        oidc = self._oidc()
        scheme = "https" if self.guard.behind_proxy(request) else request.url.scheme
        own = f"{scheme}://{request.headers.get('host', '')}{_CALLBACK}"
        url, binding = await run_in_threadpool(oidc.begin, oidc.redirect_url(own))
        response = RedirectResponse(url, status_code=303)
        # Lax, not strict: the provider sends the browser back from its own site.
        response.set_cookie(
            _oidc_cookie(request),
            binding,
            max_age=_OIDC_SECONDS,
            path=_CALLBACK,
            httponly=True,
            secure=scheme == "https",
            samesite="lax",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    async def oidc_back(self, request: Request) -> Response:
        """The provider sends the browser back: check who it is, and sign the browser in."""
        oidc = self._oidc()
        query = request.query_params
        if "error" in query:
            message = f"the provider refused the sign-in: {query['error'][:100]}"
            raise OidcError(401, "unauthorized", message)
        state, code = query.get("state"), query.get("code")
        if not state or not code:
            message = "the provider sent the browser back with no code or no state"
            raise OidcError(400, "invalid_request", message)
        binding = request.cookies.get(_oidc_cookie(request))
        person = await run_in_threadpool(oidc.finish, state, code, binding)
        credential, ends = self._tokens().sign_in_as(person.acts_as, person.role)
        # A page that moves on by itself, not a redirect: the browser arrived from the
        # provider's site, and the strict cookie goes along only with a move from this one.
        page = HTMLResponse(_SIGNED_IN, headers={"Cache-Control": "no-store"})
        page.delete_cookie(_oidc_cookie(request), path=_CALLBACK)
        return self._signed_in(request, page, credential, ends)

    def _when(self, seq: int) -> str:
        """The time of event ``seq``."""
        return self.refine.event(seq).at.isoformat()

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

    # Callers and tokens

    async def me(self, request: Request, caller: Caller) -> Response:
        grant: Grant = request.state.grant
        with self.refine.reading() as state:
            role = rights.role_at(state, caller, None)
            roles, agents = state.authority.granted(caller.actor.id)
            human = caller.actor.kind is ActorKind.HUMAN
            granted: JsonValue = {
                "roles": [_role_grant(record) for record in roles] if human else [],
                "agents": [_agent_grant(record) for record in agents],
            }
        body: JsonValue = {
            "actor": _dump(grant.caller.actor),
            "role": str(role),
            "granted": granted,
            "token": None if grant.token is None else grant.token.shown(self._tokens().now()),
        }
        return JSONResponse(body)

    def _tokens(self) -> Tokens:
        if self.tokens is None:
            raise NotFoundError(_NO_TOKENS)
        return self.tokens

    async def sign_out(self, request: Request, caller: Caller) -> Response:
        del caller
        grant: Grant = request.state.grant
        if self.tokens is not None:
            self.tokens.sign_out(grant)
        response = JSONResponse({"signed_out": grant.browser is not None})
        response.delete_cookie(cookie_name(request), path="/")
        return response

    async def list_tokens(self, request: Request, caller: Caller) -> Response:
        del request, caller
        tokens = self._tokens()
        now = tokens.now()
        return JSONResponse({"tokens": [record.shown(now) for record in tokens.records()]})

    async def issue(self, request: Request, caller: Caller) -> Response:
        del caller
        tokens = self._tokens()
        body = await self._body(request, Issue)
        token, record = await run_in_threadpool(tokens.issue, request.state.grant, body)
        shown = record.shown(tokens.now())
        return JSONResponse({"token": token, "record": shown}, status_code=201)

    async def revoke(self, request: Request, caller: Caller) -> Response:
        del caller
        tokens = self._tokens()
        record = await run_in_threadpool(tokens.revoke, request.path_params["id"])
        return JSONResponse({"record": record.shown(tokens.now())})

    # Reads

    async def survey(self, request: Request, caller: Caller) -> Response:
        del request, caller
        background = self.refine.background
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
                    "adopted": unresolved.adopted,
                },
                "questions": [
                    _question(record) for record in state.open_questions() if record.subject is None
                ],
                "subjects": len(state.subjects),
                "code": dict(sorted(state.code.items())),
                "rendered": {
                    str(name): {"event": event.seq, "digest": event.digest}
                    for name, event in sorted(state.rendered.items())
                },
                "inquiries": [record.id for record in state.running()],
                "source": self.refine.inquirer is not None,
                "pulled": _pulled(self.refine.last_pull),
                "claims": _claims(self.refine),
                "judge_pass": None if background is None else background.report(),
                "sources": _sources(self.refine.variables),
                "restart_help": self.refine.restart_help is not None,
            }
        return JSONResponse(body)

    async def policies(self, request: Request, caller: Caller) -> Response:
        del request, caller

        def listed() -> list[JsonValue]:
            # Read whole under the session's lock: a decision may change while it is listed.
            with self.refine.reading():
                return [
                    {
                        **_as_dict(_decision(record)),
                        "matches": [str(key) for key in preview.matches],
                        "held": [str(key) for key in preview.held],
                        "decided": [str(key) for key in preview.decided],
                    }
                    for record, preview in self.refine.policies()
                ]

        body = await run_in_threadpool(listed)
        return JSONResponse({"policies": body})

    async def log(self, request: Request, caller: Caller) -> Response:
        # Only a pull that asks counts as one, and never a HEAD, which reads nothing.
        record = request.method == "GET" and request.query_params.get("record") in _TRUE
        data = await run_in_threadpool(lambda: self.refine.pull(caller, record=record))
        return Response(data, media_type="application/x-ndjson")

    async def subjects(self, request: Request, caller: Caller) -> Response:
        del caller
        unresolved = request.query_params.get("unresolved") in _TRUE
        under_text = request.query_params.get("under")
        rewritten = self.refine.rewritten()
        with self.refine.reading() as state:
            under = None
            if under_text is not None:
                under = state.resolve(parse_key(under_text, state.header.table_parts))
            currents = _currents(state)
            inside = [
                record for record in state.walk() if under is None or _within(record.key, under)
            ]
            found = [
                {
                    **_summary(state, record, currents, self._when, rewritten),
                    "source": self.refine.source_of(record.key),
                }
                for record in inside
                if not unresolved or _unresolved(state, record)
            ]
            covered = _covered(
                state,
                (record.key for record in inside),
                case_sensitive=self.refine.case_sensitive,
            )
        return JSONResponse({"subjects": found, "covered": covered})

    async def subject(self, request: Request, caller: Caller) -> Response:
        del caller
        key = self._subject(request)
        rewritten = self.refine.rewritten()
        with self.refine.reading() as state:
            record = state.subject(key)
            resolved = state.resolve(key)
            table = resolved if isinstance(resolved, TableKey) else None
            covered = (
                None
                if table is None
                else state.covering(table, case_sensitive=self.refine.case_sensitive)
            )
            holding = self.refine.claims.holding(resolved)
            claim = None if holding is None else _claim(holding)
            if record is None:
                if not any(_within(other, resolved) for other in state.subjects):
                    message = f"{key} has no history in the survey"
                    raise NotFoundError(message)
                return JSONResponse(
                    {
                        **_as_dict(_unrecorded(resolved, rewritten)),
                        "covered": _coverage(covered),
                        "claim": claim,
                    }
                )
            body: JsonValue = {
                **_as_dict(
                    {
                        **_summary(
                            state, record, _current_of(state, record), self._when, rewritten
                        ),
                        "source": self.refine.source_of(record.key),
                    }
                ),
                "covered": _coverage(covered),
                "claim": claim,
                "events": [json_of(self.refine.event(seq)) for seq in record.events],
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
        # A browser's EventSource reconnects to the URL it first opened, ?since= and all, and
        # says where it got to in Last-Event-ID; so the header, when it has a number, wins.
        header = request.headers.get("last-event-id", "")
        since = int(header) if header.isdigit() else self._number(request, "since", 0)
        grant: Grant = request.state.grant
        return StreamingResponse(
            self._streamed(since, lambda: self._holds(grant)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def _holds(self, grant: Grant) -> bool:
        """Whether ``grant`` still holds: its token, its sponsor's, and its browser sign-in."""
        if self.tokens is None:
            return True
        try:
            self.tokens.recheck(grant)
        except AuthError:
            return False
        return True

    async def _streamed(self, since: int, holds: Callable[[], bool]) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def woken() -> None:
            # A write can come after the server's loop has closed; nobody is watching then.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

        undo = self.refine.subscribe(woken)
        sent = since
        quiet = 0
        claimed = "[]"
        pulled = None
        try:
            while True:
                wake.clear()
                # Checked on every wake and every second: a token revoked or expired, or an
                # agent's sponsor gone, ends the stream instead of feeding it events.
                if not holds():
                    yield ": the token no longer works; the stream ends\n\n"
                    return
                # Read the stop first: close writes its last events before it sets closed, so
                # the events read after a stop is seen include them.
                ending = self.refine.closed or self.refine.stopped or self.stopping()
                for event in self.refine.since(sent):
                    yield _sse(event)
                    sent = event.seq
                # Claims aren't events: each change, an expiry included, sends them all, with
                # no id, so a reconnect's Last-Event-ID still names the last event.
                claims = json.dumps(_claims(self.refine), separators=(",", ":"))
                if claims != claimed:
                    yield f'event: claims\ndata: {{"claims":{claims}}}\n\n'
                    claimed = claims
                # Nor is a pull an event of the survey: it only reads. A new stream starts with
                # the last one, which may have come after its reader read the survey.
                last = self.refine.last_pull
                if last != pulled:
                    pulled = last
                    said = json.dumps(_pulled(pulled), separators=(",", ":"))
                    yield f'event: pulled\ndata: {{"pulled":{said}}}\n\n'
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
                message = "the survey has no such inquiry"
                raise NotFoundError(message)
            body = _inquiry(record, self.refine.answer_of(seq))
        return JSONResponse(body)

    async def claims(self, request: Request, caller: Caller) -> Response:
        del request, caller
        return JSONResponse({"claims": _claims(self.refine)})

    async def claim(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, ClaimSubject)
        claim = await run_in_threadpool(self.refine.claim, caller, body)
        return JSONResponse({"claim": _claim(claim)})

    async def release(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, ReleaseClaim)
        with self.refine.reading() as state:
            anyone = rights.role_at(state, caller, None).covers(Role.OWNER)
        released = await run_in_threadpool(lambda: self.refine.release(caller, body, anyone=anyone))
        return JSONResponse({"released": _claim(released)})

    async def budgets(self, request: Request, caller: Caller) -> Response:
        del request, caller
        return JSONResponse(await run_in_threadpool(_budgets, self.refine))

    async def set_budget(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, SetBudget)
        return await self._wrote(lambda: self.refine.set_budget(caller, body))

    def _real_preview(self, grant: Grant) -> bool:
        """Whether ``grant``'s holder may see real values: the session's owner, when it allows."""
        return self.refine.real_preview and grant.caller.actor == self.refine.owner

    async def preview(self, request: Request, caller: Caller) -> Response:
        wanted = asked(self._subject(request), request.query_params)
        grant: Grant = request.state.grant
        real = wanted.values is Values.REAL
        if real and not self.refine.real_preview:
            message = (
                "this session shows no real values; its owner starts it with --allow-real-preview"
            )
            raise AuthError(403, message)
        if real and not self._real_preview(grant):
            message = f"only the session's owner, {self.refine.owner.id}, sees real values"
            raise AuthError(403, message)
        shown = await run_in_threadpool(
            self.previews.show, wanted, real_preview=self._real_preview(grant)
        )
        if not real:
            return JSONResponse(shown.body)
        # Recorded before a real value leaves the session; a closed session sends none.
        await run_in_threadpool(self.refine.viewed, caller, wanted.table, wanted.rules, shown.rows)
        return JSONResponse(shown.body, headers=_NOT_KEPT)

    async def render(self, request: Request, caller: Caller) -> Response:
        del caller
        given = await self._body(request, _Render)
        texts = await run_in_threadpool(self.refine.render, given.files)
        return JSONResponse({"specs": [{"file": f, "text": t} for f, t in texts.items()]})

    async def assistant(self, request: Request, caller: Caller) -> Response:
        asked = await self._body(request, Assist)
        return JSONResponse(await run_in_threadpool(assist, self.refine, caller, asked))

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
        body = await self._body(request, Decide)
        return await self._wrote(lambda: self.refine.accept(caller, seq, body))

    async def accept_batch(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, AcceptBatch)
        batched = await run_in_threadpool(self.refine.accept_batch, caller, body)
        answer: dict[str, JsonValue] = {"plan": _plan(batched.plan), "dry_run": body.dry_run}
        if batched.written is not None:
            answer |= _as_dict(_written(self.refine, batched.written))
            answer["change"] = batched.written.event.seq
        return JSONResponse(answer)

    async def confirm(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Decide)
        return await self._wrote(lambda: self.refine.confirm(caller, seq, body))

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

    async def hooks(self, request: Request, caller: Caller) -> Response:
        del request, caller
        return JSONResponse(_hooks(self.refine))

    async def code_bases(self, request: Request, caller: Caller) -> Response:
        del request, caller
        with self.refine.reading() as state:
            body = _code_bases(state, case_sensitive=self.refine.case_sensitive)
        return JSONResponse(body)

    async def add_code(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, AddCode)
        return await self._wrote(lambda: self.refine.add_code(caller, body))

    # Changes, sizes and table patterns

    async def choose(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Choose)
        return await self._wrote(lambda: self.refine.choose(caller, body))

    async def changes(self, request: Request, caller: Caller) -> Response:
        everyone = request.query_params.get("everyone") in _TRUE
        found = self.refine.changes(caller, everyone=everyone)
        with self.refine.reading() as state:
            body = [_change(state, change, why) for change, why in found]
        return JSONResponse({"changes": body})

    async def undo(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Decide)
        return await self._wrote(lambda: self.refine.undo(caller, seq, body))

    async def core(self, request: Request, caller: Caller) -> Response:
        del request, caller
        with self.refine.reading() as state:
            body = seeding.as_json(state)
        return JSONResponse(body)

    async def add_size(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, AddSize)
        return await self._wrote(lambda: self.refine.add_size(caller, body))

    async def remove_size(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, RemoveSize)
        return await self._wrote(lambda: self.refine.remove_size(caller, body))

    async def add_pattern(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, AddPattern)
        return await self._wrote(lambda: self.refine.add_pattern(caller, body))

    async def remove_pattern(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, RemovePattern)
        return await self._wrote(lambda: self.refine.remove_pattern(caller, body))

    async def pattern_preview(self, request: Request, caller: Caller) -> Response:
        del caller
        glob = request.query_params.get("glob")
        if glob is None:
            message = "say which glob to preview, with ?glob="
            raise RefusedError(message)
        with self.refine.reading() as state:
            found = preview(state, glob, case_sensitive=self.refine.case_sensitive)
            body: JsonValue = {
                "glob": glob,
                "tables": [_matched(each) for each in found],
                "kept_by_name": [str(each.table) for each in found if each.named],
            }
        return JSONResponse(body)

    async def restart_help(self, request: Request, caller: Caller) -> Response:
        del request, caller
        text = self.refine.restart_help
        if text is None:
            message = "this session was started without --restart-help"
            raise NotFoundError(message)
        return Response(text, media_type="text/markdown; charset=utf-8")

    async def access(self, request: Request, caller: Caller) -> Response:
        del request, caller
        with self.refine.reading() as state:
            body = _access(state, live=False)
        return JSONResponse(body)

    async def grant_role(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, GrantRole)
        return await self._wrote(lambda: self.refine.grant_role(caller, body), status=201)

    async def grant_agent(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, GrantAgent)
        return await self._wrote(lambda: self.refine.grant_agent(caller, body), status=201)

    async def revoke_grant(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Note)
        return await self._wrote(lambda: self.refine.revoke_grant(caller, seq, body))

    async def lock(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Lock)
        return await self._wrote(lambda: self.refine.lock(caller, body), status=201)

    async def lift(self, request: Request, caller: Caller) -> Response:
        seq = self._number(request, "id")
        body = await self._body(request, Note)
        return await self._wrote(lambda: self.refine.lift(caller, seq, body))

    async def rescan(self, request: Request, caller: Caller) -> Response:
        name = request.path_params["name"]
        body = await self._body(request, Note)
        result = await run_in_threadpool(self.refine.rescan_code, caller, name, body)
        return JSONResponse(_rescanned(self.refine, result))

    async def remove_code(self, request: Request, caller: Caller) -> Response:
        name = request.path_params["name"]
        body = await self._body(request, Note)
        return await self._wrote(lambda: self.refine.remove_code(caller, name, body))

    async def uses(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, RecordUses)
        return await self._wrote(lambda: self.refine.record_code_uses(caller, body))

    async def close(self, request: Request, caller: Caller) -> Response:
        body = await self._body(request, Note)
        pull = request.query_params.get("pull") in _TRUE

        def closing() -> tuple[Written, bytes | None]:
            # One hold of the session's lock: nothing is written between the close and the pull.
            with self.refine.reading():
                written = self.refine.close(caller, body)
                return written, self.refine.pull(caller, record=True) if pull else None

        written, log = await run_in_threadpool(closing)
        answer = _as_dict(_written(self.refine, written))
        if log is not None:
            answer = {**answer, "log": log.decode()}
        self.closed()
        return JSONResponse(answer)


def _item(item: batching.Item) -> JsonValue:
    return {
        "subject": str(item.subject),
        "action": str(item.action),
        "decision": item.decision,
        "choice": _dump(item.choice),
        "kind": item.kind,
        "keeps_real": item.keeps_real,
    }


def _items(items: list[batching.Item]) -> JsonValue:
    """One side of a batch: its items, their count by kind, and how many keep real values."""
    kinds: dict[str, int] = {}
    for item in items:
        kinds[item.kind] = kinds.get(item.kind, 0) + 1
    return {
        "count": len(items),
        "kinds": dict(sorted(kinds.items())),
        "keeps_real": sum(1 for item in items if item.keeps_real),
        "items": [_item(item) for item in items],
    }


def _plan(found: batching.Plan) -> JsonValue:
    """What a batch would do: its scope, what it accepts and confirms, and what it skips."""
    return {
        "scope": found.scope,
        "filter": found.filter,
        "level": str(found.level),
        "confirm": found.name,
        "seq": found.seq,
        "digest": found.digest,
        "proposals": _items(found.proposals),
        "unreviewed": _items(found.unreviewed),
        "skipped": [
            {"subject": str(skip.subject), "why": str(skip.why), "reason": skip.reason}
            for skip in found.skipped
        ],
    }


def _batch_change(state: State, change: Change, batch: Batch) -> JsonValue:
    """What a batch did to each subject, and how many of each."""
    items: list[JsonValue] = []
    counts = {"accept": 0, "confirm": 0, "keep": 0}
    for item in change.items:
        record = state.decisions[item.decision or item.id]
        kind = {"change": "keep"}.get(str(item.kind), str(item.kind))
        counts[kind] += 1
        items.append(
            {
                "kind": kind,
                "subject": str(record.subject),
                "channel": str(record.channel),
                "decision": record.id,
                "choice": _dump(record.choice),
            }
        )
    return {
        "scope": batch.scope,
        "filter": batch.filter,
        "accepted": counts["accept"],
        "confirmed": counts["confirm"],
        "kept": counts["keep"],
        "items": items,
    }


def _change(state: State, change: Change, why: str | None) -> JsonValue:
    """A change in ``GET /changes``: what it did, what it replaced, and whether it can be undone.

    A code base's change names the code base at the revision it added or
    removed, with no channel, decision or choice. A batch names its scope,
    with what it did to each subject under ``batch``.
    """
    replaced = None if change.replaced is None else state.decisions[change.replaced]
    batch: JsonValue = None
    if change.batch is not None:
        subject, channel, decision, choice = change.batch.scope, None, None, None
        batch = _batch_change(state, change, change.batch)
    elif change.decision is None:
        subject, channel, decision, choice = str(change.code), None, None, None
    else:
        record = state.decisions[change.decision]
        subject, channel = str(record.subject), str(record.channel)
        decision, choice = record.id, _dump(record.choice)
    return {
        "id": change.id,
        "kind": str(change.kind),
        "actor": _dump(change.actor),
        "at": change.at.isoformat(),
        "subject": subject,
        "channel": channel,
        "decision": decision,
        "choice": choice,
        "before": change.before,
        "replaced": None
        if replaced is None
        else {"decision": replaced.id, "choice": _dump(replaced.choice)},
        "events": list(change.events),
        "undone_by": change.undone,
        "can_undo": why is None,
        "why_not": why,
        "batch": batch,
    }


def _matched(found: Matched) -> JsonValue:
    """A table a pattern preview matches."""
    return {
        "table": str(found.table),
        "disposition": None if found.disposition is None else str(found.disposition),
        "covered": _coverage(found.covered),
        "written": None if found.written is None else found.written.isoformat(),
        "named": list(found.named),
    }


def _sources(variables: Mapping[str, tuple[str, ...]]) -> JsonValue:
    """Each source's connection variables and whether each is set on the server, never its value."""
    return [
        {
            "name": name,
            "variables": [{"name": each, "set": bool(os.environ.get(each))} for each in names],
        }
        for name, names in sorted(variables.items())
    ]


def _pulled(pull: Pull | None) -> JsonValue:
    if pull is None:
        return None
    return {"at": pull.at.isoformat(), "seq": pull.seq, "by": pull.by}


def _as_dict(value: JsonValue) -> Mapping[str, JsonValue]:
    return value if isinstance(value, dict) else {}


def application(
    refine: Refine,
    authorize: Authorize,
    *,
    guard: Guard | None = None,
    stopping: Callable[[], bool] = lambda: False,
    on_close: Callable[[], None] = lambda: None,
) -> Starlette:
    """The session's HTTP API, as an ASGI application.

    ``authorize`` says who each request's caller is: :class:`TokenAuth` when
    serving, whose tokens the token endpoints manage, and :class:`AsOwner`
    only in tests. ``guard``
    checks every request first, whatever ``authorize`` is; by default it
    accepts the loopback names only. ``stopping`` tells event streams the
    server is shutting down, and ``on_close`` runs after a person closes the
    session. A :class:`TokenAuth` with ``oidc`` also signs people in through
    the organization's provider.
    """
    tokens = authorize.tokens if isinstance(authorize, TokenAuth) else None
    api = _Api(refine, authorize, tokens, guard or Guard(), stopping)
    api.closed = on_close
    get, post = ["GET"], ["POST"]
    owner = Role.OWNER

    def route(
        path: str, handler: _Handler, methods: list[str], needs: Role = Role.CONTRIBUTOR
    ) -> Route:
        return Route(path, api.endpoint(handler, needs), methods=methods)

    routes = [
        Route("/", api.page("index.html"), methods=get),
        Route("/ui/{name}", api.page(), methods=get),
        Route("/oidc/sign-in", api.oidc_page(api.oidc_start), methods=get),
        Route(_CALLBACK, api.oidc_page(api.oidc_back), methods=get),
        route("/me", api.me, get),
        route("/sign-out", api.sign_out, post),
        route("/tokens", api.list_tokens, get, owner),
        route("/tokens", api.issue, post, owner),
        route("/tokens/{id}/revoke", api.revoke, post, owner),
        route("/survey", api.survey, get),
        route("/survey/events.jsonl", api.log, get),
        route("/subjects", api.subjects, get),
        route("/subjects/{key:path}", api.subject, get),
        route("/policies", api.policies, get),
        route("/events", api.events, get),
        route("/events/stream", api.stream, get),
        route("/decisions", api.propose, post),
        route("/decisions/{id}/amend", api.amend, post),
        route("/decisions/{id}/accept", api.accept, post),
        route("/decisions/{id}/confirm", api.confirm, post),
        route("/accept", api.accept_batch, post),
        route("/decisions/{id}/reject", api.reject, post),
        route("/decisions/{id}/supersede", api.supersede, post),
        route("/questions", api.ask, post),
        route("/questions/{id}/answer", api.answer, post),
        route("/questions/{id}/withdraw", api.withdraw, post),
        route("/inquiries", api.inquire, post),
        route("/inquiries/{id}", api.inquiry, get),
        route("/claims", api.claims, get),
        route("/claims", api.claim, post),
        route("/claims/release", api.release, post),
        route("/budgets", api.budgets, get),
        route("/budgets", api.set_budget, post, owner),
        route("/hooks", api.hooks, get),
        route("/code", api.code_bases, get),
        route("/code", api.add_code, post, owner),
        route("/code/uses", api.uses, post),
        route("/code/{name}/rescan", api.rescan, post),
        route("/code/{name}/remove", api.remove_code, post, owner),
        route("/render", api.render, post),
        route("/assistant", api.assistant, post),
        route("/preview/{key:path}", api.preview, get),
        route("/access", api.access, get),
        route("/grants/roles", api.grant_role, post, owner),
        route("/grants/agents", api.grant_agent, post, owner),
        route("/grants/{id}/revoke", api.revoke_grant, post, owner),
        route("/locks", api.lock, post),
        route("/locks/{id}/lift", api.lift, post),
        route("/close", api.close, post, owner),
        route("/changes", api.choose, post),
        route("/changes", api.changes, get),
        route("/changes/{id}/undo", api.undo, post),
        route("/sizes", api.add_size, post),
        route("/core", api.core, get),
        route("/sizes/remove", api.remove_size, post),
        route("/patterns", api.add_pattern, post),
        route("/patterns/remove", api.remove_pattern, post),
        route("/patterns/preview", api.pattern_preview, get),
        route("/restart-help", api.restart_help, get),
    ]
    return Starlette(routes=routes)


@dataclass(frozen=True, slots=True)
class Listening:
    """Where a session listens, as its clients reach it."""

    url: str
    """The session's base URL."""
    owner_url: str | None
    """The owner's URL with their token, when this start made one; shown once."""
    encryption: Encryption | None


def shown_host(host: str) -> str:
    """``host`` as a URL shows it: this machine's name for every address, IPv6 in brackets."""
    with contextlib.suppress(ValueError):
        if ipaddress.ip_address(host).is_unspecified:
            host = socket.gethostname()
    return f"[{host}]" if ":" in host else host


def guard_for(host: str, allow: tuple[str, ...] = ()) -> Guard:
    """The guard of a session listening on ``host``.

    It always answers to the loopback names, ``host`` and ``allow``, and takes
    an ``https://`` page's ``Origin`` for a name in ``allow``, which a proxy
    may serve over TLS. Beyond
    loopback it also answers to this machine's names and to any IP address,
    since no page can rebind a name it doesn't control to an address.
    """
    proxied = frozenset(name.lower() for name in allow)
    names = {*LOOPBACK_NAMES, host.lower(), *proxied}
    if is_loopback(host):
        return Guard(frozenset(names), proxied=proxied)
    names |= {socket.gethostname().lower(), socket.getfqdn().lower()}
    return Guard(frozenset(names), any_address=True, proxied=proxied)


@dataclass(frozen=True, slots=True)
class Reach:
    """How clients reach a session, besides its address."""

    tls: TlsOptions = field(default_factory=TlsOptions)
    new_owner_token: bool = False
    """Replace the owner's token, revoking the old one."""
    allow_hosts: tuple[str, ...] = ()
    """More names clients may reach the session by, such as a proxy's or a tunnel's."""
    say: Callable[[str], None] = lambda _: None
    """Where warnings go."""
    oidc: Settings | None = None
    """How people sign in through the organization's provider, if they may."""


def serve(
    refine: Refine,
    listen: str = DEFAULT_LISTEN,
    ready: Callable[[Listening], None] = lambda _: None,
    reach: Reach | None = None,
) -> None:
    """Serve ``refine``'s API on ``listen`` until a person closes the session or a signal stops it.

    Every request needs a token. The owner's token is made the first time a
    state directory is served, or again with ``reach.new_owner_token``, and
    ``ready`` gets it in the owner URL, once the session listens; port 0
    picks a free port. TLS follows :func:`datadouble.survey.tls.encryption`.
    """
    reach = reach or Reach()
    host, port = parse_listen(listen)
    encrypted = encryption(reach.tls, host, refine.directory, reach.say)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listening = socket.create_server((host, port), family=family)
    # Made once the port is bound, so a token is never made that nobody is shown.
    tokens, secret = Tokens.open(refine.directory, refine.owner, renew=reach.new_owner_token)
    servers: list[uvicorn.Server] = []

    def stopping() -> bool:
        return any(server.should_exit for server in servers)

    def closed() -> None:
        for server in servers:
            server.should_exit = True

    app = application(
        refine,
        TokenAuth(tokens, None if reach.oidc is None else Oidc(reach.oidc)),
        guard=guard_for(host, reach.allow_hosts),
        stopping=stopping,
        on_close=closed,
    )
    config = uvicorn.Config(
        app,
        lifespan="off",
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=5,
        ssl_certfile=None if encrypted is None else encrypted.cert,
        ssl_keyfile=None if encrypted is None else encrypted.key,
    )
    server = uvicorn.Server(config)
    servers.append(server)
    bound = listening.getsockname()[1]
    scheme = "http" if encrypted is None else "https"
    url = f"{scheme}://{shown_host(host)}:{bound}"
    owner_url = None if secret is None else f"{url}/?token={secret}"
    ready(Listening(url, owner_url, encrypted))
    with contextlib.suppress(KeyboardInterrupt):
        server.run(sockets=[listening])
