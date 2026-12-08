# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Generating CI/CD jobs, and bridging requests to a CI system."""

import io
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

import pytest
from pydantic import JsonValue, TypeAdapter, ValidationError
from test_operations import make_spec
from test_run import SPEC, dataset

from datadouble import api, cli
from datadouble.announce import dotenv_announcer
from datadouble.api import ErrorCode
from datadouble.boundary import BoundaryError, require_inside
from datadouble.ci import (
    DEFAULT_MOUNT,
    SPEC_CLONE,
    Agent,
    CiError,
    Claim,
    GeneratedFile,
    GitSettings,
    GitSource,
    HostPath,
    JobKind,
    MountedSettings,
    MountedSource,
    Pipeline,
    PipelineOptions,
    Placeholder,
    Report,
    Side,
    SpecSource,
    SpecSourceKind,
    Trigger,
    binds,
    claim_mount,
    credential_name,
    generated_by,
    host_paths,
    job_claims,
    jobs_release,
    manual_note,
    mask,
    masking,
    other_claim_steps,
    other_claims,
    pipeline,
    placement,
    runtime_namespace,
    secret_names,
    sections,
    side_of,
    spec_path,
)
from datadouble.outcome import ExitCode, Outcome
from datadouble.placement import Placement
from datadouble.registry import Registry
from datadouble.replicate import filesystem_replicator
from datadouble.runtime import identity
from datadouble.secrets import resolve_secret
from datadouble.settings import remote, remote_keys
from datadouble.spec import EnvSecret, Spec, parse_spec
from datadouble.storage import filesystem_store
from fake_engine import FakeEngine, FakeRuntime, check_protocols
from fakes import shop

KEYLESS = "signing: {cosign: {keyless: true}}\n"


RELEASED = "1.2.3"
"""The version ``ci init`` runs as here: a release, since a development version needs
``--release``."""


@pytest.fixture(autouse=True)
def released(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run ``ci init`` as a release, whatever commit the tests are installed from."""
    monkeypatch.setattr(api, "__version__", RELEASED)


@dataclass
class FakeCi:
    """A CI system that records what it is told."""

    hosted: bool = False
    masked: list[str] = field(default_factory=list[str])
    reports: list[tuple[Report, Path | None]] = field(
        default_factory=list[tuple[Report, Path | None]]
    )
    pipelines: list[Pipeline] = field(default_factory=list[Pipeline])

    @property
    def name(self) -> str:
        return "fake-ci"

    keyless: bool = False

    @property
    def agents(self) -> tuple[Agent, ...]:
        return (Agent.DOCKER,)

    @property
    def identity_token(self) -> bool:
        return self.keyless

    def generate(self, pipeline: Pipeline) -> tuple[GeneratedFile, ...]:
        self.pipelines.append(pipeline)
        return tuple(
            GeneratedFile(path=PurePosixPath(f"ci/{job.kind}.txt"), content=f"{job.kind}\n")
            for job in pipeline.jobs
        )

    def instructions(self, pipeline: Pipeline) -> tuple[str, ...]:
        return (f"schedule {pipeline.jobs[0].kind}",) if pipeline.side is Side.PRODUCTION else ()

    def vendor_hosted(self, environ: Mapping[str, str]) -> str | None:
        return "a fake hosted runner" if self.hosted else None

    def run_url(self, environ: Mapping[str, str]) -> str | None:
        return environ.get("FAKE_RUN_URL")

    def mask(self, value: str) -> None:
        self.masked.append(value)

    def report(self, report: Report, directory: Path | None) -> ExitCode:
        self.reports.append((report, directory))
        return ExitCode.SUCCESS


def check_ci(adapter: FakeCi) -> FakeCi:
    """Fail to type-check unless the fake is a CI adapter."""
    checked = Registry(engines={}, stores={}, ci={"fake-ci": lambda: adapter})
    assert checked.ci_system("fake-ci") is adapter
    return adapter


@pytest.fixture
def ci() -> FakeCi:
    return check_ci(FakeCi())


@pytest.fixture
def registry(ci: FakeCi, monkeypatch: pytest.MonkeyPatch) -> Registry:
    engine = FakeEngine(catalog=shop(), source=dataset())
    runtime = FakeRuntime()
    built = Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: runtime},
        ci={"fake-ci": lambda: ci},
    )
    monkeypatch.setattr(api, "installed", lambda: built)
    monkeypatch.setattr(cli, "installed", lambda: built)
    return built


def options(
    *kinds: JobKind,
    runner: str | None = "prod-db",
    work: Path | None = Path("/srv/work"),
    side: Side | None = None,
) -> PipelineOptions:
    return PipelineOptions(
        kinds=kinds,
        spec_path="datadouble/shop.yml",
        image="datadouble:test",
        version="1.2.3",
        owner="999:999",
        runner=runner,
        work=work,
        side=side,
    )


def production_spec(tmp_path: Path) -> Spec:
    return make_spec(tmp_path, "secrets: {anonymization_key: {env: SHOP_KEY}}\n")


def test_the_production_side(tmp_path: Path) -> None:
    spec = production_spec(tmp_path)
    planned = pipeline(spec, options(JobKind.PROMOTE, JobKind.BUILD, JobKind.PRUNE))
    assert planned.side is Side.PRODUCTION
    build, promote, prune = planned.jobs
    assert build.kind is JobKind.BUILD
    assert build.schedule == "0 2 * * 1"
    assert build.invocations[0].arguments == (
        "run",
        "plan,extract,load,transform,package,verify,store",
        "--spec",
        "datadouble/shop.yml",
        "--work",
        "/srv/work",
        "--retry-key",
        Placeholder.RUN,
    )
    assert build.mounts == tuple(sorted((str(tmp_path / "build"), "/srv/work")))
    assert build.environment == ("COSIGN_KEY", "COSIGN_PASSWORD", "SHOP_KEY")
    assert promote.after is JobKind.BUILD
    assert promote.triggers == (Trigger.AFTER, Trigger.MANUAL)
    assert promote.environment == ("COSIGN_PUB",)
    assert promote.mounts == (str(tmp_path / "build"), str(tmp_path / "export"))
    assert [i.arguments[4] for i in prune.invocations] == ["store", "export", "work"]
    assert prune.invocations[2].arguments[5:] == ("--work", "/srv/work", Placeholder.DRY_RUN)
    assert "/srv/work" in prune.mounts
    assert prune.parameters == (Placeholder.DRY_RUN,)
    assert prune.environment == ()
    assert planned.environment() == ("COSIGN_KEY", "COSIGN_PASSWORD", "COSIGN_PUB", "SHOP_KEY")
    assert not planned.identity_token
    keyless = make_spec(tmp_path).model_copy(update={"signing": parse_spec(SPEC + KEYLESS).signing})
    assert pipeline(keyless, options(JobKind.BUILD)).identity_token
    promote_only = pipeline(spec, options(JobKind.PROMOTE))
    assert promote_only.jobs[0].triggers == (Trigger.MANUAL,)


def test_pool_jobs(tmp_path: Path) -> None:
    pool = make_spec(tmp_path)
    kinds = (JobKind.FETCH, JobKind.PROVISION, JobKind.RELEASE, JobKind.ACTIVATE, JobKind.PRUNE)
    planned = pipeline(pool, options(*kinds, runner=None))
    assert planned.side is Side.NON_PRODUCTION
    fetch, provision, release, prune, activate = planned.jobs
    assert fetch.schedule == "*/15 * * * *"
    assert fetch.environment == ("COSIGN_PUB",)
    assert provision.after is JobKind.FETCH
    assert provision.triggers == (Trigger.SCHEDULE, Trigger.MANUAL, Trigger.AFTER)
    assert provision.invocations[0].arguments == ("replicate", "--spec", "datadouble/shop.yml")
    assert release.invocations[0].arguments[-1] == "--expired"
    assert [i.arguments[4] for i in prune.invocations] == ["staging"]
    assert activate.parameters == (Placeholder.GENERATION,)
    assert activate.invocations[0].arguments[1] is Placeholder.GENERATION
    alone = pipeline(pool, options(JobKind.PROVISION, runner=None))
    assert alone.jobs[0].after is None
    assert alone.jobs[0].triggers == (Trigger.SCHEDULE, Trigger.MANUAL)


def test_on_demand_jobs(tmp_path: Path) -> None:
    spec = make_spec(tmp_path, mode="on-demand")
    provision, release = pipeline(spec, options(JobKind.PROVISION, JobKind.RELEASE)).jobs
    assert provision.triggers == (Trigger.REQUEST_OPENED,)
    assert provision.invocations[0].arguments[-1] is Placeholder.OWNER
    closed, sweep = release.invocations
    assert closed.when == (Trigger.REQUEST_CLOSED,)
    assert closed.arguments[-1] is Placeholder.OWNER
    assert sweep.when == (Trigger.SCHEDULE, Trigger.MANUAL)


@pytest.mark.parametrize("remote", ["", "https://git.example.com/a b.git", "it's", 'a"b', "a\\b"])
def test_library_remotes_are_checked(tmp_path: Path, remote: str) -> None:
    with pytest.raises(CiError, match="the library's remote is a Git URL"):
        pipeline(
            production_spec(tmp_path), replace(options(JobKind.PROMOTE), library_remote=remote)
        )


def test_a_service_account_is_named_for_kubernetes_agents(tmp_path: Path) -> None:
    spec = production_spec(tmp_path)
    kubernetes = replace(options(JobKind.PROMOTE), agent=Agent.KUBERNETES)
    assert pipeline(spec, kubernetes).service_account is None
    named = pipeline(spec, replace(kubernetes, service_account="shop-production.ci"))
    assert named.service_account == "shop-production.ci"
    with pytest.raises(CiError, match="a service account applies only to kubernetes agents"):
        pipeline(spec, replace(options(JobKind.PROMOTE), service_account="shop-production"))


@pytest.mark.parametrize("account", ["", "Shop", "shop_ci", "-shop", "shop-", "a" * 254])
def test_service_accounts_are_kubernetes_object_names(tmp_path: Path, account: str) -> None:
    kubernetes = replace(options(JobKind.PROMOTE), agent=Agent.KUBERNETES, service_account=account)
    with pytest.raises(CiError, match="a service account has a Kubernetes object name"):
        pipeline(production_spec(tmp_path), kubernetes)


def test_manual_jobs(tmp_path: Path) -> None:
    production = pipeline(
        production_spec(tmp_path),
        replace(options(JobKind.BUILD, JobKind.PROMOTE, JobKind.PRUNE), manual=True),
    )
    assert production.manual
    for job in production.jobs:
        assert job.triggers == (Trigger.MANUAL,)
        assert job.schedule is None
        assert job.after is None
    usual = pipeline(production_spec(tmp_path), options(JobKind.BUILD, JobKind.PROMOTE))
    assert [j.invocations for j in production.jobs[:2]] == [j.invocations for j in usual.jobs]
    assert [j.mounts for j in production.jobs[:2]] == [j.mounts for j in usual.jobs]
    pool = pipeline(
        make_spec(tmp_path),
        replace(options(JobKind.FETCH, JobKind.PROVISION, runner=None), manual=True),
    )
    assert [job.triggers for job in pool.jobs] == [(Trigger.MANUAL,), (Trigger.MANUAL,)]
    spec = make_spec(tmp_path, mode="on-demand")
    on_demand = replace(options(JobKind.PROVISION, JobKind.RELEASE), manual=True)
    provision, release = pipeline(spec, on_demand).jobs
    assert provision.triggers == (Trigger.REQUEST_OPENED,)
    assert release.triggers == (Trigger.REQUEST_CLOSED, Trigger.MANUAL)
    assert [i.when for i in release.invocations] == [(Trigger.REQUEST_CLOSED,), (Trigger.MANUAL,)]
    assert manual_note(production, "#").splitlines() == [
        "#",
        "# Generated with --manual, to try jobs out: no schedules and no follow-on",
        "# triggers, so only a person, or a request for on-demand copies, starts them.",
    ]
    assert manual_note(usual, "#") == ""


@pytest.mark.parametrize(
    ("kinds", "side", "problem"),
    [
        ((JobKind.BUILD, JobKind.FETCH), None, "generate each side separately"),
        ((JobKind.PRUNE,), None, "name the side"),
        ((JobKind.FETCH,), Side.PRODUCTION, "non-production side, not production"),
    ],
)
def test_sides(kinds: tuple[JobKind, ...], side: Side | None, problem: str) -> None:
    with pytest.raises(CiError, match=problem):
        side_of(kinds, side)


def test_the_lock_job(tmp_path: Path) -> None:
    spec = parse_spec(
        SPEC.replace("STORE", str(tmp_path / "store")).replace(
            "      where: here\n", "      dsn:\n        env: SHOP_SOURCE_DSN\n"
        )
        + "secrets:\n  anonymization_key:\n    env: SHOP_KEY\n"
    )
    planned = pipeline(spec, options(JobKind.BUILD, JobKind.LOCK))
    assert planned.side is Side.PRODUCTION
    build, lock = planned.jobs
    assert lock.kind is JobKind.LOCK
    assert lock.triggers == (Trigger.MANUAL,)
    assert lock.schedule is None
    assert lock.invocations[0].arguments == (
        "lock", "--spec", "datadouble/shop.yml", "--output", "datadouble-lock"
    )  # fmt: skip
    assert lock.artifacts == "datadouble-lock"
    assert lock.environment == ("SHOP_SOURCE_DSN",)
    assert lock.mounts == ()
    assert "SHOP_KEY" in build.environment
    assert build.artifacts is None
    with pytest.raises(CiError, match="build, promote and lock run only inside"):
        pipeline(spec, options(JobKind.LOCK, runner=None))
    with pytest.raises(CiError, match="generate each side separately"):
        side_of((JobKind.LOCK, JobKind.FETCH), None)


def test_prune_alone_takes_a_side(tmp_path: Path) -> None:
    planned = pipeline(make_spec(tmp_path), options(JobKind.PRUNE, side=Side.NON_PRODUCTION))
    assert planned.side is Side.NON_PRODUCTION
    # Only production's prune has a work directory, and only when it is given one.
    assert [i.arguments[4] for i in planned.jobs[0].invocations] == ["staging"]
    for work in (None, Path("work")):
        alone = pipeline(
            make_spec(tmp_path), options(JobKind.PRUNE, work=work, side=Side.PRODUCTION)
        )
        assert [i.arguments[4] for i in alone.jobs[0].invocations] == ["store", "export"]


def test_production_prune_mounts_the_work_directory(tmp_path: Path) -> None:
    # Without notify, nothing else puts the work directory in prune's mounts.
    spec = make_spec(tmp_path)
    assert spec.notify is None
    work = tmp_path / "work"
    planned = pipeline(spec, options(JobKind.PRUNE, work=work, side=Side.PRODUCTION))
    (prune,) = planned.jobs
    assert str(work) in prune.mounts
    assert prune.invocations[2].arguments[5:7] == ("--work", str(work))
    # On Kubernetes, the work claim's mount covers it.
    assert PurePosixPath(str(work)).is_relative_to(claim_mount(planned))


def test_what_jobs_need(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    with pytest.raises(CiError, match="name the runner"):
        pipeline(spec, options(JobKind.PROMOTE, runner=None))
    for work in (None, Path("work")):
        with pytest.raises(CiError, match="build needs a work directory"):
            pipeline(spec, options(JobKind.BUILD, work=work))
    for kind, section in (
        (JobKind.PROMOTE, "promote"),
        (JobKind.FETCH, "fetch"),
        (JobKind.PROVISION, "replicate"),
    ):
        without = spec.model_copy(update={section: None})
        with pytest.raises(CiError, match=f"the spec's `{section}` section"):
            pipeline(without, options(kind))


def test_the_docker_command_and_socket(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    plain = pipeline(spec, options(JobKind.PROMOTE))
    assert (plain.docker, plain.docker_socket) == (None, None)
    chosen = replace(options(JobKind.PROMOTE), docker="podman", docker_socket=Path("/run/d.sock"))
    planned = pipeline(spec, chosen)
    assert (planned.docker, planned.docker_socket) == ("podman", "/run/d.sock")
    for docker in ("", "sudo docker", "~/bin/docker"):
        with pytest.raises(CiError, match="one program"):
            pipeline(spec, replace(chosen, docker=docker))
    for socket in ("run/d.sock", "/run/a:b.sock"):
        with pytest.raises(CiError, match="socket must be an absolute path"):
            pipeline(spec, replace(chosen, docker_socket=Path(socket)))
    for changed in (replace(chosen, docker_socket=None), replace(chosen, docker=None)):
        with pytest.raises(CiError, match="every job is a pod"):
            pipeline(spec, replace(changed, agent=Agent.KUBERNETES))


def test_host_path_mappings_bind_from_elsewhere_on_the_runner(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    nfs = "/mnt/nfs/datadouble"
    chosen = replace(options(JobKind.FETCH), host_paths=((f"{tmp_path}/", nfs),))
    planned = pipeline(spec, chosen)
    assert planned.host_paths == (HostPath(str(tmp_path), nfs),)
    (fetch,) = planned.jobs
    # The job still names the spec's paths; only the step binds them from elsewhere.
    assert fetch.mounts == (str(tmp_path / "export"), str(tmp_path / "staging"))
    assert binds(planned, fetch) == (
        f"{nfs}/export:{tmp_path / 'export'}",
        f"{nfs}/staging:{tmp_path / 'staging'}",
    )
    # A mapping covers only what is under it; other paths keep their own.
    one = pipeline(spec, replace(chosen, host_paths=((str(tmp_path / "staging"), nfs),)))
    assert binds(one, one.jobs[0]) == (str(tmp_path / "export"), f"{nfs}:{tmp_path / 'staging'}")
    assert binds(pipeline(spec, options(JobKind.FETCH)), fetch) == fetch.mounts


def test_host_path_mappings_are_checked(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    chosen = options(JobKind.FETCH)
    for container, host in (
        ("relative", "/mnt/nfs"),
        (str(tmp_path), "mnt/nfs"),
        ("/", "/mnt/nfs"),
        (str(tmp_path), "/"),
        (str(tmp_path), "/mnt/../nfs"),
        (str(tmp_path), "/mnt/a:b"),
        (str(tmp_path), "/mnt/a b"),
        (str(tmp_path), "/mnt/it's"),
    ):
        with pytest.raises(CiError, match="two absolute directories other than /"):
            pipeline(spec, replace(chosen, host_paths=((container, host),)))
    overlapping = ((str(tmp_path), "/mnt/a"), (str(tmp_path / "staging"), "/mnt/b"))
    with pytest.raises(CiError, match="overlap; map each directory once"):
        pipeline(spec, replace(chosen, host_paths=overlapping))
    with pytest.raises(CiError, match="no path these jobs mount is under /elsewhere"):
        pipeline(spec, replace(chosen, host_paths=(("/elsewhere", "/mnt/a"),)))
    kubernetes = replace(chosen, agent=Agent.KUBERNETES, host_paths=((str(tmp_path), "/mnt/a"),))
    with pytest.raises(CiError, match="apply only to docker agents"):
        pipeline(spec, kubernetes)


def test_engines_on_the_docker_runtime_keep_their_paths(tmp_path: Path) -> None:
    mapped = ((str(tmp_path), "/mnt/nfs"),)
    docker = make_spec(tmp_path, "runtime: {docker: {}}\n")
    with pytest.raises(CiError, match="provision starts engine containers on the docker runtime"):
        pipeline(docker, replace(options(JobKind.PROVISION), host_paths=mapped))
    # Fetch starts none, so the same spec's fetch may come from elsewhere.
    assert pipeline(docker, replace(options(JobKind.FETCH), host_paths=mapped)).host_paths
    # Engine pods on the kubernetes runtime mount their claim, not the runner's paths.
    pods = make_spec(tmp_path, "runtime: {kubernetes: {}}\n")
    assert pipeline(pods, replace(options(JobKind.PROVISION), host_paths=mapped)).host_paths


def test_host_paths_and_secret_names() -> None:
    spec = parse_spec(
        """
name: shop
sources:
  app:
    engine: fake
    connection:
      host: /var/run/postgresql
      password:
        env: PGPASSWORD
      url: "s3://x/y"
      note: "/* not a path */"
  warehouse:
    engine: fake
    connection:
      password:
        env: WAREHOUSE_PASSWORD
store:
  - filesystem:
      path: /srv/store/
files:
  connection:
    root: /srv/store/uploads
    accept_inconsistent: true
  select:
    avatars: -mtime -30
"""
    )
    assert host_paths(spec, JobKind.BUILD, Side.PRODUCTION, [Path("/srv/work")]) == (
        "/srv/store",
        "/srv/work",
        "/var/run/postgresql",
    )
    # Every source's credentials reach the build, each by its own reference.
    assert secret_names(spec, JobKind.BUILD, Side.PRODUCTION) == (
        "PGPASSWORD",
        "WAREHOUSE_PASSWORD",
    )
    assert secret_names(spec, JobKind.FETCH, Side.NON_PRODUCTION) == ()


REMOTE_SPEC = """
name: shop
sources:
  app:
    engine: fake
    connection:
      host: /var/run/shop
      patterns: [/sessions/main]
files:
  connection:
    root: /srv/uploads
  cleanup: [/opt/strip-exif]
store:
  - filesystem:
      path: /srv/store
  - s3:
      bucket: shop-builds
      prefix: /images
promote:
  to:
    - s3:
        bucket: shop-export
        prefix: /exports
fetch:
  from:
    s3:
      bucket: shop-export
      prefix: /exports
  staging: /srv/staging
replicate:
  using:
    k8s-pv:
      path: /srv/clones
      nfs:
        server: nfs.example.com
        path: /exports/clones
announce:
  - vault:
      address: https://vault.example.com
      mount: /secret
      path: /datadouble
  - dotenv:
      path: /srv/clone.env
runtime:
  fake:
    work: /srv/work
    server:
      data: /var/lib/engine
"""


def fake_runtime(_settings: Mapping[str, JsonValue]) -> FakeRuntime:
    return FakeRuntime()


def remote_registry() -> Registry:
    """Adapters that declare their remote settings, as the real ones do."""
    engine = FakeEngine(catalog=shop(), source=dataset())
    return Registry(
        engines={"fake": remote("connection.patterns")(lambda: engine)},
        stores={"filesystem": filesystem_store, "s3": remote("prefix")(filesystem_store)},
        replicators={
            "filesystem": filesystem_replicator,
            "k8s-pv": remote("nfs.path")(filesystem_replicator),
        },
        announcers={"dotenv": dotenv_announcer, "vault": remote("mount", "path")(dotenv_announcer)},
        runtimes={"fake": remote("server.data")(fake_runtime)},
    )


def test_remote_settings_are_never_mounted() -> None:
    spec = parse_spec(REMOTE_SPEC)
    registry = remote_registry()
    assert remote_keys(registry.replicators["k8s-pv"]) == (("nfs", "path"),)
    assert remote_keys(filesystem_store) == ()
    declared = registry.remote_settings()
    assert declared.stores == {"filesystem": (), "s3": (("prefix",),)}
    assert declared.announcers["vault"] == (("mount",), ("path",))
    # A declared entry point still builds its adapter.
    assert isinstance(registry.engine("fake"), FakeEngine)
    build = (
        "/srv/store",
        "/srv/uploads",
        "/srv/work",
        "/var/run/shop",
    )
    assert host_paths(spec, JobKind.BUILD, Side.PRODUCTION, [Path("/srv/work")], declared) == build
    assert host_paths(spec, JobKind.PROMOTE, Side.PRODUCTION, (), declared) == ("/srv/store",)
    on_this_machine = ("/srv/clone.env", "/srv/clones", "/srv/staging", "/srv/work")
    assert host_paths(spec, JobKind.PROVISION, Side.NON_PRODUCTION, (), declared) == (
        on_this_machine
    )
    # Undeclared, the same settings look like paths here; the files settings
    # other than its connection never do.
    assert host_paths(spec, JobKind.PROVISION, Side.NON_PRODUCTION) == (
        "/datadouble",
        "/exports",
        "/secret",
        "/srv/clone.env",
        "/srv/clones",
        "/srv/staging",
        "/srv/work",
        "/var/lib/engine",
    )
    assert "/opt/strip-exif" not in host_paths(spec, JobKind.BUILD, Side.PRODUCTION)
    # Leaving settings out of the mounts never hides a secret.
    assert secret_names(spec, JobKind.PROVISION, Side.NON_PRODUCTION) == ()


def test_remote_settings_the_adapter_would_refuse_are_left_alone() -> None:
    declared = remote_registry().remote_settings()
    for nfs in ("", "\n      nfs: nfs.example.com", "\n      nfs:\n        - /exports/clones"):
        spec = parse_spec(
            f"""
name: shop
sources:
  app:
    engine: fake
replicate:
  using:
    k8s-pv:
      path: /srv/clones{nfs}
"""
        )
        found = host_paths(spec, JobKind.PROVISION, Side.NON_PRODUCTION, (), declared)
        assert "/srv/clones" in found


def test_ci_init_leaves_out_remote_settings(
    tmp_path: Path, ci: FakeCi, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = replace(remote_registry(), ci={"fake-ci": lambda: ci})
    monkeypatch.setattr(api, "installed", lambda: registry)
    spec = make_spec(tmp_path).model_copy(update={"replicate": parse_spec(REMOTE_SPEC).replicate})
    path = write_spec(tmp_path, spec)
    code, out = run(
        "ci", "init", "--system", "fake-ci", "--job", "fetch,provision,release,prune",
        "--spec", str(path), "--runner", "shop-staging", "--output", str(tmp_path / "repo"),
    )  # fmt: skip
    assert code == ExitCode.SUCCESS, out
    (planned,) = ci.pipelines
    assert planned.agent is Agent.DOCKER
    for job in planned.jobs:
        assert "/exports/clones" not in job.mounts
    provision = next(job for job in planned.jobs if job.kind is JobKind.PROVISION)
    assert provision.mounts == tuple(
        sorted(
            (
                str(tmp_path / "clone.env"),
                str(tmp_path / "export"),
                str(tmp_path / "staging"),
                "/srv/clones",
            )
        )
    )


def test_build_jobs_get_account_passwords() -> None:
    spec = parse_spec(
        """
name: shop
sources:
  app:
    engine: fake
package:
  accounts:
    - user: app
      password:
        env: APP_PASSWORD
    - user: reports
      password:
        file: /run/secrets/reports
      privileges: read
    - user: plain
      password: written-in-the-spec
    - user: /srv/pathlike
      password: /Tr0ub4dor
"""
    )
    assert secret_names(spec, JobKind.BUILD, Side.PRODUCTION) == ("APP_PASSWORD",)
    # A password or user that looks like a path is not one.
    assert host_paths(spec, JobKind.BUILD, Side.PRODUCTION) == ("/run/secrets/reports",)
    assert secret_names(spec, JobKind.PROVISION, Side.NON_PRODUCTION) == ()


def test_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    masked: list[str] = []
    monkeypatch.setenv("SHOP_SECRET", "s3cret")
    mask("ignored")
    with masking(masked.append):
        assert resolve_secret(EnvSecret(env="SHOP_SECRET")) == "s3cret"
    assert resolve_secret(EnvSecret(env="SHOP_SECRET")) == "s3cret"
    assert masked == ["s3cret"]
    monkeypatch.setenv("SHOP_CONFIG", "kind: Config\ntoken: s3cret-token")
    with masking(masked.append):
        resolve_secret(EnvSecret(env="SHOP_CONFIG"), masked=lambda v: [v.split(": ")[-1]])
    assert masked == ["s3cret", "s3cret-token"]


def test_hosted_runners_are_refused(ci: FakeCi, registry: Registry) -> None:
    require_inside("reading the source", registry)
    ci.hosted = True
    with pytest.raises(BoundaryError, match="this is a fake hosted runner"):
        require_inside("reading the source", registry)


def write_spec(tmp_path: Path, spec: Spec) -> Path:
    path = tmp_path / "repo" / "datadouble" / "shop.yml"
    path.parent.mkdir(parents=True)
    path.write_text(spec.model_dump_json(by_alias=True, exclude_none=True), encoding="utf-8")
    return path


def run(*argv: str, stdin: str = "") -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), stdin=io.StringIO(stdin), stdout=out)
    return code, out.getvalue()


@pytest.mark.usefixtures("registry")
def test_ci_init(tmp_path: Path, ci: FakeCi) -> None:
    spec = write_spec(tmp_path, production_spec(tmp_path))
    repo = tmp_path / "repo"
    code, out = run(
        "ci",
        "init",
        "--system",
        "fake-ci",
        "--job",
        "build,promote",
        "--job",
        "build",
        "--spec",
        str(spec),
        "--runner",
        "prod-db",
        "--work",
        "/srv/work",
        "--output",
        str(repo),
        "--env",
        "AWS_ACCESS_KEY_ID",
        "--docker",
        "/opt/bin/docker",
        "--docker-socket",
        "/run/user/1000/docker.sock",
    )
    assert code == ExitCode.SUCCESS, out
    assert out == (
        "wrote fake-ci configuration for the production side:\n"
        f"  {repo / 'ci/build.txt'}\n"
        f"  {repo / 'ci/promote.txt'}\n"
        "define these as secrets where the jobs run:\n"
        "  AWS_ACCESS_KEY_ID\n  COSIGN_KEY\n  COSIGN_PASSWORD\n  COSIGN_PUB\n  SHOP_KEY\n"
        "then, in the CI system:\n  schedule build\n"
    )
    assert (repo / "ci" / "build.txt").read_text() == "build\n"
    (planned,) = ci.pipelines
    assert planned.spec == "datadouble/shop.yml"
    assert planned.user == identity()
    assert planned.image == f"ghcr.io/datadouble/datadouble:v{RELEASED}"
    assert planned.version == RELEASED
    assert planned.agent is Agent.DOCKER
    assert planned.cloud is None
    assert planned.service_account is None
    assert "runtime" in sections(JobKind.BUILD, Side.PRODUCTION)
    assert planned.runtime is None
    assert all("AWS_ACCESS_KEY_ID" in job.environment for job in planned.jobs)
    assert planned.docker == "/opt/bin/docker"
    assert planned.docker_socket == "/run/user/1000/docker.sock"
    assert not planned.manual
    arguments = ("ci", "init", "--system", "fake-ci", "--job", "build,promote", "--spec", str(spec))
    places = ("--runner", "prod-db", "--work", "/srv/work", "--output", str(repo))
    code, out = run(*arguments, *places, "--manual")
    assert code == ExitCode.SUCCESS, out
    manual = ci.pipelines[-1]
    assert manual.manual
    assert manual.library_remote is None
    assert [job.schedule for job in manual.jobs] == [None, None]
    code, out = run(
        *arguments, *places, "--library-remote", "https://git.example.com/mirrors/datadouble.git"
    )
    assert code == ExitCode.SUCCESS, out
    assert ci.pipelines[-1].library_remote == "https://git.example.com/mirrors/datadouble.git"


@pytest.mark.usefixtures("registry")
def test_ci_init_refuses_keyless_signing_without_an_identity_token(
    tmp_path: Path, ci: FakeCi
) -> None:
    keyless = parse_spec(SPEC + KEYLESS).signing
    spec = write_spec(tmp_path, production_spec(tmp_path).model_copy(update={"signing": keyless}))
    repo = tmp_path / "repo"
    arguments = ("ci", "init", "--system", "fake-ci", "--spec", str(spec), "--output", str(repo))
    build = ("--job", "build", "--runner", "prod-db", "--work", "/srv/work")
    code, out = run("--json", *arguments, *build)
    assert code != ExitCode.SUCCESS
    assert json.loads(out)["message"] == (
        "keyless signing needs the CI system's identity token, which fake-ci jobs don't get;"
        " sign with a key pair instead (`signing.cosign.key`)"
    )
    assert ci.pipelines == []
    assert not (repo / "ci").exists()
    code, out = run(*arguments, "--job", "promote", "--runner", "prod-db")
    assert code == ExitCode.SUCCESS, out
    ci.keyless = True
    code, out = run(*arguments, *build)
    assert code == ExitCode.SUCCESS, out
    assert ci.pipelines[-1].identity_token


@pytest.mark.usefixtures("registry")
def test_ci_init_without_secrets(tmp_path: Path) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path))
    repo = tmp_path / "repo"
    code, out = run(
        "ci", "init", "--system", "fake-ci", "--job", "prune", "--side", "non-production",
        "--spec", str(spec), "--output", str(repo),
    )  # fmt: skip
    assert code == ExitCode.SUCCESS, out
    assert out == (
        f"wrote fake-ci configuration for the non-production side:\n  {repo / 'ci/prune.txt'}\n"
    )


@pytest.mark.usefixtures("registry")
def test_ci_init_carries_every_file_of_an_extending_spec(tmp_path: Path, ci: FakeCi) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path))
    repo = tmp_path / "repo"
    sizes = spec.parent / "sizes"
    sizes.mkdir()
    (sizes / "micro.yml").write_text("subset:\n  seeds: {}\n", encoding="utf-8")
    micro = spec.parent / "shop-micro.yml"
    micro.write_text("extends: [shop.yml, sizes/micro.yml]\nname: shop-micro\n", "utf-8")
    (spec.parent / "shop-micro.lock").write_text("micro lock\n", encoding="utf-8")
    (spec.parent / "shop.lock").write_text("shop lock\n", encoding="utf-8")
    code, out = run(
        "ci", "init", "--system", "fake-ci", "--job", "prune", "--side", "non-production",
        "--spec", str(micro), "--output", str(repo),
    )  # fmt: skip
    assert code == ExitCode.SUCCESS, out
    (planned,) = ci.pipelines
    assert planned.spec == "datadouble/shop-micro.yml"
    assert planned.name == "shop-micro"
    assert planned.spec_files == (
        ("shop.yml", spec.read_text(encoding="utf-8")),
        ("sizes/micro.yml", "subset:\n  seeds: {}\n"),
        ("shop-micro.yml", micro.read_text(encoding="utf-8")),
    )
    assert planned.lock_text == "micro lock\n"


@pytest.mark.usefixtures("registry")
def test_ci_init_refuses_an_old_catalog_lock(tmp_path: Path) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path))
    (spec.parent / "catalog.lock").write_text("{}\n", encoding="utf-8")
    code, out = run(
        "ci", "init", "--system", "fake-ci", "--job", "prune", "--side", "non-production",
        "--spec", str(spec), "--output", str(tmp_path / "repo"),
    )  # fmt: skip
    assert code == ExitCode.FAILURE
    assert "rename it to shop.lock" in out


@pytest.mark.usefixtures("registry")
def test_ci_init_problems(tmp_path: Path) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path, mode="on-demand"))
    outside = tmp_path / "elsewhere"
    request = {
        "command": "ci.init",
        "system": "fake-ci",
        "jobs": ["fetch"],
        "spec": str(spec),
        "output": str(outside),
    }
    code, out = run("api", stdin=json.dumps(request))
    response = json.loads(out)
    assert code == ExitCode.FAILURE
    assert response["error"] == ErrorCode.CI_FAILED
    assert "is not inside" in response["message"]
    request = {**request, "system": "jenkins", "output": str(tmp_path / "repo")}
    code, out = run("api", stdin=json.dumps(request))
    assert json.loads(out)["error"] == ErrorCode.ADAPTER_MISSING
    assert "install datadouble-jenkins" in json.loads(out)["message"]
    code, out = run(
        "--dry-run", "ci", "init", "--system", "x", "--job", "prune", "--spec", "s.yml",
        "--side", "production", "--image", "my/image:1", "--agent", "kubernetes",
        "--cloud", "prod-k8s", "--service-account", "shop-ci",
    )  # fmt: skip
    assert json.loads(out) == {
        "command": "ci.init",
        "system": "x",
        "jobs": ["prune"],
        "spec": "s.yml",
        "side": "production",
        "image": "my/image:1",
        "agent": "kubernetes",
        "cloud": "prod-k8s",
        "service_account": "shop-ci",
    }
    request = {**request, "system": "fake-ci", "agent": "kubernetes"}
    code, out = run("api", stdin=json.dumps(request))
    response = json.loads(out)
    assert response["error"] == ErrorCode.CI_FAILED
    assert response["message"] == "fake-ci jobs cannot run on kubernetes agents; they run on docker"
    request = {**request, "agent": "docker", "cloud": "prod-k8s"}
    code, out = run("api", stdin=json.dumps(request))
    assert json.loads(out)["message"] == "a cloud applies only to kubernetes agents"
    request = {**request, "service_account": "shop-ci"}
    del request["cloud"]
    code, out = run("api", stdin=json.dumps(request))
    assert json.loads(out)["message"] == "a service account applies only to kubernetes agents"


def test_claim_mount(tmp_path: Path) -> None:
    runtime = {"kubernetes": {"claim": "work", "mount": str(tmp_path)}}
    spec = make_spec(tmp_path).model_copy(update={"runtime": runtime})
    planned = pipeline(spec, options(JobKind.FETCH, runner=None))
    assert planned.runtime == runtime
    assert len(planned.jobs[0].mounts) == 2
    assert claim_mount(planned) == str(tmp_path)
    assert claim_mount(planned, str(tmp_path)) == str(tmp_path)
    with pytest.raises(CiError, match=r"mounted at /elsewhere, or on a claim .*on neither"):
        claim_mount(planned, "/elsewhere")
    nothing = replace(planned, jobs=(replace(planned.jobs[0], mounts=()),))
    assert claim_mount(nothing) == DEFAULT_MOUNT
    apart = replace(planned, jobs=(replace(planned.jobs[0], mounts=("/a", "/b")),))
    with pytest.raises(CiError, match="must share a directory; these do not: /a, /b"):
        claim_mount(apart)


def claimed(tmp_path: Path, claims: JsonValue) -> Pipeline:
    """Build and promote, with promote's export on /export and the rest under /srv."""
    runtime = {"kubernetes": {"claim": "datadouble", "mount": "/srv", "claims": claims}}
    spec = production_spec(tmp_path).model_copy(update={"runtime": runtime})
    planned = pipeline(spec, options(JobKind.BUILD, JobKind.PROMOTE))
    build, promote = planned.jobs
    return replace(
        planned,
        jobs=(
            replace(build, mounts=("/srv/store", "/srv/work")),
            replace(promote, mounts=("/export/shop", "/srv/store")),
        ),
    )


def test_other_claims(tmp_path: Path) -> None:
    planned = claimed(tmp_path, [{"claim": "shop-export", "mount": "/export/"}])
    assert other_claims(planned) == (Claim("shop-export", "/export"),)
    for written in ("//export", "/export/.", "/./export//"):
        same = claimed(tmp_path, [{"claim": "shop-export", "mount": written}])
        assert other_claims(same) == (Claim("shop-export", "/export"),)
        assert claim_mount(same) == "/srv"
    spec_directory = MountedSource(
        mounted=MountedSettings(path=PurePosixPath("/export/spec"), config_map="shop-spec")
    )
    with pytest.raises(CiError, match="overlaps the spec's directory /export/spec"):
        other_claims(replace(planned, spec_source=spec_directory))
    assert claim_mount(planned) == "/srv"
    assert claim_mount(planned, "/srv") == "/srv"
    assert other_claim_steps(planned, "shop") == (
        (
            "in shop, create the PersistentVolumeClaim shop-export, holding /export, owned by"
            " 999:999; the pods of the jobs with paths on it mount it, and engine pods never do"
        ),
    )
    build, promote = planned.jobs
    assert job_claims(planned, build) == ()
    assert job_claims(planned, promote) == (Claim("shop-export", "/export"),)
    assert other_claim_steps(replace(planned, jobs=(build,)), "shop") == ()
    build, promote = planned.jobs
    engines = replace(planned, jobs=(replace(build, mounts=("/export/x", "/srv/work")), promote))
    with pytest.raises(CiError, match=r"build starts engine pods.*: /export/x \(shop-export\)"):
        claim_mount(engines)
    without = replace(planned, runtime=None)
    assert other_claims(without) == ()
    with pytest.raises(CiError, match="must share a directory"):
        claim_mount(without)
    inside = claimed(tmp_path, [{"claim": "shop-export", "mount": "/srv/export"}])
    build, promote = inside.jobs
    inside = replace(inside, jobs=(build, replace(promote, mounts=("/srv/export/shop",))))
    with pytest.raises(CiError, match="overlaps the work claim's /srv; mount it apart"):
        claim_mount(inside)


@pytest.mark.parametrize(
    ("claims", "problem"),
    [
        ({"claim": "a", "mount": "/a"}, "is a list of claims"),
        ([{"claim": "a"}], "needs a claim and a mount, and nothing else"),
        ([{"claim": "a", "mount": "/a", "size": 1}], "needs a claim and a mount"),
        ([{"claim": "Shop_Export", "mount": "/a"}], "'Shop_Export' is not one"),
        ([{"claim": "datadouble", "mount": "/a"}], "datadouble is the work claim"),
        ([{"claim": "a", "mount": "a"}], "the claim a must be mounted at an absolute directory"),
        ([{"claim": "a", "mount": "/"}], "absolute directory other than /"),
        ([{"claim": "a", "mount": "/a/../b"}], "without `..`"),
        ([{"claim": "a", "mount": "//"}], "absolute directory other than /"),
        ([{"claim": "a", "mount": 7}], "absolute directory other than /"),
        ([{"claim": "a", "mount": "/workspace/x"}], "a job's pod already uses for /workspace"),
        ([{"claim": "a", "mount": "/etc"}], "already uses for /etc/datadouble-boundary"),
        ([{"claim": "a", "mount": "/home/jenkins/agent"}], "already uses for /home/jenkins"),
        ([{"claim": "a", "mount": "/a"}, {"claim": "a", "mount": "/b"}], "more than once"),
        (
            [{"claim": "a", "mount": "/a"}, {"claim": "b", "mount": "/a/b"}],
            "the claims a and b are mounted one inside the other",
        ),
    ],
)
def test_other_claims_are_checked(tmp_path: Path, claims: JsonValue, problem: str) -> None:
    with pytest.raises(CiError, match=re.escape(problem)):
        other_claims(claimed(tmp_path, claims))


def test_runtime_namespace(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    runtime_namespace(pipeline(spec, options(JobKind.PROVISION, runner=None)), "shop")
    named = {"kubernetes": {"namespace": "other", "claim": "work", "mount": str(tmp_path)}}
    spec = spec.model_copy(update={"runtime": named})
    with pytest.raises(CiError, match="namespace is other, but the non-production side's pods"):
        runtime_namespace(pipeline(spec, options(JobKind.PROVISION, runner=None)), "shop")
    runtime_namespace(pipeline(spec, options(JobKind.PROVISION, runner=None)), "other")
    runtime_namespace(pipeline(spec, options(JobKind.FETCH, runner=None)), "shop")
    unnamed = {"kubernetes": {"claim": "work", "mount": str(tmp_path)}}
    spec = spec.model_copy(update={"runtime": unnamed})
    runtime_namespace(pipeline(spec, options(JobKind.PROVISION, runner=None)), "shop")


def test_placement(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    assert placement(pipeline(spec, options(JobKind.FETCH, runner=None))) == Placement()
    docker: dict[str, JsonValue] = {"docker": {"network": "host"}}
    planned = pipeline(spec.model_copy(update={"runtime": docker}), options(JobKind.FETCH))
    assert placement(planned) == Placement()
    toleration: dict[str, JsonValue] = {"key": "pool", "operator": "Exists", "effect": "NoSchedule"}
    settings: dict[str, JsonValue] = {
        "claim": "work",
        "mount": str(tmp_path),
        "namespace": "shop",
        "node": "worker-3",
        "node_selector": {"env": "production"},
        "tolerations": [toleration],
    }
    kubernetes = spec.model_copy(update={"runtime": {"kubernetes": settings}})
    for kind in (JobKind.FETCH, JobKind.PROVISION):
        planned = pipeline(kubernetes, options(kind, runner=None))
        assert placement(planned).pod_fields() == {
            "nodeSelector": {"kubernetes.io/hostname": "worker-3", "env": "production"},
            "tolerations": [toleration],
        }
        # A node label named env is a label, not a secret the job reads.
        assert "production" not in secret_names(kubernetes, kind, Side.NON_PRODUCTION)
    clashing = {**settings, "node_selector": {"kubernetes.io/hostname": "worker-4"}}
    wrong = spec.model_copy(update={"runtime": {"kubernetes": clashing}})
    with pytest.raises(CiError, match=r"runtime\.kubernetes settings are invalid: \(settings\)"):
        placement(pipeline(wrong, options(JobKind.FETCH, runner=None)))


def test_jobs_must_be_known() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["ci", "init", "--system", "x", "--job", "deploy"])


def spec_with_secret(tmp_path: Path) -> Path:
    path = tmp_path / "shop.yml"
    text = SPEC.replace("STORE", str(tmp_path / "store")).replace(
        "name: shop\n", "name: shop\nsecrets:\n  anonymization_key:\n    env: SHOP_KEY\n"
    )
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.usefixtures("registry")
def test_bridged_requests(tmp_path: Path, ci: FakeCi, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = spec_with_secret(tmp_path)
    monkeypatch.setenv("SHOP_KEY", "key-material")
    code, out = run(
        "--ci", "fake-ci", "--ci-directory", str(tmp_path / "bridge"),
        "run", "plan,extract", "--spec", str(spec), "--strict", "data=off",
        "--work", str(tmp_path / "work"), "--retry-key", "run-1",
    )  # fmt: skip
    assert code == ExitCode.SUCCESS, out
    ((report, directory),) = ci.reports
    assert directory == tmp_path / "bridge"
    assert report.command == "run"
    assert report.outcome is Outcome.WARNING
    assert report.warnings == ("no catalog lock: strict mode cannot compare anything",)
    assert set(report.outputs) == {"outcome", "generation"}
    assert report.summary == out.rstrip("\n")
    assert ci.masked == []
    code, out = run(
        "--ci", "fake-ci", "run", "plan,extract,load,transform", "--spec", str(spec),
        "--strict", "data=off",
        "--work", str(tmp_path / "work"), "--retry-key", "run-1",
    )  # fmt: skip
    assert code == ExitCode.SUCCESS, out
    assert ci.reports[1][0].outputs["generation"] == report.outputs["generation"]
    assert ci.masked == ["key-material"]
    assert ci.reports[1][1] is None


@pytest.mark.usefixtures("registry")
def test_bridged_failures(tmp_path: Path, ci: FakeCi) -> None:
    code, out = run("--ci", "fake-ci", "fetch", "--spec", str(tmp_path / "missing.yml"))
    assert code == ExitCode.SUCCESS
    ((report, _),) = ci.reports
    assert report.command == "error"
    assert report.outcome is Outcome.FAILURE
    assert report.outputs == {"outcome": "failure", "error": "invalid_spec"}
    assert report.message is not None
    assert report.message.startswith("cannot read")
    code, out = run("--ci", "jenkins", "version")
    assert code == ExitCode.FAILURE
    assert out.startswith("error: no CI/CD adapter named 'jenkins'")
    code, out = run("api", stdin='{"command": "version", "ci": {"system": "fake-ci"}}')
    assert json.loads(out)["command"] == "version"
    assert ci.reports[-1][0].warnings == ()
    code, out = run("api", stdin='{"command": "nope"}')
    assert code == ExitCode.FAILURE


@pytest.mark.usefixtures("registry")
def test_bridged_lock(tmp_path: Path, ci: FakeCi) -> None:
    spec = spec_with_secret(tmp_path)
    code, out = run("--ci", "fake-ci", "lock", "--spec", str(spec))
    assert code == ExitCode.SUCCESS, out
    (report, _) = ci.reports[-1]
    assert set(report.outputs) == {"outcome", "fingerprint"}
    assert report.files == ()
    review = tmp_path / "datadouble-lock"
    code, out = run("--ci", "fake-ci", "lock", "--spec", str(spec), "--output", str(review))
    assert code == ExitCode.SUCCESS, out
    (report, _) = ci.reports[-1]
    assert report.outputs["changes"] == "0"
    assert report.files == (review / "shop.lock", review / "changes.txt")
    assert report.summary == out.rstrip("\n")


def test_reports_carry_warnings(tmp_path: Path, registry: Registry) -> None:
    request = {
        "command": "plan",
        "spec": str(spec_with_secret(tmp_path)),
        "strict": {"data": "off"},
    }
    planned = api.handle_json(json.dumps(request), registry)
    assert isinstance(planned, api.PlanResponse)
    warned = planned.model_copy(
        update={
            "outcome": Outcome.WARNING,
            "plan": planned.plan.model_copy(update={"warnings": ("look at this",)}),
        }
    )
    report = api.ci_report(warned, "summary")
    assert report.command == "plan"
    assert report.warnings == ("look at this",)
    assert report.outputs == {"outcome": "warning"}


def test_retry_keys(tmp_path: Path, registry: Registry) -> None:
    spec = spec_with_secret(tmp_path)
    base = {
        "command": "run",
        "spec": str(spec),
        "stages": ["plan"],
        "strict": {"data": "off"},
        "work": str(tmp_path / "work"),
    }
    first = api.handle_json(json.dumps({**base, "retry_key": "a"}), registry)
    assert isinstance(first, api.RunResponse)
    # A generation prune is removing is never resumed.
    root = Path(first.result.work)
    shutil.copytree(root, root.with_name(f"{root.name}.pruning-1234abcd"))
    again = api.handle_json(json.dumps({**base, "retry_key": "a"}), registry)
    other = api.handle_json(json.dumps({**base, "retry_key": "b"}), registry)
    assert isinstance(first, api.RunResponse)
    assert isinstance(again, api.RunResponse)
    assert isinstance(other, api.RunResponse)
    assert again.result.generation == first.result.generation
    assert other.result.generation != first.result.generation
    both = api.handle_json(json.dumps({**base, "retry_key": "a", "resume": "x"}), registry)
    assert isinstance(both, api.ErrorResponse)
    assert both.details[0].problem.endswith("give resume or retry_key, not both")


@pytest.mark.usefixtures("registry")
def test_a_failed_notification_changes_nothing(
    tmp_path: Path, ci: FakeCi, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = spec_with_secret(tmp_path)
    text = spec.read_text(encoding="utf-8")
    hook = "notify: {when: [warning], to: [{webhook: {url: {env: ALERTS_WEBHOOK}}}]}\n"
    spec.write_text(text + hook, encoding="utf-8")
    monkeypatch.setenv("SHOP_KEY", "key-material")
    monkeypatch.setenv("ALERTS_WEBHOOK", "ftp://hooks.example.com/shop")
    monkeypatch.setenv("FAKE_RUN_URL", "https://ci.example.com/runs/7")
    arguments = (
        "run", "plan,extract", "--spec", str(spec), "--strict", "data=off",
        "--work", str(tmp_path / "work"), "--quiet",
    )  # fmt: skip
    code, out = run("--dry-run", "--ci", "fake-ci", "--ci-job", "build", *arguments)
    assert json.loads(out)["ci"] == {"system": "fake-ci", "job": "build"}
    code, out = run("--ci", "fake-ci", "--ci-job", "build", *arguments)
    assert code == ExitCode.SUCCESS, out
    ((report, _),) = ci.reports
    assert report.outcome is Outcome.WARNING
    warning = capsys.readouterr().err
    assert warning == (
        "warning: a notification failed, webhook 1: its URL must start with https:// or"
        " http:// and name a host\n"
    )
    assert "hooks.example.com" not in warning
    assert "ftp://hooks.example.com/shop" in ci.masked
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--ci-job", "deploy", "version"])


RECOVERY = "notify: {when: [failure, recovery], to: [{webhook: {url: {env: ALERTS_WEBHOOK}}}]}\n"


def test_jobs_record_their_outcomes_for_recoveries(tmp_path: Path) -> None:
    spec = make_spec(tmp_path, RECOVERY)
    production = pipeline(spec, options(JobKind.BUILD, JobKind.PROMOTE, JobKind.PRUNE))
    build, promote, prune = production.jobs
    records = "/srv/work/.datadouble-notify"
    assert build.invocations[0].arguments[:3] == (
        "run",
        "--ci-record",
        f"{records}/shop.build.json",
    )
    assert promote.invocations[0].arguments == (
        "promote", "--ci-record", f"{records}/shop.promote.json", "--spec", "datadouble/shop.yml",
    )  # fmt: skip
    assert [i.arguments[2] for i in prune.invocations] == [
        f"{records}/shop.prune.1.json",
        f"{records}/shop.prune.2.json",
        f"{records}/shop.prune.3.json",
    ]
    assert "/srv/work" in promote.mounts
    assert "/srv/work" in prune.mounts
    staging = pipeline(spec, options(JobKind.FETCH, JobKind.ACTIVATE, runner=None))
    fetch, activate = staging.jobs
    assert spec.fetch is not None
    assert fetch.invocations[0].arguments[2] == str(
        spec.fetch.staging / ".datadouble-notify" / "shop.fetch.json"
    )
    assert activate.invocations[0].arguments[3] is Placeholder.GENERATION
    with pytest.raises(CiError, match="production jobs record in the work directory"):
        pipeline(spec, options(JobKind.PROMOTE, work=None))
    unfetched = spec.model_copy(update={"fetch": None})
    with pytest.raises(CiError, match="record in staging: add the spec's `fetch` section"):
        pipeline(unfetched, options(JobKind.PROVISION, runner=None))
    mailed = make_spec(tmp_path, "notify: {when: [recovery], to: [{email: {to: [a@example.com]}}]}")
    assert (
        "--ci-record"
        not in pipeline(mailed, options(JobKind.PROMOTE)).jobs[0].invocations[0].arguments
    )


@pytest.mark.usefixtures("registry")
def test_bridged_requests_keep_a_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = spec_with_secret(tmp_path)
    spec.write_text(spec.read_text(encoding="utf-8") + RECOVERY, encoding="utf-8")
    monkeypatch.setenv("SHOP_KEY", "key-material")
    monkeypatch.setenv("ALERTS_WEBHOOK", "ftp://hooks.example.com/shop")
    record = tmp_path / "records" / "shop.build.json"
    arguments = (
        "run", "--ci-record", str(record), "plan,extract", "--spec", str(spec),
        "--strict", "data=off", "--work", str(tmp_path / "work"),
    )  # fmt: skip
    code, out = run("--dry-run", "--ci", "fake-ci", "--ci-job", "build", *arguments)
    assert json.loads(out)["ci"] == {"system": "fake-ci", "job": "build", "record": str(record)}
    record.parent.mkdir()
    record.write_text('{"outcome": "failure"}', encoding="utf-8")
    code, out = run("--ci", "fake-ci", "--ci-job", "build", *arguments)
    assert code == ExitCode.SUCCESS, out
    assert json.loads(record.read_text(encoding="utf-8")) == {"outcome": "warning"}
    record.write_text("{}", encoding="utf-8")
    code, out = run("--ci", "fake-ci", "--ci-job", "build", *arguments)
    assert code == ExitCode.SUCCESS, out
    assert json.loads(record.read_text(encoding="utf-8")) == {"outcome": "warning"}


MOUNTED = MountedSource(mounted=MountedSettings(path=PurePosixPath("/etc/datadouble-spec")))
GIT = GitSource(
    git=GitSettings(
        url="https://git.example.com/data/specs.git",
        ref="main",
        path=PurePosixPath("datadouble"),
        credential="SPECS_TOKEN",
    )
)


def init_request(tmp_path: Path, spec: Path, source: JsonValue) -> dict[str, JsonValue]:
    return {
        "command": "ci.init",
        "system": "fake-ci",
        "jobs": ["prune"],
        "side": "non-production",
        "spec": str(spec),
        "output": str(tmp_path / "elsewhere"),
        "spec_source": source,
    }


@pytest.mark.usefixtures("registry")
def test_ci_init_with_a_mounted_spec_directory(tmp_path: Path, ci: FakeCi) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path))
    source: JsonValue = {"mounted": {"path": "/etc/datadouble-spec"}}
    code, out = run("api", stdin=json.dumps(init_request(tmp_path, spec, source)))
    assert code == ExitCode.SUCCESS, out
    (planned,) = ci.pipelines
    assert planned.spec == "/etc/datadouble-spec/shop.yml"
    assert planned.mounted() == MOUNTED.mounted
    assert planned.git() is None
    assert all("/etc/datadouble-spec" in job.mounts for job in planned.jobs)
    assert planned.jobs[0].invocations[0].arguments[:3] == (
        "prune",
        "--spec",
        "/etc/datadouble-spec/shop.yml",
    )
    source = {"mounted": {"path": "/etc/datadouble-spec", "config_map": "shop-spec"}}
    code, out = run("api", stdin=json.dumps(init_request(tmp_path, spec, source)))
    assert code == ExitCode.FAILURE
    assert "a ConfigMap applies only to kubernetes agents" in json.loads(out)["message"]


@pytest.mark.usefixtures("registry")
def test_ci_init_with_a_git_spec_directory(tmp_path: Path, ci: FakeCi) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path))
    source: JsonValue = {
        "git": {
            "url": "https://git.example.com/data/specs.git",
            "ref": "main",
            "path": "datadouble",
            "credential": "SPECS_TOKEN",
        }
    }
    code, out = run("api", stdin=json.dumps(init_request(tmp_path, spec, source)))
    assert code == ExitCode.SUCCESS, out
    assert json.loads(out)["environment"] == ["SPECS_TOKEN"]
    (planned,) = ci.pipelines
    assert planned.spec == f"{SPEC_CLONE}/datadouble/shop.yml"
    assert planned.git() == GIT.git
    assert planned.mounted() is None
    assert all("SPECS_TOKEN" not in job.environment for job in planned.jobs)
    at_root: JsonValue = {"git": {"url": "https://h/a/b", "ref": "v1", "credential": "T"}}
    code, out = run("api", stdin=json.dumps(init_request(tmp_path, spec, at_root)))
    assert code == ExitCode.SUCCESS, out
    assert ci.pipelines[-1].spec == f"{SPEC_CLONE}/shop.yml"


def test_a_git_credential_has_its_own_name(tmp_path: Path) -> None:
    spec = production_spec(tmp_path)
    clashing = GitSource(git=GIT.git.model_copy(update={"credential": "SHOP_KEY"}))
    with pytest.raises(CiError, match="credential SHOP_KEY has the name of a secret"):
        pipeline(spec, replace(options(JobKind.BUILD), spec_source=clashing))


def test_mounted_spec_directories_on_kubernetes(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    kubernetes = replace(options(JobKind.PROMOTE), agent=Agent.KUBERNETES, spec_source=MOUNTED)
    with pytest.raises(CiError, match="name the ConfigMap that holds /etc/datadouble-spec"):
        pipeline(spec, kubernetes)
    mapped = MountedSource(mounted=MOUNTED.mounted.model_copy(update={"config_map": "shop-spec"}))
    planned = pipeline(spec, replace(kubernetes, spec_source=mapped))
    assert planned.mounted() == mapped.mounted
    assert all("/etc/datadouble-spec" not in job.mounts for job in planned.jobs)
    nested = replace(
        kubernetes,
        spec_source=mapped,
        spec_files=(("base.yml", ""), ("sizes/micro.yml", ""), ("shop.yml", "")),
    )
    with pytest.raises(CiError, match=r"reads sizes/micro\.yml from a subdirectory"):
        pipeline(spec, nested)


def test_a_linked_spec_keeps_its_name_in_jobs(tmp_path: Path) -> None:
    real = tmp_path / "repo" / "real" / "shop.yml"
    real.parent.mkdir(parents=True)
    real.write_text("name: shop\n", encoding="utf-8")
    link = tmp_path / "repo" / "datadouble" / "shop-micro.yml"
    link.parent.mkdir()
    link.symlink_to(real)
    root = tmp_path / "repo"
    checkout: SpecSource = SpecSourceKind.CHECKOUT
    assert spec_path(checkout, link, root) == "datadouble/shop-micro.yml"
    assert spec_path(MOUNTED, link, root) == "/etc/datadouble-spec/shop-micro.yml"


def test_spec_sources_are_checked() -> None:
    sources: TypeAdapter[SpecSource] = TypeAdapter(SpecSource)
    assert sources.validate_json('"checkout"') is SpecSourceKind.CHECKOUT
    assert sources.validate_python(MOUNTED) == MOUNTED
    assert sources.validate_python(GIT) == GIT
    git: dict[str, JsonValue] = {"url": "https://h/a/b", "ref": "main", "credential": "T"}
    for bad in (
        3,
        "mounted",
        {"mounted": {"path": "relative"}},
        {"mounted": {"path": "/"}},
        {"mounted": {"path": "/a:b"}},
        {"mounted": {"path": "/etc/s", "url": "https://h/a/b"}},
        {"git": {**git, "path": "../up"}},
        {"git": {**git, "path": "/abs"}},
        {"git": {**git, "url": "https://user:secret@h/a/b"}},
        {"git": {**git, "credential": ""}},
        {"git": {**git, "ref": "--upload-pack=touch /tmp/x"}},
        {"mounted": {"path": "/etc/../srv"}},
        {"mounted": {"path": "/etc/s", "config_map": "Shop_Spec"}},
        {"mounted": {"path": "/etc/s", "config_map": "-shop"}},
        {"mounted": {"path": "/etc/s", "config_map": "a" * 254}},
        {"checkout": {}, "git": git},
    ):
        with pytest.raises(ValidationError):
            sources.validate_json(json.dumps(bad))
    assert credential_name(GIT.git, "github-actions") == "SPECS_TOKEN"
    dashed = GitSettings(url="https://h/a/b", ref="main", credential="specs-read")
    with pytest.raises(CiError, match="github-actions names secrets with letters"):
        credential_name(dashed, "github-actions")


def test_spec_source_options() -> None:
    base = ("--dry-run", "ci", "init", "--system", "x", "--job", "prune", "--spec", "s.yml")
    _, out = run(*base, "--spec-source", "mounted", "--spec-dir", "/etc/s",
                    "--spec-config-map", "shop-spec")  # fmt: skip
    assert json.loads(out)["spec_source"] == {
        "mounted": {"path": "/etc/s", "config_map": "shop-spec"}
    }
    _, out = run(*base, "--spec-source", "git", "--spec-repository", "https://h/a/b",
                    "--spec-ref", "main", "--spec-credential", "T")  # fmt: skip
    assert json.loads(out)["spec_source"] == {
        "git": {"url": "https://h/a/b", "ref": "main", "credential": "T"}
    }
    _, out = run(*base, "--spec-source", "checkout")
    assert json.loads(out)["spec_source"] == "checkout"
    _, out = run(*base)
    assert "spec_source" not in json.loads(out)
    for stray in (
        ("--spec-dir", "/etc/s"),
        ("--spec-source", "mounted", "--spec-dir", "/etc/s", "--spec-ref", "main"),
        ("--spec-source", "git", "--spec-config-map", "shop-spec"),
    ):
        with pytest.raises(SystemExit) as stopped:
            run(*base, *stray)
        assert stopped.value.code == 2


def test_host_path_options(capsys: pytest.CaptureFixture[str]) -> None:
    base = ("--dry-run", "ci", "init", "--system", "x", "--job", "fetch", "--spec", "s.yml")
    _, out = run(*base, "--host-path", "/srv/dd=/mnt/nfs/dd", "--host-path", "/var/a=/b=c")
    assert json.loads(out)["host_paths"] == {"/srv/dd": "/mnt/nfs/dd", "/var/a": "/b=c"}
    _, out = run(*base)
    assert "host_paths" not in json.loads(out)
    for wrong in ("/srv/dd", "srv/dd=/mnt", "/srv/dd=mnt", "=/mnt"):
        with pytest.raises(SystemExit) as stopped:
            run(*base, "--host-path", wrong)
        assert stopped.value.code == 2
        assert "a host path mapping is PATH=HOST" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        run(*base, "--host-path", "/srv/dd=/a", "--host-path", "/srv/dd=/b")
    assert stopped.value.code == 2
    assert "--host-path maps /srv/dd twice" in capsys.readouterr().err


@pytest.mark.usefixtures("registry")
def test_spec_source_problems_name_their_options(tmp_path: Path) -> None:
    spec = write_spec(tmp_path, make_spec(tmp_path))
    base = ("ci", "init", "--system", "fake-ci", "--job", "fetch", "--spec", str(spec))
    code, out = run(*base, "--spec-source", "mounted", "--spec-dir", "etc/spec",
                    "--spec-config-map", "Shop")  # fmt: skip
    assert code == ExitCode.FAILURE
    assert "  spec_source.mounted.path (--spec-dir): " in out
    assert "  spec_source.mounted.config_map (--spec-config-map): " in out
    code, out = run(*base, "--spec-source", "git", "--spec-repository", "https://h/a/b",
                    "--spec-ref=-x")  # fmt: skip
    assert "  spec_source.git.ref (--spec-ref): " in out
    assert "  spec_source.git.credential (--spec-credential): " in out
    source: JsonValue = {"mounted": {"path": "etc/spec"}}
    _, out = run("api", stdin=json.dumps(init_request(tmp_path, spec, source)))
    assert "(--" not in out
    assert json.loads(out)["details"][0]["location"] == "spec_source.mounted.path"
    # A source that is none of the kinds is a problem with spec_source, not the command.
    _, out = run("api", stdin=json.dumps(init_request(tmp_path, spec, "elsewhere")))
    assert json.loads(out)["details"][0]["location"] == "spec_source"


def test_jobs_pin_a_release() -> None:
    assert jobs_release(None, "1.2.3") == "1.2.3"
    assert jobs_release("1.2.0", "1.2.3") == "1.2.0"
    assert jobs_release("1.2.0", "1.2.4.dev3+gabc1234") == "1.2.0"
    with pytest.raises(CiError, match=r"Datadouble 1\.2\.4\.dev3\+gabc1234 is a development"):
        jobs_release(None, "1.2.4.dev3+gabc1234")
    with pytest.raises(CiError, match=r"not 'v1\.2\.0'"):
        jobs_release("v1.2.0", "1.2.3")
    with pytest.raises(CiError, match=r"not '0\.0\.0'"):
        jobs_release("0.0.0", "1.2.3")
    with pytest.raises(CiError, match="is a development version"):
        jobs_release(None, "0.0.0")


@pytest.mark.usefixtures("registry")
def test_ci_init_on_a_development_version(
    tmp_path: Path, ci: FakeCi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A development version refuses to pin itself, and pins the release it is given."""
    monkeypatch.setattr(api, "__version__", "1.2.4.dev3+gabc1234")
    spec = write_spec(tmp_path, production_spec(tmp_path))
    arguments = ("ci", "init", "--system", "fake-ci", "--job", "promote", "--spec", str(spec))
    places = ("--runner", "prod-db", "--output", str(tmp_path / "repo"))
    code, out = run("--json", *arguments, *places)
    assert code != ExitCode.SUCCESS
    assert "is a development version" in json.loads(out)["message"]
    assert ci.pipelines == []
    code, out = run(*arguments, *places, "--release", "1.2.3")
    assert code == ExitCode.SUCCESS, out
    assert ci.pipelines[-1].version == "1.2.3"
    assert ci.pipelines[-1].generator == "1.2.4.dev3+gabc1234"
    assert ci.pipelines[-1].image == "ghcr.io/datadouble/datadouble:v1.2.3"
    assert generated_by(ci.pipelines[-1]) == "Datadouble 1.2.4.dev3+gabc1234, pinning release 1.2.3"
    code, out = run(*arguments, *places, "--release", RELEASED)
    assert code == ExitCode.SUCCESS, out
    assert ci.pipelines[-1].generator == "1.2.4.dev3+gabc1234"
    monkeypatch.setattr(api, "__version__", RELEASED)
    code, out = run(*arguments, *places, "--release", RELEASED)
    assert code == ExitCode.SUCCESS, out
    released = ci.pipelines[-1]
    assert released.generator is None
    assert generated_by(released) == f"Datadouble {RELEASED}"
