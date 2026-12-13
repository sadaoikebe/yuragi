"""Read external word lists. Only ordinary personal words reach the engine."""
from __future__ import annotations

import codecs
from dataclasses import dataclass, field
import io
from pathlib import Path

from . import personal
from .personal import Word

_NAMES = {label: name for name, (_, aliases) in personal.POS.items() for label in (name, *aliases)}
_MAX_BYTES = 8 * 1024 * 1024


def _decode(raw: bytes) -> tuple[str, str]:
    """Respect a BOM. Otherwise prefer UTF-8 and never replace undecodable bytes."""
    try:
        if raw.startswith(codecs.BOM_UTF16_LE):
            return raw.decode("utf-16"), "UTF-16LE"
        if raw.startswith(codecs.BOM_UTF16_BE):
            return raw.decode("utf-16"), "UTF-16BE"
        if raw.startswith(codecs.BOM_UTF8):
            return raw.decode("utf-8-sig"), "UTF-8（BOM あり）"
        try:
            return raw.decode("utf-8"), "UTF-8"
        except UnicodeDecodeError:
            return raw.decode("cp932"), "Shift_JIS（Windows / CP932）"
    except UnicodeDecodeError:
        raise ValueError("文字を読み取れません。UTF-8、Shift_JIS（Windows）、UTF-16（BOM あり）に対応しています。") from None


@dataclass
class WordList:
    encoding: str
    japanist: bool = False
    filled: int = 0
    errors: list[tuple[int, str]] = field(default_factory=list)
    # (reading, surface) -> line number and normalized POS or unrecognized label
    rows: dict[tuple[str, str], tuple[int, str]] = field(default_factory=dict)
    duplicates: int = 0

    def add(self, number: int, reading: str, surface: str, label: str) -> None:
        key = reading, surface
        pos = _NAMES.get(label, label)
        if key in self.rows:
            self.duplicates += 1
            # An optional fallback must never displace an ordinary registration.
            if pos not in personal.POS and self.rows[key][1] in personal.POS:
                return
            del self.rows[key]
        self.rows[key] = number, pos


def read_import(source: Path) -> WordList:
    with source.open("rb") as f:
        raw = f.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("8 MiB 以下のファイルに分けてください。")
    text, encoding = _decode(raw)
    if "\0" in text:
        raise ValueError("タブ区切りテキストを選んでください。UTF-16 には BOM が必要です。")

    result = WordList(encoding)
    previous = ""
    for number, line in enumerate(io.StringIO(text, newline=None), 1):
        if number > 50_000:
            raise ValueError("5 万行以下のファイルに分けてください。")
        if number == 1 and line.split() == ["登録単語ファイル", "V02.00"]:
            result.japanist = True
            continue
        if not line.strip() or line.startswith("#"):
            previous = ""
            continue
        fields = line.removesuffix("\n").split("\t", 3)
        inherited = result.japanist and not fields[0]
        reading = previous if inherited else fields[0]
        previous = ""
        try:
            if len(fields) < 2:
                raise ValueError("読みと単語の間にタブが必要です")
            surface = fields[1]
            # A valid reading starts a group even if its first spelling or POS is unusable.
            personal.validate_reading(reading)
            previous = reading
            personal.validate_surface(surface)
        except ValueError as exc:
            result.errors.append((number, str(exc)))
            continue
        if inherited:
            result.filled += 1
        pos = fields[2] if len(fields) >= 3 else ""
        result.add(number, reading, surface, pos or "名詞")
    return result


@dataclass
class ImportPlan:
    original: bytes
    words: list[Word] = field(default_factory=list)
    optional: list[tuple[int, str, Word]] = field(default_factory=list)
    registered: int = 0

    def selected(self, as_nouns: bool) -> list[Word]:
        if as_nouns:
            return self.words + [word for _, _, word in self.optional]
        return self.words


def plan_import(original: bytes, source: WordList) -> ImportPlan:
    existing, _ = personal.scan_snapshot(original)
    keys = {word.key for word in existing}
    plan = ImportPlan(original)
    for (reading, surface), (number, pos) in source.rows.items():
        if (reading, surface) in keys:
            plan.registered += 1
        elif pos in personal.POS:
            plan.words.append(Word(reading, surface, pos))
        else:
            plan.optional.append((number, pos, Word(reading, surface)))
    return plan
