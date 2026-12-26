"""Kana and alphanumeric script conversions independent of session state."""
from __future__ import annotations

import unicodedata

from yuragi.text import katakana, to_full_width, to_half_width

_HALF_KATAKANA: dict[str, str] = {"゛": "ﾞ", "゜": "ﾟ"}
for _code in range(0xFF61, 0xFF9E):  # ｡｢｣､･ and the kana
    _half = chr(_code)
    _HALF_KATAKANA.setdefault(unicodedata.normalize("NFKC", _half), _half)
    for _mark in ("\uff9e", "\uff9f"):
        _full = unicodedata.normalize("NFKC", _half + _mark)
        if len(_full) == 1:
            _HALF_KATAKANA.setdefault(_full, _half + _mark)


KANA_SCRIPTS = ("hiragana", "katakana", "half_katakana")


def half_katakana(hiragana: str) -> str:
    """F8: ひらがな → ﾊﾝｶｸｶﾀｶﾅ (a kana with no half-width form stays full-width)."""
    return "".join(_HALF_KATAKANA.get(c, c) for c in katakana(hiragana))


def is_kana(c: str) -> bool:
    """A kana letter, small ones included (not ー or ・)."""
    return "ぁ" <= c <= "ゖ" or "ァ" <= c <= "ヺ"


def to_half(text: str, kana: int | None = None) -> str:
    """F8 (CONVERSION「半角への変換」): kana to half-width katakana, and full-width
    alphanumerics and symbols to half width, up to just before the kana after
    the first `kana` of them (None: all); the rest stays as it is."""
    end = len(text)
    if kana is not None:
        seen = 0
        for i, c in enumerate(text):
            if is_kana(c):
                if seen == kana:
                    end = i
                    break
                seen += 1
    return half_katakana(to_half_width(text[:end])) + text[end:]


def kana_script(reading: str, script: str) -> str:
    if script == "katakana":
        return katakana(reading)
    if script == "half_katakana":
        return half_katakana(reading)
    return reading


def alnum_spelling(keys: list[tuple[str, str]], current: str | None, *, full: bool) -> str:
    """F9/F10: the typed keys; again on the same width cycles the letter case.
    keys: each key's unshifted (half-width, full-width) alnum face."""
    half = "".join(h for h, _ in keys)
    forms = [half.lower(), half.upper(), half[:1].upper() + half[1:].lower()]
    if full:
        # A key's own full-width face, so the JIS ¥ key's \ widens to ￥ (letters keep the cycled case).
        forms = ["".join(to_full_width(c) if c.isalpha() else f for c, (_, f) in zip(form, keys))
                 for form in forms]
    if current in forms:
        return forms[(forms.index(current) + 1) % len(forms)]
    return forms[0]
