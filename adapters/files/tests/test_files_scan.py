# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""What the files PII scan reads: plain and UTF-16 text, zip archives and documents."""

import gzip
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

import datadouble_files.scan as scan_module
from datadouble.engine import Unscanned, UnscannedReason
from datadouble.names import ColumnRef
from datadouble_files.scan import DEPTH, text_runs
from datadouble_files.tree import CONTENT, table_name
from datadouble_files.working import FilesRestored

EMAIL = "jane.roe@example.net"


def runs(tmp_path: Path, data: bytes) -> list[str | Unscanned]:
    file = tmp_path / "file"
    file.write_bytes(data)
    return list(text_runs(file))


def unreadable(found: list[str | Unscanned]) -> bool:
    unscanned = [value for value in found if isinstance(value, Unscanned)]
    assert all(value.reason is UnscannedReason.UNREADABLE for value in unscanned)
    # Only ever one, after the text.
    assert unscanned in ([], found[-1:])
    return bool(unscanned)


def archive(members: dict[str, bytes], comment: bytes = b"") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as written:
        written.comment = comment
        for name, content in members.items():
            written.writestr(name, content)
    return buffer.getvalue()


def patched_size(data: bytes, size: int) -> bytes:
    """An archive whose one member's headers give ``size`` as its unpacked size."""
    patched = bytearray(data)
    for header, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        at = patched.index(header) + offset
        patched[at : at + 4] = size.to_bytes(4, "little")
    return bytes(patched)


def patched(data: bytes, field: int, value: int) -> bytes:
    """An archive with a 2-byte field of its one member's headers replaced.

    Field 0 is the flags and 2 the compression method, which follow the
    version (local header) or the two versions (central directory).
    """
    patched = bytearray(data)
    for header, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = patched.index(header) + offset + field
        patched[at : at + 2] = value.to_bytes(2, "little")
    return bytes(patched)


def test_plain_and_utf16_text(tmp_path: Path) -> None:
    assert runs(tmp_path, f"Contact: {EMAIL}\n".encode()) == [f"Contact: {EMAIL}"]
    for encoding in ("utf-16", "utf-16-le", "utf-16-be"):
        found = runs(tmp_path, f"\x01Contact: {EMAIL}".encode(encoding))
        assert found == [f"Contact: {EMAIL}"], encoding
    # A UTF-16 string inside a binary file, as older Office documents store text.
    assert runs(tmp_path, b"\x00\x01" + EMAIL.encode("utf-16-le") + b"\x02\x00") == [EMAIL]


def test_office_documents(tmp_path: Path) -> None:
    # Word splits text across runs; paragraphs stay apart; a relationship keeps a link's target.
    document = (
        b'<?xml version="1.0"?><w:document><w:body><w:p><w:r><w:t>Write to supp</w:t></w:r>'
        b"<w:r><w:t>ort@example.com</w:t></w:r></w:p><w:p><w:r><w:t>Tenant &amp; "
        + EMAIL.encode()
        + b"</w:t><w:br/><w:t>Unit 4B, floor 2</w:t></w:r></w:p></w:body></w:document>"
    )
    relationships = (
        b'<?xml version="1.0"?><Relationships>'
        b"<Relationship Id='rId1' Target=\"mailto:ann@example.org?a=1&amp;b=2\"/>"
        b"</Relationships>"
    )
    found = runs(
        tmp_path,
        archive(
            {
                "[Content_Types].xml": b"<Types/>",
                "word/document.xml": document,
                "word/_rels/document.xml.rels": relationships,
                "word/media/": b"",
                "hidden/": b"directory entry with data",
            },
            comment=b"Saved by Ann Example",
        ),
    )
    assert not unreadable(found)
    for expected in (
        "Write to support@example.com",
        f"Tenant & {EMAIL}",
        "Unit 4B, floor 2",
        "mailto:ann@example.org?a=1&b=2",
        "Saved by Ann Example",
        "word/document.xml",
        "directory entry with data",
    ):
        assert expected in found, expected


def test_markup_files_and_utf16_documents(tmp_path: Path) -> None:
    page = b"<!DOCTYPE html><html><body><p>jane.roe@<b>example.net</b></p><p>Next one</p>"
    assert runs(tmp_path, page) == [EMAIL, "Next one"]
    # A plain text file that starts with a bracket keeps its brackets.
    assert runs(tmp_path, f"<{EMAIL}> wrote:".encode()) == [f"<{EMAIL}> wrote:"]
    # An XML part in UTF-16, and text in UTF-16 with letters outside ASCII.
    part = f'<?xml version="1.0" encoding="UTF-16"?><p>{EMAIL}</p>'.encode("utf-16")
    assert EMAIL in runs(tmp_path, archive({"content.xml": part}))
    # Letters outside ASCII end a run, as they do in UTF-8.
    assert runs(tmp_path, f"José García {EMAIL}".encode("utf-16")) == [f"a {EMAIL}"]


def test_opendocument_and_nested_archives(tmp_path: Path) -> None:
    odt = archive(
        {
            "mimetype": b"application/vnd.oasis.opendocument.text",
            "content.xml": (
                f'\ufeff<?xml version="1.0"?><office:text><text:p>{EMAIL}</text:p></office:text>'
            ).encode(),
        }
    )
    found = runs(tmp_path, archive({"letters/letter.odt": odt, "notes.txt": b"call 617-222-3344"}))
    assert not unreadable(found)
    assert EMAIL in found
    assert "call 617-222-3344" in found
    # Archives in archives are opened a few levels deep, and no deeper.
    nested = archive({"note.txt": EMAIL.encode()})
    for _ in range(DEPTH - 1):
        nested = archive({"inner.zip": nested})
    assert runs(tmp_path, nested)[-1] == EMAIL
    found = runs(tmp_path, archive({"inner.zip": nested}))
    assert unreadable(found)


def test_archive_members_out_of_reach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Encrypted: the scan reads the names, but reports the file.
    found = runs(tmp_path, patched(archive({"secret-report.txt": b"ciphertext"}), 0, 0x1))
    assert "secret-report.txt" in found
    assert unreadable(found)
    # A compression method Python can't read.
    assert unreadable(runs(tmp_path, patched(archive({"member.txt": b"text"}), 2, 99)))
    # Data that doesn't match its checksum.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as written:
        written.writestr("member.txt", b"original text")
    corrupt = buffer.getvalue().replace(b"original", b"modified")
    assert unreadable(runs(tmp_path, corrupt))
    # A member larger than the scan reads, and a file whose archives unpack past its budget.
    large = archive({"large.txt": b"x" * 100, "small.txt": b"y" * 10})
    monkeypatch.setattr(scan_module, "SCAN_LIMIT", 50)
    assert unreadable(runs(tmp_path, large))
    monkeypatch.setattr(scan_module, "SCAN_LIMIT", 1000)
    monkeypatch.setattr(scan_module, "BUDGET", 105)
    assert unreadable(runs(tmp_path, large))
    monkeypatch.setattr(scan_module, "BUDGET", 110)
    assert not unreadable(runs(tmp_path, large))
    # A size in the header smaller than the data: never unpacked past it.
    lying = patched_size(archive({"member.txt": b"z" * 10_000}), 10)
    assert unreadable(runs(tmp_path, lying))


def test_corrupt_members(tmp_path: Path) -> None:
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, zipfile.ZIP_DEFLATED):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", method) as written:
            written.writestr("member.txt", EMAIL.encode() * 50)
        data = bytearray(buffer.getvalue())
        start = data.index(b"member.txt") + len("member.txt")
        data[start + 4 : start + 24] = b"\xff" * 20
        assert unreadable(runs(tmp_path, bytes(data))), method


def test_tar_archives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def tar(members: dict[str, bytes]) -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as written:
            folder = tarfile.TarInfo("folder")
            folder.type = tarfile.DIRTYPE
            written.addfile(folder, None)
            for name, content in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(content)
                written.addfile(info, io.BytesIO(content))
        return buffer.getvalue()

    letter = archive({"word/document.xml": f'<?xml version="1.0"?><p>{EMAIL}</p>'.encode()})
    found = runs(tmp_path, tar({"letters/letter.docx": letter, "notes.txt": b"call 617-222-3344"}))
    assert not unreadable(found)
    assert EMAIL in found
    assert "letters/letter.docx" in found
    found = runs(tmp_path, tar({"notes.gz": gzip.compress(EMAIL.encode())}))
    assert unreadable(found)
    # A tar cut short, in a member's data or in a header, is read as bytes.
    whole = tar({"notes.txt": EMAIL.encode() * 100})
    for cut in (1100, 1000):
        assert unreadable(runs(tmp_path, whole[:cut])), cut
    monkeypatch.setattr(scan_module, "DEPTH", 0)
    found = runs(tmp_path, tar({"notes.txt": EMAIL.encode()}))
    assert EMAIL in found
    assert unreadable(found)


def test_zip_archives_after_other_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A self-extracting archive: a program, then the archive.
    program = b"MZ\x90\x00 a self-extracting program stub\x00\x00"
    found = runs(tmp_path, program + archive({"notes.txt": EMAIL.encode()}))
    assert not unreadable(found)
    assert "notes.txt" in found
    assert EMAIL in found
    # Bytes that only happen to hold the end marker are read as bytes, unreported.
    found = runs(tmp_path, b"binary data, then PK\x05\x06 and nothing like an archive")
    assert not unreadable(found)
    monkeypatch.setattr(scan_module, "DEPTH", 0)
    found = runs(tmp_path, program + archive({"notes.txt": EMAIL.encode()}))
    assert EMAIL not in found
    assert unreadable(found)


def test_files_the_scan_cannot_read(tmp_path: Path) -> None:
    # Not a zip archive after all: its bytes are still read.
    found = runs(tmp_path, b"PK\x03\x04 then plain text, not an archive")
    assert " then plain text, not an archive" in found
    assert unreadable(found)
    assert unreadable(runs(tmp_path, gzip.compress(EMAIL.encode())))
    assert unreadable(runs(tmp_path, b"BZh91AY&SY" + b"\x00" * 20))
    assert not unreadable(runs(tmp_path, b"BZh, a text file that starts like bzip2"))
    pdf = b"%PDF-1.7\n1 0 obj << /Author (Ann Example) /Filter /FlateDecode >> stream\n"
    found = runs(tmp_path, pdf)
    assert "1 0 obj << /Author (Ann Example) /Filter /FlateDecode >> stream" in found
    assert unreadable(found)
    assert not unreadable(runs(tmp_path, b"%PDF-1.4\n(an uncompressed page) Tj\n"))
    assert not unreadable(runs(tmp_path, b"A note about /Filter settings, not a PDF"))
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
    assert unreadable(runs(tmp_path, png + b"\x00\x00\x00\x20zTXtComment\x00\x00compressed"))
    assert not unreadable(runs(tmp_path, png + b"\x00\x00\x00\x10tEXtAuthor\x00Ann Example"))


def test_restored_trees_report_unreadable_files(tmp_path: Path) -> None:
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "notes.gz").write_bytes(gzip.compress(EMAIL.encode()))
    content = ColumnRef(table=table_name("documents"), column=CONTENT)
    (value,) = [v for v in FilesRestored(tmp_path).text_values(content) if isinstance(v, Unscanned)]
    assert value.reason is UnscannedReason.UNREADABLE
    assert value.length == (tmp_path / "documents" / "notes.gz").stat().st_size
