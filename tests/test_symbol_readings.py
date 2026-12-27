"""Symbols from their readings: where the symbols come
in a clause's candidates."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from yuragi.ime.learning import LearningStore
from yuragi.ime.session import ImeSession
from yuragi.lattice.symbol_readings import parse
from tests.support import Keys, small_lex, type_plain

VK_RETURN, VK_SPACE, VK_DELETE = 0x0D, 0x20, 0x2E


class ParseTest(unittest.TestCase):
    def test_rows_and_readings_left_out(self):
        tsv = ("POS\tCHAR\tReading (space separated)\tdescription\n"
               "句読点\t、\tとうてん , 、 ， てん\t読点\n"      # one-character readings
               "記号\t乙\tぶしゅ おつにょう\t部首\n"           # a radical
               "記号\t\U0001B001\tへんたいがな\t\n"           # outside the BMP
               "記号\t・\tてん なかぐろ\t中点\n"
               "記号\t、\tてん\t\n")                          # 、 again
        self.assertEqual(parse(tsv), {"とうてん": ("、",), "てん": ("、", "・"), "なかぐろ": ("・",)})


class SymbolConversionTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.lex = small_lex("""
きごう 機甲 2000
きごう 記号 1000
きごう 揮毫 2000
きごう 寄港 2000
きごう 帰港 2000
かっこ 確固 2000
かっこ 括弧 1000
かっこ 各個 2000
かっこ 格好 2000""")
        cls.lex.symbols = {"きごう": ("※", "゛"), "かっこ": ("（）", "「」")}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "learning.jsonl"
        self.path.touch()

    def session(self, reading, *, learning=False):
        s = ImeSession(_lex=self.lex,
                       _learning=LearningStore(self.path) if learning else None)
        type_plain(s, reading)
        return s

    def rows(self, s, count=40):
        s._convert()
        s._open_cands()
        stream = s.segments[s.focus].choices
        stream.ensure(count)
        return stream.cache[:count]

    def test_kigou_offers_both_words_and_symbols(self):
        surfaces = [c.surface for c in self.rows(self.session("きごう"))]
        self.assertIn("記号", surfaces)
        self.assertEqual(surfaces.count("゛"), 1)

    def choose_brackets(self):
        keys = Keys(self.session("かっこ", learning=True))
        for _ in range(40):
            if keys.tap(VK_SPACE)["composition"] == "「」":
                break
        self.assertEqual(keys.tap(VK_RETURN)["commit"], "「」")

    def test_a_chosen_symbol_is_the_next_candidate_next_time(self):
        self.choose_brackets()
        keys = Keys(self.session("かっこ", learning=True))
        self.assertEqual(keys.tap(VK_SPACE)["composition"], "括弧")
        self.assertEqual(keys.tap(VK_SPACE)["composition"], "「」")

    def test_a_chosen_symbol_that_is_the_first_candidate_is_not_repeated(self):
        self.choose_brackets()
        lex = small_lex("かっこ 括弧 1000\nかっこ 「」 100")
        lex.symbols = {"かっこ": ("（）", "「」")}
        s = ImeSession(_lex=lex, _learning=LearningStore(self.path))
        type_plain(s, "かっこ")
        keys = Keys(s)
        first = keys.tap(VK_SPACE)["composition"]
        self.assertEqual(first, "「」")
        self.assertNotEqual(keys.tap(VK_SPACE)["composition"], first)

    def test_ctrl_delete_forgets_a_chosen_symbol(self):
        self.choose_brackets()
        keys = Keys(self.session("かっこ", learning=True))
        original = keys.tap(VK_SPACE)["composition"]
        self.assertEqual(keys.tap(VK_SPACE)["composition"], "「」")
        self.assertEqual(keys.tap(VK_DELETE, ["ctrl"])["composition"], original)
        keys = Keys(self.session("かっこ", learning=True))
        keys.tap(VK_SPACE)
        self.assertNotEqual(keys.tap(VK_SPACE)["composition"], "「」")


if __name__ == "__main__":
    unittest.main()
