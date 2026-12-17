# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A pipeline's hooks in a refine session: listed, checked, read by the judge, made rules."""

import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from test_survey_adopt import CUSTOMERS, FIXTURES, NAMES, options
from test_survey_serve import get, items, served
from test_survey_session import ANA, MAPPER

from datadouble.classify import ClassifyError
from datadouble.names import ColumnName, SpecName
from datadouble.spec import ExpressionRule, FixedRule, NullOptions, NullRule
from datadouble.survey import sql
from datadouble.survey.hooks import (
    AFTER_TRANSFORM,
    BEFORE_LOAD,
    HookCheck,
    HookEntry,
    constant_choice,
    read_hooks,
    suspects,
)
from datadouble.survey.keys import ColumnKey, TableKey
from datadouble.survey.model import (
    Channel,
    Choice,
    DecisionProposed,
    DecisionStatus,
    HandlingChoice,
    HookEvidence,
    Method,
)
from datadouble.survey.render import render, without_statement
from datadouble.survey.serve import AsOwner, application
from datadouble.survey.session import (
    Amend,
    Caller,
    Choose,
    Note,
    Propose,
    Reading,
    ReadingKey,
    Refine,
    Supersede,
)
from datadouble.survey.state import RefusedError

DISPLAY_NAME = ColumnKey(CUSTOMERS, ColumnName("display_name"))
EMAIL = ColumnKey(CUSTOMERS, ColumnName("email"))
OWNER = Caller(ANA.actor.model_copy(update={"id": "ana"}))

HOOKS = """\
hooks:
  before_load:
    - name: extensions
      sql: CREATE EXTENSION IF NOT EXISTS pgcrypto
  after_transform:
    - name: blank names
      sql: |
        UPDATE customers SET display_name = NULL;
        UPDATE customers SET role = 'member' WHERE role = 'admin';
        UPDATE customers SET notes = '';
      rewrites: [customers.display_name, customers.role, customers.notes]
    - sql: UPDATE customers SET email = concat(id, '@example.com')
      rewrites: [customers.email, customers.phone]
    - sql: CALL scrub_addresses()
      rewrites: [addresses.street]
    - sql: UPDATE customers c SET c.login = 'x', c.notes = NULL
"""


HOOKS_ON_NOTHING = """
hooks:
  after_transform:
    - sql: UPDATE nowhere SET a = 1
"""


def columns(table: sql.Name, column: str) -> ColumnKey | None:
    return ColumnKey(TableKey(table[-1:]), ColumnName(column)) if table[-1] != "nowhere" else None


def entry(entries: Sequence[HookEntry], stage: str, number: int) -> HookEntry:
    return next(item for item in entries if item.stage == stage and item.number == number)


# Reading and checking


def test_each_hook_is_listed_in_the_order_it_runs_and_checked() -> None:
    files = {"shop-qa.yml": HOOKS, "shop-broken.yml": "- not a mapping\n"}
    found = read_hooks(files, "postgres", columns)
    assert [(item.stage, item.number, item.name) for item in found] == [
        (BEFORE_LOAD, 1, "extensions"),
        (AFTER_TRANSFORM, 1, "blank names"),
        (AFTER_TRANSFORM, 2, None),
        (AFTER_TRANSFORM, 3, None),
        (AFTER_TRANSFORM, 4, None),
    ]
    # A hook that runs before any row is copied rewrites none.
    assert entry(found, BEFORE_LOAD, 1).check is None
    blank = entry(found, AFTER_TRANSFORM, 1)
    assert blank.check is HookCheck.MATCHES
    assert blank.writes == ("customers.display_name", "customers.role", "customers.notes")
    assert [(proposal.column, proposal.choice.method) for proposal in blank.proposals] == [
        (DISPLAY_NAME, Method.NULL),
        (ColumnKey(CUSTOMERS, ColumnName("role")), Method.EXPRESSION),
        (ColumnKey(CUSTOMERS, ColumnName("notes")), Method.FIXED),
    ]
    email = entry(found, AFTER_TRANSFORM, 2)
    assert email.check is HookCheck.MATCHES
    assert email.unwritten == ("customers.phone",)
    assert email.proposals == ()
    called = entry(found, AFTER_TRANSFORM, 3)
    assert called.check is HookCheck.UNANALYZED
    assert called.unanalyzed == ("CALL scrub_addresses()",)
    # What can't be read can't be said to be unwritten.
    assert called.unwritten == ()
    undeclared = entry(found, AFTER_TRANSFORM, 4)
    assert undeclared.check is HookCheck.WRITES_UNDECLARED
    assert undeclared.undeclared == ("customers.login", "customers.notes")


def test_a_hook_that_cant_be_read_at_all_or_isnt_a_hook() -> None:
    text = """\
hooks:
  after_transform:
    - sql: "SELECT 'never closed"
    - rewrites: [a.b]
    - sql: UPDATE nowhere SET a = 1
      rewrites: [other.nowhere.a]
"""
    unread, nowhere = read_hooks({"shop-qa.yml": text}, None, columns)
    assert (unread.check, unread.unanalyzed) == (HookCheck.UNANALYZED, ("SELECT 'never closed",))
    # A table the survey doesn't have gets no proposal.
    assert (nowhere.number, nowhere.check, nowhere.proposals) == (3, HookCheck.MATCHES, ())


@pytest.mark.parametrize(
    ("constant", "choice"),
    [
        (
            sql.Constant(("t",), "c", None, "NULL", None),
            HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions())),
        ),
        (
            sql.Constant(("t",), "c", "masked", "'masked'", None),
            HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed="masked")),
        ),
        (
            sql.Constant(("t",), "c", 0, "0", None),
            HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed=0)),
        ),
        (
            sql.Constant(("t",), "c", "x", "'x'", "kind = 2"),
            HandlingChoice(
                method=Method.EXPRESSION, rule=ExpressionRule(expression="'x'"), where="kind = 2"
            ),
        ),
        (
            sql.Constant(("t",), "c", None, "NULL", "kind = 2"),
            HandlingChoice(
                method=Method.EXPRESSION, rule=ExpressionRule(expression="NULL"), where="kind = 2"
            ),
        ),
    ],
)
def test_a_constant_becomes_the_rule_that_sets_it(
    constant: sql.Constant, choice: HandlingChoice
) -> None:
    # NULL everywhere is the null rule, another value everywhere a fixed one, and a value for
    # some rows an expression with the statement's condition.
    assert constant_choice(constant) == choice


def test_the_judge_is_asked_about_tables_a_hook_names() -> None:
    tables = [TableKey(("crm", "contacts")), TableKey(("crm", "orders"))]
    assert suspects("CALL tidy('x'); EXEC scrub ORDERS", tables) == [tables[1]]


# Taking a statement out of its hook


@pytest.mark.parametrize(
    ("script", "statement", "left"),
    [
        (
            "UPDATE a SET x = 1;\nUPDATE b SET y = 2;\n",
            "UPDATE a SET x = 1",
            "UPDATE b SET y = 2;\n",
        ),
        ("UPDATE a SET x = 1 ;", "UPDATE a SET x = 1", None),
        ("-- why\nUPDATE a SET x = 1;\n/* done */\n", "UPDATE a SET x = 1", None),
        ("UPDATE b SET y = 2", "UPDATE a SET x = 1", "UPDATE b SET y = 2"),
    ],
)
def test_a_replaced_statement_goes_and_so_does_an_empty_hook(
    script: str, statement: str, left: str | None
) -> None:
    assert without_statement(script, statement) == left


# In a session


@pytest.fixture
def specs(tmp_path: Path) -> Path:
    directory = tmp_path / "specs"
    directory.mkdir()
    for name in NAMES:
        shutil.copyfile(FIXTURES / name, directory / name)
    qa = directory / "shop-qa.yml"
    qa.write_text(
        qa.read_text(encoding="utf-8").replace(
            '    - sql: "UPDATE customers SET display_name = NULL"\n',
            '    - sql: "UPDATE customers SET display_name = NULL"\n'
            "    - name: tidy\n"
            "      sql: |\n"
            "        UPDATE customers SET role = 'member' WHERE role = 'admin';\n"
            "        CALL tidy_customers();\n"
            "      rewrites: [customers.role]\n",
        ),
        encoding="utf-8",
    )
    dev = directory / "shop-dev.yml"
    dev.write_text(
        dev.read_text(encoding="utf-8") + HOOKS_ON_NOTHING,
        encoding="utf-8",
    )
    return directory


@pytest.fixture
def refine(tmp_path: Path, specs: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", options(specs), None)
    yield started
    started.stop()


def rendered(refine: Refine) -> str:
    """shop-qa.yml as the session would write it."""
    text = (refine.directory.parent / "specs" / "shop-qa.yml").read_text(encoding="utf-8")
    return render(refine.state)[SpecName("shop-qa")].text(text)


def proposals(refine: Refine) -> list[DecisionProposed]:
    return [
        event
        for event in refine.survey.events
        if isinstance(event, DecisionProposed) and event.actor.id == "session/refine"
    ]


def test_a_session_proposes_each_constant_update_as_a_rule_once(
    refine: Refine, tmp_path: Path, specs: Path
) -> None:
    found = proposals(refine)
    assert [(event.subject, event.choice.channel) for event in found] == [
        (DISPLAY_NAME, "handling"),
        (ColumnKey(CUSTOMERS, ColumnName("role")), "handling"),
    ]
    assert found[1].evidence == (
        HookEvidence(hook="UPDATE customers SET role = 'member' WHERE role = 'admin'"),
    )
    assert "hook 2 (tidy) of shop-qa.yml only sets role to one value" in str(found[1].reasoning)
    refine.reject(OWNER, found[1].seq, Note(reasoning="keep it a hook", if_version=found[1].seq))
    refine.stop()
    again = Refine.start(tmp_path / "state", options(specs), None)
    try:
        # Nothing is proposed twice, even after a person turned it down.
        assert len(proposals(again)) == 2
        assert [(item.file, item.check) for item in again.hooks] == [
            ("shop-dev.yml", HookCheck.WRITES_UNDECLARED),
            ("shop-qa.yml", HookCheck.WRITES_UNDECLARED),
            ("shop-qa.yml", HookCheck.UNANALYZED),
        ]
    finally:
        again.stop()


def accept(refine: Refine, proposal: DecisionProposed) -> None:
    """Accept a proposal in place of the decision the spec held for its column."""
    held = refine.state.current[(proposal.subject, Channel.HANDLING)]
    refine.supersede(
        OWNER,
        held,
        Supersede(
            by=proposal.seq, reasoning="a rule says it", if_version=refine.version(proposal.subject)
        ),
    )
    refine.accept(
        OWNER,
        proposal.seq,
        Note(reasoning="a rule says it", if_version=refine.version(proposal.subject)),
    )


def test_accepting_the_rule_takes_the_statement_out_of_its_hook(refine: Refine) -> None:
    before = rendered(refine)
    # Until a person accepts a rule, every hook renders as written.
    assert "CALL tidy_customers();" in before
    assert "UPDATE customers SET display_name = NULL" in before
    display, role = proposals(refine)
    accept(refine, display)
    text = rendered(refine)
    # The hook that held only the statement goes; the other hook stays as written.
    assert "UPDATE customers SET display_name = NULL" not in text
    assert "UPDATE customers SET role = 'member' WHERE role = 'admin';" in text
    accept(refine, role)
    hooks = rendered(refine).split("\nhooks:\n")[1].split("\nverify:")[0]
    # A file whose hooks hold no replaced statement keeps them as written.
    dev = (refine.directory.parent / "specs" / "shop-dev.yml").read_text(encoding="utf-8")
    assert render(refine.state)[SpecName("shop-dev")].text(dev) == dev
    assert "role = 'admin'" not in hooks
    # The hook's script is written again as a literal block, as people write SQL.
    assert "- name: tidy\n      sql: |\n        CALL tidy_customers();\n" in hooks
    # Superseding the rule puts the statement back, while the file still holds it.
    refine.supersede(
        OWNER, display.seq, Supersede(reasoning="undo", if_version=refine.version(DISPLAY_NAME))
    )
    assert "UPDATE customers SET display_name = NULL" in rendered(refine)


STATEMENT = "UPDATE customers SET display_name = NULL"


def give(refine: Refine, choice: Choice, *evidence: HookEvidence) -> None:
    """Give display_name ``choice`` as a person's change, citing ``evidence``."""
    refine.choose(
        OWNER,
        Choose(
            subject=DISPLAY_NAME,
            choice=choice,
            evidence=evidence,
            reasoning="nobody needs it",
            if_version=refine.version(DISPLAY_NAME),
        ),
    )


def states(refine: Refine) -> list[object]:
    with served(application(refine, AsOwner(refine))) as client:
        hooks = items(get(client, "/hooks")["hooks"])
        return [proposal["state"] for hook in hooks for proposal in items(hook["proposals"])]


def test_saving_the_rule_a_hook_statement_s_proposal_gives_replaces_the_statement(
    refine: Refine,
) -> None:
    display, _ = proposals(refine)
    assert states(refine) == ["open", "open"]
    give(refine, display.choice)
    current = refine.state.decision(DISPLAY_NAME, Channel.HANDLING)
    assert current is not None
    assert current.evidence == (HookEvidence(hook=STATEMENT),)
    assert STATEMENT not in rendered(refine)
    # The proposal is closed, as the same decision.
    assert refine.state.decisions[display.seq].status is DecisionStatus.REJECTED
    assert states(refine) == ["replaced", "open"]


def test_a_rule_replaces_a_statement_whose_proposal_was_turned_down(refine: Refine) -> None:
    display, _ = proposals(refine)
    refine.reject(
        OWNER, display.seq, Note(reasoning="later", if_version=refine.version(DISPLAY_NAME))
    )
    assert states(refine) == ["kept", "open"]
    give(refine, display.choice)
    # Saved without the statement, the rule leaves the hook as it is.
    assert STATEMENT in rendered(refine)
    with pytest.raises(RefusedError, match="no hook statement gives"):
        give(refine, display.choice, HookEvidence(hook="UPDATE customers SET role = 'x'"))
    # Saving it again, citing the statement, records that the rule replaces it.
    give(refine, display.choice, HookEvidence(hook=STATEMENT))
    assert STATEMENT not in rendered(refine)
    assert states(refine) == ["replaced", "open"]
    with pytest.raises(RefusedError, match="already gives"):
        give(refine, display.choice, HookEvidence(hook=STATEMENT))


def test_a_value_for_every_row_becomes_a_fixed_rule(tmp_path: Path, specs: Path) -> None:
    qa = specs / "shop-qa.yml"
    qa.write_text(
        qa.read_text(encoding="utf-8").replace(
            "SET display_name = NULL", "SET display_name = 'hidden'"
        ),
        encoding="utf-8",
    )
    started = Refine.start(tmp_path / "fixed", options(specs), None)
    try:
        display = proposals(started)[0]
        assert display.choice == HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed="hidden"))
        accept(started, display)
        text = render(started.state)[SpecName("shop-qa")].text(qa.read_text(encoding="utf-8"))
        assert "display_name = 'hidden'" not in text
        assert "fixed: hidden" in text
    finally:
        started.stop()


def test_hook_evidence_must_be_a_constant_update_of_the_subject(refine: Refine) -> None:
    statement = "UPDATE customers SET display_name = NULL"
    choice = HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions()))
    for subject, hook in ((EMAIL, statement), (DISPLAY_NAME, "CALL tidy_customers()")):
        with pytest.raises(RefusedError, match="must be a statement of one of the spec files"):
            refine.propose(
                MAPPER,
                Propose(
                    subject=subject,
                    choice=choice,
                    evidence=(HookEvidence(hook=hook),),
                    reasoning="r",
                    if_version=refine.version(subject),
                ),
            )
    display, _ = proposals(refine)
    with pytest.raises(RefusedError, match="must be a statement"):
        refine.amend(
            MAPPER,
            display.seq,
            Amend(
                choice=choice,
                evidence=(HookEvidence(hook="UPDATE x SET y = 1"),),
                reasoning="r",
                if_version=refine.version(DISPLAY_NAME),
            ),
        )
    amended = refine.amend(
        MAPPER,
        display.seq,
        Amend(
            choice=choice,
            evidence=(HookEvidence(hook=statement),),
            reasoning="null is clearer",
            if_version=refine.version(DISPLAY_NAME),
        ),
    )
    assert amended.event.type == "decision.amended"


class Reader:
    """A judge that reads hooks: it names what it is told, or fails."""

    def __init__(self, answer: tuple[str, ...] | Exception | None) -> None:
        self.answer = answer
        self.asked: list[tuple[str, tuple[str, ...]]] = []

    def hook_writes(self, sql: str, columns: Sequence[str]) -> tuple[str, ...] | None:
        self.asked.append((sql, tuple(columns)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_the_judge_reads_what_the_parser_couldnt(refine: Refine) -> None:
    reader = Reader(("customers.role", "customers.nothing"))
    refine.read_hooks(reader, "judge-model")
    ((sql_text, asked),) = reader.asked
    assert "CALL tidy_customers();" in sql_text
    assert "customers.display_name" in asked
    key = ReadingKey("shop-qa.yml", AFTER_TRANSFORM, 2)
    assert refine.readings() == {
        key: Reading("read", (ColumnKey(CUSTOMERS, ColumnName("role")),), "judge-model")
    }
    refine.read_hooks(Reader(None), "judge-model")
    assert refine.readings()[key] == Reading("failed", model="judge-model")
    refine.read_hooks(Reader(ClassifyError("down")), "judge-model")
    assert refine.readings()[key] == Reading("failed", model="judge-model")


def test_a_hook_naming_no_table_isnt_sent_to_the_judge(tmp_path: Path, specs: Path) -> None:
    qa = specs / "shop-qa.yml"
    qa.write_text(
        qa.read_text(encoding="utf-8").replace(
            "UPDATE customers SET role = 'member' WHERE role = 'admin';\n"
            "        CALL tidy_customers();",
            "CALL tidy();",
        ),
        encoding="utf-8",
    )
    started = Refine.start(tmp_path / "state", options(specs), None)
    try:
        reader = Reader(())
        started.read_hooks(reader, None)
        assert reader.asked == []
        assert list(started.readings().values()) == [Reading("read")]
        # A session that stops while the judge reads keeps no answer.
        started.stop()
        started.read_hooks(Reader(("customers.role",)), None)
        assert list(started.readings().values()) == [Reading("reading")]
    finally:
        started.stop()


def test_hooks_through_the_api(refine: Refine) -> None:
    refine.read_hooks(Reader(("customers.role",)), "judge-model")
    with served(application(refine, AsOwner(refine))) as client:
        dev, first, second = items(get(client, "/hooks")["hooks"])
        assert dev["undeclared"] == ["nowhere.a"]
        assert first["check"] == "writes_undeclared"
        assert first["undeclared"] == ["customers.display_name"]
        assert first["judge"].value is None
        (proposal,) = items(first["proposals"])
        assert proposal["subject"] == "customers.display_name"
        assert proposal["decisions"] == [proposals(refine)[0].seq]
        assert proposal["state"] == "open"
        assert proposal["choice"] == {"channel": "handling", "method": "null", "rule": {"null": {}}}
        assert second["name"] == "tidy"
        assert second["check"] == "unanalyzed"
        assert second["judge"] == {
            "state": "read",
            "columns": ["customers.role"],
            "model": "judge-model",
        }
