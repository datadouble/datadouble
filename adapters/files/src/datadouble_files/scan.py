# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The text the PII scan reads in a file.

The scan reads runs of six or more printable ASCII characters, stored one
byte each or as UTF-16 in either byte order. That finds text in text files,
in the metadata binary files carry, such as a photo's EXIF fields, and in
formats that store text as UTF-16, such as older Office documents. A file
that starts with a UTF-16 byte order mark is decoded first.

Zip and tar archives are opened, and so are the formats built on zip,
and a zip archive after other data, such as a self-extracting archive:
Office Open XML (``.docx``, ``.xlsx``, ``.pptx``), OpenDocument and others.
The scan reads each member's name and contents, and archives inside
archives, a few levels deep.

An XML or HTML document, such as an Office document's parts, is read as
text with its tags removed, so text that the format splits across elements
is read whole. Paragraphs, cells and line breaks end a run, so a run is
about one paragraph, not the whole document. Each attribute value, such as
a link's target, is a run of its own.

Some files hold text the scan cannot reach: compressed formats it does not
open (gzip, bzip2, xz, zstd, lz4, ``compress``, 7z, RAR), PDFs with
filtered streams, which is most of them, PNG images with compressed text
chunks, and archive members that are encrypted, corrupt, compressed in a
way Python cannot read, or too large. Such a file is still read as bytes,
and the scan then reports it as unscanned. A format the scan does not
recognize at all is read as bytes and not reported.
"""

import html
import io
import lzma
import re
import tarfile
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from datadouble.engine import SCAN_LIMIT, Unscanned, UnscannedReason

_ASCII = re.compile(rb"[\x20-\x7e]{6,}")
_UTF16 = re.compile(rb"(?:[\x20-\x7e]\x00){6,}|(?:\x00[\x20-\x7e]){6,}")
_ZIP = (b"PK\x03\x04", b"PK\x05\x06")
_EOCD = b"PK\x05\x06"
"""The marker of a zip archive's end, which a zip after other data still has."""
_EOCD_SEARCH = 22 + 0xFFFF
"""How far from a file's end the marker can be: its record, and the longest comment."""
_TAR = b"ustar"
_TAR_MAGIC_AT = 257
_COMPRESSED = re.compile(
    rb"\x1f\x8b"  # gzip
    rb"|\x1f\x9d"  # compress
    rb"|BZh[1-9]1AY&SY"  # bzip2
    rb"|\xfd7zXZ\x00"  # xz
    rb"|\x28\xb5\x2f\xfd"  # zstd
    rb"|\x04\x22\x4d\x18"  # lz4
    rb"|7z\xbc\xaf\x27\x1c"  # 7z
    rb"|Rar!\x1a\x07"  # RAR
)
_PNG = b"\x89PNG\r\n\x1a\n"
_PNG_COMPRESSED_TEXT = re.compile(rb"zTXt|iTXt")
_PDF = b"%PDF-"
_PDF_START = 1024
"""How far into a file a PDF's header may start."""
_FILTER = re.compile(rb"/Filter\b")
_BOM = b"\xef\xbb\xbf"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_MARKUP = re.compile(rb"\s*<(?:\?xml|!doctype|html|svg)\b", re.IGNORECASE)
_TAG = re.compile(rb"<[^<>]*>")
_BREAK = re.compile(
    rb"</(?:[\w.-]+:)?(?:p|h|h[1-6]|si|c|v|row|tc|tr|td|th|li|div|table-cell|title)\s*>"
    rb"|<(?:[\w.-]+:)?(?:br|tab|cr|line-break|s)\b[^<>]*>",
    re.IGNORECASE,
)
"""Tags that end a paragraph, a cell or a line, and so a run of text."""
_ATTRIBUTE = re.compile(rb"""\s[\w:.-]+\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_UNREADABLE_MEMBER = (
    NotImplementedError,
    RuntimeError,
    EOFError,
    OSError,
    zipfile.BadZipFile,
    tarfile.TarError,
    zlib.error,
    lzma.LZMAError,
)
"""What reading a member raises when it is encrypted, corrupt or compressed in an unknown way."""
DEPTH = 3
"""How many archives deep the scan opens archives, counting the file itself."""
BUDGET = 16 * SCAN_LIMIT
"""The most bytes the scan unpacks from one file's archives."""


def _runs(data: bytes) -> Iterator[str]:
    for run in _ASCII.findall(data):
        yield run.decode("ascii")
    for run in _UTF16.findall(data):
        yield run.replace(b"\x00", b"").decode("ascii")


def _decoded(data: bytes) -> bytes:
    """Markup text with its entities decoded, as UTF-8."""
    return html.unescape(data.decode("utf-8", "replace")).encode()


def _markup(data: bytes) -> Iterator[str]:
    """The attribute values and the text of an XML or HTML document."""
    for tag in _TAG.findall(data):
        for double, single in _ATTRIBUTE.findall(tag):
            yield from _runs(_decoded(double or single))
    yield from _runs(_decoded(_TAG.sub(b"", _BREAK.sub(b"\n", data))))


class _Reader:
    """One file's text, and whether any of it was out of reach."""

    def __init__(self) -> None:
        self.budget = BUDGET
        self.unreadable = False

    def text(self, data: bytes, depth: int) -> Iterator[str]:
        if data.startswith(_UTF16_BOMS):
            data = data.decode("utf-16", "replace").encode()
        if data.startswith(_ZIP):
            yield from self.zip(data, depth)
        elif data[_TAR_MAGIC_AT : _TAR_MAGIC_AT + len(_TAR)] == _TAR:
            yield from self.tar(data, depth)
        elif _MARKUP.match(data.removeprefix(_BOM)):
            yield from _markup(data)
        else:
            if (
                _COMPRESSED.match(data)
                or (data.startswith(_PNG) and _PNG_COMPRESSED_TEXT.search(data))
                or (_PDF in data[:_PDF_START] and _FILTER.search(data))
            ):
                self.unreadable = True
            yield from _runs(data)
            if _EOCD in data[-_EOCD_SEARCH:] and not _COMPRESSED.match(data):
                yield from self.embedded(data, depth)

    def embedded(self, data: bytes, depth: int) -> Iterator[str]:
        """The members of a zip archive after other data, as in a self-extracting archive.

        Data that only happens to hold the archive's end marker is no archive,
        and is not reported.
        """
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError, EOFError):
            return
        with archive:
            if self.opens(depth):
                yield from self.zip(data, depth, archive)

    def opens(self, depth: int) -> bool:
        """Whether an archive at ``depth`` is opened; a deeper one is read as bytes."""
        if depth >= DEPTH:
            self.unreadable = True
            return False
        return True

    def fits(self, size: int) -> bool:
        """Whether a member of ``size`` bytes is unpacked; it is taken from the budget."""
        if size > min(SCAN_LIMIT, self.budget):
            self.unreadable = True
            return False
        self.budget -= size
        return True

    def zip(self, data: bytes, depth: int, archive: zipfile.ZipFile | None = None) -> Iterator[str]:
        try:
            if archive is None and self.opens(depth):
                archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError, EOFError):
            self.unreadable = True
        if archive is None:
            yield from _runs(data)
            return
        with archive:
            yield from _runs(archive.comment)
            for member in archive.infolist():
                yield from _runs(member.filename.encode())
                if member.flag_bits & 0x1:  # encrypted
                    self.unreadable = True
                elif self.fits(member.file_size):
                    try:
                        # read(n) unpacks at most n bytes, however much the data
                        # holds, and checks the CRC when it reaches the end.
                        with archive.open(member) as opened:
                            content = opened.read(member.file_size)
                    except _UNREADABLE_MEMBER:
                        self.unreadable = True
                    else:
                        yield from self.text(content, depth + 1)

    def tar(self, data: bytes, depth: int) -> Iterator[str]:
        if not self.opens(depth):
            yield from _runs(data)
            return
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
                for member in archive:
                    yield from _runs(member.name.encode())
                    if member.isfile() and self.fits(member.size):
                        opened = archive.extractfile(member)
                        content = opened.read(member.size) if opened is not None else b""
                        yield from self.text(content, depth + 1)
                # A tar ends in zero blocks. Data past the end means a member was cut
                # short, and anything but zeros after the last header is one that
                # could not be read.
                if archive.offset > len(data) or data[archive.offset :].strip(b"\x00"):
                    self.unreadable = True
        except _UNREADABLE_MEMBER:
            self.unreadable = True
            yield from _runs(data)


def text_runs(file: Path) -> Iterator[str | Unscanned]:
    """The text the scan reads in a file, then ``Unscanned`` if some was out of reach."""
    data = file.read_bytes()
    reader = _Reader()
    yield from reader.text(data, 0)
    if reader.unreadable:
        yield Unscanned(len(data), UnscannedReason.UNREADABLE)
