# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import ctypes
import errno
import fcntl
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from datadouble import files
from datadouble.files import Reflink, copy_tree, detach_tree, link_tree, move_tree


def tree(root: Path) -> Path:
    source = root / "source"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "data").write_text("rows", "utf-8")
    (source / "nested" / "data").chmod(0o600)
    (source / "link").symlink_to("nested/data")
    return source


def unsupported(source: Path, _destination: Path) -> None:
    raise OSError(errno.EOPNOTSUPP, "Operation not supported", str(source))


def cannot_copy(_source: Path, _destination: Path) -> bool:
    return False


def test_trees_keep_files_modes_and_links(tmp_path: Path) -> None:
    source = tree(tmp_path)
    assert copy_tree(source, tmp_path / "copy") is None
    copied = tmp_path / "copy" / "nested" / "data"
    assert copied.read_text("utf-8") == "rows"
    assert copied.stat().st_mode & 0o777 == 0o600
    assert copied.stat().st_ino != (source / "nested" / "data").stat().st_ino
    assert (tmp_path / "copy" / "link").readlink() == Path("nested/data")
    into = tmp_path / "into"
    into.mkdir()
    assert copy_tree(source, into, contents=True) is None
    assert (into / "nested" / "data").is_file()


def test_failures_are_returned(tmp_path: Path) -> None:
    problem = copy_tree(tmp_path / "missing", tmp_path / "copy")
    assert problem is not None
    assert "missing" in problem
    source = tree(tmp_path)
    assert copy_tree(source, tmp_path / "copy") is None
    assert copy_tree(source, tmp_path / "copy") is not None


def test_copies_fall_back_when_the_filesystem_cannot_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(files, "_clone", unsupported)
    source = tree(tmp_path)
    problem = copy_tree(source, tmp_path / "shared", Reflink.ALWAYS)
    assert problem is not None
    assert problem.startswith("Operation not supported")
    assert copy_tree(source, tmp_path / "copied") is None
    assert (tmp_path / "copied" / "nested" / "data").read_text("utf-8") == "rows"
    monkeypatch.setattr(files, "_kernel_copy", cannot_copy)
    assert copy_tree(source, tmp_path / "plain") is None
    assert (tmp_path / "plain" / "nested" / "data").read_text("utf-8") == "rows"
    problem = copy_tree(source / "nested", tmp_path / "plain" / "nested", contents=True)
    assert problem is not None
    assert problem.startswith("File exists")


def test_any_clone_error_falls_back_to_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(source: Path, _destination: Path) -> None:
        raise OSError(errno.EACCES, "Permission denied", str(source))

    monkeypatch.setattr(files, "_clone", denied)
    source = tree(tmp_path)
    problem = copy_tree(source, tmp_path / "shared", Reflink.ALWAYS)
    assert problem is not None
    assert problem.startswith("Permission denied")
    assert copy_tree(source, tmp_path / "copied") is None


def test_linux_clones_with_ficlone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    source = tree(tmp_path)

    def refuse(_fd: int, _request: int, _arg: int) -> int:
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr(fcntl, "ioctl", refuse)
    assert copy_tree(source, tmp_path / "shared", Reflink.ALWAYS) is not None
    assert not (tmp_path / "shared" / "nested" / "data").exists()
    assert copy_tree(source, tmp_path / "copied") is None
    assert (tmp_path / "copied" / "nested" / "data").read_text("utf-8") == "rows"

    def clone(_fd: int, _request: int, _arg: int) -> int:
        return 0

    monkeypatch.setattr(fcntl, "ioctl", clone)
    assert copy_tree(source, tmp_path / "cloned", Reflink.ALWAYS) is None
    assert (tmp_path / "cloned" / "nested" / "data").exists()


class CloneFile:
    """A ``clonefile`` that returns ``result`` and clones nothing."""

    argtypes: tuple[object, ...] = ()
    restype: object = None

    def __init__(self, result: int) -> None:
        self.result = result

    def __call__(self, _source: bytes, destination: bytes, _flags: int) -> int:
        if self.result == 0:
            Path(os.fsdecode(destination)).touch()
        return self.result


class Libc:
    """A C library with a ``clonefile`` returning ``result``, or none."""

    def __init__(self, result: int | None) -> None:
        if result is not None:
            self.clonefile = CloneFile(result)


def libc(result: int | None) -> Callable[..., Libc]:
    def opened(*_args: object, **_kwargs: object) -> Libc:
        return Libc(result)

    return opened


def test_macos_clones_with_clonefile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(files, "_copy_file_range", None)
    source = tree(tmp_path)
    monkeypatch.setattr(ctypes, "get_errno", lambda: errno.EROFS)
    for result, problem in ((None, os.strerror(errno.ENOTSUP)), (-1, "Read-only file system")):
        monkeypatch.setattr(ctypes, "CDLL", libc(result))
        found = copy_tree(source, tmp_path / f"shared{result}", Reflink.ALWAYS)
        assert found is not None
        assert found.startswith(problem)
    monkeypatch.setattr(ctypes, "CDLL", libc(0))
    assert copy_tree(source, tmp_path / "cloned", Reflink.ALWAYS) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile is macOS's")
def test_macos_clones_on_apfs(tmp_path: Path) -> None:
    source = tree(tmp_path)
    # A temporary directory on APFS clones.
    assert copy_tree(source, tmp_path / "cloned", Reflink.ALWAYS) is None
    assert (tmp_path / "cloned" / "nested" / "data").read_text("utf-8") == "rows"
    problem = copy_tree(source, tmp_path / "cloned", Reflink.ALWAYS)
    assert problem is not None
    assert problem.startswith("File exists")


def test_other_systems_never_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(files, "_copy_file_range", None)
    source = tree(tmp_path)
    assert copy_tree(source, tmp_path / "shared", Reflink.ALWAYS) is not None
    assert copy_tree(source, tmp_path / "copied") is None


def read_and_write(source: int, destination: int, count: int) -> int:
    """``copy_file_range``, for systems without it."""
    data = os.read(source, count)
    return os.write(destination, data)


def test_kernel_copies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "_clone", unsupported)
    monkeypatch.setattr(files, "_copy_file_range", read_and_write)
    source = tree(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(shutil, "copyfile", unsupported)
        assert copy_tree(source, tmp_path / "kernel") is None
    assert (tmp_path / "kernel" / "nested" / "data").read_text("utf-8") == "rows"

    def cross_device(_source: int, _destination: int, _count: int) -> int:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(files, "_copy_file_range", cross_device)
    assert copy_tree(source, tmp_path / "copied") is None
    assert (tmp_path / "copied" / "nested" / "data").read_text("utf-8") == "rows"

    def failing(_source: int, _destination: int, _count: int) -> int:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(files, "_copy_file_range", failing)
    problem = copy_tree(source, tmp_path / "failed")
    assert problem is not None
    assert problem.startswith("Input/output error")


def test_link_trees_share_files_until_detached(tmp_path: Path) -> None:
    source = tree(tmp_path)
    data = source / "nested" / "data"
    linked = tmp_path / "linked"
    assert link_tree(source, linked) is None
    assert (linked / "nested" / "data").stat().st_ino == data.stat().st_ino
    assert (linked / "nested" / "data").stat().st_mode & 0o777 == 0o600
    assert (linked / "link").readlink() == Path("nested/data")
    assert link_tree(source, linked) is not None

    assert detach_tree(linked) is None
    detached = linked / "nested" / "data"
    assert detached.stat().st_ino != data.stat().st_ino
    assert detached.stat().st_nlink == 1
    assert detached.stat().st_mode & 0o777 == 0o600
    assert (linked / "link").is_symlink()
    with detached.open("a", encoding="utf-8") as written:
        written.write(" and more")
    assert data.read_text("utf-8") == "rows"
    assert sorted(p.name for p in (linked / "nested").iterdir()) == ["data"]
    assert detach_tree(tmp_path / "missing") is None


def test_detach_failures_are_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tree(tmp_path)
    assert link_tree(source, tmp_path / "linked") is None
    monkeypatch.setattr(files, "_clone", unsupported)
    monkeypatch.setattr(files, "_kernel_copy", cannot_copy)
    monkeypatch.setattr(shutil, "copyfile", unsupported)
    problem = detach_tree(tmp_path / "linked")
    assert problem is not None
    assert problem.startswith("Operation not supported")


def test_link_trees_copy_what_cannot_be_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def elsewhere(_self: Path, target: Path) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link", str(target))

    monkeypatch.setattr(Path, "hardlink_to", elsewhere)
    source = tree(tmp_path)
    assert link_tree(source, tmp_path / "linked") is None
    linked = tmp_path / "linked" / "nested" / "data"
    assert linked.read_text("utf-8") == "rows"
    assert linked.stat().st_ino != (source / "nested" / "data").stat().st_ino

    def denied(_self: Path, target: Path) -> None:
        raise OSError(errno.EACCES, "Permission denied", str(target))

    monkeypatch.setattr(Path, "hardlink_to", denied)
    problem = link_tree(source, tmp_path / "denied")
    assert problem is not None
    assert problem.startswith("Permission denied")


def test_moves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tree(tmp_path)
    inode = (source / "nested" / "data").stat().st_ino
    assert move_tree(source, tmp_path / "moved") is None
    assert not source.exists()
    assert (tmp_path / "moved" / "nested" / "data").stat().st_ino == inode
    taken = tmp_path / "taken"
    taken.mkdir()
    problem = move_tree(tmp_path / "moved", taken)
    assert problem is not None
    assert problem.startswith("File exists")
    assert (tmp_path / "moved").is_dir()

    def elsewhere(self: Path, _target: Path) -> Path:
        raise OSError(errno.EXDEV, "Invalid cross-device link", os.fspath(self))

    monkeypatch.setattr(Path, "rename", elsewhere)
    assert move_tree(tmp_path / "moved", tmp_path / "copied") is None
    assert (tmp_path / "copied" / "nested" / "data").read_text("utf-8") == "rows"
    assert (tmp_path / "moved").is_dir()
