"""Spellings for a run of digits. Only the format name goes into history."""
from __future__ import annotations

from yuragi.lattice.mozc_dict import BOS_ID
from yuragi.text import to_full_width
from .bunsetsu import Candidate, Segment
from .learning import LearningView

KANJI_DIGITS = "〇一二三四五六七八九"
SMALL_UNITS = ((1000, "千"), (100, "百"), (10, "十"))
LARGE_UNITS = ("", "万", "億", "兆", "京")


def is_digit(ch: str) -> bool:
    return "0" <= ch <= "9" or "０" <= ch <= "９"


def half_width_digits(digits: str) -> str:
    return "".join(chr(ord(c) - 0xFEE0) if "０" <= c <= "９" else c for c in digits)


def _below_10000(n: int) -> str:
    out = ""
    for value, unit in SMALL_UNITS:
        d, n = divmod(n, value)
        if d:
            out += ("" if d == 1 else KANJI_DIGITS[d]) + unit
    return out + (KANJI_DIGITS[n] if n else "")


def positional_kanji(digits: str) -> str | None:
    """千二百三十四 for 1234; None where the reading is not a plain quantity."""
    if len(digits) > 1 and digits[0] == "0":
        return None  # 007 is a code, not a quantity.
    n = int(digits)
    if n == 0:
        return "〇"
    if n >= 10000 ** len(LARGE_UNITS):
        return None
    out = ""
    for unit in reversed(range(len(LARGE_UNITS))):
        group, n = divmod(n, 10000 ** unit)
        if group:
            out += _below_10000(group) + LARGE_UNITS[unit]
    return out


def number_context(segments: list[Segment], partial: bool) -> str:
    """A number on its own input, or in a sentence with counters or other clauses."""
    return "数字単独" if len(segments) == 1 and not partial else "文中の数字"


def number_candidates(segments: list[Segment], index: int, learning: LearningView | None,
                      *, partial: bool = False):
    digits = segments[index].selected.reading
    preferred = learning.number_format(number_context(segments, partial)) if learning else None
    return (Candidate(text, digits, 0, BOS_ID, BOS_ID, "number", number_style=style)
            for text, style in number_spellings(digits, preferred))


def number_spellings(digits: str, preferred: str | None = None):
    """Yield distinct (surface, format) pairs, preferred or typed first."""
    typed, digits = digits, half_width_digits(digits)
    full = to_full_width(digits)
    grouped = None
    if digits[0] != "0" or len(digits) == 1:
        grouped = ",".join(digits[max(0, i - 3):i] for i in reversed(range(len(digits), 0, -3)))
    forms = {
        "半角": digits,
        "全角": full,
        "半角の桁区切り": grouped,
        "漢数字（位取り）": positional_kanji(digits),
        "全角の桁区切り": grouped and to_full_width(grouped),
        "漢数字（一桁ずつ）": "".join(KANJI_DIGITS[int(c)] for c in digits),
        "入力どおり": typed,
    }
    typed_style = next(style for style, text in forms.items() if text == typed)
    seen = set()
    for style in (preferred, typed_style, *forms):
        text = forms.get(style)
        if text and text not in seen:
            yield text, style
            seen.add(text)
