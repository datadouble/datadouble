# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``prune --target work``: old generations' work directories."""

import datetime as dt
import errno
import fcntl
import json
import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from datadouble import api
from datadouble.names import Generation
from datadouble.prune import (
    DEFAULT_WORK,
    HEARTBEAT_WINDOW,
    PruneError,
    PruneTarget,
    prune,
    prune_work,
)
from datadouble.registry import Registry
from datadouble.run import RunRecord, locked_elsewhere, running
from datadouble.spec import Spec, parse_spec

T0 = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
OLD, MIDDLE, NEW = "0000000000010001", "0000000000020001", "0000000000030001"
SPEC = "name: shop\nsources:\n  app:\n    engine: fake\n"


def make_spec(retention: str = "prune:\n  keep: 1\n  keep_days: 0\n") -> Spec:
    return parse_spec(SPEC + retention)


def generation(work: Path, name: str, *, spec: str = "shop", days: int = 0) -> Path:
    """A generation directory as a run leaves it, with a little of its output."""
    root = work / "shop" / name
    (root / "extract").mkdir(parents=True)
    (root / "extract" / "rows").write_bytes(b"x" * 10)
    record = RunRecord(
        generation=Generation(name),
        spec=spec,
        created_at=T0 + dt.timedelta(days=days),
    )
    (root / "run.json").write_text(record.model_dump_json(), encoding="utf-8")
    return root


def later(days: int) -> dt.datetime:
    return T0 + dt.timedelta(days=days)


def test_prune_keeps_the_newest_generations(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, MIDDLE, NEW):
        generation(work, name)
    spec = make_spec()
    report = prune_work(spec, registry, work, dry_run=True)
    assert [p.generation for p in report.removed] == [OLD, MIDDLE]
    assert {p.location for p in report.removed} == {str(work / "shop")}
    assert {p.prefix for p in report.removed} == {"shop"}
    assert report.bytes > 20
    assert sorted(p.name for p in (work / "shop").iterdir()) == [OLD, MIDDLE, NEW]
    done = prune_work(spec, registry, work)
    assert [p.generation for p in done.removed] == [OLD, MIDDLE]
    assert [p.name for p in (work / "shop").iterdir()] == [NEW]
    assert prune_work(spec, registry, work).removed == ()


def test_prune_keeps_recent_generations(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    generation(work, OLD)
    generation(work, MIDDLE, days=5)
    generation(work, NEW, days=6)
    spec = make_spec("prune:\n  keep: 1\n  keep_days: 3\n")
    report = prune_work(spec, registry, work, clock=lambda: later(7))
    assert [p.generation for p in report.removed] == [OLD]


def test_prune_leaves_what_is_not_a_generation(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, MIDDLE, NEW):
        generation(work, name)
    base = work / "shop"
    (base / "notes.txt").write_text("keep me", encoding="utf-8")
    (base / "scratch").mkdir()
    # A generation ID with no run record, another spec's record, a record naming
    # another generation, an unreadable record, and a link to a generation.
    (base / "0000000000000001").mkdir()
    generation(work, "0000000000000002", spec="other")
    stray = generation(work, "0000000000000003")
    (stray / "run.json").write_text(
        (base / OLD / "run.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (generation(work, "0000000000000004") / "run.json").write_text("{", encoding="utf-8")
    (base / "0000000000000005").symlink_to(base / OLD)
    (base / "0000000000000006.pruning-x").write_text("a file", encoding="utf-8")
    report = prune_work(make_spec(), registry, work)
    assert [p.generation for p in report.removed] == [OLD, MIDDLE]
    assert sorted(p.name for p in base.iterdir()) == [
        "0000000000000001",
        "0000000000000002",
        "0000000000000003",
        "0000000000000004",
        "0000000000000005",
        "0000000000000006.pruning-x",
        NEW,
        "notes.txt",
        "scratch",
    ]


def test_prune_without_a_work_directory(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = prune_work(make_spec(), registry, tmp_path / "nowhere")
    assert report.removed == ()
    # Without a work directory named, prune uses run's default.
    monkeypatch.chdir(tmp_path)
    for name in (OLD, NEW):
        generation(DEFAULT_WORK, name)
    report = prune(make_spec(), registry, PruneTarget.WORK, dry_run=True)
    assert [p.generation for p in report.removed] == [OLD]


def test_prune_never_removes_a_running_generation(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, MIDDLE, NEW):
        generation(work, name)
    # Another process's lock: flock locks belong to the open file, so a second
    # open of the same file in this process conflicts as another process's would.
    with running(work / "shop" / OLD) as held:
        assert held
        dry = prune_work(make_spec(), registry, work, dry_run=True)
        report = prune_work(make_spec(), registry, work)
    assert [p.generation for p in dry.removed] == [MIDDLE]
    assert [p.generation for p in report.removed] == [MIDDLE]
    assert (work / "shop" / OLD / "run.json").is_file()
    # Unlocked again, a dry run probes the lock and leaves it free.
    assert [
        p.generation for p in prune_work(make_spec(), registry, work, dry_run=True).removed
    ] == [OLD]
    assert not locked_elsewhere(work / "shop" / OLD)


def test_a_dry_run_writes_nothing(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, NEW):
        generation(work, name)
    before = sorted(str(p.relative_to(work)) for p in work.rglob("*"))
    report = prune_work(make_spec(), registry, work, dry_run=True)
    assert [p.generation for p in report.removed] == [OLD]
    assert sorted(str(p.relative_to(work)) for p in work.rglob("*")) == before
    assert not (work / "shop" / OLD / "run.lock").exists()


def test_prune_leaves_a_generation_with_a_recent_heartbeat(
    tmp_path: Path, registry: Registry
) -> None:
    work = tmp_path / "work"
    for name in (OLD, MIDDLE, NEW):
        generation(work, name)
    # A run on another machine, where locks are not shared, beats; a crashed one stopped.
    (work / "shop" / OLD / "heartbeat").touch()
    stale = work / "shop" / MIDDLE / "heartbeat"
    stale.touch()
    old = (dt.datetime.now(tz=dt.UTC) - HEARTBEAT_WINDOW - dt.timedelta(minutes=1)).timestamp()
    os.utime(stale, (old, old))
    report = prune_work(make_spec(), registry, work)
    assert [p.generation for p in report.removed] == [MIDDLE]
    assert (work / "shop" / OLD).is_dir()


def no_locks(*_arguments: object) -> None:
    raise OSError(errno.ENOLCK, os.strerror(errno.ENOLCK))


def test_prune_without_file_locks_removes_nothing(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    for name in (OLD, NEW):
        generation(work, name)
    left = work / "shop" / f"{MIDDLE}.pruning-1234abcd"
    generation(work, MIDDLE).rename(left)
    (work / "shop" / OLD / "run.lock").touch()
    monkeypatch.setattr(fcntl, "flock", no_locks)
    for dry_run in (True, False):
        with pytest.raises(PruneError, match="does not support file locks") as raised:
            prune_work(make_spec(), registry, work, dry_run=dry_run)
        assert str(raised.value).endswith("Prune removed nothing")
    assert sorted(p.name for p in (work / "shop").iterdir()) == [
        OLD,
        MIDDLE + ".pruning-1234abcd",
        NEW,
    ]


def test_what_goes_while_prune_works_is_no_failure(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    for name in (OLD, NEW):
        generation(work, name)
    remove = shutil.rmtree

    def raced(
        path: Path, *, onexc: Callable[[Callable[..., object], str, BaseException], None]
    ) -> None:
        # Another prune removes it first.
        remove(path)
        remove(path, onexc=onexc)

    monkeypatch.setattr(shutil, "rmtree", raced)
    assert [p.generation for p in prune_work(make_spec(), registry, work).removed] == [OLD]
    generation(work, OLD)
    walk = os.walk

    def vanishing(root: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        for directory, directories, names in walk(root):
            yield directory, directories, [*names, "gone"]

    monkeypatch.setattr(os, "walk", vanishing)
    report = prune_work(make_spec(), registry, work, dry_run=True)
    assert [p.bytes for p in report.removed] == [
        10 + len((work / "shop" / OLD / "run.json").read_bytes())
    ]


def test_prune_finishes_what_an_earlier_prune_left(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    generation(work, NEW)
    left = work / "shop" / f"{OLD}.pruning-1234abcd"
    generation(work, OLD).rename(left)
    report = prune_work(make_spec(), registry, work, dry_run=True)
    assert [p.generation for p in report.removed] == [OLD]
    assert left.is_dir()
    prune_work(make_spec(), registry, work)
    assert [p.name for p in (work / "shop").iterdir()] == [NEW]


@pytest.mark.skipif(os.geteuid() == 0, reason="root removes whatever it likes")
def test_prune_reports_what_it_cannot_remove(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, MIDDLE, NEW):
        generation(work, name)
    # The engine's data directory, as if another user owned it.
    locked = work / "shop" / OLD / "extract"
    locked.chmod(0o500)
    try:
        with pytest.raises(PruneError) as raised:
            prune_work(make_spec(), registry, work)
    finally:
        for path in (work / "shop").iterdir():
            if path.name.startswith(OLD):
                (path / "extract").chmod(0o700)
    message = str(raised.value)
    assert "rows" in message
    assert "Permission denied" in message
    assert "run prune as that user" in message
    assert message.endswith("Prune removed shop/0000000000020001")
    # The next prune finishes it.
    prune_work(make_spec(), registry, work)
    assert [p.name for p in (work / "shop").iterdir()] == [NEW]


@pytest.mark.skipif(os.geteuid() == 0, reason="root removes whatever it likes")
def test_prune_reports_a_directory_it_cannot_move(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, NEW):
        generation(work, name)
    (work / "shop").chmod(0o500)
    try:
        with pytest.raises(PruneError, match=r"0000000000010001: Permission denied") as raised:
            prune_work(make_spec(), registry, work)
    finally:
        (work / "shop").chmod(0o700)
    assert str(raised.value).endswith("Prune removed nothing")


def test_prune_work_through_the_api(tmp_path: Path, registry: Registry) -> None:
    work = tmp_path / "work"
    for name in (OLD, NEW):
        generation(work, name)
    spec = tmp_path / "shop.yml"
    spec.write_text(SPEC + "prune:\n  keep: 1\n  keep_days: 0\n", encoding="utf-8")
    request = {
        "command": "prune",
        "spec": str(spec),
        "target": "work",
        "work": str(work),
        "dry_run": True,
    }
    response = api.handle_json(json.dumps(request), registry)
    assert isinstance(response, api.PruneResponse)
    assert [p.generation for p in response.result.removed] == [OLD]
    assert (work / "shop" / OLD).is_dir()
    refused = api.handle_json(json.dumps({**request, "target": "store"}), registry)
    assert isinstance(refused, api.ErrorResponse)
    assert refused.details[0].problem.endswith("which only target work prunes")


def test_prune_work_defaults_to_runs_work_directory(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (OLD, NEW):
        generation(DEFAULT_WORK, name)
    spec = tmp_path / "shop.yml"
    spec.write_text(SPEC + "prune:\n  keep: 1\n  keep_days: 0\n", encoding="utf-8")
    request = {"command": "prune", "spec": str(spec), "target": "work", "dry_run": True}
    response = api.handle_json(json.dumps(request), registry)
    assert isinstance(response, api.PruneResponse)
    assert [p.generation for p in response.result.removed] == [OLD]
