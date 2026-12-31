# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``scrub`` with the span model's kinds, ``person`` and ``address`` (decision 184)."""

import io
import re
from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from test_planner import planned, problems
from test_run import SPEC, dataset, run, stored_rows

from datadouble import progress
from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import ColumnKind, Limit, LimitUnit
from datadouble.classify import (
    Answer,
    Brief,
    Classifier,
    ClassifierFactory,
    ClassifyError,
    Judge,
    Judgement,
    Kind,
    ModelEntry,
    Row,
    Span,
)
from datadouble.names import TableName
from datadouble.registry import Registry
from datadouble.run import Run, RunOptions
from datadouble.runtime import ContainerRuntime
from datadouble.spec import (
    FakerKind,
    PathsRule,
    ScrubKind,
    ScrubRule,
    parse_spec,
)
from datadouble.storage import filesystem_store
from fake_engine import FakeEngine, FakeRuntime, check_protocols
from fakes import shop

KEY = b"k" * 32
PEOPLE = ("Ann Velasco", "Bo Tran", "ANN VELASCO")
"""The names the fake model marks, wherever they appear."""
T = TableName.of


@dataclass
class SpanModel:
    """Marks each of PEOPLE, an address from "at " to the next full stop, and "Springfield"."""

    calls: list[list[str]] = field(default_factory=list[list[str]])
    fail: bool = False
    dropped: int = 0

    def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
        assert tuple(kinds) == tuple(Kind)
        if self.fail:
            message = "the model went away"
            raise ClassifyError(message)
        self.calls.append(list(texts))
        spans: list[list[Span]] = []
        for text in texts:
            found = [
                Span(m.start(), m.end(), Kind.PERSON, 0.9)
                for name in PEOPLE
                for m in re.finditer(re.escape(name), text)
            ]
            found.extend(
                Span(m.start(1), m.end(1), Kind.ADDRESS, 0.7)
                for m in re.finditer(r"at (\s*\d+ [A-Za-z ]+?\s*)\.", text)
            )
            found.extend(
                Span(m.start(), m.end(), Kind.LOCATION, 0.5)
                for m in re.finditer("Springfield", text)
            )
            spans.append(found)
        return Answer(spans=spans, dropped=self.dropped)


def anonymizer(model: Classifier | None = None, **names: Classifier) -> Anonymizer:
    models = {"pii": model or SpanModel(), **names}

    def start(name: str) -> Classifier:
        if name not in models:
            message = f"no model {name}"
            raise ClassifyError(message)
        return models[name]

    return Anonymizer(KEY, models=start)


PERSON = ScrubRule(scrub=(ScrubKind.PERSON,), model="pii")
BOTH = ScrubRule(scrub=(ScrubKind.EMAIL, ScrubKind.PERSON, ScrubKind.ADDRESS), model="pii")


# The spec


def test_scrub_lists_model_kinds_and_names_a_model() -> None:
    rule = ScrubRule.model_validate({"scrub": ["person", "email"], "model": "pii-en"}, strict=False)
    assert rule.model_kinds() == {ScrubKind.PERSON}
    assert ScrubRule(scrub=(ScrubKind.EMAIL,)).model_kinds() == frozenset()
    with pytest.raises(ValidationError, match="this rule lists neither"):
        ScrubRule(scrub=(ScrubKind.EMAIL,), model="pii-en")


# The plan


def write_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: object) -> None:
    path = tmp_path / "models.yml"
    path.write_text(yaml.safe_dump(entries), encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(path))


LISTED = [
    {"name": "pii-en", "kind": "builtin"},
    {"name": "pii-multi", "kind": "builtin", "model": "urchade/gliner_multi_pii-v1"},
    {"name": "judge", "kind": "openai", "model": "local", "url": "https://llm.example.com"},
]
NOTE = "anonymize:\n  users:\n    note:\n      scrub: [email, person]\n"


def test_the_plan_names_each_rules_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_models(tmp_path, monkeypatch, LISTED)
    body = (
        "anonymize:\n  users:\n    note:\n      scrub: [person]\n"
        "    name:\n      scrub: [address]\n      model: pii-multi\n"
        "  comments:\n    body:\n      scrub: [email]\n"
    )
    found = planned(body)
    rules = {str(r.column): r.rule for r in found.anonymization}
    # The first listed entry, unless the rule names another; a rule without model kinds names none.
    assert rules["public.users.note"] == ScrubRule(scrub=(ScrubKind.PERSON,), model="pii-en")
    assert rules["public.users.name"] == ScrubRule(scrub=(ScrubKind.ADDRESS,), model="pii-multi")
    assert rules["public.comments.body"] == ScrubRule(scrub=(ScrubKind.EMAIL,))
    assert [m.name for m in found.models] == ["pii-en", "pii-multi"]
    # survey.model chooses for rules that name none.
    chosen = planned(NOTE + "survey:\n  model: pii-multi\n")
    assert [m.name for m in chosen.models] == ["pii-multi"]
    # A spec without model kinds never reads the list.
    monkeypatch.setenv("DATADOUBLE_MODELS", str(tmp_path / "missing.yml"))
    assert planned("anonymize:\n  users:\n    note:\n      scrub: [email]\n").models == ()


def test_scrub_inside_json_names_its_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_models(tmp_path, monkeypatch, LISTED)
    body = (
        "anonymize:\n  users:\n    note:\n      paths:\n        $.text:\n"
        "          scrub: [person]\n        $.email:\n          faker: email\n"
    )
    (rule,) = planned(body).anonymization
    assert isinstance(rule.rule, PathsRule)
    assert rule.rule.paths["$.text"] == ScrubRule(scrub=(ScrubKind.PERSON,), model="pii-en")


@pytest.mark.parametrize(
    ("entries", "body", "problem"),
    [
        (
            [],
            NOTE,
            (
                "public.users.note: scrub lists person, which only a span model finds, and this"
                " machine's model list (the file DATADOUBLE_MODELS names) has no entries; list a"
                " span model there, or remove person from the rule"
            ),
        ),
        (
            LISTED,
            NOTE.replace("[email, person]", "[person, address]\n      model: pii-fr"),
            (
                "public.users.note: scrub lists address and person, and its model names 'pii-fr',"
                " which this machine's model list doesn't hold (listed: pii-en, pii-multi, judge);"
                " add it to the file DATADOUBLE_MODELS names, or name a listed one. Datadouble"
                " never falls back to another model"
            ),
        ),
        (
            [],
            NOTE + "survey:\n  model: pii-fr\n",
            (
                "public.users.note: scrub lists person, and the spec's survey.model names"
                " 'pii-fr', which this machine's model list doesn't hold (listed: none)"
            ),
        ),
        (
            LISTED,
            NOTE + "survey:\n  model: judge\n",
            (
                "public.users.note: scrub lists person, and model 'judge' is a generative model"
                " (kind openai) that judges whole tables and cannot mark names in text; give the"
                " rule a model of a span model, such as one of kind builtin"
            ),
        ),
        (
            "- name: [x]\n",
            NOTE,
            "public.users.note: scrub lists person, so it needs a model:",
        ),
    ],
)
def test_a_scrub_rule_without_a_usable_model_fails_the_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entries: object,
    body: str,
    problem: str,
) -> None:
    if isinstance(entries, str):
        path = tmp_path / "models.yml"
        path.write_text(entries, encoding="utf-8")
        monkeypatch.setenv("DATADOUBLE_MODELS", str(path))
    else:
        write_models(tmp_path, monkeypatch, entries)
    (found,) = problems(body)
    assert found.startswith(problem), found


# Replacing names and addresses


def test_names_and_addresses_get_fakes_of_their_kind() -> None:
    model = SpanModel()
    a = anonymizer(model)
    text = "Ann Velasco (ann@realmail.net) lives at 12 Elm Street. Springfield, says Bo Tran."
    out = a.mapping(BOTH, ColumnKind.TEXT, [text], unique=False)[text]
    name = a.fake(FakerKind.NAME, "Ann Velasco")
    street = a.fake(FakerKind.STREET_ADDRESS, "12 Elm Street")
    assert out.startswith(f"{name} (")
    assert re.search(r"\([a-z.]+@example\.(com|net|org)\) lives at ", out), out
    # The span's spaces stay; a place the model calls a location is not a person.
    assert f" lives at {street}. Springfield, says {a.fake(FakerKind.NAME, 'Bo Tran')}." in out
    for real in ("Ann", "Velasco", "Elm", "Bo Tran", "realmail"):
        assert real not in out
    # A name gets the fake a faker rule gives the same value, in the value's case.
    shouted = a.mapping(PERSON, ColumnKind.TEXT, ["ANN VELASCO wrote"], unique=False)
    assert shouted["ANN VELASCO wrote"] == f"{name.upper()} wrote"
    # Without address in the rule, the address stays.
    kept = a.mapping(PERSON, ColumnKind.TEXT, [text], unique=False)[text]
    assert "12 Elm Street" in kept
    assert "ann@realmail.net" in kept


def test_an_email_wins_over_a_name_inside_it() -> None:
    a = anonymizer()
    text = "write to Bo Tran@realmail.net"
    out = a.mapping(BOTH, ColumnKind.TEXT, [text], unique=False)[text]
    assert out.startswith("write to Bo ")
    assert "@example." in out
    assert "Tran" not in out


def test_values_go_to_the_model_in_batches_once_each(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("datadouble.anonymize._BATCH_CHARACTERS", 100)
    model = SpanModel()
    a = anonymizer(model)
    values = [f"note {n:03d} from Bo Tran" for n in range(30)]
    stream = io.StringIO()
    reporter = progress.Reporter(stream, heartbeat=0)
    with progress.reporting(reporter), progress.stage("transform [all]"):
        found = a.mapping(PERSON, ColumnKind.TEXT, [*values, *values], unique=False)
        reporter.beat()
    assert len(found) == 30
    assert all("Bo Tran" not in v for v in found.values())
    # Each distinct value once, in batches of about 100 characters.
    assert sorted(t for call in model.calls for t in call) == sorted(values)
    assert [len(call) for call in model.calls] == [4, 4, 4, 4, 4, 4, 4, 2]
    lines = stream.getvalue()
    assert "finding names and addresses with model pii: 30 values, 630 characters" in lines
    assert "30 values so far" in lines
    assert re.search(r"model pii read 30 values, 630 characters, in \S+s", lines)
    assert "Bo Tran" not in lines
    # A value longer than a batch goes alone.
    model.calls.clear()
    a.mapping(PERSON, ColumnKind.TEXT, ["x" * 150, "y", "z" * 98], unique=False)
    assert [len(call) for call in model.calls] == [1, 2]


def test_many_short_values_batch_by_count() -> None:
    model = SpanModel()
    a = anonymizer(model)
    a.mapping(PERSON, ColumnKind.TEXT, [str(n) for n in range(300)], unique=False)
    assert [len(call) for call in model.calls] == [256, 44]


def test_json_documents_are_read_in_one_batch() -> None:
    model = SpanModel()
    a = anonymizer(model)
    rule = PathsRule(
        paths={
            "$.text": PERSON,
            "$.inner": PathsRule(paths={"$.more": PERSON}),
            "$.id": ScrubRule(scrub=(ScrubKind.EMAIL,)),
        }
    )
    documents = [
        '{"text": "Ann Velasco called", "inner": {"more": "and Bo Tran"}, "id": "x"}',
        '{"text": "nobody", "inner": "{\\"more\\": \\"Bo Tran\\"}"}',
        "not json",
    ]
    found = a.mapping(rule, ColumnKind.TEXT, documents, unique=False)
    (call,) = model.calls
    assert sorted(call) == ["Ann Velasco called", "Bo Tran", "and Bo Tran", "nobody"]
    assert "Velasco" not in found[documents[0]]
    assert "Bo Tran" not in found[documents[1]]
    assert found["not json"] == "not json"


def test_a_value_scrubbed_on_its_own_is_read_alone() -> None:
    model = SpanModel()
    a = anonymizer(model)
    out = a.scrub((ScrubKind.PERSON,), "hi Bo Tran", "pii")
    assert out == f"hi {a.fake(FakerKind.NAME, 'Bo Tran')}"
    assert model.calls == [["hi Bo Tran"]]


def test_spans_lose_the_spaces_at_their_ends() -> None:
    @dataclass
    class Loose:
        def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
            return Answer(
                spans=[
                    [Span(0, 1, Kind.PERSON, 0.4), Span(0, len(t), Kind.PERSON, 0.4)] for t in texts
                ]
            )

    a = anonymizer(Loose())
    found = a.mapping(PERSON, ColumnKind.TEXT, ["  Bo Tran  ", " "], unique=False)
    # A span of nothing but spaces is left as it is.
    assert found == {"  Bo Tran  ": f"  {a.fake(FakerKind.NAME, 'Bo Tran')}  ", " ": " "}


def test_a_cut_never_splits_a_fake_name() -> None:
    a = anonymizer()
    limit = Limit(size=12, unit=LimitUnit.CHARACTERS)
    text = "to: Bo Tran"
    found = a.replacements(PERSON, ColumnKind.TEXT, [text], unique=False, limit=limit)
    fake = a.fake(FakerKind.NAME, "Bo Tran")
    assert found.values[text] == ("to: " if len(fake) > 8 else f"to: {fake}")


@pytest.mark.parametrize(
    ("models", "rule", "error"),
    [
        (
            None,
            PERSON,
            "scrub needs model 'pii', and this run has no span models to start",
        ),
        (
            {"other": SpanModel()},
            PERSON,
            "scrub needs model 'pii', which didn't start: no model pii",
        ),
        (
            {"pii": SpanModel(fail=True)},
            PERSON,
            "model 'pii' failed after reading 0 of 2 values: the model went away",
        ),
        (
            {"pii": SpanModel(dropped=1)},
            PERSON,
            "model 'pii' gave 1 answer(s) that aren't spans of its text",
        ),
        (
            {"pii": SpanModel()},
            ScrubRule(scrub=(ScrubKind.PERSON,)),
            "the rule names no model to find them",
        ),
    ],
)
def test_a_model_that_cant_answer_fails_the_transform(
    models: dict[str, Classifier] | None, rule: ScrubRule, error: str
) -> None:
    if models is None:
        a = Anonymizer(KEY)
    else:

        def start(name: str) -> Classifier:
            if name not in models:
                message = f"no model {name}"
                raise ClassifyError(message)
            return models[name]

        a = Anonymizer(KEY, models=start)
    with pytest.raises(AnonymizeError, match=re.escape(error)):
        a.mapping(rule, ColumnKind.TEXT, ["Bo Tran", "Ann Velasco"], unique=False)


# A whole build


@dataclass
class Factory:
    """Starts the fake span model, and records each start."""

    model: SpanModel = field(default_factory=SpanModel)
    started: list[tuple[str, Path]] = field(default_factory=list[tuple[str, Path]])
    stopped: int = 0

    def __call__(
        self, entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier]:
        assert runtime is not None
        self.started.append((entry.name, owner))
        return self._open()

    @contextmanager
    def _open(self) -> Generator[Classifier]:
        try:
            yield self.model
        finally:
            self.stopped += 1


@dataclass
class JudgeFactory:
    def __call__(
        self, entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Judge]:
        return self._open()

    @contextmanager
    def _open(self) -> Generator[Judge]:
        yield self

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        raise NotImplementedError


def registry_with(engine: FakeEngine, **classifiers: ClassifierFactory) -> Registry:
    return Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
        classifiers=classifiers,
    )


SCRUBBED = SPEC.replace(
    "    name:\n      faker: name\n",
    "    name:\n      faker: name\n    note:\n      scrub: [person]\n",
).replace("      expression: \"'redacted'\"\n", "      scrub: [email, person, address]\n")


def with_notes(engine: FakeEngine) -> None:
    users = engine.source.rows[T("public", "users")]
    users[:] = [{**u, "note": f"met Ann Velasco, user {u['id']}"} for u in users]
    comments = engine.source.rows[T("public", "comments")]
    comments[:] = [
        {**c, "body": "Bo Tran lives at 12 Elm Street. Ann Velasco agrees."}
        if c["id"] == 101
        else c
        for c in comments
    ]


def test_a_build_starts_the_model_once_and_replaces_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_models(tmp_path, monkeypatch, [{"name": "pii-en", "kind": "builtin"}])
    engine = FakeEngine(catalog=shop(), source=dataset())
    with_notes(engine)
    factory = Factory()
    registry = registry_with(engine, builtin=factory)
    result = run(tmp_path, registry, spec=SCRUBBED)
    assert not result.failed(), result.verification
    # Two columns, one server, stopped once the groups were built.
    assert [name for name, _ in factory.started] == ["pii-en"]
    ((_, owner),) = factory.started
    assert owner == Path(result.work) / "model"
    assert factory.stopped == 1
    rows = stored_rows(tmp_path, result)
    name = Anonymizer(KEY).fake(FakerKind.NAME, "Ann Velasco")
    notes = [str(u["note"]) for u in rows["public.users"]]
    assert all("Velasco" not in n for n in notes)
    assert all(n.startswith("met ") and ", user " in n for n in notes)
    (body,) = [str(c["body"]) for c in rows["public.comments"] if c["id"] == 101]
    assert "Bo Tran" not in body
    assert "Elm" not in body
    assert len(name) > 0
    # The same name gets the same fake in both columns.
    in_note = notes[0].removeprefix("met ").split(",")[0]
    assert body.endswith(f". {in_note} agrees.")
    # A second run reuses the transform and starts nothing.
    again = run(tmp_path / "again", registry, spec=SCRUBBED)
    assert len(factory.started) == 2
    assert not again.failed()


def test_a_build_fails_when_the_model_cant_scrub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_models(tmp_path, monkeypatch, [{"name": "pii-en", "kind": "builtin"}])
    engine = FakeEngine(catalog=shop(), source=dataset())
    with_notes(engine)
    with pytest.raises(AnonymizeError, match="which didn't start: no classifier named 'builtin'"):
        run(tmp_path / "missing", registry_with(engine), spec=SCRUBBED)
    write_models(tmp_path, monkeypatch, [{"name": "pii-en", "kind": "custom"}])
    with pytest.raises(AnonymizeError, match="judges whole tables and can't mark names in text"):
        run(tmp_path / "judge", registry_with(engine, custom=JudgeFactory()), spec=SCRUBBED)
    failing = Factory(model=SpanModel(fail=True))
    write_models(tmp_path, monkeypatch, [{"name": "pii-en", "kind": "builtin"}])
    with pytest.raises(AnonymizeError, match=re.escape("public.users.note: model 'pii-en' failed")):
        run(tmp_path / "failing", registry_with(engine, builtin=failing), spec=SCRUBBED)
    assert failing.stopped == 1


def test_a_run_needs_the_plans_model(tmp_path: Path) -> None:
    engine = FakeEngine(catalog=shop(), source=dataset())
    spec = parse_spec(SPEC.replace("STORE", str(tmp_path / "store")))
    built = Run(spec, None, registry_with(engine), RunOptions(stages=(), work=tmp_path))
    plan = planned("")
    with pytest.raises(ClassifyError, match="the plan lists no model 'pii'; plan again"):
        built.model(plan, "pii")


def test_a_cut_after_the_whole_text_doesnt_read_it_again() -> None:
    model = SpanModel()
    anonymous = anonymizer(model)
    texts = ("Ann Velasco called about her order", "Bo Tran wrote back")
    whole = anonymous.mapping(PERSON, ColumnKind.TEXT, texts, unique=False)
    shorter = PERSON.model_copy(update={"characters": 100})
    cut = anonymous.mapping(shorter, ColumnKind.TEXT, texts, unique=False)
    assert whole == cut
    assert model.calls == [sorted(texts)]
