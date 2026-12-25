# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``datadouble survey``: a pipeline's first session, from profiling to rendered specs."""

import dataclasses
import getpass
import io
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from test_judge import ANSWERS, FakeJudge, JudgeFactory, verdict
from test_survey_profiling import NOW, STAMP, ProfilingEngine, Script, ago, crm, name, script, stats

from datadouble import api, cli
from datadouble.catalog import ColumnKind
from datadouble.classify import Judged, ModelEntry
from datadouble.names import ColumnName, SpecName
from datadouble.outcome import ExitCode, Outcome
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.spec import ImageFormat, Spec
from datadouble.survey import first, profiling, render
from datadouble.survey import session as sessions
from datadouble.survey.keys import ColumnKey, PathKey, SizeKey, TableKey
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    ActorKind,
    Channel,
    CoreFact,
    CountFact,
    DecisionAccepted,
    Disposition,
    DispositionChoice,
    Event,
    FactObserved,
    HandlingChoice,
    Method,
    QuestionAsked,
    ReferenceFact,
    RelationsChoice,
    SeedFact,
    SessionClosed,
    SessionMode,
    SessionOpened,
    ShapeFact,
    SizesChoice,
    SpecRendered,
    StructureFact,
    VerdictFact,
    VolumeFact,
)
from datadouble.survey.roots import Seeding
from datadouble.survey.session import (
    ACTOR,
    SURVEY_ACTOR,
    Options,
    Refine,
    SessionError,
)
from datadouble.survey.state import RefusedError, State
from fake_engine import FakeEngine
from fakes import FakeSource, catalog, table

QA = """\
name: crm-qa
sources:
  app:
    engine: fake
exclude:
  tables:
    - crm.audit_log
structure_only:
  - crm.sessions
anonymize:
  crm.contacts:
    email:
      faker: email
"""

BARE = "name: crm\nsources:\n  app:\n    engine: fake\n"


def contacts(column: str) -> ColumnKey:
    return ColumnKey(TableKey(("crm", "contacts")), ColumnName(column))


def column_of(table_name: str, column: str) -> ColumnKey:
    return ColumnKey(TableKey(("crm", table_name)), ColumnName(column))


def key(table_name: str, column: str | None = None) -> TableKey | ColumnKey:
    found = TableKey(("crm", table_name))
    return found if column is None else ColumnKey(found, ColumnName(column))


def registry_for(engine: ProfilingEngine) -> Registry:
    return Registry(engines={"fake": lambda: engine}, stores={})


@pytest.fixture
def engine() -> ProfilingEngine:
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    return ProfilingEngine(
        catalog=crm(), source=FakeSource(rows={}), script=script(), capabilities_=capabilities
    )


@pytest.fixture
def specs(tmp_path: Path) -> Path:
    directory = tmp_path / "specs"
    directory.mkdir()
    (directory / "crm-qa.yml").write_text(QA, encoding="utf-8")
    return directory


def surveyed(spec: Path, engine: ProfilingEngine, state: Path, **fields: object) -> api.Response:
    request = api.SurveyRequest.model_validate(
        {"command": "survey", "spec": spec, "state": state, "pipeline": "crm", **fields}
    )
    return api.handle(request, registry_for(engine))


def events(state: Path) -> tuple[list[Event], State]:
    with Survey.open(state / EVENTS) as survey:
        return list(survey.events), survey.state


def facts(found: list[Event], subject: object, kind: type) -> list[object]:
    return [
        e.fact
        for e in found
        if isinstance(e, FactObserved) and e.subject == subject and isinstance(e.fact, kind)
    ]


@dataclass(frozen=True)
class Run:
    response: api.SurveyResponse
    events: list[Event]
    state: State
    log: Path
    specs: Path


@pytest.fixture
def ran(specs: Path, engine: ProfilingEngine, tmp_path: Path) -> Run:
    state = tmp_path / "state"
    response = surveyed(specs / "crm-qa.yml", engine, state, owner="ana@example.com")
    assert isinstance(response, api.SurveyResponse)
    found, current = events(state)
    return Run(response, found, current, state / EVENTS, specs)


def test_the_survey_opens_and_closes_its_own_session(ran: Run) -> None:
    response, found, current = ran.response, ran.events, ran.state
    assert response.outcome is Outcome.WARNING
    assert any(item.startswith("sampling crm.tickets") for item in response.skipped)
    assert response.seq == current.seq == found[-1].seq
    assert sorted(Path(f).name for f in response.files) == ["crm-all.yml", "crm-qa.yml"]
    opened = found[0]
    assert isinstance(opened, SessionOpened)
    assert (opened.actor, opened.mode, opened.owner) == (
        SURVEY_ACTOR,
        SessionMode.SURVEY,
        "ana@example.com",
    )
    assert isinstance(found[-1], SessionClosed)
    assert found[-1].actor == SURVEY_ACTOR
    assert current.session is None
    rendered = {e.spec for e in found if isinstance(e, SpecRendered)}
    assert rendered == {SpecName("crm-all"), SpecName("crm-qa")}
    others = {e.actor.kind for e in found if e.actor != SURVEY_ACTOR}
    assert others == {ActorKind.UNKNOWN}


def test_the_survey_records_facts_and_no_values(ran: Run) -> None:
    found = ran.events
    table = key("contacts")
    assert facts(found, table, VolumeFact) == [VolumeFact(rows=1000, bytes=100_000)]
    counts = facts(found, table, CountFact)
    assert CountFact(rows=400, condition="created_at >= :as_of - 7d") in counts
    assert len(counts) == 4
    assert facts(found, contacts("email"), StructureFact) == [
        StructureFact(kind=ColumnKind.TEXT, type="text", nullable=False)
    ]
    (email,) = facts(found, contacts("email"), ShapeFact)
    assert isinstance(email, ShapeFact)
    assert email.signals == {"email": 4}
    assert any(isinstance(e.subject, PathKey) for e in found if isinstance(e, FactObserved))
    owner_id = key("accounts", "owner_id")
    parent = key("owners", "id")
    assert isinstance(owner_id, ColumnKey)
    assert isinstance(parent, ColumnKey)
    assert facts(found, owner_id, ReferenceFact) == [
        ReferenceFact(parent=parent, checked=50, matched=50)
    ]
    assert facts(found, key("tickets", "contactId"), ReferenceFact)
    text = ran.log.read_text(encoding="utf-8")
    for value in ("pat@corp.net", "212-484-2290", "123-45-6789", "Acme", "s3cret"):
        assert value not in text


def test_the_survey_accepts_its_own_decisions_unreviewed(ran: Run) -> None:
    current = ran.state
    phone = current.decision(contacts("phone"), Channel.HANDLING)
    assert phone is not None
    assert phone.proposed_by == phone.decided_by == SURVEY_ACTOR
    assert not phone.reviewed
    assert isinstance(phone.choice, HandlingChoice)
    assert phone.choice.method is Method.FAKE
    assert phone.rests_on
    assert "phone in 1 of 1 sampled values" in (phone.reasoning or "")
    assert current.decision(contacts("email"), Channel.HANDLING) is None
    drifted = [r for r in current.proposed() if r.subject == contacts("email")]
    assert [r.proposed_by.kind for r in drifted] == [ActorKind.UNKNOWN]
    test_runs = current.decision(key("test_runs"), Channel.DISPOSITION)
    assert test_runs is not None
    assert test_runs.choice == DispositionChoice(disposition=Disposition.EXCLUDE)
    assert current.decision(key("audit_log"), Channel.DISPOSITION) is None
    owner = current.decision(key("accounts", "owner_id"), Channel.RELATIONS)
    assert owner is not None
    assert isinstance(owner.choice, RelationsChoice)
    assert owner.choice.parent == key("owners", "id")
    assert current.decision(key("tickets", "contactId"), Channel.RELATIONS) is None
    sizes = {r.subject: r.choice for r in current.accepted(Channel.SIZES)}
    assert sizes == {SizeKey("all"): SizesChoice(seeds={"*": "TRUE"})}
    offered = {
        r.subject: r.choice
        for r in current.proposed()
        if r.proposed_by == SURVEY_ACTOR and isinstance(r.subject, SizeKey)
    }
    assert offered == {
        SizeKey("contacts-30d"): SizesChoice(
            extends="all",
            seeds={"crm.contacts": "created_at >= :as_of - 30d", "crm.activities": "FALSE"},
            follow=("crm.contacts -> crm.activities.id",),
        ),
        SizeKey("contacts-by-activities-30d"): SizesChoice(
            extends="all",
            seeds={"crm.activities": "happened >= :as_of - 30d", "crm.contacts": "FALSE"},
            follow=("crm.contacts -> crm.activities.id",),
        ),
    }


def test_the_survey_asks_what_it_cannot_decide(ran: Run) -> None:
    asked = [e for e in ran.events if isinstance(e, QuestionAsked) and e.actor == SURVEY_ACTOR]
    subjects = {q.subject for q in asked}
    assert key("subscribers", "email") in subjects
    assert key("countries") in subjects
    sizes_question = next(q for q in asked if q.subject is None)
    assert sizes_question.question.startswith(
        "crm.contacts looks like a core table: 1 table and 85% of rows descend from it."
    )
    assert "contacts-by-activities-30d: the crm.contacts rows that" in sizes_question.question
    assert "rendered only crm-all" in sizes_question.question
    assert ran.response.questions == len(asked)


def test_the_survey_renders_the_specs(ran: Run) -> None:
    specs = ran.specs
    base = yaml.safe_load((specs / "crm-all.yml").read_text(encoding="utf-8"))
    assert base["name"] == "crm-all"
    assert base["sources"] == {"app": {"engine": "fake"}}
    assert base["anonymize"]["crm.contacts"]["phone"] == {"faker": "phone_number"}
    assert base["anonymize"]["crm.contacts"]["email"] == {"faker": "email"}
    assert "unreviewed" in (specs / "crm-all.yml").read_text(encoding="utf-8")
    assert "crm.test_runs" in base["exclude"]["tables"]
    assert "crm.audit_log" in base["exclude"]["tables"]
    assert sorted(path.name for path in specs.iterdir()) == ["crm-all.yml", "crm-qa.yml"]
    # Size qa is open, a proposal from its file, so the file keeps its own size and its own
    # entries, and takes the decisions the survey accepted.
    qa = yaml.safe_load((specs / "crm-qa.yml").read_text(encoding="utf-8"))
    assert "subset" not in qa or "seeds" not in qa["subset"]
    assert qa["exclude"]["tables"][0] == "crm.audit_log"
    assert "crm.test_runs" in qa["exclude"]["tables"]
    assert qa["structure_only"] == ["crm.sessions"]
    assert qa["anonymize"]["crm.contacts"]["email"] == {"faker": "email"}
    assert qa["anonymize"]["crm.contacts"]["phone"] == {"faker": "phone_number"}


def test_a_survey_runs_once(specs: Path, engine: ProfilingEngine, tmp_path: Path) -> None:
    state = tmp_path / "state"
    assert isinstance(surveyed(specs / "crm-qa.yml", engine, state), api.SurveyResponse)
    again = surveyed(specs / "crm-qa.yml", engine, state)
    assert isinstance(again, api.ErrorResponse)
    assert again.error is api.ErrorCode.SURVEY_FAILED
    assert "already holds a survey" in again.message


def test_a_bare_spec_starts_a_pipeline(engine: ProfilingEngine, tmp_path: Path) -> None:
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    assert engine.script is not None
    engine.script.slow = frozenset()
    engine.script.counts = {name("contacts"): 1, name("tickets"): 1}
    engine.script.matched = {}
    response = surveyed(spec, engine, tmp_path / "state", specs=tmp_path / "out", windows=(7,))

    assert isinstance(response, api.SurveyResponse)
    assert response.outcome is Outcome.SUCCESS
    assert response.skipped == ()
    assert sorted(Path(f).name for f in response.files) == ["crm-all.yml"]
    found, current = events(tmp_path / "state")
    assert all(e.actor == SURVEY_ACTOR for e in found)
    email = current.decision(contacts("email"), Channel.HANDLING)
    assert email is not None
    assert email.decided_by == SURVEY_ACTOR
    assert not (tmp_path / "crm-all.yml").exists()


def test_a_spec_whose_settings_would_be_lost_is_refused(
    engine: ProfilingEngine, tmp_path: Path
) -> None:
    owned = tmp_path / "crm.yml"
    owned.write_text(QA.replace("crm-qa", "crm"), encoding="utf-8")
    response = surveyed(owned, engine, tmp_path / "state")
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.SURVEY_FAILED
    assert (
        "sets exclude.tables, structure_only, anonymize, which the survey owns" in response.message
    )
    assert not (tmp_path / "state").exists()

    (tmp_path / "base.yml").write_text(BARE, encoding="utf-8")
    narrow = tmp_path / "crm-qa.yml"
    narrow.write_text("extends: base.yml\nname: crm-qa\n", encoding="utf-8")
    response = surveyed(narrow, engine, tmp_path / "state")
    assert isinstance(response, api.ErrorResponse)
    assert "extends another spec" in response.message


def test_a_hand_written_all_size_keeps_the_survey_out_of_sizes(
    specs: Path, engine: ProfilingEngine, tmp_path: Path
) -> None:
    (specs / "crm-all.yml").write_text(QA.replace("crm-qa", "crm-all"), encoding="utf-8")
    response = surveyed(specs / "crm-qa.yml", engine, tmp_path / "state", owner="ana@example.com")
    assert isinstance(response, api.SurveyResponse)
    assert sorted(Path(f).name for f in response.files) == ["crm-all.yml", "crm-qa.yml"]
    found, current = events(tmp_path / "state")
    assert current.accepted(Channel.SIZES) == []
    question = next(e for e in found if isinstance(e, QuestionAsked) and e.subject is None)
    assert "already have a size named all" in question.question
    assert "Until someone decides, crm-all keeps its own seeds" in question.question
    (ours,) = [
        r
        for r in current.proposed()
        if r.proposed_by == SURVEY_ACTOR and r.subject == SizeKey("all")
    ]
    assert ours.choice == SizesChoice(seeds={"*": "TRUE"})
    seeded = current.decision(SizeKey("contacts-30d"), Channel.SIZES)
    assert seeded is None
    offered = [r for r in current.proposed() if r.subject == SizeKey("contacts-30d")]
    assert [r.choice.extends for r in offered if isinstance(r.choice, SizesChoice)] == [None]
    (asked,) = owner_questions(found, SizeKey("all"))
    assert ours.id in asked.about


def test_tables_need_one_number_of_parts(tmp_path: Path) -> None:
    empty = ProfilingEngine(
        catalog=catalog(), source=FakeSource(rows={}), script=Script(stats=(), samples={})
    )
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    response = surveyed(spec, empty, tmp_path / "state")
    assert isinstance(response, api.ErrorResponse)
    assert "no tables to survey" in response.message

    mixed = catalog(table("a", ["id"], namespace="crm"), table("b", ["id"], namespace="crm.public"))
    engine = ProfilingEngine(
        catalog=mixed, source=FakeSource(rows={}), script=Script(stats=stats(), samples={})
    )
    response = surveyed(spec, engine, tmp_path / "state")
    assert isinstance(response, api.ErrorResponse)
    assert "different numbers of parts" in response.message


def test_odd_column_types_and_hidden_paths_are_left_out(
    engine: ProfilingEngine, tmp_path: Path
) -> None:
    tables = list(crm().tables)
    index = next(i for i, t in enumerate(tables) if t.name == name("countries"))
    countries = tables[index]
    odd = countries.columns[1].model_copy(update={"type": "text\nwith a break"})
    tables[index] = countries.model_copy(update={"columns": (countries.columns[0], odd)})
    engine.catalog = engine.catalog.model_copy(update={"tables": tuple(tables)})
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    response = surveyed(spec, engine, tmp_path / "state")
    assert isinstance(response, api.SurveyResponse)
    found, _ = events(tmp_path / "state")
    assert not facts(found, key("countries", "name"), StructureFact)
    assert facts(found, key("countries", "code"), StructureFact)
    assert first.within(contacts("profile"), "$.a b") is None
    assert first.within(contacts("profile"), "$.a") == PathKey(contacts("profile"), "$.a")


def test_a_survey_session_is_its_own(tmp_path: Path) -> None:
    options = Options(
        owner="ana@example.com",
        pipeline=SpecName("crm"),
        table_parts=2,
        mode=SessionMode.SURVEY,
    )
    refine = Refine.start(tmp_path, options)
    try:
        with pytest.raises(RefusedError, match="records only its own events"):
            refine.record(SessionClosed(actor=ACTOR))
    finally:
        refine.stop()
    with pytest.raises(SessionError, match="open survey session, which stopped before"):
        Refine.start(tmp_path, Options(owner="ana@example.com"))

    other = tmp_path / "refine"
    refine = Refine.start(
        other, Options(owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2)
    )
    try:
        with pytest.raises(RefusedError, match="only a survey session closes itself"):
            refine.finish("done")
    finally:
        refine.stop()


def test_command_line(
    specs: Path, engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "installed", lambda: registry_for(engine))
    state = tmp_path / "state"
    stdout = io.StringIO()
    code = cli.main(
        [
            "survey",
            "--spec",
            str(specs / "crm-qa.yml"),
            "--state",
            str(state),
            "--pipeline",
            "crm",
            "--owner",
            "ana@example.com",
            "--timeout",
            "5",
            "--windows",
            "30,7,30",
            "--sample-rows",
            "100",
            "--quiet",
        ],
        stdin=io.StringIO(""),
        stdout=stdout,
    )
    assert code == ExitCode.WARNING
    lines = stdout.getvalue().splitlines()
    assert lines[0].startswith(f"survey of crm in {state}: ")
    assert "decisions accepted (unreviewed)" in lines[0]
    assert f"  wrote {specs / 'crm-all.yml'}" in lines
    assert f"  wrote {specs / 'crm-30d.yml'}" not in lines
    assert any(line.startswith("warning: sampling crm.tickets") for line in lines)
    assert engine.script is not None
    assert "timeout 5" in engine.script.asked

    stdout = io.StringIO()
    cli.main(
        [
            "--dry-run",
            "survey",
            "--spec",
            "crm-qa.yml",
            "--state",
            "state",
            "--pipeline",
            "crm",
            "--specs",
            "specs",
        ],
        stdin=io.StringIO(""),
        stdout=stdout,
    )
    assert json.loads(stdout.getvalue()) == {
        "command": "survey",
        "spec": "crm-qa.yml",
        "state": "state",
        "pipeline": "crm",
        "specs": "specs",
        "progress": True,
    }


def test_a_pipeline_needs_a_name() -> None:
    response = api.handle_json(
        json.dumps(
            {"command": "survey", "spec": "s.yml", "state": "state", "pipeline": "Not A Name"}
        )
    )
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.INVALID_REQUEST


@pytest.mark.parametrize("text", ["", "7,x", "0"])
def test_windows_must_be_days(text: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(
            ["survey", "--spec", "s.yml", "--state", "s", "--pipeline", "p", "--windows", text]
        )
    assert "windows are a comma-separated list of days" in capsys.readouterr().err


def test_unsupported_engines_fail_the_survey(tmp_path: Path) -> None:
    plain = FakeEngine(catalog=crm(), source=FakeSource(rows={}))
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    response = api.handle(
        api.SurveyRequest(
            command=api.Command.SURVEY, spec=spec, state=tmp_path / "state", pipeline="crm"
        ),
        Registry(engines={"fake": lambda: plain}, stores={}),
    )
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.SURVEY_FAILED


QUOTED = """$['say "hi"']"""
"""A JSON path whose member has a double quote in it, which no subject key can name."""


def test_a_models_labels_and_verdicts_are_facts(tmp_path: Path) -> None:
    # A path the documents don't hold would make no paths rule fit, so it is left out.
    answered = [verdict("profile", "email", 0.9, QUOTED)] + [
        a for a in ANSWERS["crm.contacts"] if a != verdict("profile", "person", 0.9, "$.nowhere")
    ]
    judge = FakeJudge(answers={**ANSWERS, "crm.contacts": answered})
    scripted = script()
    profile = json.dumps(
        {"contact": {"email": "pat@corp.net"}, "tag": "vip", 'say "hi"': "kim@corp.net"}
    )
    # Keys count as names, not data, once enough documents hold them.
    scripted.samples[name("contacts")] = [
        (str(n), *row[1:5], profile, *row[6:])
        for n, row in enumerate(scripted.samples[name("contacts")] * 3)
    ]
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    engine = ProfilingEngine(
        catalog=crm(), source=FakeSource(rows={}), script=scripted, capabilities_=capabilities
    )
    registry = Registry(
        engines={"fake": lambda: engine}, stores={}, classifiers={"judge": JudgeFactory(judge)}
    )
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    state = tmp_path / "state"
    options = first.Options(
        state=state,
        pipeline=SpecName("crm"),
        specs=tmp_path,
        owner="ana@example.com",
        profiling=profiling.Options(
            work=state, models=(ModelEntry(name="llm", kind="judge", model="example/llm"),)
        ),
    )
    first.survey(spec, registry, options)
    found, current = events(state)

    (judgement,) = facts(found, contacts("first_name"), VerdictFact)
    assert isinstance(judgement, VerdictFact)
    assert (judgement.kind, judgement.model) == (Judged.PERSON, "example/llm")
    # A member with a double quote in it makes no subject key, so the survey asks about it.
    judged = [e for e in found if isinstance(e, FactObserved) and isinstance(e.fact, VerdictFact)]
    assert not any("hi" in str(e.subject) for e in judged)
    asked = [e for e in found if isinstance(e, QuestionAsked) and e.subject == contacts("profile")]
    assert [q.question.split(", a path")[0] for q in asked] == [
        f"crm.contacts.profile holds personal data at {QUOTED}"
    ]
    email = PathKey(contacts("profile"), "$.contact.email")
    decided = current.decision(email, Channel.HANDLING)
    assert decided is not None
    assert isinstance(decided.choice, HandlingChoice)
    assert decided.choice.method is Method.FAKE
    # Each path's decision gives its own reasons, not the whole column's.
    assert decided.reasoning == "email in 12 of 12 sampled values (high finding)"
    # A rule resting on the judge's verdict on a whole column gives only that verdict.
    named = current.decision(contacts("first_name"), Channel.HANDLING)
    assert named is not None
    assert (named.reasoning or "").startswith(
        "the judge model called the whole column person (confidence 0.90, 1 of 1 calls)"
    )


def test_the_operator_without_a_user_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def nobody() -> str:
        message = "uid"
        raise KeyError(message)

    monkeypatch.setattr(getpass, "getuser", nobody)
    assert sessions.operator() == f"uid {os.getuid()}"


def test_an_owner_that_can_t_own_a_session_fails_before_any_work(
    engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nobody() -> str:
        message = "uid"
        raise KeyError(message)

    def no_work(*_args: object, **_kwargs: object) -> object:
        message = "the survey started work for an owner that can't own its session"
        raise AssertionError(message)

    monkeypatch.setattr(getpass, "getuser", nobody)
    monkeypatch.setattr(first, "survey", no_work)
    monkeypatch.setattr(api, "_catalog_of", no_work)
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    hint = re.compile(r"can't own a session: .*; pass --owner to name one$")
    serve = api.RefineServeRequest.model_validate(
        {"command": "refine.serve", "state": tmp_path / "state", "spec": spec, "pipeline": "crm"}
    )
    for response in (
        surveyed(spec, engine, tmp_path / "state"),
        surveyed(spec, engine, tmp_path / "state", owner="Ana Smith"),
        api.handle(serve, registry_for(engine)),
    ):
        assert isinstance(response, api.ErrorResponse)
        assert hint.search(response.message), response.message
    assert not (tmp_path / "state").exists()


def test_a_window_that_cuts_only_clutter_is_no_size(tmp_path: Path) -> None:
    clutter = catalog(
        table("test_runs", ["id", "created_at"], kinds={"created_at": STAMP}, namespace="crm"),
        table("items", ["id"], namespace="crm"),
    )
    scripted = Script(
        stats=stats(test_runs=10, items=5),
        samples={name("test_runs"): [("1", ago(1))], name("items"): [("1",)]},
        counts={name("test_runs"): 1},
        newest={name("test_runs"): NOW},
    )
    engine = ProfilingEngine(catalog=clutter, source=FakeSource(rows={}), script=scripted)
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    response = surveyed(spec, engine, tmp_path / "state", windows=(7,))
    assert isinstance(response, api.SurveyResponse)
    assert [Path(f).name for f in response.files] == ["crm-all.yml"]


def test_hand_written_choices_the_survey_agrees_with_are_accepted(
    engine: ProfilingEngine, tmp_path: Path
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    base = specs / "crm-all.yml"
    base.write_text(
        BARE.replace("name: crm", "name: crm-all")
        + "exclude:\n  tables:\n    - crm.test_runs\nsubset:\n  seeds:\n    '*': 'TRUE'\n",
        encoding="utf-8",
    )
    response = surveyed(base, engine, tmp_path / "state")
    assert isinstance(response, api.SurveyResponse)
    assert {Path(f).name for f in response.files} == {"crm-all.yml"}
    found, current = events(tmp_path / "state")
    for subject, channel in (
        (key("test_runs"), Channel.DISPOSITION),
        (SizeKey("all"), Channel.SIZES),
    ):
        record = current.decision(subject, channel)
        assert record is not None
        assert record.proposed_by.kind is ActorKind.UNKNOWN
        assert record.decided_by == SURVEY_ACTOR
        assert not record.reviewed
        (accepted,) = [
            e for e in found if isinstance(e, DecisionAccepted) and e.decision == record.id
        ]
        assert (accepted.reasoning or "").startswith(
            "the pipeline's spec files make the same choice"
        )


def reshaped(
    monkeypatch: pytest.MonkeyPatch, **update: Callable[[profiling.Bundle], object]
) -> None:
    """Make profiling find what it finds, with each field of its bundle changed by ``update``."""
    real = profiling.profile

    def found(spec: Spec, registry: Registry, options: profiling.Options) -> profiling.Profiled:
        profiled = real(spec, registry, options)
        changes = {field: change(profiled.bundle) for field, change in update.items()}
        return dataclasses.replace(profiled, bundle=profiled.bundle.model_copy(update=changes))

    monkeypatch.setattr(profiling, "profile", found)


def owner_questions(found: list[Event], subject: object) -> list[QuestionAsked]:
    return [
        e
        for e in found
        if isinstance(e, QuestionAsked) and e.subject == subject and e.to == "ana@example.com"
    ]


def test_a_finding_that_disagrees_is_proposed_and_asked_about(
    engine: ProfilingEngine, tmp_path: Path
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    spec = specs / "crm-qa.yml"
    spec.write_text(QA, encoding="utf-8")
    # Profiling reads crm-qa.yml; drift reads crm-dev.yml too, which says otherwise.
    (specs / "crm-dev.yml").write_text(
        BARE.replace("name: crm", "name: crm-dev")
        + "structure_only: [crm.test_runs]\n"
        + "anonymize:\n"
        + "  crm.accounts:\n    api_token: {null: {}}\n"
        + "  crm.tickets:\n    client_ip:\n      paths:\n        $.v4: {null: {}}\n"
        + "subset:\n  virtual_fks:\n    crm.accounts.owner_id -> crm.contacts.id: {}\n",
        encoding="utf-8",
    )
    response = surveyed(spec, engine, tmp_path / "state", owner="ana@example.com")
    assert isinstance(response, api.SurveyResponse)
    found, current = events(tmp_path / "state")
    token, ip, owner = (
        column_of("accounts", "api_token"),
        column_of("tickets", "client_ip"),
        column_of("accounts", "owner_id"),
    )
    for subject, channel in (
        (token, Channel.HANDLING),
        (ip, Channel.HANDLING),
        (owner, Channel.RELATIONS),
        (key("test_runs"), Channel.DISPOSITION),
    ):
        assert current.decision(subject, channel) is None
        ours = [
            r for r in current.proposed() if r.subject == subject and r.proposed_by == SURVEY_ACTOR
        ]
        assert len(ours) == 1, subject
        (asked,) = owner_questions(found, subject)
        assert ours[0].id in asked.about
        drifted = [r for r in current.proposed() if r.proposed_by.kind is ActorKind.UNKNOWN]
        assert any(r.id in asked.about for r in drifted), subject
    (asked,) = owner_questions(found, token)
    assert asked.question.startswith(
        'The survey gives crm.accounts.api_token {"method":"hash","rule":{"hash":{}}}:'
    )
    assert re.search(
        r"The decision proposed from the pipeline's spec files at [-\d]+ [:\d]+ UTC gives"
        r' crm\.accounts\.api_token \{"method":"null"',
        asked.question,
    )
    assert asked.question.endswith("Which should it be?")
    (path,) = [r for r in current.proposed() if r.subject == PathKey(ip, "$.v4")]
    (asked,) = owner_questions(found, ip)
    assert path.id in asked.about


def test_two_parents_for_one_column_are_asked_about(
    engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = profiling.InferredReference(
        child="crm.accounts",
        column=ColumnName("owner_id"),
        parent="crm.contacts",
        key=ColumnName("id"),
        checked=50,
        matched=49,
    )
    # The first reference found twice decides nothing more.
    reshaped(
        monkeypatch,
        references=lambda bundle: (*bundle.references, bundle.references[0], second),
    )
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    assert isinstance(
        surveyed(spec, engine, tmp_path / "state", owner="ana@example.com"), api.SurveyResponse
    )
    found, current = events(tmp_path / "state")
    owner = column_of("accounts", "owner_id")
    accepted = current.decision(owner, Channel.RELATIONS)
    assert accepted is not None
    assert accepted.choice == RelationsChoice(parent=column_of("owners", "id"))
    (other,) = [r for r in current.proposed() if r.subject == owner]
    assert other.choice == RelationsChoice(parent=column_of("contacts", "id"))
    (asked,) = owner_questions(found, owner)
    assert "crm.contacts.id" in asked.question
    assert "crm.owners.id" in asked.question
    assert {accepted.id, other.id} <= set(asked.about)


def test_a_survey_session_refuses_a_directory_that_holds_a_survey(tmp_path: Path) -> None:
    options = Options(
        owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, mode=SessionMode.SURVEY
    )
    Refine.start(tmp_path, options).stop()
    with pytest.raises(sessions.SurveyedError, match="already holds a survey"):
        Refine.start(tmp_path, options)


def test_a_survey_started_meanwhile_wins(
    engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    options = Options(
        owner="ana@example.com", pipeline=SpecName("crm"), table_parts=2, mode=SessionMode.SURVEY
    )

    def meanwhile(bundle: profiling.Bundle) -> object:
        Refine.start(state, options).stop()
        return bundle.references

    reshaped(monkeypatch, references=meanwhile)
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    response = surveyed(spec, engine, state)
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.SURVEY_FAILED
    assert response.message.endswith("refine serve carries it on")


def test_a_survey_session_that_fails_to_open_says_to_start_again(tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "crm-qa.yml").write_text("- not a mapping\n", encoding="utf-8")
    options = Options(
        owner="ana@example.com",
        pipeline=SpecName("crm"),
        table_parts=2,
        specs=specs,
        mode=SessionMode.SURVEY,
    )
    with pytest.raises(SessionError, match=r"delete .*state and run survey again$"):
        Refine.start(tmp_path / "state", options)


def test_a_rule_with_no_finding_is_a_question(
    engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reshaped(
        monkeypatch,
        gaps=lambda bundle: tuple(g for g in bundle.gaps if g.column != "api_token"),
    )
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    assert isinstance(surveyed(spec, engine, tmp_path / "state"), api.SurveyResponse)
    found, current = events(tmp_path / "state")
    token = column_of("accounts", "api_token")
    assert current.decision(token, Channel.HANDLING) is None
    (asked,) = [e for e in found if isinstance(e, QuestionAsked) and e.subject == token]
    assert "names no finding behind it" in asked.question


def test_a_survey_that_fails_once_started_says_to_start_again(
    engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    out = tmp_path / "out"

    replace = Path.replace

    def broken(self: Path, target: Path) -> Path:
        # The survey's log starts whole; writing the first spec is what fails.
        if EVENTS in self.name:
            return replace(self, target)
        message = "the disk is full"
        raise OSError(message)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", broken)
        response = surveyed(spec, engine, tmp_path / "state", specs=out)
        assert isinstance(response, api.ErrorResponse)
        assert response.error is api.ErrorCode.SURVEY_FAILED
        assert response.message.startswith("the disk is full; ")
        assert response.message.endswith(f"delete {tmp_path / 'state'} and run survey again")
        assert list(out.iterdir()) == []

    calls: list[str] = []
    real = render.RenderedSpec.text

    def second_fails(self: render.RenderedSpec, existing: str | None = None) -> str:
        calls.append(self.name)
        if len(calls) == 1:
            message = "unrenderable"
            raise render.RenderError(message)
        return real(self, existing)

    monkeypatch.setattr(render.RenderedSpec, "text", second_fails)
    response = surveyed(spec, engine, tmp_path / "again", specs=out)
    assert isinstance(response, api.ErrorResponse)
    assert "delete" in response.message
    assert list(out.iterdir()) == []


def test_a_generated_columns_facts_ground_its_sources_rule(ran: Run) -> None:
    email = column_of("notes", "email")
    lower = column_of("notes", "email_lower")
    decided = ran.state.decision(email, Channel.HANDLING)
    assert decided is not None
    grounds = {
        e.seq: e.subject
        for e in ran.events
        if isinstance(e, FactObserved) and e.seq in decided.rests_on
    }
    assert email in grounds.values()
    assert lower in grounds.values()
    assert "(found in email_lower)" in (decided.reasoning or "")


def test_a_table_that_refers_through_a_composite_key_gets_no_rows(
    specs: Path, tmp_path: Path
) -> None:
    found = crm()
    links = table(
        "links",
        ["id", "a", "b"],
        references=[
            ("ab", ("a", "b"), "contacts", ("id", "email")),
            ("gone", ("a",), "nowhere", ("id",)),
        ],
        namespace="crm",
    )
    # groups has a child, but none with a time column to seed it by.
    groups = table("groups", ["id"], namespace="crm")
    members = table(
        "members",
        ["id", "group_id"],
        references=[("member_group", ("group_id",), "groups", ("id",))],
        namespace="crm",
    )
    engine = ProfilingEngine(
        catalog=found.model_copy(update={"tables": (*found.tables, links, groups, members)}),
        source=FakeSource(rows={}),
        script=script(),
    )
    # A size the pipeline's own specs already have isn't proposed again.
    (specs / "crm-contacts-30d.yml").write_text(
        BARE.replace("name: crm", "name: crm-contacts-30d"), encoding="utf-8"
    )
    response = surveyed(specs / "crm-qa.yml", engine, tmp_path / "state")
    assert isinstance(response, api.SurveyResponse)
    found_events, current = events(tmp_path / "state")
    assert facts(found_events, column_of("links", "a"), ReferenceFact) == [
        ReferenceFact(
            parent=column_of("contacts", "id"),
            checked=0,
            matched=0,
            declared=True,
            composite=True,
        )
    ]
    (core,) = [
        f
        for f in facts(found_events, key("contacts"), CoreFact)
        if isinstance(f, CoreFact) and f.role == "root"
    ]
    assert core.attached == (key("links"),)
    (grouped,) = [
        f for f in facts(found_events, key("groups"), CoreFact) if isinstance(f, CoreFact)
    ]
    assert grouped.busiest is None
    offered = {
        r.subject: r.choice
        for r in current.proposed()
        if r.proposed_by == SURVEY_ACTOR and isinstance(r.subject, SizeKey)
    }
    assert set(offered) == {SizeKey("contacts-by-activities-30d")}
    choice = offered[SizeKey("contacts-by-activities-30d")]
    assert isinstance(choice, SizesChoice)
    assert choice.seeds["crm.links"] == "FALSE"
    seeds = [f for f in facts(found_events, key("contacts"), SeedFact) if isinstance(f, SeedFact)]
    assert seeds
    assert all(
        f.rows < 1000 + 50 + 500 + 200 + 10 + 10 for f in seeds if f.seeding is Seeding.CHILD
    )


def test_a_survey_with_no_window_to_seed_by_asks_which_sizes(
    specs: Path, engine: ProfilingEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def untimed(bundle: profiling.Bundle) -> tuple[profiling.TableProfile, ...]:
        # Time columns, but no window profiling could count.
        return tuple(
            t
            if t.time is None
            else t.model_copy(update={"time": t.time.model_copy(update={"windows": ()})})
            for t in bundle.tables
        )

    reshaped(monkeypatch, tables=untimed)
    response = surveyed(specs / "crm-qa.yml", engine, tmp_path / "state")
    assert isinstance(response, api.SurveyResponse)
    found_events, current = events(tmp_path / "state")
    assert not [
        r
        for r in current.proposed()
        if isinstance(r.subject, SizeKey) and r.proposed_by == SURVEY_ACTOR
    ]
    question = next(
        e
        for e in found_events
        if isinstance(e, QuestionAsked) and e.subject is None and e.actor == SURVEY_ACTOR
    )
    assert question.question.startswith("The survey proposed no size seeded from a core table.")
    declared = facts(found_events, column_of("activities", "id"), ReferenceFact)
    assert declared == [
        ReferenceFact(parent=column_of("contacts", "id"), checked=0, matched=0, declared=True)
    ]


NAMED = """\
anonymize:
  crm.contacts:
    first_name:
      faker: first_name
  crm.accounts:
    name:
      faker: name
"""
"""Hand-written rules on name columns, which verify's pattern scan doesn't catch."""


def test_a_spec_file_drift_cannot_read_is_refused(engine: ProfilingEngine, tmp_path: Path) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    misnamed = specs / "crm-all.yml"
    written = BARE.replace("name: crm", "name: patest") + NAMED
    misnamed.write_text(written, encoding="utf-8")
    # As the --spec, its rules would count as covered; as the file of size all, the survey
    # would render over it. Either way the rules would go without anyone deciding.
    outside = tmp_path / "crm.yml"
    outside.write_text(BARE, encoding="utf-8")
    for spec in (misnamed, outside):
        response = surveyed(spec, engine, tmp_path / "state", specs=specs)
        assert isinstance(response, api.ErrorResponse)
        assert response.error is api.ErrorCode.SURVEY_FAILED
        assert response.message.startswith("crm-all.yml holds the spec 'patest';")
        assert response.message.endswith("rename the file, or set its name to the size it holds")
        assert not (tmp_path / "state").exists()
        assert misnamed.read_text(encoding="utf-8") == written
        assert yaml.safe_load(misnamed.read_text(encoding="utf-8"))["anonymize"] == {
            "crm.contacts": {"first_name": {"faker": "first_name"}},
            "crm.accounts": {"name": {"faker": "name"}},
        }
    misnamed.write_text("- not a spec\n", encoding="utf-8")
    response = surveyed(outside, engine, tmp_path / "state", specs=specs)
    assert isinstance(response, api.ErrorResponse)
    assert response.error is api.ErrorCode.SURVEY_FAILED
    assert response.message == "crm-all.yml is not a mapping of spec settings"


def test_a_size_still_open_takes_the_rules_the_survey_accepted(
    engine: ProfilingEngine, tmp_path: Path
) -> None:
    specs = tmp_path / "specs"
    specs.mkdir()
    spec = specs / "crm-all.yml"
    seeds = "subset:\n  seeds:\n    crm.contacts: created_at <= :as_of\n"
    written = BARE.replace("name: crm", "name: crm-all") + seeds
    spec.write_text(written, encoding="utf-8")
    response = surveyed(spec, engine, tmp_path / "state", owner="ana@example.com")
    assert isinstance(response, api.SurveyResponse)
    assert [Path(f).name for f in response.files] == ["crm-all.yml"]
    found, current = events(tmp_path / "state")
    # The survey's own size all differs from the file's, so it accepts neither and asks.
    assert current.accepted(Channel.SIZES) == []
    assert owner_questions(found, SizeKey("all"))
    accepted = {
        r.subject
        for r in current.accepted(Channel.HANDLING)
        if r.decided_by == SURVEY_ACTOR and isinstance(r.choice, HandlingChoice) and r.choice.rule
    }
    assert {contacts("first_name"), contacts("email"), key("accounts", "name")} <= accepted
    text = spec.read_text(encoding="utf-8")
    # The file's own seeds keep their lines; only the survey's accepted decisions are new.
    assert text.startswith(BARE.replace("name: crm", "name: crm-all"))
    assert seeds in text
    rendered = yaml.safe_load(text)
    assert rendered["subset"]["seeds"] == {"crm.contacts": "created_at <= :as_of"}
    assert rendered["anonymize"]["crm.contacts"]["first_name"] == {"faker": "first_name"}
    assert rendered["anonymize"]["crm.contacts"]["email"] == {"faker": "email"}
    assert rendered["anonymize"]["crm.accounts"]["name"] == {"faker": "name"}
    assert "crm.test_runs" in rendered["exclude"]["tables"]
