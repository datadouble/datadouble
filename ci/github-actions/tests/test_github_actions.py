# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Workflows the GitHub Actions adapter writes, and how it reports a response.

The workflows are compared with the golden files under ``golden/``, which
``make lint-workflows`` also checks with actionlint. To accept a deliberate
change, run the tests with ``DATADOUBLE_UPDATE_GOLDEN=1`` and review the diff.
"""

import inspect
import io
import os
import re
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest
import yaml

from datadouble import api
from datadouble.ci import (
    Agent,
    CiError,
    GitSettings,
    GitSource,
    HostPath,
    JobKind,
    MountedSettings,
    MountedSource,
    Pipeline,
    PipelineOptions,
    Report,
    Side,
    SpecSource,
    SpecSourceKind,
    pipeline,
    spec_path,
)
from datadouble.outcome import ExitCode, Outcome
from datadouble.spec import NotifyOn, Spec, parse_spec
from datadouble_github_actions import NAME, GitHubActions, adapter, render

GOLDEN = Path(__file__).parent / "golden"

SPEC = """
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_SOURCE_DSN
secrets:
  anonymization_key:
    env: SHOP_ANONYMIZATION_KEY
store:
  - filesystem:
      path: /srv/datadouble/store
signing:
  cosign:
    keyless: true
trust:
  cosign:
    identity: "https://github.com/example/shop/.github/workflows/x.yml@refs/heads/main"
    issuer: "https://token.actions.githubusercontent.com"
promote:
  to:
    - s3:
        bucket: shop-export
        prefix: images
fetch:
  from:
    s3:
      bucket: shop-export
      prefix: images
  staging: /srv/datadouble/staging
notify:
  when: [failure, warning]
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
announce:
  - ci-outputs: {}
"""

ACTION = Path(__file__).resolve().parents[1]


def spec(mode: str = "on-demand") -> Spec:
    return parse_spec(SPEC.replace("MODE", mode))


def planned(
    *kinds: JobKind,
    mode: str = "on-demand",
    runner: str | None = "prod-db",
    side: Side | None = None,
    source: SpecSource = SpecSourceKind.CHECKOUT,
    manual: bool = False,
) -> Pipeline:
    options = PipelineOptions(
        manual=manual,
        kinds=kinds,
        spec_path=spec_path(source, Path("datadouble/shop.yml"), Path()),
        spec_source=source,
        image="ghcr.io/datadouble/datadouble:v1.2.3",
        version="1.2.3",
        owner="999:999",
        runner=runner,
        work=Path("/srv/datadouble/work"),
        side=side,
    )
    return pipeline(spec(mode), options)


def github() -> tuple[GitHubActions, io.StringIO]:
    stream = io.StringIO()
    return GitHubActions({}, stream), stream


MOUNTED = MountedSource(mounted=MountedSettings(path=PurePosixPath("/etc/datadouble-spec")))


def git(url: str = "https://github.com/example/specs.git") -> GitSource:
    settings = GitSettings(
        url=url, ref="main", path=PurePosixPath("datadouble"), credential="SPECS_TOKEN"
    )
    return GitSource(git=settings)


SCENARIOS = {
    "production": planned(JobKind.BUILD, JobKind.PROMOTE, JobKind.PRUNE, JobKind.LOCK),
    "manual": planned(JobKind.BUILD, JobKind.PROMOTE, JobKind.PRUNE, JobKind.LOCK, manual=True),
    "on-demand": planned(
        JobKind.FETCH,
        JobKind.PROVISION,
        JobKind.RELEASE,
        JobKind.PRUNE,
        JobKind.ACTIVATE,
        runner="staging,linux",
    ),
    "pool": planned(JobKind.FETCH, JobKind.PROVISION, mode="pool", runner=None),
    "mounted": planned(JobKind.FETCH, JobKind.PROVISION, mode="pool", source=MOUNTED),
    "git": planned(JobKind.BUILD, JobKind.PROMOTE, source=git()),
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_workflows_match_the_golden_files(scenario: str) -> None:
    ci, _ = github()
    directory = GOLDEN / scenario
    generated = {
        f"{file.path.name}.golden": file.content for file in ci.generate(SCENARIOS[scenario])
    }
    if os.environ.get("DATADOUBLE_UPDATE_GOLDEN"):
        directory.mkdir(parents=True, exist_ok=True)
        for old in directory.glob("*.golden"):
            old.unlink()
        for name, content in generated.items():
            (directory / name).write_text(content, encoding="utf-8")
    on_disk = {path.name: path.read_text(encoding="utf-8") for path in directory.glob("*.golden")}
    assert generated == on_disk
    for file in ci.generate(SCENARIOS[scenario]):
        assert str(file.path).startswith(".github/workflows/datadouble-shop-")


def test_workflows_say_what_they_do() -> None:
    ci, _ = github()
    files = {
        file.path.name: yaml.safe_load(file.content)
        for file in ci.generate(SCENARIOS["production"])
    }
    build = files["datadouble-shop-build.yml"]
    assert build["permissions"] == {"contents": "read", "id-token": "write"}
    (job,) = build["jobs"].values()
    assert job["runs-on"] == ["self-hosted", "prod-db"]
    assert job["timeout-minutes"] == 720
    step = job["steps"][1]
    assert step["uses"] == "datadouble/datadouble/ci/github-actions@v1.2.3"
    assert step["env"] == {
        "ALERTS_WEBHOOK": "${{ secrets.ALERTS_WEBHOOK }}",
        "SHOP_ANONYMIZATION_KEY": "${{ secrets.SHOP_ANONYMIZATION_KEY }}",
        "SHOP_SOURCE_DSN": "${{ secrets.SHOP_SOURCE_DSN }}",
    }
    assert step["with"]["arguments"].splitlines()[-2:] == ["--retry-key", "${{ github.run_id }}"]
    assert step["with"]["job"] == "build"
    promote = files["datadouble-shop-promote.yml"]
    assert promote[True]["workflow_run"]["workflows"] == ["Datadouble shop build"]
    prune = files["datadouble-shop-prune-production.yml"]
    assert prune["jobs"]["prune"]["steps"][1]["env"] == {
        "ALERTS_WEBHOOK": "${{ secrets.ALERTS_WEBHOOK }}"
    }


def test_hosted_runners_are_refused() -> None:
    ci, _ = github()
    for runner in ("ubuntu-latest", "self-hosted,windows-2025"):
        with pytest.raises(CiError, match="is a GitHub-hosted runner"):
            ci.generate(planned(JobKind.FETCH, runner=runner))
    pool = ci.generate(planned(JobKind.PRUNE, runner="self-hosted", side=Side.NON_PRODUCTION))
    assert "runs-on: self-hosted\n" in pool[0].content


def test_vendor_hosted() -> None:
    ci, _ = github()
    assert ci.vendor_hosted({"RUNNER_ENVIRONMENT": "github-hosted"}) == "a GitHub-hosted runner"
    assert ci.vendor_hosted({"RUNNER_ENVIRONMENT": "self-hosted"}) is None
    assert ci.vendor_hosted({}) is None


def test_masks() -> None:
    ci, stream = github()
    ci.mask("one\n\ntwo")
    assert stream.getvalue() == "::add-mask::one\n::add-mask::two\n"


def report(outcome: Outcome, **changes: object) -> Report:
    fields: dict[str, object] = {
        "command": "run",
        "outcome": outcome,
        "outputs": {"outcome": str(outcome), "generation": "0193a7c21b4e9f30"},
        "summary": "generation 0193a7c21b4e9f30 (success)",
    }
    fields.update(changes)
    return Report.model_validate(fields)


def test_reports_into_a_directory(tmp_path: Path) -> None:
    ci, stream = github()
    code = ci.report(report(Outcome.WARNING, warnings=("100% sure\nor not",)), tmp_path)
    assert code is ExitCode.SUCCESS
    lines = (tmp_path / "outputs").read_text().splitlines()
    assert lines[0].startswith("outcome<<datadouble_")
    assert lines[1:3] == ["warning", lines[0].split("<<")[1]]
    assert lines[4:6] == ["0193a7c21b4e9f30", lines[3].split("<<")[1]]
    assert (tmp_path / "summary.md").read_text() == (
        "### Datadouble run: warning\n\n```text\ngeneration 0193a7c21b4e9f30 (success)\n```\n"
    )
    assert stream.getvalue() == "::warning title=Datadouble::100%25 sure%0Aor not\n"


def test_reports_to_the_runner(tmp_path: Path) -> None:
    stream = io.StringIO()
    environ = {
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    ci = GitHubActions(environ, stream)
    failed = report(Outcome.FAILURE, command="error", outputs={"error": "run_failed"}, message="no")
    assert ci.report(failed, None) is ExitCode.FAILURE
    assert "error<<" in (tmp_path / "output").read_text()
    assert (tmp_path / "summary").read_text().startswith("### Datadouble error: failure")
    assert stream.getvalue() == "::error title=Datadouble::no\n"
    quiet, stream = github()
    assert quiet.report(report(Outcome.SUCCESS), None) is ExitCode.SUCCESS
    assert stream.getvalue() == ""


def test_the_entry_point() -> None:
    assert adapter().name == NAME == "github-actions"
    assert adapter().agents == (Agent.DOCKER,)
    assert adapter().identity_token


def test_jobs_without_host_paths() -> None:
    planned = SCENARIOS["pool"]
    fetch = replace(planned.jobs[0], mounts=())
    workflow = yaml.safe_load(render(planned, fetch))
    (step,) = workflow["jobs"]["fetch"]["steps"][1:]
    assert "mounts" not in step["with"]


def test_workflows_need_no_other_setup() -> None:
    ci, _ = github()
    (email,) = ci.instructions(SCENARIOS["production"])
    assert email.startswith(
        "a workflow cannot send notify's email to data-team@example.com, oncall@example.com:"
    )
    quiet = pipeline(
        parse_spec(SPEC.replace("MODE", "pool").split("notify:")[0]),
        PipelineOptions(
            kinds=(JobKind.FETCH,),
            spec_path="datadouble/shop.yml",
            image="datadouble:test",
            version="1.2.3",
            owner="999:999",
        ),
    )
    assert ci.instructions(quiet) == ()
    planned_jobs = SCENARIOS["production"]
    assert planned_jobs.notify is not None
    assert email.endswith(
        "never mails a warning, which is a passing run; to reach those"
        " addresses, list a webhook whose service mails them"
    )
    on_failure = planned_jobs.notify.model_copy(update={"when": (NotifyOn.FAILURE,)})
    (failures,) = ci.instructions(replace(planned_jobs, notify=on_failure))
    assert "warning" not in failures
    assert "recovery" not in failures
    on_recovery = planned_jobs.notify.model_copy(
        update={"when": (NotifyOn.FAILURE, NotifyOn.RECOVERY)}
    )
    (recoveries,) = ci.instructions(replace(planned_jobs, notify=on_recovery))
    assert ", nor a recovery, which it doesn't tell from any other passing run;" in recoveries


def test_the_action_declares_every_output() -> None:
    """Workflows read a step's outputs only if the action declares them."""
    action = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))
    (step,) = action["runs"]["steps"]
    assert step["id"] == "datadouble"
    reported = set(re.findall(r'outputs\["(\w+)"\]', inspect.getsource(api.ci_report)))
    reported.add("outcome")
    assert set(action["outputs"]) == reported
    for name, output in action["outputs"].items():
        assert output["value"] == f"${{{{ steps.datadouble.outputs.{name} }}}}"


def test_run_urls() -> None:
    ci, _ = github()
    environ = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "example/shop",
        "GITHUB_RUN_ID": "42",
    }
    assert ci.run_url(environ) == "https://github.com/example/shop/actions/runs/42"
    assert ci.run_url({**environ, "GITHUB_RUN_ID": ""}) is None
    assert ci.run_url({}) is None


def test_another_docker_command_and_socket() -> None:
    ci, _ = github()
    production = SCENARIOS["production"]
    changed = replace(production, docker="/opt/docker/bin/docker", docker_socket="/run/d.sock")
    files = {file.path.name: yaml.safe_load(file.content) for file in ci.generate(changed)}
    for workflow in files.values():
        (job,) = workflow["jobs"].values()
        env = job["steps"][1]["env"]
        assert env["DATADOUBLE_DOCKER"] == "/opt/docker/bin/docker"
        assert env["DATADOUBLE_DOCKER_SOCKET"] == "/run/d.sock"
    promote = files["datadouble-shop-promote.yml"]["jobs"]["promote"]["steps"][1]["env"]
    assert set(promote) == {"ALERTS_WEBHOOK", "DATADOUBLE_DOCKER", "DATADOUBLE_DOCKER_SOCKET"}


def test_a_spec_from_another_repository() -> None:
    ci, _ = github()
    files = {file.path.name: yaml.safe_load(file.content) for file in ci.generate(SCENARIOS["git"])}
    steps = files["datadouble-shop-build.yml"]["jobs"]["build"]["steps"]
    assert steps[1]["with"] == {
        "repository": "example/specs",
        "ref": "main",
        "path": ".datadouble-spec",
        "token": "${{ secrets.SPECS_TOKEN }}",
        "persist-credentials": False,
    }
    assert ".datadouble-spec/datadouble/shop.yml" in steps[2]["with"]["arguments"]
    assert "SPECS_TOKEN" not in steps[2]["with"].get("environment", "")
    enterprise = planned(JobKind.PROMOTE, source=git("https://git.example.com:8443/data/specs"))
    (workflow,) = ci.generate(enterprise)
    checkout = yaml.safe_load(workflow.content)["jobs"]["promote"]["steps"][1]["with"]
    assert checkout["repository"] == "data/specs"
    assert checkout["github-server-url"] == "https://git.example.com:8443"
    for url in (
        "git@github.com:example/specs.git",
        "http://github.com/example/specs",
        "https://github.com/example",
        "https://github.com/group/sub/specs",
        "https://bot@github.com/example/specs",
        "https://github.com/example/specs?x=1",
    ):
        with pytest.raises(CiError, match="actions/checkout clones a repository"):
            ci.generate(planned(JobKind.PROMOTE, source=git(url)))
    for field, value in (
        ("url", "https://github.com/example/${{ github.actor }}"),
        ("ref", "${{ github.head_ref }}"),
        ("path", PurePosixPath("${{ x }}")),
    ):
        injected = GitSource(git=git().git.model_copy(update={field: value}))
        with pytest.raises(CiError, match=f"spec source's {field} must not hold"):
            ci.generate(planned(JobKind.PROMOTE, source=injected))
    reserved = GitSource(git=git().git.model_copy(update={"credential": "GITHUB_TOKEN"}))
    with pytest.raises(CiError, match="cannot start with GITHUB_"):
        ci.generate(planned(JobKind.PROMOTE, source=reserved))
    tagged = GitSource(git=git().git.model_copy(update={"ref": "refs/tags/v1.2"}))
    (workflow,) = ci.generate(planned(JobKind.PROMOTE, source=tagged))
    tag = yaml.safe_load(workflow.content)["jobs"]["promote"]["steps"][1]["with"]["ref"]
    assert tag == "refs/tags/v1.2"
    dashed = GitSource(git=git().git.model_copy(update={"credential": "specs-read"}))
    with pytest.raises(CiError, match="names secrets with letters"):
        ci.generate(planned(JobKind.PROMOTE, source=dashed))


def test_mapped_paths_come_from_elsewhere_on_the_runner() -> None:
    ci, _ = github()
    nfs = replace(planned(JobKind.FETCH), host_paths=(HostPath("/srv/datadouble", "/mnt/nfs"),))
    (workflow,) = (yaml.safe_load(file.content) for file in ci.generate(nfs))
    step = workflow["jobs"]["fetch"]["steps"][1]["with"]
    assert step["mounts"] == "/mnt/nfs/staging:/srv/datadouble/staging\n"


def test_a_mounted_spec_directory() -> None:
    ci, _ = github()
    files = {f.path.name: yaml.safe_load(f.content) for f in ci.generate(SCENARIOS["mounted"])}
    step = files["datadouble-shop-fetch.yml"]["jobs"]["fetch"]["steps"][1]["with"]
    assert "/etc/datadouble-spec\n" in step["mounts"]
    assert "/etc/datadouble-spec/shop.yml" in step["arguments"]


def test_a_library_remote_is_refused() -> None:
    mirrored = replace(
        SCENARIOS["production"], library_remote="https://git.example.com/mirrors/datadouble.git"
    )
    with pytest.raises(CiError, match="GitHub resolves the action"):
        github()[0].generate(mirrored)
