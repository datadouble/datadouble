# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A refine session's web view: its files, how they are served, and the API it reads."""

import datetime as dt
import shutil
import subprocess
import zipfile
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


def test_the_web_view_ships_in_the_wheel(tmp_path: Path) -> None:
    assert sorted(ui_assets()) == list(FILES)
    uv = shutil.which("uv")
    assert uv is not None
    subprocess.run(
        [uv, "build", "--wheel", "--package", "datadouble", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    (wheel,) = tmp_path.glob("datadouble-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        for name in FILES:
            assert f"datadouble/survey/ui/{name}" in names
        shipped = archive.read("datadouble/survey/ui/index.html")
    assert shipped == ui_assets()["index.html"].body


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
