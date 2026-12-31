# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The command-line interface.

The CLI only builds JSON requests for :mod:`datadouble.api`. ``--dry-run``
prints the request it would send, and ``datadouble api`` reads a request from
standard input, so anything the CLI can do is also available as JSON.

A request that names its CI system (``--ci``, or ``ci`` in JSON) has its
resolved secrets masked in the system's logs while it runs, and its response
reported to the system afterwards: outputs, a summary and the outcome, in
the system's own form, with the exit code the system expects.
"""

import argparse
import json
import os
import signal
import sys
import threading
from collections.abc import Callable, Sequence
from types import FrameType
from typing import NoReturn, TextIO, assert_never, override

import yaml
from pydantic import JsonValue

from datadouble import api
from datadouble.catalog import describe_changes
from datadouble.ci import Agent, JobKind, Side, SpecSourceKind, masking
from datadouble.outcome import ExitCode
from datadouble.prune import PruneTarget
from datadouble.registry import RegistryError, installed
from datadouble.replicate import Copy
from datadouble.run import Stage
from datadouble.spec import (
    ImageFormat,
    ObjectLevel,
    SelectorKind,
    Strategy,
    StrictKind,
    StrictLevel,
)
from datadouble.strict import Match


class _Arguments(argparse.Namespace):
    """Typed view of the parsed command line."""

    command: str
    ci_command: str
    refine_command: str
    json: bool
    dry_run: bool
    ci: str | None
    ci_directory: str | None
    ci_job: str | None
    ci_record: str | None
    spec: str | None
    lock: str | None
    strict: list[tuple[str, str]] | None
    strategy: str | None
    formats: list[str] | None
    stages: list[str]
    work: str | None
    resume: str | None
    groups: list[str] | None
    generation: str | None
    owner: str | None
    all_at_once: bool
    no_announce: bool
    copy_ids: list[str]
    model: str
    datamodel: str
    output: str | None
    expired: bool
    target: str
    report_only: bool
    retry_key: str | None
    quiet: bool
    system: str
    jobs: list[list[str]]
    runner: str | None
    side: str | None
    image: str | None
    release: str | None
    environment: list[str] | None
    docker: str | None
    docker_socket: str | None
    agent: str | None
    cloud: str | None
    service_account: str | None
    spec_source: str | None
    spec_dir: str | None
    spec_config_map: str | None
    spec_repository: str | None
    spec_ref: str | None
    spec_credential: str | None
    manual: bool
    library_remote: str | None
    host_paths: list[tuple[str, str]] | None
    level: str | None
    acknowledge_destination: str | None
    sample_rows: int | None
    sample_values: int | None
    timeout: int | None
    windows: list[int] | None
    state: str
    pipeline: str | None
    table_parts: int | None
    specs: str | None
    listen: str | None
    workers: int | None
    queue: int | None
    survey: str


class UsageError(Exception):
    """Command-line options that cannot be put together into a request."""


def _stages(text: str) -> list[str]:
    names = [part.strip() for part in text.split(",") if part.strip()]
    known = {stage.value for stage in Stage}
    unknown = [name for name in names if name not in known]
    if unknown or not names:
        message = f"stages are a comma-separated list of: {', '.join(Stage)}"
        raise argparse.ArgumentTypeError(message)
    return names


class CommandParser(argparse.ArgumentParser):
    """An argument parser that lists its arguments, for the CLI reference."""

    @property
    def arguments(self) -> list[argparse.Action]:
        """Every argument, in the order added, groups' and sub-commands' included."""
        return list(self._actions)

    @property
    def commands(self) -> dict[str, "CommandParser"]:
        """The sub-commands added with :meth:`command`, in order."""
        found: dict[str, CommandParser] = self.__dict__.setdefault("_commands", {})
        return found


type _Add = Callable[[str, str], CommandParser]

_JOB_COMMANDS = frozenset(
    {
        api.Command.RUN,
        api.Command.PROMOTE,
        api.Command.LOCK,
        api.Command.FETCH,
        api.Command.REPLICATE,
        api.Command.RELEASE,
        api.Command.PRUNE,
        api.Command.ACTIVATE,
    }
)
"""The commands generated jobs run, which keep a record of their outcome when told to."""


def _jobs(text: str) -> list[str]:
    names = [part.strip() for part in text.split(",") if part.strip()]
    known = {job.value for job in JobKind}
    if not names or any(name not in known for name in names):
        message = f"jobs are a comma-separated list of: {', '.join(JobKind)}"
        raise argparse.ArgumentTypeError(message)
    return names


def _host_path(text: str) -> tuple[str, str]:
    container, equals, host = text.partition("=")
    if not equals or not container.startswith("/") or not host.startswith("/"):
        message = "a host path mapping is PATH=HOST, two absolute directories"
        raise argparse.ArgumentTypeError(message)
    return container, host


def _windows(text: str) -> list[int]:
    try:
        days = [int(part) for part in text.split(",") if part.strip()]
    except ValueError:
        days = []
    if not days or any(day < 1 for day in days):
        message = "windows are a comma-separated list of days, such as 7,30,90,365"
        raise argparse.ArgumentTypeError(message)
    return days


def _refine_parsers(add: _Add) -> None:
    refine = add("refine", "hold a pipeline's survey and refine it with people and agents")
    actions = refine.add_subparsers(dest="refine_command", required=True, metavar="ACTION")
    summary = "serve a refine session's HTTP API on a survey, until a person closes the session"
    serving = actions.add_parser("serve", help=summary, description=summary)
    refine.commands["serve"] = serving
    _session_arguments(serving)
    summary = "start a refine session from a committed survey, then serve it as serve does"
    opening = actions.add_parser("open", help=summary, description=summary)
    refine.commands["open"] = opening
    opening.add_argument(
        "--survey",
        required=True,
        metavar="DIR",
        help="the committed survey's directory, such as crm.survey, which holds its"
        " events.jsonl. Its log starts the state directory; a state directory whose survey"
        " continues it carries on instead, and one whose survey disagrees is refused",
    )
    _session_arguments(opening)
    summary = (
        "fetch a refine session's survey, and write it and the specs it renders into a directory"
    )
    pulling = actions.add_parser("pull", help=summary, description=summary)
    refine.commands["pull"] = pulling
    _client_arguments(pulling)
    pulling.add_argument(
        "--pipeline",
        help="the pipeline whose survey the session must hold; a session holding another is"
        " refused. Without it, a directory that holds other pipelines' surveys and none of"
        " the session's is refused",
    )
    pulling.add_argument(
        "--to",
        metavar="DIR",
        help="the directory to write <pipeline>.survey/ and the rendered specs into, usually"
        " the checkout that holds the pipeline's specs (default: the current directory)",
    )
    pulling.add_argument(
        "--close",
        metavar="REASONING",
        help="close the session with this reasoning, and pull the survey as it closed",
    )
    summary = (
        "serve an MCP server on standard input and output whose tools call a refine session's"
        " API, for an agent to drive the session with its own token"
    )
    serving_mcp = actions.add_parser("mcp", help=summary, description=summary)
    refine.commands["mcp"] = serving_mcp
    _client_arguments(serving_mcp)
    serving_mcp.add_argument(
        "--allow-rows",
        action="store_true",
        default=None,
        help="approve of this client's model seeing real rows, where an owner lets the agent"
        " read them; without it, the server asks you through the client",
    )


def _client_arguments(client: argparse.ArgumentParser) -> None:
    client.add_argument(
        "--url",
        help="the session's URL, such as http://127.0.0.1:8750 (default: the"
        " DATADOUBLE_REFINE_URL environment variable)",
    )
    client.add_argument(
        "--token",
        help="the token to call the session with (default: the DATADOUBLE_REFINE_TOKEN"
        " environment variable)",
    )
    client.add_argument(
        "--fingerprint",
        metavar="SHA256",
        help="the SHA-256 fingerprint of the session's TLS certificate, as the session printed"
        " it, to trust that certificate and only it, such as a self-signed one (default: the"
        " DATADOUBLE_REFINE_FINGERPRINT environment variable)",
    )


def _session_arguments(serving: argparse.ArgumentParser) -> None:
    serving.add_argument(
        "--state",
        required=True,
        metavar="DIR",
        help="the session's state directory, which holds the survey's events.jsonl and the"
        " session's lock. Serving it again after a stop carries the session on",
    )
    serving.add_argument(
        "--pipeline",
        help="the pipeline, to start a survey in a state directory that has none; it must"
        " match an existing survey's",
    )
    serving.add_argument(
        "--table-parts",
        type=int,
        metavar="N",
        help="how many parts the pipeline's specs name a table with, to start a survey: 1 for"
        " bare names within the one database or schema a source connects to, 2 for"
        " database.table, and so on",
    )
    serving.add_argument(
        "--spec",
        help="one of the pipeline's specs, whose sources and judge model answer inquiries."
        " Without it, the session takes no inquiries. Without --specs, drift reads the spec"
        " files beside it. A new survey reads its sources' catalog, adopts the spec files,"
        " and runs a judge pass over the columns they give no rule",
    )
    serving.add_argument(
        "--specs",
        metavar="DIR",
        help="the directory of the pipeline's spec files, named <pipeline>-<size>.yml. Each"
        " time a session opens, it proposes every owned setting they hold that the survey"
        " doesn't, as the unknown actor (drift); a new survey with --spec accepts them as its"
        " owner's",
    )
    serving.add_argument(
        "--listen",
        metavar="HOST:PORT",
        help="the address and port to listen on, such as 0.0.0.0:8750; port 0 picks a free"
        " one. Every caller needs a token, on any address (default: 127.0.0.1:8750)",
    )
    serving.add_argument(
        "--tls-cert",
        metavar="PEM",
        help="a certificate to serve TLS with, and --tls-key its key. Without them, a session"
        " listening beyond loopback makes a self-signed certificate in the state directory"
        " and prints its fingerprint",
    )
    serving.add_argument("--tls-key", metavar="PEM", help="the private key of --tls-cert")
    serving.add_argument(
        "--no-tls",
        action="store_true",
        default=None,
        help="serve plain HTTP beyond loopback, with a warning: only behind a tunnel or proxy"
        " that encrypts the connection",
    )
    serving.add_argument(
        "--allow-host",
        dest="allow_hosts",
        action="append",
        metavar="NAME",
        help="another host name clients reach the session by, such as a proxy's or a"
        " tunnel's; a request whose Host the session doesn't answer to is refused. Repeat"
        " for more",
    )
    serving.add_argument(
        "--restart-help",
        metavar="FILE",
        help="a Markdown file with this deployment's own steps to restart the session, which"
        " the web view shows wherever a source's connection variable needs setting",
    )
    serving.add_argument(
        "--new-owner-token",
        action="store_true",
        default=None,
        help="replace the owner's token, revoking the old one, and print the new owner URL",
    )
    serving.add_argument(
        "--allow-real-preview",
        action="store_true",
        default=None,
        help="let the session's owner preview a table's real rows in the web view, each view"
        " recorded in the survey; the owner confirms first that the browser may show personal data",
    )
    serving.add_argument(
        "--allow-agent-rows",
        action="store_true",
        default=None,
        help="let an owner allow a named agent to read real rows of some tables for up to 7 days;"
        " they go to whichever model the agent uses, so use this only when your organization"
        " allows that model to see the data; each read is recorded in the survey",
    )
    serving.add_argument(
        "--oidc",
        metavar="FILE",
        help="a sign-in file that lets people sign in through the organization's OpenID"
        " Connect provider: its issuer, the client id, the environment variable holding the"
        " client secret, and who may sign in, with their actors and roles",
    )
    serving.add_argument(
        "--owner",
        help="the person starting the session, as a login or address (default: the"
        " operating-system user)",
    )
    serving.add_argument(
        "--workers",
        type=int,
        metavar="N",
        help="inquiries that run at once (default: 2)",
    )
    serving.add_argument(
        "--queue",
        type=int,
        metavar="N",
        help="inquiries that may wait for a worker; asking for more answers 429 (default: 100)",
    )
    serving.add_argument(
        "--timeout",
        type=int,
        metavar="SECONDS",
        help="how long each profiling query of an inquiry may run (default: 30)",
    )


def _refine_serve_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {"state": arguments.state}
    names = (
        "pipeline",
        "table_parts",
        "spec",
        "specs",
        "listen",
        "tls_cert",
        "tls_key",
        "no_tls",
        "new_owner_token",
        "allow_hosts",
        "allow_real_preview",
        "allow_agent_rows",
        "restart_help",
        "owner",
        "oidc",
        "workers",
        "queue",
        "timeout",
    )
    return _set(fields, arguments, *names)


def _refine_open_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return {"survey": arguments.survey, **_refine_serve_fields(arguments)}


def _refine_pull_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return _set({}, arguments, "url", "token", "fingerprint", "pipeline", "to", "close")


def _refine_mcp_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return _set({}, arguments, "url", "token", "fingerprint", "allow_rows")


def _survey_parser(add: _Add) -> None:
    found = add(
        api.Command.SURVEY,
        "profile a pipeline's source, start its survey with what was found, and render its specs",
    )
    found.add_argument(
        "--spec",
        required=True,
        help="one of the pipeline's specs, whose sources are profiled. A new size that extends"
        " no other starts from its text",
    )
    found.add_argument(
        "--state",
        required=True,
        metavar="DIR",
        help="the new survey's state directory, which must hold no survey yet",
    )
    found.add_argument(
        "--pipeline",
        required=True,
        help="the pipeline the survey describes; its specs are named <pipeline>-<size>.yml",
    )
    found.add_argument(
        "--specs",
        metavar="DIR",
        help="the directory of the pipeline's spec files, which drift reads and the rendered"
        " specs are written to (default: the spec's directory)",
    )
    found.add_argument(
        "--owner",
        help="the person running the survey, as a login or address (default: the"
        " operating-system user)",
    )
    found.add_argument(
        "--sample-rows",
        type=int,
        metavar="N",
        help="rows sampled per table, and values checked per inferred reference (default: 1000)",
    )
    found.add_argument(
        "--timeout",
        type=int,
        metavar="SECONDS",
        help="how long each profiling query may run before the survey moves on without it"
        " (default: 30)",
    )
    found.add_argument(
        "--windows",
        type=_windows,
        metavar="DAYS",
        help="the time windows to count rows and render sizes for, comma-separated"
        " (default: 7,30,90,365)",
    )
    found.add_argument(
        "--quiet",
        action="store_true",
        help="write no progress lines to standard error while the survey works",
    )


def _survey_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {
        "spec": arguments.spec,
        "state": arguments.state,
        "pipeline": arguments.pipeline,
    }
    fields["progress"] = not arguments.quiet
    if arguments.windows:
        fields["windows"] = list[JsonValue](arguments.windows)
    return _set(fields, arguments, "specs", "owner", "sample_rows", "timeout")


def _spec_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--spec", required=True, help="the spec file, in YAML or JSON")
    parser.add_argument(
        "--lock",
        help="the catalog lock file (default: the spec's path with the suffix .lock, such as"
        " shop.lock for shop.yml)",
    )


def _strict_setting(text: str) -> tuple[str, str]:
    kind, _, level = text.partition("=")
    kinds = {k.value for k in StrictKind}
    levels = {lv.value for lv in (StrictLevel if kind == StrictKind.DATA else ObjectLevel)}
    if kind not in kinds or level not in levels:
        message = (
            f"give KIND=LEVEL: data=off|tables|columns, or one of "
            f"{', '.join(k.value for k in StrictKind if k is not StrictKind.DATA)}=off|warn|fail"
        )
        raise argparse.ArgumentTypeError(message)
    return kind, level


def _override_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--strict",
        metavar="KIND=LEVEL",
        type=_strict_setting,
        action="append",
        help=(
            "override strict mode's level for one kind, such as data=tables or functions=fail"
            " (repeatable)"
        ),
    )
    parser.add_argument(
        "--strategy",
        choices=[s.value for s in Strategy],
        help="override the spec's subset strategy",
    )
    parser.add_argument(
        "--format",
        dest="formats",
        action="append",
        choices=[f.value for f in ImageFormat],
        help="an image format to produce, in place of the spec's package.formats (repeatable)",
    )


def _group_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--spec", required=True, help="the spec file, in YAML or JSON")
    parser.add_argument(
        "--group",
        dest="groups",
        action="append",
        help="an image group to work on (repeatable; default: every group)",
    )


def _operation_parsers(add: _Add) -> None:
    promote = add(api.Command.PROMOTE, "copy verified, signed images to the export stores")
    _group_arguments(promote)
    promote.add_argument(
        "--generation",
        help="the generation to promote, by ID or directory name (default: the newest)",
    )
    fetch = add(api.Command.FETCH, "bring new promoted images into staging")
    _group_arguments(fetch)
    activate = add(
        api.Command.ACTIVATE,
        "point the staging channel at a staged generation, such as an older one to roll back",
    )
    activate.add_argument(
        "generation", help="the staged generation to point the channel at, by ID or directory name"
    )
    _group_arguments(activate)
    replicate = add(
        api.Command.REPLICATE, "fill the pool, or make on-demand copies, and announce them"
    )
    _group_arguments(replicate)
    replicate.add_argument("--owner", help="who on-demand copies are for")
    replicate.add_argument(
        "--all-at-once",
        action="store_true",
        help="replace stale pool copies before refilling the pool",
    )
    replicate.add_argument(
        "--no-announce", action="store_true", help="make copies without announcing them"
    )
    claim = add(api.Command.CLAIM, "take an unclaimed copy from the pool")
    _group_arguments(claim)
    claim.add_argument("--owner", required=True, help="who is taking the copy")
    claim.add_argument(
        "--no-announce", action="store_true", help="claim the copy without announcing it"
    )
    release = add(api.Command.RELEASE, "destroy copies, chosen by ID, owner or expiry")
    release.add_argument(
        "copy_ids", nargs="*", metavar="COPY_ID", help="the IDs of copies to release"
    )
    _group_arguments(release)
    release.add_argument("--owner", help="release every copy this owner has")
    release.add_argument(
        "--expired", action="store_true", help="release every copy past its expiry time"
    )
    announce = add(api.Command.ANNOUNCE, "announce existing copies again")
    _group_arguments(announce)
    announce.add_argument(
        "--owner", help="announce this owner's copies (default: the pool's unclaimed copies)"
    )
    copies = add(api.Command.COPIES, "list copies")
    _group_arguments(copies)
    prune = add(
        api.Command.PRUNE,
        "remove old images and work directories, as the spec's prune settings say",
    )
    prune.add_argument("--spec", required=True, help="the spec file, in YAML or JSON")
    prune.add_argument(
        "--target",
        required=True,
        choices=[target.value for target in PruneTarget],
        help="where to prune: the build's stores, the export stores, staging, or the work"
        " directory's old generations",
    )
    prune.add_argument(
        "--work", help="the build's work directory, for --target work (default: .datadouble)"
    )
    prune.add_argument(
        "--dry-run",
        dest="report_only",
        action="store_true",
        help="report what would be removed, and the space it would recover, without removing it",
    )


def _ci_parsers(add: _Add) -> None:
    ci = add("ci", "work with CI/CD configuration")
    actions = ci.add_subparsers(dest="ci_command", required=True, metavar="ACTION")
    summary = "write CI/CD configuration for a spec's jobs"
    init = actions.add_parser("init", help=summary, description=summary)
    ci.commands["init"] = init
    init.add_argument("--system", required=True, help="the CI/CD system, such as github-actions")
    init.add_argument(
        "--job",
        dest="jobs",
        type=_jobs,
        action="append",
        required=True,
        help=(
            "the jobs to write, comma-separated or repeated, all on one side of the"
            f" boundary: {','.join(JobKind)}"
        ),
    )
    init.add_argument("--spec", required=True, help="the spec file, in YAML or JSON")
    init.add_argument(
        "--runner",
        help="the runner the jobs run on. Jobs on the production side (build, promote, lock,"
        " and prune there) need it, and so does every job on GitLab, Jenkins and Argo CD",
    )
    init.add_argument(
        "--work",
        help="the build's work directory, an absolute path in production scratch space."
        " Build needs it, and so does every production job when notify sends recoveries to a"
        " webhook, since jobs record their last outcome there. Production's prune job removes"
        " old generations from it",
    )
    init.add_argument(
        "--side",
        choices=[side.value for side in Side],
        help="the side of the boundary prune runs on, when prune is the only job",
    )
    init.add_argument("--output", help="the repository root to write into (default: .)")
    init.add_argument("--image", help="the Datadouble image the jobs run (default: the release's)")
    init.add_argument(
        "--release",
        help="the Datadouble release whose action, templates, library or chart the jobs use,"
        " such as 1.2.3 (default: this version; required on a development version, and"
        " then it must be a release whose published pieces match this checkout's; on GitLab,"
        " regenerate with that release before use)",
    )
    init.add_argument(
        "--agent",
        choices=[agent.value for agent in Agent],
        help="where jobs run Datadouble: on a runner with Docker, or in a Kubernetes pod"
        " (default: the system's own)",
    )
    init.add_argument(
        "--cloud",
        help="the Kubernetes cloud that Kubernetes agents start in (default: the system's)",
    )
    init.add_argument(
        "--service-account",
        metavar="NAME",
        help="an existing service account that Kubernetes agents' pods run as, such as one"
        " managed for the side by an administrator; the setup steps then only check its RBAC,"
        " and Argo CD's chart creates none (default: datadouble-<spec>-<side>, created for"
        " the jobs)",
    )
    init.add_argument(
        "--manual",
        action="store_true",
        help="leave out every schedule and follow-on trigger, so only a person starts the jobs"
        " (or a request, for on-demand copies): for trying a branch's jobs beside the real"
        " ones",
    )
    init.add_argument(
        "--library-remote",
        metavar="URL",
        help="the Git URL of a mirror of Datadouble's repository, holding the release's tag,"
        " that Jenkins loads the shared library from, or Argo CD the chart (default: the"
        " public repository)",
    )
    init.add_argument(
        "--env",
        dest="environment",
        action="append",
        metavar="NAME",
        help="another environment variable that every job passes on (repeatable)",
    )
    init.add_argument(
        "--spec-source",
        choices=[kind.value for kind in SpecSourceKind],
        help="where jobs find the spec's directory (the spec, the specs it extends and its"
        " lock): the CI system's checkout of this repository, a directory already in the job,"
        " or another repository the job clones. --spec is still read here, to check it"
        " (default: checkout)",
    )
    init.add_argument(
        "--spec-dir",
        metavar="DIR",
        help="with --spec-source mounted, the spec's directory: an absolute path in the job;"
        " with git, its directory in the repository (default: the repository's root)",
    )
    init.add_argument(
        "--spec-config-map",
        metavar="NAME",
        help="with --spec-source mounted on Kubernetes agents, the ConfigMap that holds the"
        " spec's directory, which someone else manages",
    )
    init.add_argument(
        "--spec-repository",
        metavar="URL",
        help="with --spec-source git, the repository's URL",
    )
    init.add_argument(
        "--spec-ref",
        metavar="REF",
        help="with --spec-source git, what to check out: a branch by its name, a tag as"
        " refs/tags/<tag>, or a commit by its full SHA",
    )
    init.add_argument(
        "--spec-credential",
        metavar="NAME",
        help="with --spec-source git, the CI system's secret that can read the repository: a"
        " GitHub secret, a GitLab CI/CD variable or a Jenkins credential ID",
    )
    init.add_argument(
        "--docker",
        metavar="COMMAND",
        help="the Docker command that steps run the image with (default: the runner's"
        " DATADOUBLE_DOCKER, or docker)",
    )
    init.add_argument(
        "--docker-socket",
        metavar="PATH",
        help="the Docker daemon's socket on the runner, as an absolute path (default: the"
        " runner's DATADOUBLE_DOCKER_SOCKET, or /var/run/docker.sock)",
    )
    init.add_argument(
        "--host-path",
        dest="host_paths",
        type=_host_path,
        action="append",
        metavar="PATH=HOST",
        help="on docker agents, bind the spec's directory PATH, and every path under it, from"
        " HOST on the runner; jobs still see the spec's paths (repeatable). Not for paths a"
        " job hands to engine containers on the docker runtime",
    )


def build_parser() -> CommandParser:
    """Build the argument parser."""
    parser = CommandParser(
        prog="datadouble",
        description="Realistic, safe copies of production data for development and testing.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the JSON response instead of a summary",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the JSON request instead of running it",
    )
    parser.add_argument(
        "--ci",
        metavar="SYSTEM",
        help="the CI/CD system to report to, such as github-actions. Where the system lets"
        " a job mask values in its log, Datadouble masks the secrets it reads",
    )
    parser.add_argument(
        "--ci-job",
        choices=list(JobKind),
        metavar="JOB",
        help="the generated job this command runs for. It sends notifications as the spec's"
        " `notify` section says",
    )
    parser.add_argument(
        "--ci-directory",
        metavar="DIR",
        help="the directory where the CI/CD adapter writes outputs, for the native step to pick up",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name: str, summary: str) -> CommandParser:
        """A command, with its summary as both its help and its description."""
        child = commands.add_parser(name, help=summary, description=summary)
        parser.commands[name] = child
        if name in _JOB_COMMANDS:
            child.add_argument(
                "--ci-record",
                metavar="FILE",
                help="with --ci-job, the file the generated job records its last outcome in, so"
                " that a success after anything else notifies as a recovery. ci init names it",
            )
        return child

    add(api.Command.VERSION, "show the installed version")
    add(api.Command.SCHEMA, "print the JSON Schema that specs are checked against")
    showing = add(
        api.Command.SPEC,
        "print a spec merged with the specs it extends, and the files it was read from",
    )
    showing.add_argument("--spec", required=True, help="the spec file, in YAML or JSON")
    lock = add(
        api.Command.LOCK,
        "write the catalog lock for a spec, and list what changed since the last one",
    )
    _spec_arguments(lock)
    lock.add_argument(
        "--output",
        help=(
            "a directory to write the new lock (named after the spec, such as shop.lock) and"
            " its changes (changes.txt) to, leaving the current lock as it is"
        ),
    )
    importing = add(
        api.Command.IMPORT_JAILER,
        "translate a Jailer subset into native spec settings, and lock the catalog",
    )
    _spec_arguments(importing)
    importing.add_argument("--model", required=True, help="the Jailer extraction model, a .jm file")
    importing.add_argument("--datamodel", required=True, help="the Jailer data model folder")
    importing.add_argument(
        "--output", required=True, help="the file to write the native subset settings to, as YAML"
    )
    planning = add(api.Command.PLAN, "plan a build without extracting anything")
    _spec_arguments(planning)
    _override_arguments(planning)
    _survey_parser(add)
    run = add(api.Command.RUN, "run build stages, or resume a generation")
    run.add_argument(
        "stages", type=_stages, help=f"the stages to run, comma-separated: {','.join(Stage)}"
    )
    _spec_arguments(run)
    _override_arguments(run)
    run.add_argument("--work", help="the work directory (default: .datadouble)")
    run.add_argument(
        "--quiet",
        action="store_true",
        help="write no progress lines to standard error while the run works",
    )
    resuming = run.add_mutually_exclusive_group()
    resuming.add_argument("--resume", metavar="GENERATION", help="resume this generation")
    resuming.add_argument(
        "--retry-key",
        metavar="KEY",
        help="the CI system's ID for this run. A retry of the run resumes the generation it"
        " started",
    )
    _operation_parsers(add)
    _ci_parsers(add)
    _refine_parsers(add)
    add("api", "read a JSON request from standard input, and run it")
    return parser


def _spec_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {"spec": arguments.spec}
    if arguments.lock:
        fields["lock"] = arguments.lock
    return fields


def _override_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields = _spec_fields(arguments)
    if arguments.strict:
        fields["strict"] = dict[str, JsonValue](arguments.strict)
    if arguments.strategy:
        fields["strategy"] = arguments.strategy
    if arguments.formats:
        fields["formats"] = list(arguments.formats)
    return fields


def _run_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields = _override_fields(arguments)
    fields["stages"] = list(arguments.stages)
    if arguments.work:
        fields["work"] = arguments.work
    fields["progress"] = not arguments.quiet
    return _set(fields, arguments, "resume", "retry_key")


def _group_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {"spec": arguments.spec}
    if arguments.groups:
        fields["groups"] = list(arguments.groups)
    return fields


def _set(fields: dict[str, JsonValue], arguments: _Arguments, *names: str) -> dict[str, JsonValue]:
    """Copy the named arguments that were given into the request."""
    for name in names:
        value: JsonValue = getattr(arguments, name, None)
        if value:
            fields[name] = list(value) if isinstance(value, list) else value
    return fields


def _promote_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return _set(_group_fields(arguments), arguments, "generation")


def _activate_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return _set(_group_fields(arguments), arguments, "generation")


def _replicate_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields = _set(_group_fields(arguments), arguments, "owner", "all_at_once")
    if arguments.no_announce:
        fields["announce"] = False
    return fields


def _claim_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields = _set(_group_fields(arguments), arguments, "owner")
    if arguments.no_announce:
        fields["announce"] = False
    return fields


def _release_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return _set(_group_fields(arguments), arguments, "copy_ids", "owner", "expired")


def _announce_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    return _set(_group_fields(arguments), arguments, "owner")


def _prune_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {"spec": arguments.spec, "target": arguments.target}
    if arguments.work:
        fields["work"] = arguments.work
    if arguments.report_only:
        fields["dry_run"] = True
    return fields


_SPEC_SOURCE_OPTIONS = {
    SpecSourceKind.MOUNTED: {"spec_dir": "path", "spec_config_map": "config_map"},
    SpecSourceKind.GIT: {
        "spec_repository": "url",
        "spec_ref": "ref",
        "spec_dir": "path",
        "spec_credential": "credential",
    },
}
"""Each spec source's options, and the request fields they set."""


def _spec_source(arguments: _Arguments) -> JsonValue:
    kind = SpecSourceKind(arguments.spec_source or SpecSourceKind.CHECKOUT)
    fitting = _SPEC_SOURCE_OPTIONS.get(kind, {})
    every = sorted({name for names in _SPEC_SOURCE_OPTIONS.values() for name in names})
    stray = [n for n in every if n not in fitting and getattr(arguments, n) is not None]
    if stray:
        options = ", ".join("--" + name.replace("_", "-") for name in stray)
        message = f"--spec-source {kind} takes no {options}"
        raise UsageError(message)
    if not fitting:
        return str(kind)
    settings: dict[str, JsonValue] = {
        field: getattr(arguments, name)
        for name, field in fitting.items()
        if getattr(arguments, name) is not None
    }
    return {str(kind): settings}


def _ci_init_fields(arguments: _Arguments) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {
        "system": arguments.system,
        "jobs": list(dict.fromkeys(name for names in arguments.jobs for name in names)),
        "spec": arguments.spec,
    }
    if arguments.spec_source is not None or any(
        getattr(arguments, name) is not None
        for names in _SPEC_SOURCE_OPTIONS.values()
        for name in names
    ):
        fields["spec_source"] = _spec_source(arguments)
    return _set(
        fields,
        arguments,
        "runner",
        "work",
        "side",
        "output",
        "image",
        "release",
        "environment",
        "agent",
        "cloud",
        "service_account",
        "docker",
        "docker_socket",
        "manual",
        "library_remote",
    ) | _host_paths(arguments)


def _host_paths(arguments: _Arguments) -> dict[str, JsonValue]:
    """``--host-path`` as the request's mapping, refusing a directory mapped twice."""
    mapping: dict[str, JsonValue] = {}
    for container, host in arguments.host_paths or ():
        if container in mapping:
            message = f"--host-path maps {container} twice"
            raise UsageError(message)
        mapping[container] = host
    return {"host_paths": mapping} if mapping else {}


_FIELDS: dict[str, Callable[[_Arguments], dict[str, JsonValue]]] = {
    api.Command.VERSION: lambda _: {},
    api.Command.SCHEMA: lambda _: {},
    api.Command.SPEC: lambda arguments: {"spec": arguments.spec},
    api.Command.LOCK: lambda arguments: _set(_spec_fields(arguments), arguments, "output"),
    api.Command.IMPORT_JAILER: lambda arguments: {
        **_spec_fields(arguments),
        "model": arguments.model,
        "datamodel": arguments.datamodel,
        "output": arguments.output,
    },
    api.Command.PLAN: _override_fields,
    api.Command.SURVEY: _survey_fields,
    api.Command.RUN: _run_fields,
    api.Command.PROMOTE: _promote_fields,
    api.Command.FETCH: _group_fields,
    api.Command.ACTIVATE: _activate_fields,
    api.Command.REPLICATE: _replicate_fields,
    api.Command.CLAIM: _claim_fields,
    api.Command.RELEASE: _release_fields,
    api.Command.ANNOUNCE: _announce_fields,
    api.Command.COPIES: _group_fields,
    api.Command.PRUNE: _prune_fields,
    api.Command.CI_INIT: _ci_init_fields,
    api.Command.REFINE_SERVE: _refine_serve_fields,
    api.Command.REFINE_OPEN: _refine_open_fields,
    api.Command.REFINE_PULL: _refine_pull_fields,
    api.Command.REFINE_MCP: _refine_mcp_fields,
}


def build_request(arguments: _Arguments) -> str:
    """Turn parsed command-line arguments into a JSON request.

    The parser only accepts commands listed here, so the lookup cannot miss.
    """
    command = arguments.command
    if command == "ci":
        command = f"ci.{arguments.ci_command}"
    elif command == "refine":
        command = f"refine.{arguments.refine_command}"
    fields = _FIELDS[command](arguments)
    if arguments.ci:
        bridge: dict[str, JsonValue] = {"system": arguments.ci}
        if arguments.ci_directory:
            bridge["directory"] = arguments.ci_directory
        if arguments.ci_job:
            bridge["job"] = arguments.ci_job
        if getattr(arguments, "ci_record", None):
            bridge["record"] = arguments.ci_record
        fields["ci"] = bridge
    return json.dumps({"command": command, **fields})


def _option(location: str) -> str:
    """A problem's location, with the command-line option that sets it, if one does."""
    parts = location.split(".")
    for kind, options in _SPEC_SOURCE_OPTIONS.items():
        for name, field in options.items():
            if parts[:2] == ["spec_source", kind] and parts[-1] == field:
                return f"{location} (--{name.replace('_', '-')})"
    return location


def _error_lines(response: api.ErrorResponse) -> list[str]:
    lines = [f"error: {response.message}"]
    lines.extend(f"  {_option(detail.location)}: {detail.problem}" for detail in response.details)
    if response.strict is not None:
        for finding in response.strict.findings:
            if finding.resolutions:
                lines.append(f"  to resolve {finding.object}:")
                lines.extend(f"    - {way}" for way in finding.resolutions)
    return lines


def _matched(match: Match) -> str:
    """What an ``exclude`` entry left out: a namespace's counts, or each object or requirement."""
    if match.kind is SelectorKind.NAMESPACES:
        return f"{len(match.tables)} tables, {len(match.objects)} objects"
    return ", ".join(str(found) for found in (*match.objects, *match.requirements)) or "nothing"


def _plan_lines(response: api.PlanResponse) -> list[str]:
    planned = response.plan
    excluded = len(planned.excludes.excluded())
    lines = [
        (
            f"plan for {planned.spec}: {len(planned.extracted())} tables, {excluded} excluded, "
            f"strategy {planned.strategy}, as of {planned.as_of.isoformat()}"
        ),
    ]
    lines.extend(f"  image {g.name}: {len(g.tables)} tables" for g in planned.groups)
    lines.extend(
        f"  exclude {match.kind} {match.pattern!r}: {_matched(match)}"
        for match in planned.excludes.exclude
        if match.kind is not SelectorKind.TABLES
    )
    lines.extend(f"  left out with an excluded table: {view}" for view in planned.left_out_views)
    lines.extend(f"warning: {w}" for w in planned.warnings)
    return lines


def _survey_lines(response: api.SurveyResponse) -> list[str]:
    lines = [
        (
            f"survey of {response.pipeline} in {response.state}: {response.facts} facts,"
            f" {response.decisions} decisions accepted (unreviewed), {response.questions}"
            f" questions open, at event {response.seq}"
        ),
    ]
    lines.extend(f"  wrote {path}" for path in response.files)
    lines.extend(f"warning: {item}" for item in response.skipped)
    return lines


def _run_lines(response: api.RunResponse) -> list[str]:
    result = response.result
    lines = [f"generation {result.generation} ({response.outcome}), work in {result.work}"]
    for record in result.stages:
        where = f" [{record.group}]" if record.group else ""
        lines.append(f"  {record.stage}{where}: {record.status} in {record.seconds:.1f}s")
    for report in result.verification:
        verdict = "passed" if report.passed() else "FAILED"
        packs = ", ".join(report.locales)
        lines.append(f"  verify [{report.group}]: {verdict} (locale packs: {packs})")
        lines.extend(
            f"    {check.kind} {check.name}: {'warning: ' if check.warning else ''}{check.detail}"
            for check in report.checks()
            if not check.passed or check.warning
        )
    lines.extend(f"  stored {key}" for key in result.stored)
    lines.extend(f"warning: {w}" for w in result.warnings)
    return lines


def _copy_line(copy: Copy, verb: str) -> str:
    where = ", ".join(f"{k}={v}" for k, v in copy.location.items())
    owner = f" for {copy.owner}" if copy.owner else ""
    return f"  {verb} {copy.id} ({copy.kind}, {copy.generation}{owner}) {where}".rstrip()


def _operation_lines(
    response: api.PromoteResponse
    | api.FetchResponse
    | api.ActivateResponse
    | api.CopiesResponse
    | api.PruneResponse,
) -> list[str]:
    match response:
        case api.PromoteResponse():
            return [
                f"promoted {p.summary.identity.location()} ({p.summary.identity.generation}) "
                f"to channel {p.channel} in {', '.join(p.stores)}"
                for p in response.promoted
            ]
        case api.FetchResponse():
            return [
                f"{f.prefix}: {f.status} {f.directory} ({f.generation})" for f in response.fetched
            ]
        case api.ActivateResponse():
            return [f"channel {c.name} now points at {c.generation}" for c in response.channels]
        case api.CopiesResponse():
            result = response.result
            made = "claimed" if response.command is api.Command.CLAIM else "made"
            lines = [_copy_line(c, made) for c in result.created]
            lines.extend(_copy_line(c, "removed") for c in result.removed)
            if response.command in {api.Command.COPIES, api.Command.ANNOUNCE}:
                lines.extend(
                    _copy_line(c, "claimed" if c.claimed else "ready") for c in result.copies
                )
            lines.extend(f"  announced to {target}" for target in response.announced)
            lines.extend(f"  withdrew {target}" for target in response.withdrawn)
            return [f"{response.command}: {len(result.copies)} copies recorded", *lines]
        case api.PruneResponse():
            verb = "would remove" if response.result.dry_run else "removed"
            lines = [
                f"  {verb} {p.prefix}/{p.name} from {p.location} ({p.bytes} bytes)"
                for p in response.result.removed
            ]
            lines.extend(f"  {verb} copy {c}" for c in response.result.copies_removed)
            lines.extend(f"  withdrew {target}" for target in response.result.withdrawn)
            return [f"prune: {verb} {response.bytes} bytes", *lines]
        case _:
            assert_never(response)


def _ci_lines(response: api.CiInitResponse) -> list[str]:
    lines = [f"wrote {response.system} configuration for the {response.side} side:"]
    lines.extend(f"  {path}" for path in response.files)
    if response.environment:
        lines.append("define these as secrets where the jobs run:")
        lines.extend(f"  {name}" for name in response.environment)
    if response.instructions:
        lines.append("then, in the CI system:")
        lines.extend(f"  {line}" for line in response.instructions)
    return lines


class _BlockDumper(yaml.SafeDumper):
    """Block-style YAML with sequences indented under their keys, as the docs write it."""

    @override
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        del indentless
        super().increase_indent(flow, indentless=False)


def _spec_text(response: api.SpecResponse) -> str:
    """The merged spec as block-style YAML, after comments naming the files it was read from."""
    lines = ["# read from, in the order they merged:"]
    lines.extend(f"#   {layer.path} ({layer.digest})" for layer in response.layers)
    text = yaml.dump(
        response.spec,
        Dumper=_BlockDumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    return "\n".join(lines) + "\n" + text.rstrip("\n")


def _simple(
    response: api.VersionResponse
    | api.SchemaResponse
    | api.SpecResponse
    | api.LockResponse
    | api.SurveyResponse
    | api.CiInitResponse,
) -> str:
    match response:
        case api.VersionResponse():
            return f"datadouble {response.version} (Python {response.python})"
        case api.SchemaResponse():
            return json.dumps(response.schema_, indent=2)
        case api.SpecResponse():
            return _spec_text(response)
        case api.LockResponse():
            lines = [f"wrote {response.lock}: {response.tables} tables ({response.fingerprint})"]
            if response.changes_file is not None:
                lines.append(f"wrote {response.changes_file}")
            lines.extend(describe_changes(response.changes, response.unreadable))
            return "\n".join(lines)
        case api.CiInitResponse():
            return "\n".join(_ci_lines(response))
        case api.SurveyResponse():
            return "\n".join(_survey_lines(response))
        case _:
            assert_never(response)


def _ended(
    response: api.ImportJailerResponse
    | api.RefineServeResponse
    | api.RefinePullResponse
    | api.RefineMcpResponse,
) -> str:
    match response:
        case api.ImportJailerResponse():
            lines = [f"wrote {response.output} and {response.lock}"]
            lines.extend(f"  {line}" for line in response.report)
            return "\n".join(lines)
        case api.RefineServeResponse():
            ended = (
                "closed"
                if response.closed
                else "stopped with the session still open; serve the state directory again to"
                " carry on"
            )
            return f"refine session on {response.pipeline} {ended}, at event {response.seq}"
        case api.RefinePullResponse():
            return _pulled(response)
        case api.RefineMcpResponse():
            return f"refine MCP server for {response.url} stopped: its client went away"
        case _:
            assert_never(response)


def _pulled(response: api.RefinePullResponse) -> str:
    lines = [
        f"pulled the {response.pipeline} survey at event {response.seq} into {response.survey}"
    ]
    lines.extend(f"wrote {spec}" for spec in response.specs)
    if response.closed:
        lines.append("the session is closed; commit what the pull wrote")
    return "\n".join(lines)


def summarize(response: api.Response) -> str:
    """Describe a response for people, the default output without ``--json``."""
    match response:
        case (
            api.VersionResponse()
            | api.SchemaResponse()
            | api.SpecResponse()
            | api.LockResponse()
            | api.SurveyResponse()
            | api.CiInitResponse()
        ):
            return _simple(response)
        case (
            api.ImportJailerResponse()
            | api.RefineServeResponse()
            | api.RefinePullResponse()
            | api.RefineMcpResponse()
        ):
            return _ended(response)
        case api.PlanResponse():
            return "\n".join(_plan_lines(response))
        case api.RunResponse():
            return "\n".join(_run_lines(response))
        case api.ErrorResponse():
            return "\n".join(_error_lines(response))
        case (
            api.PromoteResponse()
            | api.FetchResponse()
            | api.ActivateResponse()
            | api.CopiesResponse()
            | api.PruneResponse()
        ):
            return "\n".join(_operation_lines(response))
        case _:
            assert_never(response)


def _respond(raw: str) -> tuple[api.Response, ExitCode]:
    """Carry out a JSON request, bridged to its CI system if it names one."""
    request = api.parse_request(raw)
    if isinstance(request, api.ErrorResponse):
        return request, api.exit_code(request)
    if request.ci is None:
        response = api.handle(request)
        return response, api.exit_code(response)
    try:
        adapter = installed().ci_system(request.ci.system)
    except RegistryError as error:
        failed = api.ErrorResponse(error=api.ErrorCode.ADAPTER_MISSING, message=str(error))
        return failed, api.exit_code(failed)
    with masking(adapter.mask):
        previous, recalled = api.previous_outcome(request)
        response = api.handle(request)
        report = api.ci_report(response, summarize(response))
        notified = api.notify(request, report, adapter.run_url(os.environ), previous=previous)
    problems = (*recalled, *notified)
    for problem in problems:
        sys.stderr.write(f"warning: a notification failed, {problem}\n")
    return response, adapter.report(report, request.ci.directory)


def _terminated(signum: int, frame: FrameType | None) -> NoReturn:
    del frame
    raise SystemExit(128 + signum)


def stop_on_sigterm() -> None:
    """Turn SIGTERM into :class:`SystemExit`.

    A CI system cancels a job with SIGTERM; unwinding instead of dying lets
    ``finally`` blocks (temporary credentials, containers) clean up.
    """
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _terminated)


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run the command line and return the process exit code."""
    stop_on_sigterm()
    source: TextIO = sys.stdin if stdin is None else stdin
    sink: TextIO = sys.stdout if stdout is None else stdout
    parser = build_parser()
    arguments = parser.parse_args(argv, namespace=_Arguments())

    if arguments.command == "api":
        response, code = _respond(source.read())
        sink.write(response.model_dump_json() + "\n")
        return code

    try:
        request = build_request(arguments)
    except UsageError as error:
        parser.error(str(error))
    if arguments.dry_run:
        sink.write(request + "\n")
        return ExitCode.SUCCESS

    response, code = _respond(request)
    if arguments.command == "refine" and arguments.refine_command == "mcp":
        # Standard output carries the MCP protocol, so what the server says goes to stderr.
        sink = sys.stderr
    sink.write((response.model_dump_json() if arguments.json else summarize(response)) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
