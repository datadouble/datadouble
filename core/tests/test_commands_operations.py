# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The non-production commands through the CLI and the JSON API."""

import dataclasses
import io
import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from pydantic import JsonValue
from test_operations import Observed, build, ledgers, make_spec, staged

from datadouble import api, cli
from datadouble.api import ErrorCode
from datadouble.outcome import ExitCode
from datadouble.registry import Registry
from datadouble.replicate import (
    ClaimState,
    Copy,
    FilesystemReplicateSettings,
    FilesystemReplicator,
    Made,
    ReplicateError,
    copies_of,
)
from datadouble.spec import Layout, SpecError, parse_spec
from datadouble.storage import FilesystemStore


@pytest.fixture
def spec_file(tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(api, "installed", lambda: registry)
    path = tmp_path / "shop.yml"
    spec = make_spec(tmp_path, mode="on-demand", size=1)
    text = spec.model_dump_json(by_alias=True, exclude_none=True)
    path.write_text(text, encoding="utf-8")
    assert parse_spec(text) == spec
    return path


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), stdin=io.StringIO(""), stdout=out)
    return code, out.getvalue()


def test_the_whole_non_production_side(spec_file: Path, tmp_path: Path) -> None:
    build(tmp_path, "0000000000010001")
    spec = ("--spec", str(spec_file))
    code, out = run("promote", *spec)
    assert code == ExitCode.SUCCESS
    assert out.startswith(
        "promoted shop/all/fake-18/19700101T000000Z-18.1 (0000000000010001)"
        " to channel latest in filesystem:"
    )
    code, out = run("fetch", *spec, "--group", "all")
    assert out == "shop/all/fake-18: fetched 19700101T000000Z-18.1 (0000000000010001)\n"
    code, out = run("replicate", *spec, "--owner", "mr-7")
    assert code == ExitCode.SUCCESS
    assert out.startswith("replicate: 1 copies recorded\n  made ")
    assert f"  announced to dotenv:{tmp_path / 'clone.env'}" in out
    code, out = run("--json", "copies", *spec)
    (copy,) = json.loads(out)["result"]["copies"]
    assert copy["secrets"] == {}
    code, out = run("announce", *spec, "--owner", "mr-7")
    assert "  claimed " in out
    code, out = run("release", copy["id"], *spec)
    assert "  removed " in out
    assert f"  withdrew dotenv:{tmp_path / 'clone.env'}" in out
    code, out = run("activate", "0000000000010001", *spec)
    assert out == "channel active now points at 0000000000010001\n"
    code, out = run("prune", *spec, "--target", "staging", "--dry-run")
    assert out == "prune: would remove 0 bytes\n"
    code, out = run("prune", *spec, "--target", "store")
    assert out == "prune: removed 0 bytes\n"


CUSTOM = Layout(directory="%{spec}-%{time}-%{version}", file="%{directory}-%{file}")


def test_generations_are_named_by_custom_directories(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "installed", lambda: registry)
    # The spec now names generations another way; every command reads the names
    # each generation recorded.
    layout = (
        "layout:\n  directory: 'renamed-%{id}'\n  file: 'x-%{file}'\n"
        "prune:\n  keep: 1\n  keep_days: 0\n"
    )
    spec_file = tmp_path / "shop.yml"
    spec_file.write_text(
        make_spec(tmp_path, layout, mode="on-demand", size=1).model_dump_json(
            by_alias=True, exclude_none=True
        ),
        encoding="utf-8",
    )
    spec = ("--spec", str(spec_file))
    old = build(tmp_path, "0000000000010001")
    new = build(tmp_path, "0000000000020001", layout=CUSTOM)
    newest = build(tmp_path, "0000000000030001", layout=CUSTOM)
    assert new.identity.directory == "shop-19700101T000000Z-18.1"
    assert newest.identity.directory == "shop-19700101T000000Z-18.1-0001"
    for summary in (old, new):
        code, out = run("promote", *spec, "--generation", summary.identity.directory)
        assert code == ExitCode.SUCCESS
        assert out.startswith(
            f"promoted {summary.identity.location()} ({summary.identity.generation}) to channel"
        )
    export = FilesystemStore(tmp_path / "export")
    assert export.list(f"{new.identity.location()}/") == sorted(
        f"{new.identity.location()}/shop-19700101T000000Z-18.1-{name}"
        for name in ("physical.tar.gz", "sigstore.json", "summary.json", "verify.json")
    )
    code, out = run("fetch", *spec)
    assert out == f"shop/all/fake-18: fetched {new.identity.directory} (0000000000020001)\n"
    staged_new = tmp_path / "staging" / new.identity.location()
    assert sorted(path.name for path in staged_new.iterdir()) == [
        "image",
        "manifest.json",
        "summary.json",
    ]
    run("promote", *spec, "--generation", old.identity.directory)
    run("fetch", *spec)
    code, out = run("activate", new.identity.directory, *spec)
    assert (code, out) == (ExitCode.SUCCESS, "channel active now points at 0000000000020001\n")
    code, out = run("prune", *spec, "--target", "store")
    removed = [line for line in out.splitlines() if line.startswith("  removed")]
    build_store = f"filesystem:{tmp_path / 'build'}"
    assert [line.split(" (", 1)[0] for line in removed] == [
        f"  removed shop/all/fake-18/{old.identity.directory}",
        f"  removed shop/all/fake-18/{new.identity.directory}",
    ]
    assert removed[1].startswith(
        f"  removed shop/all/fake-18/{new.identity.directory} (0000000000020001)"
        f" from {build_store} ("
    )
    assert FilesystemStore(tmp_path / "build").list(f"{new.identity.location()}/") == []
    code, out = run("prune", *spec, "--target", "staging", "--dry-run")
    assert out == "prune: would remove 0 bytes\n"


def test_pools_and_claims(spec_file: Path, tmp_path: Path) -> None:
    pooled = spec_file.read_text().replace('"mode":"on-demand"', '"mode":"pool"')
    spec_file.write_text(pooled, encoding="utf-8")
    build(tmp_path, "0000000000010001")
    spec = ("--spec", str(spec_file))
    run("promote", *spec)
    run("fetch", *spec)
    code, out = run("replicate", *spec, "--no-announce", "--all-at-once")
    assert "announced" not in out
    code, out = run("claim", *spec, "--owner", "dev")
    assert code == ExitCode.SUCCESS
    assert out.splitlines()[1].startswith("  claimed ")
    assert "  announced to dotenv:" in out
    code, out = run("--json", "claim", *spec, "--owner", "dev2", "--no-announce")
    assert json.loads(out)["error"] == "replicate_failed"
    code, out = run("announce", *spec)
    assert "  ready " not in out


def test_dry_runs_build_requests() -> None:
    cases = {
        ("promote", "--spec", "s", "--group", "a", "--generation", "g"): {
            "command": "promote",
            "spec": "s",
            "groups": ["a"],
            "generation": "g",
        },
        ("replicate", "--spec", "s", "--owner", "o", "--all-at-once", "--no-announce"): {
            "command": "replicate",
            "spec": "s",
            "owner": "o",
            "all_at_once": True,
            "announce": False,
        },
        ("release", "a", "b", "--spec", "s", "--expired"): {
            "command": "release",
            "spec": "s",
            "copy_ids": ["a", "b"],
            "expired": True,
        },
        ("prune", "--spec", "s", "--target", "export", "--dry-run"): {
            "command": "prune",
            "spec": "s",
            "target": "export",
            "dry_run": True,
        },
        ("prune", "--spec", "s", "--target", "work", "--work", "/srv/work"): {
            "command": "prune",
            "spec": "s",
            "target": "work",
            "work": "/srv/work",
        },
        ("claim", "--spec", "s", "--owner", "o"): {"command": "claim", "spec": "s", "owner": "o"},
    }
    for argv, expected in cases.items():
        _code, out = run("--dry-run", *argv)
        assert json.loads(out) == expected
        assert not isinstance(api.parse_request(out), api.ErrorResponse)


def test_refusals_and_errors(spec_file: Path, tmp_path: Path) -> None:
    build(tmp_path, "0000000000010001", signed=False)
    code, out = run("promote", "--spec", str(spec_file))
    assert code == ExitCode.FAILURE
    assert out.startswith("error: promote refused: 1 problem\n  promote: ")
    response = api.handle_json(json.dumps({"command": "promote", "spec": str(spec_file)}))
    assert isinstance(response, api.ErrorResponse)
    assert response.error is ErrorCode.PROMOTE_REFUSED
    for request, code_ in (
        ({"command": "fetch", "spec": str(spec_file)}, ErrorCode.STAGING_FAILED),
        ({"command": "release", "spec": str(spec_file)}, ErrorCode.REPLICATE_FAILED),
        ({"command": "prune", "spec": str(spec_file), "target": "export", "dry_run": True}, None),
    ):
        response = api.handle_json(json.dumps(request))
        assert getattr(response, "error", None) is code_


def test_spec_validation() -> None:
    base = "name: shop\nsources: {app: {engine: fake}}\n"
    for extra, problem in (
        ("announce: [{a: {}, b: {}}]", "exactly one adapter"),
        ("signing: {cosign: {}}", "exactly one of `key` or `keyless"),
        ("signing: {cosign: {keyless: true, key: {env: K}}}", "exactly one of `key`"),
        ("trust: {cosign: {identity: me}}", "both `identity` and `issuer`"),
        ("trust: {cosign: {public_key: {env: P}, identity: a, issuer: b}}", "either `public_key`"),
        ("promote: {to: [{x: {}}], channel: Latest}", "lowercase"),
        ("fetch: {from: {x: {}}, staging: /s, channel: Bad}", "lowercase"),
    ):
        with pytest.raises(SpecError) as caught:
            parse_spec(base + extra)
        assert any(problem in message for _, message in caught.value.details), caught.value.details


# Every command that removes a copy withdraws its announcements.


def ledger_spec(tmp_path: Path, announce: str) -> Path:
    """The usual spec with ``announce`` as its entries, written to a file."""
    spec = make_spec(tmp_path, f"announce: {announce}")
    path = tmp_path / "ledger.yml"
    path.write_text(spec.model_dump_json(by_alias=True, exclude_none=True), encoding="utf-8")
    return path


def handled(request: Mapping[str, object], registry: Registry) -> api.Response:
    parsed = api.parse_request(json.dumps(request))
    assert not isinstance(parsed, api.ErrorResponse)
    return api.handle(parsed, registry)


def copies(request: Mapping[str, object], registry: Registry) -> api.CopiesResponse:
    response = handled(request, registry)
    assert isinstance(response, api.CopiesResponse), response
    return response


def returned_first(tmp_path: Path, registry: Registry, count: int = 1) -> Registry:
    """``registry`` with a replicate adapter that sees the first ``count`` copies returned."""
    observed = Observed(
        FilesystemReplicateSettings(path=tmp_path / "copies"), [ClaimState.RETURNED] * count
    )

    def replicator(_settings: Mapping[str, JsonValue]) -> Observed:
        return observed

    return dataclasses.replace(registry, replicators={"filesystem": replicator})


def test_a_replaced_pool_copy_is_withdrawn(tmp_path: Path, registry: Registry) -> None:
    staged(tmp_path, registry, "0000000000010001")
    path = ledger_spec(tmp_path, "[{ledger: {place: a}}]")
    wired = ledgers(registry, [])
    request = {"command": "replicate", "spec": str(path)}
    first = copies(request, wired)
    assert first.announced == tuple(f"ledger:a/{c.id}" for c in first.result.created)
    assert first.withdrawn == ()
    build(tmp_path, "0000000000020001")
    handled({"command": "promote", "spec": str(path)}, wired)
    handled({"command": "fetch", "spec": str(path)}, wired)
    second = copies(request, wired)
    stale = sorted(c.id for c in first.result.created)
    assert sorted(c.id for c in second.result.removed) == stale
    assert sorted(second.withdrawn) == [f"ledger:a/{copy_id}" for copy_id in stale]
    assert second.announced == tuple(f"ledger:a/{c.id}" for c in second.result.created)


def test_a_tidied_returned_copy_is_withdrawn(tmp_path: Path, registry: Registry) -> None:
    staged(tmp_path, registry, "0000000000010001")
    path = ledger_spec(tmp_path, "[{ledger: {place: a}}]")
    wired = ledgers(registry, [])
    made = copies({"command": "replicate", "spec": str(path)}, wired).result.created
    # The adapter sees the first copy returned: claim tidies it away, withdrawing it.
    returning = returned_first(tmp_path, wired)
    taken = copies({"command": "claim", "spec": str(path), "owner": "dev"}, returning)
    assert [c.id for c in taken.result.removed] == [made[0].id]
    assert taken.withdrawn == (f"ledger:a/{made[0].id}",)
    assert [c.id for c in taken.result.created] == [made[1].id]
    assert taken.announced == (f"ledger:a/{made[1].id}",)


def test_release_and_prune_withdraw(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = staged(tmp_path, registry, "0000000000010001", "0000000000020001")
    path = ledger_spec(tmp_path, "[{ledger: {place: a}}]\nprune: {keep_versions: 1}")
    wired = ledgers(registry, [])
    made = copies({"command": "replicate", "spec": str(path)}, wired).result.created
    released = copies({"command": "release", "spec": str(path), "copy_ids": [made[0].id]}, wired)
    assert released.withdrawn == (f"ledger:a/{made[0].id}",)
    # A newer engine version retires the old line's unclaimed pool copies.
    build(tmp_path, "0000000000030001", version="19")
    handled({"command": "promote", "spec": str(path), "generation": "0000000000030001"}, wired)
    assert spec.fetch is not None
    newer = make_spec(tmp_path, "announce: [{ledger: {place: a}}]\nprune: {keep_versions: 1}")
    newer = newer.model_copy(
        update={"fetch": spec.fetch.model_copy(update={"engine_version": "19"})}
    )
    path.write_text(newer.model_dump_json(by_alias=True, exclude_none=True), encoding="utf-8")
    handled({"command": "fetch", "spec": str(path)}, wired)
    dry = handled(
        {"command": "prune", "spec": str(path), "target": "staging", "dry_run": True}, wired
    )
    assert isinstance(dry, api.PruneResponse)
    assert dry.result.copies_removed == (made[1].id,)
    assert dry.result.withdrawn == ()
    monkeypatch.setattr(api, "installed", lambda: wired)
    _code, out = run("prune", "--spec", str(path), "--target", "staging")
    assert out.endswith(f"  removed copy {made[1].id}\n  withdrew ledger:a/{made[1].id}\n")
    assert copies_of(newer) == ()


def test_what_cannot_be_withdrawn_is_reported_after_announcing(
    tmp_path: Path, registry: Registry
) -> None:
    staged(tmp_path, registry, "0000000000010001")
    wired = ledgers(registry, [])
    path = ledger_spec(tmp_path, "[{ledger: {place: a}}]")
    request = {"command": "replicate", "spec": str(path)}
    stale = copies(request, wired).result.created
    build(tmp_path, "0000000000020001")
    handled({"command": "promote", "spec": str(path)}, wired)
    handled({"command": "fetch", "spec": str(path)}, wired)
    ledger_spec(tmp_path, "[{ledger: {place: a, fail_at: withdraw}}]")
    failed = handled(request, wired)
    assert isinstance(failed, api.ErrorResponse)
    assert failed.error is ErrorCode.ANNOUNCE_FAILED
    assert failed.message.startswith("announcements left behind; remove them by hand: ledger:")
    assert all(c.id in failed.message for c in stale)
    # The fresh copies were still announced, and recorded so release finds them.
    fresh = copies_of(make_spec(tmp_path))
    assert {c.generation for c in fresh} == {"0000000000020001"}
    assert all(f"ledger:a/{c.id}" in c.announced["ledger"] for c in fresh)
    # When announcing fails too, one error names both.
    ledger_spec(
        tmp_path,
        "[{ledger: {place: a, fail_at: withdraw}}, {ledger: {place: b, fail_at: announce}}]",
    )
    returning = returned_first(tmp_path, wired)
    both = handled({"command": "claim", "spec": str(path), "owner": "dev"}, returning)
    assert isinstance(both, api.ErrorResponse)
    assert both.message.startswith("b is full; announcements left behind; remove them by hand: ")
    assert fresh[0].id in both.message


def test_copies_destroyed_before_a_failure_are_withdrawn(
    tmp_path: Path, registry: Registry
) -> None:
    staged(tmp_path, registry, "0000000000010001")
    log: list[tuple[str, ...]] = []
    wired = ledgers(registry, log)
    path = ledger_spec(tmp_path, "[{ledger: {place: a}}]")
    claiming = {"command": "claim", "spec": str(path), "owner": "dev"}
    made = copies({"command": "replicate", "spec": str(path)}, wired).result.created
    # Both pool copies come back returned: tidying destroys them, then claim finds
    # nothing to take, and still withdraws them.
    failed = handled(claiming, returned_first(tmp_path, wired, 2))
    assert isinstance(failed, api.ErrorResponse)
    assert failed.message.endswith("has no unclaimed copy; run replicate")
    assert log == [tuple(f"ledger:a/{c.id}" for c in made)]
    # What cannot be withdrawn joins the error.
    again = copies({"command": "replicate", "spec": str(path)}, wired).result.created
    ledger_spec(tmp_path, "[{ledger: {place: a, fail_at: withdraw}}]")
    failed = handled(claiming, returned_first(tmp_path, wired, 2))
    assert isinstance(failed, api.ErrorResponse)
    assert failed.message.startswith("the pool for ")
    assert "; announcements left behind; remove them by hand: ledger: left behind: " in (
        failed.message
    )
    assert all(c.id in failed.message for c in again)


class Brittle(FilesystemReplicator):
    """A replicate adapter that fails to destroy any copy after the first."""

    def __init__(self, settings: FilesystemReplicateSettings) -> None:
        super().__init__(settings)
        self.destroyed = 0

    def destroy(self, copy: Copy) -> None:
        self.destroyed += 1
        if self.destroyed > 1:
            message = "the volume is busy"
            raise ReplicateError(message)
        super().destroy(copy)


def test_prune_withdraws_what_it_retired_before_failing(tmp_path: Path, registry: Registry) -> None:
    spec = staged(tmp_path, registry, "0000000000010001")
    log: list[tuple[str, ...]] = []
    wired = ledgers(registry, log)
    path = ledger_spec(tmp_path, "[{ledger: {place: a, fail_at: withdraw}}]")
    made = copies({"command": "replicate", "spec": str(path)}, wired).result.created
    build(tmp_path, "0000000000030001", version="19")
    handled({"command": "promote", "spec": str(path), "generation": "0000000000030001"}, wired)
    assert spec.fetch is not None
    newer = make_spec(
        tmp_path, "announce: [{ledger: {place: a, fail_at: withdraw}}]\nprune: {keep_versions: 1}"
    )
    newer = newer.model_copy(
        update={"fetch": spec.fetch.model_copy(update={"engine_version": "19"})}
    )
    path.write_text(newer.model_dump_json(by_alias=True, exclude_none=True), encoding="utf-8")
    handled({"command": "fetch", "spec": str(path)}, wired)
    brittle = Brittle(FilesystemReplicateSettings(path=tmp_path / "copies"))

    def replicator(_settings: Mapping[str, JsonValue]) -> Brittle:
        return brittle

    breaking = dataclasses.replace(wired, replicators={"filesystem": replicator})
    failed = handled({"command": "prune", "spec": str(path), "target": "staging"}, breaking)
    assert isinstance(failed, api.ErrorResponse)
    # What the withdrawal left behind joins the error.
    assert failed.message.startswith("the volume is busy; announcements left behind; ")
    # The first copy was destroyed and withdrawn; the second, which failed, is still recorded.
    assert log == [tuple(f"ledger:a/{c.id}" for c in made)]
    (left,) = copies_of(newer)
    # When only the withdrawal fails, the error still says what prune removed.
    failed = handled({"command": "prune", "spec": str(path), "target": "staging"}, wired)
    assert isinstance(failed, api.ErrorResponse)
    assert failed.message.startswith("announcements left behind; ")
    assert failed.message.endswith(f"; prune removed copy {left.id}")


class Full(FilesystemReplicator):
    """A replicate adapter that can make no copies: its disk is full."""

    def create(self, *_args: object, **_options: object) -> Made:
        message = "no space left for a copy"
        raise ReplicateError(message)


def test_replicate_withdraws_what_it_removed_before_failing(
    tmp_path: Path, registry: Registry
) -> None:
    staged(tmp_path, registry, "0000000000010001")
    log: list[tuple[str, ...]] = []
    wired = ledgers(registry, log)
    path = ledger_spec(tmp_path, "[{ledger: {place: a}}]")
    made = copies({"command": "replicate", "spec": str(path)}, wired).result.created
    build(tmp_path, "0000000000020001")
    handled({"command": "promote", "spec": str(path)}, wired)
    handled({"command": "fetch", "spec": str(path)}, wired)
    full = Full(FilesystemReplicateSettings(path=tmp_path / "copies"))

    def replicator(_settings: Mapping[str, JsonValue]) -> Full:
        return full

    # --all-at-once removes the stale copies first, then cannot make fresh ones.
    failing = dataclasses.replace(wired, replicators={"filesystem": replicator})
    request = {"command": "replicate", "spec": str(path), "all_at_once": True}
    failed = handled(request, failing)
    assert isinstance(failed, api.ErrorResponse)
    assert failed.message == "no space left for a copy"
    assert log == [tuple(f"ledger:a/{c.id}" for c in made)]
