"""Symbols from their readings: where the symbols come
in a clause's candidates."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from yuragi.ime.bunsetsu import SYMBOL_HEAD, SYMBOL_OFFSET
from yuragi.ime.learning import LearningStore
from yuragi.ime.server import dispatch
from yuragi.ime.session import ImeSession
from yuragi.ime.symbol_readings import load_symbols, parse
from tests.support import small_lex, type_plain

VK_RETURN, VK_DELETE = 0x0D, 0x2E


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
    """Each reading has more words than the rows before the symbols."""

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
        cls.symbols = load_symbols()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "learning.jsonl"
        self.path.touch()

    def session(self, reading, *, learning=False):
        s = ImeSession(_lex=self.lex, _symbols=self.symbols,
                       _learning=LearningStore(self.path) if learning else None)
        type_plain(s, reading)
        return s

    def rows(self, s, count=40):
        s._convert()
        s._open_cands()
        stream = s.segments[s.focus].choices
        stream.ensure(count)
        return stream.cache[:count]

    def assert_symbols_fourth(self, reading, first, symbol):
        s = self.session(reading)
        rows = self.rows(s)
        self.assertEqual(s.composition, first)  # the 1-best is the dictionary's
        self.assertEqual(rows[0].surface, first)
        self.assertTrue(all(c.kind == "dictionary" for c in rows[:SYMBOL_OFFSET]))
        self.assertEqual(rows[SYMBOL_OFFSET].kind, "symbol")
        self.assertIn(symbol, [c.surface for c in rows if c.kind == "symbol"])
        symbols = [c.surface for c in rows if c.kind == "symbol"]
        self.assertEqual(len(symbols), len(set(symbols)))
        self.assertFalse(set(symbols) & {c.surface for c in rows if c.kind == "dictionary"})
        return rows

    def test_kigou(self):
        rows = self.assert_symbols_fourth("きごう", "記号", "゛")
        self.assertEqual(rows[SYMBOL_OFFSET + SYMBOL_HEAD].kind, "dictionary")

    def test_a_chosen_symbol_comes_first_next_time(self):
        s = self.session("かっこ", learning=True)
        rows = self.rows(s, 200)  # 「」 is beyond the first SYMBOL_HEAD: near the end
        s._select(next(i for i, c in enumerate(rows) if c.surface == "「」"))
        self.assertEqual(dispatch(s, {"op": "down", "vk": VK_RETURN})["commit"], "「」")
        before = rows
        rows = self.rows(self.session("かっこ", learning=True), 200)
        self.assertEqual(rows[0].surface, "「」")
        self.assertEqual(rows[0].kind, "symbol")
        self.assertEqual(rows[1:], [c for c in before if c.surface != "「」"])

    def test_ctrl_delete_forgets_a_chosen_symbol(self):
        s = self.session("かっこ", learning=True)
        rows = self.rows(s, 200)
        s._select(next(i for i, c in enumerate(rows) if c.surface == "「」"))
        dispatch(s, {"op": "down", "vk": VK_RETURN})
        s = self.session("かっこ", learning=True)
        rows = self.rows(s)
        s._select(0)
        self.assertEqual(s.segments[s.focus].selected.surface, "「」")
        dispatch(s, {"op": "down", "vk": VK_DELETE, "mods": ["ctrl"]})
        selected = s.segments[s.focus].selected  # the newly ranked first
        self.assertEqual((selected.surface, selected.kind), (rows[1].surface, rows[1].kind))
        self.assertFalse(LearningStore(self.path).has_pair("かっこ", "「」"))
        rows = self.rows(self.session("かっこ", learning=True), 200)
        self.assertEqual(rows[SYMBOL_OFFSET].surface, self.symbols["かっこ"][0])
        self.assertEqual(sum(c.surface == "「」" for c in rows), 1)  # still offered


if __name__ == "__main__":
    unittest.main()
