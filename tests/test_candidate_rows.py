"""The rows of clauses that are not dictionary words: a number typed with the
digit keys, a relative date, a typed symbol (numbers.py, dates.py, symbols.py)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from yuragi.ime.learning import LearningStore
from yuragi.ime.session import ImeSession
from yuragi.lattice.mozc_dict import Entry, MozcLex
from yuragi.lattice.table import load_table
from tests.support import Keys, ingest_plain, kana_session, small_lex, type_plain

VK_SPACE, VK_NEXT = 0x20, 0x22
VK_F9, VK_F10 = 0x78, 0x79
NOW = datetime(2026, 11, 12, 9, 30)  # a Thursday


def rows_of(keys):
    """Convert, open the candidate window: its first page."""
    keys.convert()
    return keys.tap(VK_SPACE)["candidates"]


class CandidateRowsTest(unittest.TestCase):
    def choose_and_commit(self, keys, target):
        """Cycle the focused clause without assuming candidate order."""
        seen = set()
        while keys.s.composition != target:
            shown = keys.tap(VK_SPACE)["composition"]
            if shown in seen:
                self.fail(f"Could not select {target}")
            seen.add(shown)
        self.assertEqual(keys.tap(13)["commit"], target)

    def test_numpad_digits_offer_spellings_of_the_whole_number(self):
        keys = Keys(kana_session())
        for vk in (0x61, 0x62):  # Numpad 1, 2
            keys.tap(vk)
        self.assertIn("十二", rows_of(keys))

    def test_digit_width_before_conversion_and_on_a_selected_number(self):
        k = Keys(kana_session())
        for d in "001":
            k.tap(d)
        self.assertEqual(k.tap(VK_F10)["composition"], "001")
        k.commit()
        for d in "1234":
            k.tap(d)
        k.plain("w")
        k.convert()
        self.assertEqual(k.tap(VK_F10)["composition"], "1234か")
        self.assertEqual(k.tap(VK_F9)["composition"], "１２３４か")

    def test_standalone_number_and_number_in_a_sentence_remember_different_choices(self):
        lex = small_lex("ねん 年 100 2011\nえん 円 100 2011")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "learning.jsonl"

        def convert(text, choose=None, key=None):
            s = ImeSession(_lex=lex, _learning=LearningStore(path))
            ingest_plain(s, text, literals="０１２３４５６７８９")
            k = Keys(s)
            shown = k.convert()["composition"]
            if key is not None:
                shown = k.tap(key)["composition"]
            if choose is None:
                return shown
            if key is None:
                self.choose_and_commit(k, choose)  # from the candidate rows
            else:
                self.assertEqual(shown, choose)
                self.assertEqual(k.tap(13)["commit"], choose)
            return shown

        convert("２０２６", choose="2,026")
        convert("２０２６ねん", key=VK_F10, choose="2026年")
        self.assertEqual(convert("２０２７"), "2,027")
        self.assertEqual(convert("２０２７ねん"), "2027年")
        self.assertEqual(convert("２０２７えん"), "2027円")  # any counter shares the sentence choice

    def test_relative_dates_follow_the_clock(self):
        lex = MozcLex({"あした": [Entry("明日", "あした", 1, 1, 100)],
                       "ことし": [Entry("今年", "ことし", 1, 1, 100)]},
                      {"あ", "あし", "あした", "こ", "こと", "ことし"}, [0] * 4, 2)
        keys = Keys(ImeSession(_table=load_table(), _lex=lex, clock=lambda: NOW))
        type_plain(keys.s, "あした")
        self.assertEqual(rows_of(keys), [
            "明日", "あした", "アシタ", "2026/11/13", "2026-11-13", "2026年11月13日",
            "11月13日", "11/13", "令和8年11月13日"])
        self.assertEqual(keys.tap(VK_NEXT)["candidates"], ["金曜日"])

        keys = Keys(ImeSession(_table=load_table(), _lex=lex, clock=lambda: NOW))
        type_plain(keys.s, "ことし")
        self.assertEqual(rows_of(keys), ["今年", "ことし", "コトシ", "2026年", "令和8年"])

    def test_a_typed_symbol_comes_first_then_its_half_width_form(self):
        cases = [(("1", ["shift"]), ["！", "!"]),
                 ((0x6B, []), ["+"])]  # Numpad + types the half-width form: no other row
        for (key, mods), rows in cases:
            with self.subTest(key=key, mods=mods):
                keys = Keys(kana_session())
                self.assertEqual(keys.tap(key, mods)["composition"], rows[0])
                self.assertEqual(rows_of(keys), rows)


if __name__ == "__main__":
    unittest.main()
