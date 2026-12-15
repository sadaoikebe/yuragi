"""Segment boundaries and exact, lazy candidate search, independent of 1-best pruning."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from heapq import heappop, heappush
from itertools import chain, count, islice
from typing import Iterator

from yuragi.lattice.alternation import Plan, admits, after
from yuragi.lattice.decode import Piece
from yuragi.lattice import mozc_dict
from yuragi.lattice.mozc_dict import BOS_ID, UNK_COST, MozcLex
from yuragi.lattice.token_viterbi import BOUNDARY_RID, end_cost, spans_from, word_cost
from yuragi.text import katakana

from .dates import date_spellings

# Half a single unknown-character penalty. This bounds implausible dictionary
# analyses, not the number of homonyms, and never limits the kana escape route.
COST_WINDOW = UNK_COST // 2
PAGE_SIZE = 9
# Symbols from the reading (Mozc's symbol rewriter simplified):
# at most SYMBOL_HEAD symbols after SYMBOL_OFFSET ordinary rows; the rest
# last. The learned symbol comes first overall.
SYMBOL_OFFSET = 3
SYMBOL_HEAD = 6
# The kana rows of a clause: its cheapest readings. Each thumb press that leaves the
# face open doubles the readings the keys allow.
KANA_READINGS = 64


def content(lid: int) -> bool:
    p = mozc_dict.pos_names().get(lid, ("",))
    if p[0] in ("名詞", "動詞", "形容詞"):
        return p[1] not in ("接尾", "非自立")
    return p[0] in ("副詞", "連体詞", "接続詞", "感動詞", "接頭詞")


@dataclass(frozen=True)
class Candidate:
    surface: str
    reading: str
    score: int
    lid: int
    rid: int
    kind: str = "dictionary"
    word_cost: int | None = None  # raw internal cost, without neighbor transitions/learning
    words: tuple[Piece, ...] = ()  # the dictionary path, in reading order
    number_style: str | None = None  # the format of a number candidate


def candidate_note(candidate: Candidate) -> str:
    """A spelling hint for generated rows in the candidate window."""
    if candidate.kind == "kana":
        return "ひらがな" if candidate.surface == candidate.reading else "カタカナ"
    if candidate.kind == "symbol":
        return "記号"
    if candidate.kind in ("number", "literal", "alnum") and candidate.surface.isascii():
        return "半角"
    return ""


def word_piece(piece: Piece, lex: MozcLex) -> bool:
    """A content word on its own (not inside a learned span or pair)."""
    return not piece.learned and not piece.literal and content(lex.base_pos(piece.lid))


def learnable(c: Candidate) -> bool:
    """A clause a commit can learn: not a literal, a generated spelling or F8's half width."""
    return bool(c.reading and c.kind not in ("literal", "number", "date", "alnum", "symbol",
                                             "half", "raw")
                and (c.word_cost is not None or c.kind == "kana"))


def open_pieces(pieces) -> list[Piece]:
    """A path with its learned arcs opened into their words (CONVERSION「効き方」).

    A word row's word is a dictionary word; the words of a span row stay one
    clause, those of a pair row two clauses (split at its head). Each keeps
    its row; the words carry their dictionary costs."""
    out: list[Piece] = []
    for p in pieces:
        row = p.row
        if row is None:
            out.append(p)
            continue
        at = p.start
        clause = row.kind != "word"
        for k, (reading, surface, lid, rid, cost) in enumerate(row.words()):
            out.append(Piece(surface, reading, lid, cost, at, at + len(reading), rid,
                             learned=clause, row=row,
                             lead=clause and (k == 0 or k == row.head)))
            at += len(reading)
    return out


@dataclass(frozen=True)
class CandidateOrder:
    context: tuple
    original: tuple[Candidate, ...]
    permutation: tuple[int, ...]


@dataclass
class Segment:
    start: int
    end: int
    selected: Candidate
    literal: bool = False
    fixed: bool = False
    choices: CandidateStream | None = None
    context: tuple | None = None
    index: int = 0
    order: CandidateOrder | None = None
    # What the conversion gave (the candidates' head) and what was displayed first.
    source: Candidate | None = None
    shown: Candidate | None = None  # None for explicitly resized intervals
    raw: bool = False  # a resized interval still showing its reading

    @classmethod
    def from_reading(cls, start: int, end: int, reading: str, *, literal: bool = False) -> Segment:
        candidate = Candidate(reading, reading, 0, BOS_ID, BOS_ID, "raw")
        return cls(start, end, candidate, literal=literal, raw=True)

    def chosen(self) -> bool:
        """The user's own choice: a resized interval or a changed selection."""
        return self.shown is None or (self.shown.reading, self.shown.surface) != (
            self.selected.reading, self.selected.surface)

    def mark_shown(self) -> None:
        self.shown = self.selected


def resize_segments(original: list[Segment], focus: int, end: int) -> list[Segment] | None:
    """Move one cut in the original intervals. Intermediate cuts do not persist."""
    start = original[focus].start
    if end <= start:
        return None
    reading = []
    for i in range(focus, len(original)):
        part = original[i]
        if part.literal:
            return None
        if part.end < end:
            reading.append(part.selected.reading)
            continue
        cut = end - part.start
        reading.append(part.selected.reading[:cut])
        changed = [Segment.from_reading(start, end, "".join(reading))]
        if end < part.end:
            changed.append(Segment.from_reading(end, part.end, part.selected.reading[cut:]))
        return original[:focus] + changed + original[i + 1:]
    return None


def _joins(previous: Piece, current: Piece, lex: MozcLex | None) -> bool:
    if previous.learned or current.learned:
        return False
    base = lex.base_pos if lex is not None else int
    names = mozc_dict.pos_names()
    left = names.get(base(previous.rid), ("",))
    right = names.get(base(current.lid), ("",))
    if left[0] == "接頭詞":
        return True
    if left[:2] == ("名詞", "サ変接続") and right[0] == "動詞":
        return right[4] == "サ変・スル"
    if left[0] == right[0] == "名詞":
        if left[1] == "数" or right[1] == "数":
            return left[1] == right[1] == "数"
        if left[1] == right[1] == "固有名詞":
            return left[2] == "地域"
        return left[1] in ("一般", "固有名詞", "サ変接続", "接尾") and right[1] in (
            "一般", "固有名詞", "サ変接続")
    return False


def from_words(words: tuple[Piece, ...], lex: MozcLex | None, score: int = 0) -> Candidate:
    cost = sum(p.cost for p in words)
    if lex is not None:
        cost += sum(lex.transition(a.rid, b.lid) for a, b in zip(words, words[1:]))
    return Candidate("".join(p.surface for p in words), "".join(p.reading for p in words),
                     score, words[0].lid, words[-1].rid, word_cost=cost, words=words)


def segments_from(pieces: list[Piece], offset: int, lex: MozcLex | None = None) -> list[Segment]:
    """Clauses of an opened path (open_pieces): a learned clause starts at its
    lead and keeps its words; function words after it join it."""
    # A kana run has no literals: ImeSession._refresh() makes their segments.
    groups: list[list[Piece]] = []
    for piece in pieces:
        lid = piece.lid if lex is None else lex.base_pos(piece.lid)
        if (not groups or piece.lead
                or (not piece.learned and content(lid) and not _joins(groups[-1][-1], piece, lex))):
            groups.append([])
        groups[-1].append(piece)
    return [Segment(offset + g[0].start, offset + g[-1].end, from_words(tuple(g), lex))
            for g in groups]


def _paths(tokens: list[dict], lex: MozcLex, left: int, right: int,
           *, kana: bool, learning=None) -> Iterator[Candidate]:
    """A* on the full word DAG with an exact reverse-DP potential.

    Dictionary mode keeps all paths within the score band, then deduplicates
    surfaces. Kana mode includes unknown arcs and keeps the cheapest prefix for
    each (position, RID, reading): spelling/POS variants cannot multiply work for
    the same reading. Both permit negative word/connection costs.
    The chords of one press alternate: a state is (RID, direction of the press
    open at that position), as in token_viterbi.
    """
    n = len(tokens)
    plan = Plan(tokens)
    arcs = [[w for w in spans_from(tokens, i, lex, learning, plan) if kana or not w.unknown]
            for i in range(n)]
    # Suffix costs for every reachable previous (RID, side); compute iteratively
    # so a long unknown segment cannot exceed Python's recursion limit.
    states: list[set[tuple[int, str | None]]] = [set() for _ in range(n + 1)]
    initial = (BOUNDARY_RID if left == BOS_ID else left, None)
    states[0].add(initial)
    for i in range(n):
        for side in {side for _, side in states[i]}:
            for w in arcs[i]:
                if admits(w.sides, side):
                    states[w.end].add((w.rid, after(w.sides, side)))
    suffix = [{} for _ in range(n + 1)]
    suffix[n] = {state: end_cost(lex, state[0], right) for state in states[n]}
    inf = float("inf")
    for i in range(n - 1, -1, -1):
        for rid, side in states[i]:
            suffix[i][(rid, side)] = min((
                word_cost(lex, rid, w) + suffix[w.end][(w.rid, after(w.sides, side))]
                for w in arcs[i] if admits(w.sides, side)), default=inf)
    best = suffix[0].get(initial, inf)
    if best == inf:
        return
    limit = inf if kana else best + COST_WINDOW
    serial = count()
    # priority, tie break, cost-so-far, position, RID, open-press side, first LID,
    # surface, reading, path
    heap = [(best, next(serial), 0, 0, initial[0], None, BOS_ID, "", "", ())]
    seen = set()
    prefixes = {}
    while heap:
        bound, _, cost, pos, rid, side, lid, surface, reading, words = heappop(heap)
        if bound > limit:
            break
        if kana and cost != prefixes.get((pos, rid, side, reading), cost):
            continue
        if pos == n:
            key = reading if kana else surface
            if key not in seen:
                seen.add(key)
                yield Candidate(surface, reading, int(bound), lid,
                                BOS_ID if rid == BOUNDARY_RID else rid, "dictionary",
                                cost - lex.transition(BOS_ID if initial[0] == BOUNDARY_RID
                                                      else initial[0], lid),
                                tuple(open_pieces(words)))
            continue
        for w in arcs[pos]:
            if not admits(w.sides, side):
                continue
            e = w.entry
            out = after(w.sides, side)
            nc = cost + word_cost(lex, rid, w)
            nr = reading + e.reading
            ns = surface + e.surface
            bound = nc + suffix[w.end][(w.rid, out)]
            if bound > limit:
                continue
            if kana:
                key = (w.end, w.rid, out, nr)
                if nc >= prefixes.get(key, inf):
                    continue
                prefixes[key] = nc
            path = words if kana else words + (w.piece(),)
            heappush(heap, (bound, next(serial), nc, w.end, w.rid, out,
                            e.lid if pos == 0 else lid, ns, nr, path))


def kana_readings(tokens: list[dict], lex: MozcLex, left: int, right: int,
                  *, learning=None) -> Iterator[Candidate]:
    return islice(_paths(tokens, lex, left, right, kana=True, learning=learning), KANA_READINGS)


def candidates(tokens: list[dict], lex: MozcLex, left: int, right: int,
               *, learning=None, now: datetime | None = None) -> Iterator[Candidate]:
    """Dictionary rows, then kana rows, then date rows (with now). learning (a
    LearningView) adds the learned arcs, at their learned cost."""
    dictionary = []
    for c in dictionary_candidates(tokens, lex, left, right, learning=learning):
        dictionary.append(c)
        yield c
    # Even a reading absent from every dictionary prefix remains reachable.
    for c in kana_readings(tokens, lex, left, right, learning=learning):
        hira = c.reading
        kata = katakana(hira)
        yield Candidate(hira, hira, c.score, c.lid, c.rid, "kana")
        yield Candidate(kata, hira, c.score, c.lid, c.rid, "kana")
    # Last, so every existing row keeps its place (and its number key).
    if now is not None:
        yield from _date_rows(dictionary, now)


def dictionary_candidates(tokens: list[dict], lex: MozcLex, left: int, right: int,
                          *, learning=None) -> Iterator[Candidate]:
    return _paths(tokens, lex, left, right, kana=False, learning=learning)


def with_symbols(rows: Iterator[Candidate],
                 symbols: dict[str, tuple[str, ...]] | None,
                 learning=None, *, anchor: Candidate | None = None) -> Iterator[Candidate]:
    """A clause's rows (candidates()) with the symbols of its reading.

    The anchor (by default the first row) supplies the lookup reading
    (symbol_readings.load_symbols). At most SYMBOL_HEAD of them come after the
    first SYMBOL_OFFSET rows; the rest come last. The symbol last chosen from
    the reading (learning, a LearningView) comes first overall; the others keep
    the file's order. A later row with a symbol's spelling is dropped.
    """
    first = None
    found: tuple[str, ...] = ()
    shown: set[str] = set()
    inserted: set[str] = set()

    def symbol_rows(surfaces) -> Iterator[Candidate]:
        for surface in surfaces:
            if surface not in shown and surface not in inserted:
                inserted.add(surface)
                yield Candidate(surface, first.reading, first.score, first.lid, first.rid,
                                "symbol")

    for n, c in enumerate(rows):
        if first is None:
            first = anchor if anchor is not None else c
            found = symbols.get(first.reading, ()) if symbols else ()
            chosen = learning.symbol(first.reading) if learning is not None else None
            if chosen in found:
                yield from symbol_rows((chosen,))
        if c.surface in inserted:
            continue
        shown.add(c.surface)
        yield c
        if n + 1 == SYMBOL_OFFSET:
            yield from symbol_rows(found[:SYMBOL_HEAD])
    yield from symbol_rows(found)


def without_head(rows: Iterator[Candidate], head: Candidate | None) -> Iterator[Candidate]:
    for c in rows:
        if head is not None and c.surface == head.surface:
            # F6/F7 need the kana row unless the head is already that row.
            if c.kind != "kana" or (head.kind == "kana" and c.reading == head.reading):
                continue
        yield c


def arranged_candidates(rows: Iterator[Candidate], head: Candidate | None,
                        order: CandidateOrder | None, symbols, learning) -> Iterator[Candidate]:
    """The conversion's spelling (head), then the rows; keep the pre-LM symbol
    lookup and leave the tail of the list lazy."""
    anchor = head
    if anchor is None:
        anchor = next(rows, None)
        if anchor is not None:
            rows = chain((anchor,), rows)
    rows = without_head(rows, head)
    if order is not None:
        prefix = tuple(islice(rows, len(order.original)))
        if prefix == order.original:
            prefix = tuple(prefix[i] for i in order.permutation)
        rows = chain(prefix, rows)
    fixed = (head,) if head is not None else ()
    yield from with_symbols(chain(fixed, rows), symbols, learning, anchor=anchor)


def _date_rows(dictionary: list[Candidate], now: datetime) -> Iterator[Candidate]:
    """きょう → 2026/11/12 …; a kana tail (きょうは → 今日は) is kept as typed."""
    seen = {c.surface for c in dictionary}
    for c in dictionary:
        for cut in range(len(c.reading), 0, -1):
            tail = c.reading[cut:]
            spellings = date_spellings(c.reading[:cut], now)
            if spellings and c.surface.endswith(tail):
                for text in spellings:
                    if text + tail not in seen:
                        seen.add(text + tail)
                        yield Candidate(text + tail, c.reading, c.score, c.lid, c.rid, "date")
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
            if self.cache[i].surface == selected.surface and (
                    selected.kind not in ("kana", "literal")
                    or self.cache[i].kind == selected.kind):
                return i
            i += 1
        # A fixed spelling can fall outside the band after a neighbor changes.
        # Keep its display, with no highlighted row, until explicitly selected.
        return -1
