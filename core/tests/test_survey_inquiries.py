# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Inquiries: each kind answers in a fixed shape, and no sampled value reaches an answer."""

import contextlib
import datetime as dt
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import JsonValue

from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import Catalog, Column, ColumnKind, ForeignKey, LimitUnit, Table
from datadouble.classify import (
    Brief,
    ClassifyError,
    Judge,
    Judged,
    Judgement,
    Row,
    Verdict,
)
from datadouble.engine import (
    EngineError,
    Inquiring,
    ProfileTimeoutError,
    Sample,
    SampleMethod,
    SampleRow,
    Selection,
    TableStats,
    Typed,
)
from datadouble.locales import Detector
from datadouble.names import ColumnName, EngineName, SpecName, TableName
from datadouble.planner import Capabilities, TypeLimit
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    FormatPreservingOptions,
    FormatPreservingRule,
    HashOptions,
    HashRule,
    ImageFormat,
    NullOptions,
    NullRule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
)
from datadouble.survey.inquiries import (
    ANSWER,
    Answer,
    InquiryError,
    Inside,
    VerdictAnswer,
    ask,
    count,
    distinct,
    events,
    example,
    find_table,
    references,
    shape,
    try_rule,
    verdict,
)
from datadouble.survey.keys import ColumnKey, PathKey, TableKey
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    InquiryAsked,
    InquiryKind,
    RuleError,
    RuleTrialFact,
    SessionMode,
    SessionOpened,
    TriedRule,
)

REFINE = Actor(id="session/refine", kind=ActorKind.SESSION)
ANA = Actor(id="ana@example.com", kind=ActorKind.HUMAN)
KEY = b"k" * 32
AS_OF = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)

CONTACTS = TableName.of("crm", "contacts")
ACCOUNTS = TableName.of("crm", "accounts")
LEADS = TableName.of("crm", "leads")
ORDERS = TableName.of("crm", "orders")

CONTACTS_KEY = TableKey(("crm", "contacts"))
LEADS_KEY = TableKey(("crm", "leads"))


def column(name: str, kind: ColumnKind, kind_type: str, *, nullable: bool = True) -> Column:
    return Column(name=ColumnName(name), type=kind_type, kind=kind, nullable=nullable)


def key(table: TableKey, name: str) -> ColumnKey:
    return ColumnKey(table, ColumnName(name))


NAME = key(CONTACTS_KEY, "name")
EMAIL = key(CONTACTS_KEY, "email")
PROFILE = key(CONTACTS_KEY, "profile")
NOTES = key(CONTACTS_KEY, "notes")
NICKNAME = key(CONTACTS_KEY, "nickname")
CITY = key(CONTACTS_KEY, "city")
AGE = key(CONTACTS_KEY, "age")
BORN = key(CONTACTS_KEY, "born")
SHORT = key(CONTACTS_KEY, "short")
ACCOUNT = key(CONTACTS_KEY, "account_id")
PAYLOAD = key(LEADS_KEY, "payload")
PHONES = PathKey(PROFILE, "$.contact.phones[*]")
CONTACT_EMAIL = PathKey(PROFILE, "$.contact.email")
LEAD_PHONE = PathKey(PAYLOAD, "$.phone")

# Distinctive values: none of them may appear in any answer, or in the events an answer makes.
# They are made-up names no fake draws from its lists, since a stand-in or fake that happened
# to share one would look like a leak.

PEOPLE = [
    ("Zebediah", "Quarrington"),
    ("Philomesta", "Vantongeren"),
    ("Octaviel", "Brannigan"),
    ("Marisolde", "Fitzwilliam"),
    ("Thadderick", "Okonkwesi"),
    ("Ingebrette", "Lindqvarra"),
    ("Leopardo", "Castellanzo"),
    ("Wilhelmetta", "Abernathby"),
    ("Corneliath", "Pemberton"),
    ("Anastarnia", "Volkonsky"),
    ("Bartholdric", "Featherstone"),
    ("Genevrielle", "Montgomeran"),
]


def _phone(n: int) -> str:
    return f"(415) 867-53{n:02d}"


def contact(n: int) -> dict[str, str | None]:
    first, last = PEOPLE[n]
    email = f"{first.lower()}.{last.lower()}@quarrington-mail.net"
    profile = {
        "contact": {"email": email, "phones": [_phone(n), f"+1 312 94{n:02d} 7781"]},
        "motto": f"{first} wonders about the {last} orchard",
    }
    return {
        "id": str(n + 1),
        "name": f"{first} {last}",
        "email": email,
        "profile": json.dumps(profile),
        "notes": f"{first} rang {_phone(n)} about invoice ZX-{n}{n}81 for {last} Farms",
        "nickname": f"{first[:4]}{last[:3]}",
        "city": f"{last}ville",
        "age": str(30 + n),
        "born": f"19{60 + n}-0{1 + n % 9}-1{n % 9}",
        "short": f"{first[:3]}{n}",
        "account_id": str(1 + n % 3),
    }


def lead(n: int) -> dict[str, str | None]:
    phones: object = _phone(n) if n % 2 else [_phone(n), f"+44 20 7946 {n:04d}"]
    return {"id": str(n + 1), "payload": json.dumps({"phone": phones, "tier": n % 2})}


ROWS: dict[TableName, list[dict[str, str | None]]] = {
    CONTACTS: [contact(n) for n in range(len(PEOPLE))],
    ACCOUNTS: [{"id": str(n), "name": f"Account {n}"} for n in (1, 2)],
    LEADS: [lead(n) for n in range(len(PEOPLE))],
    ORDERS: [{"id": "1", "contact_id": "1"}],
}


def _strings(value: JsonValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
        with contextlib.suppress(ValueError):
            parsed: JsonValue = json.loads(value)
            yield from _strings(parsed)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


SECRETS = sorted(
    {
        text
        for rows in (ROWS[CONTACTS], ROWS[LEADS])
        for row in rows
        for name, value in row.items()
        if name not in {"id", "account_id", "age"}
        for text in _strings(value)
        if len(text) >= 5
    }
    | {first for first, _ in PEOPLE}
    | {last for _, last in PEOPLE}
)


TEXT = ColumnKind.TEXT
CATALOG = Catalog(
    engine=EngineName("fake"),
    tables=(
        Table(
            name=CONTACTS,
            columns=(
                column("id", ColumnKind.INTEGER, "int", nullable=False),
                column("name", TEXT, "varchar(80)", nullable=False),
                column("email", TEXT, "varchar(80)"),
                column("profile", ColumnKind.JSON, "json"),
                column("notes", TEXT, "text"),
                column("nickname", TEXT, "varchar(40)"),
                column("city", TEXT, "varchar(40)"),
                column("age", ColumnKind.INTEGER, "int"),
                column("born", ColumnKind.DATE, "date"),
                column("short", TEXT, "varchar(6)"),
                column("account_id", ColumnKind.INTEGER, "int"),
                column("photo", ColumnKind.BINARY, "blob"),
            ),
            primary_key=(ColumnName("id"),),
        ),
        Table(
            name=ACCOUNTS,
            columns=(
                column("id", ColumnKind.INTEGER, "int", nullable=False),
                column("name", TEXT, "varchar(40)"),
            ),
            primary_key=(ColumnName("id"),),
        ),
        Table(
            name=LEADS,
            columns=(
                column("id", ColumnKind.INTEGER, "int", nullable=False),
                column("payload", TEXT, "text"),
            ),
            primary_key=(ColumnName("id"),),
        ),
        Table(
            name=ORDERS,
            columns=(
                column("id", ColumnKind.INTEGER, "int", nullable=False),
                column("contact_id", ColumnKind.INTEGER, "int"),
            ),
            primary_key=(ColumnName("id"),),
            foreign_keys=(
                ForeignKey(
                    name="orders_contact",
                    columns=(ColumnName("contact_id"),),
                    target=CONTACTS,
                    target_columns=(ColumnName("id"),),
                ),
            ),
        ),
    ),
)

CAPABILITIES = Capabilities(
    formats=(ImageFormat.LOGICAL,),
    expressions=True,
    nested=True,
    limits=(TypeLimit(pattern=r"varchar\((\d+)\)", unit=LimitUnit.CHARACTERS),),
)


# A source that answers inquiries from rows in memory. Conditions and expressions are
# Python functions by name; any other text fails as an engine would, quoting a value.

type Where = Callable[[Mapping[str, str | None]], bool]
type Expression = Callable[[Mapping[str, str | None]], str | None]


def _refused(text: str) -> EngineError:
    return EngineError(f"syntax error near {text!r}: 'Zebediah Quarrington'")


@dataclass
class Source:
    rows: Mapping[TableName, Sequence[Mapping[str, str | None]]] = field(
        default_factory=lambda: ROWS
    )
    conditions: dict[str, Where] = field(default_factory=dict[str, Where])
    expressions: dict[str, Expression] = field(default_factory=dict[str, Expression])
    charset: dict[TableName, dict[ColumnName, str]] = field(
        default_factory=dict[TableName, dict[ColumnName, str]]
    )
    slow: bool = False
    asked: list[str] = field(default_factory=list[str])

    def _where(self, where: str | None) -> Where:
        if where is None:
            return lambda _: True
        found = self.conditions.get(where)
        if found is None:
            raise _refused(where)
        return found

    def stats(self) -> tuple[TableStats, ...]:
        self.asked.append("stats")
        return tuple(TableStats(table=t, rows=len(r), bytes=None) for t, r in self.rows.items())

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        self.asked.append(f"sample {table} {','.join(columns)} {rows} {estimate}")
        if self.slow:
            message = "sampling ran past the limit"
            raise ProfileTimeoutError(message)
        found = [tuple(row.get(c) for c in columns) for row in self.rows[table][:rows]]
        return Sample(found, SampleMethod.WHOLE)

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        raise NotImplementedError

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        raise NotImplementedError

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        raise NotImplementedError

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        raise NotImplementedError

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        if parent == LEADS:
            return None
        assert not isinstance(column, Typed)  # an inquiry checks a column's every value
        values = {r[column] for r in self.rows[child][:rows] if r[column] is not None}
        keys = {r[key] for r in self.rows[parent]}
        return len(values), len(values & keys)

    def since(self, column: ColumnName, days: int) -> str:
        raise NotImplementedError

    def equals(self, typed: Typed) -> str:
        raise NotImplementedError

    def count(self, table: TableName, where: str | None, as_of: dt.datetime) -> int:
        assert as_of == AS_OF
        test = self._where(where)
        return sum(1 for row in self.rows[table] if test(row))

    def matching(
        self, table: TableName, column: ColumnName, rows: int, selection: Selection
    ) -> Sequence[SampleRow]:
        assert selection.as_of == AS_OF
        test = self._where(selection.where)
        compute: Expression | None = None
        if selection.expression is not None:
            compute = self.expressions.get(selection.expression)
            if compute is None:
                raise _refused(selection.expression)
        found: list[SampleRow] = [
            (row[column],) if compute is None else (row[column], compute(row))
            for row in self.rows[table]
            if test(row)
        ]
        return found[:rows]

    def charsets(self, table: TableName) -> Mapping[ColumnName, str]:
        return self.charset.get(table, {})


@dataclass
class FakeJudge:
    """Calls every column a person, and each JSON path ending in ``email`` an email."""

    unreadable: bool = False
    fail: bool = False
    written: str | None = "Jordan Example, jordan@example.com"
    briefs: list[Brief] = field(default_factory=list[Brief])
    rows: list[Sequence[Row]] = field(default_factory=list[Sequence[Row]])

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        self.briefs.append(brief)
        self.rows.append(rows)
        if self.fail:
            message = "the model server at https://llm.example.internal/v1 failed: OSError"
            raise ClassifyError(message)
        if self.unreadable:
            return Judgement(verdicts=[], dropped=1, unreadable=True)
        found: list[Verdict] = []
        for item in brief.columns:
            found.append(Verdict(item.name, None, Judged.PERSON, 0.9))
            found.extend(
                Verdict(item.name, path, Judged.EMAIL, 0.8)
                for path in item.paths
                if path.endswith("email")
            )
        return Judgement(verdicts=found)

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        self.briefs.append(brief)
        self.rows.append(rows)
        if self.fail:
            message = "the model server at https://llm.example.internal/v1 failed: OSError"
            raise ClassifyError(message)
        return self.written


@dataclass
class PlainJudge:
    """A judge that can't write examples."""

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        return Judgement(verdicts=[])


def inside(source: Source | None = None, judge: Judge | None = None, **settings: object) -> Inside:
    found = source if source is not None else Source()
    assert isinstance(found, Inquiring)
    made = Inside(
        profile=found,
        catalog=CATALOG,
        capabilities=CAPABILITIES,
        judge=FakeJudge() if judge is None else judge,
        model="example/instruct-70b",
        key=KEY,
        as_of=AS_OF,
    )
    for name, value in settings.items():
        setattr(made, name, value)
    return made


PASS_ONLY = {InquiryKind.SURVEY, InquiryKind.CONNECTIONS}
"""Only a judge pass asks these, and it answers with the facts it writes."""


def answers_of_every_kind(source: Source) -> list[Answer]:
    found = inside(source)
    return [
        count(found, CONTACTS_KEY),
        count(found, CONTACTS_KEY, "age >= 35"),
        shape(found, NAME),
        shape(found, PROFILE),
        shape(found, CONTACT_EMAIL),
        shape(found, PAYLOAD),
        distinct(found, EMAIL),
        distinct(found, PHONES),
        verdict(found, PROFILE),
        verdict(found, CONTACT_EMAIL),
        example(found, NAME, Judged.PERSON),
        try_rule(found, EMAIL, FakerRule(faker=FakerKind.EMAIL)),
        try_rule(found, NOTES, ScrubRule(scrub=(ScrubKind.EMAIL,))),
        try_rule(found, NAME, FormatPreservingRule(format_preserving=FormatPreservingOptions())),
        try_rule(found, PHONES, HashRule(hash=HashOptions())),
        try_rule(found, LEAD_PHONE, FakerRule(faker=FakerKind.PHONE_NUMBER)),
        try_rule(found, NICKNAME, ExpressionRule(expression="upper")),
        try_rule(found, CITY, NullRule(null=NullOptions()), where="age >= 35"),
        references(found, ACCOUNT),
    ]


def every_kind_source() -> Source:
    return Source(
        conditions={"age >= 35": lambda row: int(row["age"] or 0) >= 35},
        expressions={"upper": lambda row: (row["nickname"] or "").upper()},
        charset={CONTACTS: {ColumnName("nickname"): "latin1"}},
    )


# No sampled value in any answer


def test_no_answer_or_event_holds_a_sampled_value(tmp_path: Path) -> None:
    found = answers_of_every_kind(every_kind_source())
    # A judge pass's survey inquiry answers with the facts it writes, not an answer of its own.
    assert {a.inquiry for a in found} == set(InquiryKind) - PASS_ONLY
    path = tmp_path / EVENTS
    with Survey.create(path, SpecName("crm"), 2) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        for answer in found:
            for event in events(answer, REFINE, reasoning="asked"):
                survey.append(event)
    written = "\n".join(ANSWER.dump_json(a).decode() for a in found) + path.read_text()
    leaked = [secret for secret in SECRETS if secret in written]
    assert leaked == []
    # The fixture's secrets are distinctive and many: the check has teeth.
    assert len(SECRETS) > 100
    assert "Quarrington" in json.dumps(ROWS[CONTACTS])


def test_a_survey_inquiry_is_not_asked_here() -> None:
    asked = InquiryAsked(
        actor=REFINE, subject=CONTACTS_KEY, inquiry=InquiryKind.SURVEY, reasoning="judged"
    )
    with pytest.raises(InquiryError, match="only a session asks survey inquiries"):
        ask(inside(), asked)


def test_answers_have_a_schema_and_read_back() -> None:
    schema = ANSWER.json_schema(mode="serialization")
    assert set(schema["discriminator"]["mapping"]) == set(InquiryKind) - PASS_ONLY
    answer = count(inside(), CONTACTS_KEY)
    assert json.loads(ANSWER.dump_json(answer)) == {
        "inquiry": "count",
        "subject": "crm.contacts",
        "fact": {"fact": "count", "rows": 12, "condition": None, "estimated": False},
    }


def test_engine_errors_are_reported_without_the_engines_words() -> None:
    with pytest.raises(InquiryError, match=r"^the source refused counting crm.contacts;") as caught:
        count(inside(), CONTACTS_KEY, "name = 'x'")
    assert "Zebediah" not in str(caught.value)
    assert caught.value.__cause__ is None
    with pytest.raises(InquiryError, match=r"sampling crm\.contacts\.name ran past the time limit"):
        shape(inside(Source(slow=True)), NAME)


# Finding the subject


def _missing_table(found: Inside) -> object:
    return count(found, TableKey(("crm", "missing")))


def _missing_column(found: Inside) -> object:
    return shape(found, key(CONTACTS_KEY, "missing"))


def _missing_parent(found: Inside) -> object:
    return references(found, ACCOUNT, (key(CONTACTS_KEY, "x"),))


@pytest.mark.parametrize(
    ("ask", "error"),
    [
        (_missing_table, "crm.missing is not a table"),
        (_missing_column, "crm.contacts.missing is not a column"),
        (_missing_parent, "is not a column"),
    ],
)
def test_subjects_must_be_in_the_catalog(ask: Callable[[Inside], object], error: str) -> None:
    with pytest.raises(InquiryError, match=error):
        ask(inside())


def test_row_estimates_are_read_once() -> None:
    source = Source()
    found = inside(source)
    shape(found, NAME)
    distinct(found, NAME)
    assert source.asked.count("stats") == 1
    assert "sample crm.contacts name 200 12" in source.asked


# count, shape and distinct


def test_count_counts_rows_and_keeps_the_condition() -> None:
    source = every_kind_source()
    assert count(inside(source), CONTACTS_KEY).fact.rows == len(PEOPLE)
    found = count(inside(source), CONTACTS_KEY, "age >= 35")
    assert (found.fact.rows, found.fact.condition) == (7, "age >= 35")


def test_shape_classes_a_columns_values() -> None:
    found = shape(inside(), EMAIL)
    assert found.fact.sampled == len(PEOPLE)
    assert found.fact.nulls == 0
    assert found.fact.classes == {"email": 12}
    assert found.fact.signals == {"email": 12}
    assert found.paths == ()
    notes = shape(inside(), NOTES).fact
    assert notes.prose == len(PEOPLE)
    assert (notes.shortest, notes.longest) == (None, None)


def test_shape_shows_each_json_path_and_its_nesting() -> None:
    found = shape(inside(), PROFILE)
    assert [str(p.subject.path) for p in found.paths if isinstance(p.subject, PathKey)] == [
        "$.contact.email",
        "$.contact.phones[*]",
        "$.motto",
    ]
    phones = found.paths[1].fact
    assert (phones.sampled, phones.classes) == (24, {"phone": 12, "short-text": 12})
    one = shape(inside(), CONTACT_EMAIL)
    assert one.fact.classes == {"email": 12}
    assert one.paths == ()
    nested = shape(inside(), PathKey(PROFILE, "$.contact"))
    assert nested.fact.sampled == 0
    assert [p.subject for p in nested.paths] == [CONTACT_EMAIL, PHONES]
    assert shape(inside(), PathKey(PROFILE, "$.cont")).paths == ()


def test_a_path_with_arrays_in_some_rows_and_strings_in_others_shows_both() -> None:
    found = shape(inside(), PAYLOAD)
    paths = {str(p.subject): p.fact for p in found.paths}
    assert paths["crm.leads.payload:$.phone"].sampled == 6
    assert paths["crm.leads.payload:$.phone[*]"].sampled == 12
    assert paths["crm.leads.payload:$.tier"].classes == {"number": 12}


def test_shape_reads_paths_only_in_text_and_json_columns() -> None:
    source = Source(rows={**ROWS, CONTACTS: [{**r, "age": "[1]"} for r in ROWS[CONTACTS]]})
    assert shape(inside(source), AGE).paths == ()


def test_paths_whose_names_have_no_key_are_left_out() -> None:
    weird = [{"id": "1", "payload": json.dumps({'a"b': 1})} for _ in range(12)]
    source = Source(rows={**ROWS, LEADS: weird})
    assert shape(inside(source), PAYLOAD).paths == ()
    judge = FakeJudge()
    verdict(inside(source, judge), PAYLOAD)
    assert judge.briefs[0].columns[0].paths == ()


def test_distinct_counts_values_never_says_which() -> None:
    rows = [
        {**row, "city": "Springfield" if n < 8 else row["city"]}
        for n, row in enumerate(ROWS[CONTACTS])
    ]
    found = distinct(inside(Source(rows={**ROWS, CONTACTS: rows})), CITY).fact
    assert (found.sampled, found.distinct, found.frequencies) == (12, 5, (8, 1, 1, 1, 1))
    capped = distinct(inside(frequencies=2), EMAIL).fact
    assert capped.frequencies == (1, 1)
    phones = distinct(inside(), PHONES).fact
    assert (phones.sampled, phones.distinct) == (24, 24)


# verdict and example


TAGS = [{"id": str(n), "payload": json.dumps({"tags": ["a", "b"]})} for n in range(6)] + [
    {"id": str(n), "payload": json.dumps({"tags": {f"p{n}@example.com": "v"}})}
    for n in range(6, 12)
]
"""Documents where ``$.tags`` holds an array in some rows and data-like keys in others, two
paths to profiling (``$.tags[*]`` and ``$.tags.*``) that share one normal form."""


@dataclass
class EveryPathJudge:
    """Calls each JSON path a person, more surely the more stars its name has."""

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        return Judgement(
            verdicts=[
                Verdict(item.name, path, Judged.PERSON, 0.5 + 0.1 * path.count("*"))
                for item in brief.columns
                for path in [*item.paths, "$.never_asked"]
            ]
        )


def test_two_names_for_one_path_give_one_shape_and_one_verdict() -> None:
    source = Source(rows={**ROWS, LEADS: TAGS})
    tags = PathKey(PAYLOAD, "$.tags[*]")
    (found,) = shape(inside(source), PAYLOAD).paths
    assert (found.subject, found.fact.sampled) == (tags, 18)
    (judged,) = verdict(inside(source, EveryPathJudge()), PAYLOAD).verdicts
    assert (judged.subject, judged.fact.kind, judged.fact.confidence) == (tags, Judged.PERSON, 0.6)


def test_the_judge_reads_no_binary_column() -> None:
    photo = key(CONTACTS_KEY, "photo")
    with pytest.raises(InquiryError, match="binary"):
        verdict(inside(), photo)
    with pytest.raises(InquiryError, match="binary"):
        example(inside(), photo, Judged.PERSON)


def test_verdicts_cover_a_column_and_its_paths() -> None:
    judge = FakeJudge()
    found = verdict(inside(judge=judge), PROFILE)
    assert [(str(v.subject), v.fact.kind, v.fact.calls) for v in found.verdicts] == [
        ("crm.contacts.profile", Judged.PERSON, 1),
        ("crm.contacts.profile:$.contact.email", Judged.EMAIL, 1),
    ]
    assert (found.calls, found.unreadable) == (1, 0)
    (brief,) = judge.briefs
    assert [c.name for c in brief.columns] == ["profile"]
    assert "$.contact.email" in brief.columns[0].paths
    (rows,) = judge.rows
    assert "photo" not in rows[0]
    assert set(rows[0]) >= {"name", "email", "profile"}


def test_the_judge_reads_how_the_application_uses_a_column() -> None:
    judge = FakeJudge()
    asked = InquiryAsked(
        actor=REFINE,
        subject=EMAIL,
        inquiry=InquiryKind.VERDICT,
        usage="Shown on every page.",
        reasoning="the code shows it",
    )
    found = ask(inside(judge=judge), asked)
    assert [brief.usage for brief in judge.briefs] == ["Shown on every page."]
    assert isinstance(found, VerdictAnswer)
    assert all(verdict.fact.usage for verdict in found.verdicts)


def test_a_verdict_on_a_path_keeps_only_that_path() -> None:
    found = verdict(inside(), CONTACT_EMAIL)
    assert [str(v.subject) for v in found.verdicts] == ["crm.contacts.profile:$.contact.email"]


def test_judge_calls_split_rows_and_cut_values() -> None:
    judge = FakeJudge()
    verdict(inside(judge=judge, judge_calls=3, judge_call_characters=500, judge_characters=4), NAME)
    assert len(judge.rows) == 3
    assert all(len(v or "") <= 4 for rows in judge.rows for row in rows for v in row.values())


def test_unreadable_answers_give_no_verdicts() -> None:
    found = verdict(inside(judge=FakeJudge(unreadable=True)), NAME)
    assert (found.verdicts, found.calls, found.unreadable) == ((), 1, 1)
    empty = Source(rows={**ROWS, CONTACTS: []})
    assert verdict(inside(empty), NAME).calls == 0


def test_verdicts_and_examples_need_a_judge() -> None:
    found = inside()
    found.judge = None
    with pytest.raises(InquiryError, match="no judge model is configured"):
        verdict(found, NAME)
    with pytest.raises(InquiryError, match="can't write examples"):
        example(inside(judge=PlainJudge()), NAME, Judged.PERSON)


def test_a_failed_judge_is_an_inquiry_error() -> None:
    with pytest.raises(InquiryError, match=r"judging crm\.contacts\.name failed: the model server"):
        verdict(inside(judge=FakeJudge(fail=True)), NAME)
    with pytest.raises(InquiryError, match=r"example of crm\.contacts\.name failed: the model"):
        example(inside(judge=FakeJudge(fail=True)), NAME, Judged.PERSON)


def test_an_example_is_the_judges_synthetic_text() -> None:
    judge = FakeJudge()
    found = example(inside(judge=judge), CONTACT_EMAIL, Judged.EMAIL)
    assert found.fact is not None
    assert (found.fact.kind, found.fact.example) == (Judged.EMAIL, judge.written)
    assert len(found.facts()) == 1
    none = example(inside(judge=FakeJudge(written=None)), NAME, Judged.PERSON)
    assert (none.fact, none.facts()) == (None, ())
    empty = Source(rows={**ROWS, CONTACTS: []})
    assert example(inside(empty), NAME, Judged.PERSON).fact is not None


# try_rule


def trial(
    subject: ColumnKey | PathKey, rule: TriedRule, source: Source | None = None, rows: int = 200
) -> RuleTrialFact:
    return try_rule(inside(source, rows=rows), subject, rule).fact


def test_a_rule_that_works_has_no_problems() -> None:
    found = trial(EMAIL, FakerRule(faker=FakerKind.EMAIL))
    assert (found.tried, found.changed) == (12, 12)
    assert (found.errors, found.left, found.wrong_type, found.too_long) == ({}, {}, 0, 0)
    assert found.limit is not None
    assert str(found.limit) == "80 characters"
    assert found.charset is None


def test_a_json_path_rule_on_arrays_in_some_rows_fails_on_those_rows() -> None:
    found = trial(LEAD_PHONE, FakerRule(faker=FakerKind.PHONE_NUMBER))
    assert found.errors == {RuleError.HOLDS_ARRAY: 6}
    assert (found.tried, found.changed) == (12, 6)
    assert found.left == {}
    every = trial(PathKey(PAYLOAD, "$.phone[*]"), FakerRule(faker=FakerKind.PHONE_NUMBER))
    assert every.errors == {}


@pytest.mark.parametrize(
    ("charset", "added"),
    [("utf8mb3", "\U0001f600"), ("utf8", "\U0001f600"), ("latin1", "Ω"), ("LATIN1", "€")],
)
def test_output_a_narrow_character_set_cant_store_is_counted(charset: str, added: str) -> None:
    source = Source(
        expressions={"decorated": lambda row: f"{row['nickname']}{added}"},
        charset={CONTACTS: {ColumnName("nickname"): charset}},
    )
    found = trial(NICKNAME, ExpressionRule(expression="decorated"), source)
    assert (found.charset, found.unstorable, found.changed) == (charset, 12, 12)
    plain = trial(NICKNAME, HashRule(hash=HashOptions()), source)
    assert (plain.charset, plain.unstorable) == (charset, 0)


@pytest.mark.parametrize(
    ("charset", "added", "stored"),
    [("latin1", "\x81\x8d\x8f\x90\x9d", True), ("latin1", "\x80", False), ("LATIN1", "\x81", True)],
)
def test_latin1_is_checked_as_each_engine_stores_it(charset: str, added: str, stored: bool) -> None:
    source = Source(
        expressions={"decorated": lambda row: f"{row['nickname']}{added}"},
        charset={CONTACTS: {ColumnName("nickname"): charset}},
    )
    found = trial(NICKNAME, ExpressionRule(expression="decorated"), source)
    assert found.unstorable == (0 if stored else len(PEOPLE))


def test_character_sets_that_hold_everything_are_not_checked() -> None:
    source = Source(
        expressions={"decorated": lambda row: f"{row['nickname']}\U0001f600"},
        charset={CONTACTS: {ColumnName("nickname"): "UTF8"}},
    )
    found = trial(NICKNAME, ExpressionRule(expression="decorated"), source)
    assert (found.charset, found.unstorable) == (None, 0)


def test_outputs_longer_than_the_column_are_counted() -> None:
    found = trial(SHORT, FakerRule(faker=FakerKind.EMAIL))
    assert found.too_long == len(PEOPLE)
    assert "longest" not in found.model_dump()


def test_outputs_the_columns_type_cant_hold_are_counted() -> None:
    assert trial(AGE, FakerRule(faker=FakerKind.NAME)).wrong_type == len(PEOPLE)
    assert trial(AGE, HashRule(hash=HashOptions())).wrong_type == 0
    assert trial(BORN, FakerRule(faker=FakerKind.DATE_OF_BIRTH)).wrong_type == 0
    assert trial(BORN, FakerRule(faker=FakerKind.CITY)).wrong_type == len(PEOPLE)
    assert trial(NAME, NullRule(null=NullOptions())).wrong_type == len(PEOPLE)
    assert trial(CITY, NullRule(null=NullOptions())).wrong_type == 0


@pytest.mark.parametrize(
    ("kind", "text", "fits"),
    [
        (ColumnKind.DECIMAL, "12.50", True),
        (ColumnKind.FLOAT, "1e5", True),
        (ColumnKind.FLOAT, "many", False),
        (ColumnKind.FLOAT, "NaN", True),
        (ColumnKind.FLOAT, "-Infinity", True),
        (ColumnKind.DECIMAL, "NaN", False),
        (ColumnKind.BOOLEAN, "TRUE", True),
        (ColumnKind.BOOLEAN, " yes", True),
        (ColumnKind.BOOLEAN, "off", True),
        (ColumnKind.BOOLEAN, "maybe", False),
        (ColumnKind.DATE, "0000-00-00", True),
        (ColumnKind.DATE, "infinity", True),
        (ColumnKind.DATE, "soon", False),
        (ColumnKind.TIMESTAMP, "0000-00-00 00:00:00", True),
        (ColumnKind.TIMESTAMP, "2026-01-02 03:04:05", True),
        (ColumnKind.TIME, "03:04:05", True),
        (ColumnKind.TIME, "noon", False),
        (ColumnKind.JSON, '{"a": 1}', True),
        (ColumnKind.JSON, "{a", False),
        (ColumnKind.UUID, "12345678-1234-5678-1234-567812345678", True),
        (ColumnKind.UUID, "nope", False),
        (ColumnKind.OTHER, "anything", True),
    ],
)
def test_each_kind_of_column_takes_its_own_text(kind: ColumnKind, text: str, fits: bool) -> None:
    things = TableName.of("crm", "things")
    table = Table(name=things, columns=(column("x", kind, str(kind)),))
    source = Source(rows={things: [{"x": "1"}]}, expressions={"value": lambda _: text})
    found = inside(source)
    found.catalog = Catalog(engine=EngineName("fake"), tables=(table,))
    subject = key(TableKey(("crm", "things")), "x")
    tried = try_rule(found, subject, ExpressionRule(expression="value")).fact
    assert tried.wrong_type == (0 if fits else 1)


def test_pii_the_rule_leaves_is_counted() -> None:
    found = trial(NOTES, ScrubRule(scrub=(ScrubKind.EMAIL,)))
    assert found.left == {Detector.PHONE: 12}
    assert found.changed == 0
    clean = trial(NOTES, ScrubRule(scrub=(ScrubKind.PHONE_NUMBER,)))
    assert clean.left == {}
    shaped = trial(EMAIL, FormatPreservingRule(format_preserving=FormatPreservingOptions()))
    assert shaped.left == {Detector.EMAIL: 12}


@pytest.mark.parametrize(
    ("subject", "rule", "error"),
    [
        (PathKey(PROFILE, "$.contact"), HashRule(hash=HashOptions()), RuleError.HOLDS_OBJECT),
        (NAME, FakerRule(faker=FakerKind.IBAN), RuleError.NO_FAKES),
        (NAME, ScrubRule(scrub=(ScrubKind.PERSON,), model="spans"), RuleError.NO_MODEL),
    ],
)
def test_rules_that_fail_say_why(
    subject: ColumnKey | PathKey, rule: TriedRule, error: RuleError
) -> None:
    found = trial(subject, rule)
    assert found.errors == {error: len(PEOPLE)}
    assert found.tried == len(PEOPLE)


def test_documents_with_a_member_twice_fail_their_paths() -> None:
    doubled = [{"id": "1", "payload": '{"phone": "a", "phone": "b"}'}]
    found = trial(LEAD_PHONE, HashRule(hash=HashOptions()), Source(rows={**ROWS, LEADS: doubled}))
    assert found.errors == {RuleError.DUPLICATE_MEMBER: 1}


def test_other_failures_are_counted_as_other(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object, **__: object) -> object:
        message = "something unexpected"
        raise AnonymizeError(message)

    monkeypatch.setattr(Anonymizer, "replacements", broken)
    assert trial(NAME, HashRule(hash=HashOptions())).errors == {RuleError.OTHER: 12}


def test_a_unique_rule_with_too_few_fakes_fails() -> None:
    rows = [{"id": str(n), "city": f"place-{n}"} for n in range(300)]
    found = trial(
        CITY,
        FakerRule(faker=FakerKind.IPV4, unique=True),
        Source(rows={**ROWS, CONTACTS: [*rows, {"id": "x", "city": None}]}),
        rows=301,
    )
    assert found.errors == {RuleError.NOT_UNIQUE: 300}
    assert (found.tried, found.changed, found.wrong_type) == (301, 0, 0)
    assert trial(CITY, FakerRule(faker=FakerKind.EMAIL, unique=True)).errors == {}


def test_a_unique_rule_finds_a_fake_for_every_value_as_a_build_does() -> None:
    rows = [{"id": str(n), "city": f"place-{n}"} for n in range(200)]
    found = trial(
        CITY,
        FakerRule(faker=FakerKind.FIRST_NAME, unique=True),
        Source(rows={**ROWS, CONTACTS: [*rows, {"id": "x", "city": None}]}),
        rows=300,
    )
    assert (found.errors, found.tried, found.changed) == ({}, 201, 200)


def test_nulls_stay_null() -> None:
    rows = [{**row, "city": None} for row in ROWS[CONTACTS]]
    found = trial(CITY, FakerRule(faker=FakerKind.CITY), Source(rows={**ROWS, CONTACTS: rows}))
    assert (found.tried, found.changed, found.wrong_type) == (12, 0, 0)


def test_null_on_a_path_runs_as_a_paths_rule() -> None:
    found = trial(CONTACT_EMAIL, NullRule(null=NullOptions()))
    assert (found.changed, found.left) == (12, {Detector.PHONE: 12})


def test_a_condition_limits_the_rows_tried() -> None:
    found = try_rule(
        inside(every_kind_source()),
        CITY,
        FakerRule(faker=FakerKind.CITY),
        where="age >= 35",
    ).fact
    assert (found.tried, found.where) == (7, "age >= 35")


def test_a_cut_is_tried_and_the_scan_still_finds_what_it_keeps() -> None:
    cut = trial(NOTES, ShortenRule(shorten=ShortenOptions(characters=200)))
    assert (cut.tried, cut.left) == (12, {Detector.PHONE: 12})
    both = ScrubRule(scrub=(ScrubKind.PHONE_NUMBER,), shorten=ShortenOptions(characters=200))
    assert trial(NOTES, both).left == {}


def test_an_expression_the_engine_refuses_is_an_engine_error() -> None:
    source = Source(charset={CONTACTS: {ColumnName("nickname"): "latin1"}})
    found = trial(NICKNAME, ExpressionRule(expression="CONCAT(nickname, 'x')"), source)
    assert (found.errors, found.tried, found.charset) == ({RuleError.ENGINE: 1}, 0, "latin1")


@pytest.mark.parametrize(
    ("subject", "rule", "error"),
    [
        (CONTACT_EMAIL, ExpressionRule(expression="upper"), "replaces a whole column"),
        (NICKNAME, ExpressionRule(expression="upper", where="age >= 35"), "given once"),
        (CONTACT_EMAIL, FakerRule(faker=FakerKind.EMAIL, unique=True), "unique applies"),
        (
            CONTACT_EMAIL,
            ShortenRule(shorten=ShortenOptions(characters=9)),
            "shorten applies to whole columns",
        ),
        (
            CONTACT_EMAIL,
            ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=ShortenOptions(characters=9)),
            "shorten applies to whole columns",
        ),
    ],
)
def test_rules_that_cant_be_tried_are_refused(
    subject: ColumnKey | PathKey, rule: TriedRule, error: str
) -> None:
    with pytest.raises(InquiryError, match=error):
        try_rule(inside(), subject, rule)


# references


def test_references_check_declared_and_named_parents() -> None:
    found = references(inside(), ACCOUNT)
    assert [(str(r.parent), r.checked, r.matched, r.declared) for r in found.references] == [
        ("crm.accounts.id", 3, 2, False)
    ]
    declared = references(inside(), key(TableKey(("crm", "orders")), "contact_id"))
    assert [(str(r.parent), r.declared) for r in declared.references] == [("crm.contacts.id", True)]


def test_references_check_the_parents_asked_for() -> None:
    orders = key(TableKey(("crm", "orders")), "contact_id")
    found = references(inside(), orders, (key(CONTACTS_KEY, "id"), key(LEADS_KEY, "id")))
    assert [(str(r.parent), r.declared) for r in found.references] == [("crm.contacts.id", True)]
    assert found.unchecked == 1


def test_a_survey_that_names_tables_bare_finds_them_from_the_right() -> None:
    # A survey of a source whose URL names the database: one part a table.
    account = key(TableKey(("contacts",)), "account_id")
    found = references(inside(), account)
    assert [(str(r.parent), r.checked) for r in found.references] == [("accounts.id", 3)]
    rows = count(inside(), CONTACTS_KEY).fact.rows
    assert count(inside(), TableKey(("contacts",))).fact.rows == rows
    assert find_table(CATALOG, TableKey(("public", "contacts"))) is None


def _renamed(table: Table, *parts: str) -> Table:
    return table.model_copy(update={"name": TableName.of(*parts)})


def test_a_bare_name_that_fits_two_tables_is_refused() -> None:
    accounts = next(table for table in CATALOG.tables if table.name == ACCOUNTS)
    contacts = next(table for table in CATALOG.tables if table.name == CONTACTS)
    other = _renamed(contacts, "other", "contacts")
    twice = CATALOG.model_copy(update={"tables": (*CATALOG.tables, other)})
    with pytest.raises(InquiryError, match=r"ambiguous: it matches crm\.contacts, other\.contacts"):
        find_table(twice, TableKey(("contacts",)))
    # A table whose whole name is the key wins over names that only end with it.
    bare = _renamed(contacts, "contacts")
    with_bare = CATALOG.model_copy(update={"tables": (*twice.tables, bare)})
    assert find_table(with_bare, TableKey(("contacts",))) is bare
    # Named bare, crm.accounts and other.accounts are one name, so neither is checked.
    two = CATALOG.model_copy(
        update={"tables": (*CATALOG.tables, _renamed(accounts, "other", "accounts"))}
    )
    found = references(inside(catalog=two), key(TableKey(("contacts",)), "account_id"))
    assert (found.references, found.unchecked) == ((), 2)


# Recording answers


def test_answers_become_fact_events_in_the_survey(tmp_path: Path) -> None:
    found = inside()
    asked: list[Answer] = [
        shape(found, PROFILE),
        try_rule(found, LEAD_PHONE, FakerRule(faker=FakerKind.PHONE_NUMBER)),
        references(found, ACCOUNT),
        verdict(found, PROFILE),
    ]
    with Survey.create(tmp_path / EVENTS, SpecName("crm"), 2) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        for answer in asked:
            for event in events(answer, REFINE):
                survey.append(event)
        trial_record = survey.state.subject(LEAD_PHONE)
        assert trial_record is not None
        assert len(trial_record.facts) == 1
        profile = survey.state.subject(PROFILE)
        assert profile is not None
        assert len(profile.facts) == 2
