"""Resident LM pipeline: the IME never hangs on a slow LM. A fake model, no torch.

A conversion waits for the LM's picks. The deadline (DEADLINE_MS) only detects
a fault: it is logged and falls back to the dictionary-only conversion, the
same as converting without the LM.
"""
from __future__ import annotations

from contextlib import redirect_stderr
from dataclasses import replace
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

from yuragi.chord.fsm import AmbShift, Plain
from yuragi.chord.keys import KEYBOARDS, Chord
from yuragi.ime import keymap
from yuragi.ime.learning import Confirmation, LearningStore
from yuragi.ime.lm_async import DEADLINE_MS, ConnectionPipeline, Job, LmWorker
from yuragi.ime.zenz import ZenzConverter
from yuragi.ime.server import dispatch
from yuragi.ime.session import ImeSession, Literal
from yuragi.lattice.mozc_dict import Entry, MozcLex
from yuragi.lattice.table import load_table, reverse_table
from tests.support import Keys, ingest_plain, small_lex

# Up of an unclassified key: a no-op for every session state. Sent last to both
# sides so the subject has one request in which to resolve what is still pending.
TERMINAL = {"op": "up", "vk": 0x7B}
VK_SPACE, VK_RETURN = 0x20, 0x0D


class PickyModel:
    """Deterministic, context-dependent zenz stand-in that often overrides the 1-best."""

    def reading_nll(self, context, readings):
        return [sum(ord(ch) % 7 for ch in r) * 0.7 for r in readings]

    def candidate_nll(self, context, candidates):
        return [0.0] * len(candidates)

    def review(self, context, reading, draft, accepted, reachable, allow=()):
        # Wants the run to start in kana, except under some contexts.
        if len(context) % 3 == 2 or draft.startswith(reading[0]):
            return None
        return reading[0].encode(), False


class ManualWorker:
    """LmWorker's interface; the test decides when each wanted job completes."""

    def __init__(self, lex, model, delay=lambda index: 0, eager_prefetch=False):
        self.lex = lex
        self.template = ZenzConverter(model)
        self.delay = delay  # conversion index -> completes before the Nth later request
        self.eager_prefetch = eager_prefetch
        self.ready = True
        self.jobs: list[Job] = []
        self.countdown: dict[int, int] = {}
        self.conversions = 0
        self.clock = Clock()
        self.draining = False  # complete_all(): later conversions complete at once too
        self.faults = 0

    def fault(self):
        self.faults += 1

    def available(self):
        return self.ready

    def busy(self):
        """A job is queued or running (the worker drops cancelled ones)."""
        return any(not job.done.is_set() and not job.cancelled for job in self.jobs)

    def submit(self, job):
        self.jobs.append(job)
        if job.wanted:
            self._schedule(job)
        elif self.eager_prefetch:
            self.complete(job)

    def promote(self, job, deadline):
        job.wanted, job.deadline = True, deadline
        if not job.done.is_set():
            self._schedule(job)

    def cancel_owner(self, owner):
        for job in self.jobs:
            if job.owner is owner and not job.done.is_set():
                job.cancelled = True

    def _schedule(self, job):
        n = self.delay(self.conversions)
        self.conversions += 1
        if n == 0 or self.draining:
            self.complete(job)
        else:
            self.countdown[id(job)] = n

    def complete(self, job):
        if job.done.is_set():
            return
        if not job.cancelled:
            job.result = job.request.decode(
                self.lex, replace(self.template, last={}), cancelled=lambda: job.cancelled)
        job.completed_at = self.clock()
        job.done.set()

    def tick(self):
        """Called before each request."""
        for job in self.jobs:
            if id(job) in self.countdown:
                self.countdown[id(job)] -= 1
                if self.countdown[id(job)] == 0:
                    del self.countdown[id(job)]
                    self.complete(job)

    def complete_all(self):
        self.draining = True
        for job in self.jobs:
            if job.wanted:
                self.complete(job)
        self.countdown.clear()


def final_state(reply: dict) -> dict:
    return {k: v for k, v in reply.items() if k not in ("pending", "timer", "commit")}


def run_reference(new_session, events, model):
    sess = new_session()
    sess.lm = ZenzConverter(model) if model is not None else None
    commits = ""
    for event in events + [TERMINAL]:
        reply = dispatch(sess, dict(event))
        commits += reply["commit"]
    return commits, final_state(reply)


class Typist:
    """Timed key events for kana text on NICOLA-A (US VKs)."""

    def __init__(self):
        self.reverse = reverse_table(load_table())
        self.vk = KEYBOARDS["ansi101"].key_vk
        self.t = 0
        self.events: list[dict] = []

    def at(self, gap):
        self.t += gap
        return self.t

    def key(self, op, vk, gap=0, **extra):
        self.events.append({"op": op, "vk": vk, "t": self.at(gap), **extra})
        return self

    def tap(self, vk, gap=150, hold=30):
        return self.key("down", vk, gap).key("up", vk, hold)

    def kana(self, text, gap=150):
        for ch in text:
            token = self.reverse[ch]
            vk = self.vk(token["key"])
            if token["kind"] == "plain":
                self.tap(vk, gap)
            else:  # chord with the thumb: thumb 10 ms after, letter released first
                self.key("down", vk, gap).key("down", VK_SPACE, 10)
                self.key("up", vk, 30).key("up", VK_SPACE, 5)
        return self

    def space(self, gap=150, hold=40):
        return self.tap(VK_SPACE, gap, hold)

    def timeout(self, gap):
        self.events.append({"op": "timeout", "t": self.at(gap)})
        return self


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def learn(store, reading, surface, cost, own):
    """A learned word row at this learned cost (as a commit's adjustment leaves it)."""
    store._append([Confirmation(reading, surface, 1, cost, 1, 1, "word", own,
                                ((reading, surface, 1, 1, own),), choice=True)])


class LearnedContextTest(unittest.TestCase):
    def test_learned_number_width_applies_to_review_and_candidate_ranking(self):
        lex = small_lex("い 伊 100\nい 胃 200\nい 井 300\nい 意 400")
        with tempfile.TemporaryDirectory() as directory:
            learning = LearningStore(Path(directory) / "learning.jsonl")
            first = ImeSession(_lex=lex, _learning=learning)
            ingest_plain(first, "２い", literals="２")
            keys = Keys(first)
            keys.convert()
            keys.tap(0x79)  # F10
            self.assertEqual(keys.tap(VK_RETURN)["commit"], "2伊")

            # Only the displayed number makes the model prefer 意, then 井 over 胃.
            model = Mock()
            model.review.side_effect = lambda ctx, reading, draft, *args, **kw: (
                ("意".encode(), True) if ctx == "3" and draft != "意" else None)
            model.candidate_nll.side_effect = lambda ctx, rows: [
                0 if ctx == "3" and c.surface == "井" else 1 for c in rows]
            for digit in ("３", "3"):
                with self.subTest(digit=digit):
                    session = ImeSession(_lex=lex, _learning=learning, lm=ZenzConverter(model))
                    ingest_plain(session, digit + "い", literals=digit)
                    keys = Keys(session)
                    self.assertEqual(keys.convert()["composition"], "3意")
                    keys.tap(0x27)  # Right to い
                    rows = keys.tap(VK_SPACE)["candidates"]
                    self.assertLess(rows.index("井"), rows.index("胃"))

    def test_lm_context_matches_the_learned_display(self):
        for deferred in (False, True):
            with self.subTest(deferred=deferred), tempfile.TemporaryDirectory() as directory:
                lex = MozcLex({
                    "か": [Entry("科", "か", 1, 1, 100), Entry("課", "か", 1, 1, 300)],
                    "い": [Entry("胃", "い", 1, 1, 100)],
                    "ち": [Entry("地", "ち", 1, 1, 800)],
                }, {"か", "い", "ち"}, [0] * 4, 2)
                learning = LearningStore(Path(directory) / "learning.jsonl")
                learn(learning, "か", "課", 50, 300)
                session = ImeSession(_lex=lex, _learning=learning, _lm_context="本文", _table={
                    "keys": {"K": {"plain": "か"}, "I": {"left": "い", "right": "ち"}},
                })
                session.tokens = [Plain("K"), Literal("、"), AmbShift("I")]
                model = Mock()
                model.candidate_nll.side_effect = lambda context, rows: [0.0] * len(rows)
                model.reading_nll.side_effect = lambda context, readings: [
                    0 if context == "本文課、" and r == "ち" else 5 for r in readings]
                # The LM cannot write its fix for か, so the learned 課 is shown there.
                model.review.side_effect = lambda ctx, reading, draft, accepted, reachable, **_: (
                    ("存".encode(), True) if reading == "か" else None)
                events = Typist().space().events
                if deferred:
                    worker = ManualWorker(lex, model, delay=lambda _: 1)
                    pipe = ConnectionPipeline(session, worker, prefetch="off", clock=worker.clock)
                    for event in events:
                        reply = pipe.handle(event)
                    self.assertTrue(reply["pending"])
                    # A different session can update the file while inference is pending.
                    writer = LearningStore(learning.path)
                    learn(writer, "か", "科", 10, 100)
                    worker.complete_all()
                    reply = pipe.handle(TERMINAL)
                else:
                    session.lm = ZenzConverter(model)
                    for event in events:
                        reply = dispatch(session, event)
                self.assertTrue(reply["converted"])
                self.assertEqual((reply["composition"], model.review.call_args_list[-1].args[:2]),
                                 ("課、地", ("本文課、", "ち")))

    def test_ranked_page_keeps_heads_and_reverts_after_left_edit(self):
        surfaces = list("医井意衣胃位威異遺伊移維")
        lex = MozcLex({
            "か": [Entry("科", "か", 1, 1, 100), Entry("課", "か", 1, 1, 200)],
            "い": [Entry(text, "い", 1, 1, 100 + i) for i, text in enumerate(surfaces)]
                 + [Entry("偉", "い", 1, 1, 7000)],
        }, {"か", "い"}, [0] * 4, 2)
        with tempfile.TemporaryDirectory() as directory:
            learning = LearningStore(Path(directory) / "learning.jsonl")
            learn(learning, "い", "学", 50, 200)
            session = ImeSession(_lex=lex, _learning=learning, _lm_context="本文", _table={
                "keys": {"K": {"plain": "か"}, "I": {"plain": "い"}},
            })
            session.tokens = [Plain("K"), Literal("、"), Plain("I")]
            model = Mock()
            model.review.side_effect = lambda ctx, reading, draft, accepted, reachable, **_: (
                ("偉".encode(), True) if reading == "い" and draft != "偉" else None)
            model.candidate_nll.side_effect = lambda ctx, rows: (
                [2, 2] + list(range(1, 3 - len(rows), -1)) if ctx == "本文科、"
                else [0] * len(rows))
            worker = ManualWorker(lex, model)
            pipe = ConnectionPipeline(session, worker, prefetch="off", clock=worker.clock)
            for event in Typist().space().events:
                pipe.handle(event)
            # The learned 学 is the cheapest row; the LM wrote 偉 over it.
            self.assertEqual([c.surface for c in model.candidate_nll.call_args.args[1]],
                             ["学"] + surfaces[:8])

            # Visit the right clause. The conversion's 偉 leads; eight ranked rows follow.
            for vk in (0x27, 0x27):  # Right twice
                pipe.handle({"op": "down", "vk": vk})
            for event in Typist().space().events:
                pipe.handle(event)
            self.assertEqual(session.candidates, ["偉"] + surfaces[1:8][::-1] + ["学"])
            pipe.handle({"op": "down", "vk": 0x22})  # PageDown
            remaining = surfaces[:1] + surfaces[8:]
            self.assertEqual(session.candidates[:len(remaining)], remaining)

            # Same POS, different text to the left. The old score expires: the
            # rows after the conversion's 偉 are in the dictionary's order.
            for vk in (0x25, 0x25):
                pipe.handle({"op": "down", "vk": vk})
            for event in Typist().space().events:
                pipe.handle(event)
            for vk in (ord("2"), 0x27, 0x27):
                pipe.handle({"op": "down", "vk": vk})
            self.assertEqual(session.composition, "課、医")  # PageDown selected 医
            for event in Typist().space().events:
                pipe.handle(event)
            self.assertEqual(session.candidates, ["偉", "学"] + surfaces[:7])
            self.assertEqual(model.candidate_nll.call_count, 1)


class DeadlineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = small_lex("""
きしゃ 帰社 2000
きしゃ 記者 1000
きしゃ 汽車 2000
きしゃ 貴社 2000
きしゃ 喜捨 2000
かいせい 改正 1000
かいせい 快晴 2000
う 鵜 1000""")

    def session(self):
        return ImeSession(_table=load_table(), _lex=self.lex)

    def pipeline(self, **kwargs):
        sess = self.session()
        worker = ManualWorker(self.lex, PickyModel(), delay=lambda i: 10 ** 6)
        clock = worker.clock
        return ConnectionPipeline(sess, worker, clock=clock, **kwargs), worker, clock

    def test_candidate_number_waits_for_conversion(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        keys = Typist().kana("きしゃ").space().space()  # the second Space opens the window
        for event in keys.events:
            reply = pipe.handle(event)
        self.assertEqual((reply["phase"], reply["pending"]), ("composing", True))
        digit = pipe.handle({"op": "down", "vk": ord("3"), "t": keys.t + 10})
        self.assertEqual((digit["eat"], digit["pending"], digit["commit"]), (True, True, ""))
        worker.complete(pipe.job)
        selected = pipe.handle(TERMINAL)
        self.assertEqual((selected["phase"], selected["cand_index"], selected["commit"]),
                         ("selecting", 2, ""))
        self.assertEqual(selected["composition"], selected["candidates"][2])

        # Releasing a number used as a command must leave the next stroke
        # waiting for its own timeout, even if that timeout is already due.
        next_key = pipe.handle({"op": "down", "vk": ord("K"), "t": keys.t + 20})
        released = pipe.handle({"op": "up", "vk": ord("3"), "t": next_key["timer"] + 1})
        self.assertNotIn("eat", released)
        self.assertEqual((released["composition"], released["timer"]), ("", next_key["timer"]))

    def test_poll_returns_toggle_for_the_key_after_a_deferred_commit(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        keys = Typist().kana("きしゃ").space()
        for event in keys.events:
            pipe.handle(event)
        requests = ((11, VK_RETURN, []), (12, 0xF0, ["shift"]), (13, VK_RETURN, []))
        for seq, vk, mods in requests:
            reply = pipe.handle({"op": "down", "vk": vk, "mods": mods, "seq": seq,
                                 "t": keys.t + seq})
            self.assertTrue(reply["eat_pending"])
            self.assertNotIn("global", reply)

        worker.complete(pipe.job)
        reply = pipe.handle({"op": "timeout", "t": keys.t + 20, "seq": 14})
        self.assertTrue(reply["commit"])
        self.assertNotIn("eat", reply)
        self.assertNotIn("global", reply)
        self.assertEqual(reply["resolved_keys"], [
            {"seq": 11, "eat": True},
            {"seq": 12, "eat": False, "global": "ime_toggle"},
            {"seq": 13, "eat": False},
        ])
        self.assertNotIn("resolved_keys", pipe.handle({"op": "timeout", "t": keys.t + 30}))

    def test_a_word_registration_key_waiting_for_the_lm_reports_the_converted_word(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        preset = keymap._read_preset("ms-ime")
        pipe.sess.keymap = keymap.Keymap(
            {**preset.bindings, ("converting", Chord.parse("Ctrl+T")): "open_word_register"},
            preset.unbound_input)
        keys = Typist().kana("きしゃ").space()
        for event in keys.events:
            pipe.handle(event)
        waiting = pipe.handle({"op": "down", "vk": 0x54, "mods": ["ctrl"], "seq": 7,
                               "t": keys.t + 10})
        self.assertTrue(waiting["eat_pending"])
        worker.complete(pipe.job)
        reply = pipe.handle({"op": "timeout", "t": keys.t + 20, "seq": 8})
        entry, = reply["resolved_keys"]
        self.assertEqual(entry["global"], "open_word_register")
        self.assertEqual((entry["word"], entry["reading"]), (reply["composition"], ""))

    def test_a_key_typed_after_a_lone_thumb_key_turned_the_ime_off_reaches_the_application(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        preset = keymap._read_preset("ms-ime")
        pipe.sess.keymap = keymap.Keymap(
            {**preset.bindings, ("converting", Chord.parse("無変換")): "ime_off"},
            preset.unbound_input)
        keys = Typist().kana("きしゃ").space().tap(0x1D).kana("う")
        for seq, event in enumerate(keys.events):
            reply = pipe.handle({**event, "seq": seq})
        self.assertTrue(reply["pending"])
        worker.complete(pipe.job)
        reply = pipe.handle({"op": "resolve", "t": keys.t + 20, "seq": seq + 1})
        self.assertEqual(reply.get("global"), "ime_off")
        self.assertTrue(reply["commit"])
        self.assertEqual(reply["composition"], "")
        self.assertFalse(reply["resolved_keys"][-1]["eat"])
        pipe.handle({"op": "reset", "t": keys.t + 30})
        for event in Typist().kana("う").events:
            reply = pipe.handle({**event, "t": event["t"] + keys.t + 40})
        self.assertEqual(reply["composition"], "う")

    def test_replay_pauses_at_next_conversion_and_resumes_in_order(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        keys = Typist().kana("きしゃ").key("down", VK_SPACE, 150)
        # Enter arrives before Space resolves, so Enter itself starts the LM job.
        keys.tap(VK_RETURN, gap=10).key("up", VK_SPACE, 10)
        keys.kana("かいせい").space()
        keys.tap(0x28).tap(VK_RETURN).kana("う")
        for event in keys.events:
            reply = pipe.handle(event)
            self.assertEqual(reply["commit"], "")

        first = pipe.job
        self.assertIsNotNone(first)
        worker.complete(first)
        reply = pipe.handle(TERMINAL)
        self.assertTrue(reply["pending"])
        first_commit = reply["commit"]
        self.assertTrue(first_commit)

        second = pipe.job
        self.assertIsNotNone(second)
        self.assertIsNot(second, first)
        self.assertTrue(pipe.queue)
        reply = pipe.handle(TERMINAL)
        self.assertTrue(reply["pending"])
        self.assertEqual(reply["commit"], "")

        worker.complete(second)
        reply = pipe.handle(TERMINAL)
        self.assertFalse(reply["pending"])
        self.assertTrue(reply["commit"])
        self.assertFalse(pipe.queue)
        self.assertEqual((first_commit + reply["commit"], final_state(reply)),
                         run_reference(self.session, keys.events, PickyModel()))
        self.assertEqual(pipe.handle(TERMINAL)["commit"], "")

    def test_the_key_that_starts_the_conversion_runs_when_it_finishes(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        keys = Typist().kana("きしゃ").key("down", VK_SPACE, 150)
        for event in keys.events:
            pipe.handle(event)
        # Enter while Space is held: Space converts first, and Enter waits for the LM.
        enter = pipe.handle({"op": "down", "vk": VK_RETURN, "t": keys.t + 10, "seq": 7})
        self.assertEqual((enter["pending"], enter["eat_pending"]), (True, True))
        worker.complete(pipe.job)
        reply = pipe.handle({"op": "timeout", "t": keys.t + 20, "seq": 8})
        self.assertEqual((reply["pending"], reply["phase"], reply["composition"]),
                         (False, "empty", ""))
        self.assertTrue(reply["commit"])
        self.assertEqual(reply["resolved_keys"], [{"seq": 7, "eat": True}])

    def test_the_current_keys_global_passes_through_the_pipeline(self):
        pipe, _, _ = self.pipeline(prefetch="off")
        reply = pipe.handle({"op": "down", "vk": 0xF0, "mods": ["shift"], "t": 0})
        self.assertEqual((reply["eat"], reply["global"]), (False, "ime_toggle"))

    def test_while_the_lm_loads_the_conversion_does_not_wait(self):
        pipe, worker, _ = self.pipeline(prefetch="off")
        worker.ready = False
        for event in Typist().kana("きしゃ").space().events:
            reply = pipe.handle(event)
        self.assertEqual((reply["pending"], reply["converted"]), (False, True))

    def test_disconnect_drops_pending_enter_before_and_after_completion(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                pipe, worker, clock = self.pipeline()
                for event in Typist().kana("きしゃ").space().events:
                    reply = pipe.handle(event)
                self.assertTrue(reply["pending"])
                old = pipe.job
                self.assertTrue(pipe.handle({"op": "down", "vk": VK_RETURN, "t": 1000})["pending"])
                if completed:
                    worker.complete(old)
                pipe.close()
                self.assertIsNone(pipe.job)
                self.assertFalse(pipe.queue)
                if not completed:
                    self.assertTrue(old.cancelled)
                    worker.complete(old)

                replacement = ConnectionPipeline(self.session(), worker, clock=clock)
                reply = replacement.handle(TERMINAL)
                self.assertEqual((reply["commit"], reply["composition"], reply["pending"]),
                                 ("", "", False))

    def test_result_deadline_uses_completion_time(self):
        for offset in (-0.001, 0, 0.001):
            with self.subTest(offset=offset):
                pipe, worker, clock = self.pipeline(prefetch="off")
                for event in Typist().kana("きしゃ").space().events:
                    reply = pipe.handle(event)
                self.assertTrue(reply["pending"])
                job = pipe.job
                clock.now = job.deadline + offset
                worker.complete(job)
                clock.now = job.deadline + 0.010
                with redirect_stderr(io.StringIO()) as log:
                    reply = pipe.handle(TERMINAL)
                self.assertFalse(reply["pending"])
                self.assertEqual("fault" in log.getvalue(), offset > 0)

    def test_reset_and_direct_switch_drop_pending_enter(self):
        for boundary in ({"op": "reset"}, {"op": "set_direct", "direct": True}):
            for completed in (False, True):
                self.assert_boundary_drops_pending_enter(boundary, completed)

    def assert_boundary_drops_pending_enter(self, boundary, completed):
        with self.subTest(boundary=boundary, completed=completed):
            pipe, worker, _ = self.pipeline()
            for event in Typist().kana("きしゃ").space().events:
                pipe.handle(event)
            old = pipe.job
            self.assertIsNotNone(old)
            self.assertTrue(pipe.handle({"op": "down", "vk": VK_RETURN, "t": 1000})["pending"])
            if completed:
                worker.complete(old)
            reply = pipe.handle(boundary)
            self.assertEqual(reply["commit"], "")
            self.assertFalse(reply["pending"])
            self.assertIsNone(pipe.spec)
            if not completed:
                self.assertTrue(old.cancelled)
                worker.complete(old)
            self.assertEqual(pipe.handle(TERMINAL)["commit"], "")

    def test_deadline_falls_back_to_viterbi(self):
        typist = Typist().kana("きしゃ").space()
        head = list(typist.events)
        tail = Typist()
        tail.t = typist.t
        tail.kana("かいせい", gap=20).tap(VK_RETURN)
        pipe, worker, clock = self.pipeline()
        commits = ""
        for event in head:
            commits += pipe.handle(dict(event))["commit"]
        self.assertTrue(pipe.sess._await is not None)
        job = pipe.job
        for event in tail.events[:3]:  # still pending: keys queue up
            reply = pipe.handle(dict(event))
            self.assertTrue(reply["pending"])
        clock.now += DEADLINE_MS / 1000
        log = io.StringIO()
        with redirect_stderr(log):
            for event in tail.events[3:] + [TERMINAL]:
                reply = pipe.handle(dict(event))
                commits += reply["commit"]
        self.assertTrue(job.cancelled)
        self.assertIn("fault", log.getvalue())  # detected, not silent
        self.assertEqual(worker.faults, 1)
        worker.complete_all()  # a late result changes nothing
        self.assertFalse(pipe.handle({"op": "timeout", "t": 0})["pending"])
        expected = run_reference(self.session, head + tail.events, None)
        self.assertEqual((commits, final_state(reply)), expected)
        self.assertNotEqual(expected, run_reference(self.session, head + tail.events,
                                                    PickyModel()))


class FaultyModel(PickyModel):
    """Does what `mode` says: "ok", "raise", or "block" (until `release` is set)."""

    def __init__(self):
        self.mode = "ok"
        self.release = threading.Event()

    def gate(self):
        if self.mode == "raise":
            raise RuntimeError("CUDA error")
        if self.mode == "block":
            self.release.wait(30)

    def reading_nll(self, context, readings):
        self.gate()
        return super().reading_nll(context, readings)

    def candidate_nll(self, context, candidates):
        self.gate()
        return super().candidate_nll(context, candidates)

    def review(self, context, reading, draft, accepted, reachable, allow=()):
        self.gate()
        return super().review(context, reading, draft, accepted, reachable, allow)


class FaultTest(unittest.TestCase):
    """An LM that keeps failing is given up: no conversion waits for it, nothing loads it again."""

    def setUp(self):
        self.lex = small_lex("きしゃ 帰社 2000\nきしゃ 記者 1000\nきしゃ 汽車 2000")
        self.model = FaultyModel()
        self.clock = Clock()
        self.disabled = []
        self.worker = LmWorker(lambda: ZenzConverter(self.model), self.lex, clock=self.clock,
                               on_disabled=lambda: self.disabled.append(None))
        self.addCleanup(self.stop)
        self.assertTrue(self.worker.wait_until_loaded())
        self.pipe = ConnectionPipeline(ImeSession(_table=load_table(), _lex=self.lex), self.worker,
                                       clock=self.clock, prefetch="off")
        self.typist = Typist()

    def stop(self):
        self.model.release.set()
        self.worker.stop()
        self.worker.thread.join(5)
        self.assertFalse(self.worker.thread.is_alive())

    def convert(self, mode):
        """Type, convert and commit one word; whether the conversion waited for the LM."""
        self.model.mode = mode
        self.typist.kana("きしゃ").space()
        events, self.typist.events = self.typist.events, []
        with redirect_stderr(io.StringIO()):
            for event in events:
                reply = self.pipe.handle(dict(event))
            waited = reply["pending"]
            if waited:
                if mode == "block":
                    self.clock.now += DEADLINE_MS / 1000
                else:
                    self.assertTrue(self.pipe.job.done.wait(5))
                self.assertFalse(self.pipe.handle(TERMINAL)["pending"])
            for event in self.typist.tap(VK_RETURN).events:
                self.pipe.handle(dict(event))
        self.typist.events = []
        return waited

    def test_a_stuck_lm_is_given_up_after_two_conversions(self):
        self.assertTrue(self.convert("block"))
        self.assertTrue(self.worker.available())
        self.assertTrue(self.convert("block"))  # behind the stuck one: its deadline comes too
        self.assertFalse(self.worker.available())
        self.assertFalse(self.convert("block"))  # no more waiting
        self.assertEqual(len(self.disabled), 1)

    def test_an_lm_that_raises_is_given_up_after_two_conversions(self):
        self.assertTrue(self.convert("raise"))
        self.assertTrue(self.convert("raise"))
        self.assertFalse(self.convert("raise"))
        self.assertEqual(len(self.disabled), 1)

    def test_faults_are_counted_in_a_row(self):
        for mode in ("raise", "ok", "raise", "ok"):
            self.assertTrue(self.convert(mode))
        self.assertTrue(self.worker.available())
        self.assertEqual(self.disabled, [])


if __name__ == "__main__":
    unittest.main()
