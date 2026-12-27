"""Input-mode switching through the same dispatch() the engine uses: IME on/off
passes keys through, and switching mid-chord leaves nothing behind."""
from __future__ import annotations

import unittest

from unittest.mock import patch

from yuragi.chord.fsm import AmbShift, Plain
from yuragi.ime import keymap, server
from yuragi.ime.bunsetsu import Candidate
from yuragi.ime.session import ImeSession, Literal
from yuragi.lattice.mozc_dict import Entry, MozcLex
from yuragi.lattice.table import load_table
from tests import support  # noqa: F401 (Mozc の品詞名)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.session = ImeSession(_table=load_table(), _lex=MozcLex({}, set(), [0] * 4, 2))

    def send(self, op, **kwargs):
        return server.dispatch(self.session, {"op": op, **kwargs})

    def test_ambiguous_ranges(self):
        s = self.session
        s._ingest([Plain("m"), AmbShift("m", struck=("henkan",))])
        self.assertNotIn("ambiguous_ranges", server.snapshot(s, "up"))
        s._ingest([AmbShift("m"), AmbShift("m"), Literal("、"), AmbShift("m")])
        self.assertEqual(server.snapshot(s, "up")["ambiguous_ranges"], [
            {"display_start": 2, "display_end": 4}, {"display_start": 5, "display_end": 6}])
        s._convert()
        self.assertNotIn("ambiguous_ranges", server.snapshot(s, "up"))

    def test_ambiguity_follows_thumb_alternation(self):
        s = self.session
        s._ingest([AmbShift("m", 1, 1)])
        self.assertEqual(s.ambiguous_ranges(), [{"display_start": 0, "display_end": 1}])
        s._ingest([AmbShift("m", 1, 2, struck=("henkan",))])
        self.assertEqual(s.ambiguous_ranges(), [])

    def test_ambiguity_uses_display_offsets(self):
        s = self.session
        s.input_mode = "half_katakana"
        s._ingest([AmbShift("m", struck=("muhenkan",)), AmbShift("m")])
        self.assertTrue(s.composition.startswith("ｿﾞ"))
        self.assertEqual(s.ambiguous_ranges(), [{"display_start": 2, "display_end": len(s.composition)}])

    def test_direct_dispatch_and_reset(self):
        send = self.send
        send("down", vk=65, t=0, mods=["shift"])
        self.assertEqual(self.session.composition, "A")
        reply = send("set_direct", direct=False)
        self.assertEqual(reply["composition"], "A")
        reply = send("set_direct", direct=True)
        self.assertEqual((reply["direct"], reply["composition"], reply["commit"]),
                         (True, "", ""))
        for op in ("down", "up"):
            reply = send(op, vk=65, t=20)
            self.assertTrue(reply["direct"])
            self.assertEqual(reply["phase"], "direct")
            if op == "down":
                self.assertIs(reply["eat"], False)
            self.assertEqual((reply["composition"], reply["commit"], reply["timer"]),
                             ("", "", None))
        self.assertTrue(send("reset")["direct"])
        self.assertEqual(send("timeout", t=100)["composition"], "")
        self.assertFalse(send("set_direct", direct=False)["direct"])
        self.assertTrue(send("down", vk=65, t=200)["eat"])
        send("up", vk=65, t=230)
        self.assertEqual(send("down", vk=13, t=300)["commit"], "う")

    def test_shift_space_is_immediate_and_uses_the_resolved_phase(self):
        self.session._lex = MozcLex({"き": [Entry("木", "き", 1, 1, 100),
                                          Entry("気", "き", 1, 1, 200)]},
                                   {"き"}, [0] * 4, 2)
        reply = self.send("down", vk=0x20, t=0, mods=["shift"])
        self.assertEqual((reply["phase"], reply["eat"], reply["commit"], reply["timer"]),
                         ("empty", True, " ", None))
        self.send("up", vk=0x20, t=10)
        self.send("down", vk=ord("K"), t=20)  # still in the NICOLA window
        converted = self.send("down", vk=0x20, t=30, mods=["shift"])
        self.assertEqual((converted["phase"], converted["eat"], converted["commit"]),
                         ("converting", True, ""))
        self.send("down", vk=0x20, t=32)  # opens the window
        self.send("up", vk=0x20, t=34)
        self.send("down", vk=ord("3"), t=40)
        previous = self.send("down", vk=0x20, t=50, mods=["shift"])
        self.assertEqual(previous["cand_index"], 1)

    def test_pass_through_and_commit_then_pass(self):
        numeral = self.send("down", vk=0x61, t=10)  # Numpad1
        self.assertEqual((numeral["eat"], numeral["composition"]), (True, "1"))
        self.send("down", vk=ord("K"), t=100)
        self.assertEqual(self.send("up", vk=ord("K"), t=130)["composition"], "1き")
        through = self.send("down", vk=0x75, t=160, mods=["shift"])
        self.assertEqual((through["eat"], through["phase"], through["commit"]),
                         (False, "composing", ""))
        committed = self.send("down", vk=ord("C"), t=190, mods=["ctrl"])
        self.assertEqual((committed["eat"], committed["phase"], committed["commit"]),
                         (False, "empty", "1き"))

    def test_candidate_notes_follow_the_visible_rows_and_clear_on_commit(self):
        self.session._lex = MozcLex({"き": [Entry("木", "き", 1, 1, 100)]},
                                   {"き"}, [0] * 4, 2)
        self.session._lex.symbols = {"き": ("♩",)}
        self.send("down", vk=ord("K"), t=0)
        self.send("up", vk=ord("K"), t=30)
        self.send("down", vk=0x20, t=100)
        self.send("up", vk=0x20, t=130)
        self.send("down", vk=0x20, t=200)
        converted = self.send("up", vk=0x20, t=230)
        notes = dict(zip(converted["candidates"], converted["candidate_notes"], strict=True))
        self.assertEqual((notes["木"], notes["き"], notes["キ"], notes["♩"]),
                         ("", "ひらがな", "カタカナ", "記号"))
        self.assertNotIn("candidate_notes", self.send("down", vk=13, t=270))

        self.send("down", vk=0x61, t=400)  # Numpad1
        self.send("up", vk=0x61, t=430)
        self.send("down", vk=0x20, t=500)
        self.send("up", vk=0x20, t=530)
        self.send("down", vk=0x20, t=600)
        number = self.send("up", vk=0x20, t=630)
        notes = dict(zip(number["candidates"], number["candidate_notes"], strict=True))
        self.assertEqual((notes["1"], notes["１"], notes["一"]), ("半角", "", ""))

    def test_mode_shortcuts_preserve_or_commit_pending_composition(self):
        self.send("down", vk=ord("K"), t=10)
        self.assertEqual(self.send("set_mode", mode="katakana")["commit"], "き")
        self.send("down", vk=ord("K"), t=100)
        self.assertEqual(self.send("up", vk=ord("K"), t=130)["composition"], "キ")
        hiragana = self.send("set_mode", mode="hiragana")
        self.assertEqual((hiragana["commit"], hiragana["composition"]), ("", "き"))
        direct = self.send("set_direct", direct=True, commit=True)
        self.assertEqual((direct["phase"], direct["commit"]), ("direct", "き"))

    def test_alt_down_flushes_pending_input_and_remains_held(self):
        self.send("down", vk=ord("K"), t=10)
        reply = self.send("down", vk=0x12, t=20)
        self.assertEqual((reply["eat"], reply["phase"], reply["commit"]), (False, "empty", "き"))
        reply = self.send("down", vk=ord("K"), t=30)
        self.assertEqual((reply["eat"], reply["timer"]), (False, None))

    def test_timeout_settles_a_held_key(self):
        """The TIP sends timeout at the deadline while keys are still held."""
        reply = self.send("down", vk=ord("K"), t=0)
        self.assertEqual((reply["composition"], reply["timer"]), ("", 80))
        self.assertEqual(self.send("timeout", t=80)["composition"], "き")
        self.send("up", vk=ord("K"), t=200)
        self.assertEqual(self.send("down", vk=0x20, t=300)["phase"], "composing")
        self.assertEqual(self.send("timeout", t=380)["phase"], "converting")


class WordRegistrationTest(unittest.TestCase):
    def session(self, preset_name):
        preset = keymap._read_preset(preset_name)
        lex = support.small_lex("きょう 今日 100\nは は 10 283\nいく 行く 100 731")
        return ImeSession(_table=load_table(), _lex=lex,
                          keymap=keymap.Keymap(preset.bindings, preset.unbound_input))

    def press(self, session, vk, mods):
        return server.dispatch(session, {"op": "down", "vk": vk, "mods": mods, "t": 100})

    def state(self, session):
        reply = server.snapshot(session, "up")
        return {key: reply[key] for key in (
            "phase", "composition", "converted", "n_tokens", "focus",
            "candidates", "cand_index", "segments")}

    def check(self, session, phase, word, reading):
        self.assertEqual(session.phase, phase)
        before = self.state(session)
        reply = self.press(session, 0x54, ["ctrl"])  # Ctrl+T
        self.assertEqual((reply["global"], reply["word"], reply["reading"]),
                         ("open_word_register", word, reading))
        self.assertEqual(self.state(session), before)

    def test_ctrl_t_reports_the_word_and_reading_for_each_phase_and_keeps_the_input(self):
        session = self.session("japanist")
        self.check(session, "empty", "", "")

        support.type_plain(session, "きょう")
        self.check(session, "composing", "", "きょう")

        session._convert()
        self.check(session, "converting", "今日", "")

        session._open_cands()
        self.check(session, "selecting", "今日", "")

        session.reset()
        support.type_plain(session, "きょう")
        with patch("yuragi.ime.session.predict",
                   return_value=[Candidate("キーワード", "きーわーど", 1, 1, "predict")]):
            self.press(session, 0x1C, ["ctrl"])  # Ctrl+変換
        self.check(session, "predicting", "キーワード", "")

    def test_muhenkan_still_changes_the_whole_input_after_word_registration(self):
        session = self.session("japanist")
        support.type_plain(session, "きょうはいく")
        for vk, mods, t in ((0x1D, [], 100), (0x54, ["ctrl"], 400), (0x1D, [], 700)):  # 無変換, Ctrl+T, 無変換
            server.dispatch(session, {"op": "down", "vk": vk, "mods": mods, "t": t})
            reply = server.dispatch(session, {"op": "up", "vk": vk, "mods": mods, "t": t + 100})
        self.assertEqual(reply["composition"], "キョウハイク")

    def test_ms_ime_ctrl_f7_opens_word_registration_without_input(self):
        reply = self.press(self.session("ms-ime"), 0x76, ["ctrl"])
        self.assertEqual(reply["global"], "open_word_register")


if __name__ == "__main__":
    unittest.main()
