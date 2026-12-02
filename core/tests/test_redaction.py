# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

from datadouble.redaction import Meaning, Redactor, explained, kinds, labelled

REDACT = Redactor(
    values=[r"entry '(?P<value>.*)' for", r"row \((?P<value>.*)\)"],
    names=[kinds("table key")],
    marks="'\"",
    raised=[r"\bRAISED\b"],
)


def test_values_are_hidden_and_names_kept() -> None:
    assert REDACT("entry 'it's' for key 'pk'") == "entry '…' for key 'pk'"
    assert REDACT("table \"orders\" and 'other'") == "table \"orders\" and '…'"


def test_values_stay_on_their_line() -> None:
    assert REDACT("row (1)\ntable 't' row (2)") == "row (…)\ntable 't' row (…)"
    assert REDACT("row (1\n2) and table 't'") == "row (…) and table 't'"


def test_quote_marks_inside_words_are_not_strings() -> None:
    assert REDACT("can't open 'O'Brien' now") == "can't open '…' now"
    assert (
        REDACT("isn't N'x' or _latin1'y' or my_col'z'") == "isn't N'…' or _latin1'…' or my_col'z'"
    )


def test_raised_messages_hide_names_too() -> None:
    assert REDACT("RAISED: table 'secret'") == "RAISED: table '…'"
    assert REDACT("table 'secret'", raised=True) == "table '…'"
    assert REDACT.raises("RAISED")
    assert not REDACT.raises("raised")


def test_without_names_every_string_is_hidden() -> None:
    assert Redactor(values=[], names=[], marks="'")("table 'x'") == "table '…'"


def test_meanings_label_and_explain_codes() -> None:
    deadlock = Meaning("two sessions waited for each other's locks", "ER_LOCK_DEADLOCK")
    plain = Meaning("the transaction log is full")
    assert labelled(1213, "Deadlock found", deadlock) == (
        "[1213 ER_LOCK_DEADLOCK] Deadlock found (two sessions waited for each other's locks)"
    )
    assert labelled(9002, "The log is full.", plain) == (
        "[9002] The log is full. (the transaction log is full)"
    )
    assert labelled(4000, "odd", None) == "[4000] odd"
    meanings = {1213: deadlock, 9002: plain}
    assert explained([4000, 1213, 9002], meanings) == (
        " (ER_LOCK_DEADLOCK: two sessions waited for each other's locks)"
    )
    assert explained([9002], meanings) == " (the transaction log is full)"
    assert explained([4000], meanings) == ""
