"""Local confirmation history (CONVERSION「学習」, DESIGN「学習履歴のファイル」).
Never imported by the evaluation loaders.

The file is a JSONL log of the user's choices and suppressions
(forget_candidate, "forget"), read in order. Only a choice is recorded: a commit
of what the engine showed adds nothing, so it changes no later conversion.

A kana choice is written as rows of three kinds, each keyed by (kind, reading,
surface): a word (one changed content word), a span (a whole clause) and a
pair (the clause to its left and the chosen clause, as one row). Every row is
an arc of the lattice at its learned cost; the dictionary's arcs and costs
stay. Nothing overrides the conversion afterwards: a learned spelling wins
only where its cost (and the LM's allowance, ZenzModel.review) lets it.

The learned cost of a new row is its base (base_cost). On commit, each kana
run that got rows is converted again without the LM; while the result is not
what was committed, learned arcs the commit rejected are raised toward their
dictionary cost, else the new rows are lowered, at most LEARNED_EXTRA below
their base (LearningStore._adjust). Rows it changed are appended too.

A word put back into kana (its row's "over": the spelling shown) is a matter
of notation, not of which word: wherever that spelling is decided later, in
any context and even by the LM, the kana is shown instead, until the spelling
is chosen again or the kana is forgotten (LearningView.kana).

A symbol chosen from its reading (kind "symbol", symbol_readings.py) is
recorded too, marked "symbol": the one confirmed last leads that reading's
candidates (LearningView.symbol), and it is nothing else.

A digit run remembers one format per context (LearningView.number_format).
Neither the digits nor their spellings are words in the lattice or predictions.

Rows written before choices were told apart (no "choice") are not used and go
at the next compaction, except words learned from kana and symbols, which only
a choice produced.

This process appends its own rows and updates the index directly. A file that
changed otherwise (the management window forgot a pair) is read again from the
start when the window says so (the engine's reload_data). Compaction runs once
at engine start (compact_if_needed). A file that cannot be read leaves learning
empty, with a line on stderr, until it is read again.
"""
from __future__ import annotations

import codecs
from copy import copy
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
import json
import math
import os
from pathlib import Path
import sys
import time

from yuragi.lattice.alternation import Plan
from yuragi.lattice import mozc_dict
from yuragi.lattice.mozc_dict import Entry, MozcLex, pos_ids
from yuragi.lattice.token_viterbi import decode_prefix, decode_tokens
from yuragi.text import katakana
from .bunsetsu import Candidate, content, from_words, learnable, open_pieces, word_piece
from .config import DEFAULT_RUNTIME_DIR
from .zenz import learned_ranges

DEFAULT_LEARNING_PATH = DEFAULT_RUNTIME_DIR / "learning.jsonl"
USER_WORD_COST = 6000
COMPACT_MIN_LINES = 5000  # DESIGN「定数」
# The learned cost (CONVERSION「学習」, DESIGN「定数」).
LEARNED_BASE = 2000
LEARNED_PER_KANA = 2000
LEARNED_EXTRA = 2000  # how far below its base the adjustment may lower a row
LEARNED_MARGIN = 300  # by how much the committed path must win after an adjustment
LEARNED_ROUNDS = 12
ALLOW_SLACK = 1.0  # nats added to the LM allowance a commit measured

KINDS = ("word", "span", "pair", "number")

# reading, surface, LID, RID, dictionary cost
Part = tuple[str, str, int, int, int]


def base_cost(reading: str, own: int) -> int:
    """A new row's learned cost: cheaper for longer readings, never above its own."""
    return min(own, LEARNED_BASE + LEARNED_PER_KANA // max(1, len(reading)))


def default_allow(reading: str) -> float:
    """The LM allowance (nats) of a learned arc with no measured one."""
    n = len(reading)
    return math.log(n + 2 if n <= 4 else min(2 * n, 30))


def natural_cost(parts, lex: MozcLex) -> int:
    """The dictionary's cost of a sequence of words, without its two neighbors."""
    return (sum(p[4] for p in parts)
            + sum(lex.transition(a[3], b[2]) for a, b in zip(parts, parts[1:])))


@dataclass(frozen=True)
class Confirmation:
    reading: str
    surface: str
    timestamp: float  # shown in the management window
    cost: int  # the learned cost: the arc's
    lid: int
    rid: int
    kind: str = "span"
    own: int = 0  # the dictionary's cost of the words (natural_cost)
    parts: tuple[Part, ...] | None = None  # the words, in order; None: no dictionary path
    head: int | None = None  # a pair: the number of its parts in the left clause
    allow: float | None = None  # the LM allowance (nats) a commit measured
    user_word: bool = False
    symbol: bool = False  # a symbol from its reading: promotes it in candidates only
    choice: bool = False  # written by a version that records the user's choices only
    over: str | None = None  # a word row's kana: the spelling it replaced, in every context

    @property
    def key(self) -> tuple[str, str, str]:
        if self.kind == "number":
            return self.kind, self.reading, ""  # a new format replaces the previous one
        return self.kind, self.reading, self.surface

    def used(self) -> bool:
        """False for an older row that may be a plain commit of the engine's pick."""
        return self.choice or self.user_word or self.symbol

    def words(self) -> tuple[Part, ...]:
        """The words the arc opens into (a row without parts is one word)."""
        if self.parts is not None:
            return self.parts
        return ((self.reading, self.surface, self.lid, self.rid, self.own),)

    def right(self) -> tuple[str, str] | None:
        """A pair's right clause (reading, surface)."""
        if self.kind != "pair" or self.parts is None or self.head is None:
            return None
        rest = self.parts[self.head:]
        return "".join(p[0] for p in rest), "".join(p[1] for p in rest)

    def allowance(self) -> float:
        return max(default_allow(self.reading), self.allow or 0.0)

    def base(self) -> int:
        return base_cost(self.reading, self.own)


@dataclass(frozen=True)
class Suppression:
    reading: str
    surface: str
    timestamp: float
    type: str = "suppress"


@dataclass(frozen=True)
class Run:
    """A committed kana run (session._confirm): its lattice tokens, the POS to
    its left, the committed text and the LM's left context for it."""
    tokens: list
    left_id: int
    surface: str
    context: str = ""


@dataclass(frozen=True)
class Measure:
    """LM work after a commit (CONVERSION「LM の余裕」): the committed run as the
    LM reads it, and the learned arcs on its path as byte ranges of its spelling."""
    context: str
    reading: str
    surface: str
    arcs: tuple[tuple[int, int, tuple[str, str, str]], ...]


def _event(data: dict, cls):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


def _number(value, kind=(int, float)) -> bool:
    return isinstance(value, kind) and not isinstance(value, bool) and value >= 0


def _integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parts(value, reading: str, surface: str):
    """A row's parts as tuples; False when they are not words that spell the row."""
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        return False
    out = []
    for p in value:
        if not (isinstance(p, list) and len(p) == 5 and isinstance(p[0], str) and p[0]
                and isinstance(p[1], str) and p[1] and _number(p[2], int) and _number(p[3], int)
                and _integer(p[4])):
            return False
        out.append(tuple(p))
    if "".join(p[0] for p in out) != reading or "".join(p[1] for p in out) != surface:
        return False
    return tuple(out)


def parse_line(raw: bytes):
    """One history line as an event, or None when it is not JSON with the
    needed fields in their types (a hand edit must not stop conversion).

    Older rows: no kind is a word with "word": true, else a span; no own takes
    cost as the dictionary's and the base as the learned cost; prev is not read."""
    try:
        data = json.loads(raw.decode("utf-8"))
        event = data.get("type", "confirm")
        if event == "confirm":
            data = dict(data)
            if "kind" not in data:
                data["kind"] = "word" if data.get("word") is True else "span"
            data["parts"] = _parts(data.get("parts"), data.get("reading"), data.get("surface"))
            row = _event(data, Confirmation)
            ok = (row.kind in KINDS and row.parts is not False and _integer(row.cost)
                  and _number(row.lid, int) and _number(row.rid, int))
            if ok and "own" not in data:
                row = replace(row, own=row.cost, cost=base_cost(row.reading, row.cost)
                              if isinstance(row.reading, str) and row.reading else row.cost)
            ok = ok and _integer(row.own)
        elif event == "suppress":
            row, ok = _event(data, Suppression), True
        else:
            return None
    except (ValueError, TypeError, AttributeError):  # UnicodeError is a ValueError
        return None
    if not (ok and isinstance(row.reading, str) and row.reading
            and isinstance(row.surface, str) and row.surface and _number(row.timestamp)):
        return None
    if event == "confirm":
        if row.kind == "pair" and not (row.parts and _integer(row.head)
                                       and 0 < row.head < len(row.parts)):
            return None
        if row.kind != "pair" and row.head is not None:
            row = replace(row, head=None)
        if row.allow is not None and not _number(row.allow):
            row = replace(row, allow=None)
        if not (row.kind == "word" and isinstance(row.over, str) and row.over):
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
        (self._entries, self._arc_prefixes, self._recent, self._prefixes,
         self._symbols, self._kana, self._numbers) = index
        self.revision = revision
        self._extra: frozenset[str] = frozenset()

    def with_rows(self, rows) -> LearningView:
        """This view with some rows replaced or added (the commit's adjustment)."""
        view = copy(self)
        entries = dict(self._entries)
        for row in rows:
            entries[row.reading] = tuple(r for r in entries.get(row.reading, ())
                                         if r.key != row.key) + (row,)
        view._entries = entries
        view._extra = self._extra | {r.reading[:i] for r in rows
                                     for i in range(1, len(r.reading) + 1)}
        return view

    def _is_prefix(self, reading: str) -> bool:
        return reading in self._arc_prefixes or reading in self._extra

    def kana(self, c: Candidate, lex: MozcLex) -> Candidate:
        """c with each content word that was put back into kana (over) in kana."""
        if not self._kana or not c.words:
            return c
        words = list(c.words)
        for i, piece in enumerate(words):
            spelling = self._kana.get((piece.reading, piece.surface))
            if spelling is not None and content(lex.base_pos(piece.lid)):
                words[i] = replace(piece, surface=spelling)
        if words == list(c.words):
            return c
        return replace(from_words(tuple(words), lex, c.score), kind=c.kind)

    def symbol(self, reading: str) -> str | None:
        """The symbol last chosen from this reading, if any."""
        return self._symbols.get(reading)

    def number_format(self, context: str) -> str | None:
        return self._numbers.get(context)

    def has_prefix(self, reading: str) -> bool:
        return reading in self._prefixes

    def learned(self):
        """The latest word and span row of every learned (reading, surface)
        (prediction's history), the most recent first."""
        return iter(self._recent)

    def spans(self, tokens: list[dict], start: int, lex: MozcLex, plan: Plan | None = None):
        """(end, Entry, row) of the learned arcs from start; the dictionary's
        own entries and costs stay intact.

        The learned readings are separate from MAX_WORD_MORA-limited Mozc traversal,
        so long rows also remain available. The chords of one press alternate,
        as in every other traversal (alternation.py).
        """
        if not self._entries:
            return
        for pos, reading, _ in (plan or Plan(tokens)).walk(tokens, start, self._is_prefix):
            for row in self._entries.get(reading, ()):
                if row.lid < lex.pos_size and row.rid < lex.pos_size:
                    yield pos, Entry(row.surface, reading, row.lid, row.rid, row.cost), row


def _index(rows: list[tuple[int, Confirmation]], kana: list[tuple[int, Confirmation]]) -> tuple:
    """From the live rows (one per key, oldest first): reading -> its arcs;
    every prefix of an arc's reading; the word and span rows, the most recent
    first, one per (reading, surface); every prefix of their readings;
    reading -> the symbol chosen last; (reading, spelling) -> its kana;
    number context -> the last chosen format."""
    symbols: dict[str, str] = {}
    numbers: dict[str, str] = {}
    recent: dict[tuple[str, str], Confirmation] = {}
    entries: dict[str, tuple[Confirmation, ...]] = {}
    for _, row in reversed(rows):
        if row.kind == "number":
            numbers[row.reading] = row.surface
            continue
        if row.symbol:
            symbols.setdefault(row.reading, row.surface)
            continue
        entries[row.reading] = entries.get(row.reading, ()) + (row,)
        if row.kind != "pair":
            recent.setdefault((row.reading, row.surface), row)
    arc_prefixes = {r[:i] for r in entries for i in range(1, len(r) + 1)}
    prefixes = {r[:i] for r, _ in recent for i in range(1, len(r) + 1)}
    kana_index = {(row.reading, row.over): row.surface for _, row in kana}
    return entries, arc_prefixes, tuple(recent.values()), prefixes, symbols, kana_index, numbers


class LearningStore:
    """The history of one file; snapshot() gives conversions a frozen view."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.revision = 0
        self.lines = 0  # lines of the file, valid or not
        self.skipped = 0  # lines that were not JSON with the needed fields
        # Confirmation.key -> the latest such confirmation, oldest first
        self._rows: dict[tuple[str, str, str], tuple[int, Confirmation]] = {}
        # (reading, spelling) -> the latest row that put it back into kana (Confirmation.over),
        # until that spelling is chosen again or the kana is forgotten.
        self._kana: dict[tuple[str, str], tuple[int, Confirmation]] = {}
        self._index: tuple | None = None  # built when a view needs it
        self.sync()

    def _changed(self) -> None:
        self.revision += 1
        self._index = None

    def _apply(self, event, position: int) -> None:
        pair = (event.reading, event.surface)
        if isinstance(event, Confirmation):
            if not event.used():
                return
            if not event.symbol and event.kind == "word":
                self._kana.pop(pair, None)
                if event.over:
                    self._kana[event.reading, event.over] = (position, event)
            self._rows.pop(event.key, None)
            self._rows[event.key] = (position, event)
            return
        for key in [k for k, (_, row) in self._rows.items() if _forgets(row, pair)]:
            del self._rows[key]
        for spelling, (_, row) in list(self._kana.items()):
            if (row.reading, row.surface) == pair:
                del self._kana[spelling]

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
    def _clear(self) -> None:
        self._rows.clear()
        self._kana.clear()
        self.lines = self.skipped = 0
        self._changed()

    def _read(self) -> None:
        """The whole file, under the lock."""
        self._clear()
        data = self.path.read_bytes().removeprefix(codecs.BOM_UTF8)  # an editor's BOM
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
                self._clear()
        except OSError as exc:
            print(f"learning history not read ({type(exc).__name__})", file=sys.stderr, flush=True)

    def records(self) -> list[Confirmation]:
        """One surviving row per (reading, surface), oldest first."""
        latest = {}
        for _, row in self._rows.values():
            key = (row.reading, row.surface)
            latest.pop(key, None)
            latest[key] = row
        return list(latest.values())

    def has_pair(self, reading: str, surface: str) -> bool:
        """Whether forgetting (reading, surface) would remove a row."""
        return any(_forgets(row, (reading, surface)) for _, row in self._rows.values())

    def row(self, key: tuple[str, str, str]) -> Confirmation | None:
        found = self._rows.get(key)
        return found[1] if found is not None else None

    # -- what conversions read -------------------------------------------------
    def snapshot(self) -> LearningView | None:
        if not self._rows:
            return None
        return self._view()

    def _view(self) -> LearningView:
        if self._index is None:
            self._index = _index(list(self._rows.values()), list(self._kana.values()))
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

    def confirm(self, selections: list[Candidate], lex: MozcLex, *, chosen: list[bool],
                shown: list[Candidate | None], runs: list[Run],
                run_of: list[int | None], number_formats: dict[str, str]) -> list[Measure]:
        """Record the committed selections that the user chose (chosen[i]),
        comparing their paths with shown[i] when available.

        selections are the clauses of one input, in order: a clause also gives
        its right neighbor's pair row. runs[run_of[i]] is the kana run of
        selections[i], to adjust the rows by (none: they keep their base).
        Returns the LM work for the runs whose adjustment ended with the
        committed text (CONVERSION「LM の余裕」)."""
        if not number_formats and not any(
                wanted and (_learnable(c, lex) or (c.kind == "symbol" and c.reading))
                for c, wanted in zip(selections, chosen)):
            return []
        now = time.time()
        measures: list[Measure] = []
        try:
            with self._writing():
                rows: dict[tuple[str, str, str], Confirmation] = {}
                for context, style in number_formats.items():
                    row = Confirmation(context, style, now, 0, 0, 0, kind="number", choice=True)
                    rows[row.key] = row
                mine: dict[int, dict] = {}  # run -> the keys of the rows its clauses wrote
                by_word: dict[int, list] = {}  # run -> (clause, its word rows)
                for i, (c, wanted, baseline) in enumerate(zip(selections, chosen, shown)):
                    if not wanted:
                        continue
                    if c.kind == "symbol" and c.reading:
                        row = Confirmation(c.reading, c.surface, now, 0, lex.base_pos(c.lid),
                                           lex.base_pos(c.rid), symbol=True, choice=True)
                        rows[row.key] = row
                        continue
                    if not _learnable(c, lex):
                        continue
                    words = (self._word_choices(c, baseline, lex, now)
                             or self._kana_word(c, baseline, lex, now))
                    new = words or [self._span(c, lex, now)]
                    left = selections[i - 1] if i > 0 else None
                    if (left is not None and _learnable(left, lex)
                            and "predict" not in (left.kind, c.kind)):
                        new.append(self._pair(left, c, lex, now))
                    for row in new:
                        rows[row.key] = row
                    if run_of[i] is not None:
                        mine.setdefault(run_of[i], {}).update((row.key, None) for row in new)
                        if words:
                            by_word.setdefault(run_of[i], []).append((c, words))
                if not rows:
                    return []
                changed: dict[tuple[str, str, str], Confirmation] = {}
                for r, keys in mine.items():
                    run = runs[r]
                    start = {key: rows[key] for key in keys}
                    result = self._adjust(run, keys, rows, changed, lex)
                    if result is None and r in by_word:
                        # The changed words do not bring the text back (産 for 酸 in
                        # 酸円 gives 産園): the whole clauses in their place, from the base.
                        rows.update(start)
                        for c, words in by_word[r]:
                            for row in words:
                                if keys.pop(row.key, 0) is None:
                                    del rows[row.key]
                            row = self._span(c, lex, now)
                            rows[row.key] = row
                            keys[row.key] = None
                        result = self._adjust(run, keys, rows, changed, lex)
                    arcs = tuple((a, b, row.key) for a, b, row in
                                 learned_ranges(result.pieces)) if result is not None else ()
                    if arcs:
                        measures.append(Measure(run.context, result.reading, result.surface, arcs))
                self._append([*rows.values(), *changed.values()])
        except OSError as exc:
            self._write_failed(exc)
            return []
        return measures

    def _adjust(self, run: Run, keys: dict, rows: dict, changed: dict, lex: MozcLex):
        """Make the committed text win in its run by LEARNED_MARGIN (CONVERSION「コスト」);
        the winning path, or None when the costs cannot do it.

        keys: the new rows of this run's clauses, in rows; changed: other rows
        raised. Both are updated in place."""
        target = run.surface.encode()
        for round in range(LEARNED_ROUNDS + 1):
            view = self._view().with_rows([*rows.values(), *changed.values()])
            result = decode_tokens(run.tokens, lex, learning=view, left_id=run.left_id)
            if result.surface == run.surface:
                return result
            gold = decode_prefix(run.tokens, lex, target, exact=True, learning=view,
                                 left_id=run.left_id)
            if gold is None or round == LEARNED_ROUNDS:
                return None
            need = gold.score - result.score + LEARNED_MARGIN
            on_gold = _Path(open_pieces(gold.pieces))
            # The view's rows are the current ones.
            rejected = {p.row.key: p.row for p in result.pieces
                        if p.row is not None and p.row.cost < p.row.own
                        and not on_gold.has(p.start, p.end, p.surface)}
            if rejected:
                share = -(-need // len(rejected))
                for key, row in rejected.items():
                    # Rejected: nearer its dictionary cost, without the LM's allowance,
                    # and a kana spelling (over) no longer preferred.
                    raised = replace(row, cost=min(row.own, row.cost + share), allow=None,
                                     over=None)
                    (rows if key in rows else changed)[key] = raised
                continue
            # What the user chose in this run, whether or not the cheapest path
            # that writes the text goes through it (it may be one longer word).
            low = [key for key in keys if rows[key].cost > rows[key].base() - LEARNED_EXTRA]
            if not low:
                return None
            share = -(-need // len(low))
            for key in low:
                row = rows[key]
                rows[key] = replace(row, cost=max(row.base() - LEARNED_EXTRA, row.cost - share))

    def allow(self, key: tuple[str, str, str], need: float) -> None:
        """A measured LM allowance (CONVERSION「LM の余裕」): the row keeps the
        larger of its own and need + ALLOW_SLACK."""
        row = self.row(key)
        if row is None or need <= 0:
            return
        value = round(need + ALLOW_SLACK, 2)
        if row.allow is not None and row.allow >= value:
            return
        try:
            with self._writing():
                self._append([replace(row, allow=value)])
        except OSError as exc:
            self._write_failed(exc)

    def _word_choices(self, c: Candidate, shown: Candidate | None, lex: MozcLex,
                      now: float) -> list[Confirmation] | None:
        """The changed content words, when c and shown have the same word boundaries."""
        if shown is None or not c.words or [p.end - p.start for p in c.words] != [
                p.end - p.start for p in shown.words]:
            return None
        rows = []
        for piece, before in zip(c.words, shown.words):
            if (piece.reading, piece.surface) == (before.reading, before.surface):
                continue
            if not (word_piece(piece, lex) and word_piece(before, lex)):
                return None
            kana = piece.reading == before.reading and kana_spelling(
                piece.reading, piece.surface) and not kana_spelling(before.reading, before.surface)
            rows.append(self._word_row(piece, lex, now, before.surface if kana else None))
        return rows or None

    def _kana_word(self, c: Candidate, shown: Candidate | None, lex: MozcLex,
                   now: float) -> list[Confirmation] | None:
        """A kana row chosen for a clause whose one content word was shown in
        another spelling (結構だ → けっこうだ): that word, put back into kana.
        The kana row has no dictionary path, so _word_choices cannot see it."""
        if c.kind != "kana" or shown is None or shown.reading != c.reading:
            return None
        content_words = [i for i, p in enumerate(shown.words) if word_piece(p, lex)]
        if len(content_words) != 1:
            return None
        i = content_words[0]
        word = shown.words[i]
        if kana_spelling(word.reading, word.surface):
            return None
        for kana in (word.reading, katakana(word.reading)):
            if c.surface == "".join(kana if j == i else p.surface for j, p in enumerate(shown.words)):
                return [self._word_row(replace(word, surface=kana), lex, now, word.surface)]
        return None

    def _word_row(self, piece, lex: MozcLex, now: float, over: str | None) -> Confirmation:
        part = (piece.reading, piece.surface, lex.base_pos(piece.lid), lex.base_pos(piece.rid),
                piece.cost)
        return self._new(Confirmation(piece.reading, piece.surface, now, 0, part[2], part[3],
                                      "word", piece.cost, (part,), choice=True, over=over))

    def _span(self, c: Candidate, lex: MozcLex, now: float) -> Confirmation:
        parts = _parts_of(c, lex)
        if parts is not None:
            return self._new(Confirmation(c.reading, c.surface, now, 0, parts[0][2], parts[-1][3],
                                          "span", natural_cost(parts, lex), parts, choice=True))
        own, lid, rid, user_word = _own(c, lex)
        learned = self.row(("span", c.reading, c.surface))
        user_word = user_word or (learned is not None and learned.user_word)
        return self._new(Confirmation(c.reading, c.surface, now, 0, lid, rid, "span", own,
                                      user_word=user_word, choice=True))

    def _pair(self, left: Candidate, c: Candidate, lex: MozcLex, now: float) -> Confirmation:
        head = _parts_of(left, lex) or (_part(left, lex),)
        tail = _parts_of(c, lex) or (_part(c, lex),)
        parts = head + tail
        return self._new(Confirmation(left.reading + c.reading, left.surface + c.surface, now, 0,
                                      parts[0][2], parts[-1][3], "pair", natural_cost(parts, lex),
                                      parts, len(head), choice=True))

    def _new(self, row: Confirmation) -> Confirmation:
        """A row as written: at its base, keeping a measured allowance."""
        learned = self.row(row.key)
        return replace(row, cost=row.base(), allow=learned.allow if learned is not None else None)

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
            live.update(self._kana.values())
            if self.lines <= 2 * len(live) or self.lines <= min_lines:
                return None
            before = self.lines
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_bytes(_encode(live[i] for i in sorted(live)))
            os.replace(tmp, self.path)
            self._read()
            return before, len(live)


class _Path:
    """The word boundaries of a path, to find what it spells between two of them."""

    def __init__(self, pieces):
        self.at = [0]
        self.surface = [""]
        for p in pieces:
            self.at.append(p.end)
            self.surface.append(self.surface[-1] + p.surface)
        if pieces:
            self.at[0] = pieces[0].start

    def has(self, start: int, end: int, surface: str) -> bool:
        """Whether the path has a boundary at start and at end and spells surface between."""
        if start not in self.at or end not in self.at:
            return False
        i, j = self.at.index(start), self.at.index(end)
        return self.surface[j][len(self.surface[i]):] == surface


def _forgets(row: Confirmation, pair: tuple[str, str]) -> bool:
    """Whether suppressing pair removes row: a word or span row of that pair,
    a pair row whose whole or right clause is that pair."""
    if row.kind != "pair":
        return (row.reading, row.surface) == pair
    return (row.reading, row.surface) == pair or row.right() == pair


def _learnable(c: Candidate, lex: MozcLex) -> bool:
    """learnable, and not particles and auxiliaries only: a learned cost on
    one (で → デ) would change it wherever it is typed."""
    names = mozc_dict.pos_names()
    return learnable(c) and not (c.kind == "dictionary" and c.words and all(
        names.get(lex.base_pos(p.lid), ("",))[0] in ("助詞", "助動詞") for p in c.words))


def _parts_of(c: Candidate, lex: MozcLex) -> tuple[Part, ...] | None:
    """A clause's words as parts; None without a dictionary path."""
    if c.kind != "dictionary" or not c.words:
        return None
    return tuple((p.reading, p.surface, lex.base_pos(p.lid), lex.base_pos(p.rid), p.cost)
                 for p in c.words)


def _own(c: Candidate, lex: MozcLex) -> tuple[int, int, int, bool]:
    """Own cost, LID, RID and whether it is a user word, of a clause without a
    dictionary path: a prediction's row, or a kana spelling (its dictionary
    entry, else a user word)."""
    if c.kind != "kana":
        return c.word_cost or 0, lex.base_pos(c.lid), lex.base_pos(c.rid), False
    existing = [e for e in lex.by_reading.get(c.reading, ()) if e.surface == c.surface]
    if existing:
        e = min(existing, key=lambda e: e.cost)
        return e.cost, lex.base_pos(e.lid), lex.base_pos(e.rid), False
    return USER_WORD_COST, pos_ids().noun, pos_ids().noun, True


def _part(c: Candidate, lex: MozcLex) -> Part:
    own, lid, rid, _ = _own(c, lex)
    return c.reading, c.surface, lid, rid, own


_DEFAULTS = {"parts": None, "head": None, "allow": None, "user_word": False,
             "symbol": False, "over": None}


def _encode(rows) -> bytes:
    lines = []
    for row in rows:
        data = asdict(row)
        if isinstance(row, Confirmation):
            for name, default in _DEFAULTS.items():
                if data[name] == default:
                    del data[name]
            if data.get("parts") is not None:
                data["parts"] = [list(p) for p in data["parts"]]
        lines.append(json.dumps(data, ensure_ascii=False) + "\n")
    return "".join(lines).encode("utf-8")
