# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``datadouble refine serve``: its options, its request, and how it ends."""

import contextlib
import io
import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from test_judge import FakeJudge
from test_survey_inquiries import CATALOG
from test_survey_render import DEV, QA

from datadouble import api, cli
from datadouble.classify import Classifier, Judge, ModelEntry
from datadouble.names import SpecName
from datadouble.outcome import ExitCode
from datadouble.registry import Registry
from datadouble.runtime import ContainerRuntime
from datadouble.survey.model import Actor, ActorKind, DecisionProposed
from datadouble.survey.session import Caller, Note, Options, Refine
from datadouble.survey.source import SpecSource
from fake_engine import FakeEngine
from fakes import FakeSource

ANA = Caller(Actor(id="ana@example.com", kind=ActorKind.HUMAN))

type Served = Callable[[Refine, str, Callable[[str], None]], None]


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), stdin=io.StringIO(""), stdout=out)
    return code, out.getvalue()


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[Refine]:
    """Sessions that start, listen, and are closed by a person straight away."""
    found: list[Refine] = []

    def serve(refine: Refine, _listen: str, ready: Callable[[str], None]) -> None:
        found.append(refine)
        ready("http://127.0.0.1:8750")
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
        "127.0.0.1:9000",
        "--owner",
        "ana@example.com",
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
        "listen": "127.0.0.1:9000",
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


def test_a_stopped_session_says_how_to_carry_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def serve(refine: Refine, _listen: str, _ready: Callable[[str], None]) -> None:
        del refine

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
    argv = ("refine", "serve", "--state", str(state), "--pipeline", "crm", "--spec", str(spec))
    code, out = run(*argv, "--table-parts", "2", "--timeout", "9")
    assert code == ExitCode.SUCCESS, out
    (refine,) = served
    inquirer = refine.inquirer
    assert isinstance(inquirer, SpecSource)
    assert (inquirer.timeout, inquirer.judge, inquirer.spec.name) == (9, None, "crm-qa")
    said = capsys.readouterr().err
    assert "refine: the judge model didn't start" in said
    # Without --specs, drift reads the spec files beside the spec.
    proposed = [e for e in refine.survey.events if isinstance(e, DecisionProposed)]
    assert [str(e.subject) for e in proposed] == ["size/qa"]


@pytest.mark.parametrize(
    ("more", "error"),
    [
        (
            ("--pipeline", "crm", "--table-parts", "2", "--specs", "."),
            "has no spec files named crm-<size>.yml",
        ),
        (("--pipeline", "crm", "--listen", "0.0.0.0:80"), "loopback address only"),
        (("--owner", "ana@example.com"), "holds no survey; to start one, name its pipeline"),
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
