"""Conversion with zenz-v2.5, the way Zenzai uses it (Space only).

The engine uses it unless the setting lm_rescore turns it off. Nothing here
imports torch/transformers until a model is constructed, so a session without
it has no new dependency.

Per kana run (Zenzai: AzooKeyKanaKanjiConverter, all_zenzai and
ZenzCandidateEvaluator):
1. Choose a reading from the dictionary paths using their costs and the
   likelihood of the full prompt with left context. Its representative path
   becomes the draft.
2. zenz reads its prompt and the draft in one forward. Where the model's
   greedy next token first differs from the draft's, the draft is wrong from
   there: the constraint becomes the draft's bytes so far plus the model's
   token (or exactly the bytes so far, if the model's token is </s>). A
   constraint no dictionary path satisfies (decode_prefix) gives way to the
   model's next token, down to the draft's own token or GUESSES tokens; if
   none is left, the draft's token stands there and the review goes on. If no
   token differs, the draft passes.
3. The 1-best under that prefix constraint (decode_prefix) is the next draft,
   reviewed again, until a draft passes. Each constraint is longer than the
   last or the same one made exact, so this ends within the draft's byte
   length. The first review of every kana run always happens; further ones
   stop once the conversion's review budget (shared by its kana runs) has
   passed, or when the job is cancelled, and the latest draft stands. `steps`
   can cap the reviews per run.
   Inside a learned arc, the draft's token stands while the model's token
   leads it by less than the arc's allowance (CONVERSION「LM の余裕」).
Consecutive reviews reuse the KV cache of the prompt and of the token prefix
the new draft shares with the previous one.
The dictionary keeps the draft to paths for the chosen reading, and the
learned arcs take part as in every search. The converter can use the remaining
budget to score alternate dictionary surfaces.

Prompt (zenz-v2; Zenzai's ZenzPromptBuilder .v2, Docs/zenzai.md):
  U+EE00 <reading in katakana> [U+EE02 <left context, last 40 chars>] U+EE01
then the output. Spaces become U+3000 and newlines are dropped; prompt and
draft are tokenized separately; no <s> (tokenizer_config.json: add_bos_token
false). Reading selection scores the prompt through the output start marker.
Surface review keeps the selected reading fixed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import os
import statistics
import time
from typing import Protocol

from yuragi.lattice.decode import DecodeResult
from yuragi.lattice.mozc_dict import BOS_ID, MozcLex, left_id_after
from yuragi.lattice.token_viterbi import decode_prefix, decode_tokens, nbest_tokens

from .bunsetsu import Candidate, Segment, open_pieces, segments_from

DEFAULT_MODEL = "Miwa-Keita/zenz-v2.5-medium"
DEFAULT_ALPHA = 1.0
# Measured on Windows (zenz medium, 200 own items): k 8 or 16
# picks no better than 4, and 4 threads is the fastest CPU setting. The same
# defaults on a GPU: it changes the speed, not the picks.
DEFAULT_K = 4
DEFAULT_STEPS = None  # reviews per kana run: until the draft passes
# Reviews after a run's first stop this long after the conversion started, so
# that one more review and the remaining runs' first reviews stay within the
# LM deadline (lm_async.deadline_ms). A GPU (median 30 ms per conversion) does
# not reach it.
REVIEW_BUDGET_MS = 400
# The model's tokens tried at a position where the draft differs: its 1st
# to 5th. Not measured.
GUESSES = 5
DEFAULT_THREADS = 4  # torch CPU threads (fewer if the process has fewer CPUs)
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
CALIBRATION_LIMIT_MS = 200
COST_PER_NAT = 500  # Mozc cost scale: cost ~ -500 ln p
CONTEXT_CHARS = 200  # left context kept per connection (characters)
PROMPT_CONTEXT_CHARS = 40  # what the prompt takes of it (Zenzai's default)


def normalize(text: str) -> str:
    return text.replace(" ", "　").replace("\n", "")


def spell(surface: str) -> bytes:
    """A surface as the bytes zenz writes."""
    return normalize(surface).encode()


def prompt(context: str, reading: str) -> str:
    reading = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in reading)
    context = normalize(context)[-PROMPT_CONTEXT_CHARS:]
    return normalize("" + reading + ("" + context if context else "") + "")


class Reviewer(Protocol):
    def review(self, context: str, reading: str, draft: str, accepted: bytes,
               reachable, allow=()) -> tuple[bytes, bool] | None: ...

    def reading_nll(self, context: str, readings: list[str]) -> list[float]: ...

    def candidate_nll(self, context: str, candidates: tuple[Candidate, ...]) -> list[float]: ...

    def gaps(self, context: str, reading: str, surface: str) -> list[tuple[int, float]]: ...


def cuda_devices() -> tuple[str, ...]:
    """Enumerate the CUDA devices visible to this process in PyTorch's order."""
    import torch

    try:
        return tuple(f"cuda:{index}" for index in range(torch.cuda.device_count()))
    except (RuntimeError, OSError):
        return ()


def usable_cpus() -> int | None:
    """The CPUs this process may use (os.process_cpu_count is Python 3.13+)."""
    count = getattr(os, "process_cpu_count", os.cpu_count)
    return count()


class ZenzModel:
    def __init__(self, model: str = DEFAULT_MODEL, *, threads: int | None = DEFAULT_THREADS,
                 device: str = "cpu") -> None:
        import torch
        from transformers import AutoModelForCausalLM, GPT2Tokenizer

        if threads:
            # More threads than the CPUs this process may use only slows the work.
            torch.set_num_threads(max(1, min(threads, usable_cpus() or threads)))
        self.torch = torch
        # float32 on either device: the GPU changes the speed, not the picks.
        self.device = device
        # local_files_only: the IME never goes to the network (DESIGN「エンジン」);
        # the model is fetched at install (packaging/fetch_model.py).
        self.tok = GPT2Tokenizer.from_pretrained(model, local_files_only=True)
        self.model = AutoModelForCausalLM.from_pretrained(
            model, attn_implementation="eager", local_files_only=True).to(self.device).eval()
        # config.json's eos (2) is <s> in vocab.json; </s> is the tokenizer's.
        self.eos = self.tok.eos_token_id
        self.bytes = {i: bytes(self.tok.byte_decoder[c] for c in token)
                      for token, i in self.tok.get_vocab().items()}
        # text, KV cache, the model's GUESSES best next tokens and its logits, token count
        self._prompt: tuple[str, object, tuple[list[int], object], int] | None = None
        # The last reviewed draft's token ids and guesses under the current
        # prompt; the KV cache then holds the prompt and ids[:-1].
        self._draft: tuple[list[int], list[tuple[list[int], object]]] | None = None
        self._readings: dict[bytes, float] = {}

    def forget(self) -> None:
        """Drop the KV and reading caches (calibration times uncached work)."""
        self._prompt = None
        self._draft = None
        self._readings.clear()

    def _ids(self, rows: list[list[int]]):
        return self.torch.tensor(rows, device=self.device)

    def _prompt_state(self, text: str):
        """KV cache and best next tokens after the prompt (kept for the next review)."""
        if self._prompt is None or self._prompt[0] != text:
            ids = self.tok.encode(text, add_special_tokens=False)
            out = self.model(input_ids=self._ids([ids]), use_cache=True)
            row = out.logits[0, -1]
            self._prompt = (text, out.past_key_values,
                            (row.topk(GUESSES).indices.tolist(), row), len(ids))
            self._draft = None
        return self._prompt[1:]

    def reading_nll(self, context: str, readings: list[str]) -> list[float]:
        """Sum next-token NLLs (nats) through the end of each full prompt."""
        keys, todo = [], {}
        for reading in readings:
            text = prompt(context, reading)
            key = sha256(text.encode("utf-8")).digest()
            keys.append(key)
            if key not in self._readings:
                todo[key] = text
        if todo:
            seqs = [self.tok.encode(text, add_special_tokens=False) for text in todo.values()]
            width = max(map(len, seqs))
            # With causal attention, padding to the right cannot affect the prompt.
            ids = [seq + [self.eos] * (width - len(seq)) for seq in seqs]
            with self.torch.inference_mode():
                lp = self.torch.log_softmax(
                    self.model(input_ids=self._ids(ids), use_cache=False).logits.float(), -1)
                for row, (key, seq) in enumerate(zip(todo, seqs)):
                    self._readings[key] = -float(lp[row, list(range(len(seq) - 1)), seq[1:]].sum())
        result = [self._readings[key] for key in keys]
        while len(self._readings) > 4096:
            del self._readings[next(iter(self._readings))]
        return result

    def review(self, context: str, reading: str, draft: str, accepted: bytes,
               reachable=lambda prefix, exact: True, allow=()) -> tuple[bytes, bool] | None:
        """Zenzai's candidate evaluation: None if the draft passes, else
        (prefix constraint, exact), the first one reachable(prefix, exact).
        Differences inside the accepted constraint (the draft may tokenize it
        differently from the model) do not count. allow: (start, end, nats)
        byte ranges of the draft's learned arcs: a draft token starting in one
        stands while the model's token leads it by less than nats."""
        ids = self.tok.encode(normalize(draft), add_special_tokens=False)
        text = prompt(context, reading)
        with self.torch.inference_mode():
            ranked = self._guesses(text, ids)
            done = b""
            for token, (guesses, row) in zip(ids, ranked):
                if len(done) >= len(accepted):
                    nats = next((m for a, b, m in allow if a <= len(done) < b), 0)
                    own = float(row[token]) if nats else 0.0
                    for guess in guesses:
                        if guess == token or (nats and float(row[guess]) - own < nats):
                            break
                        fix = (done, True) if guess == self.eos else (done + self.bytes[guess], False)
                        if reachable(*fix):
                            return fix
                done += self.bytes[token]
        return None

    def gaps(self, context: str, reading: str, surface: str) -> list[tuple[int, float]]:
        """For each token of surface after its prompt: its byte offset, and how
        far its logit trails the model's best (CONVERSION「LM の余裕」)."""
        ids = self.tok.encode(normalize(surface), add_special_tokens=False)
        head = self.tok.encode(prompt(context, reading), add_special_tokens=False)
        with self.torch.inference_mode():
            logits = self.model(input_ids=self._ids([head + ids[:-1]]),
                                use_cache=False).logits[0, len(head) - 1:].float()
            out, at = [], 0
            for token, row in zip(ids, logits):
                out.append((at, float(row.max() - row[token])))
                at += len(self.bytes[token])
        return out

    def candidate_nll(self, context: str, candidates: tuple[Candidate, ...]) -> list[float]:
        """Score the continuation, including its EOS, under each reading's prompt."""
        encode = self.tok.encode
        prompts = [encode(prompt(context, c.reading), add_special_tokens=False)
                   for c in candidates]
        outputs = [encode(normalize(c.surface), add_special_tokens=False) + [self.eos]
                   for c in candidates]
        # The final EOS is a target only. Right padding cannot affect earlier logits.
        seqs = [prefix + output[:-1] for prefix, output in zip(prompts, outputs)]
        width = max(map(len, seqs))
        ids = [seq + [self.eos] * (width - len(seq)) for seq in seqs]
        with self.torch.inference_mode():
            logits = self.model(input_ids=self._ids(ids), use_cache=False).logits
            scores = []
            for row, (prefix, output) in enumerate(zip(prompts, outputs)):
                start = len(prefix) - 1
                predicted = logits[row, start:start + len(output)].float()
                targets = predicted[list(range(len(output))), output]
                scores.append((predicted.logsumexp(-1) - targets).sum())
            return self.torch.stack(scores).tolist()

    def _guesses(self, text: str, ids: list[int]) -> list[tuple[list[int], object]]:
        """The model's GUESSES best next tokens at each position of ids after
        the prompt text, with that position's logits.

        The guess at position i depends on ids[:i] only, so the guesses and KV
        of the prefix shared with the previous draft are kept."""
        past, first, size = self._prompt_state(text)
        keep, guesses = 0, [first]
        if self._draft is not None:
            old, old_guesses = self._draft
            lcp = 0
            for a, b in zip(old, ids):
                if a != b:
                    break
                lcp += 1
            keep = max(0, min(lcp, len(old) - 1, len(ids) - 1))
            guesses = old_guesses[:keep + 1]
        past.crop(size + keep)
        self._draft = None  # until the cache matches again
        if keep < len(ids) - 1:
            logits = self.model(input_ids=self._ids([ids[keep:-1]]), past_key_values=past,
                                use_cache=True).logits[0]
            guesses = guesses + list(zip(logits.topk(GUESSES, -1).indices.tolist(), logits))
        self._draft = ids, guesses
        return guesses


@dataclass
class ZenzConverter:
    """Pick, per kana run, a reading and then the dictionary path zenz writes."""
    model: Reviewer
    alpha: float = DEFAULT_ALPHA
    k: int = DEFAULT_K
    steps: int | None = DEFAULT_STEPS  # cap on reviews per kana run
    review_budget_ms: float = REVIEW_BUDGET_MS
    last: dict = field(default_factory=dict)  # stats of the most recent conversion
    rank_candidates: bool = True
    calibration_ms: float | None = None  # calibrate(); sets the engine's LM deadline

    def reading(self, context: str, best: DecodeResult, tokens: list[dict], lex: MozcLex,
                left_id: int, learning=None) -> DecodeResult:
        """Compare the cheapest path of each of the k cheapest readings, after the
        dictionary 1-best (which comes first among paths of its reading)."""
        nb, _ = nbest_tokens(tokens, lex, k=self.k, left_id=left_id, distinct="reading",
                             learning=learning)
        paths: dict[str, DecodeResult] = {}
        for d in [best] + nb:
            paths.setdefault(d.reading, d)
        if len(paths) < 2:
            return best
        nlls = self.model.reading_nll(context, list(paths))
        # min() keeps the earliest among the paths tied for lowest score.
        return min(zip(paths.values(), nlls),
                   key=lambda dn: (dn[0].score - best.score)
                   + self.alpha * COST_PER_NAT * dn[1])[0]

    def rescore(self, context: str, best: DecodeResult, tokens: list[dict], lex: MozcLex,
                left_id: int = BOS_ID, learning=None, *, until: float | None = None,
                cancelled=lambda: False) -> DecodeResult:
        """Review until the draft passes. Reviews after the first stop at
        `until` (perf_counter seconds; default: the budget from now) or on
        cancellation."""
        t0 = time.perf_counter()
        if until is None:
            until = t0 + self.review_budget_ms / 1000
        if cancelled():
            return best
        draft = self.reading(context, best, tokens, lex, left_id, learning)
        t1 = time.perf_counter()
        # zenz writes for this reading; its constraints must not move it.
        fixed = [{"kind": "plain", "kana": kana} for kana in draft.reading]
        found: dict[tuple[bytes, bool], DecodeResult | None] = {}

        def reachable(prefix: bytes, exact: bool) -> bool:
            if (prefix, exact) not in found:
                found[prefix, exact] = decode_prefix(fixed, lex, prefix, exact=exact, spell=spell,
                                                     learning=learning, left_id=left_id)
            return found[prefix, exact] is not None

        accepted, reviews, cut = b"", 0, 0
        while self.steps is None or reviews < self.steps:
            if cancelled() or (reviews and time.perf_counter() > until):
                cut = 1
                break
            reviews += 1
            allow = tuple((start, end, row.allowance())
                          for start, end, row in learned_ranges(draft.pieces))
            fix = self.model.review(context, draft.reading, draft.surface, accepted, reachable,
                                    allow=allow)
            if fix is None or not reachable(*fix):
                break
            accepted = fix[0]
            draft = found[fix]
        t2 = time.perf_counter()
        for key, value in (("reading_ms", (t1 - t0) * 1000), ("zenz_ms", (t2 - t1) * 1000),
                           ("runs", 1), ("reviews", reviews), ("cut", cut),
                           ("changed", draft.surface != best.surface)):
            self.last[key] = self.last.get(key, 0) + value
        return draft

    def measure(self, context: str, reading: str, surface: str, arcs) -> dict:
        """The allowance each learned arc of a committed run needs (nats, by
        row key): the most any token starting in it trails the model's best."""
        found = self.model.gaps(context, reading, surface)
        need: dict = {}
        for start, end, key in arcs:
            worst = max((g for at, g in found if start <= at < end), default=0.0)
            need[key] = max(need.get(key, 0.0), worst)
        return need

    def warm_up(self) -> None:
        self.model.review("", "あ", "あ", b"")


def learned_ranges(pieces):
    """(start, end, row) of a path's learned arcs: byte ranges of its spelling."""
    at = 0
    for p in pieces:
        size = len(spell(p.surface))
        if p.row is not None:
            yield at, at + size, p.row
        at += size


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
            conversion_picks([tokens], lex, None, CALIBRATION_CONTEXT, converter)
            times.append((time.perf_counter() - start) * 1000)
        passes.append(statistics.median(times))
    forget()
    converter.last = {}
    return min(passes)


@dataclass
class KanaRun:
    segments: list[Segment]
    word_starts: set[int]


def conversion_picks(parts: list[Segment | list[dict]], lex: MozcLex, learning, lm_context: str,
                     converter: ZenzConverter | None, cancelled=lambda: False, *,
                     left_id: int = BOS_ID, until: float | None = None) -> list[KanaRun] | None:
    """Decode and choose the displayed segments once, including for the LM prompt.

    Each run has absolute token offsets. None means the worker was cancelled.
    The learned arcs are opened into their words before the clauses are cut;
    words put back into kana (LearningView.kana) are shown in kana.
    """
    picks: list[KanaRun] = []
    text = ""
    if converter is not None and until is None:
        until = time.perf_counter() + converter.review_budget_ms / 1000
    offset = 0
    for part in parts:
        if isinstance(part, Segment):
            text += part.selected.surface
            left_id = left_id_after(part.selected.reading, lex)
            offset = part.end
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
        picks.append(KanaRun(segments, {offset + p.start for p in pieces if not p.literal}))
        offset += len(part)
    return picks
