# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Where a refine session's inquiries run: a spec's sources, and the judge it names."""

from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import JsonValue
from test_judge import FakeJudge
from test_survey_inquiries import CATALOG, Source

from datadouble.catalog import Catalog
from datadouble.classify import Answer, Classifier, Judge, Kind, ModelEntry
from datadouble.engine import SourceSession
from datadouble.names import ColumnName
from datadouble.registry import Registry
from datadouble.runtime import ContainerRuntime
from datadouble.spec import Locale, Spec, parse_spec
from datadouble.survey.inquiries import InquiryError, shape
from datadouble.survey.keys import ColumnKey, PathKey, SizeKey, TableKey
from datadouble.survey.source import (
    SpecSource,
    read_catalog,
    start_judge,
    table_of,
    table_sources,
)
from datadouble.survey.state import SurveyError
from fake_engine import FakeEngine, FakeRuntime, FakeSession
from fakes import FakeSource

CONTACTS = TableKey(("crm", "contacts"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))

SPEC = """\
name: crm
sources:
  crm:
    engine: fake
    connection: {server: primary}
  archive:
    engine: fake
    connection: {server: archive}
verify:
  pii_scan:
    locales: [us, gb]
"""


@dataclass
class Session(FakeSession):
    """A source session whose catalog depends on which server it reached."""

    held: bool = True
    kind: str = "inquiring"

    def catalog(self) -> Catalog:
        return CATALOG if self.held else CATALOG.model_copy(update={"tables": ()})

    @contextmanager
    def profile(self, timeout: int) -> Generator[object]:
        self.engine.events.append(f"profile {timeout}")
        yield Source() if self.kind == "inquiring" else object()


@dataclass
class Engine(FakeEngine):
    """Holds ``crm.contacts`` on the archive server only."""

    kind: str = "inquiring"
    opened: list[str] = field(default_factory=list[str])

    @contextmanager
    def connect(self, connection: Mapping[str, JsonValue]) -> Generator[SourceSession]:
        server = str(connection["server"])
        self.opened.append(server)
        try:
            if self.kind == "plain":
                yield FakeSession(self)
            else:
                yield Session(self, held=server == "archive", kind=self.kind)
        finally:
            self.opened.append(f"closed {server}")


def engine(kind: str = "inquiring") -> Engine:
    return Engine(catalog=CATALOG, source=FakeSource(rows={}), kind=kind)


def spec(text: str = SPEC) -> Spec:
    return parse_spec(text)


def test_an_inquiry_runs_on_the_source_that_holds_its_table() -> None:
    found = engine()
    source = SpecSource(spec(), Registry(engines={"fake": lambda: found}, stores={}), timeout=12)
    with source.inside(EMAIL) as inside:
        assert shape(inside, EMAIL).inquiry == "shape"
        assert inside.locales == (Locale.US, Locale.GB)
        assert inside.judge is None
    with source.inside(PathKey(ColumnKey(CONTACTS, ColumnName("profile")), "$.a")) as inside:
        assert inside.catalog is CATALOG
    assert found.opened[:4] == ["primary", "archive", "closed archive", "closed primary"]
    assert "profile 12" in found.events


@pytest.mark.parametrize("kind", ["plain", "profiling"])
def test_a_source_that_cant_inquire_says_so(kind: str) -> None:
    source = SpecSource(spec(), Registry(engines={"fake": lambda: engine(kind)}, stores={}))
    with pytest.raises(InquiryError, match="fake sources don't take inquiries yet"):
        source.inside(EMAIL).__enter__()


def test_a_table_no_source_holds_fails() -> None:
    source = SpecSource(spec(), Registry(engines={"fake": engine}, stores={}))
    with pytest.raises(InquiryError, match=r"no source of crm has the table crm\.invoices"):
        source.inside(TableKey(("crm", "invoices"))).__enter__()
    with pytest.raises(InquiryError, match="size/qa is not in a table"):
        table_of(SizeKey("qa"))


# The judge


@dataclass
class Factory:
    """Starts ``started``, recording what it was given."""

    started: Classifier | Judge
    given: list[tuple[ModelEntry, ContainerRuntime | None, Path]] = field(
        default_factory=list[tuple[ModelEntry, ContainerRuntime | None, Path]]
    )

    def __call__(
        self, entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier | Judge]:
        self.given.append((entry, runtime, owner))
        return self._open()

    @contextmanager
    def _open(self) -> Generator[Classifier | Judge]:
        yield self.started


class NotAJudge:
    """A classifier that only finds things, and judges nothing."""

    def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
        del kinds
        return Answer(spans=[[] for _ in texts])


@pytest.fixture
def models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "models.yml"
    path.write_text(
        "- {name: local, kind: fake, model: judge-small}\n- {name: other, kind: missing}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATADOUBLE_MODELS", str(path))
    return path


@pytest.mark.usefixtures("models")
def test_the_judge_starts_once_with_the_session(tmp_path: Path) -> None:
    judge = FakeJudge()
    factory = Factory(judge)
    runtime = FakeRuntime()
    registry = Registry(
        engines={},
        stores={},
        classifiers={"fake": factory},
        runtimes={"docker": lambda _settings: runtime},
    )
    notes: list[str] = []
    with ExitStack() as stack:
        found = start_judge(
            spec(SPEC + "runtime:\n  docker: {}\n"),
            registry,
            stack,
            work=tmp_path,
            log=notes.append,
        )
    assert found is not None
    assert found[0] is judge
    assert found[1].model == "judge-small"
    ((entry, given, owner),) = factory.given
    assert (entry.name, given, owner) == ("local", runtime, (tmp_path / ".model").resolve())
    assert notes == []


@pytest.mark.usefixtures("models")
def test_a_model_that_isnt_a_judge_leaves_the_session_without_one(tmp_path: Path) -> None:
    registry = Registry(engines={}, stores={}, classifiers={"fake": Factory(NotAJudge())})
    with ExitStack() as stack:
        assert start_judge(spec(), registry, stack, work=tmp_path, log=print) is None


@pytest.mark.usefixtures("models")
def test_a_judge_that_wont_start_is_noted(tmp_path: Path) -> None:
    notes: list[str] = []
    named = spec(SPEC + "survey:\n  model: other\n")
    with ExitStack() as stack:
        found = start_judge(
            named, Registry(engines={}, stores={}), stack, work=tmp_path, log=notes.append
        )
    assert found is None
    (note,) = notes
    assert note == (
        "the judge model didn't start, so verdicts and examples can't be asked for: no classifier"
        " named 'missing' is installed (installed: none)"
    )


def test_an_empty_model_list_names_no_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "models.yml"
    empty.write_text("[]\n", encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(empty))
    with ExitStack() as stack:
        found = start_judge(
            spec(), Registry(engines={}, stores={}), stack, work=tmp_path, log=print
        )
    assert found is None


def test_the_catalog_is_every_sources_merged() -> None:
    found = engine()
    catalog = read_catalog(spec(), Registry(engines={"fake": lambda: found}, stores={}))
    assert [str(table.name) for table in catalog.tables] == [
        str(table.name) for table in CATALOG.tables
    ]
    assert found.opened == ["primary", "archive", "closed archive", "closed primary"]


def test_each_table_is_named_with_the_source_that_holds_it() -> None:
    found = engine()
    named = table_sources(spec(), Registry(engines={"fake": lambda: found}, stores={}), 2)
    assert named == {TableKey(table.name.parts[-2:]): "archive" for table in CATALOG.tables}
    assert CONTACTS in named
    # A survey whose keys have more parts than the tables' names names none of them.
    assert table_sources(spec(), Registry(engines={"fake": lambda: found}, stores={}), 4) == {}


def test_a_database_two_sources_hold_is_refused() -> None:
    found = engine("plain")
    with pytest.raises(SurveyError, match="crm is in sources crm and archive"):
        read_catalog(spec(), Registry(engines={"fake": lambda: found}, stores={}))
