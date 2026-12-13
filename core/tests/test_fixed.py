# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import pytest

from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.catalog import Column, ColumnKind
from datadouble.fixed import FIXABLE, FixedValueError, stored, unstorable
from datadouble.names import ColumnName
from datadouble.spec import FixedRule, FixedValue


def column(kind: ColumnKind, type_name: str = "t") -> Column:
    return Column(name=ColumnName("c"), type=type_name, kind=kind, nullable=True)


@pytest.mark.parametrize(
    ("value", "kind", "text"),
    [
        ("192.0.2.1", ColumnKind.TEXT, "192.0.2.1"),
        (True, ColumnKind.TEXT, "true"),
        (8080, ColumnKind.TEXT, "8080"),
        (-5, ColumnKind.INTEGER, "-5"),
        (12.5, ColumnKind.DECIMAL, "12.5"),
        ("12.50", ColumnKind.DECIMAL, "12.50"),
        (7, ColumnKind.DECIMAL, "7"),
        (1e-7, ColumnKind.FLOAT, "0.0000001"),
        (True, ColumnKind.BOOLEAN, "1"),
        (False, ColumnKind.BOOLEAN, "0"),
        ("2001-02-03", ColumnKind.DATE, "2001-02-03"),
        ("20010203", ColumnKind.DATE, "2001-02-03"),
        ("2001-02-03T04:05:06", ColumnKind.TIMESTAMP, "2001-02-03 04:05:06"),
        ("2001-02-03 04:05:06.5", ColumnKind.TIMESTAMP, "2001-02-03 04:05:06.500000"),
        ("2001-02-03", ColumnKind.TIMESTAMP, "2001-02-03 00:00:00"),
    ],
)
def test_a_fixed_value_is_stored_as_one_text_per_kind(
    value: FixedValue, kind: ColumnKind, text: str
) -> None:
    assert stored(value, kind) == text
    assert unstorable(column(kind), value) is None


@pytest.mark.parametrize(
    ("value", "kind", "problem"),
    [
        ("zero", ColumnKind.INTEGER, "is an integer column, and the fixed value isn't an integer"),
        (True, ColumnKind.INTEGER, "is an integer column, and the fixed value isn't an integer"),
        (
            2**63,
            ColumnKind.INTEGER,
            "is an integer column, and the fixed value is out of its range",
        ),
        ("many", ColumnKind.DECIMAL, "is a decimal column, and the fixed value isn't a number"),
        ("NaN", ColumnKind.FLOAT, "is a float column, and the fixed value isn't a number"),
        (False, ColumnKind.FLOAT, "is a float column, and the fixed value isn't a number"),
        (None, ColumnKind.FLOAT, "is a float column, and the fixed value isn't a number"),
        ("yes", ColumnKind.BOOLEAN, "is a boolean column, and the fixed value isn't true or false"),
        (
            "03/02/2001",
            ColumnKind.DATE,
            "is a date column, and the fixed value isn't a date such as 2001-02-03",
        ),
        (20010203, ColumnKind.DATE, "is a date column, and the fixed value isn't a date such as"),
        (
            "noon",
            ColumnKind.TIMESTAMP,
            "is a timestamp column, and the fixed value isn't a date and time such as",
        ),
        (0, ColumnKind.TIMESTAMP, "is a timestamp column, and the fixed value isn't a date"),
        (
            "2001-02-03 04:05:06+02:00",
            ColumnKind.TIMESTAMP,
            "is a timestamp column, and the fixed value has a time zone",
        ),
        ("x", ColumnKind.JSON, "is a json column; a fixed value needs boolean, date, decimal"),
    ],
)
def test_a_kind_refuses_values_it_cannot_store(
    value: FixedValue, kind: ColumnKind, problem: str
) -> None:
    with pytest.raises(FixedValueError) as caught:
        stored(value, kind)
    assert str(caught.value).startswith(problem)
    assert unstorable(column(kind), value) == str(caught.value)


@pytest.mark.parametrize(
    ("value", "type_name", "problem"),
    [
        ("12.5", "numeric(10,2)", None),
        ("12.50", "numeric(10,1)", None),
        (1200, "NUMBER(4,-2)", None),
        (99999999, "numeric", None),
        (
            "1.234",
            "numeric(10,2)",
            "is a numeric(10,2) column, which holds 2 decimal places, and the fixed value has 3",
        ),
        (
            1000,
            "decimal(5, 2)",
            "is a decimal(5, 2) column, which holds 3 digits before the point",
        ),
        ("0.5", "NUMBER(1)", "is a NUMBER(1) column, which holds 0 decimal places"),
        (-0.5, "numeric(1,1)", None),
    ],
)
def test_a_decimal_must_fit_its_precision_and_scale(
    value: FixedValue, type_name: str, problem: str | None
) -> None:
    found = unstorable(column(ColumnKind.DECIMAL, type_name), value)
    assert found == problem if problem is None else (found or "").startswith(problem)


def test_an_oracle_date_holds_whole_seconds() -> None:
    oracle_date = column(ColumnKind.TIMESTAMP, "DATE")
    assert unstorable(oracle_date, "2001-02-03 04:05:06") is None
    assert unstorable(oracle_date, "2001-02-03 04:05:06.5") == (
        "is a DATE column, which holds whole seconds, and the fixed value has a fraction of one"
    )
    assert unstorable(column(ColumnKind.TIMESTAMP, "timestamp"), "2001-02-03 04:05:06.5") is None


def test_the_anonymizer_writes_the_kind_s_text() -> None:
    anonymizer = Anonymizer(b"k" * 32)
    when = FixedRule(fixed="2001-02-03T04:05:06")
    found = anonymizer.replacements(
        when, ColumnKind.TIMESTAMP, ["2020-01-01 00:00:00"], unique=False, limit=None
    )
    assert found.values == {"2020-01-01 00:00:00": "2001-02-03 04:05:06"}
    flag = anonymizer.replacements(
        FixedRule(fixed=True), ColumnKind.BOOLEAN, ["0", "1"], unique=False, limit=None
    )
    assert flag.values == {"0": "1", "1": "1"}
    with pytest.raises(AnonymizeError, match="the column is a date column"):
        anonymizer.replacements(
            FixedRule(fixed=5), ColumnKind.DATE, ["2020-01-01"], unique=False, limit=None
        )
    assert ColumnKind.JSON not in FIXABLE
