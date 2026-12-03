# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The vocabulary build: sources parsed, real names filtered out, output reproducible."""

import io
import urllib.request
import zipfile
from pathlib import Path

import pytest
from faker.config import AVAILABLE_LOCALES

import vocabulary

SURNAMES_CSV = "name,rank,count\nSMITH,1,2376206\nBELORA,2,10\n\n"
FIRST_TABLE = b"MARY           2.629  2.629      1\n\nJOHN           3.271  3.271      1\n"


def archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as written:
        written.writestr("app_c.xlsx", b"not read")
        written.writestr("app_c.csv", SURNAMES_CSV)
    return buffer.getvalue()


def fake_fetch(url: str) -> bytes:
    return archive() if url == vocabulary.SURNAMES_2000 else FIRST_TABLE


def test_real_names_come_from_every_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vocabulary, "AVAILABLE_LOCALES", [*AVAILABLE_LOCALES, "xx_XX"])
    names = vocabulary.real_names(fake_fetch)
    assert {"smith", "belora", "mary", "john"} <= names
    # Faker's names and common English words.
    assert {"kaia", "this"} <= names


def test_words_are_pronounceable_and_filtered() -> None:
    counts = {"first_names": 300, "surnames": 300, "streets": 300}
    first = vocabulary.vocabulary(frozenset(), counts)
    assert first == vocabulary.vocabulary(frozenset(), counts)
    every = [word.lower() for words in first.values() for word in words]
    assert len(every) == len(set(every)) == 900
    taken = frozenset(every[:100])
    again = vocabulary.vocabulary(taken, counts)
    assert not taken & {word.lower() for words in again.values() for word in words}
    assert vocabulary.acceptable("Belora", frozenset())
    assert not vocabulary.acceptable("Belora", frozenset({"belora"}))
    assert not vocabulary.acceptable("Bassel", frozenset())
    assert not vocabulary.acceptable("Abe", frozenset())


def test_write(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert vocabulary.main(["write"], fake_fetch, tmp_path) == 0
    assert set(capsys.readouterr().out.splitlines()) == {
        f"{kind}: {count} words" for kind, count in vocabulary.COUNTS.items()
    }
    surnames = (tmp_path / "surnames.txt").read_text(encoding="utf-8").split()
    assert len(surnames) == vocabulary.COUNTS["surnames"]
    assert "Smith" not in surnames
    sources = (tmp_path / "sources.txt").read_text(encoding="utf-8").splitlines()
    assert sources[0].endswith(f"  {vocabulary.SURNAMES_2000}")
    assert sources[-1].startswith("faker ")


def test_usage() -> None:
    assert vocabulary.main([]) == 2


def test_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[str, float]] = []

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        opened.append((url, timeout))
        return io.BytesIO(b"list")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert vocabulary.fetch(vocabulary.SURNAMES_2000) == b"list"
    assert opened == [(vocabulary.SURNAMES_2000, 120)]
