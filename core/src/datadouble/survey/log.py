# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The survey's log, ``events.jsonl``: reading it, replaying it, and appending to it.

The log is one JSON object a line. The first line is the :class:`Header`;
each line after it is one event. Each event's ``prev`` is the SHA-256 of the
line before it, as written, so changing, dropping or reordering a line breaks
the chain at the next one.

An append writes the line and its newline straight to the file, with no
buffer in between, and syncs the file to disk before it returns. One process
at a time has a log open: opening it takes an exclusive lock on the file,
and a second process that tries gets :class:`LogLockedError`.

A line that doesn't end in a newline was never acknowledged, so a log whose
last line is cut short lost nothing anyone saw: replay drops that line and
says so. Any other break, such as a line that isn't an event, a gap in the
sequence numbers, a hash that doesn't match, or an event the rules don't
allow, refuses the whole log and names the event.
"""

import datetime as dt
import fcntl
import hashlib
import os
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import BinaryIO, Self

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from datadouble import progress
from datadouble.names import FileDigest, SpecName
from datadouble.survey.model import FORMAT_VERSION, Event, Header, KeyContext
from datadouble.survey.state import RefusedError, State, SurveyError

EVENTS = "events.jsonl"
"""The log's file name in a survey's directory."""

EVENT: TypeAdapter[Event] = TypeAdapter(Event)
"""Reads and writes any event. Reading needs a :class:`KeyContext`."""


class FormatVersionError(SurveyError):
    """A log written in a format this release doesn't read."""


class LogLockedError(SurveyError):
    """A log another process has open."""


class BrokenLogError(SurveyError):
    """A log whose hash chain is broken, or whose events the rules don't allow."""

    def __init__(self, path: Path | str, seq: int, reason: str) -> None:
        """A break at event ``seq`` (0 for the header) of the log at ``path``, a file or URL."""
        self.path = path
        self.seq = seq
        where = "its header" if seq == 0 else f"event {seq}"
        super().__init__(f"survey log {path} is broken at {where}: {reason}")


def digest(line: bytes) -> FileDigest:
    """The hash the next event's ``prev`` carries for ``line``, written without its newline."""
    return FileDigest(f"sha256:{hashlib.sha256(line).hexdigest()}")


def encode(item: Event | Header) -> bytes:
    """One line of the log, without its newline."""
    return item.model_dump_json(exclude_none=True).encode()


def _first_error(error: ValidationError) -> str:
    first = error.errors()[0]
    place = ".".join(str(part) for part in first["loc"])
    return f"{place}: {first['msg']}" if place else first["msg"]


class _Versioned(BaseModel):
    model_config = ConfigDict(extra="ignore")

    format_version: int | str | None = None


def _header(path: Path | str, line: bytes) -> Header:
    try:
        version = _Versioned.model_validate_json(line).format_version
    except ValidationError as error:
        reason = f"the header is not a JSON object ({_first_error(error)})"
        raise BrokenLogError(path, 0, reason) from error
    if version != FORMAT_VERSION:
        message = (
            f"survey log {path} is in format version {version!r}; this release of"
            f" Datadouble reads version {FORMAT_VERSION} only"
        )
        raise FormatVersionError(message)
    try:
        return Header.model_validate_json(line)
    except ValidationError as error:
        raise BrokenLogError(path, 0, _first_error(error)) from error


@dataclass(frozen=True, slots=True)
class Replay:
    """A log read from disk: the state it builds, and how much of the file it used."""

    state: State
    events: tuple[Event, ...]
    last: FileDigest
    """The hash of the last line kept: the next event's ``prev``."""
    length: int
    """Bytes of the file that hold the header and the events kept."""
    dropped: str | None
    """What replay dropped from the end of the file and why, or None."""


def replay(path: Path | str, data: bytes | None = None) -> Replay:
    """Read the log at ``path`` and build its state, changing nothing on disk.

    With ``data``, replay those bytes instead, naming ``path``, a file or a URL,
    in any error.
    """
    if data is None:
        data = Path(path).read_bytes()
    *lines, torn = data.split(b"\n")
    if not lines:
        message = f"survey log {path} has no complete header"
        raise SurveyError(message)
    header = _header(path, lines[0])
    state = State(header)
    context = KeyContext(header.table_parts)
    last = digest(lines[0])
    events: list[Event] = []
    for seq, line in enumerate(lines[1:], start=1):
        try:
            event = EVENT.validate_json(line, context=context)
        except ValidationError as error:
            raise BrokenLogError(path, seq, _first_error(error)) from error
        if event.seq != seq:
            raise BrokenLogError(path, seq, f"the line has sequence number {event.seq}")
        if event.prev != last:
            reason = "its prev hash doesn't match the line before it"
            raise BrokenLogError(path, seq, reason)
        try:
            state.apply(event)
        except RefusedError as error:
            raise BrokenLogError(path, seq, str(error)) from error
        events.append(event)
        last = digest(line)
    dropped = None
    if torn:
        dropped = (
            f"survey log {path}: dropped an incomplete last line of {len(torn)} bytes after"
            f" event {state.seq}; it was never acknowledged"
        )
    return Replay(state, tuple(events), last, len(data) - len(torn), dropped)


def write_atomically(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data`` all at once: a reader sees the old file or the new one.

    The data goes to a new file beside ``path``, is synced, and is renamed over it.
    """
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    _sync_directory(path.parent)


def _sync_directory(path: Path) -> None:
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def seed(survey: Path, path: Path) -> str | None:
    """Start the log at ``path`` from a committed survey's log at ``survey``.

    The committed log's chain is checked first, and a log that ends in an
    incomplete line is refused, since a pull never writes one. When ``path``
    holds a log already, one must continue the other: if ``path``'s log goes
    further, it is kept; if the committed one does, it replaces it. Logs that
    disagree are refused. Returns what happened, for the session's output, or
    None when the two logs were already the same.
    """
    try:
        data = survey.read_bytes()
    except FileNotFoundError:
        message = f"{survey.parent} holds no survey: it has no {survey.name}"
        raise SurveyError(message) from None
    done = replay(survey, data)
    if done.dropped is not None:
        message = (
            f"survey log {survey} ends in an incomplete line, which a pull never writes;"
            " pull the survey again"
        )
        raise SurveyError(message)
    held = path.read_bytes() if path.exists() else b""
    held = held[: held.rfind(b"\n") + 1]
    if held == data:
        return None
    if held.startswith(data):
        last = held.count(b"\n") - 1
        return (
            f"the state directory's survey continues {survey} to event {last}; carrying on"
            " from the state directory's"
        )
    if not data.startswith(held):
        message = (
            f"the survey in {path.parent} and the one in {survey.parent} disagree: neither"
            " continues the other. Use an empty state directory, or open the survey the state"
            " directory was started from"
        )
        raise SurveyError(message)
    write_atomically(path, data)
    return f"started the state directory from {survey}, at event {done.state.seq}"


def _locked(path: Path, handle: BinaryIO) -> BinaryIO:
    """``handle``, with an exclusive lock on its file; refuse a file another process holds."""
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        message = (
            f"survey log {path} is open in another process; one process at a time writes to"
            " a survey"
        )
        raise LogLockedError(message) from None
    return handle


def _write(descriptor: int, data: bytes) -> None:
    """Write all of ``data`` at the file's offset, however many writes it takes."""
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


class Survey:
    """A survey's log open for appending, and the state it builds.

    Use :meth:`create` for a new survey and :meth:`open` for one that exists.
    :meth:`start` begins a new survey in memory, written to disk all at once
    by :meth:`commit`. One process at a time has a log open; the lock goes
    when the log is closed.
    """

    def __init__(self, path: Path, handle: BinaryIO | None, done: Replay) -> None:
        """Wrap an open, locked, unbuffered log, or None for one begun in memory."""
        self.path = path
        self.state = done.state
        self.events = list(done.events)
        self.dropped = done.dropped
        self._last = done.last
        self._handle = handle
        self._pending: bytearray | None = None
        """A new log's lines, held until :meth:`commit` writes them."""
        self._lock = threading.Lock()
        self._torn: str | None = None
        """Why the file may hold bytes of a failed write, if it may."""
        self._batched = False
        """Whether appends wait for the end of a batch to sync."""

    @classmethod
    def create(cls, path: Path, pipeline: SpecName, table_parts: int) -> Self:
        """Start a new log at ``path``, which must not exist."""
        header = Header(
            format_version=FORMAT_VERSION,
            pipeline=pipeline,
            table_parts=table_parts,
            created_at=dt.datetime.now(dt.UTC),
        )
        line = encode(header)
        handle = _locked(path, path.open("xb", buffering=0))
        _write(handle.fileno(), line + b"\n")
        os.fsync(handle.fileno())
        _sync_directory(path.parent)
        done = Replay(State(header), (), digest(line), len(line) + 1, None)
        return cls(path, handle, done)

    @classmethod
    def start(cls, path: Path, pipeline: SpecName, table_parts: int) -> Self:
        """Start a new log for ``path`` in memory; nothing reaches the disk until :meth:`commit`.

        A session starts a survey this way, so the survey's first open is
        written whole or not at all: a process that stops before the commit
        leaves no log behind, and the next one starts the survey over.
        """
        header = Header(
            format_version=FORMAT_VERSION,
            pipeline=pipeline,
            table_parts=table_parts,
            created_at=dt.datetime.now(dt.UTC),
        )
        line = encode(header)
        done = Replay(State(header), (), digest(line), len(line) + 1, None)
        survey = cls(path, None, done)
        survey._pending = bytearray(line + b"\n")
        return survey

    def commit(self) -> None:
        """Write a log begun with :meth:`start` to disk all at once, and keep it open.

        The lines go to a new file beside ``path``, which is synced and renamed
        into place, so the log appears whole or not at all. A log already on
        disk is left as it is.
        """
        with self._lock:
            if self._pending is None:
                return
            if self.path.exists():
                message = f"survey log {self.path} appeared while the survey was starting"
                raise SurveyError(message)
            write_atomically(self.path, bytes(self._pending))
            handle = _locked(self.path, self.path.open("r+b", buffering=0))
            handle.seek(0, os.SEEK_END)
            self._handle = handle
            self._pending = None

    @classmethod
    def open(cls, path: Path) -> Self:
        """Replay the log at ``path`` and open it for appending.

        An incomplete last line is cut from the file, with a progress note and
        the reason in :attr:`dropped`.
        """
        handle = _locked(path, path.open("r+b", buffering=0))
        try:
            done = replay(path)
        except BaseException:
            handle.close()
            raise
        if done.dropped is not None:
            progress.note(done.dropped)
            handle.truncate(done.length)
            os.fsync(handle.fileno())
        handle.seek(0, os.SEEK_END)
        return cls(path, handle, done)

    def append(self, event: Event) -> Event:
        """Write ``event`` as the log's next line, sync it, apply it, and return it as written.

        The log sets the event's sequence number, time and ``prev``. An event
        the state can't take raises :class:`RefusedError` and writes nothing.
        A write that fails is cut from the file again. If even that fails,
        the survey refuses every later append; open it again, and replay
        drops what the failed write left.
        """
        with self._lock:
            if self._torn is not None:
                message = (
                    f"survey log {self.path} may end in part of a failed write ({self._torn});"
                    " open it again"
                )
                raise SurveyError(message)
            stamped = event.model_copy(
                update={
                    "seq": self.state.seq + 1,
                    "prev": self._last,
                    "at": dt.datetime.now(dt.UTC),
                }
            )
            line = encode(stamped)
            written = EVENT.validate_json(line, context=KeyContext(self.state.header.table_parts))
            self.state.check(written)
            if self._pending is not None:
                self._pending += line + b"\n"
                return self._applied(written, line)
            descriptor = self._handle_of()
            size = os.lseek(descriptor, 0, os.SEEK_END)
            try:
                _write(descriptor, line + b"\n")
                if not self._batched:
                    os.fsync(descriptor)
            except OSError as error:
                try:
                    os.ftruncate(descriptor, size)
                    os.lseek(descriptor, size, os.SEEK_SET)
                except OSError:
                    self._torn = str(error)
                raise
            return self._applied(written, line)

    def _applied(self, written: Event, line: bytes) -> Event:
        self.state.apply(written)
        self.events.append(written)
        self._last = digest(line)
        return written

    def _handle_of(self) -> int:
        """The open log's file descriptor; a log begun in memory has none until its commit."""
        if self._handle is None:
            message = f"survey log {self.path} was never written"
            raise SurveyError(message)
        return self._handle.fileno()

    @contextmanager
    def batched(self) -> Generator[None]:
        """Append many events with one sync at the end, as when a session starts a survey.

        Each event is still checked and applied as it is appended. None of them
        is acknowledged until the batch ends and the file is synced, so the
        caller holds back from anyone else what the batch wrote until then. If
        the sync fails, the survey refuses every later append, as after a
        failed write.
        """
        with self._lock:
            outer = self._batched
            self._batched = True
        try:
            yield
        finally:
            with self._lock:
                self._batched = outer
                if not outer and self._torn is None and self._pending is None:
                    try:
                        os.fsync(self._handle_of())
                    except OSError as error:
                        self._torn = str(error)
                        raise

    def snapshot(self) -> bytes:
        """The log's bytes as written so far, ending at its last whole line."""
        with self._lock:
            data = self.path.read_bytes() if self._pending is None else bytes(self._pending)
        return data[: data.rfind(b"\n") + 1]

    def since(self, seq: int) -> list[Event]:
        """The events after sequence number ``seq``."""
        return self.events[max(seq, 0) :]

    def close(self) -> None:
        """Close the log. A log begun in memory and never committed leaves nothing on disk."""
        if self._handle is not None:
            self._handle.close()

    def __enter__(self) -> Self:
        """Use the survey in a ``with`` block that closes it."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        """Close the log."""
        self.close()
