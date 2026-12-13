# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Code bases: reading one by git URL or path, its SQL, and adding, rescanning and removing it.

Every repository here is a local one in a temporary directory, read by path or
by a ``file://`` URL, so no test reaches the network.
"""

import dataclasses
import json
import os
import re
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
from test_survey_session import ANA, MAPPER, NEW, Rows

from datadouble.catalog import ColumnKind
from datadouble.names import ColumnName
from datadouble.survey import code
from datadouble.survey.changes import Change, ChangeKind
from datadouble.survey.code import CodeError, Found, Where, check, is_url, references, snapshot
from datadouble.survey.keys import CodeKey, ColumnKey, TableKey
from datadouble.survey.model import (
    Actor,
    ActorKind,
    CodeAdded,
    CodeRemoved,
    CodeUse,
    CodeUseFact,
    DecisionStatus,
    EventEvidence,
    FactContradicted,
    FactObserved,
    HandlingChoice,
    Method,
    Pinning,
    Role,
    StructureFact,
)
from datadouble.survey.rights import ForbiddenError
from datadouble.survey.session import (
    ACTOR,
    AddCode,
    Caller,
    CodeUseFound,
    Decide,
    Note,
    NotFoundError,
    Propose,
    RecordUses,
    Refine,
    Rescanned,
    Written,
)
from datadouble.survey.sql import Reference
from datadouble.survey.state import RefusedError

_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(repository: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repository), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **_IDENTITY},
    )
    return done.stdout.strip()


def commit(repository: Path, files: Mapping[str, str | None]) -> str:
    """Write ``files`` (None removes one) into a repository, commit them, and return the commit."""
    if not (repository / ".git").exists():
        repository.mkdir(parents=True, exist_ok=True)
        git(repository, "init", "--quiet", "--initial-branch=main")
    for name, text in files.items():
        path = repository / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", "change")
    return git(repository, "rev-parse", "HEAD")


APP = {
    "app/models/contact.rb": (
        "class Contact\n"
        "  def self.mailable\n"
        '    find_by_sql("SELECT email, lower(EMAIL) FROM contacts WHERE opted_in = ?")\n'
        "  end\n"
        "end\n"
    ),
    "app/jobs/cleanup.py": (
        '"""Cleanup."""\n'
        "QUERY = '''\n"
        "DELETE FROM sessions\n"
        "WHERE expires_at < %(now)s\n"
        "'''\n"
        'NOTE = "not a query, just text"\n'
        "BROKEN = 'SELECT FROM WHERE'\n"
    ),
    "db/report.sql": (
        "-- the monthly report\nSELECT c.name, l.score\nFROM contacts c\n"
        "JOIN leads l ON l.contact_id = c.id;\n"
    ),
    "spec/contact_spec.rb": 'it { query("UPDATE contacts SET name = 1") }\n',
}


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    found = tmp_path / "web-app"
    commit(found, APP)
    return found


# Locations


@pytest.mark.parametrize(
    ("location", "url"),
    [
        ("https://git.example.com/web-app.git", True),
        ("git@git.example.com:shop/web-app.git", True),
        ("file:///srv/web-app", True),
        ("/srv/checkouts/web-app", False),
        ("web-app", False),
    ],
)
def test_a_location_is_a_git_url_or_a_path(location: str, url: bool) -> None:
    assert is_url(location) is url


@pytest.mark.parametrize(
    ("where", "error"),
    [
        (Where("https://bot:hunter2@git.example.com/a.git"), "can't hold a user name or token"),
        (Where("https://bot@git.example.com/a.git"), "can't hold a user name or token"),
        (Where("ssh://git.example.com/a.git", credentials="TOKEN"), "uses the server's own ssh"),
        (Where("web-app"), "neither a git URL"),
        (Where("/srv/web-app", credentials="TOKEN"), "a directory on the server needs none"),
    ],
)
def test_a_location_that_cant_be_read_safely_is_refused(where: Where, error: str) -> None:
    with pytest.raises(CodeError, match=error):
        check(where)
    check(Where("https://git.example.com/a.git", credentials="TOKEN"))


# Snapshots


def test_a_git_url_is_cloned_once_and_fetched_again(repository: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache" / "web-app.git"
    where = Where(f"file://{repository}", paths=("app/", "db/", "!app/jobs/"))
    first = snapshot(where, cache)
    head = git(repository, "rev-parse", "HEAD")
    assert (first.revision, first.pinned) == (head[:12], Pinning.COMMIT)
    assert [path for path, _ in first.files] == ["app/models/contact.rb", "db/report.sql"]
    newer = commit(repository, {"db/report.sql": None, "app/models/lead.rb": "# leads\n"})
    second = snapshot(where, cache)
    assert second.revision == newer[:12]
    assert [path for path, _ in second.files] == ["app/models/contact.rb", "app/models/lead.rb"]
    # A ref pins the scan to a branch, tag or commit.
    git(repository, "tag", "v1", head)
    tagged = snapshot(Where(f"file://{repository}", ref="v1"), cache)
    assert tagged.revision == head[:12]
    with pytest.raises(CodeError, match="has no branch, tag or commit nowhere"):
        snapshot(Where(f"file://{repository}", ref="nowhere"), cache)
    code.forget(cache)
    assert not cache.exists()


def test_a_fetch_that_fails_says_what_git_said(tmp_path: Path) -> None:
    with pytest.raises(CodeError, match="git failed: "):
        snapshot(Where(f"file://{tmp_path / 'missing'}"), tmp_path / "cache.git")


def test_a_checkout_on_the_server_is_read_at_its_commit(repository: Path) -> None:
    (repository / "app" / "models" / "link.rb").symlink_to(
        repository / "app" / "models" / "contact.rb"
    )
    (repository / "app" / "models" / "big.rb").write_text("#" * (code.LIMIT + 1), encoding="utf-8")
    (repository / "app" / "models" / "data.bin").write_bytes(b"\0\1")
    commit(repository, {})
    (repository / "app" / "models" / "contact.rb").write_text("# uncommitted\n", encoding="utf-8")
    found = snapshot(Where(str(repository), paths=("app/models/",)), repository / "unused")
    assert found.pinned is Pinning.COMMIT
    # What the checkout holds is read as committed, not as edited.
    ((path, text),) = found.files
    assert (path, "find_by_sql" in text) == ("app/models/contact.rb", True)


def test_files_that_arent_a_checkout_are_pinned_by_a_hash(tmp_path: Path) -> None:
    directory = tmp_path / "mounted"
    (directory / ".git").mkdir(parents=True)
    (directory / ".git" / "config").write_text("not a repository\n", encoding="utf-8")
    (directory / "queries").mkdir()
    (directory / "queries" / "a.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (directory / "queries" / "big.sql").write_text("-- " + "x" * code.LIMIT, encoding="utf-8")
    (directory / "queries" / "data.bin").write_bytes(b"\0\1\2")
    (directory / "queries" / "link.sql").symlink_to(directory / "queries" / "a.sql")
    first = snapshot(Where(str(directory)), tmp_path / "unused")
    assert first.pinned is Pinning.FILES
    assert [path for path, _ in first.files] == ["queries/a.sql"]
    assert snapshot(Where(str(directory)), tmp_path / "unused").revision == first.revision
    (directory / "queries" / "big.sql").write_text("-- changed", encoding="utf-8")
    assert snapshot(Where(str(directory)), tmp_path / "unused").revision != first.revision
    with pytest.raises(CodeError, match="is not a git checkout, so it has no ref"):
        snapshot(Where(str(directory), ref="main"), tmp_path / "unused")
    with pytest.raises(CodeError, match="is not a directory on the session's server"):
        snapshot(Where(str(tmp_path / "nothing")), tmp_path / "unused")


def test_a_directory_inside_a_checkout_is_read_as_files(repository: Path) -> None:
    found = snapshot(Where(str(repository / "db")), repository / "unused")
    assert found.pinned is Pinning.FILES
    assert [path for path, _ in found.files] == ["report.sql"]


def test_a_server_without_git_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def nowhere(name: str) -> None:
        del name

    monkeypatch.setattr(code, "locate", nowhere)
    with pytest.raises(CodeError, match="git isn't installed"):
        snapshot(Where("https://git.example.com/a.git"), tmp_path / "cache.git")


# Tokens


def test_a_token_comes_from_the_named_variable_and_reaches_git_only(tmp_path: Path) -> None:
    where = Where("https://git.example.com/a.git", credentials="WEB_APP_TOKEN")
    with pytest.raises(CodeError, match="WEB_APP_TOKEN isn't set on the session's server"):
        snapshot(where, tmp_path / "cache.git", environ={})
    with code.askpass(where, {"WEB_APP_TOKEN": "s3cret"}) as run:
        assert run("--version").startswith("git version")
    helper = tmp_path / "askpass"
    helper.write_text(code.ASKPASS, encoding="utf-8")
    helper.chmod(0o700)
    environ = {**os.environ, "DATADOUBLE_GIT_TOKEN": "s3cret"}
    asked = [
        subprocess.run(
            [str(helper), prompt], capture_output=True, text=True, check=True, env=environ
        ).stdout
        for prompt in ("Username for 'https://git.example.com': ", "Password for 'https://x': ")
    ]
    assert asked == ["x-access-token\n", "s3cret\n"]
    assert "s3cret" not in code.ASKPASS


# The SQL in the files


def test_the_sql_in_a_code_base_is_found_where_it_is_written() -> None:
    found = references(sorted(APP.items()), "postgres")
    places = {(item.path, item.line, item.reference.column, item.reference.use) for item in found}
    contacts, leads, sessions = ("contacts",), ("leads",), ("sessions",)
    assert Found("db/report.sql", 2, Reference((contacts,), None, CodeUse.READ)) in found
    assert ("db/report.sql", 2, "contact_id", CodeUse.JOIN) in places
    assert Found("db/report.sql", 2, Reference((leads,), None, CodeUse.READ)) in found
    assert ("app/models/contact.rb", 3, "email", CodeUse.READ) in places
    assert ("app/models/contact.rb", 3, "opted_in", CodeUse.FILTER) in places
    assert Found("app/jobs/cleanup.py", 3, Reference((sessions,), None, CodeUse.WRITE)) in found
    assert ("app/jobs/cleanup.py", 3, "expires_at", CodeUse.FILTER) in places
    assert ("spec/contact_spec.rb", 1, "name", CodeUse.WRITE) in places
    assert {item.path for item in found} == {
        "db/report.sql",
        "app/models/contact.rb",
        "app/jobs/cleanup.py",
        "spec/contact_spec.rb",
    }


def test_heredocs_and_template_strings_are_read_too() -> None:
    files = [
        ("a.rb", "rows = connection.select_all(<<~SQL)\n  SELECT id FROM leads\nSQL\n"),
        ("b.js", "const q = `SELECT total FROM orders WHERE id = ${id}`;\n"),
    ]
    found = references(files, None)
    assert {(item.path, item.line, item.reference.column) for item in found} == {
        ("a.rb", 2, None),
        ("a.rb", 2, "id"),
        ("b.js", 1, None),
        ("b.js", 1, "total"),
        ("b.js", 1, "id"),
    }


# In a session


CONTACTS = TableKey(("crm", "contacts"))
LEADS = TableKey(("crm", "leads"))
EMAIL = ColumnKey(CONTACTS, ColumnName("email"))
NAME = ColumnKey(CONTACTS, ColumnName("name"))
SCORE = ColumnKey(LEADS, ColumnName("score"))


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows())
    for column in (EMAIL, NAME, SCORE, ColumnKey(LEADS, ColumnName("contact_id"))):
        started.record(
            FactObserved(
                actor=ACTOR,
                subject=column,
                fact=StructureFact(kind=ColumnKind.TEXT, type="text", nullable=True),
            )
        )
    yield started
    started.stop()


def add(refine: Refine, location: str, **more: object) -> Written:
    request = AddCode.model_validate_json(
        json.dumps(
            {"name": "web-app", "location": location, "reasoning": "r", "if_version": 0, **more}
        )
    )
    return refine.add_code(ANA, request)


def uses(written: Written) -> set[tuple[str, str, CodeUse]]:
    found: set[tuple[str, str, CodeUse]] = set()
    for event in written.also:
        if isinstance(event, FactObserved) and isinstance(event.fact, CodeUseFact):
            found.add((str(event.subject), event.fact.path, event.fact.use))
    return found


def test_a_code_base_is_added_by_url_with_its_uses(refine: Refine, repository: Path) -> None:
    added = add(refine, f"file://{repository}", ref="main", paths=["app/", "db/"])
    event = added.event
    assert isinstance(event, CodeAdded)
    head = git(repository, "rev-parse", "HEAD")
    assert event.subject == CodeKey("web-app", head[:12])
    assert (event.ref, event.paths, event.pinned) == ("main", ("app/", "db/"), Pinning.COMMIT)
    assert uses(added) == {
        ("crm.contacts", "db/report.sql", CodeUse.READ),
        ("crm.leads", "db/report.sql", CodeUse.READ),
        ("crm.contacts.name", "db/report.sql", CodeUse.READ),
        ("crm.leads.score", "db/report.sql", CodeUse.READ),
        ("crm.leads.contact_id", "db/report.sql", CodeUse.JOIN),
        ("crm.contacts", "app/models/contact.rb", CodeUse.READ),
        ("crm.contacts.email", "app/models/contact.rb", CodeUse.READ),
    }
    record = refine.state.bases["web-app"]
    assert (record.key, record.added.location) == (event.subject, f"file://{repository}")
    assert (refine.directory / "code" / "web-app.git" / "HEAD").is_file()
    with pytest.raises(RefusedError, match="already in the survey, at"):
        add(refine, f"file://{repository}")
    with pytest.raises(RefusedError, match="neither a git URL"):
        refine.add_code(
            ANA,
            AddCode(name="jobs", location="jobs", reasoning="r", if_version=0),
        )


def test_a_rescan_moves_the_code_base_and_retires_what_it_no_longer_uses(
    refine: Refine, repository: Path
) -> None:
    added = add(refine, str(repository), paths=["db/"])
    key = added.event.subject
    assert isinstance(key, CodeKey)
    assert isinstance(added.event, CodeAdded)
    assert added.event.pinned is Pinning.COMMIT
    same = refine.rescan_code(
        MAPPER, "web-app", Note(reasoning="r", if_version=refine.version(key))
    )
    assert same == Rescanned(key, refine.version(key))
    score = next(
        event.seq
        for event in added.also
        if isinstance(event, FactObserved) and event.subject == SCORE
    )
    resting = refine.propose(
        MAPPER,
        Propose(
            subject=SCORE,
            choice=HandlingChoice(method=Method.KEEP_REAL),
            rests_on=(score,),
            evidence=(EventEvidence(event=score),),
            reasoning="the report reads it",
            if_version=refine.version(SCORE),
        ),
    )
    newer = commit(repository, {"db/report.sql": "SELECT name, email FROM contacts;\n"})
    moved = refine.rescan_code(
        MAPPER, "web-app", Note(reasoning="r", if_version=refine.version(key))
    )
    assert isinstance(moved, Written)
    assert moved.event.subject == CodeKey("web-app", newer[:12])
    contradicted = {
        str(event.subject) for event in moved.also if isinstance(event, FactContradicted)
    }
    assert contradicted == {"crm.leads", "crm.leads.score", "crm.leads.contact_id"}
    # The uses the new revision still has stay, so their facts aren't written twice.
    assert uses(moved) == {("crm.contacts.email", "db/report.sql", CodeUse.READ)}
    assert refine.state.decisions[resting.event.seq].stale
    assert refine.state.decisions[resting.event.seq].status is DecisionStatus.PROPOSED


def test_a_code_base_is_removed_with_its_uses_and_its_clone(
    refine: Refine, repository: Path
) -> None:
    added = add(refine, f"file://{repository}")
    key = added.event.subject
    assert isinstance(key, CodeKey)
    removed = refine.remove_code(
        ANA, "web-app", Note(reasoning="r", if_version=refine.version(key))
    )
    assert removed.event.type == "code.removed"
    assert len([e for e in removed.also if isinstance(e, FactContradicted)]) == len(uses(added))
    assert refine.state.code == {}
    assert "web-app" not in refine.state.bases
    assert not (refine.directory / "code" / "web-app.git").exists()
    with pytest.raises(NotFoundError, match="web-app is not a code base in the survey"):
        refine.rescan_code(ANA, "web-app", Note(reasoning="r", if_version=0))
    # It can come back.
    again = add(refine, f"file://{repository}", if_version=refine.version(key))
    assert again.event.subject == key


def test_an_agent_records_what_the_scan_cant_see(refine: Refine, repository: Path) -> None:
    added = add(refine, str(repository), paths=["db/"])
    key = added.event.subject
    assert isinstance(key, CodeKey)
    found = CodeUseFound(subject=EMAIL, path="app/models/contact.rb", line=2, use=CodeUse.READ)
    recorded = refine.record_code_uses(
        MAPPER,
        RecordUses(
            subject=key,
            uses=(found,),
            reasoning="the model maps it",
            if_version=refine.version(key),
        ),
    )
    assert isinstance(recorded.event, FactObserved)
    assert recorded.event.fact == CodeUseFact(
        code=key, path="app/models/contact.rb", line=2, use=CodeUse.READ
    )
    with pytest.raises(RefusedError, match=r"is at .*, not 0000; record the uses"):
        refine.record_code_uses(
            MAPPER,
            RecordUses(
                subject=CodeKey("web-app", "0000"), uses=(found,), reasoning="r", if_version=0
            ),
        )
    wrong = CodeUseFound(subject=key, path="a.rb", use=CodeUse.READ)
    with pytest.raises(RefusedError, match="not code/web-app@"):
        refine.record_code_uses(
            MAPPER,
            RecordUses(subject=key, uses=(wrong,), reasoning="r", if_version=refine.version(key)),
        )


def test_only_the_current_revision_of_a_code_base_is_removed(refine: Refine) -> None:
    key = CodeKey("jobs", "1a2b")
    with pytest.raises(RefusedError, match="code base jobs is not in the survey, not at 1a2b"):
        refine.record(CodeRemoved(actor=ACTOR, subject=key, reasoning="r"))
    refine.record(CodeAdded(actor=ACTOR, subject=key, reasoning="r"))
    with pytest.raises(RefusedError, match="code base jobs is at 1a2b, not at 0000"):
        refine.record(CodeRemoved(actor=ACTOR, subject=CodeKey("jobs", "0000"), reasoning="r"))


def test_a_code_base_an_agent_added_by_revision_cant_be_rescanned(refine: Refine) -> None:
    key = CodeKey("jobs", "1a2b")
    refine.record(CodeAdded(actor=ACTOR, subject=key, reasoning="as an older survey did"))
    with pytest.raises(RefusedError, match="no location to scan; remove it and add it again"):
        refine.rescan_code(ANA, "jobs", Note(reasoning="r", if_version=refine.version(key)))


def test_only_an_owner_adds_or_removes_a_code_base(refine: Refine, repository: Path) -> None:
    ben = Caller(Actor(id="ben@example.com", kind=ActorKind.HUMAN), Role.CONTRIBUTOR)
    request = AddCode(name="web-app", location=f"file://{repository}", reasoning="r", if_version=0)
    with pytest.raises(ForbiddenError, match="only an owner may add a code base"):
        refine.add_code(ben, request)
    added = refine.add_code(ANA, request)
    key = added.event.subject
    assert isinstance(key, CodeKey)
    # A contributor rescans what an owner added.
    note = Note(reasoning="r", if_version=refine.version(key))
    assert refine.rescan_code(ben, "web-app", note) == Rescanned(key, refine.version(key))
    with pytest.raises(ForbiddenError, match="only an owner may remove a code base"):
        refine.remove_code(ben, "web-app", note)


def _changed(refine: Refine, seq: int) -> tuple[Change, str | None]:
    return next((change, why) for change, why in refine.changes(ANA) if change.id == seq)


def test_adding_and_removing_a_code_base_are_changes_undo_takes_back(
    refine: Refine, repository: Path
) -> None:
    added = add(refine, f"file://{repository}", ref="main")
    key = added.event.subject
    assert isinstance(key, CodeKey)
    change, why = _changed(refine, added.event.seq)
    assert (change.kind, change.code, change.decision, change.before) == (
        ChangeKind.ADD_CODE,
        key,
        None,
        "absent",
    )
    assert change.events == (added.event.seq, *(event.seq for event in added.also))
    assert why is None
    undone = refine.undo(ANA, change.id, Decide(reasoning="r", if_version=refine.version(key)))
    assert isinstance(undone.event, CodeRemoved)
    assert undone.event.undoes == change.id
    assert {e.fact for e in undone.also if isinstance(e, FactContradicted)} == {
        e.seq for e in added.also
    }
    assert refine.state.code == {}
    assert not (refine.directory / "code" / "web-app.git").exists()
    assert _changed(refine, change.id) == (
        dataclasses.replace(change, undone=undone.event.seq),
        "it was already undone",
    )
    # A removal is undone too: the code base comes back where and as it was read,
    # at the revision it left, with its uses.
    again = add(refine, f"file://{repository}", ref="main", if_version=refine.version(key))
    removed = refine.remove_code(
        ANA, "web-app", Note(reasoning="r", if_version=refine.version(key))
    )
    blocked = _changed(refine, again.event.seq)[1]
    assert re.fullmatch(
        f"a later change on code base web-app, by {ANA.actor.id} at "
        r"\d{4}-\d\d-\d\d \d\d:\d\d UTC, came after it; undo that first",
        blocked or "",
    )
    gone, why = _changed(refine, removed.event.seq)
    assert (gone.kind, gone.before, gone.events, why) == (
        ChangeKind.REMOVE_CODE,
        "present",
        (removed.event.seq,),
        None,
    )
    back = refine.undo(ANA, gone.id, Decide(reasoning="r", if_version=refine.version(key)))
    assert isinstance(back.event, CodeAdded)
    assert (back.event.subject, back.event.location, back.event.ref, back.event.undoes) == (
        key,
        f"file://{repository}",
        "main",
        gone.id,
    )
    assert uses(back) == uses(again)
    assert refine.state.code == {"web-app": key.revision}
    assert refine.rescan_code(
        ANA, "web-app", Note(reasoning="r", if_version=refine.version(key))
    ) == Rescanned(key, refine.version(key))


def test_a_code_base_change_the_survey_moved_past_cant_be_undone(refine: Refine) -> None:
    key = CodeKey("jobs", "1a2b")
    added = refine.survey.append(CodeAdded(actor=ANA.actor, subject=key, reasoning="r"))
    refine.record(CodeRemoved(actor=ACTOR, subject=key, reasoning="the session took it out"))
    assert _changed(refine, added.seq)[1] == "code base jobs is no longer in the survey"
    refine.record(CodeAdded(actor=ACTOR, subject=key, reasoning="the session put it back"))
    removed = refine.survey.append(CodeRemoved(actor=ANA.actor, subject=key, reasoning="r"))
    refine.record(CodeAdded(actor=ACTOR, subject=key, reasoning="and back again"))
    assert _changed(refine, removed.seq)[1] == "code base jobs is in the survey again, at 1a2b"
    with pytest.raises(RefusedError, match="undoes a change that isn't before it in the log"):
        refine.survey.append(CodeRemoved(actor=ANA.actor, subject=key, undoes=99, reasoning="r"))
    # Only an owner undoes a code base's change, as only an owner makes one:
    # its maker, once no longer an owner, can't.
    demoted = Caller(ANA.actor, Role.CONTRIBUTOR)
    with pytest.raises(ForbiddenError, match="only an owner may undo a code base's change"):
        refine.undo(demoted, removed.seq, Decide(reasoning="r", if_version=refine.version(key)))
