# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Labelling personal data with a model: the model list, answers, and discover's labels."""

import io
import json
import re
import urllib.request
from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

import pytest
import yaml
from test_discover import SPEC, ProfilingEngine, crm, script

from datadouble import discover, progress
from datadouble.catalog import Catalog, Column, ColumnKind, Table
from datadouble.classify import (
    DEFAULT_ENTRY,
    DEFAULT_MODEL,
    VARIABLE,
    Answer,
    Classifier,
    ClassifyError,
    HttpClassifier,
    Kind,
    ModelEntry,
    ModelMismatchError,
    Retry,
    Span,
    builtin_classifier,
    checked,
    load_models,
    select,
)
from datadouble.discover import DiscoverError, Options, Severity
from datadouble.names import ColumnName, EngineName, SourceName, TableName
from datadouble.planner import Capabilities
from datadouble.registry import Registry
from datadouble.runtime import (
    Completed,
    Container,
    ContainerError,
    ContainerRuntime,
    Endpoint,
    RuntimeFactory,
)
from datadouble.spec import ImageFormat, load_spec
from fakes import FakeSource

# The sampled names the fake model "finds", by where they sit in the text.
NAMES = ("Pat", "Sam", "Kim", "Lee", "call")


def write_models(tmp_path: Path, entries: object) -> Path:
    path = tmp_path / "models.yml"
    path.write_text(yaml.safe_dump(entries), encoding="utf-8")
    return path


def test_no_list_means_the_builtin_model() -> None:
    assert load_models({}) == (DEFAULT_ENTRY,)
    assert DEFAULT_ENTRY.model == DEFAULT_MODEL
    assert DEFAULT_ENTRY.kind == "builtin"


def test_a_listed_machine(tmp_path: Path) -> None:
    path = write_models(
        tmp_path,
        [
            {"name": "pii-en", "kind": "builtin"},
            {
                "name": "pii-eu",
                "kind": "builtin",
                "model": "urchade/gliner_multi_pii-v1",
                "languages": ["en", "fr", "de"],
                "url": "http://127.0.0.1:8080",
            },
        ],
    )
    first, second = load_models({VARIABLE: str(path)})
    assert first.name == "pii-en"
    assert second.languages == ("en", "fr", "de")
    assert second.url == "http://127.0.0.1:8080"


def test_an_empty_list_means_no_model(tmp_path: Path) -> None:
    path = tmp_path / "models.yml"
    path.write_text("", encoding="utf-8")
    assert load_models({VARIABLE: str(path)}) == ()
    assert select((), None) is None


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (None, "can't be read"),
        ("[", "isn't YAML"),
        ("- name: a\n", "isn't a list of models: 0.kind: Field required"),
        ("{}", "isn't a list of models"),
        ("- {name: a, kind: builtin, url: ftp://x}\n", "url must start with http"),
        ("- {name: a, kind: builtin, url: 'http://models.example.com'}\n", "must use https"),
        ("- {name: a, kind: builtin, url: 'http://10.0.0.5:8080'}\n", "must use https"),
        ("- {name: a, kind: builtin, url: 'http://:8080'}\n", "must use https"),
        ("- {name: a, kind: builtin}\n- {name: a, kind: builtin}\n", "names a more than once"),
    ],
)
def test_bad_lists(tmp_path: Path, text: str | None, error: str) -> None:
    path = tmp_path / "models.yml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(ClassifyError, match=error):
        load_models({VARIABLE: str(path)})


def test_select_by_name_never_falls_back() -> None:
    one = ModelEntry(name="one", kind="builtin")
    two = ModelEntry(name="two", kind="builtin")
    assert select((one, two), None) is one
    assert select((one, two), "two") is two
    with pytest.raises(ClassifyError, match=r"'three'.*listed: one, two.*never falls back"):
        select((one, two), "three")


def test_answers_keep_only_offsets_kinds_and_scores() -> None:
    texts = ["Pat Lee", "no one"]
    good = {"start": 0, "end": 3, "kind": "person", "score": 0.9}
    raw = [
        [
            good,
            {"start": 0, "end": 3, "kind": "person", "score": 0.9, "text": "Pat"},
            {"start": 0, "end": 30, "kind": "person", "score": 0.9},
            {"start": 2, "end": 2, "kind": "person", "score": 0.9},
            {"start": 0, "end": 3, "kind": "Pat", "score": 0.9},
            {"start": 0, "end": 3, "kind": "person", "score": 1.5},
            {"start": 0, "end": 3, "kind": "person", "score": True},
            {"start": "0", "end": 3, "kind": "person", "score": 0.5},
            {"start": 0, "end": 3, "kind": 7, "score": 0.5},
            "Pat",
        ],
        "Pat",
    ]
    answer = checked(texts, raw)
    assert answer.spans == [[Span(0, 3, Kind.PERSON, 0.9)], []]
    assert answer.dropped == 10
    with pytest.raises(ClassifyError, match="one list of spans per text"):
        checked(texts, [None])
    with pytest.raises(ClassifyError, match="one list of spans per text"):
        checked(texts, None)


@dataclass
class Response:
    body: bytes

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None


@dataclass
class Opener:
    """Answers each request with one person span per text, and records the batches."""

    batches: list[list[str]] = field(default_factory=list[list[str]])
    fail: Exception | None = None
    reply: object = None
    health: object = field(default_factory=lambda: {"model": DEFAULT_MODEL, "kinds": ["person"]})

    def __call__(self, request: urllib.request.Request, timeout: int) -> Response:
        assert timeout > 0
        if self.fail is not None:
            raise self.fail
        if request.full_url.endswith("/health"):
            assert request.get_method() == "GET"
            return Response(json.dumps(self.health).encode())
        assert request.full_url.endswith(":8080/classify")
        data = request.data
        assert isinstance(data, bytes)
        body = json.loads(data)
        assert body["kinds"] == [k.value for k in Kind]
        self.batches.append(body["texts"])
        if self.reply is not None:
            return Response(json.dumps(self.reply).encode())
        spans = [[{"start": 0, "end": 1, "kind": "person", "score": 0.5}] for _ in body["texts"]]
        return Response(json.dumps({"spans": spans}).encode())


def _no_wait(_seconds: float) -> None:
    return None


def test_the_http_client_tries_a_batch_again_when_it_fails_in_transit() -> None:
    pauses = list[float]()
    opener = Opener()
    failing = iter([ConnectionResetError()])

    def flaky(request: urllib.request.Request, timeout: int) -> Response:
        error = next(failing, None)
        if error is not None:
            raise error
        return opener(request, timeout)

    client = HttpClassifier(url="http://model:8080", opener=flaky, retry=Retry(pause=pauses.append))
    assert len(client.classify(["a"], tuple(Kind)).spans) == 1
    assert pauses == [5.0]


def test_the_http_client_batches_and_checks() -> None:
    opener = Opener()
    client = HttpClassifier(url="http://model:8080/", batch=2, opener=opener)
    answer = client.classify(["a", "b", "c"], tuple(Kind))
    assert opener.batches == [["a", "b"], ["c"]]
    assert answer.spans == [[Span(0, 1, Kind.PERSON, 0.5)]] * 3
    assert answer.dropped == 0


@pytest.mark.parametrize(
    ("opener", "error"),
    [
        (Opener(fail=OSError("connection refused: Pat")), "failed: OSError$"),
        (Opener(reply=["Pat"]), "isn't a JSON object"),
        (Opener(reply={"spans": "Pat"}), "one list of spans per text"),
    ],
)
def test_the_http_client_never_repeats_values(opener: Opener, error: str) -> None:
    client = HttpClassifier(url="http://model:8080", opener=opener, retry=Retry(pause=_no_wait))
    with pytest.raises(ClassifyError, match=error) as caught:
        client.classify(["Pat"], tuple(Kind))
    assert "Pat" not in str(caught.value)


@dataclass
class ModelServer:
    endpoint: Endpoint = field(default_factory=lambda: Endpoint(host="10.0.0.9", port=8080))

    def execute(self, command: Sequence[str], env: Mapping[str, str] | None = None) -> Completed:
        raise NotImplementedError


@dataclass
class ServingRuntime:
    """A runtime that starts the model server, or fails to."""

    started: list[Container] = field(default_factory=list[Container])
    fail: bool = False

    def run(self, container: Container) -> Completed:
        raise NotImplementedError

    @contextmanager
    def serve(self, container: Container) -> Generator[ModelServer]:
        if self.fail:
            message = "image pull failed"
            raise ContainerError(message)
        self.started.append(container)
        yield ModelServer()

    def release(self, owner: Path) -> None:
        raise NotImplementedError


@pytest.fixture
def opener(monkeypatch: pytest.MonkeyPatch) -> Opener:
    """What every ``HttpClassifier`` that names no opener calls instead of urlopen."""
    fake = Opener()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return fake


def test_builtin_with_a_url_starts_nothing(tmp_path: Path, opener: Opener) -> None:
    assert opener.batches == []
    entry = ModelEntry(name="side", kind="builtin", url="http://127.0.0.1:8080")
    with builtin_classifier(entry, None, tmp_path) as classifier:
        assert isinstance(classifier, HttpClassifier)
        assert classifier.url == "http://127.0.0.1:8080"


def test_builtin_starts_its_server(tmp_path: Path, opener: Opener) -> None:
    runtime = ServingRuntime()
    entry = ModelEntry(name="pii", kind="builtin", image="registry/span-model:1")
    with builtin_classifier(entry, runtime, tmp_path) as classifier:
        assert isinstance(classifier, HttpClassifier)
        assert classifier.url == "http://10.0.0.9:8080"
    (container,) = runtime.started
    assert container.image == "registry/span-model:1"
    assert container.env == {}
    assert opener.batches == []
    assert container.port == 8080
    assert container.owner == tmp_path


@pytest.mark.parametrize(
    ("health", "error"),
    [
        (
            {"model": "urchade/gliner_multi_pii-v1"},
            "but its server runs urchade/gliner_multi_pii-v1",
        ),
        ({"kinds": ["person"]}, "doesn't say which model it runs"),
        (["Pat"], "didn't answer: ValidationError"),
    ],
)
def test_builtin_refuses_a_server_running_another_model(
    tmp_path: Path, opener: Opener, health: object, error: str
) -> None:
    opener.health = health
    entry = ModelEntry(name="pii", kind="builtin", url="http://127.0.0.1:8080")
    with pytest.raises(ClassifyError, match=error), builtin_classifier(entry, None, tmp_path):
        pass


def test_builtin_reports_a_server_that_doesnt_answer(tmp_path: Path, opener: Opener) -> None:
    opener.fail = OSError("refused")
    with (
        pytest.raises(ClassifyError, match=r"didn't answer: OSError$"),
        builtin_classifier(DEFAULT_ENTRY, ServingRuntime(), tmp_path),
    ):
        pass


def test_builtin_needs_a_url_or_a_runtime(tmp_path: Path) -> None:
    with (
        pytest.raises(ClassifyError, match="no url, and the spec has no runtime"),
        builtin_classifier(DEFAULT_ENTRY, None, tmp_path),
    ):
        pass
    with (
        pytest.raises(ClassifyError, match="didn't start: image pull failed"),
        builtin_classifier(DEFAULT_ENTRY, ServingRuntime(fail=True), tmp_path),
    ):
        pass


@dataclass
class FakeModel:
    """Finds a person wherever one of NAMES starts a text, and an address after "at "."""

    read: list[str] = field(default_factory=list[str])
    fail: bool = False
    asked: list[str] | None = None
    """The source's queries so far, to check the model reads only after profiling ends."""

    def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
        if self.fail:
            message = "the model went away"
            raise ClassifyError(message)
        assert self.asked is None or self.asked[-1] == "profiling ended"
        assert tuple(kinds) == tuple(Kind)
        self.read.extend(texts)
        spans: list[list[Span]] = []
        for text in texts:
            found = [Span(0, len(n), Kind.PERSON, 0.8) for n in NAMES if text.startswith(n)]
            if "at " in text:
                found.append(Span(text.index("at "), len(text), Kind.ADDRESS, 0.6))
            spans.append(found)
        return Answer(spans=spans, dropped=1)


@dataclass
class Factory:
    model: Classifier = field(default_factory=FakeModel)
    runtimes: list[ContainerRuntime | None] = field(default_factory=list[ContainerRuntime | None])
    fail: bool = False
    mismatch: bool = False

    def __call__(
        self, entry: ModelEntry, runtime: ContainerRuntime | None, owner: Path
    ) -> AbstractContextManager[Classifier]:
        assert entry.name == "fake-model"
        assert owner.name == ".model"
        self.runtimes.append(runtime)
        return self._open()

    @contextmanager
    def _open(self) -> Generator[Classifier]:
        if self.fail:
            message = "no container runtime"
            raise ClassifyError(message)
        if self.mismatch:
            message = "its server runs another model"
            raise ModelMismatchError(message)
        yield self.model


def labelled(
    tmp_path: Path,
    factory: Factory,
    *,
    spec: str = SPEC,
    entries: object = None,
    runtimes: Mapping[str, RuntimeFactory] | None = None,
    label_table_values: int = 200,
    label_characters: int = 2000,
) -> discover.Discovered:
    capabilities = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, json_text=True
    )
    engine = ProfilingEngine(
        catalog=crm(), source=FakeSource(rows={}), script=script(), capabilities_=capabilities
    )
    if isinstance(factory.model, FakeModel):
        assert engine.script is not None
        factory.model.asked = engine.script.asked
    registry = Registry(
        engines={"fake": lambda: engine},
        stores={},
        classifiers={"fake": factory},
        runtimes=dict(runtimes or {}),
    )
    listed = entries if entries is not None else [{"name": "fake-model", "kind": "fake"}]
    path = tmp_path / "crm.yml"
    path.write_text(spec, encoding="utf-8")
    models = load_models({VARIABLE: str(write_models(tmp_path, listed))})
    chosen = Options(
        output=tmp_path / "out",
        models=models,
        label_values=3,
        label_table_values=label_table_values,
        label_characters=label_characters,
    )
    return discover.discover(load_spec(path), registry, chosen)


def test_discover_records_labels_never_values(tmp_path: Path) -> None:
    model = FakeModel()
    factory = Factory(model=model)
    found = labelled(tmp_path, factory)
    bundle = found.bundle
    contacts = {
        str(c.column): c for t in bundle.tables if t.table == "crm.contacts" for c in t.columns
    }

    (first,) = contacts["first_name"].labels
    assert (first.path, first.kind, first.checked, first.hits) == (None, Kind.PERSON, 3, 3)
    assert first.max_score == first.mean_score == 0.8
    (notes,) = contacts["notes"].labels
    assert (notes.kind, notes.hits, notes.checked) == (Kind.PERSON, 1, 1)
    assert not contacts["email"].labels
    assert bundle.classifier is not None
    assert bundle.classifier.name == "fake-model"
    assert bundle.classifier.dropped > 0
    assert bundle.classifier.checked == len(model.read)
    # At most label_values values per column, and no emails or dates go to the model.
    assert not any("@" in text for text in model.read)
    assert factory.runtimes == [None]

    gaps = {str(g.column): g for g in bundle.gaps}
    assert "the model found person in 1 of 1 values" in gaps["notes"].found
    assert gaps["notes"].severity is Severity.HIGH
    assert gaps["notes"].recommendation.startswith("add a scrub `person` rule; the build then")

    out = tmp_path / "out"
    summary = (out / "summary.md").read_text()
    assert "## Labelled by the model" in summary
    assert "`crm.contacts.first_name` |  | person | 3 of 3" in summary
    for name in ("Pat", "Sam", "Kim", "call me"):
        assert not re.search(rf"\b{name}\b", (out / "bundle.json").read_text())
        assert not re.search(rf"\b{name}\b", summary)


def test_json_paths_are_labelled_apart(tmp_path: Path) -> None:
    spec = SPEC.replace("anonymize:\n", "anonymize:\n  accounts:\n    name:\n      null: {}\n")
    found = labelled(tmp_path, Factory(), spec=spec)
    contacts = {
        str(c.column): c
        for t in found.bundle.tables
        if t.table == "crm.contacts"
        for c in t.columns
    }
    paths = {label.path for label in contacts["profile"].labels}
    assert paths <= {"$.tag", "$.bio", "$.contact.email"}


def test_a_model_that_wont_start_leaves_the_detectors(tmp_path: Path) -> None:
    found = labelled(tmp_path, Factory(fail=True))
    assert found.bundle.classifier is None
    assert any("skipped, so free text wasn't labelled" in s for s in found.bundle.skipped)
    summary = (tmp_path / "out" / "summary.md").read_text()
    assert "No model labelled values; only the detectors ran." in summary


def test_a_server_running_another_model_fails_the_run(tmp_path: Path) -> None:
    with pytest.raises(DiscoverError, match="its server runs another model"):
        labelled(tmp_path, Factory(mismatch=True))


def test_a_model_that_fails_midway_stops_labelling(tmp_path: Path) -> None:
    factory = Factory(model=FakeModel(fail=True))
    found = labelled(tmp_path, factory)
    assert [s for s in found.bundle.skipped if "stopped at" in s]
    assert not any(c.labels for t in found.bundle.tables for c in t.columns)
    assert found.bundle.classifier is None


def test_the_spec_chooses_a_listed_model(tmp_path: Path) -> None:
    entries = [
        {"name": "first", "kind": "missing"},
        {"name": "fake-model", "kind": "fake"},
    ]
    spec = SPEC + "discover:\n  model: fake-model\nruntime:\n  docker: {}\n"
    runtime = ServingRuntime()
    factory = Factory()
    found = labelled(
        tmp_path, factory, spec=spec, entries=entries, runtimes={"docker": lambda _: runtime}
    )
    assert found.bundle.classifier is not None
    assert factory.runtimes == [runtime]


@pytest.mark.parametrize(
    ("spec", "entries", "error"),
    [
        (SPEC + "discover:\n  model: other\n", None, "names 'other'"),
        (SPEC, [{"name": "fake-model", "kind": "missing"}], "no classifier named 'missing'"),
    ],
)
def test_models_that_cant_be_used_fail(
    tmp_path: Path, spec: str, entries: object, error: str
) -> None:
    with pytest.raises(DiscoverError, match=error):
        labelled(tmp_path, Factory(), spec=spec, entries=entries)


def test_the_summary_says_when_nothing_was_found(tmp_path: Path) -> None:
    @dataclass
    class Blind:
        def classify(self, texts: Sequence[str], kinds: Sequence[Kind]) -> Answer:
            return Answer(spans=[[] for _ in texts])

    labelled(tmp_path, Factory(model=Blind()))
    summary = (tmp_path / "out" / "summary.md").read_text()
    assert "It found no names or addresses." in summary


def test_scrub_advice_notes_what_the_model_found() -> None:
    notes = Column(name=ColumnName("notes"), type="text", kind=ColumnKind.TEXT, nullable=True)
    table = Table(name=TableName.of("crm", "docs"), columns=(notes,))
    label = {
        "path": None,
        "kind": "person",
        "checked": 10,
        "hits": 4,
        "max_score": 0.9,
        "mean_score": 0.7,
    }
    document = {
        "column": "notes",
        "kind": "text",
        "sampled": 10,
        "covered": False,
        "prose": 8,
        "signals": {"email": 3},
        "labels": [label],
    }
    column = discover.ColumnProfile.model_validate_json(json.dumps(document))
    advice = discover.advise(table, column, json_text=False)
    assert advice.recommendation == (
        "add a scrub `email, person` rule; the build then runs the span model over every"
        " value, at about 6,000 characters a second on a CPU"
    )


def contact_labels(found: discover.Discovered) -> dict[str, discover.ColumnProfile]:
    return {
        str(c.column): c
        for t in found.bundle.tables
        if t.table == "crm.contacts"
        for c in t.columns
    }


def test_labelling_is_capped_per_table_and_reports_progress(tmp_path: Path) -> None:
    stream = io.StringIO()
    with progress.reporting(progress.Reporter(stream)):
        found = labelled(tmp_path, Factory(), label_table_values=2)
    # Two values for the whole table, all of them first names.
    (first,) = contact_labels(found)["first_name"].labels
    assert (first.checked, first.cut) == (2, 0)
    assert "notes" not in contact_labels(found)
    lines = stream.getvalue().splitlines()
    assert any(re.search(r"discover: labelled crm\.contacts, 2 values, in \S+s$", x) for x in lines)
    assert any("discover: labelled " in x and "tables with model 'fake-model'" in x for x in lines)


def test_long_values_are_cut_before_the_model_reads_them(tmp_path: Path) -> None:
    model = FakeModel()
    found = labelled(tmp_path, Factory(model=model), label_characters=4)
    (notes,) = contact_labels(found)["notes"].labels
    assert (notes.checked, notes.cut) == (1, 1)
    assert all(len(text) <= 4 for text in model.read)


def label_gap(
    values: Sequence[str], *labels: tuple[str, int, float], checked: int = 50
) -> discover.Gap | None:
    """The gap, if any, for a text column whose only finding is the model's ``labels``."""
    column = Column(name=ColumnName("place"), type="text", kind=ColumnKind.TEXT, nullable=True)
    table = Table(name=TableName.of("crm", "visits"), columns=(column,))
    profiled = discover.ColumnProfile(
        column=ColumnName("place"),
        kind=ColumnKind.TEXT,
        sampled=len(values),
        covered=False,
        short=sum(1 for v in values if len(v) <= 32),
        distinct=len(set(values)),
        labels=tuple(
            discover.ModelLabel(
                path=None,
                kind=Kind(kind),
                checked=checked,
                hits=hits,
                max_score=score,
                mean_score=score,
            )
            for kind, hits, score in labels
        ),
    )
    visits = discover.TableProfile(
        table="crm.visits",
        source=SourceName("app"),
        treatment=discover.Treatment.COPIED,
        rows=None,
        bytes=None,
        written=None,
        sampled=len(values),
        time=None,
        columns=(profiled,),
        clutter=False,
        stale=False,
    )
    found = discover.gaps(
        [visits], Catalog(engine=EngineName("fake"), tables=(table,)), json_text=False
    )
    return found[0] if found else None


VARIED = [f"Visit {n} went well and the client asked for a follow-up" for n in range(50)]


@pytest.mark.parametrize(
    ("label", "severity"),
    [
        # Over both bars: a high gap.
        (("person", 10, 0.8), Severity.HIGH),
        # Over one bar only: a gap to review.
        (("person", 10, 0.79), Severity.REVIEW),
        (("address", 9, 0.95), Severity.REVIEW),
        # Under both: no gap at all.
        (("person", 9, 0.79), None),
        # A place is reported, never a gap on its own.
        (("location", 50, 0.99), None),
    ],
)
def test_a_label_makes_a_gap_only_over_its_bars(
    label: tuple[str, int, float], severity: Severity | None
) -> None:
    gap = label_gap(VARIED, label)
    assert (gap.severity if gap else None) == severity
    if gap is not None:
        assert f"the model found {label[0]} in {label[1]} of 50 values (best score" in gap.found


def test_short_repeated_values_are_only_reviewed() -> None:
    states = ["Maine", "Ohio", "Texas", "Utah", "Iowa"] * 10
    gap = label_gap(states, ("person", 40, 0.95))
    assert gap is not None
    assert gap.severity is Severity.REVIEW
    # Short but varied values still make a high gap.
    names = [f"Pat {n}" for n in range(50)]
    gap = label_gap(names, ("person", 40, 0.95))
    assert gap is not None
    assert gap.severity is Severity.HIGH


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://[::1]:8080",
        "https://models.example.com",
    ],
)
def test_urls_that_keep_values_safe(url: str) -> None:
    assert ModelEntry(name="a", kind="builtin", url=url).url == url
    assert ModelEntry(name="a", kind="builtin", url=None).url is None
