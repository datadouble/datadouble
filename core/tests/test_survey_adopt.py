# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A new survey started from hand-written specs: the catalog recorded, the specs adopted."""

import shutil
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
from test_survey_serve import served

from datadouble.catalog import Catalog, ColumnKind
from datadouble.engine import EngineError
from datadouble.names import ColumnName, EngineName, FileDigest, SpecName, TableName
from datadouble.spec import NullOptions, NullRule
from datadouble.survey import adopt as adopting
from datadouble.survey.drift import UNKNOWN, drift
from datadouble.survey.keys import ColumnKey, PathKey, PatternKey, SizeKey, TableKey
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    DecisionAccepted,
    DecisionProposed,
    DecisionStatus,
    Disposition,
    DispositionChoice,
    Event,
    EventEvidence,
    FactObserved,
    HandlingChoice,
    HookEvidence,
    Method,
    QuestionAsked,
    SessionMode,
    SessionOpened,
    SpecAdopted,
    StructureFact,
)
from datadouble.survey.render import render
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import ACTOR, Options, Refine, SessionError
from datadouble.survey.state import Coverage, RefusedError, Review, State
from fakes import table

FIXTURES = Path(__file__).parent / "fixtures" / "survey"
NAMES = ("shop-qa.yml", "shop-dev.yml")
FILES = {name: (FIXTURES / name).read_text(encoding="utf-8") for name in NAMES}

SHOP = Catalog(
    engine=EngineName("fake"),
    tables=(
        table(
            "customers",
            (
                "id",
                "email",
                "first_name",
                "last_name",
                "phone",
                "birth_date",
                "login",
                "notes",
                "display_name",
                "role",
            ),
            namespace="shop",
        ),
        table("addresses", ("id", "street", "postcode", "door_code", "city"), namespace="shop"),
        table(
            "partner_events",
            ("id", "payload"),
            kinds={"payload": ColumnKind.JSON},
            namespace="shop",
        ),
        table(
            "orders",
            ("id", "placed_at", "shipping_name", "gift_message", "coupon_code", "total"),
            namespace="shop",
        ),
        table("order_lines", ("id", "order_id", "product_id", "quantity"), namespace="shop"),
        table("products", ("id", "name", "description"), namespace="shop"),
        table("reviews", ("id", "created_at", "body", "reviewer_ip"), namespace="shop"),
        table(
            "order_events",
            ("id", "created_at", "request"),
            kinds={"request": ColumnKind.JSON},
            namespace="shop",
        ),
        table("payments", ("id", "card_last4", "holder", "amount"), namespace="shop"),
        table("notes", ("id", "subject_type", "subject_id", "body"), namespace="shop"),
        table("support_agents", ("id", "email"), namespace="shop"),
        table("sessions", ("id", "token"), namespace="shop"),
        table("audit_log", ("id", "login"), namespace="shop"),
        table("orders_backup", ("id",), namespace="shop"),
        table("tmp_import", ("id",), namespace="shop"),
        table("payment_attempts", ("id", "card"), namespace="shop"),
        table("support_tickets", ("id", "body"), namespace="shop"),
        table("zz_misc", ("id",), namespace="shop"),
        table("warehouses", ("id", "city"), namespace="shop"),
        table("TABLE 43", ("id", "notes"), namespace="shop"),
        table("log_2026", ("id", "line"), namespace="shop"),
    ),
)

REFINE = Actor(id="session/refine", kind=ActorKind.SESSION)
CUSTOMERS = TableKey(("customers",))
WAREHOUSES = TableKey(("warehouses",))
PAYLOAD = ColumnKey(TableKey(("partner_events",)), ColumnName("payload"))


@pytest.fixture
def specs(tmp_path: Path) -> Path:
    directory = tmp_path / "specs"
    directory.mkdir()
    for name in NAMES:
        shutil.copyfile(FIXTURES / name, directory / name)
    return directory


def options(specs: Path, catalog: Catalog = SHOP) -> Options:
    return Options(
        owner="ana",
        pipeline=SpecName("shop"),
        table_parts=1,
        specs=specs,
        catalog=lambda: catalog,
    )


@pytest.fixture
def started(tmp_path: Path, specs: Path) -> Iterator[Refine]:
    refine = Refine.start(tmp_path / "state", options(specs), None)
    try:
        yield refine
    finally:
        refine.stop()


def rendered(state: State) -> dict[str, str]:
    return {f"{name}.yml": spec.text(FILES[f"{name}.yml"]) for name, spec in render(state).items()}


def test_a_new_survey_renders_its_specs_back_byte_for_byte(started: Refine) -> None:
    state = started.state
    assert rendered(state) == FILES
    # Nothing waits for a person but the rule a hook statement could be, and drift's question
    # about a path written two ways.
    (proposal,) = state.proposed()
    assert proposal.subject == ColumnKey(CUSTOMERS, ColumnName("display_name"))
    assert proposal.choice == HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions()))
    assert proposal.evidence == (HookEvidence(hook="UPDATE customers SET display_name = NULL"),)
    questions = [question.subject for question in state.open_questions()]
    # The other is about a virtual reference a survey can't hold, which stays as written.
    assert questions == [PathKey(PAYLOAD, "$.answers[*].text"), None]
    # The path's question offers each of its rules to pick from.
    doubled, virtual = state.open_questions()
    methods = [choice.method for choice in doubled.choices if isinstance(choice, HandlingChoice)]
    assert methods == [Method.NULL, Method.SCRUB]
    assert virtual.choices == ()


def test_the_spec_files_are_recorded_and_cited(started: Refine) -> None:
    adopted = [event for event in started.survey.events if isinstance(event, SpecAdopted)]
    assert [(event.file, event.actor.id) for event in adopted] == [
        ("shop-dev.yml", "ana"),
        ("shop-qa.yml", "ana"),
    ]
    assert set(started.state.adopted) == set(NAMES)
    cited = tuple(EventEvidence(event=event.seq) for event in adopted)
    accepted = [event for event in started.survey.events if isinstance(event, DecisionAccepted)]
    assert accepted
    assert all(event.evidence == cited for event in accepted)
    assert {event.reasoning for event in accepted} == {adopting.ADOPTED}
    assert {event.actor.id for event in accepted} == {"ana"}


def test_settings_are_proposed_by_the_unknown_actor_and_read_as_adopted(
    started: Refine,
) -> None:
    state = started.state
    email = state.decision(ColumnKey(CUSTOMERS, ColumnName("email")), Channel.HANDLING)
    assert email is not None
    assert (email.status, email.proposed_by, email.review) == (
        DecisionStatus.ACCEPTED,
        UNKNOWN,
        Review.ADOPTED,
    )
    assert not email.reviewed
    unresolved = state.unresolved()
    assert unresolved.unreviewed == 0
    assert unresolved.adopted == len(state.current)
    size = state.decision(SizeKey("dev"), Channel.SIZES)
    assert size is not None
    assert size.status is DecisionStatus.ACCEPTED


def test_every_catalog_table_and_column_is_recorded(started: Refine) -> None:
    state = started.state
    structure = [
        event
        for event in started.survey.events
        if isinstance(event, FactObserved) and isinstance(event.fact, StructureFact)
    ]
    assert len(structure) == sum(len(t.columns) for t in SHOP.tables)
    assert {event.actor.kind for event in structure} == {ActorKind.SESSION}
    # A table no spec mentions is kept, and its columns keep real values.
    kept = state.decision(WAREHOUSES, Channel.DISPOSITION)
    assert kept is not None
    assert kept.choice == DispositionChoice(disposition=Disposition.KEEP)
    city = state.decision(ColumnKey(WAREHOUSES, ColumnName("city")), Channel.HANDLING)
    assert city is not None
    assert city.choice == HandlingChoice(method=Method.KEEP_REAL)
    assert city.reasoning == (
        "no spec anonymizes warehouses.city or allows findings in it, so it keeps real values"
    )


def test_what_the_specs_name_keeps_its_own_decisions(started: Refine) -> None:
    state = started.state
    # Excluded by a pattern: no disposition of its own, and nothing kept.
    assert state.decision(TableKey(("orders_backup",)), Channel.DISPOSITION) is None
    assert state.decision(TableKey(("tmp_import",)), Channel.DISPOSITION) is None
    # Excluded by name, and copied without rows.
    zz = state.decision(TableKey(("zz_misc",)), Channel.DISPOSITION)
    assert zz is not None
    assert zz.choice == DispositionChoice(disposition=Disposition.EXCLUDE)
    tickets = state.decision(TableKey(("support_tickets",)), Channel.DISPOSITION)
    assert tickets is not None
    assert tickets.choice == DispositionChoice(disposition=Disposition.STRUCTURE_ONLY)
    body = ColumnKey(TableKey(("support_tickets",)), ColumnName("body"))
    assert state.decision(body, Channel.HANDLING) is None
    # A column whose findings the spec allows is a false alarm, not a column kept as is.
    agent = state.decision(
        ColumnKey(TableKey(("support_agents",)), ColumnName("email")), Channel.HANDLING
    )
    assert agent is not None
    assert agent.choice == HandlingChoice(method=Method.FALSE_ALARM)
    # A JSON column with rules for paths has no column default.
    assert state.decision(PAYLOAD, Channel.HANDLING) is None


def test_tables_a_pattern_covers_read_as_decided(started: Refine) -> None:
    state = started.state
    backup = state.decision(PatternKey("*_backup"), Channel.DISPOSITION)
    assert backup is not None
    assert backup.choice == DispositionChoice(disposition=Disposition.EXCLUDE)
    assert (backup.proposed_by, backup.review) == (UNKNOWN, Review.ADOPTED)
    backups = TableKey(("orders_backup",))
    assert state.covering(backups, case_sensitive=False) == Coverage(
        PatternKey("*_backup"), Disposition.EXCLUDE, backup.id
    )
    assert state.covering(WAREHOUSES, case_sensitive=False) is None
    spaced = state.covering(TableKey(("TABLE 43",)), case_sensitive=False)
    assert spaced is not None
    assert (spaced.pattern, spaced.disposition) == (PatternKey("TABLE *"), Disposition.EXCLUDE)
    logs = state.covering(TableKey(("log_2026",)), case_sensitive=False)
    assert logs is not None
    assert (logs.pattern, logs.disposition) == (
        PatternKey("log_*"),
        Disposition.STRUCTURE_ONLY,
    )
    # Covered tables get no keep of their own, and their columns no keep_real.
    for covered in ("TABLE 43", "log_2026"):
        key = TableKey((covered,))
        assert state.decision(key, Channel.DISPOSITION) is None
        assert state.decision(ColumnKey(key, ColumnName("id")), Channel.HANDLING) is None
    imports = TableKey(("tmp_import",))
    started.record(QuestionAsked(actor=ACTOR, subject=imports, question="Is it still used?"))
    with served(application(started, AsOwner(started))) as client:
        listed = client.get("/subjects").json()
        assert sorted(listed["covered"]) == [
            '"TABLE 43"',
            "log_2026",
            "orders_backup",
            "tmp_import",
        ]
        assert listed["covered"]["orders_backup"] == {
            "pattern": "pattern/*_backup",
            "glob": "*_backup",
            "disposition": "exclude",
            "decision": backup.id,
        }
        # A table only its columns name, and one with history of its own.
        assert client.get("/subjects/orders_backup").json()["covered"]["glob"] == "*_backup"
        assert client.get("/subjects/tmp_import").json()["covered"]["glob"] == "tmp_*"
        assert client.get("/subjects/tmp_import.id").json()["covered"] is None
        assert client.get("/subjects/warehouses").json()["covered"] is None
        under = client.get("/subjects", params={"under": "warehouses"}).json()
        assert under["covered"] == {}
        # The pattern is a subject of its own, read like any other.
        pattern = client.get(f"/subjects/{quote('pattern/TABLE *', safe='')}").json()
        assert (pattern["kind"], pattern["covered"]) == ("pattern", None)
        assert "disposition" in pattern["current"]


def test_a_later_open_only_drifts(tmp_path: Path, specs: Path) -> None:
    first = Refine.start(tmp_path / "state", options(specs), None)
    seq = first.state.seq
    first.stop()
    again = Refine.start(tmp_path / "state", options(specs), None)
    try:
        events = again.survey.since(seq)
        assert not any(isinstance(event, SpecAdopted) for event in events)
        assert not any(isinstance(event, DecisionAccepted) for event in events)
        assert rendered(again.state) == FILES
    finally:
        again.stop()


def test_a_survey_with_no_catalog_reader_only_drifts(tmp_path: Path, specs: Path) -> None:
    plain = Options(owner="ana", pipeline=SpecName("shop"), table_parts=1, specs=specs)
    refine = Refine.start(tmp_path / "state", plain, None)
    try:
        assert refine.state.adopted == {}
        assert not any(isinstance(event, DecisionAccepted) for event in refine.survey.events)
    finally:
        refine.stop()


def test_a_catalog_that_cant_be_read_writes_nothing(tmp_path: Path, specs: Path) -> None:
    def unreadable() -> Catalog:
        message = "no route to the source"
        raise EngineError(message)

    failing = Options(
        owner="ana", pipeline=SpecName("shop"), table_parts=1, specs=specs, catalog=unreadable
    )
    with pytest.raises(EngineError, match="no route"):
        Refine.start(tmp_path / "state", failing, None)
    # Nothing was written, so the next start adopts.
    refine = Refine.start(tmp_path / "state", options(specs), None)
    try:
        assert set(refine.state.adopted) == set(NAMES)
    finally:
        refine.stop()


def complete(refine: Refine) -> None:
    """The survey adopted its specs in full, as a first open that ran to its end does."""
    state = refine.state
    assert set(state.adopted) == set(NAMES)
    assert rendered(state) == FILES
    kept = state.decision(WAREHOUSES, Channel.DISPOSITION)
    assert kept is not None
    city = state.decision(ColumnKey(WAREHOUSES, ColumnName("city")), Channel.HANDLING)
    assert city is not None


def test_a_failed_adoption_writes_nothing_and_the_next_start_adopts(
    tmp_path: Path, specs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> list[TableKey]:
        message = "the disk filled"
        raise OSError(message)

    # Kept tables come after the first acceptances are written.
    monkeypatch.setattr("datadouble.survey.adopt._keep", broken)
    state = tmp_path / "state"
    with pytest.raises(SessionError, match="the disk filled; the survey didn't start"):
        Refine.start(state, options(specs), None)
    assert not (state / EVENTS).exists()
    monkeypatch.undo()
    refine = Refine.start(state, options(specs), None)
    try:
        complete(refine)
    finally:
        refine.stop()


class Killed(BaseException):
    """The process killed partway through a write, as a pod's restart does."""


def test_a_process_killed_mid_adoption_leaves_nothing_to_mistake_for_a_survey(
    tmp_path: Path, specs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    written: list[int] = []
    append = Survey.append

    def dying(survey: Survey, event: Event) -> Event:
        # Killed after the catalog facts and some of the acceptances are appended.
        if isinstance(event, DecisionAccepted) and len(written) > 5:
            raise Killed
        found = append(survey, event)
        if isinstance(event, DecisionAccepted):
            written.append(found.seq)
        return found

    monkeypatch.setattr(Survey, "append", dying)
    with pytest.raises(Killed):
        Refine.start(state, options(specs), None)
    monkeypatch.undo()
    assert written
    assert sorted(path.name for path in state.iterdir()) == ["session.lock"]
    refine = Refine.start(state, options(specs), None)
    try:
        complete(refine)
    finally:
        refine.stop()


def test_tables_the_survey_cant_name_are_noted(tmp_path: Path, specs: Path) -> None:
    clashing = Catalog(
        engine=EngineName("fake"),
        tables=(
            *SHOP.tables,
            table("warehouses", ("id",), namespace="archive"),
        ),
    )
    notes: list[str] = []
    refine = Refine.start(tmp_path / "state", options(specs, clashing), None, notes.append)
    try:
        assert refine.state.decision(WAREHOUSES, Channel.DISPOSITION) is None
    finally:
        refine.stop()
    assert "shop.warehouses, archive.warehouses would all be warehouses in the survey" in (
        "\n".join(notes)
    )
    assert any(note.startswith("started the survey from 2 spec files") for note in notes)


def test_table_keys_skip_short_names() -> None:
    catalog = Catalog(
        engine=EngineName("fake"),
        tables=(
            table("a", ("id",), namespace="db.s"),
            table("b", ("id",)).model_copy(update={"name": TableName.of("b")}),
        ),
    )
    keys, notes = adopting.table_keys(catalog, 2)
    assert keys == {TableName.of("db", "s", "a"): TableKey(("s", "a"))}
    assert notes == ["the survey names tables in 2 parts, so it can't name b"]


def test_a_type_the_format_cant_hold_has_no_structure_fact() -> None:
    (column,) = table("t", ("x",)).columns
    odd = column.model_copy(update={"type": "x" * 1000})
    assert adopting.structure_of(odd) is None
    assert adopting.structure_of(column) is not None


def test_only_a_person_adopts_a_spec(tmp_path: Path) -> None:
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner="ana"))
        with pytest.raises(RefusedError, match="only a person adopts a spec"):
            survey.append(
                SpecAdopted(
                    actor=UNKNOWN,
                    file="shop-qa.yml",
                    digest=FileDigest("sha256:" + "0" * 64),
                    reasoning="r",
                )
            )


def test_a_size_that_extends_one_not_taken_waits(tmp_path: Path) -> None:
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner="ana"))
        drifted = [survey.append(event) for event in drift(survey.state, FILES)]
        qa = next(
            event
            for event in drifted
            if isinstance(event, DecisionProposed) and event.subject == SizeKey("qa")
        )
        # As though drift had asked about the size the other extends.
        asked = QuestionAsked(
            actor=UNKNOWN, subject=qa.subject, question="Which?", to="ana", reasoning="r"
        )
        written = survey.append(asked)
        start = adopting.Start(SHOP, {}, FILES, "ana", case_sensitive=False)
        found = adopting.adopt(survey.state, survey.append, start, [*drifted, written])
        statuses = {
            str(record.subject): record.status
            for record in survey.state.decisions.values()
            if isinstance(record.subject, SizeKey)
        }
        assert statuses == {"size/qa": DecisionStatus.PROPOSED, "size/dev": DecisionStatus.PROPOSED}
        assert found.tables == 0
        assert found.proposals >= 2


def test_a_spec_naming_a_column_the_catalog_lacks_names_nothing(tmp_path: Path) -> None:
    files = {
        "shop-qa.yml": 'name: shop-qa\nanonymize:\n  warehouses:\n    nowhere:\n      "null": {}\n'
    }
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner="ana"))
        drifted = [survey.append(event) for event in drift(survey.state, files)]
        keys, _ = adopting.table_keys(SHOP, 1)
        start = adopting.Start(SHOP, keys, files, "ana", case_sensitive=False)
        adopting.adopt(survey.state, survey.append, start, drifted)
        city = survey.state.decision(ColumnKey(WAREHOUSES, ColumnName("city")), Channel.HANDLING)
        assert city is not None
        assert city.choice == HandlingChoice(method=Method.KEEP_REAL)


def test_a_table_in_an_excluded_namespace_takes_no_disposition(tmp_path: Path) -> None:
    files = {"shop-qa.yml": "name: shop-qa\nexclude:\n  namespaces:\n    - audit\n"}
    catalog = Catalog(
        engine=SHOP.engine, tables=(*SHOP.tables, table("trail", ("id",), namespace="audit"))
    )
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner="ana"))
        drifted = [survey.append(event) for event in drift(survey.state, files)]
        keys, _ = adopting.table_keys(catalog, 1)
        start = adopting.Start(catalog, keys, files, "ana", case_sensitive=False)
        adopting.adopt(survey.state, survey.append, start, drifted)
        # No spec lists the table, and a build leaves it out, so nothing says to keep it.
        assert survey.state.decision(TableKey(("trail",)), Channel.DISPOSITION) is None
        kept = survey.state.decision(WAREHOUSES, Channel.DISPOSITION)
        assert kept is not None
        assert kept.choice == DispositionChoice(disposition=Disposition.KEEP)
