"""Segment boundaries and exact, lazy candidate search, independent of 1-best pruning."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING, Iterator

from yuragi.lattice.decode import Piece
from yuragi.lattice import mozc_dict
from yuragi.lattice.mozc_dict import BOS_ID, UNK_COST, MozcLex
from yuragi.lattice.token_viterbi import paths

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


def kana_readings(tokens: list[dict], lex: MozcLex, left: int, right: int,
                  *, learning=None) -> Iterator[Candidate]:
    found = paths(tokens, lex, left_id=left, right_id=right, by_reading=True, unknown=True,
                  learning=learning)
    for path in islice(found, KANA_READINGS):
        yield Candidate(path.reading, path.reading, path.pieces[0].lid, path.pieces[-1].rid, "kana")


def dictionary_candidates(tokens: list[dict], lex: MozcLex, left: int, right: int,
                          *, learning=None) -> Iterator[Candidate]:
    for path in paths(tokens, lex, left_id=left, right_id=right, window=COST_WINDOW,
                      learning=learning):
        lid, rid = path.pieces[0].lid, path.pieces[-1].rid
        yield Candidate(path.surface, path.reading, lid, rid,
                        word_cost=path.score - lex.transition(left, lid) - lex.transition(rid, right),
                        words=tuple(open_pieces(path.pieces)))


def best_candidate(tokens: list[dict], lex: MozcLex, left: int, right: int,
                   *, learning=None) -> Candidate:
    """Convert a resized clause, falling back to its best reading for unknown words."""
    best = next(dictionary_candidates(tokens, lex, left, right, learning=learning), None)
    if best is not None:
        return best
    return next(kana_readings(tokens, lex, left, right, learning=learning))
