"""Segment boundaries and exact, lazy candidate search, independent of 1-best pruning."""
from __future__ import annotations

from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count, islice
from typing import TYPE_CHECKING, Iterator

from yuragi.lattice.alternation import Plan, admits, after
from yuragi.lattice.decode import Piece
from yuragi.lattice import mozc_dict
from yuragi.lattice.mozc_dict import BOS_ID, UNK_COST, MozcLex
from yuragi.lattice.token_viterbi import BOUNDARY_RID, end_cost, spans_from, word_cost

if TYPE_CHECKING:
    from .candidates import CandidateOrder, CandidateStream

# Half a single unknown-character penalty. This bounds implausible dictionary
# analyses, not the number of homonyms, and never limits the kana escape route.
COST_WINDOW = UNK_COST // 2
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
    lid: int
    rid: int
    kind: str = "dictionary"
    word_cost: int | None = None  # raw internal cost, without neighbor transitions/learning
    words: tuple[Piece, ...] = ()  # the dictionary path, in reading order
    number_style: str | None = None  # the format of a number candidate

    def spelling(self, surface: str, kind: str) -> Candidate:
        """A generated spelling shares the reading and context, never the word path."""
        return Candidate(surface, self.reading, self.lid, self.rid, kind)


def word_piece(piece: Piece, lex: MozcLex) -> bool:
    """A content word on its own (not inside a learned span or pair)."""
    return not piece.learned and not piece.literal and content(lex.base_pos(piece.lid))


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
        candidate = Candidate(reading, reading, BOS_ID, BOS_ID, "raw")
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


def from_words(words: tuple[Piece, ...], lex: MozcLex | None) -> Candidate:
    cost = sum(p.cost for p in words)
    if lex is not None:
        cost += sum(lex.transition(a.rid, b.lid) for a, b in zip(words, words[1:]))
    return Candidate("".join(p.surface for p in words), "".join(p.reading for p in words),
                     words[0].lid, words[-1].rid, word_cost=cost, words=words)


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
                right_id = BOS_ID if rid == BOUNDARY_RID else rid
                if kana:
                    yield Candidate(reading, reading, lid, right_id, "kana")
                else:
                    yield Candidate(surface, reading, lid, right_id,
                                    word_cost=cost - lex.transition(left, lid),
                                    words=tuple(open_pieces(words)))
            continue
        for w in arcs[pos]:
            if not admits(w.sides, side):
                continue
            e = w.entry
            out = after(w.sides, side)
            nc = cost + word_cost(lex, rid, w)
            nr = reading + e.reading
            ns = "" if kana else surface + e.surface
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


def dictionary_candidates(tokens: list[dict], lex: MozcLex, left: int, right: int,
                          *, learning=None) -> Iterator[Candidate]:
    return _paths(tokens, lex, left, right, kana=False, learning=learning)


def best_candidate(tokens: list[dict], lex: MozcLex, left: int, right: int,
                   *, learning=None) -> Candidate:
    """Convert a resized clause, falling back to its best reading for unknown words."""
    best = next(dictionary_candidates(tokens, lex, left, right, learning=learning), None)
    if best is not None:
        return best
    return next(kana_readings(tokens, lex, left, right, learning=learning))
