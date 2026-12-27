"""Lazy candidate lists for the conversion window."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from itertools import chain, islice
from typing import Iterator

from yuragi.lattice.mozc_dict import MozcLex
from yuragi.text import katakana

from .bunsetsu import Candidate, dictionary_candidates, kana_readings
from .dates import date_spellings

PAGE_SIZE = 9
# Symbols from the reading (Mozc's symbol rewriter simplified):
# at most SYMBOL_HEAD symbols after SYMBOL_OFFSET ordinary rows; the rest
# last. The learned symbol comes right after the first row, which is what the
# conversion shows: the next candidate is then the symbol.
SYMBOL_OFFSET = 3
SYMBOL_HEAD = 6


@dataclass(frozen=True)
class CandidateOrder:
    context: tuple
    original: tuple[Candidate, ...]
    permutation: tuple[int, ...]


def candidate_note(candidate: Candidate) -> str:
    """A spelling hint for generated rows in the candidate window."""
    if candidate.kind == "kana":
        return "ひらがな" if candidate.surface == candidate.reading else "カタカナ"
    if candidate.kind == "symbol":
        return "記号"
    if candidate.kind == "kanji":
        return "単漢字"
    if candidate.kind in ("number", "literal", "alnum") and candidate.surface.isascii():
        return "半角"
    return ""


def _base_candidates(tokens: list[dict], lex: MozcLex, left: int, right: int,
                     *, learning=None, now: datetime | None = None) -> Iterator[Candidate]:
    """Dictionary paths, kana, dates and finally missing single kanji."""
    dictionary = []
    for c in dictionary_candidates(tokens, lex, left, right, learning=learning):
        dictionary.append(c)
        yield c
    # Even a reading absent from every dictionary prefix remains reachable.
    readings = []
    for c in kana_readings(tokens, lex, left, right, learning=learning):
        readings.append(c)
        yield c
        yield c.spelling(katakana(c.reading), "kana")
    if now is not None:
        yield from _date_rows(dictionary, now)
    yield from _kanji_rows(readings, lex.single_kanji)


def _kanji_rows(readings: list[Candidate], table: dict[str, str]) -> Iterator[Candidate]:
    """Reuse the kana readings in cost order, including alternate thumbs."""
    for c in readings:
        for char in table.get(c.reading, ""):
            # Some entries include hiragana (e.g. 姉さん).
            if not "ぁ" <= char <= "ゖ":
                yield c.spelling(char, "kanji")


def without_head(rows: Iterator[Candidate], head: Candidate | None) -> Iterator[Candidate]:
    for c in rows:
        if head is None or c.surface != head.surface:
            yield c


def candidates(tokens: list[dict], lex: MozcLex, left: int, right: int, *,
               learning=None, now: datetime | None = None, head: Candidate | None = None,
               order: CandidateOrder | None = None) -> Iterator[Candidate]:
    """The visible rows of a clause. Keep symbol lookup independent of LM ranking."""
    rows = _base_candidates(tokens, lex, left, right, learning=learning, now=now)
    if head is None:
        anchor = next(rows, None)
        if anchor is None:
            return
        rows = chain((anchor,), rows)
    else:
        anchor = head
        rows = without_head(rows, head)
    if order is not None:
        prefix = tuple(islice(rows, len(order.original)))
        if prefix == order.original:
            prefix = tuple(prefix[i] for i in order.permutation)
        rows = chain(prefix, rows)
    if head is not None:
        rows = chain((head,), rows)

    symbols = lex.symbols.get(anchor.reading, ())
    chosen = learning.symbol(anchor.reading) if symbols and learning is not None else None
    seen: set[str] = set()

    def unique(source: Iterator[Candidate]) -> Iterator[Candidate]:
        for c in source:
            if c.surface not in seen:
                seen.add(c.surface)
                yield c

    ordinary = unique(rows)
    if chosen in symbols:
        yield from islice(ordinary, 1)
        yield from unique((anchor.spelling(chosen, "symbol"),))
    if not symbols:
        yield from ordinary
        return
    extra = (anchor.spelling(text, "symbol") for text in symbols)
    yield from islice(ordinary, SYMBOL_OFFSET)
    yield from unique(islice(extra, SYMBOL_HEAD))
    yield from ordinary
    yield from unique(extra)


def _date_rows(dictionary: list[Candidate], now: datetime) -> Iterator[Candidate]:
    """きょう → 2026/11/12 …; a kana tail (きょうは → 今日は) is kept as typed."""
    for c in dictionary:
        for cut in range(len(c.reading), 0, -1):
            tail = c.reading[cut:]
            spellings = date_spellings(c.reading[:cut], now)
            if spellings and c.surface.endswith(tail):
                for text in spellings:
                    yield c.spelling(text + tail, "date")
                break


@dataclass
class CandidateStream:
    source: Iterator[Candidate]
    cache: list[Candidate] = field(default_factory=list)
    exhausted: bool = False

    def ensure(self, index: int) -> bool:
        while len(self.cache) <= index and not self.exhausted:
            c = next(self.source, None)
            if c is None:
                self.exhausted = True
            else:
                self.cache.append(c)
        return index < len(self.cache)

    def last(self) -> int:
        while not self.exhausted:
            self.ensure(len(self.cache) + PAGE_SIZE)
        return len(self.cache) - 1

    def find(self, selected: Candidate) -> int:
        i = 0
        while self.ensure(i):
            if self.cache[i].surface == selected.surface:
                return i
            i += 1
        # A fixed spelling can fall outside the band after a neighbor changes.
        # Keep its display, with no highlighted row, until explicitly selected.
        return -1
