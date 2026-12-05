# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Golden images: identity, packing, and the image summary stored beside each one.

An image is identified by spec, group, engine, engine version and generation.
Each generation of an image line has a directory of its own, named for people
to read: the build's start time in UTC and the exact server version that
built it (see :func:`generation_directory`). Each requested format is packed
there as its own compressed tar archive holding the engine's files under
``image/`` and the build manifest as ``manifest.json``. The image summary, a
few kilobytes of JSON, sits next to the archives so it can be read without
downloading them:

    shop/all/postgres-18/
      20261204T151100Z-18.1/
        logical.tar.gz
        physical.tar.gz
        summary.json

The generation ID stays the image's identity: the summary, channels and PV
labels name it. Stores that cannot list keys, such as a web server, are read
through an index ``promote`` writes under each ``<spec>/<group>/``
(``index.json``), naming the group's image lines and, in each, the generations
with a summary and their directories.
"""

import datetime as dt
import hashlib
import re
import secrets
import sys
import tarfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, ValidationError

from datadouble.names import EngineName, Generation, GroupName, SpecName
from datadouble.spec import ImageFormat, Locale, Strict
from datadouble.storage import ListingUnsupportedError, Store

CODEC: Literal["gz"] = "gz"
"""Compression for image archives (gzip, from the standard library)."""
_CHUNK = 1 << 20
SUMMARY = "summary.json"
"""The name of the image summary in a generation's directory."""


class ImageError(Exception):
    """An image archive that cannot be written or read."""


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


def new_generation(now_ms: int | None = None) -> Generation:
    """A generation ID: 12 hex digits of milliseconds since 1970, then 4 random ones.

    IDs sort by build time.
    """
    millis = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    return Generation(f"{millis:012x}{secrets.token_hex(2)}")


_STAMP = "%Y%m%dT%H%M%SZ"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_ID = re.compile(r"[0-9a-f]{16}")


def _one_segment(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name) or name in {".", ".."}:
        message = f"{name!r} is not a generation directory's name"
        raise ValueError(message)
    return name


DirectoryName = Annotated[str, AfterValidator(_one_segment)]
"""A generation directory's name: one path segment of the characters store keys allow."""


def warn(message: str) -> None:
    """Say on standard error that something was skipped; standard output stays clean."""
    sys.stderr.write(f"warning: {message}\n")


def generation_time(generation: Generation) -> dt.datetime | None:
    """When a generation's build started, from its ID; None if it is no generation ID."""
    if not _ID.fullmatch(generation):
        return None
    return dt.datetime.fromtimestamp(int(generation[:12], 16) / 1000, tz=dt.UTC)


def _stamp(generation: Generation) -> str | None:
    started = generation_time(generation)
    return None if started is None else started.strftime(_STAMP)


def generation_directory(
    generation: Generation, server_version: str, taken: Mapping[str, Generation]
) -> str:
    """The directory name of a generation in its image line.

    It is the build's start time in UTC to the second, from the generation ID,
    a dash, and the exact server version that built it, such as
    ``20261204T151100Z-8.4.11``. Characters a store key cannot hold become
    ``_``. If another generation in ``taken`` (directory to generation) holds
    that name, a dash and the ID's last four hex digits follow, and if that is
    taken too, a dash and the whole ID.
    """
    stamp = _stamp(generation)
    if stamp is None:
        message = f"{generation!r} is not a generation ID"
        raise ImageError(message)
    name = f"{stamp}-{_UNSAFE.sub('_', server_version)}"
    for candidate in (name, f"{name}-{generation[-4:]}"):
        if taken.get(candidate, generation) == generation:
            return candidate
    return f"{name}-{generation}"


class ImageIdentity(_Model):
    """What an image is: the parts consumers select by, and where it is stored."""

    spec: SpecName
    group: GroupName
    engine: EngineName
    engine_version: str
    """The major version of the server that restores the image."""
    generation: Generation
    directory: DirectoryName
    """The generation's directory in its image line (:func:`generation_directory`)."""

    def prefix(self) -> str:
        """The store directory holding this image's generations."""
        return f"{self.spec}/{self.group}/{self.engine}-{self.engine_version}"

    def location(self) -> str:
        """The store directory of this generation."""
        return f"{self.prefix()}/{self.directory}"

    def archive_key(self, image_format: ImageFormat) -> str:
        """The store key of one format's archive."""
        return f"{self.location()}/{image_format}.tar.{CODEC}"

    def summary_key(self) -> str:
        """The store key of the image summary."""
        return f"{self.location()}/{SUMMARY}"

    def report_key(self) -> str:
        """The store key of the verification report."""
        return f"{self.location()}/verify.json"

    def bundle_key(self) -> str:
        """The store key of the signature bundle."""
        return f"{self.location()}/sigstore.json"


class Digest(_Model):
    """A file's SHA-256 and size."""

    sha256: str
    size: int


def digest(path: Path) -> Digest:
    """Hash a file."""
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            sha.update(chunk)
    return Digest(sha256=sha.hexdigest(), size=path.stat().st_size)


class ImageArchive(_Model):
    """One format of an image."""

    format: ImageFormat
    key: str
    codec: Literal["gz"] = CODEC
    digest: Digest


class Verification(_Model):
    """The outcome of ``verify``, as summarized for consumers."""

    passed: bool
    locales: tuple[Locale, ...] = (Locale.US,)
    """The locale packs the PII scan ran. Summaries written without them
    come from versions whose scan had only the ``us`` checks."""
    checks: int
    failed: int


class ImageSummary(_Model):
    """The small file stored beside each image, readable without downloading it."""

    summary_format: Literal[2] = 2
    identity: ImageIdentity
    built_at: AwareDatetime
    archives: tuple[ImageArchive, ...]
    manifest_sha256: str
    verification: Verification
    strict: Strict
    """The strict-mode levels the image was built with."""
    server_version: str
    """The exact version of the server that wrote the image; the identity names its line."""
    accounts: tuple[str, ...] = ()
    """The users of the accounts physical copies carry (``package.accounts``)."""
    signature: str | None = None
    """The store key of the signature bundle, if the image is signed."""


def pack(source: Path, manifest: bytes, destination: Path) -> Digest:
    """Write ``source``'s contents and ``manifest`` into a compressed tar archive."""
    manifest_file = destination.with_name(destination.name + ".manifest.json")
    manifest_file.write_bytes(manifest)
    try:
        with tarfile.open(destination, "w:gz", compresslevel=6) as archive:
            archive.add(manifest_file, arcname="manifest.json")
            archive.add(source, arcname="image")
    finally:
        manifest_file.unlink(missing_ok=True)
    return digest(destination)


def unpack(archive: Path, destination: Path) -> tuple[Path, bytes]:
    """Extract an archive safely; return the image directory and the manifest."""
    destination.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive, "r:gz") as opened:
            opened.extractall(destination, filter="data")
    except (tarfile.TarError, OSError) as error:
        message = f"cannot unpack {archive.name}: {error}"
        raise ImageError(message) from None
    manifest = destination / "manifest.json"
    image = destination / "image"
    if not manifest.is_file() or not image.is_dir():
        message = f"{archive.name} is not a Datadouble image"
        raise ImageError(message)
    return image, manifest.read_bytes()


_LINE_DEPTH = 4  # spec/group/engine-version/directory/file
INDEX = "index.json"
"""The name of the index under each ``<spec>/<group>/``."""


class IndexedGeneration(_Model):
    """One generation in an image index, and its directory."""

    generation: Generation
    directory: DirectoryName


class ImageIndex(_Model):
    """A group's image lines and generations, for stores that cannot list keys."""

    index_format: Literal[2] = 2
    lines: dict[str, tuple[IndexedGeneration, ...]]
    """Each image line (``<engine>-<version>``) and its generations with a summary, oldest
    first."""


def index_key(spec: str, group: str) -> str:
    """The store key of a group's index."""
    return f"{spec}/{group}/{INDEX}"


def read_index(store: Store, spec: str, group: str) -> ImageIndex:
    """A group's index; empty if the store has none."""
    key = index_key(spec, group)
    data = store.get_bytes(key)
    if data is None:
        return ImageIndex(lines={})
    try:
        return ImageIndex.model_validate_json(data)
    except ValidationError:
        message = f"{key} in {store.describe()} is not a valid image index"
        raise ImageError(message) from None


def write_index(store: Store, spec: str, group: str) -> ImageIndex:
    """List a group's image lines and generations and write them as its index."""
    index = ImageIndex(
        lines={
            prefix.rsplit("/", 1)[1]: tuple(
                IndexedGeneration(generation=generation, directory=directory)
                for generation, directory in stored(store, prefix).items()
            )
            for prefix in image_lines(store, spec, group)
        }
    )
    store.put_bytes(index_key(spec, group), index.model_dump_json(indent=2).encode())
    return index


def image_lines(store: Store, spec: str, group: str) -> list[str]:
    """The ``<spec>/<group>/<engine>-<version>`` prefixes a store holds images under.

    A store that cannot list keys is read through the group's index.
    """
    try:
        found = {
            "/".join(key.split("/")[:3])
            for key in store.list(f"{spec}/{group}/")
            if key.endswith(f"/{SUMMARY}") and key.count("/") == _LINE_DEPTH
        }
    except ListingUnsupportedError:
        found = {f"{spec}/{group}/{line}" for line in read_index(store, spec, group).lines}
    return sorted(found, key=_version_order)


def version_key(version: str) -> tuple[int, ...]:
    """A version's numbers, to compare versions numerically: ``8.4.9`` before ``8.4.13``."""
    return tuple(int(part) for part in re.findall(r"[0-9]+", version))


def _version_order(prefix: str) -> tuple[int, ...]:
    return version_key(prefix.rsplit("-", 1)[-1])


def line_engine(prefix: str) -> str:
    """The engine of an image line, from its ``<spec>/<group>/<engine>-<version>`` prefix."""
    return prefix.rsplit("/", 1)[-1].rpartition("-")[0]


def current_lines(prefixes: list[str], keep: int) -> set[str]:
    """Each engine's newest ``keep`` lines; a files line is never older than a database's."""
    by_engine: dict[str, list[str]] = {}
    for prefix in sorted(prefixes, key=_version_order):
        by_engine.setdefault(line_engine(prefix), []).append(prefix)
    return {prefix for lines in by_engine.values() for prefix in lines[-keep:]}


def summary_at(store: Store, key: str) -> ImageSummary | None:
    """The summary under ``key``; None if there is none, or (with a warning) it is unreadable."""
    data = store.get_bytes(key)
    if data is None:
        return None
    try:
        return ImageSummary.model_validate_json(data)
    except ValidationError:
        # One unreadable summary, such as one an older version wrote, must not
        # hide the rest of the line.
        warn(f"skipping {key} in {store.describe()}: it is not a valid image summary")
        return None


def _listed(store: Store, prefix: str, start: str) -> dict[Generation, ImageSummary]:
    """The summaries in the generation directories under ``prefix`` named ``start...``.

    A summary counts only in the directory its identity names.
    """
    found: dict[Generation, ImageSummary] = {}
    for key in store.list(f"{prefix}/{start}"):
        if key.endswith(f"/{SUMMARY}") and key.count("/") == prefix.count("/") + 2:
            summary = summary_at(store, key)
            if summary is not None and summary.identity.summary_key() == key:
                found[summary.identity.generation] = summary
    return found


def stored(store: Store, prefix: str) -> dict[Generation, str]:
    """The generations with a summary under an image line, oldest first, and their directories.

    A store that cannot list keys is read through the group's index.
    """
    try:
        found = {g: s.identity.directory for g, s in _listed(store, prefix, "").items()}
    except ListingUnsupportedError:
        spec, group, line = prefix.split("/")
        entries = read_index(store, spec, group).lines.get(line, ())
        found = {entry.generation: entry.directory for entry in entries}
    return dict(sorted(found.items()))


def named(directories: Mapping[Generation, str], name: str) -> Generation | None:
    """The generation a name means: a generation ID, or the name of its directory."""
    if name in directories:
        return Generation(name)
    return next((g for g, directory in directories.items() if directory == name), None)


def generations(store: Store, prefix: str) -> list[Generation]:
    """The generations with a summary under an image line, oldest first."""
    return list(stored(store, prefix))


def read_summary(store: Store, prefix: str, generation: Generation) -> ImageSummary | None:
    """A generation's image summary, if the store has it.

    A store that can list keys is searched among the directories named for the
    generation's start time; one that cannot is read through the group's index.
    """
    stamp = _stamp(generation)
    if stamp is None:
        return None
    try:
        return _listed(store, prefix, f"{stamp}-").get(generation)
    except ListingUnsupportedError:
        directory = stored(store, prefix).get(generation)
    if directory is None:
        return None
    key = f"{prefix}/{directory}/{SUMMARY}"
    summary = summary_at(store, key)
    if summary is None or summary.identity.summary_key() != key:
        return None
    return summary if summary.identity.generation == generation else None


def outdated(versions: Mapping[Generation, str]) -> set[Generation]:
    """The generations built by an older server than the newest generation's.

    The newest generation by build time is the reference, so it is never
    outdated, even when an older server built it than built one before it.
    """
    if not versions:
        return set()
    reference = version_key(versions[max(versions)])
    return {g for g, version in versions.items() if version_key(version) < reference}


def version_line(version: str, parts: int) -> str:
    """The compatibility line of a server version: its first ``parts`` numbers."""
    return ".".join(version.split(".")[:parts])
