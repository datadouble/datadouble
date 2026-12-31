# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Labelling personal data with a model, inside the privacy boundary.

``datadouble survey`` sends sampled values only to a model the machine lists, and only
labels come back (decision 181). The list is a YAML file named by
``DATADOUBLE_MODELS``, set beside ``DATADOUBLE_BOUNDARY`` by whoever configures
the machine; it is never part of a spec. Each entry names a model:

.. code-block:: yaml

    - name: pii-en
      kind: builtin
      model: knowledgator/gliner-pii-base-v1.0
      languages: [en]

Without the variable, the list is one ``builtin`` entry running the default
model. A spec chooses an entry by name with ``survey.model``; a name the
machine doesn't list fails the run, and nothing ever falls back to another model.

Classifier adapters register under ``datadouble.classifiers``; the entry point
names a callable that takes the entry, a container runtime and an owner
directory, and returns a context manager that yields a :class:`Classifier`.
``builtin`` lives here: it talks HTTP to a span-model server, started as a
container through the runtime unless the entry gives the server's ``url``.

A classifier returns spans as offsets, kinds and scores, never text. Every
answer is checked: a kind outside :class:`Kind`, offsets outside the text or a
score outside 0 to 1 is dropped and counted, so nothing a model writes can
carry a value out of the binary.
"""

import http.client
import ipaddress
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from datadouble import progress
from datadouble.runtime import Container, ContainerError, ContainerRuntime
from datadouble.spec import SecretRef

VARIABLE = "DATADOUBLE_MODELS"
DEFAULT_MODEL = "knowledgator/gliner-pii-base-v1.0"
"""The built-in span model: Apache-2.0 weights, training data not disclosed (decision 181)."""
DEFAULT_IMAGE = "ghcr.io/datadouble/span-model:latest"
"""The span-model server image a ``builtin`` entry starts when it names none."""
JUDGES = frozenset({"openai", "anthropic"})
"""Classifier kinds that judge whole tables (decision 185) and can't mark spans in text."""
_PORT = 8080
_TIMEOUT = 600


class ClassifyError(Exception):
    """A model list that can't be read, a name it doesn't hold, or a classifier that failed."""


class ModelSettingsError(ClassifyError):
    """An entry the machine's operator must fix, such as a key that can't be read: never skipped."""


class ModelMismatchError(ModelSettingsError):
    """A server running another model than its entry names: a mistake, never skipped."""


class Kind(StrEnum):
    """What a model can label inside text; the only words a label may carry."""

    PERSON = "person"
    ADDRESS = "address"
    LOCATION = "location"
    """A city, county, state or country: reported, never a gap on its own."""


class ModelEntry(BaseModel):
    """One model the machine may send values to."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    """What specs and reports call the model."""
    kind: str = Field(min_length=1)
    """The classifier adapter: ``builtin``, or another installed one."""
    model: str = DEFAULT_MODEL
    """The model it runs; for ``builtin``, a Hugging Face model id."""
    languages: tuple[str, ...] = ("en",)
    """The languages the model reads, as ISO 639-1 codes."""
    url: str | None = None
    """Where a server is already running, such as a sidecar; without it ``builtin`` starts one."""
    image: str = DEFAULT_IMAGE
    """The server image ``builtin`` starts when there is no ``url``."""
    key: SecretRef | None = None
    """For ``openai`` and ``anthropic``: the API key, as ``{env: NAME}`` or ``{file: PATH}``,
    never the key itself."""
    concurrency: int = Field(default=1, ge=1, le=32)
    """How many calls its server takes at once; a survey judges that many tables together."""
    retries: int = Field(default=5, ge=0, le=20)
    """How many more times a call that fails in transit is tried; 0 tries each call once."""
    retry_wait: float = Field(default=5.0, gt=0, le=600)
    """Seconds before the first retry; each later wait is twice the one before."""
    retry_wait_max: float = Field(default=120.0, gt=0, le=3600)
    """The longest wait between tries, including one the server asks for."""
    cap_answers: bool = True
    """For ``openai``: cap each answer's length; turn off for a model that reasons first."""

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        """Refuse plain ``http`` except on this machine: real values travel to the server."""
        if value is None:
            return value
        if not value.startswith(("http://", "https://")):
            message = "url must start with http:// or https://"
            raise ValueError(message)
        if value.startswith("http://") and not _loopback(urllib.parse.urlsplit(value).hostname):
            message = (
                "url sends real values, so it must use https:// unless the server is on this"
                " machine (localhost, 127.0.0.1 or ::1), such as a sidecar"
            )
            raise ValueError(message)
        return value


def _loopback(host: str | None) -> bool:
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


DEFAULT_ENTRY = ModelEntry(name="builtin", kind="builtin")
"""The list a machine has when ``DATADOUBLE_MODELS`` is unset."""


class _List(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    models: tuple[ModelEntry, ...]


def load_models(environ: Mapping[str, str] | None = None) -> tuple[ModelEntry, ...]:
    """The machine's model list: the file ``DATADOUBLE_MODELS`` names, or the default entry."""
    env = os.environ if environ is None else environ
    named = env.get(VARIABLE)
    if not named:
        return (DEFAULT_ENTRY,)
    path = Path(named)
    try:
        raw: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        message = f"{VARIABLE} names {path}, which can't be read: {error.strerror}"
        raise ClassifyError(message) from error
    except yaml.YAMLError as error:
        message = f"{VARIABLE} names {path}, which isn't YAML: {error}"
        raise ClassifyError(message) from error
    try:
        listed: object = [] if raw is None else raw
        entries = _List.model_validate({"models": listed}, strict=False).models
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'][1:]) or 'list'}: {e['msg']}"
            for e in error.errors()
        )
        message = f"{path} ({VARIABLE}) isn't a list of models: {problems}"
        raise ClassifyError(message) from error
    names = [e.name for e in entries]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        message = f"{path} ({VARIABLE}) names {', '.join(twice)} more than once"
        raise ClassifyError(message)
    return entries


def select(entries: Sequence[ModelEntry], name: str | None) -> ModelEntry | None:
    """The entry ``name`` picks, or the first; None when the list is empty and none is named."""
    if name is None:
        return entries[0] if entries else None
    for entry in entries:
        if entry.name == name:
            return entry
    listed = ", ".join(e.name for e in entries) or "none"
    message = (
        f"the spec's survey.model names {name!r}, which this machine's model list doesn't"
        f" hold (listed: {listed}); add it to the file {VARIABLE} names, or choose a listed one."
        " Datadouble never falls back to another model"
    )
    raise ClassifyError(message)


@dataclass(frozen=True, slots=True)
class Span:
    """Where in a text a model found something: offsets, never the text itself."""

    start: int
    end: int
    kind: Kind
    score: float


@dataclass(slots=True)
class Answer:
    """A classifier's spans for each text, and how many of its answers were dropped."""

    spans: list[list[Span]]
    dropped: int = 0


class Classifier(Protocol):
    """Labels pieces of text; returns offsets, kinds and scores only."""

    def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
        """Spans of ``kinds`` in each of ``texts``, one list per text, in order."""
        ...


class Judged(StrEnum):
    """What a generative model may say a column, or a JSON path in one, holds (decision 185)."""

    PERSON = "person"
    EMAIL = "email"
    PHONE_NUMBER = "phone_number"
    ADDRESS = "address"
    LOCATION = "location"
    """A city, county, state or country on its own: reported, never a gap."""
    NATIONAL_ID = "national_id"
    PAYMENT_CARD = "payment_card"
    DATE_OF_BIRTH = "date_of_birth"
    IP_ADDRESS = "ip_address"
    CREDENTIAL = "credential"
    """A password, password hash, token or key."""
    FREE_TEXT = "free_text"
    """Private prose with personal data somewhere inside it."""
    PUBLIC_TEXT = "public_text"
    """Prose the organization writes for anyone to read, such as a disclaimer (decision 427)."""
    USER_TEXT = "user_text"
    """Prose its users write for anyone to read, such as a review."""
    GENERATED = "generated"
    """Values the software makes, such as slugs, checksums and status messages."""
    UNCLEAR = "unclear"
    """The judge can't tell from what it saw."""
    NONE = "none"


CLEARED = frozenset({Judged.NONE, Judged.GENERATED, Judged.PUBLIC_TEXT})
"""Kinds that say real values can stay."""

ASKED = frozenset({Judged.USER_TEXT, Judged.UNCLEAR})
"""Kinds a person decides about: they make an unruled column a gap, and suggest no rule."""

PERSONAL = frozenset(Judged) - CLEARED - ASKED - {Judged.LOCATION}
"""Kinds that say a column holds personal data, so an unruled one is a gap."""


class Author(StrEnum):
    """Who writes a column's values, which a judge says before it gives a kind."""

    ORGANIZATION = "organization"
    USERS = "users"
    SOFTWARE = "software"
    UNKNOWN = "unknown"


class Audience(StrEnum):
    """Who can read a column's values, which a judge says before it gives a kind."""

    EVERYONE = "everyone"
    RESTRICTED = "restricted"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class BriefColumn:
    """One column as the judge sees it: its schema, and the JSON paths profiling found in it.

    Engines that record them add the column's label, its description and the
    values it allows (:class:`datadouble.engine.ColumnNotes`).
    """

    name: str
    type: str
    nullable: bool
    paths: tuple[str, ...] = ()
    label: str | None = None
    description: str | None = None
    values: tuple[str, ...] = ()
    seen: "Seen | None" = None


@dataclass(frozen=True, slots=True)
class Seen:
    """What was read of a column, as counts, so a judge knows how much its verdict rests on."""

    read: int
    """Rows read."""
    empty: int
    """Of those, how many hold no value, or only spaces."""
    distinct: int
    """Different values among the rest."""
    typical_length: int
    """The middle length of the rest, in characters."""

    @classmethod
    def of(cls, values: "Sequence[str | None]") -> "Seen":
        """What some sampled values show; a value of only spaces counts as empty."""
        held = [value for value in values if value is not None and value.strip()]
        lengths = sorted(map(len, held))
        return cls(
            read=len(values),
            empty=len(values) - len(held),
            distinct=len(set(held)),
            typical_length=lengths[len(lengths) // 2] if lengths else 0,
        )


@dataclass(frozen=True, slots=True)
class Brief:
    """A table's schema, without values: what the judge is told besides the rows."""

    table: str
    columns: tuple[BriefColumn, ...]
    primary_key: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    """Each foreign key, as ``column -> table.column``."""
    usage: str | None = None
    """How the application uses the values asked about, in the words of whoever read its code."""


@dataclass(frozen=True, slots=True)
class Verdict:
    """A judge's answer for one column, or one JSON path in it: a kind and a confidence."""

    column: str
    path: str | None
    kind: Judged
    confidence: float
    reason: str | None = None
    """One sentence on why, in the judge's words; None when it gave none, or quoted a value."""


@dataclass(slots=True)
class Judgement:
    """A judge's verdicts for one call, and how many of its answers were dropped."""

    verdicts: list[Verdict]
    dropped: int = 0
    unreadable: bool = False
    """Whether the answer as a whole couldn't be read, so no verdicts came of it."""
    log: bool | None = None
    """Whether the judge read the table as a log of what happened; None when it didn't say."""


type Row = Mapping[str, str | None]


@runtime_checkable
class Judge(Protocol):
    """Judges a whole table from its schema and sampled rows; returns kinds per column only."""

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        """Verdicts for ``brief``'s columns from ``rows`` and ``more`` values of sparse columns."""
        ...


@runtime_checkable
class Explainer(Protocol):
    """A judge that can also write a synthetic example of what a column holds."""

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        """An invented value like ``column``'s (or its JSON ``path``'s), free of personal data.

        ``kind`` is the verdict the example explains. The rows are context the
        model reads and must not copy. None when the answer can't be read.
        """
        ...


@runtime_checkable
class HookReader(Protocol):
    """A judge that can read a hook's SQL that a parser couldn't, such as a procedure call."""

    def hook_writes(self, sql: str, columns: Sequence[str]) -> tuple[str, ...] | None:
        """Which of ``columns``, each ``table.column``, the script rewrites in rows already there.

        The answer only ever names entries of ``columns``. None when it can't be read.
        """
        ...


type ClassifierFactory = Callable[
    [ModelEntry, ContainerRuntime | None, Path], AbstractContextManager[Classifier | Judge]
]


def judged(brief: Brief, raw: object, log: object = None) -> Judgement:
    """``raw``, a judge's list of verdicts, kept only where it names the brief's columns and paths.

    ``path`` is empty for the column's own values. A column the table doesn't
    have, a path profiling didn't find in it, a kind outside :class:`Judged` or a
    confidence outside 0 to 1 is dropped and counted. A column's name matches
    whatever its capitals, unless two columns differ only by them. An answer with
    no verdict left in it is unreadable: it never means nothing is personal.
    ``log`` is the answer to whether the table is a log, kept only when it is a boolean.
    """
    items = _as_list(raw)
    if items is None:
        return Judgement(verdicts=[], dropped=1, unreadable=True)
    paths = {c.name: frozenset(c.paths) for c in brief.columns}
    folded = Counter(name.casefold() for name in paths)
    names = {n.casefold(): n for n in paths if folded[n.casefold()] == 1}
    names.update({n: n for n in paths})
    answer = Judgement(verdicts=[], log=log if isinstance(log, bool) else None)
    for item in items:
        verdict = _verdict(item, paths, names)
        if verdict is None:
            answer.dropped += 1
        else:
            answer.verdicts.append(verdict)
    answer.unreadable = bool(brief.columns) and not answer.verdicts
    return answer


class _RawVerdict(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    column: str
    path: str
    kind: Judged = Field(strict=False)
    """A JSON string, so read leniently; the enum still bounds it."""
    confidence: float = Field(ge=0, le=1)
    reason: str = ""
    """Left out by a judge that gives none."""
    author: Author = Field(default=Author.UNKNOWN, strict=False)
    audience: Audience = Field(default=Audience.UNKNOWN, strict=False)

    def settled(self) -> Judged:
        """The kind, or ``unclear`` when it clears a column that the judge's own answers don't."""
        match self.kind:
            case Judged.PUBLIC_TEXT:
                holds = self.author is Author.ORGANIZATION and self.audience is Audience.EVERYONE
            case Judged.GENERATED:
                holds = self.author is Author.SOFTWARE
            case _:
                holds = True
        return self.kind if holds else Judged.UNCLEAR


REASON_LENGTH = 300
"""The longest reason kept, in characters; a longer one is cut at a word."""


def _reason(text: str) -> str | None:
    reason = " ".join(text.split())
    if len(reason) > REASON_LENGTH:
        reason = reason[: REASON_LENGTH - 3].rsplit(" ", 1)[0] + "..."
    return reason or None


def _verdict(
    item: object, paths: Mapping[str, frozenset[str]], names: Mapping[str, str]
) -> Verdict | None:
    try:
        raw = _RawVerdict.model_validate(item)
    except ValidationError:
        return None
    column = names.get(raw.column) or names.get(raw.column.casefold())
    if column is None or (raw.path and raw.path not in paths[column]):
        return None
    return Verdict(
        column=column,
        path=raw.path or None,
        kind=raw.settled(),
        confidence=raw.confidence,
        reason=_reason(raw.reason),
    )


QUOTE_LENGTH = 4
"""The shortest sampled value a reason may not contain."""


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def unquoted(
    judgement: Judgement, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
) -> Judgement:
    """``judgement`` without the reasons that contain a value the judge read.

    A reason leaves the session beside its verdict, so it may quote no sampled
    value of :data:`QUOTE_LENGTH` characters or more, ignoring case and runs of
    spaces. The verdict stays; only its reason goes.
    """
    values = {_plain(value) for row in rows for value in row.values() if value}
    values.update(_plain(value) for found in more.values() for value in found)
    values = {value for value in values if len(value) >= QUOTE_LENGTH}

    def quotes(reason: str) -> bool:
        plain = _plain(reason)
        return any(value in plain for value in values)

    return Judgement(
        verdicts=[
            replace(verdict, reason=None)
            if verdict.reason is not None and quotes(verdict.reason)
            else verdict
            for verdict in judgement.verdicts
        ],
        dropped=judgement.dropped,
        unreadable=judgement.unreadable,
        log=judgement.log,
    )


_LIST: TypeAdapter[list[object]] = TypeAdapter(list[object])
_FIELDS: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])


def _as_list(value: object) -> list[object] | None:
    try:
        return _LIST.validate_python(value, strict=True)
    except ValidationError:
        return None


def checked(texts: Sequence[str], raw: object) -> Answer:
    """``raw``, a classifier's answer, kept only where it is offsets, known kinds and scores."""
    items = _as_list(raw)
    if items is None or len(items) != len(texts):
        message = "the classifier's answer doesn't have one list of spans per text"
        raise ClassifyError(message)
    answer = Answer(spans=[])
    for text, found in zip(texts, items, strict=True):
        kept: list[Span] = []
        listed = _as_list(found)
        if listed is None:
            answer.dropped += 1
            listed = []
        for item in listed:
            span = _span(item, len(text))
            if span is None:
                answer.dropped += 1
            else:
                kept.append(span)
        answer.spans.append(kept)
    return answer


_SPAN_KEYS = frozenset({"start", "end", "kind", "score"})
_KINDS = frozenset(k.value for k in Kind)


def _span(item: object, length: int) -> Span | None:
    try:
        fields = _FIELDS.validate_python(item, strict=True)
    except ValidationError:
        return None
    if fields.keys() != _SPAN_KEYS:
        return None
    start, end, kind, score = fields["start"], fields["end"], fields["kind"], fields["score"]
    if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= length):
        return None
    if isinstance(score, bool) or not isinstance(score, int | float) or not 0 <= score <= 1:
        return None
    if not isinstance(kind, str) or kind not in _KINDS:
        return None
    return Span(start=start, end=end, kind=Kind(kind), score=float(score))


def http_request(
    url: str, body: bytes | None = None, *, headers: Mapping[str, str] | None = None
) -> urllib.request.Request:
    """A GET, or a JSON POST when there is a ``body``, to a model server the machine lists."""
    sent = dict(headers or {})
    if body is not None:
        sent["Content-Type"] = "application/json"
    method = "GET" if body is None else "POST"
    return urllib.request.Request(  # noqa: S310 - the machine's operator lists the URL
        url, data=body, headers=sent, method=method
    )


def parsed(body: bytes) -> object:
    """A body of JSON, parsed; ``ValueError`` when it isn't JSON."""
    return json.loads(body)


class _Readable(Protocol):
    def read(self) -> bytes: ...


type Opener = Callable[..., AbstractContextManager[_Readable]]


_RETRIED_STATUS = frozenset({408, 429, 500, 502, 503, 504, 529})
_RETRY_AFTER_STATUS = frozenset({429, 503})


@dataclass(frozen=True, slots=True)
class Retry:
    """How a model client tries a call again when it fails in transit (decision 191).

    A connection error, a timeout, status 408, 429 or 5xx, or a body that isn't JSON
    is worth another try; any other status (a refused key, a bad request) fails the
    same way again, so it fails at once. Waits double from ``wait`` up to ``wait_max``,
    and a ``Retry-After`` the server sends with 429 or 503 is used in place of the
    doubling, within ``wait_max``.
    """

    retries: int = 5
    wait: float = 5.0
    wait_max: float = 120.0
    pause: Callable[[float], None] = time.sleep

    @classmethod
    def of(cls, entry: "ModelEntry") -> "Retry":
        """The retry settings a model entry gives."""
        return cls(retries=entry.retries, wait=entry.retry_wait, wait_max=entry.retry_wait_max)

    def send[T](
        self,
        opener: "Opener",
        request: urllib.request.Request,
        timeout: int,
        what: str,
        read: Callable[[bytes], T],
    ) -> T:
        """The answer as ``read`` parses it; ``what`` names the call in progress, never a value.

        ``read`` raises :class:`ValueError` for a body it can't parse.

        A body that isn't JSON, or one the connection cut short, came from something
        between here and the model, such as a proxy's HTML error page, so it is tried
        again too.
        """
        tried = 0
        while True:
            try:
                with opener(request, timeout=timeout) as response:
                    return read(response.read())
            except (OSError, ValueError, http.client.HTTPException) as error:
                if tried >= self.retries or not _transient(error):
                    raise
                tried += 1
                wait = self._wait(tried, error)
                if isinstance(error, urllib.error.HTTPError):
                    error.close()  # don't hold the server's connection through the wait
                progress.note(
                    f"{what} failed ({type(error).__name__}); try {tried + 1} of"
                    f" {self.retries + 1} in {progress.duration(wait)}"
                )
                self.pause(wait)

    def _wait(self, tried: int, error: Exception) -> float:
        asked = _retry_after(error)
        if asked is not None:
            return min(asked, self.wait_max)
        return min(self.wait * float(2 ** (tried - 1)), self.wait_max)


def _transient(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code in _RETRIED_STATUS
    return True


def _retry_after(error: Exception) -> float | None:
    """The seconds a 429 or 503 asks to wait, when it gives them as a number."""
    if not isinstance(error, urllib.error.HTTPError) or error.code not in _RETRY_AFTER_STATUS:
        return None
    text = (error.headers.get("Retry-After") or "").strip() if error.headers else ""
    return float(text) if text.isdigit() else None


@dataclass(slots=True)
class HttpClassifier:
    """A span-model server's ``POST /classify``, in batches."""

    url: str
    batch: int = 16
    timeout: int = _TIMEOUT
    opener: Opener = field(default_factory=lambda: urllib.request.urlopen)
    retry: Retry = field(default_factory=Retry)

    def served(self) -> str:
        """The model the server says it runs, from ``GET /health``."""
        request = http_request(f"{self.url.rstrip('/')}/health")
        try:
            with self.opener(request, timeout=30) as response:
                raw: object = json.loads(response.read())
            model = _FIELDS.validate_python(raw, strict=True).get("model")
        except (OSError, ValueError, http.client.HTTPException) as error:
            message = f"the span-model server at {self.url} didn't answer: {type(error).__name__}"
            raise ClassifyError(message) from error
        if not isinstance(model, str):
            message = f"the span-model server at {self.url} doesn't say which model it runs"
            raise ClassifyError(message)
        return model

    def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
        """Send ``texts`` in batches and check every answer."""
        answer = Answer(spans=[])
        for start in range(0, len(texts), self.batch):
            part = texts[start : start + self.batch]
            got = checked(part, self._post(part, kinds))
            answer.spans.extend(got.spans)
            answer.dropped += got.dropped
        return answer

    def _post(self, texts: Sequence[str], kinds: Sequence[Kind]) -> object:
        body = json.dumps({"texts": list(texts), "kinds": [k.value for k in kinds]}).encode()
        request = http_request(f"{self.url.rstrip('/')}/classify", body)
        try:
            raw = self.retry.send(self.opener, request, self.timeout, "classifying a batch", parsed)
        except (OSError, ValueError, http.client.HTTPException) as error:
            # Never the request or the answer: either could hold a value.
            message = f"the span-model server at {self.url} failed: {type(error).__name__}"
            raise ClassifyError(message) from error
        try:
            return _FIELDS.validate_python(raw, strict=True).get("spans")
        except ValidationError as error:
            message = "the span-model server's answer isn't a JSON object"
            raise ClassifyError(message) from error


_READY = (
    "python",
    "-c",
    f"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{_PORT}/health', timeout=5)",
)


@contextmanager
def builtin_classifier(
    entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
) -> Generator[Classifier]:
    """The span-model server at ``entry.url``, or one started from ``entry.image`` for the run."""
    if entry.url is not None:
        yield _matching(entry, HttpClassifier(url=entry.url, retry=Retry.of(entry)))
        return
    if runtime is None:
        message = (
            f"model {entry.name!r} has no url, and the spec has no runtime to start its server in;"
            " give the spec a runtime, or the entry the url of a running server"
        )
        raise ClassifyError(message)
    container = Container(
        image=entry.image,
        command=(),
        owner=owner,
        env={},
        port=_PORT,
        ready=_READY,
    )
    try:
        with runtime.serve(container) as server:
            endpoint = server.endpoint
            # The container the survey just started, reached by loopback or the pod network.
            url = f"http://{endpoint.host}:{endpoint.port}"  # NOSONAR - see the comment above
            yield _matching(entry, HttpClassifier(url=url, retry=Retry.of(entry)))
    except ContainerError as error:
        message = f"the span-model server for {entry.name!r} didn't start: {error}"
        raise ClassifyError(message) from error


def _matching(entry: ModelEntry, client: HttpClassifier) -> HttpClassifier:
    """``client``, once its server says it runs the model ``entry`` names."""
    served = client.served()
    if served != entry.model:
        message = (
            f"model {entry.name!r} names {entry.model}, but its server runs {served};"
            " give the entry the image or url of a server built with that model"
        )
        raise ModelMismatchError(message)
    return client
