"""Joint L/R + segmentation Viterbi on the token DAG, Mozc costs.

Does not expand 2^k full readings. From each position, walks only
prefixes that exist in the dictionary, then Viterbi over word spans.
Chords of one press alternate (alternation.py): a path state carries the
direction of the press open at its end, if any.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count
from typing import Iterator

from .alternation import FREE, Plan, Sides, admits, after
from .decode import DecodeResult, Piece
from .mozc_dict import BOS_ID, MAX_WORD_MORA, POS_KEEP, UNK_COST, Entry, MozcLex, pos_ids

# Distinguish an empty run after a literal from a real dictionary RID=0.
# Empty runs have no BOS->EOS cost, like a run split at a literal.
BOUNDARY_RID = -1
INF = float("inf")


@dataclass(slots=True)
class Word:
    start: int
    end: int
    entry: Entry
    unknown: bool = False
    literal: bool = False
    learned: bool = False
    sides: Sides = FREE
    row: object = None  # the learned row (learning.Confirmation) of a learned arc

    def piece(self) -> Piece:
        e = self.entry
        return Piece(e.surface, e.reading, e.lid, e.cost, self.start, self.end, e.rid,
                     self.literal, self.learned, self.row)

    @property
    def rid(self) -> int:
        return BOUNDARY_RID if self.literal else self.entry.rid


def word_cost(lex: MozcLex, rid: int, word: Word) -> int:
    if word.literal:
        return 0 if rid == BOUNDARY_RID else lex.transition(rid, BOS_ID)
    return lex.transition(BOS_ID if rid == BOUNDARY_RID else rid, word.entry.lid) + word.entry.cost


def end_cost(lex: MozcLex, rid: int, right: int = BOS_ID) -> int:
    if rid == BOUNDARY_RID:
        return 0 if right == BOS_ID else lex.transition(BOS_ID, right)
    return lex.transition(rid, right)


def spans_from(tokens: list[dict], i: int, lex: MozcLex, learning, plan: Plan) -> list[Word]:
    out: list[Word] = []
    # A word may only traverse the reading side of a token.
    for end, acc, sides in plan.walk(tokens, i, lex.prefixes.__contains__, MAX_WORD_MORA):
        for e in lex.by_reading.get(acc, ()):
            out.append(Word(i, end, e, sides=sides))
    have_one = {w.entry.reading for w in out if w.end == i + 1}
    for kana, sides in plan.single(i):
        if tokens[i]["kind"] == "literal":
            # Explicit literals already contain their display text.
            out.append(Word(i, i + 1, Entry(kana, kana, BOS_ID, BOS_ID, 0), literal=True,
                            sides=sides))
        elif kana not in have_one:
            unknown = pos_ids().unknown
            out.append(Word(i, i + 1, Entry(kana, kana, unknown, unknown, UNK_COST), True,
                            sides=sides))
    if learning is not None:
        out.extend(Word(i, end, e, learned=True, sides=plan.read(i, end, e.reading), row=row)
                   for end, e, row in learning.spans(tokens, i, lex, plan))
    return out


def _result(score: int, words: list[Word]) -> DecodeResult:
    return DecodeResult("".join(w.entry.reading for w in words),
                        "".join(w.entry.surface for w in words), score,
                        [w.piece() for w in words])


def _prune(states: dict) -> list[tuple]:
    """Cheapest first, at most POS_KEEP per open-press direction and matched length."""
    kept: Counter[tuple[str | None, int]] = Counter()
    out = []
    for (rid, side, used), (score, path) in sorted(states.items(), key=lambda s: s[1][0]):
        if kept[side, used] < POS_KEEP:
            kept[side, used] += 1
            out.append((rid, side, used, score, path))
    return out


def decode_tokens(tokens: list[dict], lex: MozcLex, prefix: bytes = b"", *, exact: bool = False,
                  spell=str.encode, learning=None, left_id: int = BOS_ID) -> DecodeResult | None:
    """The 1-best, using RID pruning for accuracy without rescoring.

    learning (a LearningView) adds the learned rows as arcs, at their learned
    cost (CONVERSION「学習」). left_id is the POS to the left of the run (BOS_ID:
    a sentence/literal boundary).

    prefix is Zenzai's constraint: spell(surface) must start with it (equal it
    when exact). It is compared in bytes, so it may end inside a character or a
    word; a word may run past its end. None when no path satisfies it.
    """
    n = len(tokens)
    plan = Plan(tokens)
    full = len(prefix)
    constrained = exact or full > 0
    # states[i][(rid, open-press side, matched bytes)] = (score, linked path)
    states: list[dict] = [{} for _ in range(n + 1)]
    states[0][BOUNDARY_RID if left_id == BOS_ID else left_id, None, 0] = (0, None)
    for i in range(n):
        if not states[i]:
            continue
        here = _prune(states[i])
        entering: dict[tuple, dict] = {}  # words with the same left POS and sides share it
        for w in spans_from(tokens, i, lex, learning, plan):
            group = (w.literal, w.entry.lid, w.sides)
            if group not in entering:
                best: dict[tuple[str | None, int], tuple] = {}
                for rid, side, used, score, path in here:
                    if admits(w.sides, side):
                        score += word_cost(lex, rid, w) - w.entry.cost
                        key = (after(w.sides, side), used)
                        if key not in best or score < best[key][0]:
                            best[key] = (score, path)
                entering[group] = best
            spelling = spell(w.entry.surface) if constrained else b""
            for (side, used), (score, path) in entering[group].items():
                rest = prefix[used:]
                if not (rest.startswith(spelling) if exact or len(spelling) <= len(rest)
                        else spelling.startswith(rest)):
                    continue
                key = (w.rid, side, min(full, used + len(spelling)))
                score += w.entry.cost
                target = states[w.end]
                if key not in target or score < target[key][0]:
                    target[key] = (score, (path, w))
    ends = [(score + end_cost(lex, rid), path)
            for (rid, _, used), (score, path) in states[n].items() if used == full]
    if not ends:
        return None
    score, path = min(ends, key=lambda e: e[0])
    return _result(score, _words(path))


def _words(path: tuple | None) -> list[Word]:
    """The words of a linked path, in reading order."""
    words = []
    while path is not None:
        path, word = path
        words.append(word)
    return words[::-1]


def paths(tokens: list[dict], lex: MozcLex, *, left_id: int = BOS_ID, right_id: int = BOS_ID,
          by_reading: bool = False, unknown: bool = False, window: float = INF,
          learning=None) -> Iterator[DecodeResult]:
    """The paths with distinct surfaces (or readings), cheapest first, computed as they are taken.

    A* on the full word DAG with an exact reverse-DP potential: no pruning, so
    every homonym is reachable. unknown admits characters no dictionary word
    covers; window stops at that much above the best cost. Each surface
    (reading) keeps its cheapest path. A state is (RID, direction of the press
    open there), as in decode_tokens.
    """
    n = len(tokens)
    plan = Plan(tokens)
    arcs = [[w for w in spans_from(tokens, i, lex, learning, plan) if unknown or not w.unknown]
            for i in range(n)]
    start = (BOUNDARY_RID if left_id == BOS_ID else left_id, None)
    states: list[set[tuple[int, str | None]]] = [set() for _ in range(n + 1)]
    states[0].add(start)
    for i in range(n):
        for side in {side for _, side in states[i]}:
            for w in arcs[i]:
                if admits(w.sides, side):
                    states[w.end].add((w.rid, after(w.sides, side)))
    # rest[i][state]: the cheapest completion from there.
    rest: list[dict[tuple[int, str | None], float]] = [{} for _ in range(n + 1)]
    rest[n] = {state: end_cost(lex, state[0], right_id) for state in states[n]}
    for i in range(n - 1, -1, -1):
        for side in {side for _, side in states[i]}:
            # Only the cheapest word of each left POS matters.
            best: dict[tuple[bool, int], tuple[float, Word]] = {}
            for w in arcs[i]:
                if admits(w.sides, side):
                    cost = w.entry.cost + rest[w.end][w.rid, after(w.sides, side)]
                    key = (w.literal, w.entry.lid)
                    if key not in best or cost < best[key][0]:
                        best[key] = (cost, w)
            for rid, open_side in states[i]:
                if open_side == side:
                    rest[i][rid, side] = min((
                        word_cost(lex, rid, w) - w.entry.cost + cost
                        for cost, w in best.values()), default=INF)
    if rest[0][start] == INF:
        return
    limit = rest[0][start] + window
    serial = count()
    # bound, tie break, cost so far, position, state, surface (reading) so far, linked path
    heap = [(rest[0][start], next(serial), 0, 0, start, "", None)]
    cheapest = {(0, start, ""): 0}
    seen = set()
    while heap:
        bound, _, cost, pos, state, text, path = heappop(heap)
        if cost != cheapest[pos, state, text]:
            continue
        if pos == n:
            if text not in seen:
                seen.add(text)
                yield _result(bound, _words(path))
            continue
        rid, side = state
        for w in arcs[pos]:
            if not admits(w.sides, side):
                continue
            following = (w.rid, after(w.sides, side))
            total = cost + word_cost(lex, rid, w)
            bound = total + rest[w.end][following]
            if bound > limit or bound == INF:
                continue
            key = (w.end, following, text + (w.entry.reading if by_reading else w.entry.surface))
            if total < cheapest.get(key, INF):
                cheapest[key] = total
                heappush(heap, (bound, next(serial), total, *key, (path, w)))
