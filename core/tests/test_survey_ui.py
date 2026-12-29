# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's web view: its files, how they are served, and the API it reads."""

import datetime as dt
import shutil
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path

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
PAGE = {
    "index.html": '<!doctype html><script type="module" src="ui/page.js"></script>',
    "page.js": "export {};",
    "index.css": ":root {}",
    "inter.woff2": "not really a font",
    "notices.txt": "Licences",
}
"""A stand-in for the page ``make page`` builds, so these tests need no Node."""


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A package directory with the stand-in page in it, where the session looks for its own."""
    (tmp_path / "package" / "page").mkdir(parents=True)
    for name, body in PAGE.items():
        (tmp_path / "package" / "page" / name).write_text(body)

    def packaged(package: str) -> Path:
        assert package == "datadouble.survey"
        return tmp_path / "package"

    monkeypatch.setattr(serving, "files", packaged)
    return tmp_path / "package"


@pytest.fixture
def refine(tmp_path: Path, package: Path) -> Iterator[Refine]:
    del package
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
    assert page.text == PAGE["index.html"]
    module = client.get("/ui/page.js")
    assert module.headers["content-type"] == "text/javascript; charset=utf-8"
    assert module.headers["content-security-policy"] == UI_CSP
    kinds = {
        "index.css": "text/css; charset=utf-8",
        "inter.woff2": "font/woff2",
        "notices.txt": "text/plain; charset=utf-8",
    }
    for name, kind in kinds.items():
        assert client.get(f"/ui/{name}").headers["content-type"] == kind


def test_an_unchanged_file_is_not_sent_again(client: httpx.Client) -> None:
    first = client.get("/ui/page.js")
    tag = first.headers["etag"]
    again = client.get("/ui/page.js", headers={"If-None-Match": tag})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == tag
    assert client.get("/ui/page.js", headers={"If-None-Match": '"other"'}).status_code == 200


def test_the_web_view_has_only_its_own_files(client: httpx.Client) -> None:
    missing = client.get("/ui/secrets.js")
    assert missing.status_code == 404
    assert missing.json()["error"] == "not_found"
    assert client.get("/ui/../serve.py").status_code == 404
    assert client.get("/", headers={"Host": "rebound.example.com"}).status_code == 421


def test_the_web_view_reads_only_its_kinds_of_file(package: Path) -> None:
    (package / "page" / "nested.js").mkdir()
    (package / "page" / "README.md").write_text("not served\n")
    assert sorted(ui_assets()) == sorted(PAGE)


def test_a_checkout_with_no_page_built_says_how_to_build_it(refine: Refine, package: Path) -> None:
    shutil.rmtree(package / "page")
    assert ui_assets() == {}
    with served(application(refine, AsOwner(refine))) as http:
        missing = http.get("/")
        assert missing.status_code == 404
        assert "make page" in missing.json()["message"]
        # The API works without it.
        assert http.get("/me").status_code == 200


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


def test_the_built_page_ships_in_the_wheel() -> None:
    # Checked from the packaging rules rather than by building a wheel: a build
    # needs the build backend from the network and a writable uv cache, and the
    # integration container's test users have neither. The release workflow
    # looks inside the wheel it built.
    config = tomllib.loads((ROOT / "core" / "pyproject.toml").read_text())
    assert config["build-system"]["build-backend"] == "hatchling.build"
    # Git ignores the built page, so hatchling would leave it out: `artifacts`
    # puts it back.
    assert config["tool"]["hatch"]["build"] == {
        "artifacts": ["src/datadouble/survey/page/*"],
        "targets": {"wheel": {"packages": ["src/datadouble"]}},
    }, "hatch's build settings changed: check the web view ships"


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
