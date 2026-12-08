# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Progress of a long run, written to standard error as it happens.

A build can run for hours, and its response only arrives at the end. While
it runs, a reporter writes one line per event to standard error: each stage
starting and finishing, each table an adapter works through, and a heartbeat
when nothing else has been written for a while. Standard output is left
alone, so ``--json`` responses stay machine-readable.

Lines are plain text, one event per line, with no carriage returns or
terminal control codes, so they read the same in a terminal and in a CI log.
They carry stage names, table names and counts, never values read from a
database.

The core opens a reporter around a run (:func:`reporting`) and marks its
stages (:func:`stage`). Adapters only call :func:`each`, :func:`item`,
:func:`step` and :func:`count`, which do nothing when no reporter is open.
"""

import threading
import time
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import TextIO

_MINUTE = 60
HEARTBEAT = 60.0
"""Seconds of silence after which the reporter says what it is still doing."""


class Unit(StrEnum):
    """What a running count counts."""

    ROWS = "rows"
    DOCUMENTS = "documents"
    KEYS = "keys"
    RECORDS = "records"
    FILES = "files"
    BYTES = "bytes"
    VALUES = "values"


def duration(seconds: float) -> str:
    """A short, human-readable length of time, such as ``4.2s``, ``12m05s`` or ``3h07m``."""
    if seconds < _MINUTE:
        return f"{seconds:.1f}s"
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m{secs:02d}s"


def _clock_stamp(seconds: float) -> str:
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


@dataclass(slots=True)
class _Stage:
    label: str
    started: float
    step: str = ""
    step_started: float = 0.0
    count: int | None = None
    unit: Unit = Unit.ROWS


class Reporter:
    """Writes progress lines to a stream, with a heartbeat while a stage is quiet.

    Every line starts with ``[datadouble HH:MM:SS]``, the time since the
    reporter opened. The heartbeat runs on its own thread; the lock keeps its
    lines whole and its view of the stages consistent while the run moves on.
    """

    def __init__(
        self,
        stream: TextIO,
        heartbeat: float = HEARTBEAT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Write to ``stream``; say what is still running after ``heartbeat`` quiet seconds."""
        self.stream = stream
        self.heartbeat = heartbeat
        self.clock = clock
        self.opened = clock()
        self.last = self.opened
        self.stages: list[_Stage] = []
        self.lock = threading.RLock()

    def line(self, text: str) -> None:
        """Write one line, stamped with the time since the reporter opened."""
        with self.lock:
            now = self.clock()
            self.last = now
            try:
                self.stream.write(f"[datadouble {_clock_stamp(now - self.opened)}] {text}\n")
                self.stream.flush()
            except (OSError, ValueError):
                # A closed or broken stderr must not fail the build it reports on.
                pass

    def started(self, label: str, detail: str = "") -> None:
        """A stage started; ``detail`` follows the word ``started``."""
        with self.lock:
            self.stages.append(_Stage(label=label, started=self.clock()))
            self.line(f"{label}: started{', ' if detail else ''}{detail}")

    def finished(self, *, failed: bool, outcome: str = "") -> None:
        """The innermost stage finished, or failed; ``outcome`` follows its time."""
        with self.lock:
            stage = self.stages.pop()
            took = duration(self.clock() - stage.started)
            ending = f", {outcome}" if outcome else ""
            verb = "failed after" if failed else "finished in"
            self.line(f"{stage.label}: {verb} {took}{ending}")

    def step(self, text: str) -> None:
        """The innermost stage moved on to ``text``; outside a stage, just write it."""
        with self.lock:
            if not self.stages:
                self.line(text)
                return
            stage = self.stages[-1]
            stage.step = text
            stage.step_started = self.clock()
            stage.count = None
            self.line(f"{stage.label}: {text}")

    def count(self, count: int, unit: Unit) -> None:
        """How far the current step has got; written by the next heartbeat, not now."""
        with self.lock:
            if self.stages:
                stage = self.stages[-1]
                stage.count = count
                stage.unit = unit

    def clear(self) -> None:
        """The innermost stage's step ended, so the heartbeat no longer names it."""
        with self.lock:
            if self.stages:
                stage = self.stages[-1]
                stage.step = ""
                stage.count = None

    def beat(self) -> None:
        """Say what is still running, if nothing was written for a heartbeat."""
        with self.lock:
            now = self.clock()
            if not self.stages or now - self.last < self.heartbeat:
                return
            stage = self.stages[-1]
            if stage.step:
                text = f"still {stage.step}, for {duration(now - stage.step_started)}"
            else:
                text = "still running"
            if stage.count is not None:
                text += f", {stage.count:,} {stage.unit} so far"
            self.line(f"{stage.label}: {text} ({duration(now - stage.started)} in this stage)")

    @contextmanager
    def beating(self) -> Generator[None]:
        """Run the heartbeat on a background thread for the block."""
        stop = threading.Event()
        interval = min(5.0, self.heartbeat / 4)

        def loop() -> None:
            while not stop.wait(interval):
                self.beat()

        thread = threading.Thread(target=loop, name="datadouble-progress", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()


_current: ContextVar[Reporter | None] = ContextVar("datadouble_progress", default=None)


@contextmanager
def reporting(reporter: Reporter | None) -> Generator[None]:
    """Report progress to ``reporter`` for the block; None reports nothing."""
    if reporter is None:
        yield
        return
    token = _current.set(reporter)
    try:
        with reporter.beating():
            yield
    finally:
        _current.reset(token)


@dataclass(slots=True)
class Ending:
    """What the line ending a stage adds after its time, such as the run's outcome."""

    outcome: str = ""


@contextmanager
def stage(label: str, detail: str = "") -> Generator[Ending]:
    """Mark a stage: a line when it starts, and one with how long it took.

    The block may set the yielded :class:`Ending`'s ``outcome`` for the last line.
    """
    ending = Ending()
    reporter = _current.get()
    if reporter is None:
        yield ending
        return
    reporter.started(label, detail)
    try:
        yield ending
    except BaseException:
        reporter.finished(failed=True)
        raise
    reporter.finished(failed=False, outcome=ending.outcome)


def note(text: str) -> None:
    """Write a line that is not part of a stage's progress, such as a reused stage."""
    reporter = _current.get()
    if reporter is not None:
        reporter.line(text)


def step(text: str) -> None:
    """Say what the current stage is doing now, such as ``restoring the physical image``."""
    reporter = _current.get()
    if reporter is not None:
        reporter.step(text)


def count(done: int, unit: Unit = Unit.ROWS) -> None:
    """Record how far the current step has got; the heartbeat reports it.

    Cheap enough to call for every row. Pass a count, never a value.
    """
    reporter = _current.get()
    if reporter is not None:
        reporter.count(done, unit)


def item(action: str, number: int, total: int, name: object) -> None:
    """Say the current stage is on item ``number`` of ``total``: ``loading table 3 of 40, x``.

    For loops that :func:`each` does not fit, such as one that skips items.
    """
    step(f"{action} {number} of {total}, {name}")


def each[T](action: str, items: Sequence[T], name: Callable[[T], object] = str) -> Iterable[T]:
    """Yield ``items``, saying ``<action> <n> of <total>, <name>`` before each one.

    For an adapter's per-table loop: ``for table in each("loading table", tables,
    lambda t: t.table)``. ``name`` must give an object's name, never its contents.
    """
    total = len(items)
    try:
        for number, element in enumerate(items, start=1):
            item(action, number, total, name(element))
            yield element
    finally:
        # Whatever runs after the loop is not the last item.
        reporter = _current.get()
        if reporter is not None:
            reporter.clear()
