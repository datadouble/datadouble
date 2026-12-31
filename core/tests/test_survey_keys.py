# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import enum
import types
import typing

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from datadouble.names import ColumnName, SourceName
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    HashOptions,
    HashRule,
    NullOptions,
    NullRule,
)
from datadouble.survey import model
from datadouble.survey.inquiries import Answer
from datadouble.survey.keys import (
    CodeKey,
    ColumnKey,
    PathKey,
    SizeKey,
    SourceKey,
    SubjectKeyError,
    TableKey,
    column_key,
    normal_path,
    parent,
    parse_key,
    rebase,
    with_parent,
)
from datadouble.survey.model import (
    Actor,
    ActorKind,
    CodeEvidence,
    DecisionAmended,
    DecisionProposed,
    HandlingChoice,
    KeyContext,
    Method,
    ReferenceFact,
    public_reason,
)

CONTACTS = TableKey(("crm", "contacts"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("source/crm", SourceKey(SourceName("crm"))),
        ("size/qa", SizeKey("qa")),
        ("code/web-app@4f2a1c", CodeKey("web-app", "4f2a1c")),
        ("crm.contacts", CONTACTS),
        ("crm.contacts.email", EMAIL),
        (
            "crm.leads.payload:$.consumer.phone",
            PathKey(
                ColumnKey(TableKey(("crm", "leads")), ColumnName("payload")), "$.consumer.phone"
            ),
        ),
        (
            'crm."order items"."the ""id"""',
            ColumnKey(TableKey(("crm", "order items")), ColumnName('the "id"')),
        ),
    ],
)
def test_keys_parse_and_print_the_same(text: str, key: object) -> None:
    assert parse_key(text, 2) == key
    assert str(key) == text


def test_the_number_of_table_parts_decides_table_or_column() -> None:
    assert parse_key("crm.public.contacts", 3) == TableKey(("crm", "public", "contacts"))
    assert parse_key("crm.public.contacts", 2) == ColumnKey(
        TableKey(("crm", "public")), ColumnName("contacts")
    )


@pytest.mark.parametrize(
    ("text", "normal"),
    [
        ("$.items.*.sku", "$.items[*].sku"),
        ('$["a b"][0]', '$["a b"][0]'),
        ("$['x']", "$.x"),
        ("$.list[-1]", "$.list[-1]"),
    ],
)
def test_json_paths_take_their_normal_form(text: str, normal: str) -> None:
    assert normal_path(text) == normal
    key = parse_key(f"crm.leads.payload:{text}", 2)
    assert isinstance(key, PathKey)
    assert key.path == normal


@pytest.mark.parametrize(
    ("text", "parts", "error"),
    [
        ("crm", 2, "has 1 parts"),
        ("crm.contacts.email.x", 2, "has 4 parts"),
        ("crm.contacts:$.x", 2, "a JSON path follows a column"),
        ('crm."open', 2, "unclosed quote"),
        ("crm..x", 2, "not understood"),
        ("crm.contacts email", 2, "not understood"),
        ("crm.leads.payload:x", 2, "must start with"),
        ("crm.leads.payload:$['a\"b']", 2, "double quote"),
        ("source/Bad Name", 2, "source 'Bad Name'"),
        ("size/", 2, "size ''"),
        ("code/web-app", 2, "code/<name>@<revision>"),
    ],
)
def test_malformed_keys_are_refused(text: str, parts: int, error: str) -> None:
    with pytest.raises(SubjectKeyError, match=error):
        parse_key(text, parts)


def test_empty_parts_are_refused() -> None:
    with pytest.raises(SubjectKeyError, match="empty part"):
        TableKey(())
    with pytest.raises(SubjectKeyError, match="empty part"):
        TableKey(("crm", ""))
    with pytest.raises(SubjectKeyError, match="empty column name"):
        ColumnKey(CONTACTS, ColumnName(""))


def test_column_keys_parse_without_the_survey() -> None:
    assert column_key("crm.public.contacts.email") == ColumnKey(
        TableKey(("crm", "public", "contacts")), ColumnName("email")
    )
    for text in ("email", "crm.contacts:$.x"):
        with pytest.raises(SubjectKeyError, match="is not a column key"):
            column_key(text)


def test_parents_and_rebasing_follow_the_nesting() -> None:
    path = PathKey(EMAIL, "$.x")
    people = TableKey(("crm", "people"))
    assert parent(path) == EMAIL
    assert parent(EMAIL) == CONTACTS
    assert parent(CONTACTS) is None
    moved = rebase(path, CONTACTS, people)
    assert moved == PathKey(ColumnKey(people, ColumnName("email")), "$.x")
    assert rebase(SizeKey("qa"), CONTACTS, people) == SizeKey("qa")
    assert rebase(ColumnKey(TableKey(("crm", "x")), ColumnName("y")), CONTACTS, people) == (
        ColumnKey(TableKey(("crm", "x")), ColumnName("y"))
    )
    with pytest.raises(SubjectKeyError, match="cannot sit inside"):
        with_parent(EMAIL, SizeKey("qa"))


# The model


def test_actors_are_consistent() -> None:
    Actor(id="session/survey", kind=ActorKind.SESSION)
    Actor(id="ana@example.com", kind=ActorKind.HUMAN)
    Actor(id="mapper", kind=ActorKind.AGENT, model="claude-opus", sponsor="ana@example.com")
    Actor(id="unknown", kind=ActorKind.UNKNOWN)
    for kind, extra, error in (
        (ActorKind.HUMAN, {"id": "session/x"}, "starts with session/"),
        (ActorKind.UNKNOWN, {"id": "unknown", "sponsor": "ana"}, "no model and no sponsor"),
        (ActorKind.SESSION, {"id": "ana"}, "starts with session/"),
        (ActorKind.HUMAN, {"id": "ana", "model": "m"}, "no model and no sponsor"),
        (ActorKind.AGENT, {"id": "mapper", "model": "m"}, "names its model and its sponsor"),
    ):
        with pytest.raises(ValidationError, match=error):
            Actor.model_validate({"kind": kind, **extra})


def test_handling_rules_fit_their_method() -> None:
    HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.EMAIL))
    HandlingChoice(
        method=Method.EXPRESSION, rule=ExpressionRule(expression="'x'"), where="country = 'US'"
    )
    for method, given, where in (
        (Method.KEEP_REAL, None, "country = 'US'"),
        (Method.FALSE_ALARM, None, "1 = 1"),
        (Method.FAKE, FakerRule(faker=FakerKind.EMAIL), "country = 'US'"),
        (Method.HASH, HashRule(hash=HashOptions()), "a = 1"),
        (Method.NULL, NullRule(null=NullOptions()), "a = 1"),
    ):
        with pytest.raises(ValidationError, match=f"{method} takes no where: a spec can limit"):
            HandlingChoice(method=method, rule=given, where=where)
    for method, rule, error in (
        (Method.KEEP_REAL, HashRule(hash=HashOptions()), "takes no rule"),
        (Method.FAKE, HashRule(hash=HashOptions()), "takes a FakerRule"),
        (Method.HASH, None, "takes a HashRule"),
        (
            Method.EXPRESSION,
            ExpressionRule(expression="'x'", where="a = 1"),
            "in the handling's where",
        ),
    ):
        with pytest.raises(ValidationError, match=error):
            HandlingChoice(method=method, rule=rule)


ACTOR = '{"id": "ana", "kind": "human"}'


def test_public_data_s_reasoning_says_why_and_no_choice_holds_a_reason() -> None:
    subject = '"subject": "crm.firms.name"'
    public = '"choice": {"channel": "handling", "method": "public_data"}'

    def event(kind: type[BaseModel], fields: str) -> BaseModel:
        line = f'{{"actor": {ACTOR}, {subject}, {public}{fields}}}'
        return kind.model_validate_json(line, context=KeyContext(2))

    kept = event(DecisionProposed, ', "reasoning": "the firms we list"')
    assert isinstance(kept, DecisionProposed)
    assert public_reason(kept.choice, kept.reasoning) == "the firms we list"
    assert public_reason(kept.choice, " the firms\n  we list ") == "the firms we list"
    for kind, fields in (
        (DecisionProposed, ""),
        (DecisionProposed, ', "reasoning": " \\n "'),
        (DecisionAmended, ', "decision": 3, "reasoning": " "'),
    ):
        with pytest.raises(ValidationError, match="its reasoning must say why"):
            event(kind, fields)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        HandlingChoice.model_validate_json('{"method": "public_data", "reason": "listed"}')


def test_key_fields_read_strings_and_refuse_anything_else() -> None:
    fact = ReferenceFact.model_validate_json(
        '{"parent": "crm.accounts.id", "checked": 10, "matched": 9}'
    )
    assert fact.parent == ColumnKey(TableKey(("crm", "accounts")), ColumnName("id"))
    assert fact.model_dump(mode="json")["parent"] == "crm.accounts.id"
    for wrong in ('{"parent": 7, "checked": 1, "matched": 1}',):
        with pytest.raises(ValidationError, match="a column key is a string"):
            ReferenceFact.model_validate_json(wrong)
    evidence = CodeEvidence.model_validate_json('{"code": "code/web-app@1a", "path": "a.rb"}')
    assert evidence.code == CodeKey("web-app", "1a")
    for wrong in ('"crm.contacts"', "3"):
        with pytest.raises(ValidationError, match="is not a code key"):
            CodeEvidence.model_validate_json(f'{{"code": {wrong}, "path": "a.rb"}}')


def test_subjects_need_the_survey_context() -> None:
    adapter: TypeAdapter[model.Event] = TypeAdapter(model.Event)
    line = (
        '{"type": "fact.observed", "actor": {"id": "ana", "kind": "human"},'
        ' "subject": "crm.contacts", "fact": {"fact": "count", "rows": 3}}'
    )
    assert adapter.validate_json(line, context=KeyContext(2)).subject == CONTACTS
    with pytest.raises(ValidationError, match="KeyContext"):
        adapter.validate_json(line)
    with pytest.raises(ValidationError, match="a subject key is a string"):
        adapter.validate_json(line.replace('"crm.contacts"', "5"), context=KeyContext(2))


def test_size_names_are_checked() -> None:
    model.SizesChoice.model_validate_json('{"extends": "qa"}')
    with pytest.raises(ValidationError, match="size 'Q A'"):
        model.SizesChoice.model_validate_json('{"extends": "Q A"}')
    with pytest.raises(ValidationError, match="valid string"):
        model.SizesChoice.model_validate_json('{"extends": 3}')


def test_header_names_its_pipeline() -> None:
    with pytest.raises(ValidationError, match="pipeline 'CRM'"):
        model.Header.model_validate_json(
            '{"format_version": 1, "pipeline": "CRM", "table_parts": 2,'
            ' "created_at": "2026-01-01T00:00:00Z"}'
        )


# No real values: every field that can hold text is listed here, with where its
# text comes from. A new one fails this test until a reviewer adds it, having
# checked that no value read from the source can reach it.

TEXT_FIELDS = {
    "Actor.id": "a name the actor gives itself",
    "Actor.model": "a model name from the machine's model list",
    "Actor.sponsor": "a person's name",
    "CodeEvidence.path": "a file path in a code base",
    "CodeUseFact.path": "a file path in a code base",
    "CodeAdded.location": "where a code base lives",
    "CodeAdded.ref": "a branch, tag or commit a person named",
    "CodeAdded.paths": "directories in a code base a person named",
    "CodeAdded.credentials": "the name of an environment variable, never its value",
    "HookEvidence.hook": "a statement of a hook a spec file holds",
    "CodeUpdated.previous": "a revision",
    "CountFact.condition": "a condition a driver wrote",
    "StructureFact.type": "the catalog's type name",
    "VerdictFact.model": "a model name",
    "VerdictFact.reason": "the judge's own sentence, dropped if it contains a sampled value",
    "LabelFact.model": "a model name",
    "ExampleFact.example": "a synthetic example the judge wrote",
    "ExampleFact.model": "a model name",
    "RuleTrialFact.where": "a condition a driver wrote",
    "RuleTrialFact.charset": "the catalog's character set name",
    "SizesChoice.seeds": "table names and conditions a driver wrote",
    "SizesChoice.extends": "a size's name",
    "SizesChoice.follow": "child edges, as table and column names",
    "SizesChoice.on_missing": "references, as table and column names",
    "TieFact.model": "a model name",
    "TieFact.reason": "the judge's own sentence, from names and counts; it sees no value",
    "TimeFact.column": "a column's name, from the catalog",
    "TimeChoice.column": "a column's name",
    "LogFact.time": "a column's name, from the catalog",
    "LongColumn.column": "a column's name, from the catalog",
    "SeedFact.column": "a column's name, from the catalog",
    "SeedFact.condition": "a seed's condition the engine wrote",
    "HandlingChoice.where": "a condition a driver wrote",
    "FixedRule.fixed": "the value a driver chose for every row",
    "ExpressionRule.expression": "an expression a driver wrote",
    "ExpressionRule.where": "a condition a driver wrote",
    "ScrubRule.model": "a model name",
    "RelationParent.when": "a condition a driver wrote",
    "RelationsChoice.when": "a condition a driver wrote",
    "PolicyChoice.statement": "a rule in an actor's own words",
    "Selector.subjects": "globs over subject keys a driver wrote",
    "Selector.columns": "globs over column names a driver wrote",
    "reasoning": "an actor's own words",
    "prev": "a hash",
    "QuestionAsked.question": "an actor's own words",
    "QuestionAsked.to": "an actor's name",
    "QuestionAnswered.answer": "an actor's own words",
    "InquiryAsked.condition": "a condition a driver wrote",
    "InquiryAsked.where": "a condition a driver wrote",
    "InquiryAsked.usage": "what a driver says of the application's code",
    "InquiryEnded.error": "an inquiry error's message, which quotes no value",
    "SessionOpened.owner": "a person's name",
    "SpecRendered.spec": "a spec's name",
    "SpecRendered.digest": "a hash",
    "SpecAdopted.file": "a spec file's name, with no directory",
    "SpecAdopted.digest": "a hash",
    "BudgetSet.holder": "an actor's name",
    "RoleGranted.holder": "a person's name",
    "RoleGranted.within": "subject keys and globs an owner wrote",
    "AgentGranted.agent": "an agent's name",
    "RowsRead.columns": "column names from the catalog",
    "AgentGranted.within": "subject keys and globs an owner wrote",
    "LockPlaced.policy": "a policy's id",
    "Batch.scope": "a subject key or a glob of keys a person gave",
    "Batch.filter": "the web view's name filter a person typed",
    "Header.pipeline": "a pipeline's name",
}


def _texts(annotation: object) -> bool:
    """Whether ``annotation`` can hold free text, looking through unions and containers."""
    while isinstance(annotation, typing.TypeAliasType):
        annotation = annotation.__value__
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return _texts(typing.get_args(annotation)[0])
    if isinstance(annotation, typing.NewType):
        return _texts(annotation.__supertype__)
    if origin is typing.Literal:
        return False
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return False
    if annotation is str:
        return True
    if origin in (typing.Union, types.UnionType, tuple, dict):
        return any(_texts(arg) for arg in typing.get_args(annotation) if arg is not Ellipsis)
    if isinstance(annotation, type) and issubclass(annotation, str):
        return not issubclass(annotation, enum.StrEnum)
    return False


def _models(annotation: object, seen: set[type[BaseModel]]) -> None:
    while isinstance(annotation, typing.TypeAliasType):
        annotation = annotation.__value__
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation not in seen:
            seen.add(annotation)
            for field in annotation.model_fields.values():
                _models(field.annotation, seen)
        return
    for arg in typing.get_args(annotation):
        _models(arg, seen)


def test_every_text_field_is_one_a_reviewer_has_checked() -> None:
    seen: set[type[BaseModel]] = set()
    _models(model.Event, seen)
    _models(model.Header, seen)
    found: set[str] = set()
    for item in seen:
        for name, field in item.model_fields.items():
            if _texts(field.annotation):
                found.add(name if name in {"reasoning", "prev"} else f"{item.__name__}.{name}")
    assert found == set(TEXT_FIELDS)


def test_inquiry_answers_hold_only_reviewed_text_fields() -> None:
    seen: set[type[BaseModel]] = set()
    _models(Answer, seen)
    found: set[str] = set()
    for item in seen:
        for name, field in item.model_fields.items():
            if _texts(field.annotation):
                found.add(f"{item.__name__}.{name}")
    assert found <= set(TEXT_FIELDS)
    assert "ExampleFact.example" in found
    assert "VerdictFact.reason" in found


def test_no_field_is_named_for_a_value() -> None:
    seen: set[type[BaseModel]] = set()
    _models(model.Event, seen)
    names = {name for item in seen for name in item.model_fields}
    assert not names & {"value", "values", "sample", "samples", "raw", "row", "rows_seen"}


def test_text_finder_sees_through_containers() -> None:
    assert _texts(dict[str, int])
    assert _texts(tuple[int, ...]) is False
    assert _texts(ColumnName)
    assert _texts(typing.Literal["x"]) is False
    assert _texts(model.Channel) is False
    assert _texts(int) is False
