# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Table patterns: a glob a spec's exclude.tables or structure_only names, held as a subject."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from test_survey_render import ANA, CRM_QA, REFINE, decide, sized

from datadouble.catalog import ColumnKind
from datadouble.names import ColumnName, SpecName
from datadouble.survey.drift import UNKNOWN, drift
from datadouble.survey.keys import (
    ColumnKey,
    PatternKey,
    SizeKey,
    SubjectKeyError,
    TableKey,
    parse_key,
)
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    Channel,
    DecisionAccepted,
    DecisionProposed,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    FactObserved,
    QuestionAsked,
    SessionMode,
    SessionOpened,
    SizesChoice,
    StructureFact,
)
from datadouble.survey.render import listed, render
from datadouble.survey.state import Coverage, matches

EXCLUDE = DispositionChoice(disposition=Disposition.EXCLUDE)
STRUCTURE = DispositionChoice(disposition=Disposition.STRUCTURE_ONLY)
KEEP = DispositionChoice(disposition=Disposition.KEEP)
TEMP = PatternKey("temp_*")
SPACED = PatternKey("TABLE *")
SEEDS = {"crm.contacts": "id < 100"}


@pytest.fixture
def survey(tmp_path: Path) -> Iterator[Survey]:
    with Survey.create(tmp_path / EVENTS, SpecName("crm"), 2) as created:
        created.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        yield created


def test_a_pattern_key_is_written_after_its_prefix_as_the_spec_writes_it() -> None:
    assert str(SPACED) == "pattern/TABLE *"
    assert parse_key("pattern/TABLE *", 1) == SPACED
    assert parse_key("pattern/crm.*_copy", 2) == PatternKey("crm.*_copy")
    for bad in ("plain", " temp_*", "temp_*\n", ""):
        with pytest.raises(SubjectKeyError):
            PatternKey(bad)


def test_an_entry_names_a_table_a_pattern_or_neither() -> None:
    assert listed("crm.contacts", 2) == TableKey(("crm", "contacts"))
    assert listed("temp_*", 2) == TEMP
    assert listed("contacts", 2) is None
    assert listed(" odd*", 2) is None


def test_a_pattern_matches_part_by_part_from_the_right() -> None:
    spaced = TableKey(("shop", "TABLE 43"))
    assert matches(SPACED, spaced, case_sensitive=False)
    assert matches(PatternKey("shop.*"), spaced, case_sensitive=False)
    assert not matches(PatternKey("crm.*"), spaced, case_sensitive=False)
    assert matches(PatternKey("table *"), spaced, case_sensitive=False)
    assert not matches(PatternKey("table *"), spaced, case_sensitive=True)


def observe(survey: Survey, table: TableKey) -> None:
    survey.append(
        FactObserved(
            actor=ANA,
            subject=ColumnKey(table, ColumnName("id")),
            fact=StructureFact(kind=ColumnKind.INTEGER, type="int", nullable=False),
        )
    )


def test_a_table_takes_the_strongest_pattern_that_covers_it(survey: Survey) -> None:
    table = TableKey(("crm", "temp_log"))
    state = survey.state
    assert state.covering(table, case_sensitive=False) is None
    logs = decide(survey, PatternKey("*_log"), STRUCTURE)
    assert state.covering(table, case_sensitive=False) == Coverage(
        PatternKey("*_log"), Disposition.STRUCTURE_ONLY, logs
    )
    temp = decide(survey, TEMP, EXCLUDE)
    decide(survey, PatternKey("temp_l*"), EXCLUDE)
    # Exclude wins, then the earliest decision.
    assert state.covering(table, case_sensitive=False) == Coverage(TEMP, Disposition.EXCLUDE, temp)
    # A pattern kept is one no spec names any more: it covers nothing.
    decide(survey, PatternKey("*"), KEEP)
    assert state.covering(TableKey(("crm", "contacts")), case_sensitive=False) is None


def test_a_new_table_a_pattern_matches_is_covered_as_it_appears(survey: Survey) -> None:
    decide(survey, TEMP, EXCLUDE)
    fresh = TableKey(("crm", "temp_2027"))
    observe(survey, fresh)
    found = survey.state.covering(fresh, case_sensitive=False)
    assert found is not None
    assert found.pattern == TEMP


# Drift


def files(*exclude: str, structure_only: tuple[str, ...] = ()) -> dict[str, str]:
    document: dict[str, object] = {"name": "crm-qa", "exclude": {"tables": list(exclude)}}
    if structure_only:
        document["structure_only"] = list(structure_only)
    document["subset"] = {"seeds": SEEDS}
    return {"crm-qa.yml": yaml.safe_dump(document, sort_keys=False)}


def proposed(survey: Survey, given: dict[str, str]) -> dict[str, DispositionChoice]:
    found: dict[str, DispositionChoice] = {}
    for event in drift(survey.state, given):
        if isinstance(event, DecisionProposed) and isinstance(event.choice, DispositionChoice):
            found[str(event.subject)] = event.choice
    return found


def accept_all(survey: Survey, given: dict[str, str]) -> None:
    for event in drift(survey.state, given):
        if isinstance(event, DecisionProposed):
            seq = survey.append(event).seq
            current = survey.state.decision(event.subject, Channel.DISPOSITION)
            if current is not None:
                survey.append(
                    DecisionSuperseded(
                        actor=ANA,
                        subject=event.subject,
                        decision=current.id,
                        by=seq,
                        reasoning="ok",
                    )
                )
            survey.append(
                DecisionAccepted(actor=ANA, subject=event.subject, decision=seq, reasoning="ok")
            )


def test_drift_proposes_a_pattern_added_removed_or_changed(survey: Survey) -> None:
    sized(survey)
    # A short name is neither a table nor a pattern: it stays as written, and drift says nothing.
    first = files("temp_*", "*_copy", "contacts", structure_only=("TABLE *",))
    assert proposed(survey, first) == {
        "pattern/*_copy": EXCLUDE,
        "pattern/TABLE *": STRUCTURE,
        "pattern/temp_*": EXCLUDE,
    }
    accept_all(survey, first)
    assert proposed(survey, first) == {}
    # temp_* changed to tmp_*, *_copy removed: the old ones go, the new one comes.
    second = files("tmp_*", structure_only=("TABLE *",))
    assert proposed(survey, second) == {
        "pattern/*_copy": KEEP,
        "pattern/temp_*": KEEP,
        "pattern/tmp_*": EXCLUDE,
    }
    drifted = [e for e in drift(survey.state, second) if isinstance(e, DecisionProposed)]
    assert all(e.actor == UNKNOWN for e in drifted)
    accept_all(survey, second)
    assert proposed(survey, second) == {}
    text = render(survey.state)[CRM_QA].text(second["crm-qa.yml"])
    assert yaml.safe_load(text) == yaml.safe_load(second["crm-qa.yml"])


def test_two_files_that_disagree_about_a_pattern_are_asked_about(survey: Survey) -> None:
    sized(survey)
    decide(survey, SizeKey("dev"), SizesChoice(seeds={"crm.contacts": "id < 5"}))
    given = {
        "crm-qa.yml": yaml.safe_dump({"name": "crm-qa", "exclude": {"tables": ["temp_*"]}}),
        "crm-dev.yml": yaml.safe_dump({"name": "crm-dev", "structure_only": ["temp_*"]}),
    }
    asked = [e for e in drift(survey.state, given) if isinstance(e, QuestionAsked)]
    assert [e.subject for e in asked] == [TEMP]


# Rendering


def test_a_pattern_renders_from_its_decision_and_waits_while_one_is_open(
    survey: Survey,
) -> None:
    sized(survey)
    written = (
        "name: crm-qa\nexclude:\n  tables:\n    - temp_*\n"
        "subset:\n  # looks right (decision 2)\n  seeds:\n    crm.contacts: id < 100\n"
    )
    # No decision: the survey holds patterns, so an undecided one goes, as a table would.
    assert "temp_*" not in render(survey.state)[CRM_QA].text(written)
    # A proposal is open about it: the written entry stays until someone decides.
    survey.append(DecisionProposed(actor=UNKNOWN, subject=TEMP, choice=EXCLUDE, reasoning="x"))
    assert render(survey.state)[CRM_QA].text(written) == written
    decide(survey, TEMP, EXCLUDE)
    assert render(survey.state)[CRM_QA].text(written) == written
    # A new pattern decided in the survey is written with its reasoning.
    decide(survey, PatternKey("*_copy"), STRUCTURE, "copies")
    text = render(survey.state)[CRM_QA].text(written)
    assert yaml.safe_load(text)["structure_only"] == ["*_copy"]
    assert "# copies (decision" in text
