# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from datadouble_conformance.engine import files_holding, wait_for_stage


def test_a_run_that_stops_early_fails(tmp_path: Path) -> None:
    process = subprocess.Popen([sys.executable, "-c", "pass"], text=True)
    process.wait()
    with pytest.raises(AssertionError, match="never reached transform"):
        wait_for_stage(tmp_path, "transform", process)


def test_a_reached_stage_is_found(tmp_path: Path) -> None:
    (tmp_path / "g1" / "transform").mkdir(parents=True)
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], text=True)
    try:
        assert wait_for_stage(tmp_path, "transform", process) == tmp_path / "g1"
    finally:
        process.kill()
        process.wait()


class _FakeProcess:
    """A process that exits at its second poll, first doing ``on_exit``."""

    def __init__(self, on_exit: Callable[[], None], output: str) -> None:
        self.returncode: int | None = None
        self._on_exit = on_exit
        self._output = output
        self._polls = 0

    def poll(self) -> int | None:
        self._polls += 1
        if self._polls >= 2 and self.returncode is None:
            self._on_exit()
            self.returncode = 3
        return self.returncode

    def communicate(self, *, timeout: float | None = None) -> tuple[str | None, str | None]:
        del timeout
        return self._output, None


def test_a_stage_reached_just_before_the_run_exits_is_found(tmp_path: Path) -> None:
    stage = tmp_path / "g1" / "transform"
    process = _FakeProcess(lambda: stage.mkdir(parents=True), "")
    assert wait_for_stage(tmp_path, "transform", process) == tmp_path / "g1"


def test_a_run_that_exits_early_reports_its_status_and_output(tmp_path: Path) -> None:
    output = "".join(f"line {n}\n" for n in range(30))
    process = _FakeProcess(lambda: None, output)
    with pytest.raises(AssertionError) as caught:
        wait_for_stage(tmp_path, "transform", process)
    message = str(caught.value)
    assert "never reached transform" in message
    assert "exited with status 3" in message
    assert message.endswith("line 10\n" + "\n".join(f"line {n}" for n in range(11, 30)))
    assert "line 9\n" not in message


class _HeldOpen(_FakeProcess):
    """A process whose output another program it started still holds open."""

    def communicate(self, *, timeout: float | None = None) -> tuple[str | None, str | None]:
        command = "run"
        raise subprocess.TimeoutExpired(command, timeout or 0)


def test_output_held_open_by_another_program_is_not_waited_for(tmp_path: Path) -> None:
    process = _HeldOpen(lambda: None, "")
    with pytest.raises(AssertionError, match="could not be read"):
        wait_for_stage(tmp_path, "transform", process)


class _Running(_FakeProcess):
    """A process that never exits."""

    def poll(self) -> int | None:
        return None


def _no_sleep(seconds: float) -> None:
    del seconds


def test_a_run_past_the_deadline_is_reported_as_still_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter([0.0, 0.0, 901.0])
    monkeypatch.setattr("datadouble_conformance.engine.time.monotonic", lambda: next(clock))
    monkeypatch.setattr("datadouble_conformance.engine.time.sleep", _no_sleep)
    with pytest.raises(AssertionError, match="never reached transform and is still running"):
        wait_for_stage(tmp_path, "transform", _Running(lambda: None, ""))


def test_files_holding_a_value_are_found_in_either_encoding(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "redo").write_bytes(b"\x00old canary-1 value\x00")
    (tmp_path / "data.mdf").write_bytes(b"\x01" + "canary-1".encode("utf-16-le"))
    (tmp_path / "users.dbf").write_bytes("canary-1".encode("utf-16-be"))
    (tmp_path / "clean").write_bytes(b"replaced")
    assert files_holding(tmp_path, "canary-1") == ["data.mdf", "logs/redo", "users.dbf"]
