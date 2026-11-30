"""Local confirmation history (DESIGN「学習履歴のファイル」). Never imported by the evaluation loaders.

The file is a JSONL log of the user's choices and pair suppressions
(forget_candidate, "forget"), read in order. Only a choice is recorded: a commit of
what the engine showed adds nothing, so it changes no later conversion. What
a conversion uses: the changed words, keyed by reading and the left word,
or the whole interval when word boundaries cannot be aligned. A choice
can override the LM in the same context or on an immediate standalone
repeat. A suppression removes its (reading, surface) pair from every context.

A word put back into kana (its row's "over": the spelling shown) is a matter
of notation, not of which word: wherever that spelling is decided later, in
any context and even by the LM, the kana is shown instead, until the spelling
is chosen again or the kana is forgotten.

Rows written before choices were told apart (no "choice") are not used and
go at the next compaction, except words learned from kana and symbols, which
only a choice produced.

Interval choices are also arcs of the lattice (spans), including spellings
absent from the dictionary (user_word, from a kana confirmation). Word choices
reuse the dictionary's segmentation and are applied after decoding. Both can
supply predictions (predict.py).

A symbol chosen from its reading (kind "symbol", symbol_readings.py) is
recorded too, marked "symbol": the one confirmed last leads that reading's
candidates (LearningView.symbol), and it is nothing else (no head, arc or
prediction).

This process appends its own rows and updates the index directly. A file that
changed otherwise (the management window forgot a pair) is read again from the
start when the window says so (the engine's reload_data). Compaction runs
once at engine start (compact_if_needed). A file that cannot be read
leaves learning empty, with a line on stderr, until it is read again.
"""
from __future__ import annotations

import codecs
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
import json
import os
from pathlib import Path
import sys
import time

from yuragi.lattice.alternation import Plan
from yuragi.lattice.mozc_dict import Entry, MozcLex, pos_ids
from yuragi.text import katakana
from .bunsetsu import (Bunsetsu, Candidate, ZenzEvidence, from_words, learnable, learned_row,
                       normal_bunsetsu, word_piece)
from .config import DEFAULT_RUNTIME_DIR

DEFAULT_LEARNING_PATH = DEFAULT_RUNTIME_DIR / "learning.jsonl"
USER_WORD_COST = 6000
COMPACT_MIN_LINES = 5000  # DESIGN「定数」


@dataclass(frozen=True)
class Confirmation:
    reading: str
    surface: str
    timestamp: float  # shown in the management window
    cost: int
    lid: int
    rid: int
    user_word: bool = False
    symbol: bool = False  # a symbol from its reading: promotes it in candidates only
    prev: str | None = None
    choice: bool = False  # written by a version that records the user's choices only
    word: bool = False  # False for interval choices, including older rows without the flag.
    over: str | None = None  # a word row's kana: the spelling it replaced, in every context

    def used(self) -> bool:
        """False for an older row that may be a plain commit of the engine's pick."""
        return self.choice or self.user_word or self.symbol


@dataclass(frozen=True)
class Suppression:
    reading: str
    surface: str
    timestamp: float
    type: str = "suppress"


def _event(data: dict, cls):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


def _number(value, kind=(int, float)) -> bool:
    return isinstance(value, kind) and not isinstance(value, bool) and value >= 0


def parse_line(raw: bytes):
    """One history line as an event, or None when it is not JSON with the
    needed fields in their types (a hand edit must not stop conversion)."""
    try:
        data = json.loads(raw.decode("utf-8"))
        kind = data.get("type", "confirm")
        if kind == "confirm":
            row = _event(data, Confirmation)
            ids = _number(row.cost, int) and _number(row.lid, int) and _number(row.rid, int)
        elif kind == "suppress":
            row, ids = _event(data, Suppression), True
        else:
            return None
    except (ValueError, TypeError, AttributeError):  # UnicodeError is a ValueError
        return None
    if not (ids and isinstance(row.reading, str) and row.reading
            and isinstance(row.surface, str) and row.surface and _number(row.timestamp)):
        return None
    if kind == "confirm" and not (isinstance(row.prev, str) and row.prev):
        row = replace(row, prev=None)
    if kind == "confirm" and not (row.word and isinstance(row.over, str) and row.over):
        row = replace(row, over=None)
    return row


def kana_spelling(reading: str, surface: str) -> bool:
    return surface in (reading, katakana(reading))


class LearningView:
    """What a conversion reads: the history at one revision.

    A conversion uses one view, including its lazy candidates, so another
    session's commit cannot change a candidate list while it is shown.
    """

    def __init__(self, index: tuple, revision: int):
        # _index(): shared by the views of one revision
        (self._heads, self._recent, self._entries, self._arc_prefixes,
         self._prefixes, self._symbols, self._kana) = index
        self.revision = revision

    def head(self, reading: str, prev: Bunsetsu | None = None, *, repeat: bool = False,
             zenz: str | None = None) -> Confirmation | None:
        """The learned spelling for a reading, across both types of choice.

        zenz: the surface the LM wrote for this interval, if it did. A choice
        made in another context does not override it; None then keeps it."""
        picks = (self._head(reading, prev, repeat, zenz, word) for word in (False, True))
        pick = max((p for p in picks if p is not None), key=lambda p: p[:2], default=None)
        return pick[2] if pick is not None else None

    def _head(self, reading, prev, repeat, zenz, word):
        # Priority, then append order, so competing choices survive a clock change.
        last, pairs, contexts = self._heads[word]
        if reading not in last:
            return None
        if prev is not None and repeat and prev.reading == reading:
            row = pairs.get((reading, prev.surface))
            if row is not None:
                return (3, *row)
        context = contexts.get((reading, prev.surface)) if prev is not None else None
        if context is not None:
            position, surface = context
            return 2, position, pairs[reading, surface][1]
        row = pairs.get((reading, zenz)) if zenz is not None else last[reading]
        return (int(zenz is not None), *row) if row is not None else None

    def preferred(self, base: Candidate, lex: MozcLex, prev: Bunsetsu | None, *,
                  repeat: bool = False, evidence: ZenzEvidence | None = None) -> Candidate | None:
        """Compare interval choices with the choices on the dictionary path."""
        interval = self._head(base.reading, prev, repeat,
                              base.surface if evidence is not None else None, False)
        best_word = (-1, -1)
        words = list(base.words)
        left = (prev.last_word or prev) if prev is not None else None
        for i, piece in enumerate(words):
            if not word_piece(piece, lex):
                if piece.learned:
                    left = Bunsetsu(piece.reading, piece.surface)
                continue
            supported = evidence is not None and i < evidence.reviewed_words
            pick = self._head(piece.reading, left,
                              repeat and i == 0 and prev is not None and prev.reading == base.reading,
                              piece.surface if supported else None, True)
            if pick is not None and pick[2].lid < lex.pos_size and pick[2].rid < lex.pos_size:
                priority, position, row = pick
                best_word = max(best_word, (priority, position))
                if row.surface != piece.surface:
                    words[i] = piece = replace(piece, surface=row.surface, lid=row.lid,
                                               rid=row.rid, cost=row.cost)
            # A word once put back into kana stays kana, whoever chose its spelling.
            kana = self._kana.get((piece.reading, piece.surface))
            if kana is not None:
                best_word = max(best_word, (1, kana[0]))
                words[i] = piece = replace(piece, surface=kana[1])
            left = Bunsetsu(piece.reading, piece.surface)
        if interval is not None and interval[:2] > best_word:
            row = interval[2]
            return base if row.surface == base.surface and words else learned_row(row)
        if tuple(words) != base.words:
            return from_words(tuple(words), lex, base.score)
        return base if best_word[0] >= 0 else None

    def symbol(self, reading: str) -> str | None:
        """The symbol last chosen from this reading, if any."""
        return self._symbols.get(reading)

    def has_prefix(self, reading: str) -> bool:
        return reading in self._prefixes

    def learned(self):
        """The latest confirmation of every learned pair (prediction's history),
        the most recent first."""
        return iter(self._recent)

    def spans(self, tokens: list[dict], start: int, lex: MozcLex, plan: Plan | None = None):
        """Virtual whole-bunsetsu arcs; original entries and costs stay intact.

        The learned readings are separate from MAX_WORD_MORA-limited Mozc traversal,
        so long confirmed unknown words also remain available. The chords of
        one press alternate, as in every other traversal (alternation.py).
        """
        if not self._entries:
            return
        for pos, reading, _ in (plan or Plan(tokens)).walk(tokens, start, self._arc_prefixes.__contains__):
            for row in self._entries.get(reading, ()):
                if row.lid < lex.pos_size and row.rid < lex.pos_size:
                    yield pos, Entry(row.surface, reading, row.lid, row.rid, row.cost)


def _index(rows: list[tuple[int, Confirmation]], contexts: list[tuple[int, Confirmation]],
           kana: list[tuple[int, Confirmation]]) -> tuple:
    """From the live rows (one per pair, oldest first): reading -> the latest
    row; the rows, the most recent first; reading -> those of its pairs; every
    prefix of a learned reading; reading -> the symbol chosen last;
    (reading, spelling) -> its kana. Symbol rows are only in the symbol index.
    Context rows are also oldest first."""
    symbols: dict[str, str] = {}
    recent: dict[tuple[str, str], Confirmation] = {}
    ordinary = []
    for position, row in reversed(rows):
        if row.symbol:
            symbols.setdefault(row.reading, row.surface)
            continue
        recent.setdefault((row.reading, row.surface), row)
        ordinary.append((position, row))
    entries: dict[str, list[Confirmation]] = {}
    for _, row in ordinary:
        if not row.word:
            entries.setdefault(row.reading, []).append(row)
    arc_prefixes = {r[:i] for r in entries for i in range(1, len(r) + 1)}
    prefixes = {r[:i] for r, _ in recent for i in range(1, len(r) + 1)}
    heads = {}
    for unit in (False, True):
        last = {}
        pairs = {}
        for position, row in ordinary:
            if row.word == unit:
                last.setdefault(row.reading, (position, row))
                pairs.setdefault((row.reading, row.surface), (position, row))
        winners = {(row.reading, row.prev): (position, row.surface) for position, row in contexts
                   if row.word == unit}
        heads[unit] = (last, pairs, winners)
    kana_index = {(row.reading, row.over): (position, row.surface) for position, row in kana}
    return heads, tuple(recent.values()), entries, arc_prefixes, prefixes, symbols, kana_index


class LearningStore:
    """The history of one file; snapshot() gives conversions a frozen view."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.revision = 0
        self.lines = 0  # lines of the file, valid or not
        self.skipped = 0  # lines that were not JSON with the needed fields
        # (reading, surface, word) -> the latest such confirmation, oldest first
        self._rows: dict[tuple[str, str, bool], tuple[int, Confirmation]] = {}
        # Pair -> left surface -> latest confirmation in that context.
        self._contexts: dict[tuple[str, str, bool], dict[str, tuple[int, Confirmation]]] = {}
        # (reading, spelling) -> the latest row that put it back into kana (Confirmation.over),
        # until that spelling is chosen again or the kana is forgotten.
        self._kana: dict[tuple[str, str], tuple[int, Confirmation]] = {}
        self._index: tuple | None = None  # built when a view needs it
        self.sync()

    def _changed(self) -> None:
        self.revision += 1
        self._index = None

    def _apply(self, event, position: int) -> None:
        key = (event.reading, event.surface)
        if isinstance(event, Confirmation):
            if not event.used():
                return
            if not event.symbol:
                self._kana.pop(key, None)
                if event.over:
                    self._kana[event.reading, event.over] = (position, event)
            key = (*key, event.word)
            previous = self._rows.pop(key, None)
            if previous is not None and previous[1].symbol != event.symbol:
                self._contexts.pop(key, None)
            self._rows[key] = (position, event)
            if not event.symbol and event.prev:
                self._contexts.setdefault(key, {})[event.prev] = (position, event)
        else:
            for unit in (False, True):
                self._rows.pop((*key, unit), None)
                self._contexts.pop((*key, unit), None)
            for spelling, (_, row) in list(self._kana.items()):
                if (row.reading, row.surface) == key:
                    del self._kana[spelling]

    def _context_rows(self):
        return sorted(record for rows in self._contexts.values() for record in rows.values())

    @contextmanager
    def _lock(self):
        # Lock a stable sidecar, since compaction replaces the history inode.
        with self.path.with_name(self.path.name + ".lock").open("a+b") as lock:
            if os.name == "nt":
                import ctypes
                import msvcrt
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                # LOCKFILE_EXCLUSIVE_LOCK on the first byte; the zeroed buffer is the OVERLAPPED.
                # Waits until the other writer is done.
                if not kernel32.LockFileEx(ctypes.c_void_p(msvcrt.get_osfhandle(lock.fileno())),
                                           2, 0, 1, 0, ctypes.create_string_buffer(32)):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)  # waits until the other writer is done
            yield  # closing the file releases the lock

    # -- reading the file ----------------------------------------------------
    def _read(self) -> None:
        """The whole file, under the lock."""
        self._rows.clear()
        self._contexts.clear()
        self._kana.clear()
        self.lines = self.skipped = 0
        self._changed()
        data =self.path.read_bytes().removeprefix(codecs.BOM_UTF8)  # an editor's BOM
        for raw in data.split(b"\n"):
            if not raw.strip():
                continue
            self.lines += 1
            event = parse_line(raw)
            if event is None:
                self.skipped += 1
            else:
                self._apply(event, self.lines)

    def sync(self) -> None:
        """Read the file again: at the start, and when another program wrote it (reload_data)."""
        try:
            if self.path.exists():
                with self._lock():
                    self._read()
            elif self._rows:
                self._rows.clear()
                self._contexts.clear()
                self._kana.clear()
                self.lines = self.skipped = 0
                self._changed()
        except OSError as exc:
            print(f"learning history not read ({type(exc).__name__})", file=sys.stderr, flush=True)

    def records(self) -> list[Confirmation]:
        """One surviving confirmation per pair, oldest first."""
        latest = {}
        for _, row in self._rows.values():
            key = (row.reading, row.surface)
            latest.pop(key, None)
            latest[key] = row
        return list(latest.values())

    def has_pair(self, reading: str, surface: str) -> bool:
        return (reading, surface, False) in self._rows or (reading, surface, True) in self._rows

    # -- what conversions read -------------------------------------------------
    def snapshot(self) -> LearningView | None:
        if not self._rows:
            return None
        if self._index is None:
            self._index = _index(list(self._rows.values()), self._context_rows(),
                                 list(self._kana.values()))
        return LearningView(self._index, self.revision)

    # -- writing -------------------------------------------------------------
    @contextmanager
    def _writing(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock():
            yield

    def _write_failed(self, exc: OSError) -> None:
        print(f"learning history not written ({type(exc).__name__})",
              file=sys.stderr, flush=True)

    def confirm(self, selections: list[Candidate], lex: MozcLex, *,
                prev: Bunsetsu | None = None, repeat: bool = False,
                chosen: list[bool] | None = None,
                shown: list[Candidate | None] | None = None) -> None:
        """Record the committed selections that the user chose (chosen[i];
        default all). Compare their paths with shown[i] when available. All
        selections still give their right neighbor its left context."""
        if chosen is None:
            chosen = [True] * len(selections)
        if not any(wanted and (learnable(c) or (c.kind == "symbol" and c.reading))
                   for c, wanted in zip(selections, chosen)):
            return
        if shown is None:
            shown = [None] * len(selections)
        now = time.time()
        try:
            with self._writing():
                rows = []
                for c, wanted, baseline in zip(selections, chosen, shown):
                    current = normal_bunsetsu(c, lex)
                    if wanted and current is not None:
                        context = None if repeat and prev is not None and (
                            prev.reading == current.reading) else prev
                        words = self._word_choices(c, baseline, lex, now, context)
                        if words is None:
                            words = self._kana_word(c, baseline, lex, now, context)
                        if words is None:
                            left = context.surface if context is not None else None
                            rows.append(self._confirmation(c, lex, now, left))
                        else:
                            rows.extend(words)
                    elif wanted and c.kind == "symbol" and c.reading:
                        rows.append(Confirmation(c.reading, c.surface, now,
                                                 0, lex.base_pos(c.lid), lex.base_pos(c.rid),
                                                 symbol=True, choice=True))
                    prev = current
                if rows:
                    self._append(rows)
        except OSError as exc:
            self._write_failed(exc)

    def _word_choices(self, c: Candidate, shown: Candidate | None, lex: MozcLex,
                      now: float, prev: Bunsetsu | None) -> list[Confirmation] | None:
        if shown is None or not c.words or [p.end - p.start for p in c.words] != [
                p.end - p.start for p in shown.words]:
            return None
        left = (prev.last_word or prev) if prev is not None else None
        rows = []
        for piece, before in zip(c.words, shown.words):
            changed = (piece.reading, piece.surface) != (before.reading, before.surface)
            if changed and not word_piece(before, lex):
                return None
            if word_piece(piece, lex):
                if changed:
                    kana = piece.reading == before.reading and kana_spelling(
                        piece.reading, piece.surface) and not kana_spelling(before.reading, before.surface)
                    rows.append(_word_row(piece, lex, now, left, before.surface if kana else None))
                left = Bunsetsu(piece.reading, piece.surface)
            elif changed:
                return None
            elif piece.learned:
                left = Bunsetsu(piece.reading, piece.surface)
        return rows

    def _kana_word(self, c: Candidate, shown: Candidate | None, lex: MozcLex,
                   now: float, prev: Bunsetsu | None) -> list[Confirmation] | None:
        """A kana row chosen for a clause whose one content word was shown in
        another spelling (結構だ → けっこうだ): that word, put back into kana.
        The kana row has no dictionary path, so _word_choices cannot see it."""
        if c.kind != "kana" or shown is None or shown.reading != c.reading:
            return None
        content = [i for i, p in enumerate(shown.words) if word_piece(p, lex)]
        if len(content) != 1:
            return None
        i = content[0]
        word = shown.words[i]
        if kana_spelling(word.reading, word.surface):
            return None
        for kana in (word.reading, katakana(word.reading)):
            if c.surface == "".join(kana if j == i else p.surface for j, p in enumerate(shown.words)):
                left = (prev.last_word or prev) if prev is not None else None
                for p in shown.words[:i]:
                    if p.learned:
                        left = Bunsetsu(p.reading, p.surface)
                return [_word_row(replace(word, surface=kana), lex, now, left, word.surface)]
        return None

    def _confirmation(self, c: Candidate, lex: MozcLex, now: float,
                      prev: str | None) -> Confirmation:
        cost, lid, rid = c.word_cost, c.lid, c.rid
        learned = self._rows.get((c.reading, c.surface, False))
        user_word = learned is not None and learned[1].user_word
        if c.kind == "kana":
            existing = [e for e in lex.by_reading.get(c.reading, ()) if e.surface == c.surface]
            if existing:
                e = min(existing, key=lambda e: e.cost)
                cost, lid, rid = e.cost, e.lid, e.rid
            else:
                user_word = True
                cost, lid, rid = USER_WORD_COST, pos_ids().noun, pos_ids().noun
        # Numeral connection IDs are local to the loaded lexicon.
        return Confirmation(c.reading, c.surface, now, cost, lex.base_pos(lid),
                            lex.base_pos(rid), user_word, prev=prev, choice=True)

    def suppress(self, reading: str, surface: str) -> bool:
        """Forget a learned pair; False when it is not learned (nothing written)."""
        return self.suppress_pairs([(reading, surface)])

    def suppress_pairs(self, pairs) -> bool:
        try:
            with self._writing():
                now = time.time()
                rows = [Suppression(r, s, now) for r, s in dict.fromkeys(pairs)
                        if self.has_pair(r, s)]
                if not rows:
                    return False
                self._append(rows)
        except OSError as exc:
            self._write_failed(exc)
            return False
        return True

    def _append(self, rows) -> None:
        """Write rows and publish the new index, under the writer lock."""
        with self.path.open("a+b") as stream:
            # An edited file or a failed append may have left an unterminated row.
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b"\n":
                    stream.write(b"\n")
            stream.write(_encode(rows))
            stream.flush()
        for row in rows:
            self.lines += 1
            self._apply(row, self.lines)
        self._changed()

    # -- compaction (engine start) -------------------------------------------
    def compact_if_needed(self, *, min_lines: int = COMPACT_MIN_LINES) -> tuple[int, int] | None:
        """Compact when more than half the rows can be dropped."""
        if not self.path.exists():
            return None
        with self._lock():
            self._read()
            live = dict(self._rows.values())
            live.update(self._context_rows())
            live.update(self._kana.values())
            if self.lines <= 2 * len(live) or self.lines <= min_lines:
                return None
            before = self.lines
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_bytes(_encode(live[i] for i in sorted(live)))
            os.replace(tmp, self.path)
            self._read()
            return before, len(live)


def _word_row(piece, lex: MozcLex, now: float, left: Bunsetsu | None,
              over: str | None) -> Confirmation:
    return Confirmation(piece.reading, piece.surface, now, piece.cost,
                        lex.base_pos(piece.lid), lex.base_pos(piece.rid),
                        prev=left.surface if left is not None else None,
                        choice=True, word=True, over=over)


def _encode(rows) -> bytes:
    lines = []
    for row in rows:
        data = asdict(row)
        if isinstance(row, Confirmation) and row.prev is None:
            del data["prev"]
        if isinstance(row, Confirmation) and not row.word:
            del data["word"]
        if isinstance(row, Confirmation) and row.over is None:
            del data["over"]
        lines.append(json.dumps(data, ensure_ascii=False) + "\n")
    return "".join(lines).encode("utf-8")
