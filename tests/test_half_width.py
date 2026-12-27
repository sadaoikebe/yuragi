"""F8 and Ctrl+O: to half width, as MS-IME (CONVERSION「半角への変換」).

The expected texts are what MS-IME showed on a Windows 11 machine
(tools/keyprobe/msime_tsf_seq), typed the same way."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from tests.support import Keys, ingest_plain, small_lex
from yuragi.ime.learning import LearningStore
from yuragi.ime.server import dispatch
from yuragi.ime.session import ImeSession, to_half
from yuragi.lattice.table import load_table

F8, SPACE, ENTER, LEFT, RIGHT = 0x77, 0x20, 0x0D, 0x25, 0x27
LEX = small_lex("""
きょう 今日 1000
は は 0 283
いい いい 900 12
てんき 天気 1000
です です 0 283""")


class HalfWidthTest(unittest.TestCase):
    def press(self, text, keys):
        """Type text (１２、 as typed literals), then the keys; the composition after each."""
        s = ImeSession(_lex=LEX, _table=load_table())
        k = Keys(lambda msg: dispatch(s, msg))
        s.start_input(None, None, disconnected=True)
        ingest_plain(s, text, literals="１２３４、")
        out = []
        for key in keys:
            reply = k.tap("O", ["ctrl"]) if key == "^O" else k.tap(key)
            out.append(reply["composition"])
        self.session = s
        return out

    def test_the_whole_input_then_one_kana_fewer_each_time(self):
        self.assertEqual(self.press("きょうはいいてんきです", [F8] * 6), [
            "ｷｮｳﾊｲｲﾃﾝｷﾃﾞｽ", "ｷｮｳﾊｲｲﾃﾝｷﾃﾞす", "ｷｮｳﾊｲｲﾃﾝｷです", "ｷｮｳﾊｲｲﾃﾝきです",
            "ｷｮｳﾊｲｲﾃんきです", "ｷｮｳﾊｲｲてんきです"])

    def test_ctrl_o_is_f8(self):
        self.assertEqual(self.press("きょうは", ["^O"] * 2), ["ｷｮｳﾊ", "ｷｮｳは"])

    def test_digits_and_symbols_go_with_the_kana_before_them(self):
        for text, expected in (
                ("あい１２", ["ｱｲ12", "ｱい１２", "ｱｲ12"]),
                ("あいう１２", ["ｱｲｳ12", "ｱｲう１２", "ｱいう１２", "ｱｲｳ12"]),
                ("１２あいう", ["12ｱｲｳ", "12ｱｲう", "12ｱいう", "12ｱｲｳ"]),
                ("あ１２いう", ["ｱ12ｲｳ", "ｱ12ｲう", "ｱ12いう", "ｱ12ｲｳ"]),
                ("あいうー、", ["ｱｲｳｰ､", "ｱｲうー、", "ｱいうー、", "ｱｲｳｰ､"]),
                ("あーい、", ["ｱｰｲ､", "ｱｰい、", "ｱｰｲ､"])):
            with self.subTest(text):
                self.assertEqual(self.press(text, [F8] * len(expected)), expected)

    def test_digits_alone(self):
        self.assertEqual(self.press("１２３４", [F8, F8]), ["1234", "1234"])
        self.assertEqual(self.session.phase, "converting")
        self.assertEqual(Keys(lambda msg: dispatch(self.session, msg)).tap(ENTER)["commit"], "1234")

    def test_digits_after_f8_offer_the_number_formats(self):
        self.assertEqual(self.press("１２３４", [F8]), ["1234"])
        k = Keys(lambda msg: dispatch(self.session, msg))
        self.assertIn("1,234", k.tap(SPACE)["candidates"])

    def test_the_caret_does_not_matter(self):
        self.assertEqual(self.press("きょうはいいてんきです", [LEFT] * 3 + [F8] * 3)[3:], [
            "ｷｮｳﾊｲｲﾃﾝｷﾃﾞｽ", "ｷｮｳﾊｲｲﾃﾝｷﾃﾞす", "ｷｮｳﾊｲｲﾃﾝｷです"])

    def test_after_a_conversion_the_focused_clause(self):
        self.assertEqual(self.press("きょうはいいてんきです", [SPACE] + [F8] * 4), [
            "今日はいい天気です", "ｷｮｳﾊいい天気です", "ｷｮｳはいい天気です", "ｷｮうはいい天気です",
            "ｷょうはいい天気です"])
        self.assertEqual(self.press("きょうはいいてんきです", [SPACE, RIGHT] + [F8] * 3)[2:], [
            "今日はｲｲ天気です", "今日はｲい天気です", "今日はｲｲ天気です"])

    def test_another_key_starts_over(self):
        self.assertEqual(self.press("きょうはいいてんきです", [SPACE, F8, F8, RIGHT, LEFT, F8])[1:], [
            "ｷｮｳﾊいい天気です", "ｷｮｳはいい天気です", "ｷｮｳはいい天気です", "ｷｮｳはいい天気です",
            "ｷｮｳﾊいい天気です"])

    def test_not_learned(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "learning.jsonl"
            s = ImeSession(_lex=LEX, _table=load_table(), _learning=LearningStore(path))
            k = Keys(lambda msg: dispatch(s, msg))
            s.start_input(None, None, disconnected=True)
            ingest_plain(s, "きょうは")
            k.tap(SPACE)
            k.tap(F8)
            self.assertEqual(k.tap(ENTER)["commit"], "ｷｮｳﾊ")
            self.assertFalse(path.exists() and path.read_bytes())

    def test_symbols_and_voiced_kana(self):
        self.assertEqual(to_half("ＡＢｃ！　「あ」・ヴ"), "ABc! ｢ｱ｣･ｳﾞ")


if __name__ == "__main__":
    unittest.main()
