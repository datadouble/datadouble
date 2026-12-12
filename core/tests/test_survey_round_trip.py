# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A hand-written spec, with comments everywhere, through drift, accept-all and rendering."""

import difflib
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_survey_render import ANA, MAPPER, REFINE, accept_all

from datadouble.names import ColumnName, SpecName
from datadouble.spec import FakerKind, FakerRule, HashOptions, HashRule
from datadouble.survey.drift import drift
from datadouble.survey.keys import ColumnKey, PathKey, SubjectKey, TableKey
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    Channel,
    Choice,
    DecisionAccepted,
    DecisionProposed,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    HandlingChoice,
    Method,
    QuestionAsked,
    SessionMode,
    SessionOpened,
)
from datadouble.survey.render import render

SPECS = Path(__file__).parent / "fixtures" / "survey"
FILES = {name: (SPECS / name).read_text() for name in ("shop-qa.yml", "shop-dev.yml")}

PAYLOAD = ColumnKey(TableKey(("partner_events",)), ColumnName("payload"))
REQUEST = ColumnKey(TableKey(("order_events",)), ColumnName("request"))


@pytest.fixture
def survey(tmp_path: Path) -> Iterator[Survey]:
    """A survey of the shop that took every proposal drift made from its hand-written specs."""
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as created:
        created.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        accept_all(created, drift(created.state, FILES))
        yield created


def _rendered(survey: Survey) -> dict[str, str]:
    return {
        f"{name}.yml": spec.text(FILES[f"{name}.yml"])
        for name, spec in render(survey.state).items()
    }


def _changes(before: str, after: str) -> list[str]:
    diff = difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
    return [line for line in diff if line[:1] in "+-" and line[:3] not in {"+++", "---"}]


def _decide(survey: Survey, subject: SubjectKey, choice: Choice, reasoning: str) -> int:
    """A person's decision that replaces the current one."""
    proposed = survey.append(
        DecisionProposed(actor=MAPPER, subject=subject, choice=choice, reasoning=reasoning)
    ).seq
    current = survey.state.decision(subject, Channel(choice.channel))
    if current is not None:
        survey.append(
            DecisionSuperseded(
                actor=ANA, subject=subject, decision=current.id, by=proposed, reasoning="changed"
            )
        )
    survey.append(DecisionAccepted(actor=ANA, subject=subject, decision=proposed, reasoning="ok"))
    return proposed


def test_the_fixture_is_large_and_bare() -> None:
    assert len(FILES["shop-qa.yml"].splitlines()) >= 150
    assert "$.answers.*.text" in FILES["shop-qa.yml"]
    assert "$.answers[*].text" in FILES["shop-qa.yml"]


def test_a_hand_written_spec_renders_back_byte_for_byte(survey: Survey) -> None:
    assert _rendered(survey) == FILES
    assert drift(survey.state, FILES) == []


def test_a_path_written_two_ways_is_a_question_not_a_rule(tmp_path: Path) -> None:
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        events = drift(survey.state, FILES)
        answers = PathKey(PAYLOAD, "$.answers[*].text")
        assert all(
            event.subject != answers for event in events if isinstance(event, DecisionProposed)
        )
        asked = [
            event
            for event in events
            if isinstance(event, QuestionAsked) and event.subject == answers
        ]
        assert len(asked) == 1
        assert "'$.answers.*.text' and '$.answers[*].text'" in asked[0].question
        accept_all(survey, events)
        # The question stays open, and even once it is answered the column stays as written.
        survey.append(
            DecisionProposed(
                actor=MAPPER,
                subject=answers,
                choice=HandlingChoice(method=Method.HASH, rule=HashRule(hash=HashOptions())),
                reasoning="one rule",
            )
        )
        text = render(survey.state)[SpecName("shop-qa")].text(FILES["shop-qa.yml"])
        assert text == FILES["shop-qa.yml"]


def test_a_changed_decision_changes_only_its_own_lines(survey: Survey) -> None:
    email = ColumnKey(TableKey(("customers",)), ColumnName("email"))
    hashed = HandlingChoice(method=Method.HASH, rule=HashRule(hash=HashOptions()))
    seq = _decide(survey, email, hashed, "Hashed emails still join across tables.")
    rendered = _rendered(survey)
    assert rendered["shop-dev.yml"] == FILES["shop-dev.yml"]
    assert _changes(FILES["shop-qa.yml"], rendered["shop-qa.yml"]) == [
        f"+    # Hashed emails still join across tables. (decision {seq})",
        "-      faker: email",
        "-      unique: true",
        "+      hash: {}",
    ]


def test_a_new_path_goes_last_and_a_dropped_table_keeps_its_comment(survey: Survey) -> None:
    seq = _decide(
        survey,
        PathKey(REQUEST, "$.client.name"),
        HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.NAME)),
        "Buyers' names came with the new partner.",
    )
    _decide(
        survey,
        TableKey(("zz_misc",)),
        DispositionChoice(disposition=Disposition.KEEP),
        "It holds the shop's holiday calendar.",
    )
    after = _rendered(survey)["shop-qa.yml"]
    assert _changes(FILES["shop-qa.yml"], after) == [
        "-  - zz_misc",
        f"+        # Buyers' names came with the new partner. (decision {seq})",
        "+        $.client.name:",
        "+          faker: name",
    ]
    assert "  # A table nobody could explain.\n\n# Tables copied without rows." in after
