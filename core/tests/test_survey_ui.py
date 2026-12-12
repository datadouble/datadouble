# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's web view: its files, how they are served, and the API it reads."""

import datetime as dt
import fnmatch
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath

import httpx
import pytest
from test_survey_inquiries import Source
from test_survey_serve import (
    EMAIL,
    HANDLING,
    event,
    get,
    items,
    number,
    read_frames,
    served,
    text,
    write,
)
from test_survey_session import NEW, Rows

from datadouble.survey import serve as serving
from datadouble.survey.access import TokenAuth, Tokens
from datadouble.survey.keys import SubjectKey
from datadouble.survey.serve import UI_CSP, AsOwner, application, ui_assets
from datadouble.survey.session import Refine
from datadouble.survey.state import State

ROOT = Path(__file__).resolve().parents[2]
FILES = ("api.js", "app.css", "app.js", "index.html", "model.js", "sync.js")


@pytest.fixture
def refine(tmp_path: Path) -> Iterator[Refine]:
    started = Refine.start(tmp_path / "state", NEW, Rows(Source()))
    yield started
    started.wait_for_inquiries(10)
    started.stop()


@pytest.fixture
def client(refine: Refine) -> Iterator[httpx.Client]:
    with served(application(refine, AsOwner(refine))) as found:
        yield found


def test_the_page_is_served_with_a_strict_policy(client: httpx.Client) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert page.headers["content-security-policy"] == UI_CSP
    assert "script-src 'self';" in UI_CSP
    assert "'unsafe-inline'" not in UI_CSP
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["cache-control"] == "no-cache"
    assert '<script type="module" src="ui/app.js"></script>' in page.text
    module = client.get("/ui/model.js")
    assert module.headers["content-type"] == "text/javascript; charset=utf-8"
    assert module.headers["content-security-policy"] == UI_CSP
    assert client.get("/ui/app.css").headers["content-type"] == "text/css; charset=utf-8"


def test_an_unchanged_file_is_not_sent_again(client: httpx.Client) -> None:
    first = client.get("/ui/app.js")
    tag = first.headers["etag"]
    again = client.get("/ui/app.js", headers={"If-None-Match": tag})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == tag
    assert client.get("/ui/app.js", headers={"If-None-Match": '"other"'}).status_code == 200


def test_the_web_view_has_only_its_own_files(client: httpx.Client) -> None:
    missing = client.get("/ui/secrets.js")
    assert missing.status_code == 404
    assert missing.json()["error"] == "not_found"
    assert client.get("/ui/../serve.py").status_code == 404
    assert client.get("/", headers={"Host": "rebound.example.com"}).status_code == 421


def test_the_web_view_reads_only_its_kinds_of_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui = tmp_path / "ui"
    (ui / "nested.js").mkdir(parents=True)
    (ui / "README.md").write_text("not served\n")
    (ui / "index.html").write_text("<!doctype html>\n")

    def packaged(package: str) -> Path:
        assert package == "datadouble.survey"
        return tmp_path

    monkeypatch.setattr(serving, "files", packaged)
    assert list(ui_assets()) == ["index.html"]


def test_a_browser_signs_in_on_the_page(refine: Refine) -> None:
    tokens, secret = Tokens.open(refine.directory, refine.owner)
    assert secret is not None
    with served(application(refine, TokenAuth(tokens))) as http:
        # The page itself holds nothing about the survey, and tells a stranger how to sign in.
        assert http.get("/").status_code == 200
        assert http.get("/me").status_code == 401
        signed = http.get(f"/?token={secret}")
        assert signed.status_code == 303
        assert signed.headers["location"] == "/"
        assert http.get("/").status_code == 200
        assert http.get("/me").json()["role"] == "owner"
        assert http.get("/?token=ddr_nope").status_code == 401


def test_a_summary_says_who_decided_and_when(client: httpx.Client) -> None:
    proposed = write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING)
    seq = number(event(proposed)["seq"])
    accepted = event(write(client, f"/decisions/{seq}/accept", EMAIL))
    (summary,) = items(get(client, "/subjects")["subjects"])
    (live,) = items(summary["live"])
    assert live == {
        "id": seq,
        "channel": "handling",
        "status": "accepted",
        "choice": {**HANDLING, "rule": {"faker": "email", "unique": False}},
        "by": {"id": "ana@example.com", "kind": "human"},
        "at": live["at"].value,
        "reviewed": True,
        "review": "reviewed",
        "stale": False,
    }
    when = dt.datetime.fromisoformat(text(live["at"]))
    assert when == dt.datetime.fromisoformat(text(accepted["at"]))
    detail = get(client, f"/subjects/{EMAIL}")
    trail = items(detail["events"])
    assert [(number(e["seq"]), text(e["type"])) for e in trail] == [
        (seq, "decision.proposed"),
        (number(accepted["seq"]), "decision.accepted"),
    ]
    assert trail[1]["reasoning"] == "as the code shows"


def test_an_event_source_resumes_from_its_last_event_id(client: httpx.Client) -> None:
    for column in ("email", "name"):
        key = f"crm.contacts.{column}"
        write(client, "/decisions", key, subject=key, choice=HANDLING)
    write(client, "/close", None)
    # A browser reconnects to the URL it first opened, with the header saying where it got to.
    headers = {"Last-Event-ID": "3"}
    with client.stream("GET", "/events/stream?since=1", headers=headers) as response:
        frames = read_frames(response.iter_lines(), 10)
    assert [frame["id"] for frame in frames] == ["4"]
    with client.stream("GET", "/events/stream?since=2", headers={"Last-Event-ID": ""}) as response:
        assert [frame["id"] for frame in read_frames(response.iter_lines(), 10)] == ["3", "4"]


_UI = ROOT / "core" / "src" / "datadouble" / "survey" / "ui"


def _ignored(pattern: str, relative: PurePosixPath) -> bool:
    """Whether a .gitignore line matches a file or one of its directories.

    Like git, a pattern with a slash before its end is anchored to the
    .gitignore's directory, and one without matches any part of the path.
    ``fnmatch`` lets ``*`` cross slashes, so this errs toward matching.
    """
    pattern = pattern.strip()
    if not pattern or pattern.startswith(("#", "!")):
        return False
    anchored = "/" in pattern.rstrip("/")
    pattern = pattern.strip("/")
    if anchored:
        whole = str(relative)
        return fnmatch.fnmatch(whole, pattern) or fnmatch.fnmatch(whole, f"{pattern}/*")
    return any(fnmatch.fnmatch(part, pattern) for part in relative.parts)


def test_the_web_view_ships_in_the_wheel() -> None:
    # Checked from the packaging rules rather than by building a wheel: a build
    # needs the build backend from the network and a writable uv cache, and the
    # integration container's test users have neither.
    assert sorted(path.name for path in _UI.iterdir()) == list(FILES)
    # importlib.resources finds every one, and each is a kind the session serves.
    assert sorted(ui_assets()) == list(FILES)
    config = tomllib.loads((ROOT / "core" / "pyproject.toml").read_text())
    assert config["build-system"]["build-backend"] == "hatchling.build"
    build = config["tool"]["hatch"]["build"]
    # The wheel packs src/datadouble whole. An exclude, only-include, sources or
    # force-include rule could leave the web view out: check it here if one comes.
    assert set(build) == {"targets"}, "hatch's build settings changed: check the web view ships"
    assert build["targets"] == {"wheel": {"packages": ["src/datadouble"]}}, (
        "the wheel's packaging rules changed: check the web view ships"
    )
    assert _UI.is_relative_to(ROOT / "core" / "src" / "datadouble")
    # Hatchling leaves out what git ignores: no .gitignore on the way down may match.
    for name in FILES:
        file = _UI / name
        for directory in (path for path in file.parents if path.is_relative_to(ROOT)):
            ignore = directory / ".gitignore"
            if ignore.is_file():
                relative = PurePosixPath(file.relative_to(directory).as_posix())
                for line in ignore.read_text().splitlines():
                    assert not _ignored(line, relative), f"{ignore} ignores {relative}: {line!r}"


def test_a_gitignore_line_is_read_as_git_reads_it() -> None:
    path = PurePosixPath("core/src/datadouble/survey/ui/app.js")
    assert _ignored("*.js", path)
    assert _ignored("ui/", path)
    assert _ignored("/core/src", path)
    assert _ignored("core/src/datadouble/survey/ui/app.js", path)
    assert not _ignored("dist/", path)
    assert not _ignored("# *.js", path)
    assert not _ignored("!app.js", path)
    assert not _ignored("", path)
    assert not _ignored("/src", path)


def _no_scan(state: State) -> Mapping[SubjectKey, Mapping[str, int]]:
    del state
    message = "one subject's details read the whole state's current decisions"
    raise AssertionError(message)


def test_one_subjects_details_read_only_its_own_decisions(
    client: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = number(event(write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING))["seq"])
    write(client, f"/decisions/{first}/accept", EMAIL)
    rival = number(event(write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING))["seq"])
    write(client, f"/decisions/{first}/supersede", EMAIL, by=rival)
    write(client, f"/decisions/{rival}/accept", EMAIL)
    rejected = number(
        event(write(client, "/decisions", EMAIL, subject=EMAIL, choice=HANDLING))["seq"]
    )
    write(client, f"/decisions/{rejected}/reject", EMAIL)
    (listed,) = items(get(client, "/subjects")["subjects"])
    assert listed["current"] == {"handling": rival}
    monkeypatch.setattr(serving, "_currents", _no_scan)
    assert get(client, f"/subjects/{EMAIL}")["current"] == {"handling": rival}
