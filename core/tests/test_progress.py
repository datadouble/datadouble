# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Progress lines on standard error while a run works."""

import io
import threading
from typing import override

import pytest

from datadouble import progress
from datadouble.progress import Reporter, Unit


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def fail(clock: Clock) -> None:
    clock.now += 3725
    raise RuntimeError


def lines(stream: io.StringIO) -> list[str]:
    return stream.getvalue().splitlines()


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0.04, "0.0s"), (59.94, "59.9s"), (60, "1m00s"), (754.9, "12m34s"), (11_280, "3h08m")],
)
def test_duration(seconds: float, text: str) -> None:
    assert progress.duration(seconds) == text


def test_stages_steps_and_the_heartbeat() -> None:
    stream, clock = io.StringIO(), Clock()
    reporter = Reporter(stream, heartbeat=60, clock=clock)
    with progress.reporting(reporter):
        progress.step("outside any stage")
        with progress.stage("load [orders]"):
            clock.now += 59
            reporter.beat()  # not quiet for long enough yet
            clock.now += 1
            reporter.beat()  # a stage without a step is still running
            for table in progress.each("loading table", ["shop.orders", "shop.items"]):
                clock.now += 30
                if table == "shop.items":
                    progress.count(1_250_000)
                    clock.now += 90
                    reporter.beat()
                    progress.count(2048, Unit.BYTES)
                    clock.now += 60
                    reporter.beat()
            clock.now += 60
            reporter.beat()  # after the loop, the heartbeat no longer names its last table
        progress.note("transform [orders]: reused, its inputs are unchanged")
        with pytest.raises(RuntimeError), progress.stage("run", "stages plan"):
            fail(clock)
    assert lines(stream) == [
        "[datadouble 00:00:00] outside any stage",
        "[datadouble 00:00:00] load [orders]: started",
        "[datadouble 00:01:00] load [orders]: still running (1m00s in this stage)",
        "[datadouble 00:01:00] load [orders]: loading table 1 of 2, shop.orders",
        "[datadouble 00:01:30] load [orders]: loading table 2 of 2, shop.items",
        (
            "[datadouble 00:03:30] load [orders]: still loading table 2 of 2, shop.items, for"
            " 2m00s, 1,250,000 rows so far (3m30s in this stage)"
        ),
        (
            "[datadouble 00:04:30] load [orders]: still loading table 2 of 2, shop.items, for"
            " 3m00s, 2,048 bytes so far (4m30s in this stage)"
        ),
        "[datadouble 00:05:30] load [orders]: still running (5m30s in this stage)",
        "[datadouble 00:05:30] load [orders]: finished in 5m30s",
        "[datadouble 00:05:30] transform [orders]: reused, its inputs are unchanged",
        "[datadouble 00:05:30] run: started, stages plan",
        "[datadouble 01:07:35] run: failed after 1h02m",
    ]


def test_a_new_step_clears_the_count() -> None:
    stream, clock = io.StringIO(), Clock()
    reporter = Reporter(stream, heartbeat=10, clock=clock)
    with progress.reporting(reporter), progress.stage("extract"):
        progress.item("extracting table", 1, 2, "a")
        progress.count(5)
        progress.item("extracting table", 2, 2, "b")
        clock.now += 10
        reporter.beat()
    assert lines(stream)[-2] == (
        "[datadouble 00:00:10] extract: still extracting table 2 of 2, b, for 10.0s"
        " (10.0s in this stage)"
    )


def test_a_loop_left_early_clears_its_step() -> None:
    stream, clock = io.StringIO(), Clock()
    reporter = Reporter(stream, heartbeat=10, clock=clock)
    with progress.reporting(reporter), progress.stage("transform [all]") as ending:
        for _ in progress.each("anonymizing table", ["a", "b"]):
            break
        clock.now += 10
        reporter.beat()
        ending.outcome = "success"
    assert lines(stream)[-2:] == [
        "[datadouble 00:00:10] transform [all]: still running (10.0s in this stage)",
        "[datadouble 00:00:10] transform [all]: finished in 10.0s, success",
    ]


def test_an_exit_fails_every_open_stage_and_stops_the_heartbeat() -> None:
    stream = io.StringIO()
    reporter = Reporter(stream, heartbeat=0.02)
    with (
        pytest.raises(SystemExit),
        progress.reporting(reporter),
        progress.stage("shop generation g"),
        progress.stage("load [all]"),
    ):
        raise SystemExit(143)
    text = [line.split("] ", 1)[1] for line in lines(stream)]
    assert text[-2].startswith("load [all]: failed after ")
    assert text[-1].startswith("shop generation g: failed after ")
    assert not any(t.name == "datadouble-progress" for t in threading.enumerate())
    progress.step("after the run")  # no reporter is open any more
    assert len(lines(stream)) == len(text)


class BrokenPipe(io.StringIO):
    def flush(self) -> None:
        raise BrokenPipeError


def test_a_broken_pipe_does_not_fail_the_run() -> None:
    with progress.reporting(Reporter(BrokenPipe())), progress.stage("plan"):
        progress.step("planning")


def test_nothing_is_written_without_a_reporter() -> None:
    with progress.reporting(None), progress.stage("plan"):
        progress.step("planning")
        progress.count(3)
        progress.note("a note")
        assert list(progress.each("table", ["a"])) == ["a"]
    stream = io.StringIO()
    reporter = Reporter(stream)
    reporter.count(3, Unit.ROWS)  # outside a stage, there is nothing to count against
    reporter.beat()  # nor anything to say is still running
    reporter.clear()  # nor a step to clear
    assert stream.getvalue() == ""


def test_a_broken_stream_does_not_fail_the_run() -> None:
    stream = io.StringIO()
    stream.close()
    with progress.reporting(Reporter(stream)), progress.stage("plan"):
        progress.step("planning")


class Watched(Reporter):
    """A reporter that says when its heartbeat has written a line."""

    def __init__(self, stream: io.StringIO, heartbeat: float) -> None:
        super().__init__(stream, heartbeat)
        self.written = stream
        self.beaten = threading.Event()

    @override
    def beat(self) -> None:
        super().beat()
        if "still" in self.written.getvalue():
            self.beaten.set()


def test_the_heartbeat_thread() -> None:
    stream = io.StringIO()
    reporter = Watched(stream, heartbeat=0.02)
    with progress.reporting(reporter), progress.stage("verify [all]"):
        progress.step("restoring the physical format")
        assert reporter.beaten.wait(5)
    assert "verify [all]: still restoring the physical format, for " in stream.getvalue()
