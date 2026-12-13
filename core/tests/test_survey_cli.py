# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``datadouble refine serve``: its options, its request, and how it ends."""

import contextlib
import io
import json
import threading
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from test_judge import FakeJudge
from test_survey_inquiries import CATALOG
from test_survey_render import DEV, QA
from test_survey_source import engine as source_engine

from datadouble import api, cli
from datadouble.classify import Classifier, Judge, ModelEntry
from datadouble.engine import EngineError
from datadouble.names import SpecName
from datadouble.outcome import ExitCode
from datadouble.registry import Registry
from datadouble.runtime import ContainerRuntime
from datadouble.survey import source as sourcing
from datadouble.survey.keys import SizeKey, TableKey
from datadouble.survey.model import Actor, ActorKind, DecisionProposed, DecisionStatus
from datadouble.survey.serve import Listening, Reach
from datadouble.survey.session import Caller, Note, Options, Refine
from datadouble.survey.source import SpecSource
from datadouble.survey.tls import Encryption, TlsOptions
from fake_engine import FakeEngine
from fakes import FakeSource

ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), stdin=io.StringIO(""), stdout=out)
    return code, out.getvalue()


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[Refine]:
    """Sessions that start, listen, and are closed by a person straight away."""
    found: list[Refine] = []

    def serve(refine: Refine, _listen: str, ready: Callable[[Listening], None], _: Reach) -> None:
        found.append(refine)
        ready(Listening("http://127.0.0.1:8750", None, None))
        refine.close(ANA, Note(reasoning="done", if_version=refine.version(None)))

    monkeypatch.setattr(api, "serve", serve)
    return found


def test_the_command_line_makes_a_refine_request(tmp_path: Path) -> None:
    code, out = run(
        "--dry-run",
        "refine",
        "serve",
        "--state",
        str(tmp_path / "state"),
        "--pipeline",
        "crm",
        "--table-parts",
        "2",
        "--spec",
        str(tmp_path / "crm-qa.yml"),
        "--specs",
        str(tmp_path),
        "--listen",
        "0.0.0.0:9000",
        "--tls-cert",
        "cert.pem",
        "--tls-key",
        "key.pem",
        "--new-owner-token",
        "--allow-host",
        "survey.example.com",
        "--allow-real-preview",
        "--restart-help",
        "restart.md",
        "--owner",
        "ana@example.com",
        "--oidc",
        "oidc.yml",
        "--workers",
        "4",
        "--queue",
        "7",
        "--timeout",
        "60",
    )
    assert code == ExitCode.SUCCESS
    assert json.loads(out) == {
        "command": "refine.serve",
        "state": str(tmp_path / "state"),
        "pipeline": "crm",
        "table_parts": 2,
        "spec": str(tmp_path / "crm-qa.yml"),
        "specs": str(tmp_path),
        "listen": "0.0.0.0:9000",
        "tls_cert": "cert.pem",
        "tls_key": "key.pem",
        "new_owner_token": True,
        "allow_hosts": ["survey.example.com"],
        "allow_real_preview": True,
        "restart_help": "restart.md",
        "oidc": "oidc.yml",
        "owner": "ana@example.com",
        "workers": 4,
        "queue": 7,
        "timeout": 60,
    }


def test_a_survey_starts_from_a_pipelines_spec_files(
    tmp_path: Path, served: list[Refine], capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "crm-qa.yml").write_text(QA, encoding="utf-8")
    (tmp_path / "crm-dev.yml").write_text(DEV, encoding="utf-8")
    (tmp_path / "shop-qa.yml").write_text("name: shop-qa\n", encoding="utf-8")
    (tmp_path / "crm-notes.txt").write_text("not a spec\n", encoding="utf-8")
    state = tmp_path / "state"
    code, out = run(
        "refine",
        "serve",
        "--state",
        str(state),
        "--pipeline",
        "crm",
        "--table-parts",
        "2",
        "--specs",
        str(tmp_path),
    )
    assert code == ExitCode.SUCCESS, out
    (refine,) = served
    events = refine.survey.events
    assert any(isinstance(event, DecisionProposed) for event in events)
    assert out == f"refine session on crm closed, at event {refine.state.seq}\n"
    said = capsys.readouterr().err
    assert f"refine: serving the crm survey at http://127.0.0.1:8750, from {state}" in said
    assert json.loads((state / "session.lock").read_text())["listen"] == "http://127.0.0.1:8750"
    assert "the owner URL printed when this state directory was first served still works" in said


def test_a_session_says_its_owner_url_and_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    given: list[dict[str, object]] = []
    encrypted = Encryption(tmp_path / "c.pem", tmp_path / "k.pem", "AB:CD", generated=True)

    def serve(
        _refine: Refine, listen: str, ready: Callable[[Listening], None], reach: Reach
    ) -> None:
        given.append({"listen": listen, "tls": reach.tls, "new": reach.new_owner_token})
        ready(Listening("https://box:8750", "https://box:8750/?token=ddr_x", encrypted))

    monkeypatch.setattr(api, "serve", serve)
    argv = ("refine", "serve", "--state", str(tmp_path), "--pipeline", "crm", "--table-parts", "2")
    code, _ = run(*argv, "--owner", "ana", "--listen", "0.0.0.0:8750", "--no-tls")
    assert code == ExitCode.SUCCESS
    (options,) = given
    assert options["listen"] == "0.0.0.0:8750"
    assert options["tls"] == TlsOptions(plain=True)
    assert options["new"] is False
    said = capsys.readouterr().err
    assert "refine: TLS certificate SHA-256 fingerprint (self-signed, in the state" in said
    assert "the state directory): AB:CD\n" in said
    assert (
        "refine: owner URL, which acts as ana; keep it secret: https://box:8750/?token=ddr_x"
        in said
    )


def test_a_stopped_session_says_how_to_carry_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def serve(*_: object) -> None:
        return

    monkeypatch.setattr(api, "serve", serve)
    code, out = run(
        "refine",
        "serve",
        "--state",
        str(tmp_path),
        "--pipeline",
        "crm",
        "--table-parts",
        "2",
        "--owner",
        "ben",
    )
    assert code == ExitCode.SUCCESS
    assert out == (
        "refine session on crm stopped with the session still open; serve the state directory"
        " again to carry on, at event 1\n"
    )


SPEC = """\
name: crm-qa
sources:
  crm:
    engine: fake
"""


def test_a_session_with_a_spec_inquires_its_sources(
    tmp_path: Path,
    served: list[Refine],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine = FakeEngine(catalog=CATALOG, source=FakeSource(rows={}))
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    monkeypatch.setattr(api, "installed", lambda: registry)
    monkeypatch.delenv("DATADOUBLE_MODELS", raising=False)
    spec = tmp_path / "crm-qa.yml"
    spec.write_text(SPEC, encoding="utf-8")
    state = tmp_path / "state"
    help_file = tmp_path / "restart.md"
    help_file.write_text("Restart the refine pod.\n", encoding="utf-8")
    argv = ("refine", "serve", "--state", str(state), "--pipeline", "crm", "--spec", str(spec))
    code, out = run(*argv, "--table-parts", "2", "--timeout", "9", "--restart-help", str(help_file))
    assert code == ExitCode.SUCCESS, out
    (refine,) = served
    assert refine.restart_help == "Restart the refine pod.\n"
    assert refine.variables == {"crm": ()}
    # The spec's one source holds every table, and nothing else has a source.
    assert refine.source_of(TableKey(("crm", "contacts"))) == "crm"
    assert refine.source_of(SizeKey("qa")) is None
    inquirer = refine.inquirer
    assert isinstance(inquirer, SpecSource)
    assert (inquirer.timeout, inquirer.judge, inquirer.spec.name) == (9, None, "crm-qa")
    said = capsys.readouterr().err
    assert "refine: the judge model didn't start" in said
    # Without --specs, drift reads the spec files beside the spec, and a new survey adopts them.
    proposed = [e for e in refine.survey.events if isinstance(e, DecisionProposed)]
    assert str(proposed[0].subject) == "size/qa"
    assert refine.state.decisions[proposed[0].seq].status is DecisionStatus.ACCEPTED
    assert list(refine.state.adopted) == ["crm-qa.yml"]
    assert refine.background is not None


def test_a_survey_that_didnt_start_from_specs_has_no_judge_pass(
    tmp_path: Path, served: list[Refine], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = FakeEngine(catalog=CATALOG, source=FakeSource(rows={}))
    registry = Registry(engines={"fake": lambda: engine}, stores={})
    monkeypatch.setattr(api, "installed", lambda: registry)
    monkeypatch.delenv("DATADOUBLE_MODELS", raising=False)
    state = tmp_path / "state"
    code, out = run(
        "refine", "serve", "--state", str(state), "--pipeline", "crm", "--table-parts", "2"
    )
    assert code == ExitCode.SUCCESS, out
    spec = tmp_path / "crm-qa.yml"
    spec.write_text(SPEC, encoding="utf-8")
    code, out = run("refine", "serve", "--state", str(state), "--spec", str(spec))
    assert code == ExitCode.SUCCESS, out
    first, second = served
    assert first.background is None
    assert second.background is None
    assert isinstance(second.inquirer, SpecSource)
    assert second.state.adopted == {}


@pytest.mark.parametrize(
    ("more", "error"),
    [
        (
            ("--pipeline", "crm", "--table-parts", "2", "--specs", "."),
            "has no spec files named crm-<size>.yml",
        ),
        (("--pipeline", "crm", "--listen", "every-address"), "--listen takes HOST:PORT"),
        (
            ("--pipeline", "crm", "--table-parts", "2", "--tls-cert", "c.pem"),
            "--tls-cert and --tls-key go together",
        ),
        (("--owner", "ana@example.com"), "holds no survey; to start one, name its pipeline"),
        (("--pipeline", "crm", "--restart-help", "missing.md"), "can't read --restart-help"),
    ],
)
def test_a_session_that_cant_start_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, more: tuple[str, ...], error: str
) -> None:
    monkeypatch.chdir(tmp_path)
    code, out = run("--json", "refine", "serve", "--state", str(tmp_path / "state"), *more)
    assert code != ExitCode.SUCCESS
    failed = json.loads(out)
    assert failed["error"] == "session_failed"
    assert error in failed["message"]


def test_a_busy_directory_fails_before_a_model_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    def factory(
        entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier | Judge]:
        del runtime, owner
        started.append(entry.name)
        return contextlib.nullcontext(FakeJudge())

    models = tmp_path / "models.yml"
    models.write_text("- {name: local, kind: fake}\n", encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(models))
    engine = FakeEngine(catalog=CATALOG, source=FakeSource(rows={}))
    registry = Registry(engines={"fake": lambda: engine}, stores={}, classifiers={"fake": factory})
    monkeypatch.setattr(api, "installed", lambda: registry)
    spec = tmp_path / "crm-qa.yml"
    spec.write_text(SPEC, encoding="utf-8")
    state = tmp_path / "state"
    holder = Refine.start(state, Options(owner="ben", pipeline=SpecName("crm"), table_parts=2))
    code, out = run("--json", "refine", "serve", "--state", str(state), "--spec", str(spec))
    assert code != ExitCode.SUCCESS
    assert "another refine session is running on" in json.loads(out)["message"]
    assert started == []
    holder.stop()


TWO_SOURCES = """\
name: crm-qa
sources:
  crm:
    engine: fake
    connection: {server: archive}
  billing:
    engine: fake
    connection: {server: primary}
"""


def _serve_two_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The archive server holds every table; the primary none.
    engine = source_engine()
    monkeypatch.setattr(
        api, "installed", lambda: Registry(engines={"fake": lambda: engine}, stores={})
    )
    monkeypatch.delenv("DATADOUBLE_MODELS", raising=False)
    spec = tmp_path / "crm-qa.yml"
    spec.write_text(TWO_SOURCES, encoding="utf-8")
    argv = ("refine", "serve", "--state", str(tmp_path / "state"), "--pipeline", "crm")
    code, out = run(*argv, "--spec", str(spec), "--table-parts", "2")
    assert code == ExitCode.SUCCESS, out
    for thread in threading.enumerate():
        if thread.name == "table-sources":
            thread.join(10)


def test_a_session_with_several_sources_learns_which_holds_each_table(
    tmp_path: Path, served: list[Refine], monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve_two_sources(tmp_path, monkeypatch)
    (refine,) = served
    assert refine.source_of(TableKey(("crm", "contacts"))) == "crm"
    assert refine.source_of(TableKey(("crm", "nowhere"))) is None


def test_a_session_whose_sources_cant_be_read_names_no_source(
    tmp_path: Path,
    served: list[Refine],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_: object) -> dict[TableKey, str]:
        message = "the billing source refused the connection"
        raise EngineError(message)

    monkeypatch.setattr(sourcing, "table_sources", broken)
    _serve_two_sources(tmp_path, monkeypatch)
    (refine,) = served
    assert refine.source_of(TableKey(("crm", "contacts"))) is None
    said = capsys.readouterr().err
    assert (
        "the sources' catalogs couldn't be read, so tables name no source:"
        " the billing source refused the connection"
    ) in said


class HookJudge(FakeJudge):
    """A judge that also reads hooks, and says each rewrites nothing."""

    def hook_writes(self, sql: str, columns: Sequence[str]) -> tuple[str, ...] | None:
        return ()


def test_a_judge_that_reads_hooks_reads_them_while_the_session_serves(
    tmp_path: Path, served: list[Refine], monkeypatch: pytest.MonkeyPatch
) -> None:
    def factory(
        entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier | Judge]:
        del entry, runtime, owner
        return contextlib.nullcontext(HookJudge())

    models = tmp_path / "models.yml"
    models.write_text("- {name: local, kind: fake}\n", encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(models))
    engine = FakeEngine(catalog=CATALOG, source=FakeSource(rows={}))
    registry = Registry(engines={"fake": lambda: engine}, stores={}, classifiers={"fake": factory})
    monkeypatch.setattr(api, "installed", lambda: registry)
    spec = tmp_path / "crm-qa.yml"
    hooks = "hooks:\n  after_transform:\n    - sql: CALL scrub_contacts()\n"
    spec.write_text(SPEC + hooks, encoding="utf-8")
    argv = ("refine", "serve", "--state", str(tmp_path / "state"), "--pipeline", "crm")
    code, out = run(*argv, "--spec", str(spec), "--table-parts", "2")
    assert code == ExitCode.SUCCESS, out
    for thread in threading.enumerate():
        if thread.name == "hook-reader":
            thread.join(10)
    (refine,) = served
    assert [reading.state for reading in refine.readings().values()] == ["read"]
