"""The user's own word list.

Personal words live in their own JSONL file, are overlaid on the shared
lexicon only by the running IME (never by the evaluation loaders), and take
effect without a restart: the engine reads the file at its start and again on
reload_data, which the settings window sends after it writes (DESIGN「学習履歴のファイル」2).

The overlay never mutates a reading's entry list in place. Each change builds
a new list and swaps it into lex.by_reading in one assignment, so a decode
running on another thread (the engine's sessions, the LM worker) sees either
the old list or the new one.
"""
from __future__ import annotations

import codecs
from dataclasses import dataclass
from functools import cache
import json
import os
from pathlib import Path
import sys
import tempfile

from yuragi.lattice.expand import is_literal_face
from yuragi.lattice.mozc_dict import Entry, MozcLex, pos_id
from .config import DEFAULT_RUNTIME_DIR

DEFAULT_PERSONAL_PATH = DEFAULT_RUNTIME_DIR / "personal_lexicon.jsonl"
# The default cost of a registered word (CONVERSION「辞書の重ね方」).
DEFAULT_COST = 2600
# Display / JSONL name -> (Mozc id.def name, accepted aliases), in menu order.
POS = {
    "名詞": ("名詞,一般", ("一般名詞", "普通名詞")),
    "サ変名詞": ("名詞,サ変接続", ("名詞サ変", "さ変名詞")),
    "形容動詞": ("名詞,形容動詞語幹", ("名詞形動", "形動名詞")),
    "固有名詞": ("名詞,固有名詞,一般", ("固有一般", "その他の固有名詞")),
    "人名": ("名詞,固有名詞,人名,一般", ("固有人他",)),
    "名": ("名詞,固有名詞,人名,名", ("固有人名",)),
    "姓": ("名詞,固有名詞,人名,姓", ("固有人姓",)),
    "地名": ("名詞,固有名詞,地域,一般", ("固有地名", "地名その他")),
    "組織": ("名詞,固有名詞,組織", ("組織名", "固有組織", "社名")),
    "副詞": ("副詞,一般", ()),
}


@cache
def _lid(pos: str) -> int:
    # Resolve only in the engine, after its dictionary directory is known.
    return pos_id(POS[pos][0])


@dataclass(frozen=True)
class Word:
    reading: str
    surface: str
    pos: str = "名詞"
    cost: int = DEFAULT_COST

    @property
    def key(self) -> tuple[str, str]:
        return self.reading, self.surface


def validate_reading(reading: str, *, new: bool = True) -> None:
    # Bound prefix storage for new registrations without hiding old JSONL rows.
    if new and len(reading) > 256:
        raise ValueError("読みが長すぎます（256 文字まで）")
    if not reading or is_literal_face(reading):
        raise ValueError("読みは、ひらがなと長音記号（ー）で入力してください")


def validate_surface(surface: str) -> None:
    if not surface or surface != surface.strip():
        raise ValueError("単語を入力してください（前後に空白は入れられません）")


def validate(reading: str, surface: str, pos: str, *, new: bool = True) -> None:
    validate_reading(reading, new=new)
    validate_surface(surface)
    if pos not in POS:
        raise ValueError(f"品詞「{pos}」は使えません。次から選んでください: {'、'.join(POS)}")


def snapshot(path: Path) -> bytes:
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return b""


def _lines(data: bytes) -> list[bytes]:
    return data.removeprefix(codecs.BOM_UTF8).splitlines()  # an editor's BOM


def _word(raw: bytes) -> Word | None:
    """The word on one line, or None for a blank line, a comment, or a line that is not a valid word."""
    try:
        row = json.loads(raw.decode("utf-8"))
        word = Word(row["reading"], row["surface"], row.get("pos", "名詞"),
                    int(row.get("cost", DEFAULT_COST)))
        validate(word.reading, word.surface, word.pos, new=False)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):  # UnicodeError is a ValueError
        return None
    return word


def scan_words(path: Path) -> tuple[list[Word], int]:
    """Valid rows in file order (a later row for the same pair wins), and the lines skipped."""
    return scan_snapshot(snapshot(path))


def scan_snapshot(data: bytes) -> tuple[list[Word], int]:
    words: dict[tuple[str, str], Word] = {}
    skipped = 0
    for raw in _lines(data):
        if not raw.strip() or raw.lstrip().startswith(b"#"):
            continue
        word = _word(raw)
        if word is None:
            skipped += 1  # A hand edit gone wrong must not stop conversion (DESIGN「起動時の読み込み」).
            continue
        words.pop(word.key, None)
        words[word.key] = word
    return list(words.values()), skipped


def _encode(word: Word) -> bytes:
    return json.dumps({"reading": word.reading, "surface": word.surface, "pos": word.pos,
                       "cost": word.cost}, ensure_ascii=False).encode("utf-8")


def _save(path: Path, original: bytes, data: bytes, *, backup: bool = False) -> Path | None:
    """Replace the entire file together, checking for edits since it was read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(out.name)
    saved = None

    def check_current() -> None:
        if snapshot(path) != original:
            raise ValueError("個人辞書が変わりました。もう一度内容を確認してください。")

    try:
        with out:
            out.write(data)
        if backup and original:
            check_current()
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".bak",
                                             delete=False) as f:
                saved = Path(f.name)
                f.write(original)
        check_current()
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return saved


def append_words(path: Path, original: bytes, words: list[Word]) -> Path | None:
    """Add new pairs to the reviewed snapshot without rewriting even a malformed row."""
    separator = b"\n" if original and not original.endswith(b"\n") else b""
    rows = b"".join(_encode(word) + b"\n" for word in words)
    return _save(path, original, original + separator + rows, backup=True)


def _replace(path: Path, reading: str, surface: str, word: Word | None) -> bool:
    """Take the pair's rows out and put word, if any, at the end; True when a row was there.

    Every other line stays as it is, comments and lines that are not valid
    words included: they are the user's, who may yet correct them. The file
    is replaced atomically (a reader never sees half a file)."""
    path = Path(path)
    original = snapshot(path)
    lines = _lines(original)
    kept = [raw for raw in lines
            if (w := _word(raw)) is None or w.key != (reading, surface)]
    if word is not None:
        kept.append(_encode(word))
    elif len(kept) == len(lines):
        return False
    _save(path, original, b"".join(raw + b"\n" for raw in kept))
    return len(kept) - (word is not None) < len(lines)


def add_word(path: Path, reading: str, surface: str, pos: str = "名詞",
             cost: int | None = None) -> Word:
    """Add a word; an existing pair is kept unless cost is given."""
    validate(reading, surface, pos)
    if cost is None:
        existing, _ = scan_words(path)
        if any(w.key == (reading, surface) for w in existing):
            raise ValueError(f"登録済みです: {reading} → {surface}")
        cost = DEFAULT_COST
    word = Word(reading, surface, pos, cost)
    _replace(path, reading, surface, word)
    return word


def remove_word(path: Path, reading: str, surface: str) -> bool:
    return _replace(path, reading, surface, None)


class PersonalLexicon:
    """Keeps a lexicon's overlay equal to the file; shared by all sessions."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.revision = 0
        self.count = 0
        self.skipped = 0  # lines of the file that are not a valid word (shown to the user)
        self._original: dict[str, list[Entry] | None] = {}  # reading -> list before overlay
        self.added_readings: tuple[str, ...] = ()  # sorted additions to the base reading index

    def sync(self, lex: MozcLex) -> None:
        # Only the request thread updates the overlay. The LM worker reads it.
        try:
            words, skipped = scan_words(self.path)
        except OSError as exc:
            print(f"personal lexicon unreadable ({type(exc).__name__}); keeping the current words",
                  file=sys.stderr, flush=True)
            return
        by_reading: dict[str, list[Word]] = {}
        for w in words:
            by_reading.setdefault(w.reading, []).append(w)
        for reading in set(self._original) | set(by_reading):
            if reading not in self._original:
                self._original[reading] = lex.by_reading.get(reading)
            base = self._original[reading]
            if reading not in by_reading:
                if base is None:
                    lex.by_reading.pop(reading, None)
                else:
                    lex.by_reading[reading] = base
                del self._original[reading]
                continue
            merged = list(base or ())
            positions = {}
            for i, entry in enumerate(merged):
                positions.setdefault(entry.surface, i)
            for w in by_reading[reading]:
                # A known spelling keeps its POS and
                # gets the cheaper cost; a new one gets the chosen POS.
                # New Entry objects: the originals stay untouched for removal.
                at = positions.get(w.surface)
                if at is None:
                    lid = _lid(w.pos)
                    merged.append(Entry(w.surface, reading, lid, lid, w.cost))
                else:
                    old = merged[at]
                    merged[at] = Entry(w.surface, reading, old.lid, old.rid,
                                       min(old.cost, w.cost))
            lex.by_reading[reading] = sorted(merged, key=lambda e: e.cost)
            # Prefixes only prune the search; extra ones after a removal are harmless.
            lex.prefixes.update(reading[:i] for i in range(1, len(reading) + 1))
        self.count = len(words)
        self.skipped = skipped
        self.added_readings = tuple(sorted(r for r, base in self._original.items() if base is None))
        self.revision += 1
