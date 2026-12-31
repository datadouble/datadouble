# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
import yaml
from pydantic import JsonValue, TypeAdapter, ValidationError

from datadouble.locales import Detector
from datadouble.names import ColumnName, SpecName
from datadouble.spec import (
    ExpressionRule,
    FakerKind,
    FakerRule,
    FixedRule,
    FormatPreservingOptions,
    FormatPreservingRule,
    HashOptions,
    HashRule,
    NullOptions,
    NullRule,
    ScrubKind,
    ScrubRule,
    ShortenOptions,
    ShortenRule,
    Spec,
    read_spec,
)
from datadouble.survey import render as render_module
from datadouble.survey.drift import UNKNOWN, drift
from datadouble.survey.keys import ColumnKey, PathKey, PatternKey, SizeKey, SubjectKey, TableKey
from datadouble.survey.log import EVENTS, Survey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    Channel,
    Choice,
    DecisionAccepted,
    DecisionProposed,
    DecisionSuperseded,
    Disposition,
    DispositionChoice,
    Evidence,
    HandlingChoice,
    Method,
    QuestionAsked,
    RelationParent,
    RelationsChoice,
    ScanEvidence,
    SessionMode,
    SessionOpened,
    SizesChoice,
    SubjectRenamed,
)
from datadouble.survey.profiling import Signal
from datadouble.survey.render import (
    Item,
    RenderError,
    Section,
    SpecFileError,
    allow_subject,
    allowed_kinds,
    emit,
    public_reasons,
    render,
    size_of,
    table_key,
    virtual_reference,
)

ANA = Actor(id="ana@example.com", kind=ActorKind.HUMAN)
MAPPER = Actor(id="mapper", kind=ActorKind.AGENT, model="claude-opus", sponsor="ana@example.com")
REFINE = Actor(id="session/refine", kind=ActorKind.SESSION)

CONTACTS = TableKey(("crm", "contacts"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
NOTES = ColumnKey(CONTACTS, ColumnName("notes"))
LEADS = TableKey(("crm", "leads"))
PAYLOAD = ColumnKey(LEADS, ColumnName("payload"))
PHONE = PathKey(PAYLOAD, "$.consumer.phone")
AUDIT = TableKey(("crm", "audit_log"))

CRM_QA = SpecName("crm-qa")
CRM_DEV = SpecName("crm-dev")
CRM_MICRO = SpecName("crm-micro")

FAKE_EMAIL = HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.EMAIL))
HASHED = HandlingChoice(method=Method.HASH, rule=HashRule(hash=HashOptions()))


@pytest.fixture
def survey(tmp_path: Path) -> Iterator[Survey]:
    with Survey.create(tmp_path / EVENTS, SpecName("crm"), 2) as created:
        created.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        yield created


def decide(
    survey: Survey,
    subject: SubjectKey,
    choice: Choice,
    reasoning: str = "looks right",
    evidence: tuple[Evidence, ...] = (),
    actor: Actor = ANA,
) -> int:
    """Propose a decision and accept it; return its id."""
    proposed = DecisionProposed(
        actor=MAPPER, subject=subject, choice=choice, reasoning=reasoning, evidence=evidence
    )
    seq = survey.append(proposed).seq
    survey.append(DecisionAccepted(actor=actor, subject=subject, decision=seq, reasoning="ok"))
    return seq


def sized(survey: Survey, size: str = "qa", **seeds: str) -> int:
    return decide(survey, SizeKey(size), SizesChoice(seeds=seeds or {"crm.contacts": "id < 100"}))


# Rendering


def test_sizes_render_seeds_and_extends(survey: Survey) -> None:
    sized(survey, "qa", **{"crm.contacts": "id % 10 = 0"})
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    decide(survey, SizeKey("micro"), SizesChoice(extends="dev", seeds={"crm.leads": "FALSE"}))
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    specs = render(survey.state)
    assert list(specs) == ["crm-dev", "crm-micro", "crm-qa"]
    assert specs[CRM_QA].text() == (
        "name: crm-qa\n"
        "exclude:\n"
        "  tables:\n"
        "    # looks right (decision 8)\n"
        "    - crm.audit_log\n"
        "subset:\n"
        "  # looks right (decision 2)\n"
        "  seeds:\n"
        "    crm.contacts: id % 10 = 0\n"
    )
    assert specs[CRM_MICRO].text() == (
        "extends: crm-dev.yml\n"
        "name: crm-micro\n"
        "subset:\n"
        "  # looks right (decision 6)\n"
        "  seeds:\n"
        "    crm.leads: 'FALSE'\n"
    )


def test_an_extends_chain_merges_like_hand_written_sizes(survey: Survey, tmp_path: Path) -> None:
    sized(survey, "qa", **{"crm.contacts": "id % 10 = 0", "crm.leads": "TRUE"})
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    decide(survey, SizeKey("micro"), SizesChoice(extends="dev", seeds={"crm.leads": "FALSE"}))
    decide(survey, EMAIL, FAKE_EMAIL)
    base = (
        "sources:\n  crm:\n    engine: mysql\n    connection:\n      dsn:\n        env: CRM_DSN\n"
    )
    for name, spec in render(survey.state).items():
        existing = base if spec.extends is None else None
        (tmp_path / f"{name}.yml").write_text(spec.text(existing, own=False))
    micro = read_spec(tmp_path / "crm-micro.yml")
    assert [str(layer.path) for layer in micro.layers] == [
        "crm-qa.yml",
        "crm-dev.yml",
        "crm-micro.yml",
    ]
    assert micro.spec.subset.seeds == {"crm.contacts": "id < 5", "crm.leads": "FALSE"}
    assert micro.spec.anonymize == {"crm.contacts": {"email": FakerRule(faker=FakerKind.EMAIL)}}


def test_sizes_must_extend_a_size_with_a_decision(survey: Survey) -> None:
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa"))
    with pytest.raises(RenderError, match="size dev extends size qa, which has no accepted"):
        render(survey.state)


def test_sizes_cannot_extend_each_other_in_a_cycle(survey: Survey) -> None:
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa"))
    decide(survey, SizeKey("qa"), SizesChoice(extends="dev"))
    with pytest.raises(RenderError, match="a cycle: dev -> qa -> dev"):
        render(survey.state)


def test_dispositions_render_exclude_and_structure_only(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE), "holds raw logins")
    decide(survey, LEADS, DispositionChoice(disposition=Disposition.STRUCTURE_ONLY))
    decide(survey, CONTACTS, DispositionChoice(disposition=Disposition.KEEP))
    document = yaml.safe_load(render(survey.state)[CRM_QA].text())
    assert document["exclude"]["tables"] == ["crm.audit_log"]
    assert document["structure_only"] == ["crm.leads"]
    assert "# holds raw logins (decision 4)" in render(survey.state)[CRM_QA].text()


@pytest.mark.parametrize(
    ("choice", "rule"),
    [
        (FAKE_EMAIL, {"faker": "email"}),
        (
            HandlingChoice(
                method=Method.FAKE, rule=FakerRule(faker=FakerKind.EMAIL, unique=True, locale=None)
            ),
            {"faker": "email", "unique": True},
        ),
        (HASHED, {"hash": {}}),
        (
            HandlingChoice(method=Method.HASH, rule=HashRule(hash=HashOptions(length=32))),
            {"hash": {"length": 32}},
        ),
        (HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions())), {"null": {}}),
        (
            HandlingChoice(
                method=Method.FORMAT_PRESERVING,
                rule=FormatPreservingRule(format_preserving=FormatPreservingOptions(luhn=True)),
            ),
            {"format_preserving": {"luhn": True}},
        ),
        (
            HandlingChoice(
                method=Method.SCRUB, rule=ScrubRule(scrub=(ScrubKind.EMAIL, ScrubKind.PERSON))
            ),
            {"scrub": ["email", "person"]},
        ),
        (
            HandlingChoice(
                method=Method.EXPRESSION,
                rule=ExpressionRule(expression="CONCAT('user-', id, '@example.com')"),
                where="email NOT LIKE '%@example.com'",
            ),
            {
                "expression": "CONCAT('user-', id, '@example.com')",
                "where": "email NOT LIKE '%@example.com'",
            },
        ),
    ],
)
def test_each_method_renders_its_rule(
    survey: Survey, choice: HandlingChoice, rule: dict[str, JsonValue]
) -> None:
    sized(survey)
    decide(survey, EMAIL, choice)
    text = render(survey.state)[CRM_QA].text()
    assert yaml.safe_load(text)["anonymize"] == {"crm.contacts": {"email": rule}}
    assert "    # looks right (decision 4)\n    email:" in text


def test_real_values_and_false_alarms_render_comments(survey: Survey) -> None:
    sized(survey)
    decide(
        survey,
        NOTES,
        HandlingChoice(method=Method.KEEP_REAL),
        "Staff notes,\nwritten by our own people.",
    )
    decide(survey, EMAIL, HandlingChoice(method=Method.FALSE_ALARM), "The judge was wrong.")
    text = render(survey.state)[CRM_QA].text()
    assert text.endswith(
        "# crm.contacts.email is a false alarm: The judge was wrong. (decision 6)\n"
        "# crm.contacts.notes keeps real values: Staff notes, written by"
        " our own people. (decision 4)\n"
        "anonymize: {}\n"
    )
    assert "allow" not in text


BREAKS = "\n\r\x85\u2028\u2029\x0b\x0c\x1c\x1d\x1e\x00\x7f\x9f\ufeff"


def test_names_with_line_breaks_stay_on_their_lines(survey: Survey) -> None:
    sized(survey)
    odd = ColumnName("a" + "\nanonymize: {}\n".join(BREAKS) + "z")
    kept = ColumnKey(CONTACTS, odd)
    faked = ColumnKey(TableKey(("crm", "x\ny")), odd)
    decide(survey, kept, HandlingChoice(method=Method.KEEP_REAL), "reasoning\x00with\x85breaks")
    decide(survey, faked, FAKE_EMAIL)
    spec = render(survey.state)[CRM_QA]
    text = spec.text()
    assert text.splitlines() == text.split("\n")[:-1]
    assert "\\nanonymize: {}\\n" in text
    assert yaml.safe_load(text)["anonymize"] == {"crm.x\ny": {odd: {"faker": "email"}}}
    assert spec.text(text) == text
    assert drift(survey.state, {"crm-qa.yml": text}) == []


def test_a_rewrite_that_does_not_read_back_is_refused(
    survey: Survey, monkeypatch: pytest.MonkeyPatch
) -> None:
    sized(survey)

    def never(_text: str, _expected: JsonValue) -> bool:
        return False

    monkeypatch.setattr(render_module, "_reads_as", never)
    with pytest.raises(RenderError, match=r"crm-qa\.yml: the rendered spec doesn't read back"):
        render(survey.state)[CRM_QA].text("name: crm-qa\n")


def test_a_false_alarm_from_a_scan_finding_renders_an_allow_entry(survey: Survey) -> None:
    sized(survey)
    finding = (ScanEvidence(scan=Signal.EMAIL, found=3), ScanEvidence(scan=Signal.IPV4, found=1))
    decide(survey, EMAIL, HandlingChoice(method=Method.FALSE_ALARM), "Our own addresses", finding)
    decide(
        survey,
        PHONE,
        HandlingChoice(method=Method.FALSE_ALARM),
        "A support line",
        (ScanEvidence(scan=Signal.PHONE),),
    )
    document = yaml.safe_load(render(survey.state)[CRM_QA].text())
    assert document["verify"]["pii_scan"]["allow"] == {
        "crm.contacts.email": {"email": ["%"]},
        "crm.leads.payload$.consumer.phone": {"phone": ["%"]},
    }


NAME = ColumnKey(TableKey(("crm", "firms")), ColumnName("name"))
LISTED = "the names of the firms our product lists, which they publish themselves"


def test_public_data_renders_its_reasoning_and_an_allow_entry(survey: Survey) -> None:
    sized(survey)
    public = HandlingChoice(method=Method.PUBLIC_DATA)
    names = (ScanEvidence(scan=Detector.PERSONAL_NAME, found=40),)
    decide(survey, NAME, public, f"  {LISTED}\n", names)
    contact = PathKey(PAYLOAD, "$.firm.phone")
    decide(survey, contact, public, "office numbers", (ScanEvidence(scan=Signal.PHONE),))
    text = render(survey.state)[CRM_QA].text()
    # The reasoning, on one line and never cut, goes where the rule would be, and on the
    # allow entry, after "public data:".
    assert f"# crm.firms.name is public data: {LISTED} (decision 4)\n" in text
    assert f"      # public data: {LISTED} (decision 4)\n      crm.firms.name:\n" in text
    assert "      # public data: office numbers (decision 6)\n" in text
    document = yaml.safe_load(text)
    assert document["verify"]["pii_scan"]["allow"] == {
        "crm.firms.name": {"personal-name": ["%"]},
        "crm.leads.payload$.firm.phone": {"phone": ["%"]},
    }
    assert render(survey.state)[CRM_QA].text(text) == text
    assert drift(survey.state, {"crm-qa.yml": text}) == []
    # The reason is the decision: a file that words it differently proposes it again.
    (again,) = drift(survey.state, {"crm-qa.yml": text.replace(LISTED, "firms we list")})
    assert isinstance(again, DecisionProposed)
    assert (str(again.subject), again.reasoning) == ("crm.firms.name", "firms we list")


def test_drift_reads_public_data_from_the_allow_entry_comment(survey: Survey) -> None:
    sized(survey)
    decide(survey, NAME, HandlingChoice(method=Method.KEEP_REAL))
    edited = (
        "name: crm-qa\n"
        "subset:\n"
        "  seeds:\n"
        "    crm.contacts: id < 100\n"
        "verify:\n"
        "  pii_scan:\n"
        "    allow:\n"
        "      # Checked with the product team.\n"
        "      # public data:   listed firms (decision 9, unreviewed)\n"
        "      crm.firms.name:\n"
        "        personal-name:\n"
        "          - '%'\n"
        "      crm.contacts.email:\n"
        "        email:\n"
        "          - '%'\n"
    )
    events = drift(survey.state, {"crm-qa.yml": edited})
    proposed = {
        str(event.subject): event.choice for event in events if isinstance(event, DecisionProposed)
    }
    assert proposed == {
        "crm.contacts.email": HandlingChoice(method=Method.FALSE_ALARM),
        "crm.firms.name": HandlingChoice(method=Method.PUBLIC_DATA),
    }
    reasons = {str(e.subject): e.reasoning for e in events if isinstance(e, DecisionProposed)}
    assert reasons["crm.firms.name"] == "listed firms"


@pytest.mark.parametrize(
    "text",
    [
        "name: crm-qa\nverify: {pii_scan: {allow: {crm.firms.name: {personal-name: ['%']}}}}\n",
        "name: crm-qa\nverify:\n  pii_scan:\n    allow:\n",
        "name: crm-qa\n  - odd\n",
        (
            "name: crm-qa\nverify:\n  pii_scan:\n    allow:\n      # public data:\n"
            "      crm.firms.name:\n        personal-name:\n          - '%'\n"
        ),
    ],
)
def test_files_without_a_public_data_comment_give_no_reasons(text: str) -> None:
    assert public_reasons(text) == {}


def test_fixed_values_render_and_read_back(survey: Survey) -> None:
    sized(survey)
    ip = ColumnKey(CONTACTS, ColumnName("ip_address"))
    decide(survey, ip, HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed="192.0.2.1")))
    decide(
        survey,
        PathKey(PAYLOAD, "$.consumer.ip"),
        HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed=0)),
    )
    text = render(survey.state)[CRM_QA].text()
    assert yaml.safe_load(text)["anonymize"] == {
        "crm.contacts": {"ip_address": {"fixed": "192.0.2.1"}},
        "crm.leads": {"payload": {"paths": {"$.consumer.ip": {"fixed": 0}}}},
    }
    assert drift(survey.state, {"crm-qa.yml": text}) == []
    # fixed: null is the null rule, and a survey holds it so.
    nulled = text.replace("fixed: 0\n", "fixed: null\n")
    (proposed,) = drift(survey.state, {"crm-qa.yml": nulled})
    assert isinstance(proposed, DecisionProposed)
    assert proposed.choice == HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions()))
    with pytest.raises(ValueError, match="fixed: null is the null method"):
        HandlingChoice(method=Method.FIXED, rule=FixedRule(fixed=None))


def test_json_paths_render_as_a_paths_rule(survey: Survey) -> None:
    sized(survey)
    decide(
        survey,
        PHONE,
        HandlingChoice(method=Method.FAKE, rule=FakerRule(faker=FakerKind.PHONE_NUMBER)),
    )
    decide(survey, PathKey(PAYLOAD, "$.consumer.id"), HASHED)
    decide(survey, PathKey(PAYLOAD, "$.source"), HandlingChoice(method=Method.KEEP_REAL))
    decide(survey, PAYLOAD, HandlingChoice(method=Method.KEEP_REAL), "Only the paths matter")
    text = render(survey.state)[CRM_QA].text()
    assert yaml.safe_load(text)["anonymize"] == {
        "crm.leads": {
            "payload": {
                "paths": {
                    "$.consumer.id": {"hash": {}},
                    "$.consumer.phone": {"faker": "phone_number"},
                }
            }
        }
    }
    assert "    # crm.leads.payload keeps real values: Only the paths matter" in text
    assert "        # crm.leads.payload:$.source keeps real values" in text


def test_a_column_rule_and_a_path_rule_inside_it_conflict(survey: Survey) -> None:
    sized(survey)
    decide(survey, PAYLOAD, HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions())))
    decide(survey, PHONE, HASHED)
    with pytest.raises(
        RenderError,
        match=(
            r"gives all of crm\.leads\.payload a rule,"
            r" and the handling decision on crm\.leads\.payload:"
        ),
    ):
        render(survey.state)


def test_a_column_rule_keeps_notes_on_its_paths(survey: Survey) -> None:
    sized(survey)
    decide(survey, PAYLOAD, HASHED)
    decide(survey, PHONE, HandlingChoice(method=Method.KEEP_REAL))
    text = render(survey.state)[CRM_QA].text()
    assert yaml.safe_load(text)["anonymize"] == {"crm.leads": {"payload": {"hash": {}}}}
    assert "# crm.leads.payload:$.consumer.phone keeps real values" in text


def test_comments_are_one_line_and_say_who_reviewed(survey: Survey) -> None:
    sized(survey)
    surveyor = Actor(id="session/refine", kind=ActorKind.SESSION)
    decide(survey, EMAIL, FAKE_EMAIL, "word " * 40, actor=surveyor)
    text = render(survey.state)[CRM_QA].text()
    comment = next(line.strip() for line in text.splitlines() if "decision 4" in line)
    assert comment == "# " + ("word " * 40)[:97].rstrip() + "... (decision 4, unreviewed)"


def test_rendering_is_deterministic(survey: Survey, tmp_path: Path) -> None:
    sized(survey, "qa")
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    for subject, choice in (
        (PHONE, HASHED),
        (EMAIL, FAKE_EMAIL),
        (AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE)),
        (NOTES, HandlingChoice(method=Method.KEEP_REAL)),
    ):
        decide(survey, subject, choice)
    first = {name: spec.text() for name, spec in render(survey.state).items()}
    survey.close()
    with Survey.open(tmp_path / EVENTS) as reopened:
        again = {name: spec.text() for name, spec in render(reopened.state).items()}
    assert first == again
    assert first == {name: spec.text() for name, spec in render(survey.state).items()}


# Writing into an existing file


HAND = """\
# The CRM pipeline's QA size.
name: crm-qa
sources:
  crm:  # the CRM's MySQL replica
    engine: mysql
    connection:
      dsn:
        env: CRM_DSN
subset:
  # Follow contacts down to their leads.
  follow:
    down:
    - crm.contacts -> crm.leads
replicate:
  mode: pool
"""


def test_only_the_owned_settings_change(survey: Survey) -> None:
    sized(survey, "qa", **{"crm.contacts": "id < 100"})
    decide(survey, EMAIL, FAKE_EMAIL)
    text = render(survey.state)[CRM_QA].text(HAND)
    assert text == (
        "# The CRM pipeline's QA size.\n"
        "name: crm-qa\n"
        "sources:\n"
        "  crm:  # the CRM's MySQL replica\n"
        "    engine: mysql\n"
        "    connection:\n"
        "      dsn:\n"
        "        env: CRM_DSN\n"
        "subset:\n"
        "  # looks right (decision 2)\n"
        "  seeds:\n"
        "    crm.contacts: id < 100\n"
        "  # Follow contacts down to their leads.\n"
        "  follow:\n"
        "    down:\n"
        "    - crm.contacts -> crm.leads\n"
        "anonymize:\n"
        "  crm.contacts:\n"
        "    # looks right (decision 4)\n"
        "    email:\n"
        "      faker: email\n"
        "replicate:\n"
        "  mode: pool\n"
    )


def test_a_size_that_extends_another_drops_the_inherited_settings(survey: Survey) -> None:
    sized(survey, "qa")
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    written = (
        "extends: crm-qa.yml\n"
        "name: crm-dev\n"
        "# Overrides for laptops.\n"
        "anonymize:\n"
        "  crm.contacts:\n"
        "    email:\n"
        "      faker: email\n"
        "subset:\n"
        "  seeds: {crm.contacts: id < 1}\n"
        "verify:\n"
        "  pii_scan:\n"
        "    allow:\n"
        "      crm.contacts.email: {email: ['%']}\n"
        "store: []\n"
    )
    assert render(survey.state)[CRM_DEV].text(written) == (
        "extends: crm-qa.yml\n"
        "name: crm-dev\n"
        "subset:\n"
        "  # looks right (decision 4)\n"
        "  seeds:\n"
        "    crm.contacts: id < 5\n"
        "store: []\n"
    )


def test_a_file_in_another_layout_is_written_out_again(survey: Survey) -> None:
    sized(survey)
    decide(survey, EMAIL, FAKE_EMAIL)
    written = '{"name": "crm-qa", "sources": {"crm": {"engine": "mysql"}}, "subset": {}}'
    text = render(survey.state)[CRM_QA].text(written)
    assert text == (
        "name: crm-qa\n"
        "sources:\n"
        "  crm:\n"
        "    engine: mysql\n"
        "subset:\n"
        "  # looks right (decision 2)\n"
        "  seeds:\n"
        "    crm.contacts: id < 100\n"
        "anonymize:\n"
        "  crm.contacts:\n"
        "    # looks right (decision 4)\n"
        "    email:\n"
        "      faker: email\n"
    )


@pytest.mark.parametrize(
    "written",
    [
        "name: crm-qa\nsubset: {follow: {down: []}}\n",
        "---\nname: crm-qa\n",
        "name: crm-qa\nsubset:\n- crm.contacts\n",
        "  # an indented comment first\nname: crm-qa\nexclude:\n  tables:\n  - crm.x\n",
        "name: crm-qa\nverify:\n  pii_scan: {locales: [us]}\n",
        "name: crm-qa\nexclude:\n  tables: &x\n  - crm.x\nx-copy: *x\n",
        "name: crm-qa\nexclude:\n  tables: [crm.x]\n  tables: [crm.y]\n",
        "name: crm-qa\nx-c: &c id < 100\nsubset:\n  seeds:\n    crm.contacts: *c\n",
        'name: crm-qa\nexclude:\n  tables:\n    ["*.tmp",\n     crm.x]\n',
        'name: crm-qa\nexclude:\n  tables:\n    - "*.tmp"\n      # under an item\n    - crm.x\n',
    ],
)
def test_unusual_layouts_still_render_the_same_settings(survey: Survey, written: str) -> None:
    sized(survey)
    decide(survey, PatternKey("*.tmp"), DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(
        survey,
        EMAIL,
        HandlingChoice(method=Method.FALSE_ALARM),
        "ok",
        (ScanEvidence(scan=Signal.EMAIL),),
    )
    spec = render(survey.state)[CRM_QA]
    document = yaml.safe_load(spec.text(written))
    assert document["subset"]["seeds"] == {"crm.contacts": "id < 100"}
    assert document["verify"]["pii_scan"]["allow"] == {"crm.contacts.email": {"email": ["%"]}}
    assert "*.tmp" in document["exclude"]["tables"]


def test_written_spellings_and_order_stay(survey: Survey) -> None:
    sized(survey)
    decide(
        survey,
        PathKey(PAYLOAD, "$.items[*].note"),
        HandlingChoice(method=Method.FALSE_ALARM),
        evidence=(ScanEvidence(scan=Signal.EMAIL),),
    )
    decide(survey, PathKey(PAYLOAD, "$.tags[*]"), HASHED)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(
        survey, TableKey(("crm", "sessions")), DispositionChoice(disposition=Disposition.EXCLUDE)
    )
    decide(survey, PatternKey("*.tmp"), DispositionChoice(disposition=Disposition.EXCLUDE))
    written = (
        "name: crm-qa\n"
        "exclude:\n"
        "  tables:\n"
        "    - crm.sessions\n"
        '    - "*.tmp"\n'
        "    - crm.audit_log\n"
        "subset:\n"
        "  # looks right (decision 2)\n"
        "  seeds:\n"
        '    crm.contacts: "id < 100"\n'
        "anonymize:\n"
        "  crm.leads:\n"
        "    payload:\n"
        "      paths:\n"
        "        $.tags.*: {hash: {length: 16}}\n"
        "verify:\n"
        "  pii_scan:\n"
        "    allow:\n"
        "      crm.leads.payload$.items.*.note: {email: ['%']}\n"
    )
    assert render(survey.state)[CRM_QA].text(written) == written


def test_a_path_the_survey_cannot_read_goes_for_its_rule(survey: Survey) -> None:
    sized(survey)
    decide(survey, PHONE, HASHED)
    written = (
        "name: crm-qa\nanonymize:\n  crm.leads:\n    payload:\n      paths:\n        bad: {}\n"
    )
    text = render(survey.state)[CRM_QA].text(written)
    assert yaml.safe_load(text)["anonymize"] == {
        "crm.leads": {"payload": {"paths": {"$.consumer.phone": {"hash": {}}}}}
    }
    assert render_module.spelled_twice({"paths": {"bad": {}, "$.a.*": {}, "$.a[*]": {}}}) == [
        ("$.a.*", "$.a[*]")
    ]


def test_a_renamed_table_takes_its_new_name(survey: Survey) -> None:
    sized(survey)
    decide(survey, EMAIL, FAKE_EMAIL)
    people = TableKey(("crm", "people"))
    survey.append(SubjectRenamed(actor=ANA, subject=people, old=CONTACTS, reasoning="moved"))
    written = (
        "name: crm-qa\nanonymize:\n  # Ours.\n  crm.contacts:\n    email:\n      faker: email\n"
    )
    text = render(survey.state)[CRM_QA].text(written)
    assert text.endswith("anonymize:\n  # Ours.\n  crm.people:\n    email:\n      faker: email\n")


def test_entries_written_twice_stay_as_written_and_drift_asks(survey: Survey) -> None:
    sized(survey)
    written = (
        "name: crm-qa\n"
        "anonymize:\n"
        "  crm.leads:\n"
        "    payload:\n"
        "      paths:\n"
        "        $.a.*: {null: {}}\n"
        "        $.a[*]: {scrub: [email]}\n"
        "verify:\n"
        "  pii_scan:\n"
        "    allow:\n"
        "      crm.leads.payload$.a.*: {email: ['%']}\n"
        "      crm.leads.payload$.b.*: {email: ['%']}\n"
        "      crm.leads.payload$.b[*]: {email: ['%']}\n"
        "      crm.contacts.notes: {email: ['%']}\n"
    )
    decide(survey, PathKey(PAYLOAD, "$.a[*]"), HASHED)
    events = drift(survey.state, {"crm-qa.yml": written})
    proposed = {str(event.subject) for event in events if isinstance(event, DecisionProposed)}
    assert proposed == {"size/qa", "crm.contacts.notes"}
    asked = [str(event.subject) for event in events if isinstance(event, QuestionAsked)]
    assert asked == ["crm.leads.payload:$.a[*]", "crm.leads.payload:$.b[*]"]
    for event in events:
        survey.append(event)
    assert render(survey.state)[CRM_QA].text(written) == written.replace(
        "anonymize:",
        "subset:\n  # looks right (decision 2)\n  seeds:\n    crm.contacts: id < 100\nanonymize:",
    )


def test_a_decided_path_allowed_twice_is_allowed_once(survey: Survey) -> None:
    sized(survey)
    written = (
        "name: crm-qa\n"
        "verify:\n"
        "  pii_scan:\n"
        "    allow:\n"
        "      crm.leads.payload$.b.*: {email: ['%']}\n"
        "      crm.leads.payload$.b[*]: {phone: ['%']}\n"
    )
    for event in drift(survey.state, {"crm-qa.yml": written}):
        survey.append(event)
    both = PathKey(PAYLOAD, "$.b[*]")
    seq = decide(
        survey,
        both,
        HandlingChoice(method=Method.FALSE_ALARM),
        "Test numbers.",
        (ScanEvidence(scan=Signal.EMAIL), ScanEvidence(scan=Signal.PHONE)),
    )
    text = render(survey.state)[CRM_QA].text(written)
    assert text.endswith(
        f"    allow:\n      # Test numbers. (decision {seq})\n"
        "      crm.leads.payload$.b.*:\n"
        "        email:\n          - '%'\n"
        "        phone:\n          - '%'\n"
    )
    assert not [
        event for event in drift(survey.state, {"crm-qa.yml": written}) if event.subject == both
    ]


def test_keys_spaced_before_their_colons_keep_their_lines(survey: Survey) -> None:
    sized(survey)
    written = 'name: crm-qa\nsubset:\n  seeds :\n    "crm.contacts" : id < 100\n'
    text = render(survey.state)[CRM_QA].text(written)
    assert text.endswith('  seeds :\n    "crm.contacts" : id < 100\n')


def test_a_spec_file_must_be_a_mapping(survey: Survey) -> None:
    sized(survey)
    spec = render(survey.state)[CRM_QA]
    with pytest.raises(SpecFileError, match="not a mapping"):
        spec.text("- name: crm-qa\n")
    with pytest.raises(SpecFileError, match="not a YAML or JSON spec"):
        spec.text("name: [crm-qa\n")
    with pytest.raises(SpecFileError, match="a value with no JSON form"):
        spec.text("name: crm-qa\nx: !!binary aGk=\n")
    with pytest.raises(SpecFileError, match=r"list each table under `exclude\.tables`"):
        spec.text("name: crm-qa\nexclude:\n  - crm.audit_log\n")
    assert spec.text("") == spec.text()
    dated = "name: crm-qa\nsubset:\n  as_of: 2026-12-01T00:00:00Z\n"
    assert "as_of: 2026-12-01T00:00:00Z" in spec.text(dated)


def test_other_kinds_under_exclude_stay_as_written(survey: Survey) -> None:
    sized(survey)
    seeds = "subset:\n  # looks right (decision 2)\n  seeds:\n    crm.contacts: id < 100\n"
    head = "name: crm-qa\nexclude:\n  # Scratch schemas.\n  namespaces:\n    - scratch\n"
    tail = "  requirements: [pg_cron]\n" + seeds
    written = head + tail
    assert render(survey.state)[CRM_QA].text(written) == written
    excluded = decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    listed = f"  tables:\n    # looks right (decision {excluded})\n    - crm.audit_log\n"
    text = render(survey.state)[CRM_QA].text(written)
    assert text == head + listed + tail
    # A file written as JSON is written out again whole, with the other kinds in it.
    whole = yaml.safe_load(render(survey.state)[CRM_QA].text(json.dumps(yaml.safe_load(written))))
    assert whole["exclude"] == {
        "namespaces": ["scratch"],
        "tables": ["crm.audit_log"],
        "requirements": ["pg_cron"],
    }
    survey.append(
        DecisionSuperseded(
            actor=ANA, subject=AUDIT, decision=excluded, by=None, reasoning="needed after all"
        )
    )
    assert render(survey.state)[CRM_QA].text(text) == written


def test_entries_the_survey_cannot_hold_stay_as_written(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, PatternKey("*.archived_*"), DispositionChoice(disposition=Disposition.EXCLUDE))
    written = (
        "name: crm-qa\n"
        "exclude:\n"
        "  tables:\n"
        "  - '*.archived_*'\n"
        "  - archived_sessions\n"
        "  - crm.sessions\n"
        "structure_only: [crm.events]\n"
        "anonymize:\n"
        "  tickets:\n"
        "    body: {scrub: [email]}\n"
        "  crm.contacts:\n"
        "    email: {faker: email}\n"
        "verify:\n"
        "  pii_scan:\n"
        "    allow:\n"
        "      crm.contacts.email: ['%@example.com']\n"
        "      crm.leads.payload: {email: ['%']}\n"
        "      tickets.body: {email: ['%']}\n"
    )
    document = yaml.safe_load(render(survey.state)[CRM_QA].text(written))
    # A short name stays; the survey names tables in full, and holds patterns.
    assert document["exclude"]["tables"] == ["*.archived_*", "archived_sessions", "crm.audit_log"]
    assert "structure_only" not in document
    assert document["anonymize"] == {"tickets": {"body": {"scrub": ["email"]}}}
    assert document["verify"]["pii_scan"]["allow"] == {
        "crm.contacts.email": ["%@example.com"],
        "tickets.body": {"email": ["%"]},
    }


def test_unread_names_entries_the_survey_has_never_seen(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, EMAIL, FAKE_EMAIL)
    written = (
        "name: crm-qa\n"
        "exclude:\n"
        "  tables:\n"
        "    - crm.audit_log\n"
        "    - crm.sessions\n"
        "    - archived_sessions\n"
        "structure_only:\n"
        "  - crm.audit_log\n"
        "  - crm.events\n"
        "anonymize:\n"
        "  tickets:\n"
        "    body:\n"
        "      scrub:\n"
        "        - email\n"
        "  crm.contacts:\n"
        "    email:\n"
        "      faker: email\n"
        "    nickname:\n"
        "      faker: first_name\n"
    )
    spec = render(survey.state)[CRM_QA]
    # Short names and tables the survey can't hold stay as written, so they aren't named.
    assert spec.unread(written) == (
        "exclude.tables crm.sessions",
        "structure_only crm.events",
        "anonymize crm.contacts.nickname",
    )
    # A narrower size keeps its own settings, so nothing in it is taken out.
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    narrower = "extends: crm-qa.yml\nname: crm-dev\n" + written.removeprefix("name: crm-qa\n")
    assert render(survey.state)[SpecName("crm-dev")].unread(narrower) == ()


def test_a_file_keeps_its_line_endings_and_its_own_comments(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    spec = render(survey.state)[CRM_QA]
    written = "# Hand-written.\r\nname: crm-qa\r\nsubset:\r\n  # Ours.\r\n  seeds: {}\r\n"
    text = spec.text(written)
    assert text == (
        "# Hand-written.\r\n"
        "name: crm-qa\r\n"
        "exclude:\r\n"
        "  tables:\r\n"
        "    # looks right (decision 4)\r\n"
        "    - crm.audit_log\r\n"
        "subset:\r\n"
        "  # Ours.\r\n"
        "  # looks right (decision 2)\r\n"
        "  seeds:\r\n"
        "    crm.contacts: id < 100\r\n"
    )
    assert spec.text(text) == text
    mixed = "name: crm-qa\r\nsources: {}\n"
    assert yaml.safe_load(spec.text(mixed))["sources"] == {}


def test_tables_whose_parts_hold_dots_are_the_survey_s(survey: Survey) -> None:
    files = TableKey(("crm", "fs.files"))
    sized(survey)
    decide(survey, files, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, ColumnKey(files, ColumnName("owner")), FAKE_EMAIL)
    decide(
        survey,
        ColumnKey(files, ColumnName("note")),
        HandlingChoice(method=Method.FALSE_ALARM),
        evidence=(ScanEvidence(scan=Signal.EMAIL),),
    )
    spec = render(survey.state)[CRM_QA]
    text = spec.text()
    document = yaml.safe_load(text)
    assert document["exclude"]["tables"] == ["crm.fs.files"]
    assert document["anonymize"] == {"crm.fs.files": {"owner": {"faker": "email"}}}
    assert document["verify"]["pii_scan"]["allow"] == {"crm.fs.files.note": {"email": ["%"]}}
    assert spec.text(text) == text
    assert drift(survey.state, {"crm-qa.yml": text}) == []


# Open proposals and questions


def _propose(survey: Survey, subject: SubjectKey, choice: Choice) -> int:
    event = DecisionProposed(actor=UNKNOWN, subject=subject, choice=choice, reasoning="drift")
    return survey.append(event).seq


GUARDED = """\
name: crm-qa
exclude:
  tables:
    - crm.audit_log
anonymize:
  crm.contacts:
    email: {hash: {}}
    notes: {scrub: [email]}
  crm.leads:
    payload:
      paths:
        $.consumer.phone: {hash: {length: 12}}
verify:
  pii_scan:
    allow:
      crm.users.email: {email: ['%']}
"""


def test_written_entries_stay_while_drift_waits_for_a_decision(survey: Survey) -> None:
    sized(survey)
    for event in drift(survey.state, {"crm-qa.yml": GUARDED}):
        survey.append(event)
    text = render(survey.state)[CRM_QA].text(GUARDED)
    assert yaml.safe_load(text) == yaml.safe_load(GUARDED) | {
        "subset": {"seeds": {"crm.contacts": "id < 100"}}
    }
    # Every written entry keeps its lines; only the seeds the file lacked are new.
    assert text == GUARDED.replace(
        "anonymize:\n",
        "subset:\n  # looks right (decision 2)\n  seeds:\n    crm.contacts: id < 100\nanonymize:\n",
    )


def test_written_entries_win_over_decisions_they_would_change(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.STRUCTURE_ONLY))
    decide(survey, EMAIL, HandlingChoice(method=Method.KEEP_REAL))
    decide(survey, NOTES, HandlingChoice(method=Method.KEEP_REAL))
    decide(survey, PHONE, HASHED)
    decide(survey, PathKey(PAYLOAD, "$.consumer.id"), HASHED)
    users = ColumnKey(TableKey(("crm", "users")), ColumnName("email"))
    decide(survey, users, HASHED)
    _propose(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    _propose(survey, EMAIL, HASHED)
    _propose(survey, PHONE, HandlingChoice(method=Method.NULL, rule=NullRule(null=NullOptions())))
    survey.append(QuestionAsked(actor=UNKNOWN, subject=users, question="Rule or allow?"))
    document = yaml.safe_load(render(survey.state)[CRM_QA].text(GUARDED))
    assert document["exclude"]["tables"] == ["crm.audit_log"]
    assert "structure_only" not in document
    assert document["anonymize"] == {
        "crm.contacts": {"email": {"hash": {}}},
        # The open path stays as written; a decided path beside it renders.
        "crm.leads": {
            "payload": {
                "paths": {
                    "$.consumer.phone": {"hash": {"length": 12}},
                    "$.consumer.id": {"hash": {}},
                }
            }
        },
        "crm.users": {"email": {"hash": {}}},
    }
    assert document["verify"]["pii_scan"]["allow"] == {"crm.users.email": {"email": ["%"]}}


def test_decisions_render_where_nothing_is_written(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, EMAIL, FAKE_EMAIL)
    _propose(survey, AUDIT, DispositionChoice(disposition=Disposition.KEEP))
    _propose(survey, EMAIL, HandlingChoice(method=Method.KEEP_REAL))
    document = yaml.safe_load(render(survey.state)[CRM_QA].text("name: crm-qa\n"))
    assert document["exclude"]["tables"] == ["crm.audit_log"]
    assert document["anonymize"] == {"crm.contacts": {"email": {"faker": "email"}}}


def test_renamed_subjects_hold_their_written_entries(survey: Survey) -> None:
    sized(survey)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.STRUCTURE_ONLY))
    audit = TableKey(("crm", "audit"))
    survey.append(SubjectRenamed(actor=ANA, subject=audit, old=AUDIT, reasoning="moved"))
    _propose(survey, audit, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, EMAIL, FAKE_EMAIL)
    people = TableKey(("crm", "people"))
    survey.append(SubjectRenamed(actor=ANA, subject=people, old=CONTACTS, reasoning="moved"))
    _propose(survey, ColumnKey(people, ColumnName("email")), HASHED)
    written = (
        "name: crm-qa\nexclude:\n  tables: [crm.audit_log]\n"
        "anonymize:\n  crm.contacts:\n    email:\n      hash: {}\n"
    )
    document = yaml.safe_load(render(survey.state)[CRM_QA].text(written))
    assert document["exclude"]["tables"] == ["crm.audit_log"]
    assert "structure_only" not in document
    assert document["anonymize"] == {"crm.contacts": {"email": {"hash": {}}}}


def test_survey_entries_replace_written_ones_of_the_same_name(survey: Survey) -> None:
    sized(survey)
    decide(survey, PHONE, HASHED)
    decide(
        survey,
        EMAIL,
        HandlingChoice(method=Method.FALSE_ALARM),
        evidence=(ScanEvidence(scan=Signal.EMAIL),),
    )
    written = (
        "name: crm-qa\n"
        "anonymize:\n"
        "  crm.leads:\n"
        "    payload: {paths: {$.raw: {paths: {$.email: {faker: email}}}}}\n"
        "verify: {pii_scan: {allow: {crm.contacts.email: ['%@example.com']}}}\n"
    )
    document = yaml.safe_load(render(survey.state)[CRM_QA].text(written))
    assert document["anonymize"] == {
        "crm.leads": {"payload": {"paths": {"$.consumer.phone": {"hash": {}}}}}
    }
    assert document["verify"]["pii_scan"]["allow"] == {"crm.contacts.email": {"email": ["%"]}}


def test_a_narrower_size_keeps_its_own_settings_while_asked(survey: Survey) -> None:
    sized(survey, "qa")
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    written = (
        "extends: crm-qa.yml\n"
        "name: crm-dev\n"
        "exclude:\n  tables: [crm.audit_log]\n"
        "anonymize: {crm.contacts: {email: {hash: {}}}}\n"
    )
    for event in drift(survey.state, {"crm-qa.yml": "name: crm-qa\n", "crm-dev.yml": written}):
        if isinstance(event, QuestionAsked):
            survey.append(event)
    document = yaml.safe_load(render(survey.state)[CRM_DEV].text(written))
    assert document["exclude"]["tables"] == ["crm.audit_log"]
    assert document["anonymize"] == {"crm.contacts": {"email": {"hash": {}}}}
    assert document["subset"] == {"seeds": {"crm.contacts": "id < 5"}}


def test_a_file_that_holds_another_spec_is_not_rendered_over(survey: Survey) -> None:
    sized(survey)
    decide(survey, EMAIL, FAKE_EMAIL)
    written = "name: patest\nanonymize:\n  crm.contacts:\n    notes: {faker: name}\n"
    with pytest.raises(RenderError, match=r"^crm-qa\.yml holds the spec 'patest', not crm-qa,"):
        render(survey.state)[CRM_QA].text(written)
    # Another spec's text to start from is no file of this spec's.
    started = yaml.safe_load(render(survey.state)[CRM_QA].text("name: crm\n", own=False))
    assert started["name"] == "crm-qa"
    assert started["anonymize"] == {"crm.contacts": {"email": {"faker": "email"}}}


def test_an_open_size_keeps_its_own_seeds_and_takes_accepted_decisions(survey: Survey) -> None:
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, EMAIL, FAKE_EMAIL)
    written = (
        "name: crm-qa\n"
        "subset:\n"
        "  seeds:\n"
        "    crm.contacts: id < 100\n"
        "  follow:\n"
        "    down:\n"
        "      - crm.contacts -> crm.leads\n"
    )
    for event in drift(survey.state, {"crm-qa.yml": written}):
        survey.append(event)
    # The survey's own size differs, so neither is accepted, and the owner is asked.
    _propose(survey, SizeKey("qa"), SizesChoice(seeds={"*": "TRUE"}))
    survey.append(QuestionAsked(actor=ANA, subject=SizeKey("qa"), question="Which seeds?"))
    spec = render(survey.state)[CRM_QA]
    assert spec.open
    document = yaml.safe_load(spec.text(written))
    assert document["subset"]["seeds"] == {"crm.contacts": "id < 100"}
    assert document["subset"]["follow"] == {"down": ["crm.contacts -> crm.leads"]}
    assert document["exclude"]["tables"] == ["crm.audit_log"]
    assert document["anonymize"] == {"crm.contacts": {"email": {"faker": "email"}}}
    # An open size has no file of its own to start from, so it renders only into one.
    with pytest.raises(RenderError, match="size qa has no accepted decision"):
        spec.text()


def test_an_open_size_that_extends_another_keeps_its_file(survey: Survey) -> None:
    sized(survey, "qa")
    decide(survey, EMAIL, FAKE_EMAIL)
    written = (
        "extends: crm-qa.yml\n"
        "name: crm-dev\n"
        "anonymize:\n"
        "  crm.contacts:\n"
        "    notes:\n"
        "      hash: {}\n"
    )
    _propose(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    spec = render(survey.state)[CRM_DEV]
    assert spec.open
    assert spec.text(written) == written


def test_names_and_entries_the_survey_reads() -> None:
    assert size_of("crm", "crm-qa") == "qa"
    assert size_of("crm", "crm") is None
    assert size_of("crm", "crm-Q A") is None
    assert size_of("crm", 3) is None
    assert table_key("crm.contacts", 2) == CONTACTS
    assert table_key("contacts", 2) is None
    assert table_key("crm.*", 2) is None
    assert allow_subject("crm.contacts.email", 2) == EMAIL
    assert allow_subject("crm.leads.payload$.consumer.phone", 2) == PHONE
    assert allow_subject("crm.leads.payload$.a[x", 2) is None
    assert allow_subject("contacts.email", 2) is None
    assert allow_subject("crm.contacts.", 2) is None
    objects = TableKey(("sys", "obj$"))
    assert allow_subject("sys.obj$.name", 2) == ColumnKey(objects, ColumnName("name"))
    assert allow_subject("sys.obj$.data$.a", 2) == PathKey(
        ColumnKey(objects, ColumnName("data")), "$.a"
    )
    assert allow_subject("crm.t.amount$$.x", 2) == PathKey(
        ColumnKey(TableKey(("crm", "t")), ColumnName("amount$")), "$.x"
    )
    assert allow_subject("crm.fs.files.note", 2, {"crm.fs.files": TableKey(("crm", "fs.files"))})
    assert allowed_kinds({"email": ["%"], "phone": ["%"]}) == ("email", "phone")
    assert allowed_kinds({"email": ["%", "x"]}) is None
    assert allowed_kinds({"iban": ["%"]}) == ("iban",)
    assert allowed_kinds({"ipv4": ["%"]}) is None
    assert allowed_kinds(["%"]) is None
    assert allowed_kinds({}) is None


def test_values_are_written_as_yaml_reads_them() -> None:
    item = Item(
        "anonymize",
        Section(
            (
                Item("a", "line one\nline two"),
                Item("b", []),
                Item("c", Section((), sequence=True)),
                Item("d", ["x", {"y": 1}]),
            )
        ),
    )
    text = "\n".join(emit(item, 0))
    assert yaml.safe_load(text) == {
        "anonymize": {"a": "line one\nline two", "b": [], "c": [], "d": ["x", {"y": 1}]}
    }


SCRIPTS = {
    "UPDATE a SET x = 1;\nCALL tidy();\n": True,
    "no break at the end\nsecond": True,
    "  indented first\nline": True,
    "\nstarts with a break": True,
    "ends with breaks\n\n": False,
    "\n": False,
    "trailing space \nline": False,
    "a tab\there\nline": False,
    "a carriage return\r\nline": False,
    "a line\n...\nthat ends a document": True,
}


@pytest.mark.parametrize(("script", "block"), SCRIPTS.items())
def test_text_with_line_breaks_is_a_literal_block_where_it_can_be(script: str, block: bool) -> None:
    items = (Item("sql", script), Item("hooks", [{"sql": script, "line\nkey": script}, script]))
    lines = [line for item in (*items, Item("after", "x")) for line in emit(item, 0)]
    text = "".join(f"{line}\n" for line in lines)
    expected = {
        "sql": script,
        "hooks": [{"sql": script, "line\nkey": script}, script],
        "after": "x",
    }
    assert yaml.safe_load(text) == expected
    # Breaks kept at the end, and text a block can't hold as it is, stay quoted.
    assert text.startswith("sql: |") is block


# Drift


QA = """\
# The CRM pipeline's QA copy. Hand-written before the survey.
name: crm-qa
sources:
  crm:  # the CRM's MySQL replica
    engine: mysql
    connection:
      dsn:
        env: CRM_DSN
exclude:
  tables:
    - crm.audit_log      # raw logins
    - crm.sessions
    - "*.archived_*"
structure_only:
  - crm.events
  - crm.audit_log      # excluded wins
subset:
  seeds:
    crm.contacts: "id % 10 = 0"
    crm.leads: "created_at >= :as_of - interval 30 day"
  follow:
    down:
      - crm.contacts -> crm.leads
  edges:
    crm.leads.owner_id -> crm.users:
      follow: all
  virtual_fks:
    crm.leads.owner_id -> crm.users.id: {}
    crm.notes.subject_id -> crm.leads.id:   # notes on leads
      when: "subject_type = 'Lead'"
    crm.tickets.contact_id -> crm.contacts: {}   # the parent's key: stays as written
anonymize:
  crm.contacts:
    email:
      faker: email
      unique: true
    first_name: {faker: first_name}
    phone: {format_preserving: {}}
    ssn: {null: {}}
    notes: {scrub: [email, phone_number, person]}
    login:
      expression: "CONCAT('user-', id)"
      where: "role <> 'staff'"
  crm.leads:
    payload:
      paths:
        $.consumer.email: {faker: email}
        $.consumer.phone: {hash: {length: 12}}
        $.items[*].note: {scrub: [person]}
        "$.meta.ip": {null: {}}
  crm.users:
    api_key: {hash: {}}
  tickets:   # a short name: stays as written
    body: {scrub: [email]}
hooks:
  after_transform:
    - sql: "UPDATE crm.users SET password_hash = NULL"
verify:
  pii_scan:
    locales: [us, gb]
    allow:
      crm.users.email: {email: ['%']}           # support addresses
      crm.leads.payload$.source.phone: {phone: ['%']}
      crm.contacts.website: ['%.example.com']
  assertions:
    - name: no staff logins
      sql: "SELECT 1 FROM crm.contacts WHERE login LIKE '%@corp.example'"
replicate:
  using:
    docker-volume: {}
  mode: pool
"""

DEV = """\
extends: crm-qa.yml
name: crm-dev
# Small enough for a laptop.
subset:
  seeds:
    crm.contacts: "id < 50"
store:
  - filesystem:
      path: /srv/datadouble/dev
"""


def accept_all(survey: Survey, events: list[DecisionProposed | QuestionAsked]) -> None:
    for event in events:
        written = survey.append(event)
        if isinstance(written, DecisionProposed):
            current = survey.state.decision(written.subject, Channel(written.choice.channel))
            if current is not None:
                survey.append(
                    DecisionSuperseded(
                        actor=ANA,
                        subject=written.subject,
                        decision=current.id,
                        by=written.seq,
                        reasoning="the spec says otherwise",
                    )
                )
            survey.append(
                DecisionAccepted(
                    actor=ANA, subject=written.subject, decision=written.seq, reasoning="as written"
                )
            )


def as_document(path: Path) -> Mapping[str, object]:
    spec: Spec = read_spec(path).spec
    document = spec.model_dump(mode="json")
    # Order doesn't matter in these lists, and an excluded table has no structure to keep.
    document["exclude"]["tables"] = sorted(spec.exclude.tables)
    document["structure_only"] = sorted(set(spec.structure_only) - set(spec.exclude.tables))
    return document


def test_a_hand_written_spec_round_trips_through_a_survey(survey: Survey, tmp_path: Path) -> None:
    hand, rendered = tmp_path / "hand", tmp_path / "rendered"
    hand.mkdir()
    rendered.mkdir()
    files = {"crm-qa.yml": QA, "crm-dev.yml": DEV}
    for name, text in files.items():
        (hand / name).write_text(text)
    events = drift(survey.state, files)
    assert all(event.actor == UNKNOWN for event in events)
    questions = [event for event in events if isinstance(event, QuestionAsked)]
    assert [question.question.split(",")[0] for question in questions] == [
        "crm-qa.yml anonymizes tickets",
        "crm-qa.yml declares the virtual reference 'crm.tickets.contact_id -> crm.contacts'",
    ]
    reasons = {str(event.subject): event.reasoning for event in events}
    assert reasons["crm.audit_log"] == (
        "crm-qa.yml gives crm.audit_log exclude; the survey has no decision on it"
    )
    assert reasons["crm.notes.subject_id"] == (
        "crm-qa.yml says crm.notes.subject_id refers to"
        ' {"parent":"crm.leads.id","when":"subject_type = \'Lead\'"}; the survey has no decision'
        " on it"
    )
    assert reasons["crm.users.email"] == (
        "crm-qa.yml allows every email finding the PII scan makes in crm.users.email;"
        " the survey has no decision on it"
    )
    accept_all(survey, events)
    for name, spec in render(survey.state).items():
        (rendered / f"{name}.yml").write_text(spec.text(files[f"{name}.yml"]))
    for name in files:
        assert as_document(rendered / name) == as_document(hand / name)
    text = (rendered / "crm-qa.yml").read_text()
    assert text.startswith("# The CRM pipeline's QA copy. Hand-written before the survey.\n")
    assert "  crm:  # the CRM's MySQL replica\n" in text
    # Nothing changed, so every byte stays, and drift's reasoning adds no comment.
    assert text == QA
    assert (rendered / "crm-dev.yml").read_text() == DEV
    again = {name: (rendered / name).read_text() for name in files}
    assert drift(survey.state, again) == []


def test_drift_proposes_each_hand_edit(survey: Survey) -> None:
    sized(survey, "qa", **{"crm.contacts": "id < 100"})
    decide(survey, EMAIL, FAKE_EMAIL)
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    decide(survey, LEADS, DispositionChoice(disposition=Disposition.KEEP))
    decide(survey, NOTES, HandlingChoice(method=Method.KEEP_REAL))
    decide(survey, PHONE, HandlingChoice(method=Method.FALSE_ALARM))
    decide(
        survey,
        PathKey(PAYLOAD, "$.consumer.email"),
        HandlingChoice(method=Method.FALSE_ALARM),
        evidence=(ScanEvidence(scan=Signal.EMAIL),),
    )
    edited = (
        "name: crm-qa\n"
        "subset: {seeds: {crm.contacts: id < 10}}\n"
        "anonymize:\n"
        "  crm.contacts:\n"
        "    email: {hash: {}}\n"
    )
    events = drift(survey.state, {"crm-qa.yml": edited})
    stamp = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC")
    said = [(str(event.subject), stamp.sub("T", event.reasoning or "")) for event in events]
    assert said == [
        (
            "size/qa",
            (
                'crm-qa.yml gives size qa {"seeds":{"crm.contacts":"id < 10"}}; the sizes'
                " decision on size/qa that mapper proposed at T says"
                ' {"seeds":{"crm.contacts":"id < 100"}}'
            ),
        ),
        (
            "crm.audit_log",
            (
                "no spec excludes crm.audit_log or copies it without rows; the disposition"
                " decision on crm.audit_log that mapper proposed at T says"
                ' {"disposition":"exclude"}'
            ),
        ),
        (
            "crm.contacts.email",
            (
                'crm-qa.yml sets crm.contacts.email to {"method":"hash","rule":{"hash":{}}};'
                " the handling decision on crm.contacts.email that mapper proposed at T says"
                ' {"method":"fake","rule":{"faker":"email"}}'
            ),
        ),
        (
            "crm.leads.payload:$.consumer.email",
            (
                "no spec anonymizes crm.leads.payload:$.consumer.email or allows findings in it, so"
                " it keeps real values; the handling decision on"
                " crm.leads.payload:$.consumer.email that mapper proposed at T says"
                ' {"method":"false_alarm"}'
            ),
        ),
    ]


OWNER_ID = ColumnKey(LEADS, ColumnName("owner_id"))
USER_ID = ColumnKey(TableKey(("crm", "users")), ColumnName("id"))


def test_references_render_virtual_fks(survey: Survey) -> None:
    sized(survey)
    decide(survey, OWNER_ID, RelationsChoice(parent=USER_ID), "owner ids are user ids")
    decide(survey, NOTES, RelationsChoice(parent=None))
    subject = ColumnKey(TableKey(("crm", "notes")), ColumnName("subject_id"))
    lead_id = ColumnKey(LEADS, ColumnName("id"))
    decide(survey, subject, RelationsChoice(parent=lead_id, when="subject_type = 'Lead'"))
    decide(survey, SizeKey("dev"), SizesChoice(extends="qa", seeds={"crm.contacts": "id < 5"}))
    specs = render(survey.state)
    assert specs[CRM_QA].text() == (
        "name: crm-qa\n"
        "subset:\n"
        "  # looks right (decision 2)\n"
        "  seeds:\n"
        "    crm.contacts: id < 100\n"
        "  virtual_fks:\n"
        "    # owner ids are user ids (decision 4)\n"
        "    crm.leads.owner_id -> crm.users.id: {}\n"
        "    # looks right (decision 8)\n"
        "    crm.notes.subject_id -> crm.leads.id:\n"
        "      when: subject_type = 'Lead'\n"
    )
    assert "virtual_fks" not in specs[CRM_DEV].text()
    written = "name: crm-dev\nsubset:\n  virtual_fks:\n    crm.a.b -> crm.c.d: {}\n"
    assert "virtual_fks" not in specs[CRM_DEV].text(written)
    # An entry the survey can't hold gives way to the survey's own of the same name.
    written = (
        "name: crm-qa\nsubset:\n  virtual_fks:\n"
        "    crm.leads.owner_id -> crm.users.id: {when: ''}\n"
    )
    document = yaml.safe_load(specs[CRM_QA].text(written))
    assert document["subset"]["virtual_fks"]["crm.leads.owner_id -> crm.users.id"] == {}


@pytest.mark.parametrize(
    ("text", "value", "held"),
    [
        ("crm.leads.owner_id -> crm.users.id", None, RelationsChoice(parent=USER_ID)),
        (
            "crm.leads.owner_id->crm.users.id",
            {"when": "x = 1"},
            RelationsChoice(parent=USER_ID, when="x = 1"),
        ),
        ("crm.leads.owner_id -> crm.users.id", {"when": ""}, None),
        ("crm.leads.owner_id -> crm.users.id", {"when": "x", "other": 1}, None),
        ("crm.leads.owner_id -> crm.users.id", [], None),
        ("crm.leads.owner_id -> crm.users", {}, None),
        ("crm.leads.(a, b) -> crm.users.(id, x)", {}, None),
        ("crm.leads.owner_id", {}, None),
        ("a -> b -> c", {}, None),
        ("leads.owner_id -> crm.users.id", {}, None),
    ],
)
def test_which_virtual_fks_a_survey_holds(
    text: str, value: JsonValue, held: RelationsChoice | None
) -> None:
    found = virtual_reference(text, value, 2)
    assert (None if found is None else found[1]) == held
    if found is not None:
        assert found[0] == OWNER_ID


def test_a_polymorphic_column_refers_to_several_tables(survey: Survey) -> None:
    sized(survey)
    subject = ColumnKey(TableKey(("crm", "notes")), ColumnName("subject_id"))
    lead = RelationParent(parent=ColumnKey(LEADS, ColumnName("id")), when="subject_type = 'Lead'")
    user = RelationParent(parent=USER_ID, when="subject_type = 'User'")
    choice = RelationsChoice(parents=(user, lead))
    assert choice == RelationsChoice(parents=(lead, user))
    decide(survey, subject, choice, "the note model's polymorphic subject")
    text = render(survey.state)[CRM_QA].text()
    assert yaml.safe_load(text)["subset"]["virtual_fks"] == {
        "crm.notes.subject_id -> crm.leads.id": {"when": "subject_type = 'Lead'"},
        "crm.notes.subject_id -> crm.users.id": {"when": "subject_type = 'User'"},
    }
    # The rendered spec reads back as the same decision, so drift finds nothing.
    assert [e for e in drift(survey.state, {"crm-qa.yml": text}) if e.subject == subject] == []
    # One parent for every row and another for some can't both be right.
    unclear = text.replace("crm.users.id:\n      when: subject_type = 'User'", "crm.users.id: {}")
    assert unclear != text
    (asked,) = [e for e in drift(survey.state, {"crm-qa.yml": unclear}) if e.subject == subject]
    assert isinstance(asked, QuestionAsked)
    assert "refers to several columns" in asked.question


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({"parent": "a.b", "parents": [("a.b", "1"), ("a.c", "2")]}, "not both"),
        ({"parents": [("a.b", "1")]}, "two or more"),
        ({"parents": [("a.b", "1"), ("a.b", "2")]}, "names a column twice"),
    ],
)
def test_several_parents_are_each_named_once(given: dict[str, object], message: str) -> None:
    named = TypeAdapter(list[tuple[str, str]]).validate_python(given["parents"])
    parents = [{"parent": parent, "when": when} for parent, when in named]
    with pytest.raises(ValidationError, match=message):
        RelationsChoice.model_validate_json(json.dumps({**given, "parents": parents}))


def test_a_choice_with_one_parent_is_written_as_it_always_was() -> None:
    one = RelationsChoice(parent=USER_ID)
    assert "parents" not in one.model_dump(mode="json")
    assert "parents" not in json.loads(one.model_dump_json(exclude_none=True))


def test_written_virtual_fks_wait_while_a_proposal_is_open(survey: Survey) -> None:
    sized(survey)
    decide(survey, OWNER_ID, RelationsChoice(parent=USER_ID))
    survey.append(
        DecisionProposed(
            actor=UNKNOWN,
            subject=OWNER_ID,
            choice=RelationsChoice(parent=ColumnKey(CONTACTS, ColumnName("id"))),
            reasoning="a hand edit",
        )
    )
    written = (
        "name: crm-qa\n"
        "subset:\n"
        "  virtual_fks:\n"
        "    crm.leads.owner_id -> crm.contacts.id: {}\n"
        "    crm.leads.old_id -> crm.users.id: {}\n"
        "    crm.leads.(a, b) -> crm.users: {}\n"
    )
    document = yaml.safe_load(render(survey.state)[CRM_QA].text(written))
    assert document["subset"]["virtual_fks"] == {
        "crm.leads.owner_id -> crm.contacts.id": {},
        "crm.leads.(a, b) -> crm.users": {},
    }


def test_drift_reads_virtual_fks(survey: Survey) -> None:
    sized(survey)
    decide(survey, OWNER_ID, RelationsChoice(parent=USER_ID))
    events = drift(
        survey.state, {"crm-qa.yml": "name: crm-qa\nsubset: {seeds: {crm.contacts: id < 100}}\n"}
    )
    assert [
        (str(event.subject), event.choice)
        for event in events
        if isinstance(event, DecisionProposed)
    ] == [("crm.leads.owner_id", RelationsChoice(parent=None))]
    two = {
        "crm-qa.yml": (
            "name: crm-qa\nsubset:\n  seeds: {crm.contacts: id < 100}\n"
            "  virtual_fks: {crm.leads.owner_id -> crm.users.id: {}}\n"
        ),
        "crm-dev.yml": (
            "extends: crm-qa.yml\nname: crm-dev\n"
            "subset: {virtual_fks: {crm.leads.owner_id -> crm.contacts.id: {}}}\n"
        ),
    }
    events = drift(survey.state, two)
    questions = [event.question for event in events if isinstance(event, QuestionAsked)]
    disagree = {
        "crm-qa.yml": two["crm-qa.yml"],
        "crm-micro.yml": two["crm-qa.yml"]
        .replace("crm-qa", "crm-micro")
        .replace("users", "contacts"),
    }
    asked = [event for event in drift(survey.state, disagree) if isinstance(event, QuestionAsked)]
    assert [event.subject for event in asked] == [OWNER_ID]
    assert asked[0].question.startswith("crm-micro.yml says crm.leads.owner_id refers to")
    assert questions[0].startswith(
        "crm-dev.yml extends another spec and sets its own subset.virtual_fks"
    )
    assert not [
        event
        for event in events
        if isinstance(event, DecisionProposed) and event.subject == OWNER_ID
    ]


def test_drift_proposes_nothing_twice(survey: Survey) -> None:
    files = {"crm-qa.yml": "name: crm-qa\nexclude:\n  tables: [crm.audit_log]\n"}
    first = drift(survey.state, files)
    for event in first:
        survey.append(event)
    assert drift(survey.state, files) == []
    assert drift(survey.state, {}) == []


def test_drift_asks_what_a_survey_cannot_hold(survey: Survey) -> None:
    files = {
        "qa.yml": "name: crm-qa\n",
        "crm-x.yml": "name: other\n",
        "crm-dev.yml": "extends: crm-gone.yml\nname: crm-dev\n",
        "crm-micro.yml": (
            "extends: crm-qa.yml\nname: crm-micro\nexclude:\n  tables: [crm.x]\n"
            "verify: {pii_scan: {allow: {crm.a.b: ['%']}}}\n"
        ),
        "crm-qa.yml": (
            "name: crm-qa\n"
            "structure_only: [crm.audit_log]\n"
            "anonymize:\n"
            "  crm.contacts: {email: {faker: email}}\n"
            "  crm.leads:\n"
            "    payload: {paths: {$.raw: {paths: {$.email: {faker: email}}}}}\n"
            "verify: {pii_scan: {allow: {crm.contacts.email: {email: ['%']}}}}\n"
        ),
        "crm-staging.yml": (
            "name: crm-staging\n"
            "exclude:\n  tables: [crm.audit_log]\n"
            "anonymize: {crm.contacts: {email: {hash: {}}}}\n"
        ),
    }
    events = drift(survey.state, files)
    questions = [event for event in events if isinstance(event, QuestionAsked)]
    assert [(str(event.subject), event.question.split(".")[0]) for event in questions] == [
        ("None", "crm-x"),
        ("None", "qa"),
        ("size/dev", "crm-dev"),
        ("size/micro", "crm-micro"),
        ("size/micro", "crm-micro"),
        ("crm.audit_log", "crm-qa"),
        ("crm.leads", "crm-qa"),
        ("crm.contacts.email", "crm-qa"),
        ("crm.contacts.email", "crm-qa"),
    ]
    assert questions[3].question.startswith("crm-micro.yml extends another spec and sets its own")
    for event in questions:
        survey.append(event)
    assert [type(event) for event in drift(survey.state, files)].count(QuestionAsked) == 0


def test_drift_follows_renames(survey: Survey) -> None:
    decide(survey, AUDIT, DispositionChoice(disposition=Disposition.EXCLUDE))
    survey.append(
        SubjectRenamed(actor=ANA, subject=TableKey(("crm", "audit")), old=AUDIT, reasoning="moved")
    )
    text = "name: crm-qa\nexclude:\n  tables: [crm.audit_log]\n"
    events = drift(survey.state, {"crm-qa.yml": text})
    assert [str(event.subject) for event in events] == ["size/qa"]
    events = drift(survey.state, {"crm-qa.yml": "name: crm-qa\n"})
    assert [str(event.subject) for event in events] == ["size/qa", "crm.audit"]


def test_drift_refuses_a_spec_whose_rules_do_not_fit(survey: Survey) -> None:
    files = {"crm-qa.yml": "name: crm-qa\nanonymize: {crm.contacts: {email: {fakr: email}}}\n"}
    with pytest.raises(SpecFileError, match=r"crm-qa\.yml: anonymize does not match"):
        drift(survey.state, files)


def test_an_empty_survey_takes_a_spec_with_nothing_to_say(tmp_path: Path) -> None:
    with Survey.create(tmp_path / EVENTS, SpecName("crm"), 2) as created:
        created.append(SessionOpened(actor=REFINE, mode=SessionMode.REFINE, owner=ANA.id))
        events = drift(created.state, {"crm-qa.yml": "name: crm-qa\n"})
    assert [(str(event.subject), type(event)) for event in events] == [
        ("size/qa", DecisionProposed)
    ]


def test_a_cut_renders_as_it_was_chosen_and_drift_reads_it_back(survey: Survey) -> None:
    sized(survey)
    cut = ShortenRule(shorten=ShortenOptions(characters=80))
    decide(survey, EMAIL, HandlingChoice(method=Method.SHORTEN, rule=cut))
    both = ScrubRule(scrub=(ScrubKind.EMAIL,), shorten=ShortenOptions(characters=80))
    decide(survey, NOTES, HandlingChoice(method=Method.SCRUB, rule=both))
    files = {f"{name}.yml": spec.text(None) for name, spec in render(survey.state).items()}
    (text,) = [each for each in files.values() if "shorten" in each]
    rules = yaml.safe_load(text)["anonymize"]["crm.contacts"]
    assert rules["email"] == {"shorten": {"characters": 80}}
    assert rules["notes"] == {"scrub": ["email"], "shorten": {"characters": 80}}
    assert drift(survey.state, files) == []


def test_drift_says_a_cut_beside_an_allow_entry_shortens(survey: Survey) -> None:
    spec = (
        "name: crm-qa\nanonymize:\n  crm.contacts:\n    email:\n      shorten:\n"
        "        characters: 80\nverify:\n  pii_scan:\n    allow:\n"
        '      crm.contacts.email:\n        email: ["%"]\n'
    )
    asked = [e for e in drift(survey.state, {"crm-qa.yml": spec}) if isinstance(e, QuestionAsked)]
    (question,) = asked
    assert question.question.startswith("crm-qa.yml shortens crm.contacts.email and also allows")
