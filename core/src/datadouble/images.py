# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Golden images: identity, packing, and the image summary stored beside each one.

An image is identified by spec, group, engine, engine version and generation.
Each generation of an image line has a directory of its own, named for people
to read. By default the name is the build's start time in UTC and the exact
server version that built it; the spec's ``layout`` can name it otherwise
(see :func:`generation_names`). Each requested format is packed there as its
own compressed tar archive holding the engine's files under ``image/`` and the
build manifest as ``manifest.json``. The image summary, a few kilobytes of
JSON, sits next to the archives so it can be read without downloading them:

    shop/all/postgres-18/
      20261204T151100Z-18.1/
        logical.tar.gz
        physical.tar.gz
        summary.json

Each file's name is a prefix the layout chooses, empty by default, then its
fixed name. The build records the directory and the prefix in the summary's
identity, and every reader takes them from there.

The generation ID stays the image's identity: the summary, channels and PV
labels name it. Stores that cannot list keys, such as a web server, are read
through an index ``promote`` writes under each ``<spec>/<group>/``
(``index.json``), naming the group's image lines and, in each, the generations
with a summary, their directories and their file prefixes.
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

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    ValidationError,
    model_validator,
)

from datadouble.names import EngineName, Generation, GroupName, SpecName
from datadouble.spec import ImageFormat, Layout, LayoutPart, LayoutVariable, Locale, Strict
from datadouble.storage import ListingUnsupportedError, Store

CODEC: Literal["gz"] = "gz"
"""Compression for image archives (gzip, from the standard library)."""
_CHUNK = 1 << 20
SUMMARY = "summary.json"
"""The fixed part of the image summary's name in a generation's directory."""
REPORT = "verify.json"
"""The fixed part of the verification report's name."""
BUNDLE = "sigstore.json"
"""The fixed part of the signature bundle's name."""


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


def _file_prefix(prefix: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]*", prefix):
        message = f"{prefix!r} is not a file prefix"
        raise ValueError(message)
    return prefix


FilePrefix = Annotated[str, AfterValidator(_file_prefix)]
"""The text before each file's fixed name in a generation's directory; may be empty."""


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


class LayoutValues(_Model):
    """What a generation's ``layout`` templates are rendered from."""

    spec: SpecName
    group: GroupName
    engine: EngineName
    line: str
    """The image line's version, such as ``8.4``."""
    version: str
    """The exact server version that built the image."""
    generation: Generation


def _render(parts: tuple[LayoutPart, ...], values: Mapping[LayoutVariable, str]) -> str:
    return "".join(
        _UNSAFE.sub("_", values[part]) if isinstance(part, LayoutVariable) else part
        for part in parts
    )


def generation_names(
    layout: Layout, values: LayoutValues, taken: Mapping[str, Generation]
) -> tuple[str, str]:
    """A generation's directory in its image line, and the prefix of its files' names.

    Both come from the spec's ``layout``, rendered once. ``%{time}`` is the
    build's start time in UTC to the second, from the generation ID, so every
    name of one generation shows the same time however long it takes to write.
    Characters a store key cannot hold become ``_``. If another generation in
    ``taken`` (directory to generation) holds the directory's name, a dash and
    the ID's last four hex digits follow, and if that is taken too, a dash and
    the whole ID. The file prefix is rendered with the final directory name.
    """
    generation = values.generation
    stamp = _stamp(generation)
    if stamp is None:
        message = f"{generation!r} is not a generation ID"
        raise ImageError(message)
    rendered = {
        LayoutVariable.SPEC: values.spec,
        LayoutVariable.GROUP: values.group,
        LayoutVariable.ENGINE: values.engine,
        LayoutVariable.LINE: values.line,
        LayoutVariable.VERSION: values.version,
        LayoutVariable.TIME: stamp,
        LayoutVariable.ID: generation,
    }
    name = _render(layout.directory_parts(), rendered)
    directory = next(
        (c for c in (name, f"{name}-{generation[-4:]}") if taken.get(c, generation) == generation),
        f"{name}-{generation}",
    )
    prefix = _render(layout.prefix_parts(), {**rendered, LayoutVariable.DIRECTORY: directory})
    return directory, prefix


class ImageIdentity(_Model):
    """What an image is: the parts consumers select by, and where it is stored."""

    spec: SpecName
    group: GroupName
    engine: EngineName
    engine_version: str
    """The major version of the server that restores the image."""
    generation: Generation
    directory: DirectoryName
    """The generation's directory in its image line (:func:`generation_names`)."""
    file_prefix: FilePrefix
    """The text before each file's fixed name in the directory (:func:`generation_names`)."""

    def prefix(self) -> str:
        """The store directory holding this image's generations."""
        return f"{self.spec}/{self.group}/{self.engine}-{self.engine_version}"

    def location(self) -> str:
        """The store directory of this generation."""
        return f"{self.prefix()}/{self.directory}"

    def key(self, name: str) -> str:
        """The store key of the file whose fixed name is ``name``."""
        return f"{self.location()}/{self.file_prefix}{name}"

    def archive_key(self, image_format: ImageFormat) -> str:
        """The store key of one format's archive."""
        return self.key(f"{image_format}.tar.{CODEC}")

    def summary_key(self) -> str:
        """The store key of the image summary."""
        return self.key(SUMMARY)

    def report_key(self) -> str:
        """The store key of the verification report."""
        return self.key(REPORT)

    def bundle_key(self) -> str:
        """The store key of the signature bundle."""
        return self.key(BUNDLE)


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

    summary_format: Literal[3] = 3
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
    """The store key of the signature bundle, if the image is signed: always the
    identity's :meth:`ImageIdentity.bundle_key`."""

    @model_validator(mode="after")
    def _signature_key(self) -> "ImageSummary":
        if self.signature is not None and self.signature != self.identity.bundle_key():
            message = f"the signature {self.signature} is not {self.identity.bundle_key()}"
            raise ValueError(message)
        return self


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
    """One generation in an image index, with its directory and file prefix."""

    generation: Generation
    directory: DirectoryName
    file_prefix: FilePrefix

    def summary_key(self, prefix: str) -> str:
        """The store key of the generation's summary under the image line ``prefix``."""
        return f"{prefix}/{self.directory}/{self.file_prefix}{SUMMARY}"


class ImageIndex(_Model):
    """A group's image lines and generations, for stores that cannot list keys."""

    index_format: Literal[3] = 3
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
            prefix.rsplit("/", 1)[1]: tuple(_entries(store, prefix).values())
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
            if key.endswith(SUMMARY) and key.count("/") == _LINE_DEPTH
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


def _summary_keys(store: Store, prefix: str) -> list[str]:
    """The keys in a line's generation directories that may be summaries, whatever the layout."""
    depth = prefix.count("/") + 2
    return [k for k in store.list(f"{prefix}/") if k.endswith(SUMMARY) and k.count("/") == depth]


def _accepted(store: Store, key: str) -> ImageSummary | None:
    """The summary under ``key``, if it is one and its identity names ``key``."""
    summary = summary_at(store, key)
    return summary if summary is not None and summary.identity.summary_key() == key else None


def _listed(store: Store, prefix: str) -> dict[Generation, ImageSummary]:
    """The summaries a listing finds under an image line, each where its identity says."""
    found: dict[Generation, ImageSummary] = {}
    for key in _summary_keys(store, prefix):
        summary = _accepted(store, key)
        if summary is not None:
            found[summary.identity.generation] = summary
    return found


def _entries(store: Store, prefix: str) -> dict[Generation, IndexedGeneration]:
    """The generations with a summary under an image line, oldest first, and where they are.

    A store that can list keys is searched for summaries, each of which counts only
    where its identity names. A store that cannot is read through the group's index.
    """
    try:
        found = {
            g: IndexedGeneration(
                generation=g,
                directory=s.identity.directory,
                file_prefix=s.identity.file_prefix,
            )
            for g, s in _listed(store, prefix).items()
        }
    except ListingUnsupportedError:
        spec, group, line = prefix.split("/")
        entries = read_index(store, spec, group).lines.get(line, ())
        found = {entry.generation: entry for entry in entries}
    return dict(sorted(found.items()))


def summaries(store: Store, prefix: str) -> dict[Generation, ImageSummary]:
    """Every generation's summary under an image line, oldest first, each read once.

    A store that cannot list keys is read through the group's index.
    """
    try:
        found = _listed(store, prefix)
    except ListingUnsupportedError:
        found = {
            g: s
            for g, entry in _entries(store, prefix).items()
            if (s := _accepted(store, entry.summary_key(prefix))) is not None
            and s.identity.generation == g
        }
    return dict(sorted(found.items()))


def held(store: Store, location: str) -> set[Generation]:
    """The generations whose summaries sit in one generation directory, ``location``."""
    keys = [k for k in store.list(f"{location}/") if k.endswith(SUMMARY)]
    return {s.identity.generation for k in keys if (s := _accepted(store, k)) is not None}


def stored(store: Store, prefix: str) -> dict[Generation, str]:
    """The generations with a summary under an image line, oldest first, and their directories.

    A store that cannot list keys is read through the group's index.
    """
    return {g: entry.directory for g, entry in _entries(store, prefix).items()}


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

    A store that can list keys is searched among the line's summaries, first
    those whose key shows the generation's ID or start time, as the default
    layout's names do. A store that cannot list keys is read through the
    group's index.
    """
    stamp = _stamp(generation)
    if stamp is None:
        return None
    try:
        keys = _summary_keys(store, prefix)
    except ListingUnsupportedError:
        entry = _entries(store, prefix).get(generation)
        keys = [] if entry is None else [entry.summary_key(prefix)]
    likely = [k for k in keys if generation in k or stamp in k]
    for key in likely + [k for k in keys if k not in likely]:
        summary = _accepted(store, key)
        if summary is not None and summary.identity.generation == generation:
            return summary
    return None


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
