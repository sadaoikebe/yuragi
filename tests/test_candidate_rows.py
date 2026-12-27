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

VK_SPACE, VK_NEXT, VK_EISU = 0x20, 0x22, 0xF0
VK_F6, VK_F9, VK_F10 = 0x75, 0x78, 0x79
NOW = datetime(2026, 11, 12, 9, 30)  # a Thursday


def rows_of(keys):
    """Convert, open the candidate window: its first page."""
    keys.convert()
    return keys.tap(VK_SPACE)["candidates"]


class CandidateRowsTest(unittest.TestCase):
    def pages(self, keys):
        """Open the converted clause's candidates and page through them."""
        page = keys.tap(VK_SPACE)
        while True:
            yield page
            if not page["has_next_page"]:
                return
            previous = page["candidate_page"]
            page = keys.tap(VK_NEXT)
            self.assertGreater(page["candidate_page"], previous)

    def choose(self, keys, target):
        """Cycle the focused clause without assuming candidate order."""
        seen = set()
        while keys.s.composition != target:
            shown = keys.tap(VK_SPACE)["composition"]
            if shown in seen:
                self.fail(f"Could not select {target}")
            seen.add(shown)

    def choose_and_commit(self, keys, target):
        self.choose(keys, target)
        self.assertEqual(keys.tap(13)["commit"], target)

    def conversions(self, lex):
        """Use a fresh session for each conversion, sharing only the history file."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "learning.jsonl"

        def convert(text):
            s = ImeSession(_lex=lex, _learning=LearningStore(path))
            ingest_plain(s, text, literals="０１２３４５６７８９～")
            k = Keys(s)
            k.convert()
            return k

        return convert

    def test_symbol_does_not_compete_with_a_word_learned_in_the_same_commit(self):
        # 格好 should beat 括弧 on its own, without splitting the cheaper カッコいい.
        lex = small_lex("かっこ 括弧 1000\nかっこ 格好 2000\nいい 良い 100\nかっこいい カッコいい 400")
        lex.symbols = {"かっこ": ("（）",)}
        alone = self.conversions(lex)
        self.choose_and_commit(alone("かっこ"), "格好")
        convert = self.conversions(lex)
        k = convert("かっこ１かっこ")
        self.choose(k, "（）１括弧")
        k.tap(0x27)  # Right to the number
        k.tap(VK_F10)
        k.tap(0x27)
        self.choose_and_commit(k, "（）1格好")
        self.assertEqual(convert("２かっこ").s.composition, "2格好")
        self.assertEqual(convert("かっこ").tap(VK_SPACE)["composition"], "（）")
        self.assertEqual(convert("かっこいい").s.composition, alone("かっこいい").s.composition)

    def test_only_consistent_number_choices_update_the_sentence_format(self):
        convert = self.conversions(small_lex("えん 円 100 2011"))
        self.choose_and_commit(convert("１２３４えん"), "1,234円")
        k = convert("１２３４～５６７８")
        k.tap(VK_F10)
        k.tap(0x23)  # End
        k.tap(VK_F9)
        self.assertEqual(k.tap(13)["commit"], "1234～５６７８")
        self.assertEqual(convert("２３４５えん").s.composition, "2,345円")

        k = convert("１２３４～５６７８")
        k.tap(VK_F10)
        k.tap(0x23)
        k.tap(VK_F10)
        self.assertEqual(k.tap(13)["commit"], "1234～5678")
        self.assertEqual(convert("２３４５えん").s.composition, "2345円")

    def test_digit_keys_offer_formats_for_the_whole_number(self):
        for text in ("１２３４", "1234", "1,234", "千二百三十四", "１，２３４", "一二三四"):
            with self.subTest(text=text):
                k = Keys(kana_session())
                for digit in "1234":
                    k.tap(digit)
                k.convert()
                self.choose_and_commit(k, text)

    def test_numpad_digits_offer_spellings_of_the_whole_number(self):
        keys = Keys(kana_session())
        for vk in (0x61, 0x62):  # Numpad 1, 2
            keys.tap(vk)
        self.assertIn("十二", rows_of(keys))

    def test_learned_grouping_keeps_input_and_partial_commit_boundaries(self):
        lex = small_lex("えん 円 100 2011\nえん 縁 300")
        with tempfile.TemporaryDirectory() as directory:
            learning = LearningStore(Path(directory) / "learning.jsonl")

            def enter(text):
                s = ImeSession(_lex=lex, _learning=learning)
                ingest_plain(s, text, literals="０１２３４５６７８９")
                return Keys(s)

            k = enter("１２３４えん")
            k.convert()
            self.choose_and_commit(k, "1,234円")
            self.assertEqual(enter("００７えん").convert()["composition"], "００７円")

            k = enter("５６７８えん")
            self.assertEqual(k.s.composition, "５６７８えん")
            self.assertEqual(k.convert()["composition"], "5,678円")
            self.assertEqual(k.ctrl_down()["commit"], "5,678")
            self.choose_and_commit(k, "縁")  # Both kana must still be available for conversion.

    def test_conversion_starts_on_the_leading_symbol_with_or_without_digits(self):
        for suffix in ("", "２"):
            with self.subTest(suffix=suffix):
                k = Keys(kana_session())
                ingest_plain(k.s, "「か" + suffix, literals="「２")
                k.convert()
                self.choose_and_commit(k, "[か" + suffix)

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
        self.choose_and_commit(k, "1,234か")

    def test_alnum_mode_digits_stay_as_typed_after_returning_to_hiragana(self):
        lex = small_lex("か 課 100\nか 蚊 1000\nえん 円 100 2011")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "learning.jsonl"
            s = ImeSession(_table=load_table(), _lex=lex, _learning=LearningStore(path))
            ingest_plain(s, "１２３４えん", literals="０１２３４５６７８９～")
            k = Keys(s)
            k.convert()
            self.choose_and_commit(k, "1,234円")

            s = ImeSession(_table=load_table(), _lex=lex, _learning=LearningStore(path))
            k = Keys(s)
            k.letters("w")  # か
            k.press(VK_EISU, ["shift"])  # 英数 mode
            for digit in "5678":
                k.tap(digit)
            k.send("set_mode", mode="hiragana")
            self.assertEqual(k.tap(VK_SPACE)["composition"], "課5678")

    def test_standalone_number_and_number_in_a_sentence_remember_different_choices(self):
        convert = self.conversions(small_lex("ねん 年 100 2011\nえん 円 100 2011"))
        self.choose_and_commit(convert("２０２６"), "2,026")
        k = convert("２０２６ねん")
        k.tap(VK_F10)
        self.assertEqual(k.ctrl_down()["commit"], "2026")
        self.assertEqual(k.tap(13)["commit"], "年")
        self.assertEqual(convert("２０２７").s.composition, "2,027")
        self.assertEqual(convert("２０２７ねん").s.composition, "2027年")
        self.assertEqual(convert("２０２７えん").s.composition, "2027円")

    def test_single_kanji_for_alternate_reading_without_a_dictionary_word(self):
        lex = small_lex("わく 枠 100")
        lex.single_kanji = {"わく": "枠惑", "ぼく": "木惑"}
        keys = Keys(kana_session(lex))
        keys.down(VK_SPACE)
        keys.tap(0xBE)  # period: ぼ or わ
        keys.up(VK_SPACE)
        keys.plain("i")  # く
        self.assertEqual(keys.convert()["composition"], "枠")
        rows = []
        for page in self.pages(keys):
            rows.extend(page["candidates"])
            if "木" in page["candidates"]:
                row = page["candidates"].index("木")
                self.assertEqual(page["candidate_notes"][row], "単漢字")
        self.assertEqual(rows.count("惑"), 1)  # shared by both readings
        self.choose(keys, "木")
        self.assertEqual(keys.s.segments[keys.s.focus].selected.reading, "ぼく")
        self.assertEqual(keys.tap(13)["commit"], "木")

    def test_merged_candidates_keep_dictionary_learning(self):
        lex = small_lex("めぐみ 恵み 100\nめぐみ 恵 200\nめぐみ めぐみ 300")
        lex.single_kanji = {"めぐみ": "恵み恩"}
        convert = self.conversions(lex)
        keys = convert("めぐみ")
        self.assertEqual(keys.s.composition, "恵み")
        rows = [text for page in self.pages(keys) for text in page["candidates"]]
        self.assertIn("恩", rows)
        self.assertEqual(rows.count("恵"), 1)  # dictionary and single kanji
        self.assertEqual(rows.count("めぐみ"), 1)  # dictionary and kana
        self.assertNotIn("み", rows)
        self.choose_and_commit(keys, "恵")
        keys = convert("めぐみ")
        self.assertEqual(keys.s.composition, "恵")
        keys.tap(VK_F6)
        self.assertEqual(keys.tap(13)["commit"], "めぐみ")
        self.assertEqual(convert("めぐみ").s.composition, "めぐみ")

    def test_relative_dates_follow_the_clock(self):
        lex = MozcLex({"あした": [Entry("明日", "あした", 1, 1, 100)],
                       "ことし": [Entry("今年", "ことし", 1, 1, 100)]},
                      {"あ", "あし", "あした", "こ", "こと", "ことし"}, [0] * 4, 2)

        def dates(reading):
            keys = Keys(ImeSession(_lex=lex, clock=lambda: NOW))
            type_plain(keys.s, reading)
            keys.convert()
            found = set()
            for _ in self.pages(keys):
                found.update(row.surface for row in keys.s.rows if row.kind == "date")
            return found

        self.assertLessEqual({
            "2026/11/13", "2026-11-13", "2026年11月13日",
            "11月13日", "11/13", "令和8年11月13日", "金曜日"}, dates("あした"))
        self.assertLessEqual({"2026年", "令和8年"}, dates("ことし"))

    def test_a_typed_symbol_comes_first_then_its_half_width_form(self):
        cases = [(("1", ["shift"]), ["！", "!"]),
                 ((0x6B, []), ["+"])]  # Numpad + already types the half-width form
        for (key, mods), rows in cases:
            with self.subTest(key=key, mods=mods):
                keys = Keys(kana_session())
                self.assertEqual(keys.tap(key, mods)["composition"], rows[0])
                self.assertEqual(rows_of(keys)[:len(rows)], rows)


if __name__ == "__main__":
    unittest.main()
