# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Reading SQL a person wrote: statements, the columns they write, constants and uses."""

import pytest

from datadouble.survey import sql
from datadouble.survey.model import CodeUse
from datadouble.survey.sql import Constant, Reference, Written


def one(text: str, dialect: str | None = "postgres") -> sql.Statement:
    found = sql.statements(text, dialect)
    assert found is not None
    (statement,) = found
    return statement


def test_a_script_splits_at_its_semicolons_but_not_inside_a_body() -> None:
    found = sql.statements(
        "UPDATE a SET x = 1;\n-- a note\nDO $$ BEGIN EXECUTE 'UPDATE b SET y = 2'; END $$;\n"
        "CALL tidy();",
        "postgres",
    )
    assert found is not None
    assert [(item.text, item.line) for item in found] == [
        ("UPDATE a SET x = 1", 1),
        ("DO $$ BEGIN EXECUTE 'UPDATE b SET y = 2'; END $$", 3),
        ("CALL tidy()", 4),
    ]
    # What the parser reads only as a command, it can't tell anything about.
    assert [item.tree is None for item in found] == [False, True, True]


def test_what_cant_be_read_says_so() -> None:
    assert sql.statements("SELECT 'never closed", None) is None
    assert one("SELECT FROM WHERE").tree is None
    # A function the parser doesn't know may write anything.
    assert one("SELECT anonymize_everything()").tree is None


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("UPDATE contacts SET email = NULL", (Written(("contacts",), "email"),)),
        (
            (
                "UPDATE crm.orders o SET shipping = a.masked, o.notes = '' FROM addresses a"
                " WHERE a.id = o.address_id"
            ),
            (Written(("crm", "orders"), "shipping"), Written(("crm", "orders"), "notes")),
        ),
        ("INSERT INTO accounts (login) VALUES ('test')", ()),
        ("DELETE FROM sessions", ()),
        ("CREATE INDEX contacts_email ON contacts (email)", ()),
        ("INSERT INTO a (x) VALUES (1) ON CONFLICT (x) DO UPDATE SET y = 2", None),
        ("MERGE INTO a USING b ON a.id = b.id WHEN MATCHED THEN UPDATE SET x = b.x", None),
        ("UPDATE a SET (x, y) = (1, 2)", None),
        ("UPDATE a SET b.x = 1", None),
        ("CALL tidy()", None),
    ],
)
def test_the_columns_a_statement_rewrites(text: str, written: tuple[Written, ...] | None) -> None:
    assert sql.writes(one(text).tree) == written


def test_an_update_of_one_table_through_a_join_names_each_table_it_writes() -> None:
    statement = one("UPDATE a JOIN b ON a.id = b.id SET a.x = 1, b.y = 2", "mysql")
    assert sql.writes(statement.tree) == (Written(("a",), "x"), Written(("b",), "y"))
    assert sql.constant(statement.tree, "mysql") is None


@pytest.mark.parametrize(
    ("text", "constant"),
    [
        (
            "UPDATE survey_responses SET referrer = 'masked'",
            Constant(("survey_responses",), "referrer", "masked", "'masked'", None),
        ),
        (
            "UPDATE crm.contacts c SET c.status = 'active' WHERE c.kind = 2",
            Constant(("crm", "contacts"), "status", "active", "'active'", "c.kind = 2"),
        ),
        ("UPDATE t SET a = 3", Constant(("t",), "a", 3, "3", None)),
        ("UPDATE t SET a = 2.5", Constant(("t",), "a", 2.5, "2.5", None)),
        ("UPDATE t SET a = -4", Constant(("t",), "a", -4, "-4", None)),
        ("UPDATE t SET a = TRUE", Constant(("t",), "a", value=True, literal="TRUE", where=None)),
        ("UPDATE t SET a = NULL", Constant(("t",), "a", None, "NULL", None)),
        ("UPDATE t SET a = b", None),
        ("UPDATE t SET a = -b", None),
        ("UPDATE t SET a = 1, b = 2", None),
        ("UPDATE t SET a = 1 FROM u WHERE u.id = t.id", None),
        ("UPDATE t SET a = 1 RETURNING a", None),
        ("UPDATE t SET other.a = 1", None),
        ("UPDATE t SET (a, b) = (1, 2)", None),
        ("DELETE FROM t", None),
    ],
)
def test_a_constant_update_is_a_rule_written_as_sql(text: str, constant: Constant | None) -> None:
    assert sql.constant(one(text).tree, "postgres") == constant


def test_what_a_query_uses_and_how() -> None:
    statement = one(
        "WITH recent AS (SELECT note FROM orders) SELECT c.name, o.total, r.note"
        " FROM crm.contacts c JOIN orders o ON o.contact_id = c.id JOIN recent r ON TRUE"
        " WHERE c.email = ? AND unknown.x = 1 ORDER BY o.at"
    )
    assert statement.tree is not None
    contacts, orders = ("crm", "contacts"), ("orders",)
    assert sql.uses(statement.tree) == [
        Reference((contacts,), None, CodeUse.READ),
        Reference((orders,), None, CodeUse.READ),
        Reference((contacts,), "name", CodeUse.READ),
        Reference((orders,), "total", CodeUse.READ),
        Reference((orders,), "contact_id", CodeUse.JOIN),
        Reference((contacts,), "id", CodeUse.JOIN),
        Reference((orders,), "at", CodeUse.READ),
        Reference((contacts,), "email", CodeUse.FILTER),
        # A column the statement doesn't qualify may be in any table it reads.
        Reference((contacts, orders), "note", CodeUse.READ),
    ]


def test_what_writes_use() -> None:
    contacts = ("contacts",)
    inserted = one("INSERT INTO contacts (name, email) SELECT n, e FROM staging", None)
    assert inserted.tree is not None
    assert sql.uses(inserted.tree) == [
        Reference((contacts,), None, CodeUse.WRITE),
        Reference((("staging",),), None, CodeUse.READ),
        Reference((contacts, ("staging",)), "n", CodeUse.READ),
        Reference((contacts, ("staging",)), "e", CodeUse.READ),
        Reference((contacts,), "name", CodeUse.WRITE),
        Reference((contacts,), "email", CodeUse.WRITE),
    ]
    updated = one("UPDATE contacts SET email = lower(email) WHERE id = 3", None)
    assert updated.tree is not None
    assert sql.uses(updated.tree) == [
        Reference((contacts,), None, CodeUse.WRITE),
        Reference((contacts,), "email", CodeUse.WRITE),
        Reference((contacts,), "email", CodeUse.READ),
        Reference((contacts,), "id", CodeUse.FILTER),
    ]
    deleted = one("DELETE FROM sessions USING contacts WHERE sessions.owner = contacts.id", None)
    assert deleted.tree is not None
    assert Reference((("sessions",),), None, CodeUse.WRITE) in sql.uses(deleted.tree)
    star = one("SELECT *, c.* FROM contacts c", None)
    assert star.tree is not None
    assert sql.uses(star.tree) == [Reference((contacts,), None, CodeUse.READ)]
