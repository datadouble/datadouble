# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""CI/CD adapters: generating jobs, and bridging a run to the CI system.

A CI/CD adapter contains no pipeline logic. The core decides what each job
runs (:func:`pipeline`): its ``datadouble`` command lines, triggers,
schedules and run-time parameters, the secrets it reads by name, and the
host paths its container needs. The adapter only renders that in its
system's own configuration, and at run time maps a response onto the
system's outputs, summary, outcome and log masking.

CI/CD adapters register under ``datadouble.ci``; the entry point names a
callable that returns a :class:`CiAdapter`.
"""

import posixpath
import re
import textwrap
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Protocol, assert_never
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Discriminator, Field, JsonValue, Tag, field_validator

from datadouble.names import SpecName
from datadouble.outcome import ExitCode, Outcome
from datadouble.placement import PLACEMENT_FIELDS, Placement
from datadouble.settings import SettingKey, SettingsError, parse_settings
from datadouble.spec import FILES, AdapterSettings, Notify, ReplicateMode, Spec


class CiError(Exception):
    """Jobs that cannot be generated as asked."""


class JobKind(StrEnum):
    """The jobs the lifecycle splits into."""

    BUILD = "build"
    PROMOTE = "promote"
    FETCH = "fetch"
    PROVISION = "provision"
    RELEASE = "release"
    PRUNE = "prune"
    ACTIVATE = "activate"
    LOCK = "lock"


class Side(StrEnum):
    """Which side of the production boundary jobs run on."""

    PRODUCTION = "production"
    NON_PRODUCTION = "non-production"


class Agent(StrEnum):
    """Where a system's jobs run Datadouble."""

    DOCKER = "docker"
    """On a runner with Docker, which runs the pinned image (decision 100)."""
    KUBERNETES = "kubernetes"
    """In a pod of the pinned image, beside the engine pods of the ``kubernetes`` runtime."""


class Trigger(StrEnum):
    """What starts a job."""

    SCHEDULE = "schedule"
    AFTER = "after"
    """Another job of the same spec finishing successfully."""
    REQUEST_OPENED = "request-opened"
    """A pull or merge request opened: on-demand copies are made for it."""
    REQUEST_CLOSED = "request-closed"
    MANUAL = "manual"


class Placeholder(StrEnum):
    """A command-line argument only the CI system knows when the job runs."""

    RUN = "run"
    """The CI system's ID for this run, the same when a run is retried."""
    OWNER = "owner"
    """Who on-demand copies are for: the pull or merge request."""
    GENERATION = "generation"
    """A generation the person starting the job chooses."""
    DRY_RUN = "dry-run"
    """``--dry-run`` when the person starting the job asks for it; otherwise nothing."""


type Argument = str | Placeholder


class SpecSourceKind(StrEnum):
    """Where a job finds the spec's directory: the spec, the specs it extends, and its lock."""

    CHECKOUT = "checkout"
    """The CI system's checkout of the repository the pipeline's configuration lives in."""
    MOUNTED = "mounted"
    """A directory already at an absolute path in the job, which someone else manages."""
    GIT = "git"
    """A directory in another repository, which the job clones before Datadouble runs."""


SPEC_CLONE = ".datadouble-spec"
"""Where a job clones a ``git`` spec source, in its workspace."""
_CREDENTIAL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class _Settings(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class MountedSettings(_Settings):
    """A spec directory already in the job, at an absolute path."""

    path: PurePosixPath
    """The directory, an absolute path inside the job. On a Docker agent it is a path on the
    runner, mounted into the job at the same path."""
    config_map: str | None = Field(
        default=None, max_length=253, pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$"
    )
    """On Kubernetes agents, the ConfigMap holding the directory's files, which someone else
    manages; the job's pod mounts it at ``path``. A Kubernetes object name: lower-case
    letters, digits, ``-`` and ``.``, at most 253 characters."""

    @field_validator("path")
    @classmethod
    def _absolute(cls, path: PurePosixPath) -> PurePosixPath:
        if not _HOST_PATH.fullmatch(str(path)) or str(path) == "/" or ".." in path.parts:
            message = (
                "must be an absolute directory other than /, without `..`, spaces, `:` or globs"
            )
            raise ValueError(message)
        return path


class GitSettings(_Settings):
    """A spec directory in another repository, which the job clones."""

    url: str = Field(min_length=1)
    """The repository's URL, without a password."""
    ref: str = Field(min_length=1)
    """What to check out: a branch by its name (``main``), a tag as ``refs/tags/<tag>``, or
    a commit by its full SHA. A short SHA fails, and so does a ref starting with ``-``."""
    path: PurePosixPath = PurePosixPath()
    """The spec's directory inside the repository; its root by default."""
    credential: str = Field(min_length=1)
    """The CI system's secret, by name, that can read the repository: a GitHub secret, a
    GitLab CI/CD variable or a Jenkins credential ID."""

    @field_validator("url")
    @classmethod
    def _no_password(cls, url: str) -> str:
        if urlsplit(url).password is not None:
            message = "must not hold a password; the credential names the secret instead"
            raise ValueError(message)
        return url

    @field_validator("ref")
    @classmethod
    def _not_an_option(cls, ref: str) -> str:
        if ref.startswith("-"):
            message = "must not start with `-`, which git would read as an option"
            raise ValueError(message)
        return ref

    @field_validator("path")
    @classmethod
    def _relative(cls, path: PurePosixPath) -> PurePosixPath:
        if path.is_absolute() or ".." in path.parts:
            message = "must be a directory inside the repository, without `..`"
            raise ValueError(message)
        return path


class MountedSource(_Settings):
    """``{"mounted": {...}}``."""

    mounted: MountedSettings


class GitSource(_Settings):
    """``{"git": {...}}``."""

    git: GitSettings


_SOURCES: tuple[tuple[SpecSourceKind, type[BaseModel]], ...] = (
    (SpecSourceKind.MOUNTED, MountedSource),
    (SpecSourceKind.GIT, GitSource),
)


def _source_tag(value: object) -> str | None:
    """Which spec source a value is: its string, or the one key of its object."""
    if isinstance(value, str):
        return value
    for kind, model in _SOURCES:
        if isinstance(value, model) or (isinstance(value, dict) and kind.value in value):
            return kind
    return None


type SpecSource = Annotated[
    Annotated[Literal[SpecSourceKind.CHECKOUT], Tag(SpecSourceKind.CHECKOUT)]
    | Annotated[MountedSource, Tag(SpecSourceKind.MOUNTED)]
    | Annotated[GitSource, Tag(SpecSourceKind.GIT)],
    Discriminator(_source_tag),
]
"""``checkout``, ``{"mounted": {...}}`` or ``{"git": {...}}``."""


_RELEASE = re.compile(r"(?!0\.0\.0$)\d+\.\d+\.\d+")
"""A release's version. Anything else, such as ``0.0.5.dev3+gabc1234``, is a development
version, built from a commit that no release tag names. ``0.0.0`` is no release either: it
is the placeholder the repository's Helm chart carries."""


def jobs_release(requested: str | None, version: str) -> str:
    """The release whose published pieces the generated jobs use (decision 165).

    Jobs pin a release's action, job template, shared library or chart, and its
    image, by tag. ``requested`` names one; otherwise it is the running
    ``version``, which must then be a release: a development version has no
    tag, so jobs pinned to it would fail when they first ran.
    """
    if requested is not None:
        if not _RELEASE.fullmatch(requested):
            message = f"release must be a release's version, such as 1.2.3, not {requested!r}"
            raise CiError(message)
        return requested
    if not _RELEASE.fullmatch(version):
        message = (
            f"Datadouble {version} is a development version, which no release publishes;"
            " name the release whose action, templates, library, chart and image the jobs"
            " use with --release"
        )
        raise CiError(message)
    return version


def spec_path(source: SpecSource, spec: Path, root: Path) -> str:
    """The path jobs pass as ``--spec``: ``<their spec directory>/<the spec's file name>``.

    With ``checkout`` that is the spec's path from the repository root,
    ``root``, so the spec must be inside it. A linked spec keeps its own
    name, since its parents and lock are found beside the link.
    """
    match source:
        case MountedSource(mounted=mounted):
            return (mounted.path / spec.name).as_posix()
        case GitSource(git=git):
            return (PurePosixPath(SPEC_CLONE) / git.path / spec.name).as_posix()
        case _:
            try:
                return (spec.parent.resolve() / spec.name).relative_to(root.resolve()).as_posix()
            except ValueError:
                message = f"the spec {spec} is not inside {root}, the repository root"
                raise CiError(message) from None


def credential_name(git: GitSettings, system: str) -> str:
    """The git credential, checked as a name ``system`` can give a secret: an identifier."""
    if not _CREDENTIAL.fullmatch(git.credential):
        message = (
            f"{system} names secrets with letters, digits and underscores, not starting with a"
            f" digit; {git.credential!r} cannot be one"
        )
        raise CiError(message)
    return git.credential


@dataclass(frozen=True, slots=True)
class Invocation:
    """One ``datadouble`` command line a job runs, after the global options."""

    arguments: tuple[Argument, ...]
    when: tuple[Trigger, ...] = ()
    """The triggers it runs for; every trigger when empty."""


@dataclass(frozen=True, slots=True)
class Job:
    """One job: what starts it and what it runs."""

    kind: JobKind
    triggers: tuple[Trigger, ...]
    invocations: tuple[Invocation, ...]
    schedule: str | None = None
    """A cron expression, in UTC."""
    after: JobKind | None = None
    parameters: tuple[Placeholder, ...] = ()
    """Values the person starting the job by hand gives."""
    timeout_minutes: int = 60
    mounts: tuple[str, ...] = ()
    """Paths the job's container sees: on a Docker agent, host paths at the same path,
    unless a :class:`HostPath` maps them (:func:`binds`)."""
    environment: tuple[str, ...] = ()
    """Environment variables the job reads secrets from, by name."""
    artifacts: str | None = None
    """A directory, relative to the workspace, the job writes files into for the CI system
    to publish as the job's artifact. The adapter makes it writable by the job's user and
    publishes it; the job never commits anything."""


@dataclass(frozen=True, slots=True)
class HostPath:
    """A directory a Docker agent binds from another place on the host (``ci init --host-path``).

    Every mount under ``container`` comes from the same place under ``host``,
    and the job still sees it at the spec's path.
    """

    container: str
    host: str

    def source(self, path: str) -> str | None:
        """Where ``path`` is on the host, if it is under ``container``; None otherwise."""
        if not PurePosixPath(path).is_relative_to(self.container):
            return None
        return (
            PurePosixPath(self.host) / PurePosixPath(path).relative_to(self.container)
        ).as_posix()


@dataclass(frozen=True, slots=True)
class Pipeline:
    """Everything a CI/CD adapter needs to write one side's jobs for a spec."""

    spec: str
    """The path jobs pass as ``--spec``: from the repository root with the ``checkout``
    spec source, otherwise in the spec directory the source gives."""
    name: SpecName
    side: Side
    jobs: tuple[Job, ...]
    runner: str | None
    """The runner (label, tag, agent label) jobs run on; None for the system's default."""
    image: str
    """The pinned Datadouble image the jobs run."""
    version: str
    """The Datadouble release the jobs pin: its action, template, library or chart, by tag."""
    user: str
    """The ``uid:gid`` Datadouble runs as: the engine's owner (decision 86)."""
    identity_token: bool = False
    """Whether jobs need the CI system's identity token, for keyless signing in ``build``."""
    spec_files: tuple[tuple[str, str], ...] = ()
    """Every file the spec is read from, as its path from the spec's directory and its
    text, the spec's own file last, for systems whose configuration carries them (Argo CD)."""
    lock_text: str = ""
    """The spec's catalog lock's text, empty when there is none."""
    notify: Notify | None = None
    """The spec's ``notify`` section: Datadouble posts its webhooks itself, and the
    adapter writes its email in the system's own form, or explains the setup."""
    docker: str | None = None
    """The Docker command native steps run the image with; None leaves the runner's
    ``DATADOUBLE_DOCKER``, or ``docker``."""
    docker_socket: str | None = None
    """The Docker daemon's socket native steps mount; None leaves the runner's
    ``DATADOUBLE_DOCKER_SOCKET``, or ``/var/run/docker.sock``."""
    agent: Agent = Agent.DOCKER
    """Where the jobs run Datadouble."""
    cloud: str | None = None
    """The Kubernetes cloud Kubernetes agents' pods start in; None for the system's default."""
    service_account: str | None = None
    """The existing service account Kubernetes agents' pods run as, which someone else
    manages; None for the system's own, named after the spec and side."""
    runtime: Mapping[str, JsonValue] | None = None
    """The spec's ``runtime`` section, for systems whose jobs run beside its pods."""
    spec_source: SpecSource = SpecSourceKind.CHECKOUT
    generator: str | None = None
    """The running Datadouble's version, when it isn't the release the jobs pin
    (``ci init --release``); None when it is."""
    """Where jobs find the spec's directory."""
    manual: bool = False
    """Whether the jobs were generated without schedules or follow-on triggers
    (:func:`manual_note`)."""
    library_remote: str | None = None
    """A Git URL of a mirror of this repository, which jobs load Datadouble's own CI code
    from at run time (the Jenkins library, the Argo CD chart); None for the public one."""
    host_paths: tuple[HostPath, ...] = ()
    """Directories a Docker agent binds from elsewhere on the host (:func:`binds`)."""

    def environment(self) -> tuple[str, ...]:
        """Every secret the jobs read by name.

        That is their environment variables, and the credential a ``git`` spec
        source clones with.
        """
        names = {name for job in self.jobs for name in job.environment}
        git = self.git()
        if git is not None:
            names.add(git.credential)
        return tuple(sorted(names))

    def mounted(self) -> MountedSettings | None:
        """The ``mounted`` spec source's settings, if that is the source."""
        return self.spec_source.mounted if isinstance(self.spec_source, MountedSource) else None

    def git(self) -> GitSettings | None:
        """The ``git`` spec source's settings, if that is the source."""
        return self.spec_source.git if isinstance(self.spec_source, GitSource) else None


class GeneratedFile(BaseModel):
    """A configuration file an adapter generated, relative to the repository root."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    path: PurePosixPath
    content: str


class CiBridge(BaseModel):
    """A request's CI system: whose outputs, summary and masking to use."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    system: str
    directory: Path | None = None
    """Where the adapter writes outputs and the summary for the native step to pick up."""
    job: JobKind | None = None
    """The generated job the request runs for: its spec's ``notify`` section applies."""
    record: Path | None = None
    """The file the generated job records its last outcome in, so a success after
    anything else is a recovery (decision 142); ``ci init`` names it."""


class Report(BaseModel):
    """What a CI system is told about a response. Never holds data values."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    command: str
    outcome: Outcome
    outputs: dict[str, str]
    summary: str
    """For people, as the CLI prints it."""
    message: str | None = None
    """Why a request failed."""
    warnings: tuple[str, ...] = ()
    files: tuple[Path, ...] = ()
    """Files the command wrote for the job's artifact (the ``lock`` job's lock and changes),
    for systems whose generated configuration cannot publish them (Argo CD prints them)."""


class CiAdapter(Protocol):
    """A CI/CD system."""

    @property
    def name(self) -> str:
        """The name requests use for this system."""
        ...

    @property
    def agents(self) -> tuple[Agent, ...]:
        """Where the system's jobs can run Datadouble, its default first."""
        ...

    @property
    def identity_token(self) -> bool:
        """Whether ``build`` jobs get the system's identity token, for keyless signing."""
        ...

    def generate(self, pipeline: Pipeline) -> tuple[GeneratedFile, ...]:
        """The system's configuration for the pipeline's jobs."""
        ...

    def instructions(self, pipeline: Pipeline) -> tuple[str, ...]:
        """Setup the system's configuration cannot hold, such as GitLab's pipeline schedules."""
        ...

    def vendor_hosted(self, environ: Mapping[str, str]) -> str | None:
        """A description of the runner, if ``environ`` shows the vendor hosts it."""
        ...

    def run_url(self, environ: Mapping[str, str]) -> str | None:
        """The web page of the running job, from the system's variables in ``environ``."""
        ...

    def mask(self, value: str) -> None:
        """Have the system hide a resolved secret value in its logs."""
        ...

    def report(self, report: Report, directory: Path | None) -> ExitCode:
        """Write outputs, the summary and annotations; return the exit code to use."""
        ...


type CiFactory = Callable[[], CiAdapter]


# Log masking

_MASK: ContextVar[Callable[[str], None] | None] = ContextVar("datadouble_mask", default=None)


@contextmanager
def masking(mask: Callable[[str], None]) -> Generator[None]:
    """Pass every secret value resolved inside the block to ``mask``."""
    token = _MASK.set(mask)
    try:
        yield
    finally:
        _MASK.reset(token)


def mask(value: str) -> None:
    """Hand a resolved secret value to the CI system's log masking, if there is one."""
    callback = _MASK.get()
    if callback is not None:
        callback(value)


# Jobs

IMAGE = "ghcr.io/datadouble/datadouble"
"""Where release images are published; tagged ``v<version>``."""
PRODUCTION_JOBS = frozenset({JobKind.BUILD, JobKind.PROMOTE, JobKind.LOCK})
NON_PRODUCTION_JOBS = frozenset(
    {JobKind.FETCH, JobKind.PROVISION, JobKind.RELEASE, JobKind.ACTIVATE}
)
_SECTIONS: dict[tuple[JobKind, Side], tuple[str, ...]] = {
    (JobKind.BUILD, Side.PRODUCTION): (
        "sources",
        "files",
        "package",
        "store",
        "signing",
        "secrets",
        "runtime",
        "notify",
    ),
    (JobKind.PROMOTE, Side.PRODUCTION): ("store", "promote", "trust", "notify"),
    (JobKind.LOCK, Side.PRODUCTION): ("sources", "notify"),
    (JobKind.PRUNE, Side.PRODUCTION): ("store", "promote", "notify"),
    (JobKind.FETCH, Side.NON_PRODUCTION): ("fetch", "trust", "notify"),
    (JobKind.PROVISION, Side.NON_PRODUCTION): (
        "fetch",
        "replicate",
        "announce",
        "runtime",
        "notify",
    ),
    (JobKind.RELEASE, Side.NON_PRODUCTION): ("fetch", "replicate", "announce", "runtime", "notify"),
    (JobKind.PRUNE, Side.NON_PRODUCTION): ("fetch", "replicate", "notify"),
    (JobKind.ACTIVATE, Side.NON_PRODUCTION): ("fetch", "notify"),
}
"""The spec sections each job reads: its secrets and host paths come only from these,
so a job never receives another's credentials. Every job reads ``notify``, whose
webhooks it posts to."""
_PRUNE_TARGETS = {Side.PRODUCTION: ("store", "export"), Side.NON_PRODUCTION: ("staging",)}
_STAGES = "plan,extract,load,transform,package,verify,store"
_HOST_PATH = re.compile(r"/[^\s*?\[\]{}:]+")
_SPACE = re.compile(r"\s")
_BUILD_MINUTES = 12 * 60
LOCK_ARTIFACTS = "datadouble-lock"
"""Where the ``lock`` job writes the new lock and its changes, in the workspace."""


def side_of(kinds: Iterable[JobKind], side: Side | None) -> Side:
    """The side the jobs run on; ``side`` is needed only for ``prune`` alone."""
    chosen = set(kinds)
    production = chosen & PRODUCTION_JOBS
    others = chosen & NON_PRODUCTION_JOBS
    if production and others:
        message = (
            f"{', '.join(sorted(production))} run in production and"
            f" {', '.join(sorted(others))} outside it; generate each side separately"
        )
        raise CiError(message)
    found = Side.PRODUCTION if production else Side.NON_PRODUCTION if others else side
    if found is None:
        message = "prune runs on either side; name the side"
        raise CiError(message)
    if side is not None and side is not found:
        message = f"those jobs run on the {found} side, not {side}"
        raise CiError(message)
    return found


def sections(kind: JobKind, side: Side) -> tuple[str, ...]:
    """The spec sections a job reads, such as ``runtime`` for jobs that start engines."""
    return _SECTIONS[kind, side]


@dataclass(frozen=True, slots=True)
class RemoteSettings:
    """The settings each installed adapter declares remote, by adapter name (decision 140).

    A remote setting names a path that is not on the machine running the job,
    such as ``k8s-pv``'s ``nfs.path`` on the NFS server. Adapters declare them
    with :func:`datadouble.settings.remote`, and :func:`host_paths` leaves them
    out, so they never become mounts. Engines' keys are inside the source.
    """

    engines: Mapping[str, tuple[SettingKey, ...]] = field(
        default_factory=dict[str, tuple[SettingKey, ...]]
    )
    stores: Mapping[str, tuple[SettingKey, ...]] = field(
        default_factory=dict[str, tuple[SettingKey, ...]]
    )
    replicators: Mapping[str, tuple[SettingKey, ...]] = field(
        default_factory=dict[str, tuple[SettingKey, ...]]
    )
    announcers: Mapping[str, tuple[SettingKey, ...]] = field(
        default_factory=dict[str, tuple[SettingKey, ...]]
    )
    runtimes: Mapping[str, tuple[SettingKey, ...]] = field(
        default_factory=dict[str, tuple[SettingKey, ...]]
    )


type _Location = tuple[str | int, ...]


def _remote_engines(spec: Spec, remote: RemoteSettings) -> Iterator[_Location]:
    """Where each engine setting declared remote is: in each source, and in ``files``."""
    engines: list[tuple[_Location, str]] = [
        (("sources", name), source.engine) for name, source in spec.sources.items()
    ]
    if spec.files is not None:
        engines.append((("files",), FILES))
    for at, engine in engines:
        for key in remote.engines.get(engine, ()):
            yield (*at, *key)


def _remote(spec: Spec, remote: RemoteSettings) -> Iterator[_Location]:
    """Where, in the dumped spec, each setting an installed adapter declared remote is."""
    yield from _remote_engines(spec, remote)
    adapters: list[tuple[_Location, AdapterSettings, Mapping[str, tuple[SettingKey, ...]]]] = [
        *((("store", i), store, remote.stores) for i, store in enumerate(spec.store)),
        *((("announce", i), each, remote.announcers) for i, each in enumerate(spec.announce)),
    ]
    if spec.promote is not None:
        adapters += [
            (("promote", "to", i), to, remote.stores) for i, to in enumerate(spec.promote.to)
        ]
    if spec.fetch is not None:
        adapters.append((("fetch", "from"), spec.fetch.source, remote.stores))
    if spec.replicate is not None:
        adapters.append((("replicate", "using"), spec.replicate.using, remote.replicators))
    if spec.runtime is not None:
        adapters.append((("runtime",), spec.runtime, remote.runtimes))
    for at, adapter, declared in adapters:
        for name in adapter:
            for key in declared.get(name, ()):
                yield (*at, name, *key)


def _leave_out(value: JsonValue, location: _Location) -> None:
    """Remove what is at ``location`` inside ``value``, if it is there."""
    step, *rest = location
    if isinstance(value, dict) and isinstance(step, str):
        if rest:
            _leave_out(value.get(step), tuple(rest))
        else:
            value.pop(step, None)
    elif isinstance(value, list) and isinstance(step, int):
        _leave_out(value[step], tuple(rest))


def _sections(
    spec: Spec, kind: JobKind, side: Side, remote: RemoteSettings | None = None
) -> list[JsonValue]:
    """The job's spec sections; with ``remote``, without settings naming paths elsewhere."""
    dumped = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    # Of package, only accounts' password references name secrets or files: a
    # plain-text password or a user name that looks like a path must never become
    # a mount, and so reach a command line.
    dumped["package"] = [
        account.password.model_dump(mode="json")
        for account in spec.package.accounts
        if not isinstance(account.password, str)
    ]
    if remote is not None:
        # Of files, only the connection names paths here: the find tests, the
        # excluded directories and the referenced paths are relative to the
        # tree, and the cleanup commands run in the cleanup image.
        if spec.files is not None:
            dumped["files"] = {"connection": spec.files.connection}
        for location in _remote(spec, remote):
            _leave_out(dumped, location)
        # The kubernetes runtime's other claims say where the job's pod mounts
        # them (other_claims), not paths a job opens.
        _leave_out(dumped, ("runtime", "kubernetes", "claims"))
    # Node labels and taints say where pods run, never secrets or paths: a node
    # selector `env: production` is a label, not a secret reference.
    for name in PLACEMENT_FIELDS:
        _leave_out(dumped, ("runtime", "kubernetes", name))
    return [dumped[name] for name in _SECTIONS[kind, side] if name in dumped]


def _walk(value: JsonValue) -> Iterator[JsonValue]:
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def secret_names(spec: Spec, kind: JobKind, side: Side) -> tuple[str, ...]:
    """The environment variables a job's spec sections read secrets from."""
    names: set[str] = set()
    for section in _sections(spec, kind, side):
        for value in _walk(section):
            if isinstance(value, dict) and len(value) == 1:
                name = value.get("env")
                if isinstance(name, str):
                    names.add(name)
    return tuple(sorted(names))


def host_paths(
    spec: Spec,
    kind: JobKind,
    side: Side,
    extra: Iterable[Path] = (),
    remote: RemoteSettings | None = None,
) -> tuple[str, ...]:
    """Absolute paths a job's spec sections name, with none inside another.

    Settings the installed adapters declare remote (``remote``) and the
    ``files`` settings other than its connection name paths that are not on
    the job's machine, so they are left out.
    """
    found = {str(path) for path in extra}
    found |= {
        value.rstrip("/")
        for section in _sections(spec, kind, side, remote or RemoteSettings())
        for value in _walk(section)
        if isinstance(value, str) and _HOST_PATH.fullmatch(value) and value != "/"
    }
    ordered = sorted(found)
    return tuple(
        path
        for path in ordered
        if not any(path.startswith(other + "/") for other in ordered if other != path)
    )


def _replicate_mode(spec: Spec) -> ReplicateMode:
    if spec.replicate is None:
        message = "provision and release need the spec's `replicate` section"
        raise CiError(message)
    return spec.replicate.mode


@dataclass(frozen=True, slots=True)
class _Context:
    spec: str
    model: Spec
    side: Side
    chosen: frozenset[JobKind]
    work: str | None
    """The build's work directory, as an absolute path, when ``ci init`` was given one."""


def _build(context: _Context) -> Job:
    arguments = ("run", _STAGES, "--spec", context.spec, "--work", str(context.work))
    return Job(
        JobKind.BUILD,
        (Trigger.SCHEDULE, Trigger.MANUAL),
        (Invocation((*arguments, "--retry-key", Placeholder.RUN)),),
        schedule="0 2 * * 1",
        timeout_minutes=_BUILD_MINUTES,
    )


def _promote(context: _Context) -> Job:
    after = JobKind.BUILD if JobKind.BUILD in context.chosen else None
    return Job(
        JobKind.PROMOTE,
        (Trigger.AFTER, Trigger.MANUAL) if after else (Trigger.MANUAL,),
        (Invocation(("promote", "--spec", context.spec)),),
        after=after,
    )


def _fetch(context: _Context) -> Job:
    return Job(
        JobKind.FETCH,
        (Trigger.SCHEDULE, Trigger.MANUAL),
        (Invocation(("fetch", "--spec", context.spec)),),
        schedule="*/15 * * * *",
    )


def _provision(context: _Context) -> Job:
    if _replicate_mode(context.model) is ReplicateMode.ON_DEMAND:
        return Job(
            JobKind.PROVISION,
            (Trigger.REQUEST_OPENED,),
            (Invocation(("replicate", "--spec", context.spec, "--owner", Placeholder.OWNER)),),
        )
    after = JobKind.FETCH if JobKind.FETCH in context.chosen else None
    triggers = (Trigger.SCHEDULE, Trigger.MANUAL)
    return Job(
        JobKind.PROVISION,
        (*triggers, Trigger.AFTER) if after else triggers,
        (Invocation(("replicate", "--spec", context.spec)),),
        schedule="0 * * * *",
        after=after,
    )


def _release(context: _Context) -> Job:
    sweep = ("release", "--spec", context.spec, "--expired")
    if _replicate_mode(context.model) is ReplicateMode.ON_DEMAND:
        closed = Invocation(
            ("release", "--spec", context.spec, "--owner", Placeholder.OWNER),
            when=(Trigger.REQUEST_CLOSED,),
        )
        return Job(
            JobKind.RELEASE,
            (Trigger.REQUEST_CLOSED, Trigger.SCHEDULE, Trigger.MANUAL),
            (closed, Invocation(sweep, when=(Trigger.SCHEDULE, Trigger.MANUAL))),
            schedule="30 3 * * *",
        )
    return Job(
        JobKind.RELEASE,
        (Trigger.SCHEDULE, Trigger.MANUAL),
        (Invocation(sweep),),
        schedule="30 3 * * *",
    )


def _prune(context: _Context) -> Job:
    """Prune each of the side's targets; in production, also the work directory, if known."""
    invocations = [
        Invocation(("prune", "--spec", context.spec, "--target", target, Placeholder.DRY_RUN))
        for target in _PRUNE_TARGETS[context.side]
    ]
    if context.side is Side.PRODUCTION and context.work is not None:
        arguments = ("prune", "--spec", context.spec, "--target", "work", "--work", context.work)
        invocations.append(Invocation((*arguments, Placeholder.DRY_RUN)))
    return Job(
        JobKind.PRUNE,
        (Trigger.SCHEDULE, Trigger.MANUAL),
        tuple(invocations),
        schedule="0 4 * * *",
        parameters=(Placeholder.DRY_RUN,),
    )


def _lock(context: _Context) -> Job:
    """Re-lock by hand: the new lock and its changes are published for review, never committed."""
    return Job(
        JobKind.LOCK,
        (Trigger.MANUAL,),
        (Invocation(("lock", "--spec", context.spec, "--output", LOCK_ARTIFACTS)),),
        artifacts=LOCK_ARTIFACTS,
    )


def _activate(context: _Context) -> Job:
    return Job(
        JobKind.ACTIVATE,
        (Trigger.MANUAL,),
        (Invocation(("activate", Placeholder.GENERATION, "--spec", context.spec)),),
        parameters=(Placeholder.GENERATION,),
    )


_JOBS: dict[JobKind, Callable[[_Context], Job]] = {
    JobKind.BUILD: _build,
    JobKind.PROMOTE: _promote,
    JobKind.FETCH: _fetch,
    JobKind.PROVISION: _provision,
    JobKind.RELEASE: _release,
    JobKind.PRUNE: _prune,
    JobKind.ACTIVATE: _activate,
    JobKind.LOCK: _lock,
}


def _implicit(spec: Spec, kind: JobKind) -> tuple[str, ...]:
    """Secrets the job's programs read without the spec naming them."""
    keyed = spec.signing is not None and spec.signing.cosign.key is not None
    return ("COSIGN_PASSWORD",) if kind is JobKind.BUILD and keyed else ()


@dataclass(frozen=True, slots=True)
class PipelineOptions:
    """What ``ci init`` was asked for, beyond the spec."""

    kinds: tuple[JobKind, ...]
    spec_path: str
    """The path jobs pass as ``--spec`` (:func:`spec_path`)."""
    image: str
    version: str
    owner: str
    runner: str | None = None
    work: Path | None = None
    side: Side | None = None
    spec_files: tuple[tuple[str, str], ...] = ()
    """Every file the spec is read from: its path from the spec's directory, and its text."""
    lock_text: str = ""
    environment: tuple[str, ...] = ()
    """More environment variables every job passes on, for credentials adapters read
    from the environment rather than the spec, such as ``AWS_ACCESS_KEY_ID``."""
    docker: str | None = None
    """The Docker command native steps use, written into the configuration."""
    docker_socket: Path | None = None
    """The Docker daemon's socket native steps use, written into the configuration."""
    agent: Agent = Agent.DOCKER
    cloud: str | None = None
    service_account: str | None = None
    """The existing service account Kubernetes agents' pods run as
    (:attr:`Pipeline.service_account`)."""
    remote: RemoteSettings = field(default_factory=RemoteSettings)
    """The settings the installed adapters declare remote, which never become mounts."""
    spec_source: SpecSource = SpecSourceKind.CHECKOUT
    generator: str | None = None
    """The running Datadouble's version, when it isn't the release the jobs pin
    (``ci init --release``); None when it is."""
    manual: bool = False
    """Leave out every schedule and follow-on trigger, so only a person starts the jobs."""
    library_remote: str | None = None
    """A Git URL of a mirror of this repository (:attr:`Pipeline.library_remote`)."""
    host_paths: tuple[tuple[str, str], ...] = ()
    """Directories a Docker agent binds from elsewhere on the host, as the path in the
    job and the path on the host (:attr:`Pipeline.host_paths`)."""


_STARTERS = frozenset({Trigger.SCHEDULE, Trigger.AFTER})
"""What starts a job without anyone asking: its schedule, and another job finishing."""
MANUAL_NOTE = (
    "Generated with --manual, to try jobs out: no schedules and no follow-on triggers, so"
    " only a person, or a request for on-demand copies, starts them."
)


def _manual(job: Job, *, manual: bool) -> Job:
    """With ``manual``, the job without its schedule and follow-on trigger.

    Only a person starts it then. Request triggers stay: on-demand copies are
    made for the request that asks. Every command line that runs on a schedule
    also runs by hand, so each keeps a trigger.
    """
    if not manual:
        return job
    return replace(
        job,
        triggers=tuple(t for t in job.triggers if t not in _STARTERS),
        invocations=tuple(
            replace(invocation, when=tuple(t for t in invocation.when if t not in _STARTERS))
            for invocation in job.invocations
        ),
        schedule=None,
        after=None,
    )


def generated_by(pipeline: "Pipeline") -> str:
    """Which Datadouble wrote the jobs, for headers, with the release they pin if it differs."""
    if pipeline.generator is None:
        return f"Datadouble {pipeline.version}"
    return f"Datadouble {pipeline.generator}, pinning release {pipeline.version}"


def manual_note(pipeline: "Pipeline", comment: str) -> str:
    """Comment lines saying why ``--manual`` jobs have no triggers; nothing otherwise.

    Adapters add them to their generated files' headers, after a line of
    ``comment`` alone.
    """
    if not pipeline.manual:
        return ""
    lines = [comment, *(f"{comment} {line}" for line in textwrap.wrap(MANUAL_NOTE, 76))]
    return "".join(f"{line}\n" for line in lines)


def _spec_mounts(options: PipelineOptions) -> tuple[Path, ...]:
    """The host paths every job mounts for a ``mounted`` spec source, checked for the agent.

    On a Docker agent the spec's directory is a path on the runner, mounted
    like any other. On Kubernetes it is a ConfigMap the pod mounts, which
    ``claim_mount`` must not see, since it is not on the work claim; a
    ConfigMap holds files in one directory, so the spec's files must all be
    directly in it.
    """
    source = options.spec_source
    if not isinstance(source, MountedSource):
        return ()
    mounted = source.mounted
    match options.agent:
        case Agent.DOCKER:
            if mounted.config_map is not None:
                message = (
                    "a ConfigMap applies only to kubernetes agents; on a docker agent the spec's"
                    f" directory {mounted.path} is a path on the runner, mounted into the job"
                )
                raise CiError(message)
            return (Path(mounted.path),)
        case Agent.KUBERNETES:
            if mounted.config_map is None:
                message = (
                    f"on kubernetes agents a mounted spec directory comes from a ConfigMap; name"
                    f" the ConfigMap that holds {mounted.path}'s files"
                )
                raise CiError(message)
            nested = [path for path, _ in options.spec_files if "/" in path]
            if nested:
                message = (
                    f"a ConfigMap holds files in one directory, but the spec reads"
                    f" {', '.join(nested)} from a subdirectory; keep its files beside it"
                )
                raise CiError(message)
            return ()
        case _:
            assert_never(options.agent)


def _distinct_credential(source: SpecSource, jobs: tuple[Job, ...]) -> None:
    """Refuse a ``git`` credential named like a secret the jobs read from the environment.

    The two are different kinds of secret on some systems (a Jenkins
    credential that clones, and a Secret text one), so one name can't be both.
    """
    if not isinstance(source, GitSource):
        return
    if any(source.git.credential in job.environment for job in jobs):
        message = (
            f"the spec source's credential {source.git.credential} has the name of a secret the"
            " jobs read from the environment; give the clone's credential its own name"
        )
        raise CiError(message)


_UNQUOTABLE = re.compile(r"""[\s'"`\\]""")


def _library_remote(options: PipelineOptions) -> str | None:
    """The mirror's Git URL, checked: one word, without quotes or backslashes."""
    remote = options.library_remote
    if remote is not None and (not remote or _UNQUOTABLE.search(remote)):
        message = (
            "the library's remote is a Git URL, without spaces, quotes or backslashes;"
            f" {remote!r} is not one"
        )
        raise CiError(message)
    return remote


def _service_account(options: PipelineOptions) -> str | None:
    """The service account the pods run as, checked: a Kubernetes object name, for pods."""
    account = options.service_account
    if account is None:
        return None
    if options.agent is not Agent.KUBERNETES:
        message = "a service account applies only to kubernetes agents"
        raise CiError(message)
    if len(account) > _OBJECT_NAME_LENGTH or not _OBJECT_NAME.fullmatch(account):
        message = (
            "a service account has a Kubernetes object name: lower-case letters, digits,"
            f" `-` and `.`, at most {_OBJECT_NAME_LENGTH} characters; {account!r} is not one"
        )
        raise CiError(message)
    return account


def _docker(options: PipelineOptions) -> tuple[str | None, str | None]:
    """The Docker command and socket to write into the configuration, checked."""
    docker = options.docker
    if docker is not None and (not docker or _SPACE.search(docker) or docker.startswith("~")):
        message = (
            "the Docker command is one program, a name or an absolute path, without arguments or ~"
        )
        raise CiError(message)
    socket = options.docker_socket
    if socket is not None and (not socket.is_absolute() or ":" in str(socket)):
        message = "the Docker socket must be an absolute path without `:`"
        raise CiError(message)
    return options.docker, None if socket is None else str(socket)


def _host_directory(path: str) -> str:
    """``path`` as a normal absolute directory other than /, which Docker can bind."""
    normal = posixpath.normpath(path) if path.startswith("/") else ""
    if (
        normal in {"", "/"}
        or ".." in PurePosixPath(path).parts
        or ":" in path
        or _UNQUOTABLE.search(path)
    ):
        message = (
            f"a host path mapping joins two absolute directories other than /, without `..`,"
            f" `:`, spaces, quotes or backslashes; {path!r} is not one"
        )
        raise CiError(message)
    return "/" + normal.lstrip("/")


def _host_paths(
    spec: Spec, options: PipelineOptions, side: Side, jobs: tuple[Job, ...]
) -> tuple[HostPath, ...]:
    """The ``--host-path`` mappings, checked against the agent, each other and the jobs.

    Only a Docker agent binds host paths; a Kubernetes pod mounts its claims at
    the spec's paths. A job that starts engines on the ``docker`` runtime hands
    them its own paths, which they bind from the host by those paths, so a
    mapping may not cover them. A mapping that covers none of the jobs' paths
    is a mistake.
    """
    if not options.host_paths:
        return ()
    if options.agent is not Agent.DOCKER:
        message = (
            "host path mappings apply only to docker agents; a Kubernetes pod mounts its"
            " claims at the spec's paths"
        )
        raise CiError(message)
    mappings = tuple(
        HostPath(_host_directory(container), _host_directory(host))
        for container, host in options.host_paths
    )
    for mapping in mappings:
        for other in mappings:
            if other is not mapping and PurePosixPath(mapping.container).is_relative_to(
                other.container
            ):
                message = (
                    f"the host path mappings for {other.container} and {mapping.container}"
                    " overlap; map each directory once"
                )
                raise CiError(message)
        if not any(mapping.source(path) for job in jobs for path in job.mounts):
            mounted = sorted({path for job in jobs for path in job.mounts})
            message = (
                f"no path these jobs mount is under {mapping.container}, so its host path"
                f" mapping does nothing; they mount {', '.join(mounted) or 'nothing'}"
            )
            raise CiError(message)
    engines = spec.runtime is not None and "docker" in spec.runtime
    starting = [job for job in jobs if engines and "runtime" in sections(job.kind, side)]
    mapped = {
        job.kind: [path for path in job.mounts if any(m.source(path) for m in mappings)]
        for job in starting
    }
    refused = {kind: paths for kind, paths in mapped.items() if paths}
    if refused:
        kind, paths = next(iter(refused.items()))
        message = (
            f"{kind} starts engine containers on the docker runtime, which bind its paths"
            f" from the host at the same paths, so {', '.join(paths)} cannot come from"
            " elsewhere on the host; generate it without the mapping"
        )
        raise CiError(message)
    return mappings


def binds(pipeline: Pipeline, job: Job) -> tuple[str, ...]:
    """The job's mounts as a Docker agent's step takes them.

    A path under a host path mapping is ``HOST:PATH``, bound from ``HOST`` on
    the runner at ``PATH`` in the job; any other path is itself, bound at the
    same path.
    """
    result: list[str] = []
    for path in job.mounts:
        source = next(
            (found for m in pipeline.host_paths if (found := m.source(path)) is not None), None
        )
        result.append(path if source is None else f"{source}:{path}")
    return tuple(result)


def pipeline(spec: Spec, options: PipelineOptions) -> Pipeline:
    """The jobs to generate for one side of the boundary, decided here for every system."""
    side = side_of(options.kinds, options.side)
    chosen = frozenset(options.kinds)
    docker, docker_socket = _docker(options)
    if options.agent is Agent.KUBERNETES and (docker is not None or docker_socket is not None):
        message = (
            "on Kubernetes every job is a pod that runs the Datadouble image itself, without"
            " Docker; leave out the Docker command and socket"
        )
        raise CiError(message)
    if side is Side.PRODUCTION and not options.runner:
        message = (
            "build, promote and lock run only inside the production boundary; name the"
            " runner they run on (decision 19)"
        )
        raise CiError(message)
    extra: list[Path] = []
    if JobKind.BUILD in chosen:
        if options.work is None or not options.work.is_absolute():
            message = (
                "build needs a work directory: an absolute path in production scratch space,"
                " kept between runs so a retried build resumes"
            )
            raise CiError(message)
        extra.append(options.work)
    # Production's prune removes old generations from the work directory it is given.
    pruned = (
        options.work
        if side is Side.PRODUCTION and options.work is not None and options.work.is_absolute()
        else None
    )
    if JobKind.PROMOTE in chosen and spec.promote is None:
        message = "promote needs the spec's `promote` section"
        raise CiError(message)
    if JobKind.FETCH in chosen and spec.fetch is None:
        message = "fetch needs the spec's `fetch` section"
        raise CiError(message)
    shared = _spec_mounts(options)
    records = _records(spec, side, options.work)
    context = _Context(
        options.spec_path, spec, side, chosen, None if pruned is None else str(pruned)
    )
    jobs = tuple(
        replace(
            _manual(_recording(_JOBS[kind](context), spec, records), manual=options.manual),
            mounts=host_paths(
                spec,
                kind,
                side,
                (
                    *(extra if kind is JobKind.BUILD else ()),
                    *((pruned,) if kind is JobKind.PRUNE and pruned is not None else ()),
                    *(() if records is None else (records,)),
                    *shared,
                ),
                options.remote,
            ),
            environment=tuple(
                sorted(
                    {*secret_names(spec, kind, side), *_implicit(spec, kind), *options.environment}
                )
            ),
        )
        for kind in JobKind
        if kind in chosen
    )
    _distinct_credential(options.spec_source, jobs)
    mappings = _host_paths(spec, options, side, jobs)
    return Pipeline(
        spec=options.spec_path,
        name=spec.name,
        side=side,
        jobs=jobs,
        runner=options.runner,
        image=options.image,
        version=options.version,
        user=options.owner,
        identity_token=(
            JobKind.BUILD in chosen and spec.signing is not None and spec.signing.cosign.keyless
        ),
        spec_files=options.spec_files,
        lock_text=options.lock_text,
        notify=spec.notify,
        docker=docker,
        docker_socket=docker_socket,
        agent=options.agent,
        cloud=options.cloud,
        service_account=_service_account(options),
        runtime=spec.runtime,
        spec_source=options.spec_source,
        manual=options.manual,
        library_remote=_library_remote(options),
        generator=options.generator,
        host_paths=mappings,
    )


RECORDS = ".datadouble-notify"
"""The directory, in the work directory or staging, where jobs record their last outcomes."""


def _records(spec: Spec, side: Side, work: Path | None) -> Path | None:
    """Where the side's jobs record their outcomes, when a webhook hears of recoveries.

    The production side records in the work directory, and the other side in
    staging (decision 142): each job's own side, kept between runs.
    """
    if spec.notify is None or not spec.notify.recovers:
        return None
    if side is Side.PRODUCTION:
        if work is None or not work.is_absolute():
            message = (
                "notify's recovery webhooks need each job's last outcome, which production jobs"
                " record in the work directory: give the work directory as an absolute path"
            )
            raise CiError(message)
        return work
    if spec.fetch is None:
        message = (
            "notify's recovery webhooks need each job's last outcome, which non-production"
            " jobs record in staging: add the spec's `fetch` section"
        )
        raise CiError(message)
    return spec.fetch.staging


def _recording(job: Job, spec: Spec, records: Path | None) -> Job:
    """The job with each command line naming its record file after the command, if it keeps one.

    A job with several command lines keeps a record for each, since each
    notifies on its own.
    """
    if records is None:
        return job
    several = len(job.invocations) > 1
    return replace(
        job,
        invocations=tuple(
            replace(
                invocation,
                arguments=(
                    invocation.arguments[0],
                    "--ci-record",
                    str(
                        records
                        / RECORDS
                        / f"{spec.name}.{job.kind}{f'.{index}' if several else ''}.json"
                    ),
                    *invocation.arguments[1:],
                ),
            )
            for index, invocation in enumerate(job.invocations, start=1)
        ),
    )


CLAIM = "datadouble"
"""The PersistentVolumeClaim, in each side's namespace, that its pods share."""
DEFAULT_MOUNT = "/srv/datadouble"
"""Where the work claim is mounted when the spec names no path."""
_OBJECT_NAME = re.compile(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?")
_OBJECT_NAME_LENGTH = 253
_POD_PATHS = ("/workspace", "/home/jenkins", "/etc/datadouble-boundary")
"""What a job's pod already has at fixed paths on some system: the Argo CD chart's
workspace and spec, the Jenkins agent's workspace, and the boundary mark."""


@dataclass(frozen=True, slots=True)
class Claim:
    """Another PersistentVolumeClaim the jobs' pods mount, and where."""

    name: str
    mount: str


def _claim(item: JsonValue, work: JsonValue) -> Claim:
    """One entry of ``runtime.kubernetes.claims``, checked."""
    where = "each of the spec's runtime.kubernetes.claims"
    if not isinstance(item, dict) or set(item) != {"claim", "mount"}:
        message = f"{where} needs a claim and a mount, and nothing else"
        raise CiError(message)
    name, mount = item["claim"], item["mount"]
    if (
        not isinstance(name, str)
        or len(name) > _OBJECT_NAME_LENGTH
        or not _OBJECT_NAME.fullmatch(name)
    ):
        message = f"{where} names a claim as a Kubernetes object name; {name!r} is not one"
        raise CiError(message)
    if name in (CLAIM, work):
        message = f"{name} is the work claim; runtime.kubernetes.claims lists the others"
        raise CiError(message)
    normal = (
        "/" + posixpath.normpath(mount).lstrip("/")
        if isinstance(mount, str)
        and mount.startswith("/")
        and ".." not in PurePosixPath(mount).parts
        else ""
    )
    if not _HOST_PATH.fullmatch(normal) or normal == "/":
        message = (
            f"the claim {name} must be mounted at an absolute directory other than /, without"
            " `..`, spaces, `:` or globs"
        )
        raise CiError(message)
    taken = [
        path
        for path in _POD_PATHS
        if PurePosixPath(normal).is_relative_to(path) or PurePosixPath(path).is_relative_to(normal)
    ]
    if taken:
        message = (
            f"the claim {name} is mounted at {normal}, which a job's pod already uses for"
            f" {taken[0]}; mount it elsewhere"
        )
        raise CiError(message)
    return Claim(name, normal)


def other_claims(pipeline: Pipeline) -> tuple[Claim, ...]:
    """The claims the jobs' pods mount besides the work claim: ``runtime.kubernetes.claims``.

    They hold paths no engine reads or writes, such as ``promote``'s export
    directory, which can then be shared with a web server that never sees the
    work directory. Engine pods mount only the work claim.
    """
    settings = (pipeline.runtime or {}).get("kubernetes")
    if not isinstance(settings, dict) or settings.get("claims") is None:
        return ()
    listed = settings["claims"]
    if not isinstance(listed, list):
        message = "the spec's runtime.kubernetes.claims is a list of claims and their mounts"
        raise CiError(message)
    claims = tuple(_claim(item, settings.get("claim")) for item in listed)
    mounted = pipeline.mounted()
    for claim in claims:
        if mounted is not None and (
            PurePosixPath(claim.mount).is_relative_to(mounted.path)
            or mounted.path.is_relative_to(claim.mount)
        ):
            message = (
                f"the claim {claim.name} is mounted at {claim.mount}, which overlaps the spec's"
                f" directory {mounted.path}; mount it elsewhere"
            )
            raise CiError(message)
    names = [claim.name for claim in claims]
    if len(set(names)) != len(names):
        message = "the spec's runtime.kubernetes.claims names a claim more than once"
        raise CiError(message)
    for claim in claims:
        for other in claims:
            if other is not claim and PurePosixPath(claim.mount).is_relative_to(other.mount):
                message = (
                    f"the claims {other.name} and {claim.name} are mounted one inside the other"
                )
                raise CiError(message)
    return claims


def _holder(claims: tuple[Claim, ...], path: str) -> Claim | None:
    """The other claim ``path`` is on, if it is on one."""
    return next((c for c in claims if PurePosixPath(path).is_relative_to(c.mount)), None)


def placement(pipeline: Pipeline) -> Placement:
    """Which nodes the side's pods run on: the ``kubernetes`` runtime's placement, checked.

    Every pod a Kubernetes system's jobs define carries it, as the runtime's
    engine pods do, whether or not the job starts engines: a node pool's taint
    or network access holds for Datadouble's own pod too. Without a
    ``kubernetes`` runtime, pods run wherever the cluster puts them.
    """
    settings = (pipeline.runtime or {}).get("kubernetes")
    if not isinstance(settings, dict):
        return Placement()
    chosen = {name: settings[name] for name in PLACEMENT_FIELDS if name in settings}
    try:
        return parse_settings(Placement, chosen, "the spec's runtime.kubernetes")
    except SettingsError as error:
        raise CiError(str(error)) from None


def runtime_namespace(pipeline: Pipeline, namespace: str) -> None:
    """Refuse a ``kubernetes`` runtime that starts a side's engine pods in another namespace.

    Engine pods mount the side's claim, which lives in the side's namespace
    (``--runner``). Left out, the runtime's namespace is the one Datadouble's
    own pod runs in, which is that side's, so one spec serves both sides; set,
    it must be this side's for jobs that start engines.
    """
    settings = (pipeline.runtime or {}).get("kubernetes")
    if not isinstance(settings, dict):
        return
    named = settings.get("namespace")
    starting = any("runtime" in sections(job.kind, pipeline.side) for job in pipeline.jobs)
    if starting and named is not None and named != namespace:
        message = (
            f"the spec's runtime.kubernetes.namespace is {named}, but the {pipeline.side}"
            f" side's pods run in {namespace} (--runner), whose claim the engine pods mount;"
            " leave the namespace out, so engine pods start in each side's own namespace"
        )
        raise CiError(message)


def claim_mount(pipeline: Pipeline, mount: str | None = None) -> str:
    """The directory of the work claim, which every path the jobs mount is on but the others'.

    On Kubernetes, Datadouble's pod and the engine pods share files through one
    claim, mounted at the same path in each, so every path the spec names must
    be under its mount: ``mount`` when the spec's runtime names it, otherwise
    the paths' common directory. The exceptions are paths on the other claims
    the spec's runtime lists (:func:`other_claims`), which only the jobs' own
    pods mount, so no job that starts engines may name one.
    """
    others = other_claims(pipeline)
    for job in pipeline.jobs:
        if "runtime" not in sections(job.kind, pipeline.side):
            continue
        elsewhere = [
            f"{path} ({claim.name})" for path in job.mounts if (claim := _holder(others, path))
        ]
        if elsewhere:
            message = (
                f"{job.kind} starts engine pods, which mount only the work claim, but these of"
                f" its paths are on other claims: {', '.join(elsewhere)}"
            )
            raise CiError(message)
    paths = sorted(
        {path for job in pipeline.jobs for path in job.mounts if _holder(others, path) is None}
    )
    if mount is not None:
        outside = [path for path in paths if not PurePosixPath(path).is_relative_to(mount)]
        if outside:
            message = (
                "on Kubernetes every path the spec names lives on the work claim, mounted at"
                f" {mount}, or on a claim runtime.kubernetes.claims lists; these are on"
                f" neither: {', '.join(outside)}"
            )
            raise CiError(message)
        work = mount
    elif not paths:
        work = DEFAULT_MOUNT
    else:
        work = posixpath.commonpath(paths)
        if work == "/":
            message = (
                "on Kubernetes every path the spec names lives on one PersistentVolumeClaim,"
                " or on a claim runtime.kubernetes.claims lists, so the others must share a"
                f" directory; these do not: {', '.join(paths)}"
            )
            raise CiError(message)
    for claim in others:
        if PurePosixPath(claim.mount).is_relative_to(work) or PurePosixPath(work).is_relative_to(
            claim.mount
        ):
            message = (
                f"the claim {claim.name} is mounted at {claim.mount}, which overlaps the work"
                f" claim's {work}; mount it apart"
            )
            raise CiError(message)
    return work


def job_claims(pipeline: Pipeline, job: Job) -> tuple[Claim, ...]:
    """The other claims a job's pod mounts: those its own paths are on.

    One spec serves both sides, and a claim such as production's export
    exists only on the side that uses it, so a job mounts no claim it has no
    path on.
    """
    return tuple(
        claim
        for claim in other_claims(pipeline)
        if any(_holder((claim,), path) for path in job.mounts)
    )


def side_claims(pipeline: Pipeline) -> tuple[Claim, ...]:
    """The other claims any of the side's jobs mount, in the spec's order."""
    used = {claim for job in pipeline.jobs for claim in job_claims(pipeline, job)}
    return tuple(claim for claim in other_claims(pipeline) if claim in used)


def other_claim_steps(pipeline: Pipeline, namespace: str) -> tuple[str, ...]:
    """The setup steps for the other claims the side's jobs mount, for Kubernetes systems."""
    return tuple(
        f"in {namespace}, create the PersistentVolumeClaim {claim.name}, holding {claim.mount},"
        f" owned by {pipeline.user}; the pods of the jobs with paths on it mount it, and engine"
        " pods never do"
        for claim in side_claims(pipeline)
    )


def config_map_step(pipeline: Pipeline, namespace: str) -> tuple[str, ...]:
    """The setup step for a ``mounted`` spec source's ConfigMap, for Kubernetes systems."""
    mounted = pipeline.mounted()
    if mounted is None or mounted.config_map is None:
        return ()
    name = PurePosixPath(pipeline.spec).name
    step = (
        f"in {namespace}, keep the ConfigMap {mounted.config_map} holding the spec's directory,"
        f" one key per file name: {name}, the specs it extends and its lock; the pods mount it"
        f" read-only at {mounted.path}"
    )
    return (step,)
