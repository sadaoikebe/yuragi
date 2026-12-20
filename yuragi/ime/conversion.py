"""Prepare a conversion and decode it once for both the session and LM worker."""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import islice
from math import isfinite
import statistics
import time

from yuragi.lattice.alternation import SIDES, Plan, restrict
from yuragi.lattice.mozc_dict import BOS_ID, MozcLex, left_id_after
from yuragi.lattice.token_viterbi import decode_tokens

from .bunsetsu import Candidate, Segment, dictionary_candidates, open_pieces, segments_from
from .candidates import PAGE_SIZE, CandidateOrder, without_head
from .learning import LearningView
from .numbers import is_digit, number_candidates
from .zenz import ZenzConverter, prompt

Part = Segment | list[dict]  # a literal segment or a run of kana tokens


@dataclass
class ConversionResult:
    segments: list[Segment]
    word_starts: set[int]


@dataclass(frozen=True)
class ConversionRequest:
    """Input, context and learning captured before decoding or prefetching."""
    lattice: list[dict]
    parts: list[Part]
    lm_context: str
    left_id: int
    learning: LearningView | None
    key: tuple
    personal_revision: int | None = None

    @classmethod
    def prepare(cls, lattice: list[dict], lm_context: str, left_id: int,
                learning: LearningView | None, personal_revision: int | None, *,
                fragment: bool, converting: bool) -> ConversionRequest:
        parts = split_parts(lattice, learning if converting else None, fragment=fragment)
        key = (repr(lattice), lm_context, left_id, fragment, converting,
               learning.revision if learning is not None else None, personal_revision)
        return cls(lattice, parts, lm_context, left_id, learning, key, personal_revision)

    def decode(self, lex: MozcLex | None, converter: ZenzConverter | None = None,
               *, cancelled=lambda: False) -> ConversionResult | None:
        until = (time.perf_counter() + converter.review_budget_ms / 1000
                 if converter is not None else None)
        result = convert_parts(
            self.parts, lex, self.learning, self.lm_context, converter, cancelled=cancelled,
            left_id=self.left_id, until=until)
        if converter is None or lex is None or result is None:
            return result
        if converter.rank_candidates and not cancelled() and time.perf_counter() < until:
            self._rank_candidates(lex, converter, result.segments, until, cancelled)
        return None if cancelled() else result

    def _rank_candidates(self, lex: MozcLex, converter: ZenzConverter,
                         segments: list[Segment], until: float, cancelled) -> None:
        lattice = self.lattice
        left_text = self.lm_context
        for index, segment in enumerate(segments):
            context = left_text
            left_text += segment.selected.surface
            if segment.literal:
                continue
            if cancelled() or time.perf_counter() >= until:
                break
            pins, left, right = candidate_inputs(lattice, segments, index, self.left_id, lex)
            tokens = restrict(lattice, segment.start, segment.end, pins)
            dictionary = dictionary_candidates(tokens, lex, left, right, learning=self.learning)
            rows = tuple(islice(without_head(dictionary, candidate_head(segment)), PAGE_SIZE))
            if cancelled() or time.perf_counter() >= until:
                break
            if len(rows) < 2:
                continue
            started = time.perf_counter()
            scores = converter.model.candidate_nll(context, rows)
            finished = time.perf_counter()
            for key, value in (("candidate_ms", (finished - started) * 1000),
                               ("candidate_rows", len(rows))):
                converter.last[key] = converter.last.get(key, 0) + value
            if finished >= until or cancelled():
                break
            if not all(map(isfinite, scores)):
                continue
            permutation = tuple(sorted(range(len(rows)), key=scores.__getitem__))
            if permutation != tuple(range(len(rows))):
                scope = candidate_context(segment, pins, left, right, self.learning,
                                          self.personal_revision)
                segment.order = CandidateOrder(
                    (scope, prompt(context, segment.selected.reading)), rows, permutation)


def number_context(standalone: bool, fragment: bool) -> str:
    """A partial commit, edited clause or prediction prefix can hide the rest of the input."""
    return "数字単独" if standalone and not fragment else "文中の数字"


def _half_width_ascii(text: str) -> bool:
    """Half-width ASCII without the space: what Shift+letter and 英数の続き type."""
    return bool(text) and all("!" <= c <= "~" for c in text)


def split_parts(lattice: list[dict], learning: LearningView | None, *, fragment: bool) -> list[Part]:
    """Group literals before decoding. Their token ranges survive changes in spelling."""
    parts: list[Part] = []
    i = 0
    while i < len(lattice):
        start = i
        token = lattice[i]
        i += 1
        if token["kind"] != "literal":
            while i < len(lattice) and lattice[i]["kind"] != "literal":
                i += 1
            parts.append(lattice[start:i])
            continue

        text = token["text"]
        number = not token.get("frozen") and is_digit(text)
        ascii_run = _half_width_ascii(text)
        while i < len(lattice) and lattice[i]["kind"] == "literal":
            following = lattice[i]
            ch = following["text"]
            # Numpad digits are both ASCII and numbers until a letter joins them.
            number_run = number and not following.get("frozen") and is_digit(ch)
            ascii_run = ascii_run and _half_width_ascii(ch)
            frozen_run = lattice[i - 1].get("frozen") and following.get("frozen")
            if not (number_run or ascii_run or frozen_run):
                break
            number = number_run
            text += ch
            i += 1

        preferred = None
        if number and learning is not None:
            context = number_context(start == 0 and i == len(lattice), fragment)
            preferred = learning.number_format(context)
        if preferred:
            selected = next(number_candidates(text, preferred))
        else:
            kind = "number" if number else "literal"
            selected = Candidate(text, text, BOS_ID, BOS_ID, kind)
        parts.append(Segment(start, i, selected, literal=True))
    return parts


def convert_parts(parts: list[Part], lex: MozcLex | None, learning: LearningView | None, lm_context: str,
                  converter: ZenzConverter | None, cancelled=lambda: False, *,
                  left_id: int = BOS_ID, until: float | None = None) -> ConversionResult | None:
    """Decode and choose the displayed segments once, including for the LM prompt.

    Each run has absolute token offsets. None means the worker was cancelled.
    The learned arcs are opened into their words before the clauses are cut;
    words put back into kana (LearningView.kana) are shown in kana.
    """
    result = ConversionResult([], set())
    text = ""
    if converter is not None and until is None:
        until = time.perf_counter() + converter.review_budget_ms / 1000
    offset = 0
    for part in parts:
        if isinstance(part, Segment):
            # The session will edit its own selection, even if a worker used the same request.
            result.segments.append(replace(part))
            text += part.selected.surface
            left_id = left_id_after(part.selected.reading, lex)
            offset = part.end
            continue
        if lex is None:  # Before the dictionary loads, only literals can be displayed.
            continue
        if cancelled():
            return None
        dec = decode_tokens(part, lex, learning=learning, left_id=left_id)
        if converter is not None:
            dec = converter.rescore(lm_context + text, dec, part, lex, left_id, learning,
                                    until=until, cancelled=cancelled)
            if cancelled():
                return None
        pieces = open_pieces(dec.pieces)
        segments = segments_from(pieces, offset, lex)
        for segment in segments:
            if learning is not None:
                segment.selected = learning.kana(segment.selected, lex)
            segment.source = segment.selected
            text += segment.selected.surface
        result.segments.extend(segments)
        result.word_starts.update(offset + p.start for p in pieces if not p.literal)
        offset += len(part)
    return result


def candidate_inputs(lattice: list[dict], segments: list[Segment], index: int,
                     left_id: int, lex: MozcLex):
    segment = segments[index]
    before = segments[index - 1] if index > 0 else None
    left = (left_id if before is None
            else left_id_after(before.selected.reading, lex) if before.literal
            else before.selected.rid)
    right = (segments[index + 1].selected.lid
             if index + 1 < len(segments) and not segments[index + 1].literal else BOS_ID)
    # A press crossing the segment's boundary keeps its neighbors' direction.
    pins = press_pins(lattice, segment.start, segment.end,
                      (s for k, s in enumerate(segments) if k != index))
    return pins, left, right


def press_pins(lattice: list[dict], start: int, end: int,
               others) -> dict[int, frozenset[str]]:
    """Directions that the selections of other segments give the presses of
    [start, end): a press that crosses a boundary keeps one direction."""
    plan = Plan(lattice)
    presses = {plan.press[i] for i in range(start, end)} - {None}
    pins: dict[int, frozenset[str]] = {}
    if presses:
        for other in others:
            for press, dirs in plan.directions(other.start, other.end,
                                               other.selected.reading).items():
                if press in presses:
                    pins[press] = pins.get(press, SIDES) & dirs
    return pins


def candidate_head(segment: Segment) -> Candidate | None:
    """The first row of a clause's candidates: what the conversion gave it
    (CONVERSION「並び」), while the clause keeps that reading."""
    source = segment.source
    if source is not None and source.reading == segment.selected.reading:
        return source
    return None


def candidate_context(segment: Segment, pins: dict, left: int, right: int,
                      learning: LearningView | None, personal_revision: int | None) -> tuple:
    return (segment.start, segment.end, left, right, pins,
            learning.revision if learning is not None else None, personal_revision,
            candidate_head(segment), segment.selected.reading)


# Calibration (CONVERSION「装置とモデル」): after its warm-up, each device/model
# is timed on these readings, typed with the thumb side unknown, after a left
# context, with its caches cleared each time. The median of a pass, the lower
# of two passes (a busy moment at sign-in should not decide). A model is used
# only if that is at most CALIBRATION_LIMIT_MS; else the next one is tried.
# Measured on a Ryzen AI 9 HX 370 (2026-11-20): medium 38 ms on an RTX 4060
# Laptop, 345 ms on the CPU; small 82 ms on the CPU (156 ms with one core).
# Typing sentences there, a conversion took 2 to 2.5 times this (median:
# medium on the CPU 634 ms, small 214 ms), so the limit keeps it near 0.5 s.
CALIBRATION_READINGS = ("きょうはすこしはやくおきた", "あさごはんはぱんとたまごにした",
                        "えきまであるくとかぜがきもちいい")
CALIBRATION_CONTEXT = "週末は天気が良かったので、家族で近くの公園まで出かけた。"


def calibrate(converter: ZenzConverter, lex: MozcLex, reverse: dict[str, dict]) -> float:
    """The device/model's time for a typical conversion, in ms (CALIBRATION_READINGS).

    reverse: lattice.table.reverse_table() of the layout."""
    forget = getattr(converter.model, "forget", lambda: None)
    passes = []
    for _ in range(2):
        times = []
        for reading in CALIBRATION_READINGS:
            forget()
            tokens = [reverse[kana] for kana in reading]
            start = time.perf_counter()
            convert_parts([tokens], lex, None, CALIBRATION_CONTEXT, converter)
            times.append((time.perf_counter() - start) * 1000)
        passes.append(statistics.median(times))
    forget()
    converter.last = {}
    return min(passes)
