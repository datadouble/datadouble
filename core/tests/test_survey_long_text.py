# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Tables that look like logs: how the survey finds them, and what it suggests (decision 430)."""

import dataclasses
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from test_judge import FakeJudge, JudgeFactory, verdict
from test_survey_first import BARE, events, registry_for, surveyed
from test_survey_judging import Setup, start
from test_survey_judging import run as judge_run
from test_survey_profiling import STAMP, TEXT, ProfilingEngine, Script, ago, name

from datadouble import api
from datadouble.catalog import Catalog, Column, ColumnKind, Table
from datadouble.classify import Brief, Judgement, ModelEntry, Row, judged
from datadouble.engine import SampleRow, TableStats
from datadouble.names import ColumnName
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.spec import (
    ImageFormat,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
    load_spec,
)
from datadouble.survey import profiling
from datadouble.survey.keys import ColumnKey, PathKey, PolicyKey, TableKey
from datadouble.survey.long_text import (
    KEPT,
    LongText,
    log_named,
    looks_like_a_log,
    measured,
    rounded,
    size_words,
)
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    DecisionStatus,
    Event,
    FactObserved,
    HandlingChoice,
    LogFact,
    Method,
    PolicyChoice,
    QuestionAsked,
    Selector,
)
from datadouble.survey.session import SURVEY_ACTOR, Caller, Note, Propose
from datadouble.survey.state import DecisionRecord, State
from fakes import FakeSource, catalog, table

ANA = Caller(Actor(id="ana", kind=ActorKind.HUMAN))
LOG = TableKey(("crm", "request_log"))
TRACE = ColumnKey(LOG, ColumnName("trace"))
BODY = ColumnKey(LOG, ColumnName("body"))
FRAME = "at reader.next (reader.py line 40) while reading the next page of results "
"""A stack frame with nothing personal in it."""
STACK = FRAME * 40
WRITTEN = f"write to pat@corp.net about the order {FRAME * 40}"
CUT = HandlingChoice(
    method=Method.SHORTEN, rule=ShortenRule(shorten=ShortenOptions(characters=KEPT))
)
ROWS = 2_000_000


# Measuring


def column(called: str, kind: ColumnKind = TEXT) -> Column:
    return Column(name=ColumnName(called), type=str(kind), kind=kind, nullable=True)


TWO = (column("id", ColumnKind.INTEGER), column("trace"))


def rows_of(*values: str | None, count: int = 30) -> list[SampleRow]:
    return [(str(index), values[index % len(values)]) for index in range(count)]


def test_long_text_is_measured_from_the_sample() -> None:
    found = measured(TWO, rows_of("x" * 3000), 1_000_000, None)
    assert found is not None
    (trace,) = found.columns
    assert (trace.column, trace.characters, trace.saving) == ("trace", 3000, 2_500_000_000)
    assert found.share == 1.0
    assert found.bytes == pytest.approx(3_000_000_000, rel=0.01)


def test_bytes_and_characters_are_told_apart() -> None:
    found = measured(TWO, rows_of("\N{GRINNING FACE}" * 1000), 1_000_000, None)
    assert found is not None
    (trace,) = found.columns
    # Half of the characters go, and each takes four bytes.
    assert (trace.characters, trace.saving) == (1000, 2_000_000_000)


def test_text_the_engine_compresses_saves_less() -> None:
    found = measured(TWO, rows_of("x" * 3000), 1_000_000, 300_000_000)
    assert found is not None
    assert found.bytes == 300_000_000
    assert found.columns[0].saving == 250_000_000


@pytest.mark.parametrize(
    ("sampled", "rows", "size"),
    [
        (rows_of("x" * 3000), None, None),
        (rows_of("x" * 3000), 0, None),
        (rows_of("x" * 3000, count=19), 1_000_000, None),
        (rows_of(None), 1_000_000, None),
        (rows_of("x" * KEPT), 1_000_000, None),
        # Too few of the values are long to say what the rest are like.
        (rows_of("x" * 3000, None), 1_000_000, None),
        # A small table copies in a moment.
        (rows_of("x" * 3000), 10_000, None),
        # Something else fills the table, such as binary columns.
        (rows_of("x" * 3000), 1_000_000, 9_000_000_000),
    ],
)
def test_most_tables_are_not_filled_by_long_text(
    sampled: Sequence[SampleRow], rows: int | None, size: int | None
) -> None:
    assert measured(TWO, sampled, rows, size) is None


@pytest.mark.parametrize(
    "called",
    [
        "request_log",
        "logs",
        "RequestLog",
        "billing_events",
        "page_versions",
        "audits",
        "order_history",
        "request_log_2026_01",
        "events_p202601",
        "Sync_Event__c",
    ],
)
def test_names_that_say_log(called: str) -> None:
    assert log_named(called)


@pytest.mark.parametrize("called", ["contacts", "catalog", "blog", "logins", "event_types"])
def test_names_that_do_not(called: str) -> None:
    assert not log_named(called)


def test_no_single_sign_is_enough() -> None:
    none = {"named": False, "timed": False, "unreferenced": False}
    assert not looks_like_a_log(**none, judged=True)
    for sign in none:
        assert not looks_like_a_log(**{**none, sign: True}, judged=None)
        assert not looks_like_a_log(**{**none, sign: True}, judged=False)
        assert looks_like_a_log(**{**none, sign: True}, judged=True)


def test_sizes_and_estimates_read_as_estimates() -> None:
    assert [rounded(number) for number in (0, 7, 1234.5, 987_654)] == [0, 7, 1200, 990_000]
    sizes = (5_000, 120e6, 4.2e9, 3e12)
    assert [size_words(size) for size in sizes] == ["5 kB", "120 MB", "4.2 GB", "3 TB"]


# Surveying


def request_log(**kinds: ColumnKind) -> Table:
    held = {"happened": STAMP, "status": TEXT, "trace": TEXT, "body": TEXT, **kinds}
    return table(
        "request_log",
        ["id", *held],
        nullable=["trace", "body"],
        kinds=held,
        namespace="crm",
    )


def log_rows(trace: str = STACK, body: str = STACK) -> list[SampleRow]:
    return [(str(n), ago(n % 5), "error", trace, body) for n in range(40)]


@dataclass
class LogJudge(FakeJudge):
    """A judge that also says whether each table is a log, one answer a call."""

    logs: Mapping[str, list[object]] = field(default_factory=dict[str, list[object]])

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        answer = super().judge(brief, rows, more)
        said = self.logs.get(brief.table, [])
        return dataclasses.replace(answer, log=judged(brief, [], said.pop(0)).log if said else None)


def engine_of(
    log: Table | None = None,
    sampled: list[SampleRow] | None = None,
    *others: Table,
    indexed: bool = True,
) -> ProfilingEngine:
    log = log or request_log()
    contact = table("contacts", ["id", "email"], kinds={"email": TEXT}, namespace="crm")
    script = Script(
        stats=tuple(
            TableStats(
                table=each.name,
                rows=ROWS,
                bytes=None,
                written=None,
                indexed=(ColumnName("happened"),) if indexed else (),
            )
            for each in (log, *others)
        ),
        samples={
            log.name: log_rows() if sampled is None else sampled,
            contact.name: [("1", "pat@corp.net")],
        },
        counts={log.name: 1000},
    )
    found: Catalog = catalog(log, contact, *others)
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    return ProfilingEngine(
        catalog=found, source=FakeSource(rows={}), script=script, capabilities_=capabilities
    )


@dataclass(frozen=True)
class Found:
    events: list[Event]
    state: State
    text: str
    specs: str

    def fact(self) -> LogFact:
        (fact,) = [
            e.fact
            for e in self.events
            if isinstance(e, FactObserved) and isinstance(e.fact, LogFact)
        ]
        return fact

    def proposed(self, key: ColumnKey) -> list[DecisionRecord]:
        return [r for r in self.state.proposed() if r.subject == key]

    def asked(self, key: object) -> list[str]:
        return [
            e.question for e in self.events if isinstance(e, QuestionAsked) and e.subject == key
        ]


def survey(tmp_path: Path, engine: ProfilingEngine, spec: str = BARE) -> Found:
    written = tmp_path / "crm.yml"
    written.write_text(spec, encoding="utf-8")
    response = surveyed(written, engine, tmp_path / "state", specs=tmp_path / "out", windows=(7,))
    assert isinstance(response, api.SurveyResponse), response
    found, state = events(tmp_path / "state")
    rendered = "".join(p.read_text("utf-8") for p in sorted((tmp_path / "out").iterdir()))
    log = "".join(p.read_text("utf-8") for p in (tmp_path / "state").rglob("*.jsonl"))
    return Found(found, state, log, rendered)


def test_a_log_gets_a_fact_and_proposals_nobody_accepted(tmp_path: Path) -> None:
    found = survey(tmp_path, engine_of())
    fact = found.fact()
    assert (fact.rows, fact.kept, fact.sampled) == (ROWS, KEPT, 40)
    assert (fact.named, fact.time, fact.referenced_by, fact.judged) == (True, "happened", (), None)
    assert [each.column for each in fact.columns] == ["trace", "body"]
    assert fact.share > 0.9
    for key in (TRACE, BODY):
        (proposal,) = found.proposed(key)
        assert proposal.choice == CUT
        assert proposal.proposed_by == SURVEY_ACTOR
        assert proposal.rests_on
        # Nothing holds yet: the column is still one with no handling.
        assert found.state.decision(key, Channel.HANDLING) is None
    why = found.proposed(TRACE)[0].reasoning or ""
    assert "crm.request_log looks like a log: its name says so, happened leads an index" in why
    assert "no table is known to refer to it" in why
    assert "keeping the first 500 saves about" in why
    assert "a size's seed can keep only its recent rows, by happened" in why
    assert "or the table can be copied empty" in why
    assert "it doesn't anonymize the column" in why
    assert "shorten" not in found.specs


def test_the_event_log_holds_no_sampled_text(tmp_path: Path) -> None:
    found = survey(tmp_path, engine_of())
    assert found.text
    assert "reader.py" not in found.text


def test_an_ordinary_table_full_of_text_is_left_alone(tmp_path: Path) -> None:
    pages = request_log().model_copy(update={"name": name("pages")})
    child = table(
        "links",
        ["id", "page_id"],
        references=[("links_fk", ("page_id",), "pages", ("id",))],
        namespace="crm",
    )
    found = survey(tmp_path, engine_of(pages, None, child, indexed=False))
    assert not [
        e for e in found.events if isinstance(e, FactObserved) and isinstance(e.fact, LogFact)
    ]
    assert not [
        r
        for r in found.state.proposed()
        if isinstance(r.choice, HandlingChoice) and r.choice.method is Method.SHORTEN
    ]


def test_tables_that_refer_to_a_log_are_named(tmp_path: Path) -> None:
    children = [
        table(
            f"{each}_notes",
            ["id", "log_id"],
            references=[("fk", ("log_id",), "request_log", ("id",))],
            namespace="crm",
        )
        for each in "abcd"
    ]
    found = survey(tmp_path, engine_of(None, None, *children))
    assert len(found.fact().referenced_by) == 4
    why = found.proposed(TRACE)[0].reasoning or ""
    assert "But crm.a_notes, crm.b_notes, crm.c_notes and 1 more refer to it." in why
    assert "no table is known to refer to it" not in why
    alone = tmp_path / "alone"
    alone.mkdir()
    one = survey(alone, engine_of(None, None, children[0]))
    assert "But crm.a_notes refers to it." in (one.proposed(TRACE)[0].reasoning or "")


def test_a_log_without_an_indexed_time_still_says_so(tmp_path: Path) -> None:
    found = survey(tmp_path, engine_of(indexed=False))
    assert found.fact().time is None
    why = found.proposed(TRACE)[0].reasoning or ""
    assert "To save more, a size's seed can keep only its recent rows, or" in why


def test_text_with_personal_data_is_scrubbed_before_it_is_cut(tmp_path: Path) -> None:
    found = survey(tmp_path, engine_of(None, log_rows(body=WRITTEN)))
    held = found.state.decision(BODY, Channel.HANDLING)
    assert held is not None
    assert isinstance(held.choice, HandlingChoice)
    # The survey accepts the scrub as it always did; the cut waits for a person.
    assert isinstance(held.choice.rule, ScrubRule)
    assert held.choice.rule.shorten is None
    (proposal,) = found.proposed(BODY)
    assert isinstance(proposal.choice, HandlingChoice)
    assert proposal.choice.method is Method.SCRUB
    assert proposal.choice.rule == held.choice.rule.model_copy(
        update={"shorten": ShortenOptions(characters=KEPT)}
    )
    assert "The whole text is scrubbed before it is cut." in (proposal.reasoning or "")
    # The column with nothing personal gets the cut alone.
    assert [r.choice for r in found.proposed(TRACE)] == [CUT]


def test_json_documents_get_a_question_about_the_rows(tmp_path: Path) -> None:
    document = json.dumps({"frames": [FRAME] * 40})
    log = request_log(trace=ColumnKind.JSON)
    found = survey(tmp_path, engine_of(log, log_rows(document, document)))
    assert all(each.documents for each in found.fact().columns)
    assert not found.proposed(TRACE)
    assert not found.proposed(BODY)
    (question,) = [q for q in found.asked(LOG) if "looks like a log" in q]
    assert "Its long text is in trace and body, which can't be cut short." in question
    assert question.endswith("Does any copy need all of its rows?")


def test_a_column_no_build_could_cut_is_not_suggested(tmp_path: Path) -> None:
    log = request_log()
    changes: dict[str, dict[str, object]] = {
        "trace": {"unique": True},
        "body": {"generated_from": (ColumnName("status"),)},
    }
    columns = tuple(c.model_copy(update=changes.get(c.name, {})) for c in log.columns)
    found = survey(tmp_path, engine_of(log.model_copy(update={"columns": columns})))
    assert not found.proposed(TRACE)
    assert any("can't be cut short" in question for question in found.asked(LOG))


SHORTENED = f"""\
{BARE}anonymize:
  crm.request_log:
    body:
      shorten:
        characters: 100
"""


def test_a_shortened_column_is_one_without_a_privacy_rule(tmp_path: Path) -> None:
    """A spec that only shortens a column still hears what is personal in it."""
    engine = engine_of(None, log_rows(body=WRITTEN))
    spec = tmp_path / "crm.yml"
    spec.write_text(SHORTENED, encoding="utf-8")
    options = profiling.Options(work=tmp_path / "work", models=())
    bundle = profiling.profile(load_spec(spec), registry_for(engine), options).bundle
    log = next(t for t in bundle.tables if t.table == "crm.request_log")
    assert not next(c for c in log.columns if c.column == "body").covered
    assert any(gap.table == "crm.request_log" and gap.column == "body" for gap in bundle.gaps)
    scrubbed = SHORTENED.replace("      shorten", "      scrub: [email]\n      shorten")
    spec.write_text(scrubbed, encoding="utf-8")
    options = profiling.Options(work=tmp_path / "more", models=())
    bundle = profiling.profile(load_spec(spec), registry_for(engine), options).bundle
    log = next(t for t in bundle.tables if t.table == "crm.request_log")
    assert next(c for c in log.columns if c.column == "body").covered
    assert not any(gap.column == "body" for gap in bundle.gaps)


def test_a_set_gets_no_suggestion_to_shorten_it(tmp_path: Path) -> None:
    log = request_log()
    columns = tuple(
        c.model_copy(update={"type": "set"}) if c.name == "trace" else c for c in log.columns
    )
    engine = engine_of(log.model_copy(update={"columns": columns}))
    engine.capabilities_ = engine.capabilities_.model_copy(update={"set_types": ("set",)})
    found = survey(tmp_path, engine)
    assert found.proposed(TRACE) == []
    assert found.proposed(BODY)


def test_rules_are_described_as_what_they_do() -> None:
    cut = ShortenRule(shorten=ShortenOptions(characters=80))
    assert profiling.describe_rule(cut) == "shorten to 80 characters, not anonymized"
    both = ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=ShortenOptions(characters=80))
    assert profiling.describe_rule(both) == "scrub `email`, then keep the first 80 characters"


# A session's judge pass

QA = """\
name: crm-qa
sources:
  app:
    engine: fake
"""


@dataclass
class Session:
    setup: Setup

    def passed(self, judge: FakeJudge) -> None:
        report = judge_run(self.setup.judge_pass(judge))
        assert report["state"] == "done", report

    def proposals(self, key: ColumnKey, *statuses: DecisionStatus) -> list[HandlingChoice]:
        wanted = statuses or (DecisionStatus.PROPOSED,)
        return [
            record.choice
            for record in self.setup.refine.state.decisions.values()
            if record.subject == key
            and record.status in wanted
            and isinstance(record.choice, HandlingChoice)
        ]

    def logs(self) -> list[LogFact]:
        return [
            e.fact
            for e in self.setup.refine.survey.events
            if isinstance(e, FactObserved) and isinstance(e.fact, LogFact)
        ]


@pytest.fixture
def open_session() -> Iterator[list[Setup]]:
    opened: list[Setup] = []
    yield opened
    for each in opened:
        each.refine.stop()


def session(
    opened: list[Setup], tmp_path: Path, engine: ProfilingEngine, spec: str = QA
) -> Session:
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "crm-qa.yml").write_text(spec, encoding="utf-8")
    setup = start(tmp_path / "state", specs, engine)
    opened.append(setup)
    return Session(setup)


PERSONAL: Mapping[str, list[object]] = {
    "crm.request_log": [verdict("trace", "none", 0.9), verdict("body", "free_text", 0.9)]
}


def test_a_judge_confirms_a_log(tmp_path: Path, open_session: list[Setup]) -> None:
    found = session(open_session, tmp_path, engine_of())
    found.passed(LogJudge(logs={"crm.request_log": [True]}))
    (fact,) = found.logs()
    assert fact.judged is True
    assert found.proposals(TRACE) == [CUT]
    (record,) = [
        r for r in found.setup.refine.state.proposed() if r.subject == TRACE and r.choice == CUT
    ]
    assert "the judge model read it as one" in (record.reasoning or "")


def test_a_judge_that_reads_something_else_stops_the_suggestion(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    found = session(open_session, tmp_path, engine_of())
    found.passed(LogJudge(logs={"crm.request_log": [False]}))
    (fact,) = found.logs()
    assert fact.judged is False
    assert found.proposals(TRACE) == []


def test_one_proposal_scrubs_and_cuts_what_a_judge_calls_personal(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    found = session(open_session, tmp_path, engine_of(None, log_rows(body=WRITTEN)))
    found.passed(LogJudge(answers=PERSONAL, logs={"crm.request_log": [True]}))
    (choice,) = found.proposals(BODY)
    assert choice.method is Method.SCRUB
    assert isinstance(choice.rule, ScrubRule)
    assert choice.rule.shorten == ShortenOptions(characters=KEPT)


def test_a_personal_column_nothing_scrubs_gets_no_cut(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    found = session(open_session, tmp_path, engine_of())
    answers: dict[str, list[object]] = {
        "crm.request_log": [verdict("trace", "person", 0.9), verdict("body", "none", 0.9)]
    }
    found.passed(LogJudge(answers=answers, logs={"crm.request_log": [True]}))
    assert CUT not in found.proposals(TRACE)
    assert found.proposals(BODY) == [CUT]


def test_a_shortened_column_is_still_judged_and_keeps_its_length(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    spec = QA + SHORTENED.removeprefix(BARE)
    found = session(open_session, tmp_path, engine_of(None, log_rows(body=WRITTEN)), spec)
    judge = LogJudge(answers=PERSONAL, logs={"crm.request_log": [True]})
    found.passed(judge)
    (choice,) = found.proposals(BODY)
    assert isinstance(choice.rule, ScrubRule)
    assert choice.rule.shorten == ShortenOptions(characters=100)


def test_a_scrub_that_has_a_cut_and_a_public_column_get_no_suggestion(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    spec = f"""\
{QA}anonymize:
  crm.request_log:
    body:
      scrub: [email]
      shorten:
        characters: 100
    trace:
      hash: {{}}
"""
    found = session(open_session, tmp_path, engine_of(), spec)
    found.passed(LogJudge(logs={"crm.request_log": [True]}))
    assert found.proposals(BODY) == []
    assert found.proposals(TRACE) == []


def test_a_scrub_a_person_accepted_is_offered_the_cut(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    spec = f"{QA}anonymize:\n  crm.request_log:\n    body:\n      scrub: [email]\n"
    found = session(open_session, tmp_path, engine_of(), spec)
    found.passed(LogJudge(logs={"crm.request_log": [True]}))
    (choice,) = found.proposals(BODY)
    assert isinstance(choice.rule, ScrubRule)
    assert choice.rule.shorten == ShortenOptions(characters=KEPT)


def test_a_policy_that_shortens_does_not_hide_the_personal_data(
    tmp_path: Path, open_session: list[Setup]
) -> None:
    """A person who said how long the text is said nothing about what is in it."""
    found = session(open_session, tmp_path, engine_of(None, log_rows(body=WRITTEN)))
    refine = found.setup.refine
    cut = HandlingChoice(
        method=Method.SHORTEN, rule=ShortenRule(shorten=ShortenOptions(characters=80))
    )
    policy = PolicyChoice(
        statement="Bodies keep their start", selector=Selector(columns=("body",)), decides=cut
    )
    key = PolicyKey("bodies")
    asked = Propose(subject=key, choice=policy, reasoning="ok", if_version=refine.version(key))
    seq = refine.propose(ANA, asked).event.seq
    refine.accept(ANA, seq, Note(reasoning="ok", if_version=refine.version(key)))
    decided = refine.state.decision(BODY, Channel.HANDLING)
    assert decided is not None
    assert (decided.choice, decided.policy) == (cut, key)
    found.passed(LogJudge(answers=PERSONAL, logs={"crm.request_log": [True]}))
    (choice,) = found.proposals(BODY)
    assert isinstance(choice.rule, ScrubRule)
    assert choice.rule.shorten == ShortenOptions(characters=80)


@pytest.mark.parametrize("subject", [TRACE, PathKey(TRACE, "$.user")])
def test_a_column_with_an_open_question_gets_no_plain_cut(
    tmp_path: Path, open_session: list[Setup], subject: ColumnKey | PathKey
) -> None:
    found = session(open_session, tmp_path, engine_of())
    question = QuestionAsked(
        actor=SURVEY_ACTOR, subject=subject, question="It looks personal. How to handle it?"
    )
    found.setup.refine.record(question)
    found.passed(LogJudge(logs={"crm.request_log": [True]}))
    assert found.proposals(TRACE) == []
    assert found.proposals(BODY) == [CUT]


def test_nobody_is_asked_twice(tmp_path: Path, open_session: list[Setup]) -> None:
    found = session(open_session, tmp_path, engine_of())
    refine = found.setup.refine
    asked = Propose(subject=TRACE, choice=CUT, reasoning="try it", if_version=refine.version(TRACE))
    turned_down = refine.propose(ANA, asked).event.seq
    refine.reject(
        ANA, turned_down, Note(reasoning="we read whole traces", if_version=refine.version(TRACE))
    )
    found.passed(LogJudge(logs={"crm.request_log": [True]}))
    assert found.proposals(TRACE) == []
    assert found.proposals(BODY) == [CUT]


@pytest.mark.parametrize(
    ("said", "log"),
    [([True, True], True), ([False, False], False), ([True, False], None), ([True, "yes"], None)],
)
def test_a_judges_calls_must_agree(tmp_path: Path, said: list[object], log: bool | None) -> None:
    judge = LogJudge(logs={"crm.request_log": [*said]})
    spec = tmp_path / "crm.yml"
    spec.write_text(BARE, encoding="utf-8")
    engine = engine_of()
    registry = Registry(
        engines={"fake": lambda: engine}, stores={}, classifiers={"judge": JudgeFactory(judge)}
    )
    # Three columns to a call, so the table's five take two.
    options = profiling.Options(
        work=tmp_path / "work",
        models=(ModelEntry(name="llm", kind="judge", model="example/llm"),),
        judge_call_entries=3,
    )
    bundle = profiling.profile(load_spec(spec), registry, options).bundle
    assert len([call for call in judge.calls if call[0] == "crm.request_log"]) == 2
    found = next(t for t in bundle.tables if t.table == "crm.request_log")
    assert found.log is log


def test_measured_text_is_a_model_a_bundle_holds() -> None:
    found = measured(TWO, rows_of("x" * 3000), 1_000_000, None)
    assert found is not None
    assert LongText.model_validate_json(found.model_dump_json()) == found
