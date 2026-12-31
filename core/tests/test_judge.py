# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Judging whole tables with a generative model, and sampling for it (decision 185)."""

import contextlib
import io
import json
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import pytest
from pydantic import ValidationError
from test_survey_profiling import SPEC, ProfilingEngine, contact_rows, crm, name, script

from datadouble import progress
from datadouble.catalog import ColumnKind
from datadouble.classify import (
    REASON_LENGTH,
    Brief,
    BriefColumn,
    Classifier,
    ClassifierFactory,
    ClassifyError,
    Judge,
    Judged,
    Judgement,
    Kind,
    ModelEntry,
    Row,
    Seen,
    Verdict,
    judged,
    unquoted,
)
from datadouble.engine import ColumnNotes, SampleMethod, SampleRow
from datadouble.judge_questions import question
from datadouble.names import ColumnName, SourceName, TableName
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.runtime import ContainerRuntime
from datadouble.spec import (
    FakerKind,
    FakerRule,
    HashOptions,
    HashRule,
    ImageFormat,
    PathsRule,
    load_spec,
)
from datadouble.survey import profiling
from datadouble.survey.profiling import (
    ColumnProfile,
    ColumnVerdict,
    Hint,
    Options,
    Severity,
    advise,
    findings,
    judged_path_rule,
    merged,
    slices,
)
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


def test_a_clearing_kind_counts_only_when_the_judge_says_who_writes_and_reads_it() -> None:
    said = verdict("name", "public_text", 0.9)
    published = {**said, "author": "organization", "audience": "everyone"}
    for item, kind in (
        (published, Judged.PUBLIC_TEXT),
        (said, Judged.UNCLEAR),
        ({**published, "author": "users"}, Judged.UNCLEAR),
        ({**published, "audience": "restricted"}, Judged.UNCLEAR),
        # Values count as generated only when it says software writes them.
        ({**said, "kind": "generated", "author": "software"}, Judged.GENERATED),
        ({**said, "kind": "generated", "author": "users"}, Judged.UNCLEAR),
    ):
        assert [v.kind for v in judged(BRIEF, [item]).verdicts] == [kind]


def test_what_was_read_of_a_column_is_counted() -> None:
    assert Seen.of([None, "", "  ", "ab", "ab", "abcd"]) == Seen(
        read=6, empty=3, distinct=2, typical_length=2
    )
    assert Seen.of([]) == Seen(read=0, empty=0, distinct=0, typical_length=0)


def test_a_question_says_how_much_was_read_and_how_the_code_uses_it() -> None:
    column = BriefColumn("body", "text", nullable=True, seen=Seen(6, 3, 2, 40))
    asked = json.loads(question(Brief("crm.pages", (column,), usage="Shown to all."), [], {}))
    assert asked["usage"] == "Shown to all."
    (sent,) = asked["columns"]
    assert (sent["rows_read"], sent["empty"]) == (6, 3)
    assert (sent["different_values"], sent["typical_length"]) == (2, 40)


def test_calls_that_disagree_settle_on_the_kind_it_would_cost_most_to_miss() -> None:
    def settled(*kinds: Judged) -> Judged:
        found = merged([Judgement([Verdict("a", None, kind, 0.9)]) for kind in kinds])
        return found["a", None].kind

    assert settled(Judged.PUBLIC_TEXT, Judged.PUBLIC_TEXT, Judged.PERSON) is Judged.PERSON
    assert settled(Judged.NONE, Judged.UNCLEAR, Judged.USER_TEXT) is Judged.UNCLEAR
    assert settled(Judged.NONE, Judged.USER_TEXT) is Judged.USER_TEXT
    assert settled(Judged.NONE, Judged.PUBLIC_TEXT, Judged.PUBLIC_TEXT) is Judged.PUBLIC_TEXT


@pytest.mark.parametrize("kind", [Judged.PUBLIC_TEXT, Judged.GENERATED])
def test_published_or_generated_on_thin_evidence_is_unclear(kind: Judged) -> None:
    def said(*calls: Judgement) -> Judged:
        return merged(calls)["a", None].kind

    sure = Judgement([Verdict("a", None, kind, 0.9)])
    assert said(sure, sure) is kind
    assert said(Judgement([Verdict("a", None, kind, 0.3)])) is Judged.UNCLEAR
    # A call that left the column out isn't sure of it.
    assert said(sure, Judgement([])) is Judged.UNCLEAR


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


def test_a_reason_is_one_sentence_kept_short() -> None:
    long = "Values look like addresses " * 30
    answer = judged(
        BRIEF,
        [
            {**verdict("name", "person", 0.9), "reason": "  Names of\n people  "},
            {**verdict("profile", "email", 1, "$.email"), "reason": long},
            {**verdict("profile", "none", 0.5), "reason": "   "},
        ],
    )
    first, second, third = answer.verdicts
    assert first.reason == "Names of people"
    assert second.reason is not None
    assert len(second.reason) <= REASON_LENGTH
    assert second.reason.endswith("...")
    assert third.reason is None


def test_a_reason_that_quotes_a_sampled_value_is_dropped() -> None:
    answer = Judgement(
        verdicts=[
            Verdict("name", None, Judged.PERSON, 0.9, "Names such as pat  LEE"),
            Verdict("note", None, Judged.FREE_TEXT, 0.8, "Notes that mention Robin Hood"),
            Verdict("code", None, Judged.NONE, 0.9, "Short codes like ab"),
            Verdict("city", None, Judged.LOCATION, 0.7),
        ],
        dropped=2,
    )
    rows: list[Row] = [{"name": "Pat Lee", "code": "ab", "note": None}]
    found = unquoted(answer, rows, {"note": ["Robin Hood"]})
    assert [v.reason for v in found.verdicts] == [None, None, "Short codes like ab", None]
    assert [v.kind for v in found.verdicts] == [v.kind for v in answer.verdicts]
    assert found.dropped == 2


def test_the_surest_reason_for_the_merged_kind_is_kept() -> None:
    found = merged(
        [
            Judgement(verdicts=[Verdict("name", None, Judged.PERSON, 0.6, "Short names")]),
            Judgement(verdicts=[Verdict("name", None, Judged.PERSON, 0.8, "Full names")]),
            Judgement(verdicts=[Verdict("name", None, Judged.NONE, 0.99, "Codes")]),
            Judgement(verdicts=[Verdict("note", None, Judged.NONE, 0.5)]),
        ]
    )
    assert found[("name", None)].reason == "Full names"
    assert found[("note", None)].reason is None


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
    fail_on: frozenset[str] = frozenset()
    failed: list[str] = field(default_factory=list[str])
    calls: list[tuple[str, list[Row], dict[str, list[str]]]] = field(
        default_factory=list[tuple[str, list[Row], dict[str, list[str]]]]
    )
    asked: list[str] | None = None
    delay: float = 0.0
    in_flight: int = 0
    peak: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    fail_together: threading.Barrier | None = None
    briefs: list[Brief] = field(default_factory=list[Brief])

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        assert self.asked is None or self.asked[-1] == "profiling ended"
        if brief.table in self.fail_on:
            with self.lock:
                self.failed.append(brief.table)
            message = "the model went away"
            raise ClassifyError(message)
        if self.fail_together is not None:
            # A call that starts after the others have failed finds no partners.
            with contextlib.suppress(threading.BrokenBarrierError):
                self.fail_together.wait(timeout=1)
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
        self.briefs.append(brief)
        if brief.table in self.unreadable:
            return judged(brief, None)
        # A table it has no answer for holds nothing personal, column by column.
        nothing = [verdict(column.name, "none", 0.5) for column in brief.columns]
        return judged(brief, self.answers.get(brief.table, nothing))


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
    entries: int = 40,
    notes: Mapping[TableName, dict[ColumnName, ColumnNotes]] | None = None,
    samples: Mapping[TableName, list[SampleRow]] | None = None,
) -> tuple[profiling.Profiled, list[str]]:
    scripted = script()
    scripted.methods.update(methods or {})
    scripted.present.update(present or {})
    scripted.notes.update(notes or {})
    scripted.samples.update(samples or {})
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
    options = Options(
        work=tmp_path / "state",
        models=models,
        judge_characters=characters,
        judge_call_entries=entries,
    )
    return profiling.profile(load_spec(path), registry, options), scripted.asked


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


def _columns(bundle: profiling.Bundle, table: str) -> dict[str, ColumnProfile]:
    return {str(c.column): c for t in bundle.tables if t.table == table for c in t.columns}


def test_profiling_judges_each_table_and_keeps_only_kinds(tmp_path: Path) -> None:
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


def test_a_judge_that_finds_nothing_judges_nothing_personal(tmp_path: Path) -> None:
    found, _ = run(tmp_path, FakeJudge())
    kinds = {v.kind for t in found.bundle.tables for c in t.columns for v in c.verdicts}
    assert kinds == {Judged.NONE}
    assert found.bundle.classifier is not None


def test_the_judge_never_reads_a_column_with_no_value_in_it(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS)
    blank: list[SampleRow] = [
        (*row[:7], ("", "  ", None)[i % 3], *row[8:]) for i, row in enumerate(contact_rows())
    ]
    width = len(next(t for t in crm().tables if t.name == name("plans")).columns)
    empty: list[SampleRow] = [("",) * width]
    samples = {name("contacts"): blank, name("plans"): empty}
    found, _ = run(tmp_path, judge, samples=samples)
    briefs = {brief.table: brief for brief in judge.briefs}
    asked = [column.name for column in briefs["crm.contacts"].columns]
    assert "first_name" in asked
    assert "notes" not in asked
    assert all("notes" not in row for table, rows, _ in judge.calls for row in rows if table)
    assert "crm.plans" not in briefs
    (shaped,) = [
        shaped.shape
        for table in found.bundle.tables
        if table.table == "crm.contacts"
        for shaped in table.shapes
        if shaped.column == "notes"
    ]
    assert (shaped.sampled, shaped.nulls + shaped.blank) == (4, 4)
    assert not any(gap.column == "notes" for gap in found.bundle.gaps)


def test_a_table_whose_call_fails_loses_only_that_table(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_on=frozenset({"crm.accounts"}))
    found, _ = run(tmp_path, judge)
    assert (
        "judging crm.accounts with model 'llm' failed, so it has no verdicts: the model went away"
        in found.bundle.skipped
    )
    assert not any("stopped" in s for s in found.bundle.skipped)
    assert [v.kind for v in _columns(found.bundle, "crm.activities")["kind"].verdicts] == [
        Judged.PERSON
    ]


def test_judging_stops_after_three_tables_in_a_row_fail(tmp_path: Path) -> None:
    every = frozenset({"crm.contacts", "crm.accounts", "crm.activities", "crm.notes", "crm.plans"})
    judge = FakeJudge(answers=ANSWERS, fail_on=every)
    found, _ = run(tmp_path, judge)
    assert len(judge.failed) == 3
    (stopped,) = [s for s in found.bundle.skipped if "stopped" in s]
    assert stopped.startswith("judging with model 'llm' stopped after 3 tables in a row failed")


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


def test_a_column_empty_only_in_the_sample_still_goes_to_the_judge(tmp_path: Path) -> None:
    contacts = name("contacts")
    blank: list[SampleRow] = [(*row[:7], None, *row[8:]) for row in contact_rows()]

    def asked(present: list[str] | None) -> tuple[bool, bool]:
        judge = FakeJudge(answers=ANSWERS)
        directory = tmp_path / str(present)
        directory.mkdir()
        found, _ = run(
            directory,
            judge,
            methods={contacts: SampleMethod.SPREAD},
            samples={contacts: blank},
            present={(contacts, ColumnName("notes")): present},
        )
        brief = next(b for b in judge.briefs if b.table == "crm.contacts")
        listed = _columns(found.bundle, "crm.contacts").get("notes")
        return "notes" in {c.name for c in brief.columns}, listed is not None and listed.empty

    # The search for its values failed, so nobody knows; then it found none.
    assert asked(None) == (True, False)
    assert asked([])[0] is False


def test_without_a_judge_nothing_is_judged(tmp_path: Path) -> None:
    found, _ = run(tmp_path, None, methods={name("accounts"): SampleMethod.NEWEST})
    assert found.bundle.classifier is None
    tables = {t.table: t for t in found.bundle.tables}
    assert tables["crm.accounts"].sampling is SampleMethod.NEWEST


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


@pytest.mark.parametrize(
    ("kind", "path", "faker"),
    [
        (Judged.PERSON, "$.contact.last_name", FakerKind.LAST_NAME),
        (Judged.PERSON, "$.firstName", FakerKind.FIRST_NAME),
        (Judged.PERSON, "$.partner", FakerKind.NAME),
        (Judged.PERSON, "$.contact.email", FakerKind.NAME),
        (Judged.PERSON, "$.who[*]", FakerKind.NAME),
        (Judged.ADDRESS, "$.contact.zip", FakerKind.POSTCODE),
        (Judged.ADDRESS, "$.home.city", FakerKind.CITY),
        (Judged.IP_ADDRESS, "$.client_ip_address", FakerKind.IPV4),
        (Judged.EMAIL, "$.mail", FakerKind.EMAIL),
    ],
)
def test_a_judged_path_takes_the_faker_its_key_names(
    kind: Judged, path: str, faker: FakerKind
) -> None:
    assert judged_path_rule(kind, path) == FakerRule(faker=faker)


def test_a_judged_path_that_doesn_t_parse_keeps_its_kind_s_rule() -> None:
    assert judged_path_rule(Judged.PERSON, "$.a[") == FakerRule(faker=FakerKind.NAME)
    assert judged_path_rule(Judged.IP_ADDRESS, "$.origin") == HashRule(hash=HashOptions())


def test_a_judged_column_takes_the_faker_its_name_names() -> None:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    column = ColumnProfile(
        column=ColumnName("first_name"),
        kind=table.columns[2].kind,
        sampled=4,
        covered=False,
        hints=(Hint.FIRST_NAME,),
        verdicts=(_verdict(Judged.PERSON, 0.9),),
    )
    assert advise(table, column, json_text=True).rule == FakerRule(faker=FakerKind.FIRST_NAME)


def _profile_column(verdicts: tuple[ColumnVerdict, ...], *, json: bool) -> ColumnProfile:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    return ColumnProfile(
        column=ColumnName("profile"),
        kind=table.columns[5].kind,
        sampled=4,
        covered=False,
        json_paths=(profiling.JsonPath(path="$.first_name", seen=4, classes={}),) if json else (),
        verdicts=verdicts,
    )


def test_a_json_column_takes_path_rules_whatever_the_whole_column_is_judged() -> None:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    whole = ColumnVerdict(path=None, kind=Judged.PERSON, confidence=0.9, agreed=3, calls=3)
    path = ColumnVerdict(path="$.first_name", kind=Judged.PERSON, confidence=1.0, agreed=3, calls=3)
    both = advise(table, _profile_column((whole, path), json=True), json_text=True)
    assert both.rule == PathsRule(paths={"$.first_name": FakerRule(faker=FakerKind.FIRST_NAME)})
    assert both.basis is None
    # A verdict on the whole document alone gives no rule: a person names the paths.
    alone = advise(table, _profile_column((whole,), json=True), json_text=True)
    assert alone.rule is None
    assert alone.recommendation.startswith("give the JSON paths")


@pytest.mark.parametrize(
    ("agreed", "calls", "ruled"), [(1, 3, False), (2, 3, True), (1, 1, True), (1, 2, False)]
)
def test_a_rule_rests_only_on_a_verdict_most_calls_gave(
    agreed: int, calls: int, ruled: bool
) -> None:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    verdict = ColumnVerdict(
        path="$.first_name", kind=Judged.PERSON, confidence=0.9, agreed=agreed, calls=calls
    )
    column = _profile_column((verdict,), json=True)
    assert (advise(table, column, json_text=True).rule is not None) is ruled
    # Fewer calls' verdict still makes the column a gap for a person to look at.
    (gap,) = profiling.gaps([_profiled(column)], crm(), json_text=True)
    assert f"{agreed} of {calls} calls" in gap.found


def test_a_text_column_with_a_stray_document_still_takes_a_rule_for_all_of_it() -> None:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    whole = ColumnVerdict(path=None, kind=Judged.PERSON, confidence=0.9, agreed=3, calls=3)
    stray = (profiling.JsonPath(path="$[*]", seen=1, classes={}),)
    text = ColumnProfile(
        column=ColumnName("notes"),
        kind=ColumnKind.TEXT,
        sampled=40,
        covered=False,
        json_paths=stray,
        verdicts=(whole,),
    )
    assert advise(table, text, json_text=True).rule == FakerRule(faker=FakerKind.NAME)
    # A JSON column is one of documents however few of its values the sample held.
    typed = text.model_copy(update={"kind": ColumnKind.JSON})
    assert advise(table, typed, json_text=True).rule is None


def test_a_rule_from_a_whole_column_verdict_gives_that_verdict_as_its_basis() -> None:
    table = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    column = ColumnProfile(
        column=ColumnName("first_name"),
        kind=table.columns[2].kind,
        sampled=4,
        covered=False,
        verdicts=(
            ColumnVerdict(
                path=None, kind=Judged.PERSON, confidence=0.9, agreed=2, calls=3, reason="Names"
            ),
        ),
    )
    advice = advise(table, column, json_text=True)
    assert advice.basis == (
        "the judge model called the whole column person (confidence 0.90, 2 of 3 calls): Names"
    )
    (gap,) = profiling.gaps([_profiled(column)], crm(), json_text=True)
    assert gap.basis == advice.basis
    bare = column.model_copy(update={"verdicts": (_verdict(Judged.PERSON, 0.8),)})
    assert advise(table, bare, json_text=True).basis == (
        "the judge model called the whole column person (confidence 0.80, 1 of 1 calls)"
    )


def _profiled(column: ColumnProfile) -> profiling.TableProfile:
    return profiling.TableProfile(
        table="crm.contacts",
        source=SourceName("app"),
        treatment=profiling.Treatment.COPIED,
        rows=None,
        bytes=None,
        written=None,
        sampled=4,
        time=None,
        columns=(column,),
        clutter=False,
        stale=False,
    )


def test_each_path_of_a_gap_says_only_what_was_found_there() -> None:
    contacts = next(t for t in crm().tables if str(t.name) == "crm.contacts")
    column = ColumnProfile(
        column=ColumnName("profile"),
        kind=contacts.columns[5].kind,
        sampled=4,
        covered=False,
        json_paths=(
            profiling.JsonPath(path="$.mail", seen=4, classes={profiling.ValueClass.EMAIL: 3}),
            profiling.JsonPath(path="$.last_name", seen=4, classes={}),
        ),
        labels=(
            profiling.ModelLabel(
                path="$.last_name",
                kind=Kind.PERSON,
                checked=4,
                hits=4,
                max_score=0.9,
                mean_score=0.9,
            ),
        ),
        verdicts=(
            ColumnVerdict(
                path="$.last_name",
                kind=Judged.PERSON,
                confidence=1.0,
                agreed=3,
                calls=3,
                reason="Last names",
            ),
        ),
    )
    profiled = profiling.TableProfile(
        table="crm.contacts",
        source=SourceName("app"),
        treatment=profiling.Treatment.COPIED,
        rows=None,
        bytes=None,
        written=None,
        sampled=4,
        time=None,
        columns=(column,),
        clutter=False,
        stale=False,
    )
    (gap,) = profiling.gaps([profiled], crm(), json_text=True)
    assert gap.paths == {
        "$.mail": "email in 3 of 4 sampled values",
        "$.last_name": "the model found person in 4 of 4 values (best score 0.90);"
        " the model judged it person (confidence 1.00, 3 of 3 calls): Last names",
    }


def _gaps(
    kind: Judged | None, column: str = "notes", holds: ColumnKind = ColumnKind.TEXT, **more: object
) -> list[profiling.Gap]:
    """The gaps of one text column of contacts, with that verdict from its one call."""
    verdicts = () if kind is None else (_verdict(kind, 0.95),)
    read = {"sampled": 4, "covered": False, "verdicts": verdicts, **more}
    profiled = ColumnProfile.model_validate({"column": column, "kind": holds, **read})
    return profiling.gaps([_profiled(profiled)], crm(), json_text=True)


@pytest.mark.parametrize("kind", [Judged.PUBLIC_TEXT, Judged.GENERATED, Judged.NONE])
def test_a_column_the_judge_clears_is_no_gap(kind: Judged) -> None:
    assert _gaps(kind) == []
    assert _gaps(kind, hints=(profiling.Hint.NAME,)) == []
    # Patterns that disagree make a person look, and suggest no rule.
    (gap,) = _gaps(kind, signals={profiling.Signal.PHONE: 1})
    assert gap.advised is None
    assert f"the judge model read it as {kind}, so the patterns" in gap.recommendation


@pytest.mark.parametrize(
    ("kind", "asked"),
    [(Judged.UNCLEAR, "couldn't tell"), (Judged.USER_TEXT, "wrote it for anyone to read")],
)
def test_a_column_the_judge_leaves_open_is_asked_about(kind: Judged, asked: str) -> None:
    (gap,) = _gaps(kind, hints=(profiling.Hint.NAME,))
    assert gap.advised is None
    assert asked in gap.recommendation
    assert gap.severity is profiling.Severity.REVIEW
    # Values the patterns match are evidence enough for a rule.
    (matched,) = _gaps(kind, signals={profiling.Signal.EMAIL: 4})
    assert matched.advised == "notes"


def test_a_column_of_empty_values_gets_no_rule() -> None:
    assert _gaps(None, empty=True) == []
    # Every value null, or every one blank.
    for sampled in (0, 4):
        (gap,) = _gaps(
            None, column="email", empty=True, sampled=sampled, hints=(profiling.Hint.EMAIL,)
        )
        assert gap.advised is None
        assert "every value read was empty" in gap.recommendation


def _document(
    whole: Judged,
    *paths: ColumnVerdict,
    signals: Mapping[profiling.Signal, int] = MappingProxyType({}),
    json_paths: tuple[profiling.JsonPath, ...] = (),
) -> profiling.Gap:
    """The gap of a column of documents, whose judge said ``whole`` of it."""
    verdicts = (_verdict(whole, 0.95), *paths)
    (gap,) = _gaps(
        whole,
        holds=ColumnKind.JSON,
        verdicts=verdicts,
        signals=dict(signals),
        json_paths=json_paths,
    )
    return gap


@pytest.mark.parametrize("whole", [Judged.UNCLEAR, Judged.USER_TEXT, Judged.NONE])
def test_what_is_said_of_a_whole_document_leaves_its_paths_their_rules(whole: Judged) -> None:
    named = ColumnVerdict(path="$.name", kind=Judged.PERSON, confidence=0.95, agreed=1, calls=1)
    assert _document(whole, named).advised == "notes"
    matched = _document(
        whole,
        signals={profiling.Signal.EMAIL: 4},
        json_paths=(
            profiling.JsonPath(path="$.email", seen=4, classes={profiling.ValueClass.EMAIL: 4}),
        ),
    )
    assert matched.advised == "notes"


def test_a_minority_or_a_path_left_open_is_still_asked_about() -> None:
    split = (_verdict(Judged.USER_TEXT, 0.9, agreed=1, calls=2),)
    (gap,) = _gaps(Judged.NONE, verdicts=split, hints=(profiling.Hint.NAME,))
    assert (gap.advised, "wrote it for anyone" in gap.recommendation) == (None, True)
    path = ColumnVerdict(path="$.x", kind=Judged.UNCLEAR, confidence=0.9, agreed=1, calls=1)
    asked = _document(Judged.NONE, path)
    assert (asked.advised, "couldn't tell" in asked.recommendation) == (None, True)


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
        " calls); profile $.phone looks like phone_number (0.88); 1 column nothing personal;"
        " 1 column the model left out"
    )
    assert findings({}, []) == "0 columns nothing personal"
    assert findings({}, ["id"]) == "1 column the model left out"
    assert findings({}, ["id", "x"]) == "2 columns the model left out"
    assert findings({("id", None): _verdict(Judged.PERSON, 0.8)}, ["id"]) == (
        "id looks like person (0.80)"
    )


@pytest.mark.parametrize("concurrency", [1, 4])
def test_profiling_says_what_it_found_in_each_table(tmp_path: Path, concurrency: int) -> None:
    stream = io.StringIO()
    with progress.reporting(progress.Reporter(stream)):
        run(tmp_path, FakeJudge(answers=ANSWERS), concurrency=concurrency)
    lines = [line for line in stream.getvalue().splitlines() if "judged crm.contacts" in line]
    assert len(lines) == 1
    assert "first_name looks like person (0.90)" in lines[0]
    assert "the model left out" in lines[0]


def _judged_part(bundle: profiling.Bundle) -> tuple[object, ...]:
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


def test_a_failure_while_judging_together_loses_only_that_table(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_on=frozenset({"crm.accounts"}), delay=0.05)
    found, _ = run(tmp_path, judge, concurrency=2)
    assert [s for s in found.bundle.skipped if "failed" in s] == [
        "judging crm.accounts with model 'llm' failed, so it has no verdicts: the model went away"
    ]
    assert _columns(found.bundle, "crm.activities")


def test_a_model_entry_takes_one_call_at_a_time_unless_it_says_more() -> None:
    assert ModelEntry(name="llm", kind="openai").concurrency == 1
    with pytest.raises(ValidationError):
        ModelEntry(name="llm", kind="openai", concurrency=0)


def test_tables_failing_at_once_stop_judging_once(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS, fail_together=threading.Barrier(3))
    found, _ = run(tmp_path, judge, concurrency=3)
    stopped = [s for s in found.bundle.skipped if s.startswith("judging with model 'llm' stopped")]
    assert len(stopped) == 1
    failed = [s for s in found.bundle.skipped if "failed, so it has no verdicts" in s]
    assert len(failed) == 2


def _brief(*columns: tuple[str, int]) -> Brief:
    return Brief(
        table="t",
        columns=tuple(
            BriefColumn(
                name=n, type="json", nullable=True, paths=tuple(f"$.p{i}" for i in range(k))
            )
            for n, k in columns
        ),
    )


def test_a_narrow_table_is_one_part() -> None:
    brief = _brief(("a", 0), ("b", 3))
    assert profiling.parts(brief, 40) == [brief]


def test_a_wide_table_is_split_by_columns_and_paths() -> None:
    found = profiling.parts(_brief(("a", 0), ("b", 0), ("c", 0)), 2)
    assert [[c.name for c in p.columns] for p in found] == [["a", "b"], ["c"]]


def test_a_column_with_many_paths_goes_on_into_the_next_part() -> None:
    found = profiling.parts(_brief(("a", 0), ("doc", 6)), 4)
    assert [[(c.name, len(c.paths)) for c in p.columns] for p in found] == [
        [("a", 0), ("doc", 2)],
        [("doc", 3)],
        [("doc", 1)],
    ]
    assert [p for part in found for c in part.columns for p in c.paths] == [
        f"$.p{i}" for i in range(6)
    ]
    assert all(sum(1 + len(c.paths) for c in p.columns) <= 4 for p in found)


def test_a_wide_table_is_judged_in_parts_with_its_own_values(tmp_path: Path) -> None:
    stream = io.StringIO()
    judge = FakeJudge(answers=ANSWERS)
    with progress.reporting(progress.Reporter(stream)):
        found, _ = run(tmp_path, judge, entries=2)
    contacts = [b for b in judge.briefs if b.table == "crm.contacts"]
    assert len(contacts) > 1
    assert all(sum(1 + len(c.paths) for c in b.columns) <= 2 for b in contacts)
    for (table, rows, _), brief in zip(judge.calls, judge.briefs, strict=True):
        if table == "crm.contacts":
            assert {k for row in rows for k in row} <= {c.name for c in brief.columns}
    assert "survey: judging crm.contacts in" in stream.getvalue()
    first = _columns(found.bundle, "crm.contacts")["first_name"].verdicts[0]
    assert (first.kind, first.agreed, first.calls) == (Judged.PERSON, 1, 1)


def test_the_brief_carries_the_engines_column_notes(tmp_path: Path) -> None:
    judge = FakeJudge(answers=ANSWERS)
    noted = ColumnNotes(label="Home Phone", description="Where to call.", values=("a", "b"))
    run(tmp_path, judge, notes={name("contacts"): {ColumnName("notes"): noted}})
    (brief,) = [b for b in judge.briefs if b.table == "crm.contacts"]
    columns = {c.name: c for c in brief.columns}
    assert (columns["notes"].label, columns["notes"].description) == (
        "Home Phone",
        "Where to call.",
    )
    assert columns["notes"].values == ("a", "b")
    assert (columns["email"].label, columns["email"].description, columns["email"].values) == (
        None,
        None,
        (),
    )


def test_a_column_with_paths_starts_a_part_when_its_first_path_wont_fit() -> None:
    found = profiling.parts(_brief(("a", 0), ("doc", 2)), 2)
    assert [[(c.name, len(c.paths)) for c in p.columns] for p in found] == [
        [("a", 0)],
        [("doc", 1)],
        [("doc", 1)],
    ]


@pytest.mark.parametrize(("said", "kept"), [(True, True), (False, False), ("yes", None), (1, None)])
def test_whether_a_table_is_a_log_is_kept_only_as_a_boolean(
    said: object, kept: bool | None
) -> None:
    answer = judged(BRIEF, [verdict("name", "person", 0.9)], said)
    assert answer.log is kept
    assert unquoted(answer, [], {}).log is kept
