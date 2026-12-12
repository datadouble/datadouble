# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A judge's synthetic example is checked against the values sampled for its subject."""

from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest
from test_survey_inquiries import (
    CONTACT_EMAIL,
    EMAIL,
    NAME,
    PEOPLE,
    PHONES,
    FakeJudge,
    contact,
    inside,
)

from datadouble.classify import Brief, Judged, Row
from datadouble.survey import inquiries
from datadouble.survey.examples import too_close
from datadouble.survey.inquiries import InquiryError, example

SAMPLED = ["Zebediah Quarrington", "Philippa  Vantongeren", "zeb.q@quarrington-mail.net"]


@pytest.mark.parametrize(
    ("kind", "written", "close"),
    [
        # Every kind: a sampled value, whatever its case and spacing, never leaves.
        (Judged.FREE_TEXT, "philippa vantongeren", True),
        (Judged.ADDRESS, " ZEB.Q@quarrington-mail.net ", True),
        (Judged.FREE_TEXT, "Philippa Vantongeron", False),
        # Names: a value a few edits away is a copy too.
        (Judged.PERSON, "Philippa Vantongeron", True),
        (Judged.PERSON, "Zebedia Quaringtone", True),
        (Judged.PERSON, "Jordan Example", False),
        (Judged.PERSON, "Zebediah Smith", False),
        # Emails: an address at a sampled domain is too close, unless the domain is reserved.
        (Judged.EMAIL, "someone.else@quarrington-mail.net", True),
        (Judged.EMAIL, "someone.else@Quarrington-Mail.NET.", True),
        (Judged.EMAIL, "jordan@example.com", False),
        (Judged.EMAIL, "jordan@mail.example.org", False),
        (Judged.EMAIL, "jordan@crm.test", False),
        (Judged.EMAIL, "not an address", False),
        (Judged.EMAIL, "@quarrington-mail.net", False),
    ],
)
def test_each_kind_has_its_rule(kind: Judged, written: str, close: bool) -> None:
    assert too_close(kind, written, SAMPLED) is close


def test_a_reserved_domain_passes_even_when_the_sample_uses_it() -> None:
    assert not too_close(Judged.EMAIL, "jordan@example.com", ["ana@example.com"])


@pytest.mark.parametrize(
    ("kind", "written", "close"),
    [
        # Ten digits share a run of six with a sampled number: more than half of them.
        (Judged.PHONE_NUMBER, "(415) 867-0000", True),
        (Judged.PHONE_NUMBER, "+1 415-867-5309", True),
        # A run of five of ten, the area code and a little more, is not a copy.
        (Judged.PHONE_NUMBER, "(415) 865-0100", False),
        (Judged.PHONE_NUMBER, "(555) 010-0199", False),
        (Judged.NATIONAL_ID, "123-45-6789", True),
        (Judged.NATIONAL_ID, "900-55-0101", False),
        (Judged.PAYMENT_CARD, "4111 1111 1111 1111", False),
        (Judged.PAYMENT_CARD, "4929 1234 5678 9012", True),
        # Fewer than four digits: only the exact rule applies.
        (Judged.NATIONAL_ID, "A-12", False),
    ],
)
def test_numbers_are_compared_by_their_digits(kind: Judged, written: str, close: bool) -> None:
    sampled = ["(415) 867-5309", "123-45-6780", "4929-1234-5678-0000", "x12"]
    assert too_close(kind, written, sampled) is close


def test_long_values_far_apart_in_length_are_not_compared_letter_by_letter() -> None:
    assert not too_close(Judged.PERSON, "Al", ["A" * 50])
    assert not too_close(Judged.PERSON, "Abcdefgh", ["Zyxwvuts"])


def test_nothing_sampled_lets_any_example_pass() -> None:
    assert not too_close(Judged.PERSON, "Zebediah Quarrington", [])


@dataclass
class Scripted(FakeJudge):
    """A judge that writes each of ``script`` in turn."""

    script: list[str | None] = field(default_factory=list[str | None])

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        super().example(brief, rows, column, path, kind)
        return self.script.pop(0)


def test_an_example_too_close_is_dropped_and_asked_again() -> None:
    first, last = PEOPLE[0]
    judge = Scripted(script=[f"{first} {last}", f"{first} {last}s", "Jordan Example"])
    found = example(inside(judge=judge), NAME, Judged.PERSON)
    assert found.fact is not None
    assert found.fact.example == "Jordan Example"
    # The fact counts what was compared and dropped, never what.
    assert (found.fact.checked, found.fact.rejected, found.rejected) == (len(PEOPLE), 2, 2)
    assert len(judge.briefs) == 3


def test_an_example_at_a_sampled_domain_is_dropped_for_a_path_too() -> None:
    sampled = contact(0)["email"]
    assert sampled is not None
    judge = Scripted(script=[f"other@{sampled.partition('@')[2]}", "other@example.com"])
    found = example(inside(judge=judge), CONTACT_EMAIL, Judged.EMAIL)
    assert found.fact is not None
    assert (found.fact.example, found.fact.rejected) == ("other@example.com", 1)
    assert found.fact.checked == len(PEOPLE)


def test_array_leaves_are_compared_as_text() -> None:
    judge = Scripted(script=["(415) 867-5300", "(555) 010-0100"])
    found = example(inside(judge=judge), PHONES, Judged.PHONE_NUMBER)
    assert found.fact is not None
    assert found.fact.rejected == 1


def test_every_example_too_close_fails_the_inquiry_with_counts_only() -> None:
    first, last = PEOPLE[1]
    judge = Scripted(script=[f"{first} {last}"] * inquiries.EXAMPLE_TRIES)
    with pytest.raises(InquiryError) as raised:
        example(inside(judge=judge), NAME, Judged.PERSON)
    said = str(raised.value)
    assert said == (
        f"the judge wrote 3 examples of crm.contacts.name, and each was too close to one of"
        f" the {len(PEOPLE)} values sampled from it, so none was kept"
    )
    assert first not in said
    assert last not in said


def test_an_unreadable_answer_after_a_drop_keeps_the_count() -> None:
    sampled = contact(2)["email"]
    judge = Scripted(script=[sampled, None])
    found = example(inside(judge=judge), EMAIL, Judged.EMAIL)
    assert (found.fact, found.rejected) == (None, 1)
