# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The JSON interface.

Every Datadouble operation is a JSON request answered by a JSON response. The
command-line interface, the CI/CD adapters and the agent skills only build
requests for this module, so behavior cannot differ between them.
"""

import dataclasses
import os
import platform
import sys
import threading
from collections.abc import Callable
from contextlib import ExitStack
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, assert_never

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from datadouble import __version__, jailer, progress
from datadouble.announce import AnnounceError, announce, withdraw
from datadouble.anonymize import AnonymizeError
from datadouble.boundary import BoundaryError, require_inside
from datadouble.catalog import (
    Catalog,
    CatalogError,
    CatalogLock,
    LockChange,
    changes,
    describe_changes,
    read_lock,
    write_lock,
)
from datadouble.channels import Channel
from datadouble.ci import (
    IMAGE,
    Agent,
    CiBridge,
    CiError,
    JobKind,
    PipelineOptions,
    Report,
    Side,
    SpecSource,
    SpecSourceKind,
    jobs_release,
    pipeline,
    spec_path,
)
from datadouble.classify import HookReader
from datadouble.engine import EngineError, RequirementError
from datadouble.images import ImageError
from datadouble.jailer import JailerError
from datadouble.names import Generation, GroupName, SpecName, check_name
from datadouble.notify import Notification, Post, post, recall, recovered, remember, send
from datadouble.outcome import ExitCode, Outcome
from datadouble.planner import (
    Plan,
    PlanError,
    PlanOptions,
    SourceCatalog,
    collisions,
    merge,
    plan,
)
from datadouble.promote import Promoted, PromoteError, promote
from datadouble.prune import (
    DEFAULT_WORK,
    PruneError,
    PruneResult,
    PruneTarget,
    prune,
    prune_work,
)
from datadouble.registry import Registry, RegistryError, installed
from datadouble.replicate import (
    Copy,
    Options,
    ReplicateError,
    ReplicateResult,
    claim,
    copies_of,
    release,
    replicate,
)
from datadouble.run import Run, RunError, RunOptions, RunResult, Stage, catalogs
from datadouble.runtime import ContainerError
from datadouble.secrets import SecretError
from datadouble.settings import SettingsError
from datadouble.signing import SigningError
from datadouble.spec import (
    ImageFormat,
    Spec,
    SpecError,
    SpecLayer,
    Strategy,
    StrictOverrides,
    load_spec,
    read_spec,
    spec_schema,
)
from datadouble.staging import Fetched, StagingError, activate, fetch
from datadouble.storage import StoreError
from datadouble.strict import StrictReport
from datadouble.survey import first as surveying
from datadouble.survey import judging as judging_pass
from datadouble.survey import oidc as signing_in
from datadouble.survey import profiling
from datadouble.survey import pull as pulling
from datadouble.survey import session as refining
from datadouble.survey import source as sourcing
from datadouble.survey.assistant import Planner
from datadouble.survey.first import SurveyRunError
from datadouble.survey.profiling import DEFAULT_WINDOWS, ProfilingError
from datadouble.survey.serve import DEFAULT_LISTEN, Listening, Reach, parse_listen, serve
from datadouble.survey.session import operator, owner_id
from datadouble.survey.state import SurveyError
from datadouble.survey.tls import TlsOptions


class Command(StrEnum):
    """Every command the JSON interface accepts."""

    VERSION = "version"
    SCHEMA = "schema"
    SPEC = "spec"
    LOCK = "lock"
    IMPORT_JAILER = "import-jailer"
    PLAN = "plan"
    SURVEY = "survey"
    RUN = "run"
    PROMOTE = "promote"
    FETCH = "fetch"
    ACTIVATE = "activate"
    REPLICATE = "replicate"
    CLAIM = "claim"
    RELEASE = "release"
    ANNOUNCE = "announce"
    COPIES = "copies"
    PRUNE = "prune"
    CI_INIT = "ci.init"
    REFINE_SERVE = "refine.serve"
    REFINE_OPEN = "refine.open"
    REFINE_PULL = "refine.pull"
    REFINE_MCP = "refine.mcp"


class ErrorCode(StrEnum):
    """Machine-readable reasons a request failed."""

    INVALID_REQUEST = "invalid_request"
    FILE_FAILED = "file_failed"
    INVALID_SPEC = "invalid_spec"
    INVALID_SETTINGS = "invalid_settings"
    CATALOG_LOCK = "catalog_lock"
    PLAN_FAILED = "plan_failed"
    ADAPTER_MISSING = "adapter_missing"
    UNRESOLVED_REFERENCE = "unresolved_reference"
    ENGINE_FAILED = "engine_failed"
    INVALID_SUBSET = "invalid_subset"
    CONTAINER_FAILED = "container_failed"
    ANONYMIZATION_FAILED = "anonymization_failed"
    STORE_FAILED = "store_failed"
    RUN_FAILED = "run_failed"
    PROMOTE_REFUSED = "promote_refused"
    SIGNATURE_FAILED = "signature_failed"
    STAGING_FAILED = "staging_failed"
    REPLICATE_FAILED = "replicate_failed"
    ANNOUNCE_FAILED = "announce_failed"
    PRUNE_FAILED = "prune_failed"
    OUTSIDE_BOUNDARY = "outside_boundary"
    CI_FAILED = "ci_failed"
    REQUIREMENT_UNMET = "requirement_unmet"
    SURVEY_FAILED = "survey_failed"
    SESSION_FAILED = "session_failed"


class _Message(BaseModel):
    """Base for every request and response: strict, immutable, no extra fields."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


# Requests


class _Request(_Message):
    ci: CiBridge | None = None
    """The CI system running the request: its outputs, summary, outcome and log masking."""


class VersionRequest(_Request):
    """Ask for the installed Datadouble version."""

    command: Literal[Command.VERSION]


class SchemaRequest(_Request):
    """Ask for the JSON Schema that specs are validated against."""

    command: Literal[Command.SCHEMA]


_OLD_LOCK = "catalog.lock"
"""The lock's name beside every spec before locks were named after their specs."""


def default_lock(spec: Path) -> Path:
    """The spec's own lock: its path with the suffix ``.lock``, such as ``shop.lock``.

    Fails when that is missing and a ``catalog.lock`` sits beside the spec,
    rather than reading a lock that may belong to another spec.
    """
    lock = spec.with_suffix(".lock")
    old = spec.parent / _OLD_LOCK
    if not lock.exists() and old.exists():
        message = (
            f"{spec} has no lock {lock.name}, but {old} exists. Each spec's lock is named after"
            f" the spec: if {old.name} is this spec's lock, rename it to {lock.name}"
        )
        raise CatalogError(message)
    return lock


class SpecRequest(_Request):
    """Read a spec, merged with the specs it extends, and show the result and its files."""

    command: Literal[Command.SPEC]
    spec: Path


class _SpecRequest(_Request):
    spec: Path
    lock: Path | None = None
    """The catalog lock; the spec's path with the suffix ``.lock`` when omitted, such as
    ``shop.lock`` for ``shop.yml``."""

    def lock_path(self) -> Path:
        return self.lock or default_lock(self.spec)


class LockRequest(_SpecRequest):
    """Introspect the source and write its catalog lock, listing what changed."""

    command: Literal[Command.LOCK]
    output: Path | None = None
    """A directory to write the new lock (named after the spec, such as ``shop.lock``) and its
    changes (``changes.txt``) into, leaving the current lock as it is, for someone to
    review before committing; the CI ``lock`` job uses it. The current lock is
    replaced when omitted."""


class ImportJailerRequest(_SpecRequest):
    """Translate a Jailer subset into native spec settings, and lock the catalog."""

    command: Literal[Command.IMPORT_JAILER]
    model: Path
    """The extraction model (``.jm``)."""
    datamodel: Path
    """The data model folder."""
    output: Path
    """Where the native ``subset`` and ``exclude`` settings are written, as YAML."""


class _Overrides(_SpecRequest):
    strict: StrictOverrides | None = None
    """Strict-mode levels over the spec's, for the kinds named, such as ``{"data": "tables"}``."""
    strategy: Strategy | None = None
    formats: tuple[ImageFormat, ...] | None = Field(default=None, min_length=1)

    def plan_options(self, layers: tuple[SpecLayer, ...]) -> PlanOptions:
        return PlanOptions(
            strict=self.strict, strategy=self.strategy, formats=self.formats, layers=layers
        )


class PlanRequest(_Overrides):
    """Plan a build against the live catalog without extracting anything."""

    command: Literal[Command.PLAN]


class SurveyRequest(_Request):
    """Profile a pipeline's source, start its survey with what was found, and render its specs."""

    command: Literal[Command.SURVEY]
    spec: Path
    """One of the pipeline's specs, whose sources are profiled and whose judge model runs. A
    new size that extends no other starts from its text."""
    state: Path
    """The new survey's state directory, which must hold no survey yet."""
    pipeline: Annotated[str, AfterValidator(lambda name: check_name("pipeline", name))]
    """The pipeline the survey describes; its specs are named ``<pipeline>-<size>``."""
    specs: Path | None = None
    """The directory of the pipeline's spec files (default: the spec's own directory). Drift
    proposes what they hold, and the rendered specs are written there."""
    owner: str | None = None
    """The person running the survey (default: the operating-system user)."""
    sample_rows: int = Field(default=1000, ge=1, le=100_000)
    """Rows sampled per table, and values checked per inferred reference."""
    timeout: int = Field(default=30, ge=1, le=3600)
    """Seconds each profiling query may run before the survey moves on without it."""
    windows: tuple[Annotated[int, Field(ge=1)], ...] = Field(default=DEFAULT_WINDOWS, min_length=1)
    """The time windows, in days, to count rows and render sizes for."""
    progress: bool = False
    """Write progress lines to standard error: each table sampled, each table the model
    labelled or judged with how long it took, and a reconnection to a source that dropped one."""


class RunRequest(_Overrides):
    """Run build stages, or resume a generation."""

    command: Literal[Command.RUN]
    stages: tuple[Stage, ...] = Field(min_length=1)
    work: Path = Path(".datadouble")
    resume: Generation | None = None
    retry_key: str | None = Field(default=None, min_length=1)
    """The CI system's ID for this run: a retry resumes the generation it started."""
    progress: bool = False
    """Write progress lines to standard error while the run works: each stage starting
    and finishing, each table, and a heartbeat after a minute without news. The
    response is unchanged either way. Off by default here, since a caller that
    pipes standard error without reading it would stall the run; ``datadouble run``
    turns it on unless given ``--quiet``."""

    @model_validator(mode="after")
    def _one_way_to_resume(self) -> "RunRequest":
        if self.resume is not None and self.retry_key is not None:
            message = "give resume or retry_key, not both"
            raise ValueError(message)
        return self


class _Groups(_Request):
    spec: Path
    groups: tuple[GroupName, ...] = ()
    """Image groups to work on; every group in the spec when empty."""


class PromoteRequest(_Groups):
    """Copy verified, signed images to the export stores (production)."""

    command: Literal[Command.PROMOTE]
    generation: Generation | None = None
    """The generation to promote, by ID or directory name; the newest in the build's store
    when omitted."""


class FetchRequest(_Groups):
    """Bring the export channel's images into staging, if they are new."""

    command: Literal[Command.FETCH]


class ActivateRequest(_Groups):
    """Point the staging channel at a staged generation (rollback)."""

    command: Literal[Command.ACTIVATE]
    generation: Generation
    """The staged generation, by ID or directory name."""


class ReplicateRequest(_Groups):
    """Fill the pool, or make on-demand copies for an owner; then announce them.

    Copies it retires (stale pool copies, returned or incomplete ones) are withdrawn.
    """

    command: Literal[Command.REPLICATE]
    owner: str | None = None
    all_at_once: bool = False
    announce: bool = True


class ClaimRequest(_Groups):
    """Take an unclaimed pool copy for an owner; then announce it.

    Returned or incomplete copies it tidies away are withdrawn.
    """

    command: Literal[Command.CLAIM]
    owner: str = Field(min_length=1)
    announce: bool = True


class ReleaseRequest(_Groups):
    """Destroy copies by ID, owner or expiry, and withdraw their announcements."""

    command: Literal[Command.RELEASE]
    copy_ids: tuple[str, ...] = ()
    owner: str | None = None
    expired: bool = False


class AnnounceRequest(_Groups):
    """Announce existing copies again: an owner's, or every unclaimed pool copy."""

    command: Literal[Command.ANNOUNCE]
    owner: str | None = None


class CopiesRequest(_Groups):
    """List copies, without their credentials."""

    command: Literal[Command.COPIES]


class PruneRequest(_Request):
    """Apply retention to the build's stores, the export stores, staging, or the work directory."""

    command: Literal[Command.PRUNE]
    spec: Path
    target: PruneTarget
    work: Path | None = None
    """The build's work directory, whose old generations ``work`` removes
    (default: ``.datadouble``); only for that target."""
    dry_run: bool = False

    @model_validator(mode="after")
    def _work_only_for_work(self) -> "PruneRequest":
        if self.work is not None and self.target is not PruneTarget.WORK:
            message = "work names the work directory, which only target work prunes"
            raise ValueError(message)
        return self


class CiInitRequest(_Request):
    """Write one side's CI/CD configuration for a spec's jobs."""

    command: Literal[Command.CI_INIT]
    system: str
    jobs: tuple[JobKind, ...] = Field(min_length=1)
    spec: Path
    runner: str | None = None
    """The runner jobs run on; required for every job on the production side."""
    work: Path | None = None
    """The build's work directory in production scratch space; required for build, and for
    every production job when ``notify`` sends recoveries to a webhook (decision 142)."""
    side: Side | None = None
    """Which side ``prune`` alone runs on."""
    output: Path = Path()
    """The repository root the configuration is written into."""
    image: str | None = None
    """The Datadouble image jobs run; the release's published image by default."""
    release: str | None = None
    """The Datadouble release, such as ``1.2.3``, whose action, job template, shared library
    or chart the jobs use; this version by default, and required when this version is a
    development version, which no release has (decision 165). The generated files name it as
    the Datadouble version, and GitLab's include pins the installed job template's hash, so
    the release's published pieces must match this checkout's."""
    environment: tuple[str, ...] = ()
    """More environment variables every job passes on, for credentials adapters read
    from the environment, such as ``AWS_ACCESS_KEY_ID``."""
    docker: str | None = None
    """The Docker command steps run the image with, a name or a path; otherwise the
    runner's ``DATADOUBLE_DOCKER``, or ``docker``."""
    docker_socket: Path | None = None
    """The Docker daemon's socket on the runner, an absolute path; otherwise the
    runner's ``DATADOUBLE_DOCKER_SOCKET``, or ``/var/run/docker.sock``."""
    agent: Agent | None = None
    """Where jobs run Datadouble: ``docker`` (a runner with Docker) or ``kubernetes`` (a pod
    beside the ``kubernetes`` runtime's); the system's default when unset."""
    cloud: str | None = None
    """The Kubernetes cloud a system's Kubernetes agents start in; its default when unset."""
    service_account: str | None = None
    """An existing service account, a Kubernetes object name, that Kubernetes agents' pods
    run as, such as one an administrator manages for the side. ``ci init`` then names it in
    the pods and in its setup steps, and the Argo CD chart creates no account or RBAC of
    its own. When unset, the pods run as ``datadouble-<spec>-<side>``, which the setup
    steps (Jenkins) or the chart (Argo CD) create. Docker agents refuse it."""
    spec_source: SpecSource = SpecSourceKind.CHECKOUT
    """Where jobs find the spec's directory (the spec, the specs it extends, its lock):
    ``checkout``, the CI system's checkout of this repository; ``{"mounted": {"path": ...,
    "config_map": ...}}``, a directory already in the job; or ``{"git": {"url": ...,
    "ref": ..., "path": ..., "credential": ...}}``, a repository the job clones. ``spec``
    is still read here, to check it; jobs pass ``<their directory>/<its file name>``."""
    manual: bool = False
    """Leave out every schedule and follow-on trigger, such as ``promote`` after ``build``,
    so only a person starts the jobs, or a request for on-demand copies: for trying a
    branch's jobs beside the real ones. Each generated file says so."""
    library_remote: str | None = None
    """The Git URL of a mirror of this repository, holding the release's tag, which the
    jobs load Datadouble's own CI code from at run time: the Jenkins shared library, or
    the Argo CD chart. The public repository when unset; other systems refuse it."""
    host_paths: dict[str, str] = Field(default_factory=dict[str, str])
    """Directories a Docker agent binds from elsewhere on the runner: each key is a
    directory as the spec names it, and its value the same directory on the runner. Every
    path a job mounts under a key comes from the same place under its value, and the job
    still sees it at the spec's path. Absolute directories other than ``/``, none inside
    another key; only for ``docker`` agents, and never for a path a job hands to engine
    containers on the ``docker`` runtime."""


class _RefineSession(_Request):
    """What every request that serves a refine session takes."""

    state: Path
    """The session's state directory: the survey's ``events.jsonl`` and the session's lock."""
    pipeline: str | None = None
    """The pipeline, to start a survey in an empty state directory; it must match a survey's."""
    table_parts: int | None = Field(default=None, ge=1, le=8)
    """How many parts the pipeline's specs name a table with, to start a survey: 1 for bare
    names within the one database or schema a source connects to, 2 for ``database.table``,
    and so on."""
    spec: Path | None = None
    """One of the pipeline's specs, whose sources and judge model answer inquiries. Without
    it, the session takes no inquiries. Without ``specs``, drift reads the spec files beside
    it. A new survey with spec files reads the catalog of its sources, adopts what the specs
    say, and runs a judge pass over the columns they give no rule."""
    specs: Path | None = None
    """The directory of the pipeline's spec files, ``<pipeline>-<size>.yml``. Each time a
    session opens, it proposes every owned setting they hold that the survey doesn't, as
    the unknown actor (drift); a new survey with ``spec`` accepts them as its owner's."""
    listen: str = DEFAULT_LISTEN
    """The address and port to listen on, such as ``0.0.0.0:8750``; port 0 picks a free one.
    Every caller needs a token, on any address."""
    tls_cert: Path | None = None
    """A PEM certificate to serve TLS with, and ``tls_key`` its key. Without one, a session
    listening beyond loopback serves a self-signed certificate it makes in the state
    directory, and prints its fingerprint."""
    tls_key: Path | None = None
    """The PEM private key of ``tls_cert``."""
    no_tls: bool = False
    """Serve plain HTTP beyond loopback, with a warning: only behind a tunnel or proxy that
    encrypts the connection."""
    new_owner_token: bool = False
    """Replace the owner's token, revoking the old one, and print the new owner URL."""
    allow_hosts: tuple[str, ...] = ()
    """More host names clients may reach the session by, such as a proxy's or a tunnel's.
    A request whose ``Host`` names none of the session's names is refused."""
    restart_help: Path | None = None
    """A Markdown file with the deployment's own steps to restart the session. The web view
    shows them wherever a source's connection variable must be set, which the session reads
    only when it starts."""
    owner: str | None = None
    """The person starting the session (default: the operating-system user)."""
    allow_real_preview: bool = False
    """Let the session's owner preview a table's real rows in the web view. Each real
    preview is recorded in the survey, and the browser must count as inside the privacy
    boundary. Without it, previews show only stand-ins for real values."""
    allow_agent_rows: bool = False
    """Let an owner of the survey allow a named agent to read real rows of some tables,
    until a time. The rows leave the session for whichever model the agent uses, so that
    model must count as inside the privacy boundary. Each read is recorded in the survey."""
    oidc: Path | None = None
    """A sign-in file, which lets people sign a browser in through the organization's
    OpenID Connect provider: its issuer, the session's client id, the environment variable
    holding the client secret, and the people who may sign in, with their actors and roles."""
    workers: int = Field(default=2, ge=1, le=64)
    """Inquiries that run at once."""
    queue: int = Field(default=100, ge=0, le=10000)
    """Inquiries that may wait for a worker; asking past that gets 429."""
    timeout: int = Field(default=30, ge=1, le=3600)
    """Seconds each profiling query of an inquiry may run."""


class RefineServeRequest(_RefineSession):
    """Hold a pipeline's survey in a state directory, and serve its refine API until it closes."""

    command: Literal[Command.REFINE_SERVE]


class RefineOpenRequest(_RefineSession):
    """Start a state directory from a committed survey, then serve it as ``refine.serve`` does."""

    command: Literal[Command.REFINE_OPEN]
    survey: Path
    """The committed survey's directory, such as ``crm.survey``, which holds its
    ``events.jsonl``. Its log seeds the state directory; a state directory whose log
    continues it carries on instead, and one whose log disagrees is refused."""


class RefinePullRequest(_Request):
    """Fetch a refine session's survey, and write it and the specs it renders into a directory."""

    command: Literal[Command.REFINE_PULL]
    url: str | None = None
    """The session's URL (default: the ``DATADOUBLE_REFINE_URL`` environment variable)."""
    token: str | None = None
    """The token to call the session with (default: the ``DATADOUBLE_REFINE_TOKEN``
    environment variable)."""
    fingerprint: str | None = None
    """The SHA-256 fingerprint of the session's TLS certificate, as the session printed it, to
    trust that certificate and only it, such as a self-signed one (default: the
    ``DATADOUBLE_REFINE_FINGERPRINT`` environment variable). Without one, an HTTPS session's
    certificate must chain to an authority this machine trusts."""
    pipeline: str | None = None
    """The pipeline whose survey the session must hold. Without it, a directory that holds
    other pipelines' surveys and none of the session's is refused."""
    to: Path = Path()
    """The directory to write ``<pipeline>.survey/`` and the rendered specs into, usually
    the checkout that holds the pipeline's specs."""
    close: str | None = Field(default=None, min_length=1)
    """Close the session with this reasoning, and pull the log as it closed."""


class RefineMcpRequest(_Request):
    """Serve an MCP server over standard input and output that calls a refine session's API."""

    command: Literal[Command.REFINE_MCP]
    url: str | None = None
    """The session's URL, with no token in it (default: the ``DATADOUBLE_REFINE_URL``
    environment variable)."""
    token: str | None = None
    """The token every tool calls the session with, usually an agent's (default: the
    ``DATADOUBLE_REFINE_TOKEN`` environment variable). The server acts with its role only,
    and no tool's output quotes it."""
    fingerprint: str | None = None
    """The SHA-256 fingerprint of the session's TLS certificate, as ``refine pull`` takes it
    (default: the ``DATADOUBLE_REFINE_FINGERPRINT`` environment variable)."""
    allow_rows: bool = False
    """Say that the person starting the server approves of its client's model seeing real rows,
    where an owner of the survey lets the agent read them. Without it, the server asks them
    through the client, and reads none when the client can't ask."""


type Request = (
    VersionRequest
    | SchemaRequest
    | SpecRequest
    | LockRequest
    | ImportJailerRequest
    | PlanRequest
    | SurveyRequest
    | RunRequest
    | PromoteRequest
    | FetchRequest
    | ActivateRequest
    | ReplicateRequest
    | ClaimRequest
    | ReleaseRequest
    | AnnounceRequest
    | CopiesRequest
    | PruneRequest
    | CiInitRequest
    | RefineServeRequest
    | RefineOpenRequest
    | RefinePullRequest
    | RefineMcpRequest
)

_REQUEST: TypeAdapter[Request] = TypeAdapter(
    Annotated[
        VersionRequest
        | SchemaRequest
        | SpecRequest
        | LockRequest
        | ImportJailerRequest
        | PlanRequest
        | SurveyRequest
        | RunRequest
        | PromoteRequest
        | FetchRequest
        | ActivateRequest
        | ReplicateRequest
        | ClaimRequest
        | ReleaseRequest
        | AnnounceRequest
        | CopiesRequest
        | PruneRequest
        | CiInitRequest
        | RefineServeRequest
        | RefineOpenRequest
        | RefinePullRequest
        | RefineMcpRequest,
        Field(discriminator="command"),
    ]
)


# Responses


class VersionResponse(_Message):
    """The installed Datadouble version and the Python running it."""

    command: Literal[Command.VERSION] = Command.VERSION
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    version: str
    python: str


class SchemaResponse(_Message):
    """The spec JSON Schema."""

    command: Literal[Command.SCHEMA] = Command.SCHEMA
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    schema_: dict[str, JsonValue] = Field(alias="schema")

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", serialize_by_alias=True)


class SpecResponse(_Message):
    """A spec merged with the specs it extends, and the files it was read from."""

    command: Literal[Command.SPEC] = Command.SPEC
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    spec: dict[str, JsonValue]
    """The merged spec as written, before defaults, without ``extends``."""
    layers: tuple[SpecLayer, ...]
    """Every file the spec was read from, in the order they merged: the spec's own file last."""


class LockResponse(_Message):
    """The catalog lock that was written."""

    command: Literal[Command.LOCK] = Command.LOCK
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    lock: str
    fingerprint: str
    tables: int
    changes: tuple[LockChange, ...] | None
    """What changed from the earlier lock; None when there was no lock to compare with."""
    changes_file: str | None = None
    """Where the changes were written for people, with ``output``."""
    unreadable: str | None = None
    """Why the earlier lock could not be read, when one exists; ``changes`` is None then."""


class ImportJailerResponse(_Message):
    """Where the translated settings and the lock were written, and what was ignored."""

    command: Literal[Command.IMPORT_JAILER] = Command.IMPORT_JAILER
    outcome: Outcome
    output: str
    lock: str
    report: tuple[str, ...]


class PlanResponse(_Message):
    """A plan, with any warnings."""

    command: Literal[Command.PLAN] = Command.PLAN
    outcome: Literal[Outcome.SUCCESS, Outcome.WARNING]
    plan: Plan


class SurveyResponse(_Message):
    """What a survey wrote; ``warning`` when a profiling query was skipped."""

    command: Literal[Command.SURVEY] = Command.SURVEY
    outcome: Literal[Outcome.SUCCESS, Outcome.WARNING]
    state: str
    pipeline: str
    seq: int
    """The survey's last event."""
    facts: int
    decisions: int
    """Decisions the survey accepted, each unreviewed until a person accepts it."""
    questions: int
    files: tuple[str, ...]
    """The spec files rendered."""
    skipped: tuple[str, ...]
    """Profiling queries that failed or ran past the time limit, each with its reason."""


class RunResponse(_Message):
    """What a run did; ``failure`` when an image failed verification."""

    command: Literal[Command.RUN] = Command.RUN
    outcome: Outcome
    result: RunResult


class PromoteResponse(_Message):
    """The images promoted."""

    command: Literal[Command.PROMOTE] = Command.PROMOTE
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    promoted: tuple[Promoted, ...]


class FetchResponse(_Message):
    """What fetch did per image line."""

    command: Literal[Command.FETCH] = Command.FETCH
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    fetched: tuple[Fetched, ...]


class ActivateResponse(_Message):
    """The staging channels as they now point."""

    command: Literal[Command.ACTIVATE] = Command.ACTIVATE
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    channels: tuple[Channel, ...]


class CopiesResponse(_Message):
    """Copies made, claimed, released or listed, and where they were announced."""

    command: Literal[
        Command.REPLICATE, Command.CLAIM, Command.RELEASE, Command.ANNOUNCE, Command.COPIES
    ]
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    result: ReplicateResult
    announced: tuple[str, ...] = ()
    withdrawn: tuple[str, ...] = ()


class PruneResponse(_Message):
    """What prune removed, or would remove."""

    command: Literal[Command.PRUNE] = Command.PRUNE
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    result: PruneResult
    bytes: int


class CiInitResponse(_Message):
    """The configuration files written, and the secrets the jobs read by name."""

    command: Literal[Command.CI_INIT] = Command.CI_INIT
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    system: str
    side: Side
    files: tuple[str, ...]
    environment: tuple[str, ...]
    """Environment variables the jobs read secrets from: define each where the jobs run."""
    instructions: tuple[str, ...] = ()
    """What to set up in the CI system that its configuration cannot hold."""


class ErrorDetail(_Message):
    """One problem found in a request."""

    location: str
    """Where the problem is. For a request that does not validate, the field's path in the
    JSON request, such as ``spec_source.mounted.path``."""
    problem: str


class ErrorResponse(_Message):
    """A request that could not be carried out."""

    outcome: Literal[Outcome.FAILURE] = Outcome.FAILURE
    error: ErrorCode
    message: str
    details: tuple[ErrorDetail, ...] = ()
    strict: StrictReport | None = None
    """For strict-mode failures: each new object and how to resolve it."""


class RefineServeResponse(_Message):
    """How a refine session ended: closed by a person, or stopped with the session still open."""

    command: Literal[Command.REFINE_SERVE, Command.REFINE_OPEN] = Command.REFINE_SERVE
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    state: str
    pipeline: str
    seq: int
    """The survey's last event."""
    closed: bool
    """Whether a person closed the session; a stopped session carries on when served again."""


class RefinePullResponse(_Message):
    """What a pull wrote."""

    command: Literal[Command.REFINE_PULL] = Command.REFINE_PULL
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    survey: str
    """The survey's directory, ``<pipeline>.survey``, holding ``events.jsonl`` and
    ``state.json``."""
    pipeline: str
    seq: int
    """The last event pulled."""
    specs: tuple[str, ...]
    """The spec files written."""
    closed: bool
    """Whether the pull closed the session."""


class RefineMcpResponse(_Message):
    """An MCP server that stopped because its client went away."""

    command: Literal[Command.REFINE_MCP] = Command.REFINE_MCP
    outcome: Literal[Outcome.SUCCESS] = Outcome.SUCCESS
    url: str
    """The session the server called."""


type Response = (
    VersionResponse
    | SchemaResponse
    | SpecResponse
    | LockResponse
    | ImportJailerResponse
    | PlanResponse
    | SurveyResponse
    | RunResponse
    | PromoteResponse
    | FetchResponse
    | ActivateResponse
    | CopiesResponse
    | PruneResponse
    | CiInitResponse
    | RefineServeResponse
    | RefinePullResponse
    | RefineMcpResponse
    | ErrorResponse
)


# Handling

_ERRORS: tuple[tuple[type[Exception], ErrorCode], ...] = (
    (SettingsError, ErrorCode.INVALID_SETTINGS),
    (signing_in.OidcFileError, ErrorCode.INVALID_SETTINGS),
    (CatalogError, ErrorCode.CATALOG_LOCK),
    (RegistryError, ErrorCode.ADAPTER_MISSING),
    (SecretError, ErrorCode.UNRESOLVED_REFERENCE),
    (EngineError, ErrorCode.ENGINE_FAILED),
    (JailerError, ErrorCode.INVALID_SUBSET),
    (ImageError, ErrorCode.ENGINE_FAILED),
    (ContainerError, ErrorCode.CONTAINER_FAILED),
    (AnonymizeError, ErrorCode.ANONYMIZATION_FAILED),
    (StoreError, ErrorCode.STORE_FAILED),
    (RunError, ErrorCode.RUN_FAILED),
    (SigningError, ErrorCode.SIGNATURE_FAILED),
    (StagingError, ErrorCode.STAGING_FAILED),
    (ReplicateError, ErrorCode.REPLICATE_FAILED),
    (AnnounceError, ErrorCode.ANNOUNCE_FAILED),
    (PruneError, ErrorCode.PRUNE_FAILED),
    (BoundaryError, ErrorCode.OUTSIDE_BOUNDARY),
    (CiError, ErrorCode.CI_FAILED),
    (ProfilingError, ErrorCode.SURVEY_FAILED),
    (SurveyRunError, ErrorCode.SURVEY_FAILED),
    (SurveyError, ErrorCode.SESSION_FAILED),
)
_HANDLED: tuple[type[Exception], ...] = (
    SpecError,
    RequirementError,
    PlanError,
    PromoteError,
    *(kind for kind, _ in _ERRORS),
)


def _error(error: Exception) -> ErrorResponse:
    match error:
        case SpecError():
            return ErrorResponse(
                error=ErrorCode.INVALID_SPEC,
                message=str(error),
                details=tuple(ErrorDetail(location=loc, problem=msg) for loc, msg in error.details),
            )
        case PlanError():
            return ErrorResponse(
                error=ErrorCode.PLAN_FAILED,
                message=str(error),
                details=tuple(ErrorDetail(location="plan", problem=p) for p in error.problems),
                strict=error.strict,
            )
        case RequirementError():
            return ErrorResponse(
                error=ErrorCode.REQUIREMENT_UNMET,
                message=str(error),
                details=tuple(
                    ErrorDetail(location=f"sources.{source}.image", problem=p)
                    for source, p in error.problems
                ),
            )
        case PromoteError():
            return ErrorResponse(
                error=ErrorCode.PROMOTE_REFUSED,
                message=str(error),
                details=tuple(ErrorDetail(location="promote", problem=p) for p in error.problems),
            )
        case _:
            code = next(code for kind, code in _ERRORS if isinstance(error, kind))
            # A note says what else went wrong, such as announcements left behind.
            notes = getattr(error, "__notes__", ())
            return ErrorResponse(error=code, message="; ".join((str(error), *notes)))


def _catalogs(spec: Spec, registry: Registry) -> tuple[SourceCatalog, ...]:
    """Every source's live catalog and version, read inside the privacy boundary."""
    engine = registry.engine(spec.engine)
    require_inside("reading the source", registry)
    with ExitStack() as stack:
        sessions = {
            name: stack.enter_context(engine.connect(source.connection))
            for name, source in spec.sources.items()
        }
        return catalogs(sessions)


def _merged(spec: Spec, registry: Registry) -> Catalog:
    """Every source's catalog as one; fails naming databases two sources read."""
    sources = _catalogs(spec, registry)
    problems = collisions(sources)
    if problems:
        raise PlanError(tuple(problems))
    return merge(sources)


def _lock(request: _SpecRequest) -> CatalogLock | None:
    path = request.lock_path()
    return read_lock(path) if path.exists() else None


def _write_lock(request: LockRequest, registry: Registry) -> LockResponse:
    current = request.lock_path()
    if request.output is not None and request.output.resolve() == current.resolve().parent:
        message = (
            f"output {request.output} holds the current lock {current}; name another"
            " directory, so the current lock stays as it is"
        )
        raise CatalogError(message)
    spec = load_spec(request.spec)
    lock = CatalogLock.of(_merged(spec, registry))
    earlier, unreadable = _earlier_lock(current)
    found = None if earlier is None else changes(earlier.catalog, lock.catalog)
    path = current
    changes_file: Path | None = None
    if request.output is not None:
        request.output.mkdir(parents=True, exist_ok=True)
        path = request.output / current.name
        changes_file = request.output / "changes.txt"
        text = "".join(f"{line}\n" for line in describe_changes(found, unreadable))
        changes_file.write_text(text, encoding="utf-8")
    write_lock(lock, path)
    return LockResponse(
        lock=str(path),
        fingerprint=lock.fingerprint,
        tables=len(lock.catalog.tables),
        changes=found,
        changes_file=None if changes_file is None else str(changes_file),
        unreadable=unreadable,
    )


def _earlier_lock(path: Path) -> tuple[CatalogLock | None, str | None]:
    """The lock a new one replaces, or why it cannot be read.

    A lock that cannot be read is replaced without a comparison, since writing
    a new one is how to fix it.
    """
    if not path.is_file():
        return None, None
    try:
        return read_lock(path), None
    except CatalogError as error:
        return None, str(error)


def _import_jailer(request: ImportJailerRequest, registry: Registry) -> ImportJailerResponse:
    spec = load_spec(request.spec)
    catalog = _merged(spec, registry)
    translated = jailer.load(
        request.model, request.datamodel, catalog, case_sensitive=spec.case_sensitive
    )
    settings = {
        "exclude": {"tables": list(translated.exclude)},
        "subset": translated.subset.model_dump(mode="json", exclude_defaults=True),
    }
    request.output.write_text(yaml.safe_dump(settings, sort_keys=False), "utf-8")
    lock = CatalogLock.of(catalog)
    write_lock(lock, request.lock_path())
    return ImportJailerResponse(
        outcome=Outcome.WARNING if translated.report else Outcome.SUCCESS,
        output=str(request.output),
        lock=str(request.lock_path()),
        report=translated.report,
    )


def _plan(request: PlanRequest, registry: Registry) -> PlanResponse:
    loaded = read_spec(request.spec)
    spec = loaded.spec
    lock = _lock(request)
    engine = registry.engine(spec.engine)
    sources = _catalogs(spec, registry)
    planned = plan(spec, sources, lock, engine.capabilities(), request.plan_options(loaded.layers))
    if planned.warnings:
        return PlanResponse(outcome=Outcome.WARNING, plan=planned)
    return PlanResponse(outcome=Outcome.SUCCESS, plan=planned)


def _survey(request: SurveyRequest, registry: Registry) -> SurveyResponse:
    reporter = progress.Reporter(sys.stderr) if request.progress else None
    options = surveying.Options(
        state=request.state,
        pipeline=SpecName(request.pipeline),
        specs=request.specs if request.specs is not None else request.spec.parent,
        owner=owner_id(request.owner or operator()),
        profiling=profiling.Options(
            work=request.state,
            sample_rows=request.sample_rows,
            timeout=request.timeout,
            windows=tuple(sorted(set(request.windows))),
        ),
    )
    with progress.reporting(reporter):
        found = surveying.survey(request.spec, registry, options)
    return SurveyResponse(
        outcome=Outcome.WARNING if found.skipped else Outcome.SUCCESS,
        state=str(request.state),
        pipeline=found.pipeline,
        seq=found.seq,
        facts=found.facts,
        decisions=found.decisions,
        questions=found.questions,
        files=tuple(str(path) for path in found.files),
        skipped=found.skipped,
    )


def _run(request: RunRequest, registry: Registry) -> RunResponse:
    loaded = read_spec(request.spec)
    options = RunOptions(
        stages=request.stages,
        work=request.work,
        resume=request.resume,
        retry_key=request.retry_key,
        plan=request.plan_options(loaded.layers),
    )
    reporter = progress.Reporter(sys.stderr) if request.progress else None
    with progress.reporting(reporter):
        result = Run(loaded.spec, _lock(request), registry, options).execute()
    if result.failed():
        outcome = Outcome.FAILURE
    elif result.warnings:
        outcome = Outcome.WARNING
    else:
        outcome = Outcome.SUCCESS
    return RunResponse(outcome=outcome, result=result)


def _copies(request: _Groups, registry: Registry) -> CopiesResponse:
    spec = load_spec(request.spec)
    match request:
        case ReplicateRequest():
            options = Options(
                groups=request.groups, owner=request.owner, all_at_once=request.all_at_once
            )
            result = _retiring(spec, registry, replicate, options)
            fresh = _with_secrets(spec, request.groups, result.created)
            withdrawn, announced = _settle(
                spec, registry, result.removed, fresh if request.announce else ()
            )
            return CopiesResponse(
                command=request.command, result=result, announced=announced, withdrawn=withdrawn
            )
        case ClaimRequest():
            options = Options(groups=request.groups, owner=request.owner)
            result = _retiring(spec, registry, claim, options)
            taken = _with_secrets(spec, request.groups, result.created)
            withdrawn, announced = _settle(
                spec, registry, result.removed, taken if request.announce else ()
            )
            public = result.model_copy(update={"created": tuple(c.public() for c in taken)})
            return CopiesResponse(
                command=request.command, result=public, announced=announced, withdrawn=withdrawn
            )
        case ReleaseRequest():
            options = Options(
                groups=request.groups,
                owner=request.owner,
                copy_ids=request.copy_ids,
                expired=request.expired,
            )
            result = _retiring(spec, registry, release, options)
            withdrawn, _ = _settle(spec, registry, result.removed, ())
            return CopiesResponse(command=request.command, result=result, withdrawn=withdrawn)
        case AnnounceRequest():
            everything = copies_of(spec, request.groups, with_secrets=True)
            chosen = tuple(
                c
                for c in everything
                if (c.owner == request.owner if request.owner else not c.claimed)
            )
            announced = announce(spec, registry, chosen)
            result = ReplicateResult(copies=tuple(c.public() for c in everything))
            return CopiesResponse(command=request.command, result=result, announced=announced)
        case _:
            result = ReplicateResult(copies=copies_of(spec, request.groups))
            return CopiesResponse(command=Command.COPIES, result=result)


def _retiring(
    spec: Spec,
    registry: Registry,
    command: Callable[[Spec, Registry, Options], ReplicateResult],
    options: Options,
) -> ReplicateResult:
    """Run ``command``; if it fails, still withdraw the copies it destroyed first."""
    retired: list[Copy] = []
    try:
        return command(spec, registry, dataclasses.replace(options, retired=retired.append))
    except BaseException as error:
        try:
            withdraw(spec, registry, tuple(retired))
        except AnnounceError as left:
            error.add_note(str(left))
        raise


def _settle(
    spec: Spec, registry: Registry, removed: tuple[Copy, ...], fresh: tuple[Copy, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Withdraw the removed copies' announcements, then announce the fresh copies.

    ``replicate``, ``claim`` and ``release`` settle through here, and ``prune`` withdraws
    the same way, so no command keeps a gone copy's announcements. Withdrawing comes
    first, and what it leaves behind is raised only after announcing: a stuck target must
    not keep the fresh copies unannounced, and a failed announcement must not hide what
    needs removing by hand.
    """
    try:
        withdrawn = withdraw(spec, registry, removed)
    except AnnounceError as left:
        try:
            announce(spec, registry, fresh)
        except AnnounceError as error:
            message = f"{error}; {left}"
            raise AnnounceError(message) from error
        raise
    return withdrawn, announce(spec, registry, fresh)


def _with_secrets(
    spec: Spec, groups: tuple[GroupName, ...], chosen: tuple[Copy, ...]
) -> tuple[Copy, ...]:
    ids = {c.id for c in chosen}
    return tuple(c for c in copies_of(spec, groups, with_secrets=True) if c.id in ids)


def _ci_init(request: CiInitRequest, registry: Registry) -> CiInitResponse:
    loaded = read_spec(request.spec)
    spec = loaded.spec
    adapter = registry.ci_system(request.system)
    engine = registry.engine(spec.engine)
    jobs_spec = spec_path(request.spec_source, request.spec, request.output)
    agent = request.agent or adapter.agents[0]
    if agent not in adapter.agents:
        message = (
            f"{adapter.name} jobs cannot run on {agent} agents; they run on"
            f" {', '.join(adapter.agents)}"
        )
        raise CiError(message)
    if request.cloud and agent is not Agent.KUBERNETES:
        message = "a cloud applies only to kubernetes agents"
        raise CiError(message)
    release = jobs_release(request.release, __version__)
    lock = default_lock(request.spec)
    options = PipelineOptions(
        kinds=request.jobs,
        spec_path=jobs_spec,
        image=request.image or f"{IMAGE}:v{release}",
        version=release,
        generator=None if release == __version__ else __version__,
        owner=engine.owner,
        runner=request.runner,
        work=request.work,
        side=request.side,
        environment=request.environment,
        docker=request.docker,
        docker_socket=request.docker_socket,
        agent=agent,
        cloud=request.cloud,
        service_account=request.service_account,
        remote=registry.remote_settings(),
        spec_files=tuple(
            (layer.path.as_posix(), (loaded.directory / layer.path).read_text(encoding="utf-8"))
            for layer in loaded.layers
        ),
        lock_text=lock.read_text(encoding="utf-8") if lock.is_file() else "",
        spec_source=request.spec_source,
        manual=request.manual,
        library_remote=request.library_remote,
        host_paths=tuple(request.host_paths.items()),
    )
    planned = pipeline(spec, options)
    if planned.identity_token and not adapter.identity_token:
        message = (
            f"keyless signing needs the CI system's identity token, which {adapter.name} jobs"
            " don't get; sign with a key pair instead (`signing.cosign.key`)"
        )
        raise CiError(message)
    written: list[str] = []
    for generated in adapter.generate(planned):
        path = request.output / generated.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(generated.content, encoding="utf-8")
        written.append(str(path))
    return CiInitResponse(
        system=adapter.name,
        side=planned.side,
        files=tuple(written),
        environment=planned.environment(),
        instructions=adapter.instructions(planned),
    )


def _operate(request: Request, registry: Registry) -> Response:
    match request:
        case PromoteRequest():
            spec = load_spec(request.spec)
            promoted = promote(spec, registry, groups=request.groups, generation=request.generation)
            return PromoteResponse(promoted=promoted)
        case FetchRequest():
            spec = load_spec(request.spec)
            return FetchResponse(fetched=fetch(spec, registry, groups=request.groups))
        case ActivateRequest():
            spec = load_spec(request.spec)
            return ActivateResponse(
                channels=activate(spec, request.generation, groups=request.groups)
            )
        case PruneRequest():
            spec = load_spec(request.spec)
            if request.target is PruneTarget.WORK:
                work = request.work or DEFAULT_WORK
                result = prune_work(spec, registry, work, dry_run=request.dry_run)
            else:
                result = prune(spec, registry, request.target, dry_run=request.dry_run)
            return PruneResponse(result=result, bytes=result.bytes)
        case CiInitRequest():
            return _ci_init(request, registry)
        case (
            ReplicateRequest()
            | ClaimRequest()
            | ReleaseRequest()
            | AnnounceRequest()
            | CopiesRequest()
        ):
            return _copies(request, registry)
        case _:  # pragma: no cover - handle() routes the build commands itself
            message = f"{request.command} is not an operation"
            raise RunError(message)


def _build(
    request: LockRequest | ImportJailerRequest | PlanRequest | SurveyRequest | RunRequest,
    registry: Registry,
) -> Response:
    match request:
        case LockRequest():
            return _write_lock(request, registry)
        case ImportJailerRequest():
            return _import_jailer(request, registry)
        case PlanRequest():
            return _plan(request, registry)
        case SurveyRequest():
            return _survey(request, registry)
        case RunRequest():
            return _run(request, registry)
        case _:
            assert_never(request)


def _catalog_of(spec: Spec, registry: Registry) -> Callable[[], Catalog]:
    """What reads the live catalog of ``spec``'s sources, for a new survey to start from."""

    def read() -> Catalog:
        return sourcing.read_catalog(spec, registry)

    return read


def _learn_sources(
    refine: refining.Refine, spec: Spec, registry: Registry, note: Callable[[str], None]
) -> None:
    """Tell the session which source holds each table, so the web view can name it.

    A spec with one source needs no connection for that (:meth:`Refine.source_of`).
    With several, a thread reads their catalogs while the session serves;
    until it has, and if it fails, tables have no source.
    """
    if len(spec.sources) == 1:
        return

    def learn() -> None:
        try:
            refine.table_sources = sourcing.table_sources(
                spec, registry, refine.state.header.table_parts
            )
        except (EngineError, SurveyError, OSError) as error:
            # An engine's errors are safe to show; tables are left without a source.
            note(f"the sources' catalogs couldn't be read, so tables name no source: {error}")

    threading.Thread(target=learn, name="table-sources", daemon=True).start()


def _sources(
    refine: refining.Refine,
    spec: Spec,
    registry: Registry,
    serving: tuple[RefineServeRequest | RefineOpenRequest, ExitStack],
    note: Callable[[str], None],
) -> judging_pass.JudgePass | None:
    """Give a session its spec's sources and judge, and its judge pass if its survey has one."""
    request, stack = serving
    model = sourcing.start_judge(spec, registry, stack, work=request.state, log=note)
    judge, entry = (None, None) if model is None else model
    source = sourcing.SpecSource(
        spec, registry, request.timeout, judge, None if entry is None else entry.model
    )
    refine.inquirer = source
    if model is not None and isinstance(reader := model[0], HookReader):
        # The judge reads the hooks the parser couldn't, while the session serves.
        threading.Thread(
            target=refine.read_hooks, args=(reader, model[1].model), name="hook-reader", daemon=True
        ).start()
    if model is not None and isinstance(model[0], Planner):
        refine.planner, refine.planner_model = model[0], model[1].model
    if not judging_pass.wanted(refine.state, case_sensitive=refine.case_sensitive):
        return None
    options = profiling.Options(work=request.state, timeout=request.timeout, windows=(), models=())
    found = judging_pass.JudgePass(refine, source, entry=entry, options=options, log=note)
    refine.background = found
    return found


def _restart_help(path: Path | None) -> str | None:
    """The text of ``--restart-help``, read when the session starts; a file it can't read fails."""
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        message = f"can't read --restart-help {path}: {error}"
        raise refining.SessionError(message) from error


def _refine_serve(
    request: RefineServeRequest | RefineOpenRequest, registry: Registry
) -> RefineServeResponse:
    """Serve a refine session until a person closes it or a signal stops it."""

    def note(text: str) -> None:
        sys.stderr.write(f"refine: {text}\n")
        sys.stderr.flush()

    parse_listen(request.listen)
    owner = owner_id(request.owner or operator())
    restart_help = _restart_help(request.restart_help)
    sign_in = None if request.oidc is None else signing_in.load(request.oidc, os.environ)
    spec = None
    if request.spec is not None:
        spec = load_spec(request.spec)
        require_inside("a refine session that runs inquiries", registry)
    specs = request.specs
    if specs is None and request.spec is not None:
        specs = request.spec.parent
    options = refining.Options(
        owner=owner,
        pipeline=None if request.pipeline is None else SpecName(request.pipeline),
        table_parts=request.table_parts,
        specs=specs,
        listen=request.listen,
        survey=request.survey if isinstance(request, RefineOpenRequest) else None,
        workers=request.workers,
        queue=request.queue,
        catalog=None if spec is None else _catalog_of(spec, registry),
        case_sensitive=spec is not None and spec.case_sensitive,
        dialect=None if spec is None else registry.engine(spec.engine).capabilities().sql_dialect,
    )
    with ExitStack() as stack:
        # The session takes its directory's lock first: a second session on a busy directory
        # fails before it starts a model there.
        refine = refining.Refine.start(request.state, options, None, note)
        stack.callback(refine.stop)
        refine.real_preview = request.allow_real_preview
        refine.agent_rows = request.allow_agent_rows
        refine.restart_help = restart_help
        if spec is not None:
            refine.variables = sourcing.connection_variables(spec)
            _learn_sources(refine, spec, registry, note)
        judging = None
        if spec is not None:
            judging = _sources(refine, spec, registry, (request, stack), note)
        header = refine.state.header

        def ready(listening: Listening) -> None:
            refine.listening(listening.url)
            note(
                f"serving the {header.pipeline} survey at {listening.url}, from {request.state}"
                f" (event {refine.state.seq}); a person ends the session with POST /close"
            )
            if judging is not None:
                judging.start()
            if listening.encryption is not None:
                made = (
                    " (self-signed, in the state directory)"
                    if listening.encryption.generated
                    else ""
                )
                note(
                    f"TLS certificate SHA-256 fingerprint{made}: {listening.encryption.fingerprint}"
                )
            if listening.owner_url is None:
                note(
                    "the owner URL printed when this state directory was first served still"
                    " works; serve with --new-owner-token to replace it"
                )
            else:
                note(
                    f"owner URL, which acts as {refine.owner.id}; keep it secret:"
                    f" {listening.owner_url}"
                )

        tls = TlsOptions(request.tls_cert, request.tls_key, plain=request.no_tls)
        reach = Reach(tls, request.new_owner_token, request.allow_hosts, note, oidc=sign_in)
        serve(refine, request.listen, ready, reach)
        return RefineServeResponse(
            command=request.command,
            state=str(request.state),
            pipeline=header.pipeline,
            seq=refine.state.seq,
            closed=refine.closed,
        )


def _refine(
    request: RefineServeRequest | RefineOpenRequest | RefinePullRequest | RefineMcpRequest,
    registry: Registry | None,
) -> RefineServeResponse | RefinePullResponse | RefineMcpResponse:
    """Serve a refine session, pull its survey or serve MCP for it; only serving needs adapters."""
    if isinstance(request, RefinePullRequest):
        return _refine_pull(request)
    if isinstance(request, RefineMcpRequest):
        return _refine_mcp(request)
    return _refine_serve(request, registry or installed())


def _refine_mcp(request: RefineMcpRequest) -> RefineMcpResponse:
    """Serve the refine MCP server over standard input and output until its client goes away."""
    session = pulling.Session.find(request.url, request.token, request.fingerprint, bare=True)
    try:
        from datadouble.survey import mcp_server  # noqa: PLC0415 - mcp is an optional extra
    except ImportError:
        message = (
            "the refine MCP server needs the mcp package: install datadouble with its mcp"
            " extra, such as pip install 'datadouble[mcp]'"
        )
        raise pulling.PullError(message) from None
    mcp_server.run(session, allow_rows=request.allow_rows)
    return RefineMcpResponse(url=session.url)


def _refine_pull(request: RefinePullRequest) -> RefinePullResponse:
    """Pull a refine session's survey into a directory."""
    session = pulling.Session.find(request.url, request.token, request.fingerprint)
    pulled = pulling.pull(session, request.to, request.close, request.pipeline)
    return RefinePullResponse(
        survey=str(pulled.survey),
        pipeline=pulled.pipeline,
        seq=pulled.seq,
        specs=tuple(str(path) for path in pulled.specs),
        closed=pulled.closed,
    )


def _describe(
    request: VersionRequest | SchemaRequest | SpecRequest,
) -> VersionResponse | SchemaResponse | SpecResponse:
    """Answer a request that reads no source and needs no adapters."""
    match request:
        case VersionRequest():
            return VersionResponse(version=__version__, python=platform.python_version())
        case SchemaRequest():
            return SchemaResponse(schema=spec_schema())
        case SpecRequest():
            loaded = read_spec(request.spec)
            return SpecResponse(spec=loaded.document, layers=loaded.layers)
        case _:
            assert_never(request)


def handle(request: Request, registry: Registry | None = None) -> Response:
    """Carry out a parsed request with the installed adapters (or ``registry``)."""
    try:
        match request:
            case VersionRequest() | SchemaRequest() | SpecRequest():
                return _describe(request)
            case (
                LockRequest()
                | ImportJailerRequest()
                | PlanRequest()
                | SurveyRequest()
                | RunRequest()
            ):
                return _build(request, registry or installed())
            case (
                PromoteRequest()
                | FetchRequest()
                | ActivateRequest()
                | ReplicateRequest()
                | ClaimRequest()
                | ReleaseRequest()
                | AnnounceRequest()
                | CopiesRequest()
                | PruneRequest()
                | CiInitRequest()
            ):
                return _operate(request, registry or installed())
            case (
                RefineServeRequest()
                | RefineOpenRequest()
                | RefinePullRequest()
                | RefineMcpRequest()
            ):
                return _refine(request, registry)
            case _:
                assert_never(request)
    except _HANDLED as error:
        return _error(error)
    except OSError as error:
        # A file the adapters did not explain, such as a directory nobody can
        # write; its name could come from a source's file tree, so it is left out.
        message = f"a file operation failed: {error.strerror}"
        return ErrorResponse(error=ErrorCode.FILE_FAILED, message=message)


_TAG_ERRORS = frozenset({"union_tag_invalid", "union_tag_not_found"})
_TAGGED_FIELDS = frozenset({"spec_source"})
"""Top-level request fields that are tagged unions: pydantic puts the member's tag after them."""


def _location(kind: str, loc: tuple[int | str, ...]) -> str:
    """Where a problem is, as a path in the JSON request.

    Pydantic's locations also hold the tags of the tagged unions on the way:
    the command a request was matched to, first, and a top-level tagged
    field's member after the field's name. Neither is in the request's JSON.
    """
    if kind in _TAG_ERRORS and not loc:
        return "command"
    parts = list(loc[1:]) if loc and loc[0] in set(Command) else list(loc)
    if len(parts) > 1 and parts[0] in _TAGGED_FIELDS:
        del parts[1]
    return ".".join(str(part) for part in parts) or "(request)"


def parse_request(raw: str | bytes) -> Request | ErrorResponse:
    """Parse a JSON request, or explain why it is not a valid one."""
    try:
        return _REQUEST.validate_json(raw)
    except ValidationError as error:
        details = tuple(
            ErrorDetail(location=_location(item["type"], item["loc"]), problem=item["msg"])
            for item in error.errors(include_url=False)
        )
        return ErrorResponse(
            error=ErrorCode.INVALID_REQUEST,
            message="The request is not a valid Datadouble request.",
            details=details,
        )


def handle_json(raw: str | bytes, registry: Registry | None = None) -> Response:
    """Parse and carry out a JSON request."""
    parsed = parse_request(raw)
    if isinstance(parsed, ErrorResponse):
        return parsed
    return handle(parsed, registry)


def exit_code(response: Response) -> ExitCode:
    """The process exit code for a response."""
    match response.outcome:
        case Outcome.SUCCESS:
            return ExitCode.SUCCESS
        case Outcome.WARNING:
            return ExitCode.WARNING
        case Outcome.FAILURE:
            return ExitCode.FAILURE
        case _:
            assert_never(response.outcome)


def ci_report(response: Response, summary: str) -> Report:
    """What the CI system is told about a response: no data values, only identifiers."""
    outputs = {"outcome": str(response.outcome)}
    files: tuple[Path, ...] = ()
    match response:
        case ErrorResponse():
            outputs["error"] = str(response.error)
            return Report(
                command="error",
                outcome=response.outcome,
                outputs=outputs,
                summary=summary,
                message=response.message,
            )
        case RunResponse():
            outputs["generation"] = response.result.generation
            warnings = response.result.warnings
        case PlanResponse():
            warnings = response.plan.warnings
        case LockResponse():
            outputs["fingerprint"] = response.fingerprint
            if response.changes is not None:
                outputs["changes"] = str(len(response.changes))
            if response.changes_file is not None:
                files = (Path(response.lock), Path(response.changes_file))
            warnings = ()
        case _:
            warnings = ()
    return Report(
        command=str(response.command),
        outcome=response.outcome,
        outputs=outputs,
        summary=summary,
        warnings=tuple(warnings),
        files=files,
    )


def _record(request: Request) -> Path | None:
    """The file a generated job's request records its outcome in, if ``ci init`` named one."""
    if request.ci is None or request.ci.job is None:
        return None
    return request.ci.record


def previous_outcome(request: Request) -> tuple[str | None, tuple[str, ...]]:
    """The outcome a generated job's previous run recorded, before this one starts.

    The record is marked as running, so a run that never ends leaves a
    record that is not a success (decision 142). None when the job keeps no
    record or has none yet. Returns problems for the caller to log.
    """
    path = _record(request)
    if path is None:
        return None, ()
    return recall(path)


def notify(
    request: Request,
    report: Report,
    run_url: str | None,
    *,
    previous: str | None = None,
    poster: Post = post,
) -> tuple[str, ...]:
    """Post a generated job's outcome to its spec's webhooks (decisions 125 and 142).

    Only a request that names its job (``ci.job``) notifies, and only for the
    outcomes the spec's ``notify`` section lists. A success after a
    ``previous`` outcome that was not one is a recovery. The job's record, if
    it keeps one, is updated first. Returns a problem per notification that
    failed, for the caller to log: a failed notification never changes a
    job's outcome.
    """
    if request.ci is None or request.ci.job is None:
        return ()
    match request:
        case (
            VersionRequest()
            | SchemaRequest()
            | SpecRequest()
            | RefineServeRequest()
            | RefineOpenRequest()
            | RefinePullRequest()
            | RefineMcpRequest()
        ):
            return ()
        case _:
            path = request.spec
    record = _record(request)
    problems = () if record is None else remember(record, report.outcome)
    try:
        spec = load_spec(path)
    except SpecError:
        return (*problems, "the spec cannot be read, so its webhooks were not posted to")
    notification = Notification(
        spec=spec.name,
        job=request.ci.job,
        outcome=report.outcome,
        recovered=recovered(previous, report.outcome),
        generation=report.outputs.get("generation"),
        error=report.outputs.get("error"),
        run_url=run_url,
    )
    return (*problems, *send(spec.notify, notification, poster=poster))
