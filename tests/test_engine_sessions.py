"""The engine's sessions, in process (DESIGN「エンジン」).

One engine serves every TIP connection: the dictionary, the face table, the
learning history and the word list are loaded once and shared; each sid has
its own session (chord FSM, composition, input mode, left context) and, with
the LM, its own pipeline.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from yuragi.engine import Engine, argument_parser, encode_line
from yuragi.chord.keys import DEFAULT_KEYBOARD, KEYBOARDS, VK_OEM_102, Chord
from yuragi.ime import config, server
from yuragi.ime.keymap import load_keymap
from yuragi.ime.lm_async import LmWorker
from yuragi.ime.zenz import ZenzConverter
from yuragi.ime.session import ImeSession
from yuragi.lattice.mozc_dict import Entry, MozcLex
from yuragi.lattice.table import load_table
from tests import support  # noqa: F401 (Mozc の品詞名)

def loaded_session():
    # A has plain=う. A confirmation of the initially second row must change the best.
    lex = MozcLex({"う": [Entry("宇", "う", 1, 1, 100), Entry("卯", "う", 1, 1, 200)]},
                  {"う"}, [0] * 4, 2)
    session = ImeSession(_table=load_table(), _lex=lex)
    session.load()
    return session


class Channel:
    def __init__(self):
        self.warnings = []
        self.events = []

    def warning(self, code):
        if code not in self.warnings:
            self.warnings.append(code)

    def clear_warning(self, code):
        if code in self.warnings:
            self.warnings.remove(code)

    def send(self, message):
        self.events.append(message)


class EngineCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.seq = 0

    def engine(self, loaded=None, worker=None, argv=(), keyboard=DEFAULT_KEYBOARD):
        args = argument_parser().parse_args(["--data-dir", str(self.dir), *argv])
        engine = Engine(Channel(), args)
        engine.loaded = loaded or loaded_session()
        engine.keymap = engine.loaded.keymap
        engine.worker = worker
        engine.settings = engine.read_settings(args, config, server)
        engine.layouts = server.load_layouts(engine.settings, keyboard)
        return engine

    def open(self, engine, sid):
        engine.serve([json.dumps({"op": "open", "sid": sid}).encode()])

    def request(self, engine, sid, msg):
        self.seq += 1
        reply = engine.request({"sid": sid, "seq": self.seq, **msg})
        self.assertEqual((reply["sid"], reply["seq"]), (sid, self.seq))
        return reply

    def type_a(self, engine, sid, t=0):
        self.request(engine, sid, {"op": "down", "vk": 65, "t": t})
        return self.request(engine, sid, {"op": "up", "vk": 65, "t": t + 30})

    def write_keymap(self, *rows):
        (self.dir / "keymap.json").write_text(json.dumps({
            "version": 1, "use": "custom", "custom": {"base": "ms-ime", "overrides": rows},
        }), encoding="utf-8")


class KeyDispatchTest(EngineCase):
    def test_shift_caps_lock_keeps_pending_input(self):
        engine = self.engine()
        self.open(engine, 1)
        reply = self.request(engine, 1, {"op": "down", "vk": 65, "t": 100})
        self.assertEqual(reply["phase"], "empty")
        self.assertGreater(reply["timer"], 101)

        reply = self.request(engine, 1, {"op": "down", "vk": 0xF0, "t": 101, "mods": ["shift"]})
        self.assertIs(reply["eat"], True)
        self.assertEqual((reply["phase"], reply["composition"], reply["commit"]),
                         ("composing", "う", ""))
        self.assertNotIn("global", reply)

    def test_shift_caps_lock_without_input_requests_toggle(self):
        engine = self.engine()
        self.open(engine, 1)
        reply = self.request(engine, 1, {"op": "down", "vk": 0xF0, "mods": ["shift"]})
        self.assertIs(reply["eat"], False)
        self.assertEqual(reply["global"], "ime_toggle")
        self.assertEqual((reply["phase"], reply["commit"]), ("empty", ""))

    def test_a_global_toggle_takes_priority_over_composing_binding(self):
        self.write_keymap(["global", "Ctrl+Space", "ime_toggle"])
        engine = self.engine()
        engine.keymap = load_keymap(self.dir).compile()
        self.open(engine, 1)
        self.type_a(engine, 1)

        reply = self.request(engine, 1, {"op": "down", "vk": 32, "mods": ["ctrl"], "t": 100})
        self.assertIs(reply["eat"], False)
        self.assertEqual(reply["global"], "ime_toggle")
        self.assertEqual((reply["phase"], reply["composition"], reply["commit"]),
                         ("composing", "う", ""))
        code = DEFAULT_KEYBOARD.code(Chord.parse("Ctrl+Space"))
        table = engine.eat_table()
        self.assertIn({"code": code, "command": "ime_toggle"}, table["global"])
        self.assertNotIn(code, table["phases"]["composing"]["eat"])

    def test_a_key_sent_in_place_keeps_the_phase_rows_and_commits_first(self):
        # Ctrl+H stays 前字削除 while composing; Ctrl+Q, bound in no phase, commits and is sent.
        self.write_keymap(["global", "Ctrl+H", "send_backspace"], ["global", "Ctrl+Q", "send_up"])
        engine = self.engine()
        engine.keymap = load_keymap(self.dir).compile()
        table = engine.eat_table()
        back = DEFAULT_KEYBOARD.code(Chord.parse("Ctrl+H"))
        self.assertIn({"code": back, "command": "send_backspace"}, table["global"])
        self.assertIn(back, table["phases"]["composing"]["eat"])
        self.assertNotIn(back, table["phases"]["empty"]["eat"])  # the TIP sends it itself
        self.open(engine, 1)

        self.type_a(engine, 1)
        reply = self.request(engine, 1, {"op": "down", "vk": 0x48, "mods": ["ctrl"], "t": 100})
        self.assertEqual((reply["eat"], reply.get("global"), reply["composition"]), (True, None, ""))
        self.type_a(engine, 1, 200)
        reply = self.request(engine, 1, {"op": "down", "vk": 0x51, "mods": ["ctrl"], "t": 300})
        self.assertEqual((reply["eat"], reply["global"], reply["commit"], reply["phase"]),
                         (False, "send_up", "う", "empty"))

    def test_the_keyboard_of_windows_is_every_sessions_and_the_tables(self):
        # docs/JIS.md §2: the engine reads the setting once; sessions and the TIPs' table follow it.
        jis = KEYBOARDS["jis106"]
        engine = self.engine(keyboard=jis)
        self.open(engine, 1)
        self.request(engine, 1, {"op": "down", "vk": 0xBB, "t": 0})  # names no keyboard: ; of JIS
        reply = self.request(engine, 1, {"op": "up", "vk": 0xBB, "t": 30})
        self.assertEqual(reply["composition"], "ん")
        table = engine.eat_table()
        self.assertIn(VK_OEM_102, table["characters"])
        self.assertNotIn(VK_OEM_102, self.engine().eat_table()["characters"])

    def test_a_key_is_read_with_the_keyboard_it_names(self):
        # docs/MACOS.md §5.1: the key right of L is VK_OEM_PLUS on a JIS keyboard, and types ん.
        engine = self.engine()
        self.open(engine, 1)
        plus = 0xBB
        keyboards = engine.eat_table()["keyboards"]
        self.assertIn(VK_OEM_102, keyboards["jis106"]["characters"])
        self.assertNotIn(VK_OEM_102, keyboards["ansi101"]["characters"])

        self.request(engine, 1, {"op": "down", "vk": plus, "t": 0, "keyboard": "jis106"})
        reply = self.request(engine, 1, {"op": "up", "vk": plus, "t": 30})
        self.assertEqual(reply["composition"], "ん")
        # An input is read with the keyboard it began on.
        self.request(engine, 1, {"op": "down", "vk": plus, "t": 300, "keyboard": "ansi101"})
        reply = self.request(engine, 1, {"op": "up", "vk": plus, "t": 330})
        self.assertEqual(reply["composition"], "んん")
        self.request(engine, 1, {"op": "reset"})
        # A key that names none is read with the engine's own.
        self.request(engine, 1, {"op": "down", "vk": 65, "t": 900})
        reply = self.request(engine, 1, {"op": "up", "vk": 65, "t": 930})
        self.assertEqual(reply["composition"], "う")

    def test_the_users_keyboard_stands_for_the_jis_one(self):
        (self.dir / config.CONFIG_NAME).write_text('{"keyboard": "kb232", "space_thumb": "right"}',
                                                   encoding="utf-8")
        engine = self.engine()
        layouts = server.load_layouts(engine.settings, DEFAULT_KEYBOARD)
        self.assertIs(layouts["jis106"].keyboard, KEYBOARDS["kb232"])
        self.assertEqual(layouts["jis106"].sides["space"], "right")
        self.assertIs(layouts["ansi101"].keyboard, DEFAULT_KEYBOARD)
        self.assertNotIn("space", layouts["ansi101"].sides)

    def test_the_users_chord_wait_decides_what_is_a_chord(self):
        # docs/JIS-FSM.md §3: Space 100 ms after the character is its own key in the default
        # 80 ms wait, and a chord in a 120 ms one. A reload reaches the open session.
        engine = self.engine()
        self.open(engine, 1)
        for wait, typed in ((None, ("宇", "converting")), (120, ("を", "composing"))):
            self.request(engine, 1, {"op": "reset"})
            if wait is not None:
                (self.dir / config.CONFIG_NAME).write_text(json.dumps({"chord_wait": wait}),
                                                           encoding="utf-8")
                self.request(engine, 1, {"op": "reload_data"})
            self.request(engine, 1, {"op": "down", "vk": 65, "t": 0})
            self.request(engine, 1, {"op": "down", "vk": 32, "t": 100})
            self.request(engine, 1, {"op": "up", "vk": 65, "t": 130})
            reply = self.request(engine, 1, {"op": "up", "vk": 32, "t": 150})
            self.assertEqual((reply["composition"], reply["phase"]), typed, wait)

    def test_preview_survives_reload_and_advertises_the_new_key(self):
        loaded = ImeSession(_lex=support.small_lex("とうきょう 東京 1000"), prediction="auto")
        loaded.predict_index.keys(loaded._lex)
        engine = self.engine(loaded, keyboard=KEYBOARDS["ansi101"])
        self.open(engine, 1)
        for i, key in enumerate("JAK"):  # とうき
            self.request(engine, 1, {"op": "down", "vk": ord(key), "t": i * 50})
            typed = self.request(engine, 1, {"op": "up", "vk": ord(key), "t": i * 50 + 20})
        due = typed["suggest_at"]
        with mock.patch("yuragi.ime.predict.perf_counter", return_value=0):
            preview = self.request(engine, 1, {"op": "suggest", "t": due})
        self.assertIn("Tab", preview["suggestion_hint"].split())

        # Japanist's Ctrl+変換 is absent on this keyboard. Only F5 can open the list.
        (self.dir / "keymap.json").write_text(json.dumps({
            "use": "custom", "custom": {"base": "japanist", "overrides": [
                ["composing", "Tab", "noop"], ["composing", "F5", "predict"]]},
        }), encoding="utf-8")
        self.request(engine, 1, {"op": "reload_keymap"})
        updated = self.request(engine, 1, {"op": "down", "vk": 0x09, "t": due + 20})
        self.request(engine, 1, {"op": "up", "vk": 0x09, "t": due + 40})
        self.assertFalse(updated["commit"])
        self.assertFalse(updated["predicting"])
        self.assertNotIn("Tab", updated["suggestion_hint"].split())
        self.assertIn("F5", updated["suggestion_hint"].split())
        selected = self.request(engine, 1, {"op": "down", "vk": 0x74, "t": due + 60})
        self.assertTrue(selected["predicting"])
        self.assertIn(selected["composition"], preview["candidates"])

    def test_reload_changes_existing_sessions_and_keeps_other_input(self):
        engine = self.engine()
        self.open(engine, 1)
        self.open(engine, 2)
        self.type_a(engine, 1)
        self.type_a(engine, 2)
        self.write_keymap(["composing", "Return", "cancel"],   # unknown chord
                          ["composing", "A", "cancel"],        # protected typing key
                          ["composing", "Ctrl+F3", "unrecognized_command"],
                          ["composing", "Enter", "commit"],
                          ["composing", "enter", "cancel"],      # wins after normalization
                          ["composing", "Space", "pass_through"],  # thumb key cannot be replayed
                          ["composing", "Ctrl+Space", "insert_half_space"])
        reply = self.request(engine, 1, {"op": "reload_keymap"})
        self.assertEqual(reply["keymap_reload"], "applied")
        self.assertTrue(load_keymap(self.dir).notes)
        first = self.request(engine, 1, {"op": "down", "vk": 13, "t": 100})
        self.assertEqual((first["phase"], first["eat"], first["commit"]), ("empty", True, ""))
        second = self.request(engine, 2, {"op": "down", "vk": 32, "mods": ["ctrl"], "t": 100})
        self.assertEqual((second["phase"], second["eat"], second["composition"]), ("composing", True, "う "))
        self.request(engine, 2, {"op": "down", "vk": 32, "t": 200})
        second = self.request(engine, 2, {"op": "up", "vk": 32, "t": 230})
        self.assertTrue(second["converted"])  # the rejected Space override left conversion intact

    def test_broken_reload_retains_custom_map_and_broken_startup_uses_ms_ime(self):
        engine = self.engine()
        self.open(engine, 1)
        self.write_keymap(["composing", "Enter", "cancel"])
        self.request(engine, 1, {"op": "reload_keymap"})
        (self.dir / "keymap.json").write_text('{"use":"missing-preset"}', encoding="utf-8")
        self.assertEqual(self.request(engine, 1, {"op": "reload_keymap"})["keymap_reload"], "failed")
        self.assertIn("keymap", engine.channel.warnings)
        self.assertEqual(len(engine.channel.events), 1)  # no replacement sent

        self.type_a(engine, 1)
        self.assertEqual(self.request(engine, 1, {"op": "down", "vk": 13, "t": 100})["commit"], "")
        self.open(engine, 2)  # a connection opened later gets the reloaded map too
        self.type_a(engine, 2)
        self.assertEqual(self.request(engine, 2, {"op": "down", "vk": 13, "t": 100})["commit"], "")
        fresh = self.engine()
        fresh.keymap = fresh.read_keymap(load_keymap(self.dir))
        self.assertIn("keymap", fresh.channel.warnings)
        self.open(fresh, 2)
        self.type_a(fresh, 2)
        self.assertEqual(self.request(fresh, 2, {"op": "down", "vk": 13, "t": 100})["commit"], "う")
        self.write_keymap()  # repaired: the warning goes away
        self.assertEqual(self.request(engine, 1, {"op": "reload_keymap"})["keymap_reload"], "applied")
        self.assertNotIn("keymap", engine.channel.warnings)


class RequestBarrierTest(EngineCase):
    """DESIGN「要求 1 件ごとの防壁」: what goes wrong stays inside one request."""

    def test_text_that_cannot_be_sent_does_not_end_the_engine(self):
        # Half a surrogate pair, as a hand-edited word list or a cut emoji leaves it.
        self.assertEqual(json.loads(encode_line({"candidates": ["\ud83d"]})), {"candidates": ["?"]})

    @mock.patch("yuragi.engine.log")
    def test_a_failing_request_restarts_only_that_session(self, _log):
        engine = self.engine()
        engine.serve([b"\xff\n", b"[1]\n", b'{"op": "open", "sid": 1}\n'])  # bad lines skipped
        self.assertEqual(self.request(engine, 2, {"op": "down", "vk": 65, "t": 0}),
                         {"error": True, "sid": 2, "seq": self.seq})

        def fail(*args, **kwargs):
            raise RuntimeError("bug")

        self.request(engine, 1, {"op": "set_mode", "mode": "katakana"})
        self.type_a(engine, 1)
        engine.connections[1].sess.on_key = fail
        reply = self.request(engine, 1, {"op": "down", "vk": 65, "t": 100})
        self.assertEqual((reply["error"], reply["eat"], reply["direct"], reply["input_mode"],
                          reply["composition"]), (True, True, False, "katakana", ""))
        self.assertEqual(self.type_a(engine, 1, 200)["composition"], "ウ")

        self.request(engine, 1, {"op": "set_direct", "direct": True})
        engine.connections[1].sess.on_key = fail
        reply = self.request(engine, 1, {"op": "down", "vk": 65, "t": 300})
        self.assertEqual((reply["error"], reply["eat"], reply["direct"]), (True, False, True))


class SlowModel:
    """Writes 卯 over the Viterbi 宇; each review sleeps (a slow model)."""

    def __init__(self, sleep=0.03):
        self.sleep = sleep

    def reading_nll(self, context, readings):
        return [0.0 for _ in readings]

    def candidate_nll(self, context, candidates):
        return [0.0] * len(candidates)

    def review(self, context, reading, draft, accepted, reachable, allow=()):
        time.sleep(self.sleep)
        return None if draft.startswith("卯") else ("卯".encode(), False)


class LmPipelineTest(EngineCase):
    """The LM pipeline (lm_async.py), through the engine's sessions."""

    def wait_state(self, worker, state):
        deadline = time.monotonic() + 5
        while worker.state != state and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(worker.state, state)

    def test_pending_reply_then_poll_then_replay(self):
        loaded = loaded_session()
        worker = LmWorker(lambda: ZenzConverter(SlowModel()), loaded._lex)
        self.addCleanup(worker.thread.join, 5)
        self.addCleanup(worker.stop)
        self.wait_state(worker, "ready")
        engine = self.engine(loaded, worker)
        self.open(engine, 1)
        self.type_a(engine, 1)
        self.request(engine, 1, {"op": "down", "vk": 32, "t": 100})
        reply = self.request(engine, 1, {"op": "up", "vk": 32, "t": 130})
        self.assertEqual((reply["pending"], reply["converted"], reply["composition"],
                          reply["candidates"]), (True, False, "う", []))
        t = 130
        while reply["pending"]:
            time.sleep(0.016)
            t += 16
            reply = self.request(engine, 1, {"op": "timeout", "t": t})
        self.assertEqual((reply["converted"], reply["composition"]), (True, "卯"))
        self.assertEqual(self.request(engine, 1, {"op": "down", "vk": 13, "t": 900})["commit"], "卯")
        # A key typed while the next conversion is pending waits behind it.
        self.type_a(engine, 1, 1000)
        self.request(engine, 1, {"op": "down", "vk": 32, "t": 1100})
        self.assertTrue(self.request(engine, 1, {"op": "up", "vk": 32, "t": 1130})["pending"])
        reply = self.type_a(engine, 1, 1140)
        self.assertEqual((reply["pending"], reply["composition"], reply["commit"]), (True, "う", ""))
        t = 1200
        while reply["pending"]:
            time.sleep(0.016)
            reply = self.request(engine, 1, {"op": "timeout", "t": t})
            t += 16
        self.assertEqual((reply["commit"], reply["composition"], reply["converted"]),
                         ("卯", "う", False))

    def test_a_key_held_behind_the_lm_is_answered_without_polling(self):
        # The TIP holds a key whose reply said eat_pending and sends nothing until that key is
        # decided (KEYBIND §7.6). The engine must say when the LM is done; one request then
        # gets the decision.
        loaded = loaded_session()
        worker = LmWorker(lambda: ZenzConverter(SlowModel()), loaded._lex)
        self.addCleanup(worker.thread.join, 5)
        self.addCleanup(worker.stop)
        self.wait_state(worker, "ready")
        engine = self.engine(loaded, worker)
        self.open(engine, 1)
        self.type_a(engine, 1)
        self.request(engine, 1, {"op": "down", "vk": 32, "t": 100})
        self.assertTrue(self.request(engine, 1, {"op": "up", "vk": 32, "t": 130})["pending"])
        self.assertTrue(self.request(engine, 1, {"op": "down", "vk": 13, "t": 140})["eat_pending"])
        enter = self.seq

        deadline = time.monotonic() + 5
        while {"event": "lm_done", "sid": 1} not in engine.channel.events:
            self.assertLess(time.monotonic(), deadline, "the TIP was not told that the LM was done")
            time.sleep(0.01)
        reply = self.request(engine, 1, {"op": "resolve", "t": 150})
        self.assertEqual((reply["pending"], reply["commit"], reply["resolved_keys"]),
                         (False, "卯", [{"seq": enter, "eat": True}]))

    def test_reload_keeps_old_bindings_for_keys_already_waiting_for_lm(self):
        from tests.test_lm_async import ManualWorker, PickyModel

        loaded = loaded_session()
        worker = ManualWorker(loaded._lex, PickyModel(), delay=lambda _index: 100)
        engine = self.engine(loaded, worker)
        self.open(engine, 1)
        engine.connections[1].pipeline.clock = worker.clock
        self.type_a(engine, 1)
        self.request(engine, 1, {"op": "down", "vk": 32, "t": 100})
        self.assertTrue(self.request(engine, 1, {"op": "up", "vk": 32, "t": 130})["pending"])
        before = self.request(engine, 1, {"op": "down", "vk": 13, "t": 150})
        self.assertTrue(before["eat_pending"])

        self.write_keymap(["converting", "Enter", "noop"], ["empty", "Enter", "insert_half_space"])
        self.request(engine, 1, {"op": "reload_keymap"})
        after = self.request(engine, 1, {"op": "down", "vk": 13, "t": 170})
        self.assertTrue(after["eat_pending"])
        worker.complete_all()
        reply = self.request(engine, 1, {"op": "timeout", "t": 200})
        self.assertFalse(reply["pending"])
        self.assertEqual(reply["commit"], "宇 ")
        self.assertEqual(reply["resolved_keys"],
                         [{"seq": key["seq"], "eat": True} for key in (before, after)])

if __name__ == "__main__":
    unittest.main()
