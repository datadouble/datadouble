# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import datetime as dt
import errno
import io
import json
import os
import stat
import tarfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from datadouble.images import (
    ImageError,
    ImageIdentity,
    ImageIndex,
    ImageSummary,
    IndexedGeneration,
    LayoutValues,
    Verification,
    digest,
    generation_names,
    generation_time,
    generations,
    image_lines,
    index_key,
    named,
    new_generation,
    outdated,
    pack,
    read_index,
    read_summary,
    stored,
    summaries,
    unpack,
    version_key,
    version_line,
    write_index,
)
from datadouble.names import EngineName, Generation, GroupName, SpecName
from datadouble.settings import SettingsError
from datadouble.spec import ImageFormat, Layout, Strict
from datadouble.storage import (
    FilesystemStore,
    Store,
    StoreError,
    check_key,
    directory_mode,
    filesystem_store,
)
from fakes import Unlisted


def test_keys() -> None:
    assert check_key("a/b-1/c.json") == "a/b-1/c.json"
    for bad in ("", "/abs", "a//b", "a/../b", "a/./b", "a b", "a/"):
        with pytest.raises(StoreError, match="not a valid store key"):
            check_key(bad)


def test_filesystem_store(tmp_path: Path) -> None:
    store = FilesystemStore(tmp_path / "store")
    assert store.list("") == []
    assert store.get_bytes("x/y") is None
    assert not store.get_file("x/y", tmp_path / "out")
    store.put_bytes("x/y", b"one")
    source = tmp_path / "source"
    source.write_bytes(b"two")
    store.put_file("x/z", source)
    assert store.get_bytes("x/y") == b"one"
    assert store.get_file("x/z", tmp_path / "out")
    assert (tmp_path / "out").read_bytes() == b"two"
    assert store.list("x/") == ["x/y", "x/z"]
    assert store.list("y") == []
    assert store.describe() == f"filesystem:{tmp_path / 'store'}"


def test_failed_writes_leave_nothing(tmp_path: Path) -> None:
    store = FilesystemStore(tmp_path)
    with pytest.raises(FileNotFoundError):
        store.put_file("a/b", tmp_path / "missing")
    assert [p.name for p in (tmp_path / "a").iterdir()] == []
    assert store.list("") == []


def test_filesystem_settings(tmp_path: Path) -> None:
    assert isinstance(filesystem_store({"path": str(tmp_path)}), FilesystemStore)
    with pytest.raises(SettingsError, match="filesystem store settings are invalid: path"):
        filesystem_store({"path": 3})


@pytest.fixture
def restrictive_umask() -> Iterator[None]:
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.usefixtures("restrictive_umask")
def test_the_default_mode(tmp_path: Path) -> None:
    store = filesystem_store({"path": str(tmp_path / "store")})
    store.put_bytes("shop/all/one.json", b"{}")
    source = tmp_path / "source"
    source.write_bytes(b"image")
    store.put_file("shop/all/two.tar.gz", source)
    assert _mode(tmp_path / "store/shop/all/one.json") == 0o640
    assert _mode(tmp_path / "store/shop/all/two.tar.gz") == 0o640
    for directory in ("store", "store/shop", "store/shop/all"):
        assert _mode(tmp_path / directory) == 0o750


@pytest.mark.usefixtures("restrictive_umask")
@pytest.mark.parametrize(
    ("mode", "file", "directory"),
    [("0644", 0o644, 0o755), ("600", 0o600, 0o700), ("0604", 0o604, 0o705), ("0740", 0o740, 0o750)],
)
def test_an_explicit_mode(tmp_path: Path, mode: str, file: int, directory: int) -> None:
    store = filesystem_store({"path": str(tmp_path / "store"), "mode": mode})
    store.put_bytes("a/b", b"one")
    store.put_bytes("a/b", b"two")
    assert _mode(tmp_path / "store/a/b") == file
    assert _mode(tmp_path / "store/a") == directory
    assert _mode(tmp_path / "store") == directory


@pytest.mark.usefixtures("restrictive_umask")
def test_directories_that_exist_keep_their_mode(tmp_path: Path) -> None:
    (tmp_path / "store").mkdir(mode=0o700)
    store = filesystem_store({"path": str(tmp_path / "store"), "mode": "0644"})
    store.put_bytes("a/b", b"one")
    assert _mode(tmp_path / "store") == 0o700
    assert _mode(tmp_path / "store/a") == 0o755


def test_directory_modes() -> None:
    assert directory_mode(0o640) == 0o750
    assert directory_mode(0o644) == 0o755
    assert directory_mode(0o600) == 0o700


@pytest.mark.parametrize(
    "mode",
    [
        "0660",
        "0646",
        "0666",
        "0400",
        "0200",
        "0040",
        "1640",
        "4640",
        "640 ",
        "0o640",
        "0x1a0",
        "",
        "0648",
        "0640\n",
    ],
)
def test_refused_modes(tmp_path: Path, mode: str) -> None:
    with pytest.raises(SettingsError, match="filesystem store settings are invalid: mode"):
        filesystem_store({"path": str(tmp_path), "mode": mode})


def test_a_mode_that_cannot_be_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a").mkdir()
    store = FilesystemStore(tmp_path)

    def refuse(*_: object) -> None:
        raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(Path, "chmod", refuse)
    with pytest.raises(
        StoreError,
        match=r"cannot set the mode of a/b in filesystem:.*: Operation not permitted",
    ):
        store.put_bytes("a/b", b"data")
    assert list((tmp_path / "a").iterdir()) == []


def test_a_mode_must_be_a_string(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="filesystem store settings are invalid: mode"):
        filesystem_store({"path": str(tmp_path), "mode": 0o640})


def test_pack_and_unpack(tmp_path: Path) -> None:
    source = tmp_path / "files"
    (source / "deep").mkdir(parents=True)
    (source / "deep" / "data").write_bytes(b"rows")
    archive = tmp_path / "image.tar.gz"
    found = pack(source, b'{"m": 1}', archive)
    assert found == digest(archive)
    assert found.size == archive.stat().st_size
    image, manifest = unpack(archive, tmp_path / "out")
    assert manifest == b'{"m": 1}'
    assert (image / "deep" / "data").read_bytes() == b"rows"
    assert not (tmp_path / "image.tar.gz.manifest.json").exists()


def test_unpack_rejects_other_archives(tmp_path: Path) -> None:
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(b"not an archive")
    with pytest.raises(ImageError, match=r"cannot unpack junk\.tar\.gz"):
        unpack(junk, tmp_path / "a")
    other = tmp_path / "other.tar.gz"
    with tarfile.open(other, "w:gz") as archive:
        info = tarfile.TarInfo("readme")
        info.size = 2
        archive.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(ImageError, match="is not a Datadouble image"):
        unpack(other, tmp_path / "b")
    escape = tmp_path / "escape.tar.gz"
    with tarfile.open(escape, "w:gz") as archive:
        info = tarfile.TarInfo("../outside")
        info.size = 2
        archive.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(ImageError, match="cannot unpack"):
        unpack(escape, tmp_path / "c")
    assert not (tmp_path / "outside").exists()


def test_generations_sort_by_time() -> None:
    early, late = new_generation(1_000), new_generation(2_000)
    assert early < late
    assert len(new_generation()) == 16


def test_a_store_it_cannot_write(tmp_path: Path) -> None:
    (tmp_path / "store").write_text("not a directory", encoding="utf-8")
    store = FilesystemStore(tmp_path / "store")
    with pytest.raises(
        StoreError, match=r"cannot write a/b to filesystem:.*store: Not a directory"
    ):
        store.put_bytes("a/b", b"data")


@pytest.mark.parametrize(
    ("version", "parts", "line"),
    [("8.4.13", 2, "8.4"), ("8.4.13", 1, "8"), ("17.2", 1, "17"), ("18", 2, "18")],
)
def test_version_lines(version: str, parts: int, line: str) -> None:
    assert version_line(version, parts) == line


G1, G2, G3 = (Generation(f"{millis:012x}0001") for millis in (1_000, 1_500, 2_000))


def put_summary(
    store: Store, line: str, generation: Generation, server: str, layout: Layout | None = None
) -> ImageSummary:
    """Write a generation's summary in its directory, as ``run`` would."""
    engine, _, version = line.rpartition("-")
    prefix = f"shop/all/{line}"
    taken = {d: g for g, d in stored(store, prefix).items()}
    values = LayoutValues(
        spec=SpecName("shop"),
        group=GroupName("all"),
        engine=EngineName(engine),
        line=version,
        version=server,
        generation=generation,
    )
    directory, file_prefix = generation_names(layout or Layout(), values, taken)
    summary = ImageSummary(
        identity=ImageIdentity(
            spec=SpecName("shop"),
            group=GroupName("all"),
            engine=EngineName(engine),
            engine_version=version,
            generation=generation,
            directory=directory,
            file_prefix=file_prefix,
        ),
        built_at=dt.datetime(2026, 12, 4, tzinfo=dt.UTC),
        archives=(),
        manifest_sha256="0" * 64,
        verification=Verification(passed=True, checks=1, failed=0),
        strict=Strict(),
        server_version=server,
    )
    store.put_bytes(summary.identity.summary_key(), summary.model_dump_json().encode())
    return summary


def values(generation: str, version: str = "8.4.11") -> LayoutValues:
    return LayoutValues(
        spec=SpecName("shop-qa"),
        group=GroupName("omnibus"),
        engine=EngineName("mysql"),
        line="8.4",
        version=version,
        generation=Generation(generation),
    )


def test_generation_directories() -> None:
    generation = Generation("019aea7d0e4f9c2b")
    assert generation_time(generation) == dt.datetime(
        2025, 12, 4, 17, 50, 55, 567000, tzinfo=dt.UTC
    )
    assert generation_time(Generation("nope")) is None
    name = "20251204T175055Z-8.4.11"

    def directory(version: str, taken: dict[str, Generation]) -> str:
        found, prefix = generation_names(Layout(), values(generation, version), taken)
        assert prefix == ""
        return found

    assert directory("8.4.11", {}) == name
    assert directory("8.4.11", {name: generation}) == name
    other = Generation("019aea7d0e4f0001")
    taken = {name: other}
    assert directory("8.4.11", taken) == f"{name}-9c2b"
    taken[f"{name}-9c2b"] = Generation("019aea7d0e009c2b")
    assert directory("8.4.11", taken) == f"{name}-{generation}"
    assert directory("16.0 (CU28)", {}) == "20251204T175055Z-16.0__CU28_"
    with pytest.raises(ImageError, match="'g1' is not a generation ID"):
        generation_names(Layout(), values("g1"), {})


# 2026-12-05T19:01:34.250Z
SHOP_QA = Generation(f"{1_796_497_294_250:012x}9c2b")


def test_layout_templates_name_the_directory_and_files() -> None:
    layout = Layout(directory="%{spec}-%{time}-%{version}", file="%{directory}-%{file}")
    directory, prefix = generation_names(layout, values(SHOP_QA), {})
    assert directory == "shop-qa-20261205T190134Z-8.4.11"
    assert prefix == "shop-qa-20261205T190134Z-8.4.11-"
    identity = ImageIdentity(
        spec=SpecName("shop-qa"),
        group=GroupName("omnibus"),
        engine=EngineName("mysql"),
        engine_version="8.4",
        generation=SHOP_QA,
        directory=directory,
        file_prefix=prefix,
    )
    assert identity.archive_key(ImageFormat.LOGICAL) == (
        "shop-qa/omnibus/mysql-8.4/shop-qa-20261205T190134Z-8.4.11/"
        "shop-qa-20261205T190134Z-8.4.11-logical.tar.gz"
    )
    assert identity.summary_key().endswith("/shop-qa-20261205T190134Z-8.4.11-summary.json")
    assert identity.report_key().endswith("-8.4.11-verify.json")
    assert identity.bundle_key().endswith("-8.4.11-sigstore.json")
    every = Layout(
        directory="%{spec}.%{group}.%{engine}.%{line}.%{version}.%{time}.%{id}",
        file="%{id}_%{time}_%{directory}_%{file}",
    )
    directory, prefix = generation_names(every, values(SHOP_QA, "16.0 (CU28)"), {})
    assert directory == f"shop-qa.omnibus.mysql.8.4.16.0__CU28_.20261205T190134Z.{SHOP_QA}"
    assert prefix == f"{SHOP_QA}_20261205T190134Z_{directory}_"


def test_collisions_suffix_a_templated_directory_and_its_files() -> None:
    layout = Layout(directory="%{spec}-%{time}", file="%{directory}-%{file}")
    name = "shop-qa-20261205T190134Z"
    others = {name: Generation("0000000000010001")}
    directory, prefix = generation_names(layout, values(SHOP_QA), others)
    assert (directory, prefix) == (f"{name}-9c2b", f"{name}-9c2b-")
    others[directory] = Generation("0000000000029c2b")
    directory, prefix = generation_names(layout, values(SHOP_QA), others)
    assert directory == f"{name}-{SHOP_QA}"
    assert prefix == f"{directory}-"


def test_a_generation_is_named_by_its_id_or_directory() -> None:
    directories = {G1: "a", G2: "b"}
    assert named(directories, G2) == G2
    assert named(directories, "a") == G1
    assert named(directories, "c") is None


@pytest.mark.parametrize(
    ("versions", "older"),
    [
        ({}, set[str]()),
        ({"1": "8.4.9", "2": "8.4.13", "3": "8.4.10"}, {"1"}),
        ({"1": "8.4.13", "2": "8.4.9"}, set[str]()),
        ({"1": "16.0.4325.4-CU28", "2": "16.0.4325.4-CU29"}, {"1"}),
    ],
)
def test_outdated_servers(versions: dict[str, str], older: set[str]) -> None:
    assert outdated({Generation(g): v for g, v in versions.items()}) == older
    assert version_key("8.4.9") < version_key("8.4.13")


def test_stores_that_cannot_list_read_the_index(tmp_path: Path) -> None:
    store = FilesystemStore(tmp_path)
    put_summary(store, "fake-9", G2, "9.1")
    first = put_summary(store, "fake-18", G1, "18.1")
    third = put_summary(store, "fake-18", G3, "18.1")
    store.put_bytes(third.identity.archive_key(ImageFormat.PHYSICAL), b"{}")
    store.put_bytes("shop/all/fake-18/channels/latest.json", b"{}")
    unlisted = Unlisted(tmp_path)
    assert image_lines(unlisted, "shop", "all") == []
    assert read_summary(unlisted, "shop/all/fake-18", G1) is None
    index = write_index(store, "shop", "all")
    assert index.lines == {
        "fake-9": (
            IndexedGeneration(generation=G2, directory="19700101T000001Z-9.1", file_prefix=""),
        ),
        "fake-18": (
            IndexedGeneration(generation=G1, directory="19700101T000001Z-18.1", file_prefix=""),
            IndexedGeneration(generation=G3, directory="19700101T000002Z-18.1", file_prefix=""),
        ),
    }
    assert read_index(unlisted, "shop", "all") == index
    assert image_lines(unlisted, "shop", "all") == image_lines(store, "shop", "all")
    assert image_lines(unlisted, "shop", "all") == ["shop/all/fake-9", "shop/all/fake-18"]
    assert generations(unlisted, "shop/all/fake-18") == [G1, G3]
    assert generations(unlisted, "shop/all/fake-17") == []
    assert read_summary(unlisted, "shop/all/fake-18", G1) == first
    assert read_summary(store, "shop/all/fake-18", G3) == third
    assert read_summary(unlisted, "shop/all/fake-18", G2) is None
    assert read_summary(store, "shop/all/fake-18", Generation("g1")) is None
    store.delete(third.identity.summary_key())
    assert read_summary(unlisted, "shop/all/fake-18", G3) is None
    # A summary in a directory its identity does not name is not this generation's.
    store.put_bytes(first.identity.summary_key(), third.model_dump_json().encode())
    assert read_summary(unlisted, "shop/all/fake-18", G1) is None
    assert read_summary(store, "shop/all/fake-18", G1) is None
    # A summary in the directory the index names, but whose identity names another,
    # is not that generation's either.
    moved = first.model_copy(
        update={"identity": first.identity.model_copy(update={"directory": "elsewhere"})}
    )
    store.put_bytes(first.identity.summary_key(), moved.model_dump_json().encode())
    assert read_summary(unlisted, "shop/all/fake-18", G1) is None
    store.put_bytes(first.identity.summary_key(), first.model_dump_json().encode())
    assert read_summary(unlisted, "shop/all/fake-18", G1) == first
    assert store.list("shop/all/index") == [index_key("shop", "all")]
    store.put_bytes(index_key("shop", "all"), b'{"lines": {"fake-18": 3}}')
    with pytest.raises(ImageError, match=r"^shop/all/index\.json in filesystem:.* is not a valid"):
        image_lines(unlisted, "shop", "all")


def test_generations_written_under_other_layouts_stay_readable(tmp_path: Path) -> None:
    store = FilesystemStore(tmp_path)
    old = put_summary(store, "fake-18", G1, "18.1")
    custom = Layout(directory="%{spec}-%{id}", file="%{directory}-%{file}")
    new = put_summary(store, "fake-18", G2, "18.1", custom)
    bare = put_summary(store, "fake-18", G3, "18.1", Layout(directory="g%{time}", file="x%{file}"))
    assert new.identity.summary_key() == f"shop/all/fake-18/shop-{G2}/shop-{G2}-summary.json"
    assert bare.identity.summary_key() == "shop/all/fake-18/g19700101T000002Z/xsummary.json"
    prefix = "shop/all/fake-18"
    assert stored(store, prefix) == {
        G1: old.identity.directory,
        G2: f"shop-{G2}",
        G3: "g19700101T000002Z",
    }
    assert image_lines(store, "shop", "all") == [prefix]
    for summary in (old, new, bare):
        assert read_summary(store, prefix, summary.identity.generation) == summary
    index = write_index(store, "shop", "all")
    assert index.lines[prefix.rsplit("/", 1)[1]][1] == IndexedGeneration(
        generation=G2, directory=f"shop-{G2}", file_prefix=f"shop-{G2}-"
    )
    unlisted = Unlisted(tmp_path)
    for summary in (old, new, bare):
        assert read_summary(unlisted, prefix, summary.identity.generation) == summary
    everything = {G1: old, G2: new, G3: bare}
    assert summaries(store, prefix) == everything
    assert summaries(unlisted, prefix) == everything
    # An index entry pointing at another generation's summary finds nothing.
    lying = ImageIndex(
        lines={
            "fake-18": (
                IndexedGeneration(generation=G1, directory=f"shop-{G2}", file_prefix=f"shop-{G2}-"),
            )
        }
    )
    store.put_bytes(index_key("shop", "all"), lying.model_dump_json().encode())
    assert summaries(unlisted, prefix) == {}


def test_a_summary_names_its_own_signature(tmp_path: Path) -> None:
    summary = put_summary(FilesystemStore(tmp_path), "fake-18", G1, "18.1")
    signed = summary.model_copy(update={"signature": summary.identity.bundle_key()})
    assert ImageSummary.model_validate_json(signed.model_dump_json()) == signed
    elsewhere = summary.model_copy(update={"signature": "shop/all/fake-18/x/sigstore.json"})
    with pytest.raises(ValidationError, match="is not shop/all/fake-18/"):
        ImageSummary.model_validate_json(elsewhere.model_dump_json())


def test_an_unreadable_summary_is_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = FilesystemStore(tmp_path)
    good = put_summary(store, "fake-18", G3, "18.1")
    # Such as one an older version wrote.
    store.put_bytes("shop/all/fake-18/19700101T000001Z-18.1/summary.json", b'{"summary_format": 1}')
    assert stored(store, "shop/all/fake-18") == {G3: good.identity.directory}
    assert read_summary(store, "shop/all/fake-18", G1) is None
    assert "warning: skipping shop/all/fake-18/19700101T000001Z-18.1/summary.json" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("directory", "file_prefix"),
    [("..", ""), (".", ""), ("../fake-9/x", ""), ("a/b", ""), ("", ""), ("a", "../"), ("a", "b/")],
)
def test_index_directories_stay_in_their_line(
    tmp_path: Path, directory: str, file_prefix: str
) -> None:
    store = FilesystemStore(tmp_path)
    entry = {"generation": G1, "directory": directory, "file_prefix": file_prefix}
    index = {"index_format": 3, "lines": {"fake-18": [entry]}}
    store.put_bytes(index_key("shop", "all"), json.dumps(index).encode())
    with pytest.raises(ImageError, match="is not a valid image index"):
        read_index(Unlisted(tmp_path), "shop", "all")
