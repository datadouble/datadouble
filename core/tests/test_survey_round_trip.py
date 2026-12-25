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
    QuestionAnswered,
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
        "-    - zz_misc",
        f"+        # Buyers' names came with the new partner. (decision {seq})",
        "+        $.client.name:",
        "+          faker: name",
    ]
    assert "  # A table nobody could explain.\n\n# Tables copied without rows." in after


HASHED = HandlingChoice(method=Method.HASH, rule=HashRule(hash=HashOptions()))
ANSWERS = PathKey(PAYLOAD, "$.answers[*].text")


def test_a_path_beside_one_written_twice_renders(survey: Survey) -> None:
    seq = _decide(survey, PathKey(PAYLOAD, "$.buyer.email"), HASHED, "Hashes join the CRM.")
    assert _changes(FILES["shop-qa.yml"], _rendered(survey)["shop-qa.yml"]) == [
        f"+        # Hashes join the CRM. (decision {seq})",
        "-          faker: email",
        "+          hash: {}",
    ]


def test_deciding_a_path_written_twice_writes_it_once(survey: Survey) -> None:
    seq = _decide(survey, ANSWERS, HASHED, "Answers hold names.")
    after = _rendered(survey)["shop-qa.yml"]
    # The first spelling takes the decided rule, and the second goes.
    assert _changes(FILES["shop-qa.yml"], after) == [
        f"+        # Answers hold names. (decision {seq})",
        '-          "null": {}',
        "-        $.answers[*].text:",
        "-          scrub: [email, phone_number]",
        "+          hash: {}",
    ]
    assert "        # Every answer of every question: one rule says .*, the other [*].\n" in after
    # Decided since drift asked, the path written twice is no question any more.
    assert drift(survey.state, FILES) == []
    files = {**FILES, "shop-qa.yml": after}
    assert drift(survey.state, files) == []
    assert _rendered(survey)["shop-qa.yml"] == render(survey.state)[SpecName("shop-qa")].text(after)


def test_an_answer_alone_leaves_a_path_written_twice_as_written(survey: Survey) -> None:
    (question,) = [record for record in survey.state.open_questions() if record.subject == ANSWERS]
    survey.append(
        QuestionAnswered(actor=ANA, subject=ANSWERS, question=question.id, answer="Both, for now.")
    )
    assert _rendered(survey) == FILES
    # Nobody decided the path, so drift asks again.
    asked = [event.subject for event in drift(survey.state, FILES)]
    assert asked == [ANSWERS]


def test_a_table_that_goes_keeps_the_comments_inside_it(survey: Survey) -> None:
    for path in ("$.headers.cookie", "$.client.ip", "$.client.user_agent"):
        _decide(survey, PathKey(REQUEST, path), HandlingChoice(method=Method.KEEP_REAL), "Fine.")
    after = _rendered(survey)["shop-qa.yml"]
    assert "  order_events:\n" not in after
    assert "  # Each event carries the request that made it.\n" in after
    assert "    # Each event carries" not in after


SMALL = """\
# A spec with no seeds and no anonymize section.
name: shop-qa
sources:
  shop:
    engine: mysql
    connection:
      url:
        env: SHOP_MYSQL_URL
exclude:
  tables:
    # Logs.
    - audit_log
verify:
  pii_scan:
    allow:
      # The shop's own support address.
      support_agents.email:
        email: ['%']
"""


def test_a_spec_without_seeds_or_anonymize_gains_neither(tmp_path: Path) -> None:
    with Survey.create(tmp_path / EVENTS, SpecName("shop"), 1) as survey:
        survey.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        accept_all(survey, drift(survey.state, {"shop-qa.yml": SMALL}))
        assert render(survey.state)[SpecName("shop-qa")].text(SMALL) == SMALL
