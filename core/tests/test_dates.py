# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Fake dates in the layout of the dates they replace."""

import datetime as dt

import pytest

from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import ColumnKind, Limit, LimitUnit
from datadouble.dates import laid_out
from datadouble.spec import FakerKind, FakerRule

KEY = b"k" * 32
FAKE = dt.date(1957, 11, 30)
BORN = FakerRule(faker=FakerKind.DATE_OF_BIRTH)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1990-02-25", "1957-11-30"),
        ("1990/02/25", "1957/11/30"),
        ("19900225", "19571130"),
        # Only the day can be over 12.
        ("25021990", "30111957"),
        ("02251990", "11301957"),
        ("25.02.1990", "30.11.1957"),
        ("02-25-1990", "11-30-1957"),
        ("25/02/90", "30/11/57"),
        # Either could be the day, so the fake is a date both ways.
        ("02031990", "06111957"),
        ("02/03/1990", "06/11/1957"),
        # As many digits as the value has.
        ("25/2/1990", "28/2/1957"),
        ("2/3/1990", "4/2/1957"),
        ("1990-2-3", "1957-2-1"),
        # Parts that aren't known stay so.
        ("00001990", "00001957"),
        ("19900000", "19570000"),
        ("00/02/1990", "00/11/1957"),
        ("1990", "1957"),
        (" 25021990  ", "30111957"),
        # No date, or none of these layouts.
        ("", "1957-11-30"),
        ("unknown", "1957-11-30"),
        ("12345678", "1957-11-30"),
        ("25/02-1990", "1957-11-30"),
        ("45/02/1990", "1957-11-30"),
        ("1 March 1990", "1957-11-30"),
        ("1990-02-25 00:00:00", "1957-11-30"),
        ("0990", "1957-11-30"),
    ],
)
def test_a_fake_takes_the_layout_of_the_date_it_replaces(value: str, expected: str) -> None:
    assert laid_out(value, FAKE) == expected


def test_every_fake_is_a_date_either_way_round() -> None:
    start = dt.date(1956, 1, 1)
    for number in range(366):
        fake = start + dt.timedelta(days=number)
        text = laid_out("02031990", fake)
        assert dt.datetime.strptime(text, "%d%m%Y").replace(tzinfo=dt.UTC)
        assert dt.datetime.strptime(text, "%m%d%Y").replace(tzinfo=dt.UTC)
        for value, layout in (("31/1/1990", "%d/%m/%Y"), ("1990-1-1", "%Y-%m-%d")):
            text = laid_out(value, fake)
            assert len(text) == len(value)
            assert dt.datetime.strptime(text, layout).replace(tzinfo=dt.UTC)


def test_a_date_of_birth_fits_a_column_its_values_fill() -> None:
    limit = Limit(size=8, unit=LimitUnit.UTF16_UNITS)
    values = [f"{day:02d}081957" for day in range(1, 29)]
    found = Anonymizer(KEY).replacements(BORN, ColumnKind.TEXT, values, unique=True, limit=limit)
    assert found.cut == 0
    assert all(len(fake) == 8 and fake.isdigit() for fake in found.values.values())
    assert len(set(found.values.values())) == len(values)


def test_a_date_that_does_not_fit_fails_instead_of_being_cut() -> None:
    limit = Limit(size=8, unit=LimitUnit.UTF16_UNITS)
    with pytest.raises(
        AnonymizeError,
        match="a fake date is 10 UTF-16 code units long, more than the 8 UTF-16 code units the"
        " column holds, and a date cut short is not a date",
    ):
        Anonymizer(KEY).replacements(BORN, ColumnKind.TEXT, ["unknown"], unique=False, limit=limit)


def test_date_columns_still_get_iso_dates() -> None:
    fake = Anonymizer(KEY).fake(FakerKind.DATE_OF_BIRTH, "1990-02-25")
    assert dt.date.fromisoformat(fake).isoformat() == fake
