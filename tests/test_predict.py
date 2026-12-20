"""Prediction (推測変換): Tab opens the predictions and Enter commits one."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from yuragi.chord.keys import CTRL, KEYBOARDS, VK_CONVERT, Chord
from yuragi.ime import keymap, predict as P
from yuragi.ime.learning import LearningStore
from yuragi.ime.personal import PersonalLexicon, add_word, remove_word
from yuragi.ime.server import dispatch
from yuragi.ime.session import ImeSession
from yuragi.lattice.mozc_dict import Entry, pos_ids
from yuragi.lattice.table import load_table
from tests.support import small_lex, type_plain

VK_TAB, VK_RETURN, VK_DELETE = 0x09, 0x0D, 0x2E
VK_SPACE, VK_ESCAPE, VK_DOWN = 0x20, 0x1B, 0x28


def press(s, vk, mods=None):
    msg = {"op": "down", "vk": vk}
    if mods:
        msg["mods"] = mods
    reply = dispatch(s, msg)
    dispatch(s, {**msg, "op": "up"})
    return reply


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = small_lex("""
まいなす マイナス 1000
でしょう でしょう 0 283
とう 当 1000
きょ 虚 1000
とうきょう 東京 1000
とうきょうと 東京都 2000
そら 空 1000
の の 0 283
てん 点 8 2121
のてんぶろ 野天風呂 1000
こうせい 構成 1000
こうせい 厚生 2000
こうせい 校正 3000
こうせい 公正 4000
この この 0 2662""")
        cls.index = P.ReadingIndex()

    def session(self, *, learning=None, prediction="tab"):
        return ImeSession(_lex=self.lex, _learning=learning,
                          prediction=prediction, predict_index=self.index)


class TabGestureTest(Fixture):
    def test_tab_predicts_operator_with_internal_pos(self):
        s = self.session()
        type_plain(s, "まいな")
        reply = press(s, VK_TAB)
        self.assertTrue(reply["predicting"])
        self.assertIn("マイナス", reply["candidates"])
        s = self.session()
        type_plain(s, "でしょ")  # only function words continue it: でしょう, でしょうか, ...
        self.assertFalse(press(s, VK_TAB)["predicting"])

    def test_tab_opens_predictions_and_enter_commits(self):
        s = self.session()
        type_plain(s, "とうきょ")
        reply = press(s, VK_TAB)
        self.assertTrue(reply["predicting"])
        self.assertTrue(reply["converted"])
        self.assertIn("東京都", reply["candidates"])
        self.assertEqual(reply["composition"], reply["candidates"][0])
        second = press(s, VK_TAB)  # the next prediction
        self.assertEqual(second["composition"], reply["candidates"][1])
        commit = press(s, VK_RETURN)
        self.assertEqual(commit["commit"], reply["candidates"][1])
        self.assertFalse(commit["predicting"])

    def test_tab_can_start_a_prediction_inside_a_clause(self):
        s = self.session()
        type_plain(s, "そらのてん")
        tokens = s.tokens
        self.assertEqual([(segment.start, segment.end) for segment in s.segments], [(0, 5)])

        reply = press(s, VK_TAB)

        self.assertTrue(reply["predicting"])
        self.assertIs(s.tokens, tokens)
        self.assertEqual([(segment.start, segment.end) for segment in s.segments], [(0, 2), (2, 5)])
        self.assertEqual(s.segments[0].selected.reading, "そら")
        self.assertEqual(press(s, VK_RETURN)["commit"], reply["composition"])

    def test_the_text_before_a_prediction_is_converted(self):
        # The input shows its reading; the clauses before the prediction show their conversion.
        for preview in (False, True):
            with self.subTest(preview=preview):
                s = self.session(prediction="auto" if preview else "tab")
                type_plain(s, "そらのとうきょ")
                self.assertEqual(s.composition, "そらのとうきょ")
                if preview:
                    s.schedule_suggestion(0)
                    s.suggest(s.suggest_at)
                    self.assertIsNotNone(s.suggestion)
                reply = press(s, VK_TAB)
                self.assertTrue(reply["predicting"])
                self.assertEqual(reply["segments"][0]["surface"], "空の")

    def test_a_learned_word_comes_back_from_its_first_two_kana(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "learning.jsonl"
            s = self.session(learning=LearningStore(path))
            type_plain(s, "こうせい")
            press(s, VK_SPACE)
            press(s, VK_SPACE)
            self.assertEqual(press(s, ord("4"))["composition"], "公正")  # not the first row
            press(s, VK_RETURN)

            s = self.session(learning=LearningStore(path))
            type_plain(s, "こう")
            self.assertEqual(press(s, VK_TAB)["candidates"][:1], ["公正"])
            # Ctrl+Delete forgets it: the list opens again, without the learned row first.
            s = self.session(learning=LearningStore(path))
            type_plain(s, "こうせ")
            self.assertEqual(press(s, VK_TAB)["candidates"][0], "公正")
            forgotten = press(s, VK_DELETE, ["ctrl"])
            self.assertTrue(forgotten["predicting"])
            self.assertNotEqual(forgotten["candidates"][0], "公正")
            self.assertEqual(forgotten["composition"], forgotten["candidates"][0])

    def test_tab_without_a_prediction_leaves_the_input_as_it_was(self):
        s = self.session()
        type_plain(s, "このてん")
        before = dispatch(s, {"op": "timeout"})
        with patch("yuragi.ime.session.predict", return_value=[]):  # nothing continues it
            reply = press(s, VK_TAB)
        self.assertFalse(reply["predicting"])
        self.assertEqual((reply["composition"], reply["segments"]),
                         (before["composition"], before["segments"]))


class AutomaticPredictionTest(Fixture):
    def setUp(self):
        self.s = self.session(prediction="auto")
        self.s._table = load_table()
        self.s.predict_index.keys(self.lex)
        # Keep the actual work limit and make the wall-clock guard deterministic.
        self.enterContext(patch("yuragi.ime.predict.perf_counter", return_value=0))

    def tap(self, vk, t):
        dispatch(self.s, {"op": "down", "vk": vk, "t": t})
        return dispatch(self.s, {"op": "up", "vk": vk, "t": t + 20})

    def type_prefix(self, t=0):
        for i, key in enumerate("JAK"):  # とうき
            last = self.tap(ord(key), t + i * 50)
        return last

    def suggest(self, t):
        return dispatch(self.s, {"op": "suggest", "t": t})

    def test_prediction_off_keeps_tab_from_opening_candidates(self):
        self.s.prediction = "off"
        typed = self.type_prefix()
        reply = self.tap(VK_TAB, 200)
        self.assertEqual((reply["phase"], reply["composition"], reply["candidates"]),
                         ("composing", typed["composition"], []))

    def test_preview_keeps_preedit_until_tab_and_enter_commits_the_first_row(self):
        typed = self.type_prefix()
        due = typed["suggest_at"]
        self.assertNotIn("candidates", self.suggest(due - 1))
        preview = self.suggest(due)
        self.assertIn("東京", preview["candidates"])
        self.assertEqual(preview["cand_index"], -1)
        self.assertEqual((self.s.phase, self.s.composition), ("composing", typed["composition"]))
        opened = self.tap(VK_TAB, due + 20)
        self.assertEqual(opened["phase"], "predicting")
        self.assertEqual(opened["candidates"], preview["candidates"])
        committed = dispatch(self.s, {"op": "down", "vk": VK_RETURN, "t": due + 60})
        self.assertEqual((committed["phase"], committed["commit"]),
                         ("empty", preview["candidates"][0]))

    def test_japanist_hint_opens_predictions_even_with_tab_bound_for_conversion(self):
        preset = keymap._read_preset("japanist")
        self.s.keyboard = KEYBOARDS["kb232"]
        self.s.keymap = keymap.Keymap({**preset.bindings, ("converting", Chord("Tab")): "next_candidate"},
                                      preset.unbound_input)
        preview = self.suggest(self.type_prefix()["suggest_at"])
        self.assertIn("Ctrl+変換", preview["suggestion_hint"].split())
        opened = press(self.s, VK_CONVERT, ["ctrl"])
        self.assertTrue(opened["eat"])
        self.assertFalse(opened["commit"])
        self.assertTrue(opened["predicting"])
        self.assertIn(opened["composition"], preview["candidates"])

    def test_preview_does_not_advertise_an_unbound_key_or_one_missing_on_us_keyboards(self):
        self.s.keyboard = KEYBOARDS["ansi101"]
        for bindings in ({}, {("composing", Chord("変換", CTRL)): "predict"}):
            with self.subTest(bindings=bindings):
                self.s.reset()
                self.s.keymap = keymap.Keymap(bindings)
                preview = self.suggest(self.type_prefix()["suggest_at"])
                self.assertEqual(preview["suggestion_hint"], "予測候補")

    def test_japanist_arrows_still_commit_the_reading_and_pass_through_during_preview(self):
        preset = keymap._read_preset("japanist")
        self.s.keymap = keymap.Keymap(preset.bindings, preset.unbound_input)
        for vk in (0x26, VK_DOWN):
            with self.subTest(vk=vk):
                typed = self.type_prefix()
                self.assertTrue(self.suggest(typed["suggest_at"])["suggesting"])
                reply = press(self.s, vk)
                self.assertEqual(reply["commit"], typed["composition"])
                self.assertFalse(reply["eat"])

    def test_new_input_and_space_invalidate_the_earlier_preview(self):
        old_due = self.type_prefix()["suggest_at"]
        down = dispatch(self.s, {"op": "down", "vk": ord("J"), "t": old_due - 10})
        self.assertIsNotNone(down["timer"])  # the character can still form a chord
        self.assertNotIn("candidates", self.suggest(old_due))
        up = dispatch(self.s, {"op": "up", "vk": ord("J"), "t": old_due + 10})
        self.assertGreater(up["suggest_at"], old_due)
        self.assertNotIn("candidates", self.suggest(old_due))

        dispatch(self.s, {"op": "reset"})
        due = self.type_prefix(old_due + 30)["suggest_at"]
        self.assertIn("candidates", self.suggest(due))
        converted = self.tap(VK_SPACE, due + 30)
        self.assertEqual((converted["phase"], converted["candidates"]), ("converting", []))
        self.assertNotIn("candidates", self.suggest(due + 100))

        dispatch(self.s, {"op": "reset"})
        due = self.type_prefix(due + 120)["suggest_at"]
        self.suggest(due)
        closed = self.tap(VK_ESCAPE, due + 10)
        self.assertEqual((closed["phase"], closed["composition"]), ("empty", ""))

    def test_committing_the_head_clause_drops_the_preview_of_the_clauses_before(self):
        # No bundled preset binds this while composing; a keymap.json can.
        self.s.keymap = keymap.Keymap({**keymap._read_preset(keymap.DEFAULT_PRESET).bindings,
                                       ("composing", Chord("Down", CTRL)): "commit_first_segment"})
        type_plain(self.s, "そらのとうきょ")  # 空の|当虚
        self.s.schedule_suggestion(0)
        self.assertIn("東京", self.suggest(self.s.suggest_at)["candidates"])
        self.assertEqual(press(self.s, VK_DOWN, ["ctrl"])["commit"], "そらの")
        opened = press(self.s, VK_TAB)
        self.assertTrue(opened["predicting"])
        self.assertIn("東京", opened["candidates"])

    def test_a_changed_personal_dictionary_is_visible_to_the_next_preview(self):
        entry = Entry("登記", "とうき", pos_ids().noun, pos_ids().noun, 3000)
        self.s._lex = replace(self.lex, by_reading={"とうき": [entry]}, prefixes={"と", "とう", "とうき"})
        self.s.predict_index = P.ReadingIndex()
        self.s.predict_index.keys(self.s._lex)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "personal.jsonl"
            self.s.personal = PersonalLexicon(path)
            add_word(path, "とうきゆらぎ", "登記ゆらぎ")
            self.s._sync_personal()
            due = self.type_prefix()["suggest_at"]
            self.assertEqual(self.suggest(due)["candidates"], ["登記ゆらぎ"])
            remove_word(path, "とうきゆらぎ", "登記ゆらぎ")
            self.s._sync_personal()
            dispatch(self.s, {"op": "reset"})
            due = self.type_prefix(due + 100)["suggest_at"]
            self.assertNotIn("candidates", self.suggest(due))


if __name__ == "__main__":
    unittest.main()
