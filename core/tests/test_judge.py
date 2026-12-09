# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Judging whole tables with a generative model, and sampling for it (decision 185)."""

import io
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_discover import SPEC, ProfilingEngine, crm, name, script

from datadouble import discover, progress
from datadouble.classify import (
    Brief,
    BriefColumn,
    Classifier,
    ClassifierFactory,
    ClassifyError,
    Judge,
    Judged,
    Judgement,
    ModelEntry,
    Row,
    Verdict,
    judged,
)
from datadouble.discover import (
    ColumnProfile,
    ColumnVerdict,
    Options,
    Severity,
    advise,
    findings,
    merged,
    slices,
)
from datadouble.engine import SampleMethod
from datadouble.names import ColumnName, TableName
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.runtime import ContainerRuntime
from datadouble.spec import ImageFormat, load_spec
from fakes import FakeSource

BRIEF = Brief(
    table="crm.contacts",
    columns=(
        BriefColumn(name="name", type="text", nullable=False),
        BriefColumn(name="profile", type="json", nullable=True, paths=("$.email",)),
    ),
)


def verdict(column: str, kind: str, confidence: object, path: str = "") -> dict[str, object]:
    return {"column": column, "path": path, "kind": kind, "confidence": confidence}


def test_only_the_briefs_columns_paths_and_kinds_are_kept() -> None:
    answer = judged(
        BRIEF,
        [
            verdict("name", "person", 0.9),
            verdict("profile", "email", 1, "$.email"),
            verdict("other", "person", 0.9),
            verdict("profile", "email", 0.9, "$.phone"),
            verdict("name", "secret", 0.9),
            verdict("name", "person", 1.5),
            verdict("name", "person", confidence=True),
            {**verdict("name", "person", 0.9), "why": "Pat"},
            "Pat",
        ],
    )
    assert answer.verdicts == [
        Verdict("name", None, Judged.PERSON, 0.9),
        Verdict("profile", "$.email", Judged.EMAIL, 1.0),
    ]
    assert (answer.dropped, answer.unreadable) == (7, False)
    assert judged(BRIEF, {"columns": []}) == Judgement(verdicts=[], dropped=1, unreadable=True)


def _rows(count: int, width: int) -> list[Row]:
    return [{"n": str(i).ljust(width, "x")} for i in range(count)]


def test_rows_are_dealt_into_calls_that_fit() -> None:
    small = _rows(4, 5)
    assert slices(small, 1000, 3) == [small]
    dealt = slices(_rows(6, 40), 120, 3)
    assert [[str(row["n"])[:1] for row in group] for group in dealt] == [
        ["0", "3"],
        ["1", "4"],
        ["2", "5"],
    ]
    # Rows that fit in no call are left out; a call takes one row whatever its size.
    assert [len(group) for group in slices(_rows(9, 100), 120, 3)] == [1, 1, 1]
    assert slices([], 100, 3) == []


def test_calls_are_merged_so_any_personal_verdict_counts() -> None:
    def call(*verdicts: Verdict) -> Judgement:
        return Judgement(verdicts=list(verdicts))

    found = merged(
        [
            call(
                Verdict("name", None, Judged.PERSON, 0.6),
                Verdict("name", None, Judged.PERSON, 0.9),
                Verdict("name", None, Judged.PERSON, 0.5),
                Verdict("city", None, Judged.LOCATION, 0.7),
                Verdict("code", None, Judged.NONE, 0.9),
            ),
            call(
                Verdict("name", None, Judged.NONE, 0.8),
                Verdict("city", None, Judged.LOCATION, 0.8),
                Verdict("note", None, Judged.FREE_TEXT, 0.5),
            ),
            call(
                Verdict("name", None, Judged.PERSON, 0.7), Verdict("note", None, Judged.EMAIL, 0.6)
            ),
        ]
    )
    assert found == {
        ("name", None): ColumnVerdict(
            path=None, kind=Judged.PERSON, confidence=0.9, agreed=2, calls=3
        ),
        ("city", None): ColumnVerdict(
            path=None, kind=Judged.LOCATION, confidence=0.8, agreed=2, calls=3
        ),
        ("note", None): ColumnVerdict(
            path=None, kind=Judged.EMAIL, confidence=0.6, agreed=1, calls=3
        ),
        ("code", None): ColumnVerdict(
            path=None, kind=Judged.NONE, confidence=0.9, agreed=1, calls=3
        ),
    }


@dataclass
class FakeJudge:
    """Answers each table with its scripted verdicts, through :func:`judged`."""

    answers: Mapping[str, list[object]] = field(default_factory=dict[str, list[object]])
    unreadable: frozenset[str] = frozenset()
    fail_on: str | None = None
    calls: list[tuple[str, list[Row], dict[str, list[str]]]] = field(
        default_factory=list[tuple[str, list[Row], dict[str, list[str]]]]
    )
    asked: list[str] | None = None
    delay: float = 0.0
    in_flight: int = 0
    peak: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    fail_together: threading.Barrier | None = None

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        assert self.asked is None or self.asked[-1] == "profiling ended"
        if brief.table == self.fail_on:
            message = "the model went away"
            raise ClassifyError(message)
        if self.fail_together is not None:
            self.fail_together.wait(timeout=10)
            message = "the model went away"
            raise ClassifyError(message)
        with self.lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        try:
            time.sleep(self.delay)
        finally:
            with self.lock:
                self.in_flight -= 1
        self.calls.append((brief.table, list(rows), {k: list(v) for k, v in more.items()}))
        if brief.table in self.unreadable:
            return judged(brief, None)
        return judged(brief, self.answers.get(brief.table, []))


@dataclass
class JudgeFactory:
    judge: FakeJudge

    def __call__(
        self, entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier | Judge]:
        return self._open()

    @contextmanager
    def _open(self) -> Generator[Classifier | Judge]:
        yield self.judge


def run(
    tmp_path: Path,
    judge: FakeJudge | None,
    *,
    methods: Mapping[TableName, SampleMethod] | None = None,
    present: Mapping[tuple[TableName, ColumnName], list[str] | None] | None = None,
    characters: int = 500,
    concurrency: int = 1,
) -> tuple[discover.Discovered, list[str]]:
    scripted = script()
    scripted.methods.update(methods or {})
    scripted.present.update(present or {})
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    engine = ProfilingEngine(
        catalog=crm(), source=FakeSource(rows={}), script=scripted, capabilities_=capabilities
    )
    classifiers: dict[str, ClassifierFactory] = {}
    models: tuple[ModelEntry, ...] = ()
    if judge is not None:
        judge.asked = scripted.asked
        classifiers["judge"] = JudgeFactory(judge)
        models = (
            ModelEntry(name="llm", kind="judge", model="example/llm", concurrency=concurrency),
        )
    registry = Registry(engines={"fake": lambda: engine}, stores={}, classifiers=classifiers)
    path = tmp_path / "crm.yml"
    path.write_text(SPEC, encoding="utf-8")
    options = Options(output=tmp_path / "out", models=models, judge_characters=characters)
    return discover.discover(load_spec(path), registry, options), scripted.asked


ANSWERS: Mapping[str, list[object]] = {
    "crm.contacts": [
        verdict("first_name", "person", 0.9),
        verdict("notes", "free_text", 0.7),
        verdict("phone", "location", 0.5),
        verdict("profile", "email", 0.95, "$.*.<email>"),
        verdict("profile", "person", 0.9, "$.nowhere"),
        verdict("nope", "person", 0.9),
    ],
    "crm.accounts": [
        verdict("api_token", "credential", 0.85),
        verdict("owner_id", "person", 0.6),
        verdict("name", "none", 0.9),
    ],
    "crm.activities": [verdict("kind", "person", 0.85)],
    "crm.notes": [verdict("body", "free_text", 0.8), verdict("memo", "free_text", 0.4)],
}


def _columns(bundle: discover.Bundle, table: str) -> dict[str, ColumnProfile]:
    return {str(c.column): c for t in bundle.tables if t.table == table for c in t.columns}


def test_discover_judges_each_table_and_keeps_only_kinds(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, unreadable=frozenset({"crm.plans"}))
    found, _ = run(tmp_path, judge, characters=12)
    bundle = found.bundle
    info = bundle.classifier
    assert info is not None
    assert (info.kind, info.calls) == ("judge", len(judge.calls))
    assert info.judged == len(judge.calls) - 1
    assert info.dropped == 2 + 1  # two verdicts, and the unreadable answer
    assert all(
        len(v) <= 12 for _, rows, _ in judge.calls for row in rows for v in row.values() if v
    )
    contacts = _columns(bundle, "crm.contacts")
    assert contacts["first_name"].verdicts == (
        ColumnVerdict(path=None, kind=Judged.PERSON, confidence=0.9, agreed=1, calls=1),
    )
    assert [v.kind for v in contacts["phone"].verdicts] == [Judged.LOCATION]
    assert [v.path for v in contacts["profile"].verdicts] == ["$.*.<email>"]
    # A column nothing else noticed is listed for its verdict.
    assert [v.kind for v in _columns(bundle, "crm.activities")["kind"].verdicts] == [Judged.PERSON]

    gaps = {f"{g.table}.{g.column}": g for g in bundle.gaps}
    assert gaps["crm.activities.kind"].severity is Severity.HIGH
    assert "judged it person (confidence 0.85, 1 of 1 calls)" in gaps["crm.activities.kind"].found
    assert gaps["crm.accounts.owner_id"].severity is Severity.REVIEW
    assert gaps["crm.accounts.owner_id"].recommendation.startswith("write an expression rule")
    assert gaps["crm.contacts.notes"].recommendation.startswith("free text with personal data the")
    assert "scrub" in gaps["crm.notes.body"].recommendation
    assert "crm.accounts.name" not in gaps
    anonymize = bundle.suggestions.anonymize
    assert anonymize["crm.accounts"][ColumnName("api_token")].model_dump(mode="json") == {
        "hash": {"length": 16}
    }
    assert "name" not in anonymize["crm.accounts"]
    assert "model 'llm''s answer for crm.plans couldn't be read" in bundle.skipped
    summary = (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert "## Judged by the model" in summary
    assert "| `crm.activities.kind` |  | person | 0.85 | 1 of 1 | no |" in summary
    assert "Best effort" not in summary


def test_a_judge_that_finds_nothing_says_so(tmp_path: Path) -> None:
    found, _ = run(tmp_path, FakeJudge())
    summary = (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert "It judged no column personal." in summary
    assert found.bundle.classifier is not None


def test_a_judge_that_fails_stops_judging(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_on="crm.accounts")
    found, _ = run(tmp_path, judge)
    assert any(
        s.startswith("judging with model 'llm' stopped at crm.accounts: the model went")
        for s in found.bundle.skipped
    )
    judged_tables = {table for table, _, _ in judge.calls}
    assert "crm.activities" not in judged_tables
    assert not _columns(found.bundle, "crm.activities")


def test_sparse_columns_are_topped_up_and_sent_to_the_judge(tmp_path: Path) -> None:
    contacts = name("contacts")
    judge = FakeJudge()
    found, asked = run(
        tmp_path,
        judge,
        methods={contacts: SampleMethod.SPREAD, name("accounts"): SampleMethod.NEWEST},
        present={
            (contacts, ColumnName("notes")): ["Ring Pat on 212-484-2290 tomorrow"],
            (contacts, ColumnName("phone")): None,
        },
    )
    assert "present crm.contacts.notes 50 1000" in asked
    assert (
        "topping up crm.contacts.phone skipped: sampling crm.contacts.phone ran past the limit"
        in (found.bundle.skipped)
    )
    notes = _columns(found.bundle, "crm.contacts")["notes"]
    assert (notes.topped_up, notes.signals) == (1, {"phone": 1})
    sent = next(more for table, _, more in judge.calls if table == "crm.contacts")
    assert sent == {"notes": ["Ring Pat on 212-484-2290 tomorrow"]}
    tables = {t.table: t for t in found.bundle.tables}
    assert tables["crm.contacts"].sampling is SampleMethod.SPREAD
    # A table sampled whole is never topped up.
    assert not any(a.startswith("present crm.activities") for a in asked)


def test_without_a_judge_the_summary_says_it_is_best_effort(tmp_path: Path) -> None:
    run(tmp_path, None, methods={name("accounts"): SampleMethod.NEWEST})
    summary = (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert "**Best effort.** No generative model judged these tables" in summary
    assert "come from patterns and column names," in summary
    assert "## Sampled from one end" in summary
    assert "- `crm.accounts`: newest" in summary


@pytest.mark.parametrize(
    ("verdicts", "advice"),
    [
        (
            (ColumnVerdict(path="$.a", kind=Judged.FREE_TEXT, confidence=0.9, agreed=1, calls=1),),
            "give the JSON paths",
        ),
        (
            (ColumnVerdict(path="$.a", kind=Judged.EMAIL, confidence=0.9, agreed=1, calls=1),),
            "add a paths (`$.a`) rule",
        ),
        (
            (
                ColumnVerdict(
                    path="$.<email>", kind=Judged.EMAIL, confidence=0.9, agreed=1, calls=1
                ),
            ),
            "give the JSON paths",
        ),
    ],
)
def test_judged_json_paths_get_a_paths_rule(
    verdicts: tuple[ColumnVerdict, ...], advice: str
) -> None:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    column = ColumnProfile(
        column=ColumnName("profile"),
        kind=table.columns[5].kind,
        sampled=4,
        covered=False,
        verdicts=verdicts,
    )
    assert advise(table, column, json_text=True).recommendation.startswith(advice)


def _verdict(kind: Judged, confidence: float, agreed: int = 1, calls: int = 1) -> ColumnVerdict:
    return ColumnVerdict(path=None, kind=kind, confidence=confidence, agreed=agreed, calls=calls)


def test_findings_name_kinds_and_count_the_rest() -> None:
    verdicts: dict[tuple[str, str | None], ColumnVerdict] = {
        ("profile", "$.phone"): ColumnVerdict(
            path="$.phone", kind=Judged.PHONE_NUMBER, confidence=0.88, agreed=1, calls=1
        ),
        ("email_address", None): _verdict(Judged.EMAIL, 0.95),
        ("county", None): _verdict(Judged.LOCATION, 0.9, agreed=2, calls=3),
        ("id", None): _verdict(Judged.NONE, 1.0),
    }
    order = ["id", "email_address", "county", "profile", "status"]
    assert findings(verdicts, order) == (
        "email_address looks like email (0.95); county looks like location (0.90, 2 of 3"
        " calls); profile $.phone looks like phone_number (0.88); 2 columns nothing personal"
    )
    assert findings({}, ["id"]) == "1 column nothing personal"
    assert findings({("id", None): _verdict(Judged.PERSON, 0.8)}, ["id"]) == (
        "id looks like person (0.80)"
    )


@pytest.mark.parametrize("concurrency", [1, 4])
def test_discover_says_what_it_found_in_each_table(tmp_path: Path, concurrency: int) -> None:
    stream = io.StringIO()
    with progress.reporting(progress.Reporter(stream)):
        run(tmp_path, FakeJudge(answers=ANSWERS), concurrency=concurrency)
    lines = [line for line in stream.getvalue().splitlines() if "judged crm.contacts" in line]
    assert len(lines) == 1
    assert "first_name looks like person (0.90)" in lines[0]
    assert "nothing personal" in lines[0]


def _judged_part(bundle: discover.Bundle) -> tuple[object, ...]:
    """What judging decides, without the run's timings."""
    info = bundle.classifier
    assert info is not None
    return (
        [t.model_dump(mode="json") for t in bundle.tables],
        [g.model_dump(mode="json") for g in bundle.gaps],
        bundle.suggestions.model_dump(mode="json"),
        sorted(bundle.skipped),
        (info.calls, info.judged, info.checked, info.dropped),
    )


def test_tables_are_judged_together_with_the_same_result(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "four").mkdir()
    serial, _ = run(tmp_path / "one", FakeJudge(answers=ANSWERS), characters=12)
    judge = FakeJudge(answers=ANSWERS, delay=0.2)
    together, _ = run(tmp_path / "four", judge, characters=12, concurrency=4)
    assert judge.peak == 4
    assert _judged_part(together.bundle) == _judged_part(serial.bundle)


def test_a_failure_while_judging_together_stops_new_calls(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_on="crm.accounts", delay=0.05)
    found, _ = run(tmp_path, judge, concurrency=2)
    stopped = [s for s in found.bundle.skipped if s.startswith("judging with model 'llm' stopped")]
    assert len(stopped) == 1
    assert not _columns(found.bundle, "crm.activities")


def test_a_model_entry_takes_one_call_at_a_time_unless_it_says_more() -> None:
    assert ModelEntry(name="llm", kind="openai").concurrency == 1
    with pytest.raises(ValidationError):
        ModelEntry(name="llm", kind="openai", concurrency=0)


def test_calls_failing_at_once_are_recorded_once(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_together=threading.Barrier(2))
    found, _ = run(tmp_path, judge, concurrency=2)
    stopped = [s for s in found.bundle.skipped if s.startswith("judging with model 'llm' stopped")]
    assert len(stopped) == 1
