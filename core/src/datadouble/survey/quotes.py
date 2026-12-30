# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Telling when an agent's text quotes a real value the session sent it (decision 428).

The survey is committed and shared, so a value there leaves the boundary for
good. :class:`Quotes` works out what of some rows would give a value away, and
:class:`Sent` remembers it, so the session can refuse a text that repeats it.
It catches direct quotes only. These always count:

- an email address, a number of six or more digits, and a code such as ``INV-20391``;
- two to four capitalized words in a row, such as a person's full name;
- five words in a row, if at least two aren't common ones;
- the whole value of a column or JSON key named or judged to hold a person's
  name, a user name or an address.

The last three leave out common words, and values that repeat in a column
that holds few different ones, such as a status. Dates never count. A name on
its own, a short value, a value in other words and a paraphrase pass.

Everything is compared as words, in lower case and without punctuation, so a
name in a key such as ``policy/ada-quill`` is found too. A single name is
compared in its own case, since many names are also words.
"""

import json
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import pairwise
from typing import Final

from pydantic import JsonValue

from datadouble.names import ColumnName
from datadouble.pii import EMAIL
from datadouble.survey.keys import TableKey
from datadouble.survey.profiling import Hint, hints

_CJK = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_WORD = re.compile(rf"[{_CJK}]|[^\W_{_CJK}]+")
"""A word, or one character of a script that writes words without spaces."""
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NAMED = re.compile(r"[^\W\d_]+(?:['\u2019][^\W\d_]+)*")
_BETWEEN = re.compile(r"[ .,\-]{1,3}")
_DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?"
    r"|\b\d{1,2}[/.-]\d{1,2}[/.-](?:19|20)\d{2}\b"
    r"|\b(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\b"
)
_NUMBER = re.compile(r"\d(?:[ ().-]{0,3}\d){5,}")
_CODE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_CODE_DIGITS = 5
_LITERAL = re.compile(r""""((?:[^"\\]|\\.)*)(?:"\s*(:|=>)?|$)""", re.DOTALL)
"""A string in a JSON document or a hash written as text, even one cut short, and whether it is
a key."""
_RUN = 5
_CJK_RUN = 8
_NAME_WORDS = 4
_TELLING = 2
"""Words that aren't common, which a run needs to count."""
_FOLDED = 4
"""The shortest single word in lower case, such as a user name, that counts."""
_US_NUMBER = 11

PERSONAL_HINTS: Final = frozenset({Hint.FIRST_NAME, Hint.LAST_NAME, Hint.USER_NAME, Hint.ADDRESS})
"""What a name suggests when a whole value under it tells of a person."""

_COMMON: Final = frozenset(
    re.findall(
        r"[a-z]+",
        """
    a about above access account active activity add added address admin after again agreement all
    also always an and annual any app application apply approved archived are area article as ask
    at available back base based be because been before being below best between billing blog body
    book both business but by call can care case category center centre change check choose city
    class click close closed code com comment common company complete completed condition
    conditions confirm confirmed contact content continue copy country county create created
    customer daily data date day days default delete deleted delivery department description
    detail details did disabled div do document documents does done download draft each east edit
    email empty enabled end enter error event every example failed fax field file find first five
    for form four free friday from full general get give go good group guide guides had has have
    he health help her here high him his home hours how href html http https id if image in
    inactive info information internal invalid invoice is issue it item its job json kind kingdom
    know label language last learn less level like link list login long low made main make manager
    many medical meeting member message method mobile monday month more most mr mrs ms must my
    name need net new news next no none normal north not note notes notice now null number of off
    office old on once one online only open option or order org other our out over own page paid
    part party password payment pending people per person phone place plan please policy portal
    post price primary privacy private process product products profile program progress project
    public published purchase question questions quick read ready reason record records refund
    register reject rejected report request required resource response results return review right
    role row rows sale sales saturday save scheduled search second section see select send sent
    service services set settings she shipping should show sign site size some south staff standard
    start state states status step stop store street subject submit such sunday support system
    table tag team terms test text than that the their them then there these they third this
    those three thursday time title to today total true tuesday two type under united unknown
    up update updated url us use used user users value version very view was way we web website
    wednesday week welcome well were west what when where which who why will with within without
    word words work world would www year yes you your zip
    january february march april may june july august september october november december
    """,
    )
)
"""Words that say nothing of which row they came from."""
_ALSO_WORDS: Final = frozenset(
    re.findall(
        r"[a-z]+",
        "art bill chance chase dawn drew faith grace grant hope hunter joy mark pat rich rose sue"
        " summer",
    )
)
"""Names that are words too, which count only beside another name."""
_PARTICLES = frozenset({"al", "bin", "da", "de", "del", "der", "di", "du", "la", "van", "von"})


def words(text: str) -> list[str]:
    """The words of ``text``, as two texts are compared."""
    return _WORD.findall(text)


def key_words(name: str) -> str:
    """A name in code, such as ``billingZip``, as the words a text might spell it with."""
    return " ".join(words(_CAMEL.sub(" ", name))).casefold()


def _numbers(text: str) -> Iterator[str]:
    """The digits of each long number, however it is grouped, dates left out."""
    for found in _NUMBER.findall(_DATE.sub("|", text)):
        digits = re.sub(r"\D", "", found)
        yield digits
        if len(digits) == _US_NUMBER and digits.startswith("1"):
            yield digits[1:]


def _folded(text: str) -> str:
    return " ".join(words(text)).casefold()


def _exact(word: str) -> str:
    return f"={word}"


def _digits(number: str) -> str:
    return f"#{number}"


def _always(text: str) -> Iterator[str]:
    """What gives a value away however often it repeats: emails, long numbers and codes."""
    for found in EMAIL.finditer(text):
        yield _folded(found[0])
    undated = _DATE.sub("|", text)
    for number in _numbers(text):
        yield _digits(number)
    for found in _NUMBER.finditer(undated):
        yield _folded(found[0])
    for found in _CODE.finditer(undated):
        digits = sum(c.isdigit() for c in found[0])
        if digits >= _CODE_DIGITS and not found[0].replace("-", "").isdigit():
            yield _folded(found[0])


def _capital(word: str) -> bool:
    return word[0].isupper()


def _name_runs(text: str) -> Iterator[list[str]]:
    """The capitalized words that stand in a row in ``text``, such as a person's names."""
    run: list[str] = []
    held: list[str] = []
    end = 0
    for found in _NAMED.finditer(text):
        joined = _BETWEEN.fullmatch(text, end, found.start()) is not None
        end = found.end()
        if _capital(found[0]):
            if not joined:
                yield run
                run = []
            else:
                run += held
            run.append(found[0])
            held = []
        elif joined and run and found[0] in _PARTICLES:
            held.append(found[0])
        else:
            yield run
            run, held = [], []
    yield run


def _names(text: str) -> Iterator[str]:
    """What gives a person's name away: all of it, two of its words, or its first and last."""
    for run in _name_runs(text):
        kept = list(run)
        while kept and kept[0].casefold() in _COMMON:
            kept.pop(0)
        while kept and kept[-1].casefold() in _COMMON:
            kept.pop()
        if not _TELLING <= len(kept) <= _NAME_WORDS:
            continue
        yield _folded(" ".join(kept))
        full = [word for word in kept if len(word) > 1 and word.casefold() not in _COMMON]
        pairs = [*pairwise(full), (full[0], full[-1])] if full else []
        yield from (_folded(f"{one} {two}") for one, two in pairs if one != two)


def _long_runs(text: str) -> Iterator[str]:
    """Each few words in a row of a longer text, unless nearly all of them are common."""
    found = _folded(text).split()
    cjk = sum(1 for word in found if re.match(f"[{_CJK}]", word))
    size = _CJK_RUN if cjk * 2 > len(found) else _RUN
    telling = [len(w) > _TELLING and not w.isdigit() and w not in _COMMON for w in found]
    if size == _CJK_RUN:
        telling = [True] * len(found)
    for start in range(len(found) - size + 1):
        if sum(telling[start : start + size]) >= _TELLING:
            yield " ".join(found[start : start + size])


def _whole(text: str) -> Iterator[str]:
    """A personal column's whole value, such as a surname."""
    found = words(text)
    folded = " ".join(found).casefold()
    if folded in _COMMON or folded in _ALSO_WORDS:
        return
    if len(found) > 1:
        yield folded
    elif found and found[0] != found[0].lower() and len(found[0]) > 1:
        yield _exact(found[0])
    elif len(folded) >= _FOLDED:
        yield folded


def _leaves(text: str, key: str = "") -> Iterator[tuple[str, str]]:
    """Each string in ``text``, with the key it is under: ``text`` itself unless a document."""
    if not text.lstrip().startswith(("{", "[")):
        yield key, text
        return
    under = key
    for found in _LITERAL.finditer(text):
        try:
            leaf = str(json.loads(f'"{found[1]}"', strict=False))
        except ValueError:
            leaf = found[1]
        if found[2] is not None:
            under = leaf
            yield "", leaf
        else:
            yield from _leaves(leaf, under)


class Quotes:
    """What of some rows would give a value away, and what of them turned out to be a category."""

    def __init__(
        self,
        table: TableKey,
        columns: Sequence[ColumnName],
        sent: int,
        sampled: Sequence[Sequence[str | None]],
        personal: frozenset[ColumnName] = frozenset(),
    ) -> None:
        """Read the first ``sent`` of the ``sampled`` rows, as sent; the rest show what repeats."""
        self.known: dict[str, str] = {}
        self.cleared: dict[str, str] = {}
        for index, column in enumerate(columns):
            source = f"{table}.{column}"
            told = column in personal or bool(PERSONAL_HINTS & set(hints(column)))
            leaves = [
                [] if (value := row[index]) is None else list(_leaves(value)) for row in sampled
            ]
            groups: dict[str, Counter[str]] = {}
            for key, leaf in (each for row in leaves for each in set(row)):
                groups.setdefault(key, Counter())[leaf] += 1
            repeated = {
                (key, leaf)
                for key, seen in groups.items()
                if len(seen) * 2 <= seen.total()
                for leaf, times in seen.items()
                if times > 1
            }
            for row in sampled[:sent]:
                self._add(_always(row[index] or ""), source)
            for key, leaf in {each for row in leaves[:sent] for each in row}:
                if told or PERSONAL_HINTS & set(hints(key)):
                    self._add(_whole(leaf), source)
                if (key, leaf) not in repeated:
                    self._add(_names(leaf), source)
                    self._add(_long_runs(leaf), source)
            for _, leaf in repeated:
                self.cleared.update(
                    dict.fromkeys((*_names(leaf), *_long_runs(leaf)), source),
                )
        for phrase in self.known.keys() & self.cleared.keys():
            del self.cleared[phrase]

    def _add(self, phrases: Iterable[str], source: str) -> None:
        for phrase in phrases:
            self.known.setdefault(phrase, source)


class Sent:
    """What a session has sent to agents, to tell a text that quotes it. Safe from any thread."""

    def __init__(self) -> None:
        """Nothing sent yet."""
        self._lock = threading.Lock()
        self._from: dict[str, tuple[str, ...]] = {}
        self._lengths: set[int] = {1}

    def add(self, quotes: Quotes) -> None:
        """Remember what some rows would give away, and let what proved a category be named."""
        with self._lock:
            for phrase, source in quotes.cleared.items():
                kept = tuple(each for each in self._from.get(phrase, ()) if each != source)
                if kept:
                    self._from[phrase] = kept
                else:
                    self._from.pop(phrase, None)
            for phrase, source in quotes.known.items():
                have = self._from.get(phrase, ())
                if source not in have:
                    self._from[phrase] = (*have, source)
                    self._lengths.add(phrase.count(" ") + 1)

    def quoted(
        self, document: JsonValue, named: Callable[[], frozenset[str]] = frozenset
    ) -> str | None:
        """The column a value in ``document``'s texts was read from, or None.

        ``named`` gives the names the survey holds already, as
        :func:`key_words` spells them. A phrase that is one of them may be written.
        """
        with self._lock:
            if not self._from:
                return None
            names: frozenset[str] | None = None
            for text in _texts(document):
                for phrase in self._phrases(text):
                    found = self._from.get(phrase)
                    if found is None:
                        continue
                    names = named() if names is None else names
                    if phrase.removeprefix("=").casefold() not in names:
                        return found[0]
        return None

    def _phrases(self, text: str) -> Iterator[str]:
        exact = words(text)
        folded = [word.casefold() for word in exact]
        for start in range(len(folded)):
            yield _exact(exact[start])
            for length in self._lengths:
                if start + length <= len(folded):
                    yield " ".join(folded[start : start + length])
        yield from (_digits(number) for number in _numbers(text))


_NAMING = frozenset({"type", "actor", "at", "seq", "subject", "channel", "method", "prev"})
"""Fields that hold names and fixed words. The session checks a subject by itself."""
_NUMERIC = "fixed"
"""The one field where an agent gives a value as a number."""
_KEYED = "seeds"
"""The one field whose keys an agent writes."""


def _texts(document: JsonValue, field: str = "") -> Iterator[str]:
    if isinstance(document, str):
        yield document
    elif isinstance(document, Mapping):
        for key, value in document.items():
            if field == _KEYED:
                yield key
            if field == _KEYED or key not in _NAMING:
                yield from _texts(value, key)
    elif isinstance(document, list):
        for value in document:
            yield from _texts(value, field)
    elif field == _NUMERIC and document is not None:
        yield str(document)
