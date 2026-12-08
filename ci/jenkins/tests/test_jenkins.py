# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Jenkinsfiles the Jenkins adapter writes, and how it reports a response.

The Jenkinsfiles are compared with the golden files under ``golden/``, which
the conformance suite also checks with Jenkins' declarative validator. To
accept a deliberate change, run the tests with ``DATADOUBLE_UPDATE_GOLDEN=1``
and review the diff.
"""

import json
import os
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest
import yaml

from datadouble.ci import (
    Agent,
    CiError,
    GitSettings,
    GitSource,
    JobKind,
    MountedSettings,
    MountedSource,
    Pipeline,
    PipelineOptions,
    RemoteSettings,
    Report,
    Side,
    SpecSource,
    SpecSourceKind,
    pipeline,
    spec_path,
)
from datadouble.outcome import ExitCode, Outcome
from datadouble.spec import NotifyOn, parse_spec
from datadouble_jenkins import NAME, Jenkins, adapter, pod, render

if TYPE_CHECKING:
    from pydantic import JsonValue

GOLDEN = Path(__file__).parent / "golden"

SPEC = """
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_SOURCE_DSN
store:
  - filesystem:
      path: /srv/datadouble/store
signing:
  cosign:
    key:
      env: SHOP_COSIGN_KEY
trust:
  cosign:
    public_key:
      env: SHOP_COSIGN_PUB
promote:
  to:
    - s3:
        bucket: shop-export
        prefix: "it's"
fetch:
  from:
    s3:
      bucket: shop-export
      prefix: images
  staging: /srv/datadouble/staging
notify:
  when: [failure, warning, recovery]
  to:
    - webhook:
        url:
          env: ALERTS_WEBHOOK
    - email:
        to: [data-team@example.com, oncall@example.com]
replicate:
  using:
    docker-volume: {}
  mode: MODE
  size: 1
"""
EXPORT_S3 = """    - s3:
        bucket: shop-export
        prefix: "it's"
"""
KUBERNETES = (
    SPEC.replace("docker-volume", "k8s-pv")
    + "runtime: {kubernetes: {claim: datadouble, mount: /srv/datadouble"
)


def planned(
    *kinds: JobKind,
    mode: str = "on-demand",
    runner: str | None = "prod-db",
    side: Side | None = None,
    agent: Agent = Agent.DOCKER,
    runtime: str = "",
    cloud: str | None = None,
    source: SpecSource = SpecSourceKind.CHECKOUT,
    export: str | None = None,
    manual: bool = False,
    library_remote: str | None = None,
    host_paths: tuple[tuple[str, str], ...] = (),
) -> Pipeline:
    options = PipelineOptions(
        manual=manual,
        library_remote=library_remote,
        host_paths=host_paths,
        kinds=kinds,
        spec_path=spec_path(source, Path("datadouble/shop.yml"), Path()),
        image="ghcr.io/datadouble/datadouble:v1.2.3",
        version="1.2.3",
        owner="999:999",
        runner=runner,
        work=Path("/srv/datadouble/work"),
        side=side,
        agent=agent,
        cloud=cloud,
        spec_source=source,
    )
    kubernetes = KUBERNETES + runtime + "}}\n"
    text = kubernetes if agent is Agent.KUBERNETES else SPEC
    if export is not None:
        text = text.replace(EXPORT_S3, f"    - filesystem:\n        path: {export}\n")
    return pipeline(parse_spec(text.replace("MODE", mode)), options)


MOUNTED = MountedSource(mounted=MountedSettings(path=PurePosixPath("/etc/datadouble-spec")))
CONFIG_MAP = MountedSource(mounted=MOUNTED.mounted.model_copy(update={"config_map": "shop-spec"}))
GIT = GitSource(
    git=GitSettings(
        url="https://git.example.com/data/specs.git",
        ref="main",
        path=PurePosixPath("datadouble"),
        credential="specs-read",
    )
)
ON_DEMAND = (JobKind.FETCH, JobKind.PROVISION, JobKind.RELEASE, JobKind.PRUNE, JobKind.ACTIVATE)
SCENARIOS = {
    "production": planned(JobKind.BUILD, JobKind.PROMOTE, JobKind.PRUNE, JobKind.LOCK),
    "mirror": planned(
        JobKind.BUILD,
        JobKind.PROMOTE,
        library_remote="https://git.example.com/mirrors/datadouble.git",
    ),
    "manual": planned(JobKind.BUILD, JobKind.PROMOTE, JobKind.PRUNE, JobKind.LOCK, manual=True),
    "on-demand": planned(*ON_DEMAND, runner="staging,linux"),
    "pool": planned(
        JobKind.FETCH, JobKind.PROVISION, JobKind.RELEASE, mode="pool", runner="staging"
    ),
    "kubernetes-production": planned(
        JobKind.BUILD,
        JobKind.PROMOTE,
        JobKind.PRUNE,
        JobKind.LOCK,
        runner="shop-production",
        cloud="prod-k8s",
        agent=Agent.KUBERNETES,
        runtime=", image_pull_secrets: [registry]",
    ),
    "kubernetes-export-claim": planned(
        JobKind.BUILD,
        JobKind.PROMOTE,
        JobKind.PRUNE,
        JobKind.LOCK,
        runner="shop-production",
        agent=Agent.KUBERNETES,
        runtime=", claims: [{claim: shop-export, mount: /export}]",
        export="/export/shop",
    ),
    "kubernetes-export-claim-non-production": planned(
        *ON_DEMAND,
        runner="shop-staging",
        agent=Agent.KUBERNETES,
        runtime=", claims: [{claim: shop-export, mount: /export}]",
        export="/export/shop",
    ),
    "kubernetes-on-demand": planned(
        *ON_DEMAND, runner="shop-staging", agent=Agent.KUBERNETES, runtime=", node: worker-3"
    ),
    "kubernetes-placement": planned(
        *ON_DEMAND,
        runner="shop-staging",
        agent=Agent.KUBERNETES,
        runtime=(
            ", node_selector: {kubernetes.io/hostname: worker-3, pool: batch}, tolerations:"
            " [{key: pool, operator: Equal, value: batch, effect: NoSchedule},"
            " {key: node.kubernetes.io/unreachable, effect: NoExecute, tolerationSeconds: 30}]"
        ),
    ),
    "mounted": planned(JobKind.FETCH, mode="pool", runner="staging", source=MOUNTED),
    "git": planned(JobKind.BUILD, JobKind.PROMOTE, source=GIT),
    "kubernetes-mounted": planned(
        JobKind.FETCH, runner="shop-staging", agent=Agent.KUBERNETES, source=CONFIG_MAP
    ),
    "kubernetes-git": planned(
        JobKind.FETCH, runner="shop-staging", agent=Agent.KUBERNETES, source=GIT
    ),
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_jenkinsfiles_match_the_golden_files(scenario: str) -> None:
    directory = GOLDEN / scenario
    generated = {
        f"{f.path.name}.golden": f.content for f in Jenkins().generate(SCENARIOS[scenario])
    }
    if os.environ.get("DATADOUBLE_UPDATE_GOLDEN"):
        directory.mkdir(parents=True, exist_ok=True)
        for old in directory.glob("*.golden"):
            old.unlink()
        for name, content in generated.items():
            (directory / name).write_text(content, encoding="utf-8")
    on_disk = {path.name: path.read_text(encoding="utf-8") for path in directory.glob("*.golden")}
    assert generated == on_disk


def jenkinsfile(scenario: str, kind: JobKind) -> str:
    planned_jobs = SCENARIOS[scenario]
    (job,) = [job for job in planned_jobs.jobs if job.kind is kind]
    return render(planned_jobs, job)


def test_production_jenkinsfiles() -> None:
    build = jenkinsfile("production", JobKind.BUILD)
    assert "library(identifier: 'datadouble@v1.2.3', retriever: modernSCM(" in build
    assert "libraryPath: 'ci/jenkins/'" in build
    assert "agent { label 'prod-db' }" in build
    assert "cron('TZ=UTC\\n0 2 * * 1')" in build
    assert "(params.RETRY_KEY ?: env.BUILD_TAG)" in build
    assert "string(credentialsId: 'COSIGN_PASSWORD', variable: 'COSIGN_PASSWORD')" in build
    assert "timeout(time: 720, unit: 'MINUTES')" in build
    promote = jenkinsfile("production", JobKind.PROMOTE)
    assert (
        "upstream(upstreamProjects: 'datadouble-shop-build',"
        " threshold: hudson.model.Result.UNSTABLE)"
    ) in promote
    assert "'it\\'s'" not in promote  # the prefix is in the spec, not the Jenkinsfile
    prune = jenkinsfile("production", JobKind.PRUNE)
    assert "stage('datadouble prune 1')" in prune
    assert "(params.DRY_RUN ? '--dry-run' : '')" in prune
    assert "COSIGN_PASSWORD" not in prune
    assert "string(credentialsId: 'ALERTS_WEBHOOK', variable: 'ALERTS_WEBHOOK')" in prune
    assert "job: 'prune'," in prune


def test_email_is_mailed_after_the_build() -> None:
    planned_jobs = SCENARIOS["production"]
    build = render(planned_jobs, planned_jobs.jobs[0])
    post = build[build.index("    post {") :]
    mail = (
        "mail(to: 'data-team@example.com, oncall@example.com',"
        " subject: 'Datadouble shop build: {0}', body: 'Datadouble shop build: {0}.'"
        " + (env.BUILD_URL ? ' The run: ' + env.BUILD_URL : ''))"
    )
    for condition, said in (
        ("failure", "failure"),
        ("aborted", "aborted"),
        ("unstable", "unstable"),
        ("fixed", "recovered"),
    ):
        assert f"        {condition} {{\n            script {{\n                try {{\n" in post
        assert mail.format(said) in post
    assert 'echo "notify\'s email could not be sent"' in post
    assert planned_jobs.notify is not None
    failures = replace(
        planned_jobs, notify=planned_jobs.notify.model_copy(update={"when": (NotifyOn.FAILURE,)})
    )
    only = render(failures, failures.jobs[0])
    assert "failure {" in only
    assert "unstable {" not in only
    assert "fixed {" not in only
    webhooks = planned_jobs.notify.model_copy(update={"to": planned_jobs.notify.to[:1]})
    assert "post {" not in render(replace(planned_jobs, notify=webhooks), planned_jobs.jobs[0])
    assert "post {" not in render(replace(planned_jobs, notify=None), planned_jobs.jobs[0])


def test_request_jenkinsfiles() -> None:
    release = jenkinsfile("on-demand", JobKind.RELEASE)
    assert "string(name: 'OWNER'" in release
    assert "when { expression { params.OWNER } }" in release
    assert "when { expression { !params.OWNER } }" in release
    assert "agent { label 'staging && linux' }" in release
    activate = jenkinsfile("on-demand", JobKind.ACTIVATE)
    record = "'/srv/datadouble/staging/.datadouble-notify/shop.activate.json'"
    assert f"['activate', '--ci-record', {record}, params.GENERATION, '--spec'," in activate


def test_quoting() -> None:
    planned_jobs = SCENARIOS["production"]
    build = replace(planned_jobs.jobs[0], mounts=("/srv/it's\\here",))
    assert "mounts: ['/srv/it\\'s\\\\here']" in render(planned_jobs, build)


def test_instructions() -> None:
    jenkins = Jenkins()
    production = jenkins.instructions(SCENARIOS["production"])
    assert production[0] == (
        "create the Pipeline job datadouble-shop-build, running"
        " jenkins/datadouble-shop-build.Jenkinsfile from this repository (Pipeline script from"
        " SCM), and build it once so Jenkins reads its triggers"
    )
    assert production[-1] == "add each variable above as a Secret text credential with that ID"
    requests = jenkins.instructions(SCENARIOS["on-demand"])
    assert requests[-1].startswith(
        "start datadouble-shop-provision and datadouble-shop-release from each request's own"
    )
    quiet = jenkins.instructions(planned(JobKind.PRUNE, runner="staging", side=Side.NON_PRODUCTION))
    assert len(quiet) == 2
    silent = planned(JobKind.PRUNE, runner="staging", side=Side.NON_PRODUCTION)
    silent = replace(
        silent, notify=None, jobs=tuple(replace(job, environment=()) for job in silent.jobs)
    )
    assert len(jenkins.instructions(silent)) == 1
    assert "withCredentials" not in render(silent, silent.jobs[0])


def test_labels_are_required() -> None:
    with pytest.raises(CiError, match="name the agent labels"):
        Jenkins().generate(planned(JobKind.FETCH, runner=None))


def test_run_time() -> None:
    jenkins = Jenkins()
    assert jenkins.vendor_hosted({"RUNNER_ENVIRONMENT": "github-hosted"}) is None
    jenkins.mask("nothing happens")
    assert jenkins.run_url({"BUILD_URL": "https://jenkins.example.com/job/x/7/"}) == (
        "https://jenkins.example.com/job/x/7/"
    )
    assert jenkins.run_url({}) is None


def report(outcome: Outcome, **outputs: str) -> Report:
    fields = {"outcome": str(outcome), **outputs}
    return Report(command="run", outcome=outcome, outputs=fields, summary="")


def test_reports(tmp_path: Path) -> None:
    jenkins = Jenkins()
    assert jenkins.report(report(Outcome.SUCCESS, generation="0193"), tmp_path) is ExitCode.SUCCESS
    assert (tmp_path / "outputs").read_text() == "outcome=success\ngeneration=0193\n"
    assert jenkins.report(report(Outcome.WARNING, note="two\nlines"), tmp_path) is ExitCode.WARNING
    assert (tmp_path / "outputs").read_text() == "outcome=warning\n"
    assert jenkins.report(report(Outcome.FAILURE), None) is ExitCode.FAILURE


def test_the_entry_point() -> None:
    assert adapter().name == NAME == "jenkins"
    assert adapter().agents == (Agent.DOCKER, Agent.KUBERNETES)
    assert not adapter().identity_token


def test_kubernetes_jenkinsfiles() -> None:
    build = jenkinsfile("kubernetes-production", JobKind.BUILD)
    assert "        kubernetes {\n            cloud 'prod-k8s'\n" in build
    assert "            namespace 'shop-production'\n            yaml '''\n" in build
    assert "label" not in build
    assert "container: 'datadouble'," in build
    assert "image:" not in build.split("stages {")[1]
    assert "mounts:" not in build
    assert "withCredentials([string(credentialsId: 'ALERTS_WEBHOOK'" in build
    assert "string(credentialsId: 'COSIGN_PASSWORD'" in build
    assert "    job: 'build',\n                        container: 'datadouble'," in build
    lock = jenkinsfile("kubernetes-production", JobKind.LOCK)
    assert "artifacts: 'datadouble-lock'," in lock
    assert "post {" in lock
    fetch = jenkinsfile("kubernetes-on-demand", JobKind.FETCH)
    assert "cloud" not in fetch
    assert "namespace 'shop-staging'" in fetch
    assert "kubernetes.io/hostname: worker-3" in fetch


def test_kubernetes_pods() -> None:
    production = SCENARIOS["kubernetes-production"]
    manifest = pod(production, production.jobs[0])
    rendered = jenkinsfile("kubernetes-production", JobKind.BUILD)
    embedded = rendered.split("yaml '''\n")[1].split("'''")[0]
    assert yaml.safe_load(embedded) == manifest
    spec = manifest["spec"]
    assert isinstance(spec, dict)
    assert spec["serviceAccountName"] == "datadouble-shop-production"
    assert "securityContext" not in spec
    assert spec["imagePullSecrets"] == [{"name": "registry"}]
    assert spec["volumes"] == [
        {"name": "work", "persistentVolumeClaim": {"claimName": "datadouble"}},
        {"name": "boundary", "configMap": {"name": "datadouble-boundary", "optional": True}},
        {"name": "ssh", "configMap": {"name": "datadouble-ssh-known-hosts", "optional": True}},
    ]
    assert "nodeSelector" not in spec
    containers = spec["containers"]
    assert isinstance(containers, list)
    agent, container = containers
    assert agent == {
        "name": "jnlp",
        "command": [
            "/bin/sh",
            "-c",
            'umask 0000 && exec /usr/local/bin/jenkins-agent "$@"',
            "jenkins-agent",
        ],
        "volumeMounts": [{"name": "ssh", "mountPath": "/home/jenkins/.ssh", "readOnly": True}],
    }
    assert container == {
        "name": "datadouble",
        "image": "ghcr.io/datadouble/datadouble:v1.2.3",
        "command": ["sleep"],
        "args": ["infinity"],
        "securityContext": {
            "runAsUser": 999,
            "runAsGroup": 999,
            "runAsNonRoot": True,
            "allowPrivilegeEscalation": False,
        },
        "volumeMounts": [
            {"name": "work", "mountPath": "/srv/datadouble"},
            {"name": "boundary", "mountPath": "/etc/datadouble-boundary", "readOnly": True},
        ],
    }


def claim_volumes(planned_jobs: Pipeline, kind: JobKind) -> list[str]:
    """The other claims a job's pod mounts, by name."""
    (job,) = [job for job in planned_jobs.jobs if job.kind is kind]
    volumes = yaml.safe_load(yaml.safe_dump(pod(planned_jobs, job)))["spec"]["volumes"]
    return [
        v["persistentVolumeClaim"]["claimName"] for v in volumes if v["name"].startswith("claim-")
    ]


def test_the_export_on_a_claim_of_its_own() -> None:
    exported = SCENARIOS["kubernetes-export-claim"]
    (promote,) = [job for job in exported.jobs if job.kind is JobKind.PROMOTE]
    spec = pod(exported, promote)["spec"]
    assert isinstance(spec, dict)
    volumes = spec["volumes"]
    assert isinstance(volumes, list)
    assert volumes[:2] == [
        {"name": "work", "persistentVolumeClaim": {"claimName": "datadouble"}},
        {"name": "claim-1", "persistentVolumeClaim": {"claimName": "shop-export"}},
    ]
    containers = spec["containers"]
    assert isinstance(containers, list)
    container = containers[1]
    assert isinstance(container, dict)
    assert container["volumeMounts"] == [
        {"name": "work", "mountPath": "/srv/datadouble"},
        {"name": "claim-1", "mountPath": "/export"},
        {"name": "boundary", "mountPath": "/etc/datadouble-boundary", "readOnly": True},
    ]
    # Only the jobs with paths on the claim mount it.
    assert claim_volumes(exported, JobKind.PRUNE) == ["shop-export"]
    assert claim_volumes(exported, JobKind.BUILD) == []
    assert claim_volumes(exported, JobKind.LOCK) == []
    steps = Jenkins().instructions(exported)
    assert steps[3] == (
        "in shop-production, create the PersistentVolumeClaim shop-export, holding /export,"
        " owned by 999:999; the pods of the jobs with paths on it mount it, and engine pods"
        " never do"
    )
    # One spec serves both sides, and the other side has no such claim.
    staging = SCENARIOS["kubernetes-export-claim-non-production"]
    assert all(claim_volumes(staging, job.kind) == [] for job in staging.jobs)
    assert not any("shop-export" in step for step in Jenkins().instructions(staging))
    build, *others = exported.jobs
    stored = replace(build, mounts=(*build.mounts, "/export/store"))
    with pytest.raises(CiError, match=r"build starts engine pods.*/export/store \(shop-export\)"):
        pod(replace(exported, jobs=(stored, *others)), stored)


def test_the_library_from_a_mirror() -> None:
    build = jenkinsfile("mirror", JobKind.BUILD)
    assert "remote: 'https://git.example.com/mirrors/datadouble.git']," in build
    assert "github.com" not in build.split("pipeline {")[0]


def test_manual_jobs_are_built_by_hand() -> None:
    steps = Jenkins().instructions(SCENARIOS["manual"])
    assert steps[1] == (
        "create the Pipeline job datadouble-shop-promote, running"
        " jenkins/datadouble-shop-promote.Jenkinsfile from this repository (Pipeline script from"
        " SCM), and build it once so Jenkins reads its parameters; with --manual, nothing else"
        " starts it"
    )
    assert "parameters, a dry run by default; with --manual" in steps[2]
    promote = jenkinsfile("manual", JobKind.PROMOTE)
    assert "triggers {" not in promote
    assert "upstream(" not in promote
    prune = jenkinsfile("manual", JobKind.PRUNE)
    assert "booleanParam(name: 'DRY_RUN', defaultValue: true," in prune
    assert "(params.DRY_RUN == false ? '' : '--dry-run')" in prune
    on_demand = planned(*ON_DEMAND, runner="staging", manual=True)
    requested = Jenkins().instructions(on_demand)
    assert requested[1].endswith("parameters; requests start it after that")


def test_kubernetes_instructions() -> None:
    jenkins = Jenkins()
    production = jenkins.instructions(SCENARIOS["kubernetes-production"])
    assert production[0] == (
        "keep the production side in its own namespace, shop-production, apart from the other"
        " side's, ideally in its own cluster: its claim holds that side's data"
    )
    assert production[1] == (
        "install the Kubernetes plugin and set up the cloud prod-k8s, whose credentials need a"
        " Role in shop-production allowing create, delete, get, list, patch, update and watch"
        " on pods; create and get on pods/exec; get, list and watch on pods/log; and watch on"
        " events"
    )
    assert production[2] == (
        "in shop-production, create the PersistentVolumeClaim datadouble (ReadWriteMany, or"
        " ReadWriteOnce with one node named by the runtime's node or node_selector, so every"
        " pod runs on it), holding /srv/datadouble, owned by 999:999"
    )
    assert "service account datadouble-shop-production" in production[3]
    assert production[3] == (
        "in shop-production, create the service account datadouble-shop-production, bound to a"
        " Role allowing get, list, watch, create, delete and patch on pods, pods/log, pods/exec,"
        " pods/portforward and secrets; and get and list on persistentvolumeclaims"
    )
    assert production[4].startswith("inside the production boundary only, create the ConfigMap")
    assert production[5].startswith(
        "if Jenkins checks the repository out over SSH, create the ConfigMap"
        " datadouble-ssh-known-hosts in shop-production"
    )
    assert production[6].startswith("create the Pipeline job datadouble-shop-build")
    on_demand = jenkins.instructions(SCENARIOS["kubernetes-on-demand"])
    assert "its default cloud" in on_demand[1]
    assert "ReadWriteOnce is enough" in on_demand[2]
    assert on_demand[4].endswith(
        "ClusterRole allowing get, list, watch, create, delete and patch on persistentvolumes"
    )
    assert not any("datadouble-boundary" in step for step in on_demand)


def kubernetes(*kinds: JobKind, spec: str, runner: str | None = "shop-staging") -> Pipeline:
    options = PipelineOptions(
        kinds=kinds,
        spec_path="datadouble/shop.yml",
        image="ghcr.io/datadouble/datadouble:v1.2.3",
        version="1.2.3",
        owner="999:999",
        runner=runner,
        agent=Agent.KUBERNETES,
    )
    return pipeline(parse_spec(spec.replace("MODE", "pool")), options)


def test_kubernetes_pods_run_as_a_named_service_account() -> None:
    """An existing account the side already has, for a spec tried under another name."""
    on_demand = replace(SCENARIOS["kubernetes-on-demand"], service_account="datadouble-staging")
    rendered = render(on_demand, on_demand.jobs[0])
    assert "              serviceAccountName: datadouble-staging\n" in rendered
    spec = pod(on_demand, on_demand.jobs[0])["spec"]
    assert isinstance(spec, dict)
    assert spec["serviceAccountName"] == "datadouble-staging"
    steps = Jenkins().instructions(on_demand)
    assert steps[3] == (
        "in shop-staging, make sure the service account datadouble-staging, which you manage,"
        " is bound to a Role allowing get, list, watch, create, delete and patch on pods,"
        " pods/log, pods/exec, pods/portforward and secrets; and get and list on"
        " persistentvolumeclaims"
    )
    assert steps[4].startswith("for the k8s-pv replicate adapter, also bind datadouble-staging")
    assert not any("datadouble-shop-non-production" in step for step in steps)


def test_kubernetes_needs_a_namespace() -> None:
    with pytest.raises(CiError, match=r"name the Kubernetes namespace the jobs' pods run in"):
        Jenkins().generate(kubernetes(JobKind.FETCH, spec=SPEC, runner=None))


def test_kubernetes_without_engines_needs_no_runtime() -> None:
    fetching = kubernetes(JobKind.FETCH, JobKind.ACTIVATE, spec=SPEC)
    manifest = json.dumps(pod(fetching, fetching.jobs[0]))
    assert '"mountPath": "/srv/datadouble/staging"' in manifest
    assert "nodeSelector" not in manifest


PLACED = (
    ", node: worker-3, node_selector: {pool: batch},"
    " tolerations: [{key: pool, operator: Exists, effect: NoSchedule}]}}\n"
)


def test_kubernetes_placement() -> None:
    """Every agent pod runs where the runtime places its pods, engines or not."""
    placed = SCENARIOS["kubernetes-placement"]
    selector = {"kubernetes.io/hostname": "worker-3", "pool": "batch"}
    tolerations: list[JsonValue] = [
        {"key": "pool", "operator": "Equal", "value": "batch", "effect": "NoSchedule"},
        {"key": "node.kubernetes.io/unreachable", "effect": "NoExecute", "tolerationSeconds": 30},
    ]
    for job in placed.jobs:
        spec = pod(placed, job)["spec"]
        assert isinstance(spec, dict)
        assert spec["nodeSelector"] == selector
        assert spec["tolerations"] == tolerations
    assert "ReadWriteOnce is enough" in Jenkins().instructions(placed)[2]
    # fetch and activate start no engines, so nothing else reads the runtime.
    fetching = kubernetes(JobKind.FETCH, JobKind.ACTIVATE, spec=KUBERNETES + PLACED)
    spec = pod(fetching, fetching.jobs[0])["spec"]
    assert isinstance(spec, dict)
    assert spec["nodeSelector"] == {"kubernetes.io/hostname": "worker-3", "pool": "batch"}
    assert spec["tolerations"] == [{"key": "pool", "operator": "Exists", "effect": "NoSchedule"}]
    assert "ReadWriteOnce is enough" in Jenkins().instructions(fetching)[2]
    pooled = kubernetes(JobKind.FETCH, spec=KUBERNETES + ", node_selector: {pool: batch}}}\n")
    assert "ReadWriteMany" in Jenkins().instructions(pooled)[2]
    clashing = kubernetes(
        JobKind.FETCH,
        spec=KUBERNETES + ", node: a, node_selector: {kubernetes.io/hostname: b}}}\n",
    )
    with pytest.raises(CiError, match="node is a, but node_selector"):
        Jenkins().generate(clashing)


def test_kubernetes_engines_need_the_kubernetes_runtime() -> None:
    docker = kubernetes(JobKind.PROVISION, JobKind.RELEASE, spec=SPEC)
    with pytest.raises(CiError, match="provision, release start engine software"):
        Jenkins().generate(docker)
    other = replace(docker, runtime={"docker": {"network": "host"}})
    with pytest.raises(CiError, match="the spec's runtime must be kubernetes"):
        Jenkins().instructions(other)
    missing = replace(docker, runtime={"kubernetes": {"node": "worker-3"}})
    with pytest.raises(CiError, match="settings are invalid: claim, mount"):
        Jenkins().generate(missing)
    elsewhere: dict[str, JsonValue] = {
        "namespace": "shop-production",
        "claim": "datadouble",
        "mount": "/srv",
    }
    with pytest.raises(
        CiError, match=r"namespace is shop-production, but the non-production side's pods run in"
    ):
        Jenkins().generate(replace(docker, runtime={"kubernetes": elsewhere}))
    own = replace(docker, runtime={"kubernetes": {**elsewhere, "namespace": "shop-staging"}})
    assert "namespace 'shop-staging'" in Jenkins().generate(own)[0].content
    claim: dict[str, JsonValue] = {"claim": "work", "mount": "/srv"}
    with pytest.raises(CiError, match="must name the claim datadouble"):
        Jenkins().generate(replace(docker, runtime={"kubernetes": claim}))
    relative: dict[str, JsonValue] = {
        "namespace": "shop-staging",
        "claim": "datadouble",
        "mount": "srv",
    }
    with pytest.raises(CiError, match="must be an absolute path"):
        Jenkins().generate(replace(docker, runtime={"kubernetes": relative}))


def test_kubernetes_paths_must_be_on_the_claim() -> None:
    settings: dict[str, JsonValue] = {
        "namespace": "shop-production",
        "claim": "datadouble",
        "mount": "/srv/datadouble/work",
    }
    elsewhere = replace(SCENARIOS["kubernetes-production"], runtime={"kubernetes": settings})
    with pytest.raises(
        CiError, match=r"mounted at /srv/datadouble/work, or on a claim .*on neither"
    ):
        Jenkins().generate(elsewhere)


NFS = """
name: shop
sources:
  app:
    engine: postgres
fetch:
  from:
    s3:
      bucket: shop-export
      prefix: /exports/images
  staging: /srv/datadouble/staging
runtime:
  kubernetes:
    claim: datadouble
    mount: /srv/datadouble
replicate:
  using:
    k8s-pv:
      path: /srv/datadouble/clones
      nfs:
        server: nfs.example.com
        path: /exports/datadouble/clones
  mode: pool
  size: 1
"""
NFS_JOBS = (JobKind.FETCH, JobKind.PROVISION, JobKind.RELEASE, JobKind.PRUNE, JobKind.ACTIVATE)
REMOTE = RemoteSettings(stores={"s3": (("prefix",),)}, replicators={"k8s-pv": (("nfs", "path"),)})


def nfs_pipeline(agent: Agent, remote: RemoteSettings) -> Pipeline:
    options = PipelineOptions(
        kinds=NFS_JOBS,
        spec_path="datadouble/shop.yml",
        image="ghcr.io/datadouble/datadouble:v1.2.3",
        version="1.2.3",
        owner="999:999",
        runner="shop-staging",
        agent=agent,
        remote=remote,
    )
    return pipeline(parse_spec(NFS), options)


def test_kubernetes_agents_leave_remote_paths_off_the_claim() -> None:
    # Unless k8s-pv declares nfs.path remote, it looks like a path the job opens.
    with pytest.raises(CiError, match=r"these are on neither: /exports/datadouble/clones"):
        Jenkins().generate(nfs_pipeline(Agent.KUBERNETES, RemoteSettings()))
    planned = nfs_pipeline(Agent.KUBERNETES, REMOTE)
    assert {job.kind: job.mounts for job in planned.jobs}[JobKind.PRUNE] == (
        "/srv/datadouble/clones",
        "/srv/datadouble/staging",
    )
    provision = Jenkins().generate(planned)[1].content
    assert "mountPath: /srv/datadouble\n" in provision
    assert "/exports" not in provision


def test_docker_agents_leave_remote_paths_unmounted() -> None:
    planned = nfs_pipeline(Agent.DOCKER, REMOTE)
    prune = render(planned, planned.jobs[3])
    assert "mounts: ['/srv/datadouble/clones', '/srv/datadouble/staging']," in prune
    assert "/exports" not in prune


def test_docker_agents_bind_mapped_paths_from_elsewhere() -> None:
    nfs = (("/srv/datadouble", "/mnt/nfs/datadouble"),)
    planned_fetch = planned(JobKind.FETCH, runner="staging", host_paths=nfs)
    fetch = render(planned_fetch, planned_fetch.jobs[0])
    assert "mounts: ['/mnt/nfs/datadouble/staging:/srv/datadouble/staging']," in fetch
    plain = planned(JobKind.FETCH, runner="staging")
    assert "mounts: ['/srv/datadouble/staging']," in render(plain, plain.jobs[0])


def test_another_docker_command_and_socket() -> None:
    changed = replace(SCENARIOS["production"], docker="podman", docker_socket="/run/d.sock")
    build = render(changed, changed.jobs[0])
    assert "    docker: 'podman',\n" in build
    assert "    dockerSocket: '/run/d.sock',\n" in build
    assert "docker:" not in jenkinsfile("production", JobKind.BUILD)


def test_a_spec_from_another_repository() -> None:
    jenkins = Jenkins()
    build = render(SCENARIOS["git"], SCENARIOS["git"].jobs[0])
    assert (
        "        stage('spec') {\n"
        "            steps {\n"
        "                dir('.datadouble-spec') {\n"
        "                    checkout scmGit(branches: [[name: 'main']], userRemoteConfigs:"
        " [[url: 'https://git.example.com/data/specs.git', credentialsId: 'specs-read']])\n"
    ) in build
    assert build.index("stage('spec')") < build.index("stage('datadouble run')")
    assert "'.datadouble-spec/datadouble/shop.yml'" in build
    assert "credentialsId: 'specs-read', variable" not in build
    steps = jenkins.instructions(SCENARIOS["git"])
    assert (
        "add each variable above but specs-read as a Secret text credential with that ID" in steps
    )
    assert steps[-1].startswith("add specs-read as a credential the Git plugin can clone")
    alone = replace(
        SCENARIOS["git"],
        jobs=tuple(replace(job, environment=()) for job in SCENARIOS["git"].jobs),
    )
    assert not any("Secret text" in step for step in jenkins.instructions(alone))


def test_a_tag_or_a_commit_of_another_repository() -> None:
    for ref in ("refs/tags/v1.2", "0123456789abcdef0123456789abcdef01234567"):
        source = GitSource(git=GIT.git.model_copy(update={"ref": ref}))
        planned_jobs = planned(JobKind.PROMOTE, source=source)
        assert f"checkout scmGit(branches: [[name: '{ref}']]," in render(
            planned_jobs, planned_jobs.jobs[0]
        )


def test_a_mounted_spec_directory() -> None:
    fetch = render(SCENARIOS["mounted"], SCENARIOS["mounted"].jobs[0])
    assert "mounts: ['/etc/datadouble-spec', " in fetch
    assert "'/etc/datadouble-spec/shop.yml'" in fetch
    steps = Jenkins().instructions(SCENARIOS["kubernetes-mounted"])
    assert (
        "in shop-staging, keep the ConfigMap shop-spec holding the spec's directory, one key per"
        " file name: shop.yml, the specs it extends and its lock; the pods mount it read-only at"
        " /etc/datadouble-spec"
    ) in steps
    assert not any(
        "ConfigMap shop-spec" in step for step in Jenkins().instructions(SCENARIOS["mounted"])
    )
    mounted = SCENARIOS["kubernetes-mounted"]
    text = json.dumps(pod(mounted, mounted.jobs[0]))
    assert '{"name": "spec", "configMap": {"name": "shop-spec"}}' in text
    assert '{"name": "spec", "mountPath": "/etc/datadouble-spec", "readOnly": true}' in text
