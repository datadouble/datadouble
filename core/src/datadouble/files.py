# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Copying, linking and moving directory trees as cheaply as the filesystem allows.

Copies run in this process rather than through ``cp``, so a copy never
outlives Datadouble: a run that is killed and resumed cannot have an earlier
attempt's copy still writing into the directory the new attempt uses.

Each file is copied the cheapest way that works:

1. A clone that shares the source's data blocks until one side writes: the
   ``FICLONE`` ioctl on Linux (btrfs, XFS, bcachefs, OpenZFS 2.2 and later)
   and ``clonefile`` on macOS (APFS).
2. On Linux, ``copy_file_range``, which copies inside the kernel and lets
   network filesystems (NFS 4.2, SMB) copy on the server.
3. An ordinary copy.

A hard link is cheaper still, but the two names then share one file: a write
through either changes both. :func:`link_tree` makes them for a tree nothing
writes while its source is still needed, :func:`detach_tree` gives a linked
tree files of its own before something writes it, and :func:`move_tree` hands
over a tree its owner is about to discard.
"""

import ctypes
import errno
import fcntl
import os
import shutil
import sys
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path


class Reflink(StrEnum):
    """Whether a copy shares data blocks with its source."""

    AUTO = "auto"
    """Share blocks if the filesystem can, copy them otherwise."""
    ALWAYS = "always"
    """Share blocks, or fail."""


_CANNOT = frozenset(
    {errno.EOPNOTSUPP, errno.ENOTSUP, errno.EINVAL, errno.EXDEV, errno.ENOSYS, errno.EPERM}
)
"""Errors that mean ``copy_file_range`` cannot copy this file, so another copy may.

``EPERM`` is how a container's seccomp profile refuses a system call it doesn't know.
"""

_FICLONE = 0x40049409
"""The Linux ioctl that makes a file share its source's blocks."""
_CLONE_NOFOLLOW = 0x0001
"""``clonefile``'s flag to clone a symbolic link rather than what it points to."""
_copy_file_range: Callable[[int, int, int], int] | None = getattr(os, "copy_file_range", None)
"""Linux's in-kernel copy, where this Python has it."""


def _ficlone(source: Path, destination: Path) -> None:
    """Clone with Linux's ``FICLONE`` ioctl."""
    with source.open("rb") as reading, destination.open("xb") as writing:
        try:
            fcntl.ioctl(writing.fileno(), _FICLONE, reading.fileno())
        except OSError:
            destination.unlink()
            raise


def _clonefile(source: Path, destination: Path) -> None:
    """Clone with macOS's ``clonefile``."""
    function = getattr(ctypes.CDLL(None, use_errno=True), "clonefile", None)
    if function is None:
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP), str(source))
    function.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
    function.restype = ctypes.c_int
    if function(os.fsencode(source), os.fsencode(destination), _CLONE_NOFOLLOW) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(source))


def _cannot_clone(source: Path, _destination: Path) -> None:
    raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP), str(source))


_CLONES: dict[str, Callable[[Path, Path], None]] = {"linux": _ficlone, "darwin": _clonefile}


def _clone(source: Path, destination: Path) -> None:
    """Make ``destination``, a new file sharing ``source``'s blocks, or raise."""
    _CLONES.get(sys.platform, _cannot_clone)(source, destination)


def _kernel_copy(source: Path, destination: Path) -> bool:
    """Copy with ``copy_file_range``; False, leaving no ``destination``, if it can't."""
    if _copy_file_range is None:
        return False
    with source.open("rb") as reading, destination.open("xb") as writing:
        try:
            while _copy_file_range(reading.fileno(), writing.fileno(), 1 << 30):
                pass
        except OSError as error:
            if error.errno not in _CANNOT:
                raise
            copied = False
        else:
            copied = True
    if not copied:
        destination.unlink()
    return copied


def _plain_copy(source: Path, destination: Path) -> None:
    """Copy the bytes, refusing an existing ``destination`` as the other methods do."""
    if destination.exists(follow_symlinks=False):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(destination))
    shutil.copyfile(source, destination)


def _file(source: Path, destination: Path, reflink: Reflink) -> None:
    """Copy one file, sharing blocks where the filesystem allows."""
    try:
        _clone(source, destination)
    except OSError:
        if reflink is Reflink.ALWAYS:
            raise
        # A clone fails in many ways where the filesystem can't clone; a copy
        # that fails too reports its own error.
        if not _kernel_copy(source, destination):
            _plain_copy(source, destination)
    shutil.copystat(source, destination)


_CANNOT_LINK = frozenset({errno.EXDEV, errno.EPERM, errno.EMLINK, errno.EOPNOTSUPP, errno.ENOTSUP})
"""Errors that mean the filesystem cannot hard-link this file."""


def _link(source: Path, destination: Path) -> None:
    """Hard-link one file, or copy it where the filesystem cannot link it."""
    try:
        destination.hardlink_to(source)
    except OSError as error:
        if error.errno not in _CANNOT_LINK:
            raise
        _file(source, destination, Reflink.AUTO)


def _tree(source: Path, destination: Path, file: Callable[[Path, Path], None]) -> None:
    if source.is_symlink():
        destination.symlink_to(source.readlink())
    elif source.is_dir():
        destination.mkdir()
        for child in sorted(source.iterdir()):
            _tree(child, destination / child.name, file)
        shutil.copystat(source, destination)
    else:
        file(source, destination)


def _problem(error: OSError, path: Path) -> str:
    return f"{error.strerror or type(error).__name__}: {error.filename or path}"


def copy_tree(
    source: Path,
    destination: Path,
    reflink: Reflink = Reflink.AUTO,
    *,
    contents: bool = False,
) -> str | None:
    """Copy ``source`` to the new path ``destination``; return the error, or None.

    Modes, timestamps and symbolic links are kept. With ``contents``,
    ``source``'s contents go into the existing directory ``destination``
    rather than ``source`` itself becoming it.
    """

    def file(old: Path, new: Path) -> None:
        _file(old, new, reflink)

    try:
        if contents:
            for child in sorted(source.iterdir()):
                _tree(child, destination / child.name, file)
        else:
            _tree(source, destination, file)
    except OSError as error:
        return _problem(error, source)
    return None


def link_tree(source: Path, destination: Path) -> str | None:
    """Recreate ``source`` at the new path ``destination`` with hard links; return the error.

    Directories and symbolic links are made anew. Every file is a second name
    for the source's file, or a copy where the filesystem cannot link it (the
    tree spans two filesystems, or the filesystem has no hard links). The tree
    takes no space, but a write through either name changes both, so nothing
    may write ``destination`` while ``source`` is still needed until
    :func:`detach_tree` has run on it.
    """
    try:
        _tree(source, destination, _link)
    except OSError as error:
        return _problem(error, source)
    return None


def detach_tree(root: Path) -> str | None:
    """Give every hard-linked file under ``root`` its own copy; return the error, or None.

    Each file with another name is copied beside itself, cloned where the
    filesystem allows, and the copy renamed over it, so writes under ``root``
    no longer reach the other name.
    """
    try:
        for directory, _, names in os.walk(root):
            for name in names:
                path = Path(directory) / name
                if not path.is_symlink() and path.stat().st_nlink > 1:
                    private = path.with_name(f".{name}.detached")
                    _file(path, private, Reflink.AUTO)
                    private.replace(path)
    except OSError as error:
        return _problem(error, root)
    return None


def move_tree(source: Path, destination: Path) -> str | None:
    """Move ``source`` to the new path ``destination``; return the error, or None.

    A rename where both are on one filesystem, which takes no time and no
    space. Across filesystems it copies, and leaves ``source`` for its owner
    to remove.
    """
    try:
        # A rename would replace an empty directory; a copy would not.
        if destination.exists():
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(destination))
        source.rename(destination)
    except OSError as error:
        if error.errno != errno.EXDEV:
            return _problem(error, source)
        return copy_tree(source, destination)
    return None
