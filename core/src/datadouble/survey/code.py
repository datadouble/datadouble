# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Reading a code base: fetching it at a revision, and finding the SQL it runs.

A code base lives at a git URL, or in a directory on the session's server,
such as a checkout mounted into it. :func:`snapshot` reads the files a scan
covers at one revision: for a git URL, the commit its ref names now, from a
bare clone the session keeps in its state directory and fetches again on
each rescan; for a directory that is a git checkout, the commit its ref (or
``HEAD``) names; for any other directory, the files as they are, pinned by a
hash of their contents, since they have no revision.

:func:`references` finds the SQL in those files: every statement of a
``.sql`` file, and every string literal or heredoc elsewhere that reads as a
query. The parser (:mod:`datadouble.survey.sql`) says which tables and
columns each statement uses and how. Code that reaches the database through
an object-relational mapper writes no SQL, so the scan doesn't see it; an
agent that reads the code records those uses itself.

A token for a private repository comes from an environment variable on the
server. Git asks for it through a helper script that reads it from git's
own environment, so it is never written to disk, never on a command line,
and never in the survey.
"""

import fnmatch
import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from datadouble.programs import locate, run_program
from datadouble.survey import sql
from datadouble.survey.model import Pinning
from datadouble.survey.state import RefusedError

LIMIT: Final = 1 << 20
"""The largest file a scan reads, in bytes; larger ones are skipped."""

_SHORT: Final = 12
"""How many hex digits of a commit or a hash a revision keeps."""

_URL_SCHEMES: Final = frozenset({"https", "http", "ssh", "git", "file"})
_SCP: Final = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s]+$")
_TOKEN_VARIABLE: Final = "DATADOUBLE_GIT_" + "TOKEN"
"""The variable git's environment holds the token in, for the askpass helper."""
ASKPASS: Final = f"""#!/bin/sh
case "$1" in
    Username*) printf '%s\\n' x-access-token ;;
    *) printf '%s\\n' "${_TOKEN_VARIABLE}" ;;
esac
"""
"""Git's helper for a token: the token comes from git's environment, never from a file."""

_QUERY: Final = re.compile(r"\s*(?:select|insert|update|delete|with|merge)\b", re.IGNORECASE)
_LITERAL: Final = re.compile(
    r'"""(?P<a>.*?)"""'
    r"|'''(?P<b>.*?)'''"
    r"|`(?P<c>(?:\\.|[^`\\])*)`"
    r'|"(?P<d>(?:\\.|[^"\\\n])*)"'
    r"|'(?P<e>(?:\\.|[^'\\\n])*)'"
    r"|<<[~-]?[\"']?(?P<tag>[A-Z][A-Z0-9_]*)[\"']?[^\n]*\n(?P<h>.*?)\n[ \t]*(?P=tag)\b",
    re.DOTALL,
)
_PLACEHOLDER: Final = re.compile(r"%\(\w+\)[sd]|%[sd]|#\{[^}]*\}|\$\{[^}]*\}")


class CodeError(RefusedError):
    """A code base that can't be read: a bad location, a failed fetch, a missing token."""


@dataclass(frozen=True, slots=True)
class Where:
    """Where a code base lives and how to read it, as ``code.added`` records it."""

    location: str
    ref: str | None = None
    paths: tuple[str, ...] = ()
    credentials: str | None = None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A code base's files at one revision."""

    revision: str
    pinned: Pinning
    files: tuple[tuple[str, str], ...]
    """Each file a scan reads, by its path inside the code base, and its text."""


@dataclass(frozen=True, slots=True)
class Found:
    """A table or column a statement in a file uses."""

    path: str
    line: int
    reference: sql.Reference


def is_url(location: str) -> bool:
    """Whether a location is a git URL, rather than a directory on the server."""
    return bool(_SCP.match(location)) or urlsplit(location).scheme in _URL_SCHEMES


def check(where: Where) -> None:
    """Refuse a location that is neither a git URL nor a directory path, or carries a secret."""
    location = where.location
    if is_url(location):
        parts = urlsplit(location)
        if parts.password is not None or (parts.username and parts.scheme in {"http", "https"}):
            message = (
                "a code base's URL can't hold a user name or token; put the token in an"
                " environment variable on the session's server and name it in credentials"
            )
            raise CodeError(message)
        if where.credentials is not None and parts.scheme not in {"http", "https"}:
            message = (
                "credentials hold a token for an https URL; an ssh URL uses the server's own"
                " ssh keys"
            )
            raise CodeError(message)
        return
    if not location.startswith("/"):
        message = (
            f"{location!r} is neither a git URL, such as https://git.example.com/web-app.git,"
            " nor an absolute path to a directory on the session's server"
        )
        raise CodeError(message)
    if where.credentials is not None:
        message = "credentials are for a git URL; a directory on the server needs none"
        raise CodeError(message)


def snapshot(where: Where, cache: Path, environ: Mapping[str, str] | None = None) -> Snapshot:
    """The files a scan of ``where`` covers, at the revision its ref names now.

    ``cache`` is where the bare clone of a git URL is kept between scans.
    ``environ`` is the environment the token is read from; the process's own
    by default.
    """
    check(where)
    environment = dict(os.environ if environ is None else environ)
    if is_url(where.location):
        with askpass(where, environment) as git:
            _fetch(git, where.location, cache)
        return _at_commit(cache, where)
    directory = Path(where.location)
    if not directory.is_dir():
        message = f"{where.location} is not a directory on the session's server"
        raise CodeError(message)
    if _checkout(directory):
        return _at_commit(directory, where)
    if where.ref is not None:
        message = f"{where.location} is not a git checkout, so it has no ref to read"
        raise CodeError(message)
    return _as_is(directory, where.paths)


def forget(cache: Path) -> None:
    """Remove a code base's clone, once the code base leaves the survey."""
    shutil.rmtree(cache, ignore_errors=True)


type _Git = Callable[..., str]


def _run(*args: str, environ: Mapping[str, str] | None = None) -> str:
    git = locate("git")
    if git is None:
        message = "git isn't installed on the session's server, so it can't read code bases"
        raise CodeError(message)
    done = run_program(git, args, env={**(environ or {}), "GIT_TERMINAL_PROMPT": "0"})
    if done.status != 0:
        message = f"git failed: {done.last_error()}"
        raise CodeError(message)
    return done.stdout


@contextmanager
def askpass(where: Where, environ: Mapping[str, str]) -> Generator[_Git]:
    """Git, with the token from ``where.credentials`` behind an askpass helper, if it names one."""
    if where.credentials is None:
        yield _run
        return
    token = environ.get(where.credentials)
    if not token:
        message = (
            f"the environment variable {where.credentials} isn't set on the session's server;"
            " set it to a token that can read the repository and serve the session again"
        )
        raise CodeError(message)
    with tempfile.TemporaryDirectory() as folder:
        helper = Path(folder) / "askpass"
        helper.write_text(ASKPASS, encoding="utf-8")
        helper.chmod(0o700)
        secret = {"GIT_ASKPASS": str(helper), _TOKEN_VARIABLE: token}

        def git(*args: str) -> str:
            return _run(*args, environ=secret)

        yield git


def _fetch(git: _Git, url: str, cache: Path) -> None:
    if not (cache / "HEAD").is_file():
        forget(cache)
        cache.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--bare", "--quiet", "--", url, str(cache))
        return
    git(
        "-C",
        str(cache),
        "fetch",
        "--quiet",
        "--prune",
        "--force",
        "--",
        url,
        "+refs/heads/*:refs/heads/*",
        "+refs/tags/*:refs/tags/*",
    )


def _checkout(directory: Path) -> bool:
    """Whether ``directory`` is the top of a git checkout."""
    try:
        top = _run(
            "-c",
            f"safe.directory={directory}",
            "-C",
            str(directory),
            "rev-parse",
            "--show-toplevel",
        )
    except CodeError:
        return False
    return Path(top.strip()).resolve() == directory.resolve()


def _at_commit(repository: Path, where: Where) -> Snapshot:
    base = ("-c", f"safe.directory={repository}", "-C", str(repository))
    wanted = where.ref or "HEAD"
    try:
        commit = _run(*base, "rev-parse", "--verify", "--quiet", f"{wanted}^{{commit}}").strip()
    except CodeError:
        message = f"{where.location} has no branch, tag or commit {wanted}"
        raise CodeError(message) from None
    listing = _run(*base, "ls-tree", "-r", "-z", "-l", commit)
    blobs: list[tuple[str, str]] = []
    for entry in listing.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        mode, kind, oid, size = meta.split()
        if kind != "blob" or mode == "120000" or int(size) > LIMIT:
            continue
        if _selected(path, where.paths):
            blobs.append((path, oid))
    files = tuple(
        (path, text)
        for path, oid in blobs
        if (text := _text(_run(*base, "cat-file", "blob", oid))) is not None
    )
    return Snapshot(commit[:_SHORT], Pinning.COMMIT, files)


def _as_is(directory: Path, paths: tuple[str, ...]) -> Snapshot:
    digest = hashlib.sha256()
    files: list[tuple[str, str]] = []
    for root, folders, names in os.walk(directory):
        folders[:] = sorted(name for name in folders if name != ".git")
        for name in sorted(names):
            full = Path(root) / name
            path = full.relative_to(directory).as_posix()
            if full.is_symlink() or not full.is_file() or not _selected(path, paths):
                continue
            data = full.read_bytes()
            digest.update(f"{path}\0{len(data)}\0".encode())
            digest.update(data)
            text = _text(data.decode("utf-8", errors="replace")) if len(data) <= LIMIT else None
            if text is not None:
                files.append((path, text))
    return Snapshot(digest.hexdigest()[:_SHORT], Pinning.FILES, tuple(files))


def _text(text: str) -> str | None:
    """A file's text, or None for a binary file."""
    return None if "\0" in text[:8192] else text


def _matches(path: str, pattern: str) -> bool:
    bare = pattern.rstrip("/")
    return path == bare or path.startswith(f"{bare}/") or fnmatch.fnmatchcase(path, pattern)


def _selected(path: str, paths: tuple[str, ...]) -> bool:
    """Whether a scan reads ``path``: under a directory it scans, and none it skips."""
    included = [pattern for pattern in paths if not pattern.startswith("!")]
    skipped = [pattern[1:] for pattern in paths if pattern.startswith("!")]
    if included and not any(_matches(path, pattern) for pattern in included):
        return False
    return not any(_matches(path, pattern) for pattern in skipped)


def references(files: Sequence[tuple[str, str]], dialect: str | None) -> list[Found]:
    """The tables and columns the SQL in ``files`` uses, file by file, in order."""
    found: list[Found] = []
    for path, text in files:
        if path.lower().endswith(".sql"):
            found.extend(_statements(path, text, 1, dialect))
            continue
        for literal in _LITERAL.finditer(text):
            body, start = _body(literal)
            if not _QUERY.match(body):
                continue
            line = text.count("\n", 0, start) + 1
            query = _PLACEHOLDER.sub("?", body.replace("\\n", "\n").replace("\\t", "\t"))
            found.extend(_statements(path, query, line, dialect))
    return found


def _body(literal: re.Match[str]) -> tuple[str, int]:
    """A literal's text, and where it starts: the last group that matched holds it."""
    group = str(literal.lastgroup)
    return literal.group(group), literal.start(group)


def _statements(path: str, text: str, line: int, dialect: str | None) -> Iterator[Found]:
    for statement in sql.statements(text, dialect) or ():
        if statement.tree is None:
            continue
        at = line + statement.line - 1
        for reference in sql.uses(statement.tree):
            yield Found(path, at, reference)
