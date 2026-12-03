# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Build the fictional vocabulary that fake names and street addresses come from.

Fake names and street addresses need a range of their own, as fake emails
have ``example.com``: then the PII scan can tell a name the anonymizer wrote
from one it missed. This script makes that range. It generates
pronounceable words from syllables, drawn from a fixed seed, and keeps only
words that are on none of the lists below, so that no fake first name,
surname or street name is a real name, or a common English word, on those
lists:

- the 2000 US Census surnames: every surname held by 100 or more people;
- the 1990 US Census surnames, and its female and male first names;
- the first names and surnames of every locale Faker ships, which cover
  many countries;
- Faker's list of common English words.

The Census lists are downloaded when the script runs and are not kept. The
Faker lists come from the version ``uv.lock`` pins. The Social Security
Administration's baby name lists refuse automated downloads, so they are
not used.

Run ``uv run python scripts/vocabulary.py write`` when the generator or the
counts change. The same lists give the same words, so the committed files
are reproducible. The words go to ``core/src/datadouble/locales/data``, one
file per list, sorted, one word per line. ``sources.txt`` beside them
records the SHA-256 digest of each download and Faker's version, so a
rebuild can show it used the same lists.
"""

import csv
import hashlib
import importlib
import io
import sys
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path

import faker
from faker.config import AVAILABLE_LOCALES
from faker.providers.lorem.en_US import Provider as EnglishWords

DATA = Path(__file__).parent.parent / "core/src/datadouble/locales/data"
CENSUS = "https://www2.census.gov/topics/genealogy"
SURNAMES_2000 = f"{CENSUS}/2000surnames/names.zip"
TABLES_1990 = tuple(
    f"{CENSUS}/1990surnames/{name}"
    for name in ("dist.all.last", "dist.female.first", "dist.male.first")
)
SEED = 186
COUNTS = {"first_names": 4000, "surnames": 6000, "streets": 2000}
"""How many words each list holds; together about 100 KB."""

_ONSETS = (
    *("b", "br", "bl", "c", "cr", "d", "dr", "f", "fl", "fr", "g", "gl", "gr", "h", "j"),
    *("k", "l", "m", "n", "p", "pl", "pr", "r", "s", "sh", "sk", "st", "t", "th", "tr"),
    *("v", "w", "z"),
)
_VOWELS = ("a", "a", "e", "e", "i", "o", "o", "u", "ai", "ea", "ia", "ou")
_CODAS = ("", "", "", "", "n", "r", "l", "s", "m", "nd", "rn", "lt", "st")
_VOWEL_LETTERS = frozenset("aeiouy")
_ENDINGS = {
    "first_names": ("", "", "a", "en", "ia", "on", "y", "el", "an", "ie", "is", "ette"),
    "surnames": ("", "ton", "ley", "by", "ford", "wick", "more", "dale", "well", "er", "ham"),
    "streets": ("wood", "field", "brook", "ridge", "view", "crest", "mont", "vale", "gate"),
}
_SYLLABLES = {"first_names": (1, 2), "surnames": (1, 2), "streets": (1, 2)}
_SHORTEST = 4
_LONGEST = 11
_BLOCKED = (
    *("ass", "anal", "anus", "bitch", "butt", "cock", "coon", "crap", "cum", "cunt"),
    *("damn", "dick", "dyke", "fag", "fuc", "fuk", "gay", "hell", "homo", "jew"),
    *("kike", "kkk", "nazi", "neg", "nig", "piss", "porn", "pube", "rape", "sex"),
    *("shit", "slut", "spic", "tit", "twat", "whor", "wank"),
)
"""Letters no word may contain, so that no fake reads as a slur or obscenity."""


def fetch(url: str) -> bytes:
    """Download ``url``."""
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URLs
        data: bytes = response.read()
    return data


def surnames_2000(archive: bytes) -> set[str]:
    """The names in the 2000 Census surname archive's CSV file."""
    with zipfile.ZipFile(io.BytesIO(archive)) as opened:
        name = next(n for n in opened.namelist() if n.endswith(".csv"))
        rows = csv.reader(io.TextIOWrapper(opened.open(name), encoding="latin-1"))
        next(rows)
        return {row[0] for row in rows if row}


def table_names(table: bytes) -> set[str]:
    """The names in a 1990 Census table: the first column of each line."""
    return {line.split()[0] for line in table.decode("latin-1").splitlines() if line.strip()}


_FAKER_NAMES = (
    "first_names",
    "first_names_male",
    "first_names_female",
    "first_names_nonbinary",
    "last_names",
    "last_names_male",
    "last_names_female",
)


def faker_words() -> set[str]:
    """Every first name and surname of Faker's locales, and its common English words."""
    found = {str(word) for word in vars(EnglishWords)["word_list"]}
    for locale in AVAILABLE_LOCALES:
        try:
            module = importlib.import_module(f"faker.providers.person.{locale}")
        except ImportError:
            continue
        provider: type = vars(module)["Provider"]
        for attribute in _FAKER_NAMES:
            # A tuple, or a dict of names and their weights; some locales
            # compute a list in a property instead, which has no names to read.
            names = getattr(provider, attribute, None)
            if names is not None and not isinstance(names, property):
                found.update(str(name) for name in names)
    return found


def real_names(get: Callable[[str], bytes] = fetch) -> frozenset[str]:
    """Every name and word on the lists, lower case."""
    names = surnames_2000(get(SURNAMES_2000)) | faker_words()
    for url in TABLES_1990:
        names |= table_names(get(url))
    return frozenset(name.lower() for name in names)


class Draws:
    """A reproducible stream of choices: SHA-256 of the seed and a counter.

    Python's ``random`` would do, but its output is not promised to stay the
    same across versions, and the committed files must be reproducible.
    """

    def __init__(self, seed: int) -> None:
        """Start the stream for ``seed``."""
        self.seed = seed
        self.count = 0

    def below(self, limit: int) -> int:
        """A number from 0 to ``limit - 1``."""
        self.count += 1
        digest = hashlib.sha256(f"{self.seed}:{self.count}".encode()).digest()
        return int.from_bytes(digest[:8], "big") % limit

    def choice[T](self, items: Sequence[T]) -> T:
        """One of ``items``."""
        return items[self.below(len(items))]


def word(rng: Draws, kind: str) -> str:
    """A pronounceable word for one list: syllables, then an ending."""
    low, high = _SYLLABLES[kind]
    syllables = [
        rng.choice(_ONSETS) + rng.choice(_VOWELS) + rng.choice(_CODAS)
        for _ in range(low + rng.below(high - low + 1))
    ]
    stem = "".join(syllables)
    ending = rng.choice(_ENDINGS[kind])
    if stem[-1] in _VOWEL_LETTERS and ending[:1] in _VOWEL_LETTERS:
        ending = ending[1:]  # Two vowels meeting read badly: Thiis, Bluldreaen.
    return (stem + ending).capitalize()


def acceptable(candidate: str, real: frozenset[str]) -> bool:
    """Whether a word may join a list: its length, no real name, nothing blocked."""
    lower = candidate.lower()
    return (
        _SHORTEST <= len(lower) <= _LONGEST
        and lower not in real
        and not any(blocked in lower for blocked in _BLOCKED)
    )


def vocabulary(real: frozenset[str], counts: dict[str, int] | None = None) -> dict[str, list[str]]:
    """Each list's words, sorted. No word is in two lists."""
    rng = Draws(SEED)
    taken: set[str] = set()
    lists: dict[str, list[str]] = {}
    for kind, count in (counts or COUNTS).items():
        chosen: list[str] = []
        while len(chosen) < count:
            candidate = word(rng, kind)
            if candidate.lower() not in taken and acceptable(candidate, real):
                taken.add(candidate.lower())
                chosen.append(candidate)
        lists[kind] = sorted(chosen)
    return lists


def write(lists: dict[str, list[str]], directory: Path) -> None:
    """Write each list to its file."""
    directory.mkdir(parents=True, exist_ok=True)
    for kind, words in lists.items():
        (directory / f"{kind}.txt").write_text("\n".join(words) + "\n", encoding="utf-8")


def main(argv: Sequence[str], get: Callable[[str], bytes] = fetch, out: Path = DATA) -> int:
    """``write``: download the lists, build the vocabulary and write it."""
    if list(argv) != ["write"]:
        sys.stderr.write("usage: uv run python scripts/vocabulary.py write\n")
        return 2
    digests: list[str] = []

    def recorded(url: str) -> bytes:
        data = get(url)
        digests.append(f"{hashlib.sha256(data).hexdigest()}  {url}")
        return data

    lists = vocabulary(real_names(recorded))
    write(lists, out)
    sources = [*digests, f"faker {faker.VERSION}"]
    (out / "sources.txt").write_text("\n".join(sources) + "\n", encoding="utf-8")
    for kind, words in lists.items():
        sys.stdout.write(f"{kind}: {len(words)} words\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
