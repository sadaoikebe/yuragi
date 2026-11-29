"""Personal word list persistence and its effect on conversion."""
from __future__ import annotations

from array import array
from pathlib import Path
import tempfile
import unittest

from tests.test_document_context import ENTER, SPACE
from tests.support import Keys
from yuragi.ime.personal import DEFAULT_COST, PersonalLexicon, add_word, read_words, remove_word, scan_words
from yuragi.ime.server import argument_parser, dispatch, load_session
from yuragi.ime.session import ImeSession
from yuragi.lattice.mozc_dict import Entry, MozcLex, pos_ids


class TempFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "personal.jsonl"

    def tearDown(self):
        self.dir.cleanup()


class PersonalFileTest(TempFile):
    def test_lines_that_are_not_words_are_skipped_and_a_bom_hides_nothing(self):
        rows = ['{"reading":"かか","surface":"花歌"}', '{"reading":"かか","surface":"佳歌","pos":"名刺"}',
                '{"reading":"かか","surface":"課歌","cost":1e999}', '{"reading":"かか"', '# メモ']
        self.path.write_text("\ufeff" + "\n".join(rows) + "\n", encoding="utf-8")
        words, skipped = scan_words(self.path)
        self.assertEqual(([w.surface for w in words], skipped), (["花歌"], 3))

    def test_registering_and_removing_keep_the_lines_that_are_not_theirs(self):
        mine = ["# メモ", '{"reading":"かか","surface":"佳歌","pos":"名刺"}', '{"reading":"かか"']
        self.path.write_text("\n".join([*mine, '{"reading":"かか","surface":"花歌"}']) + "\n", encoding="utf-8")
        add_word(self.path, "きき", "機器")
        add_word(self.path, "かか", "花歌", cost=100)  # the row is replaced, not doubled
        self.assertEqual([(w.surface, w.cost) for w in read_words(self.path)], [("機器", DEFAULT_COST), ("花歌", 100)])
        self.assertTrue(remove_word(self.path, "かか", "花歌"))
        self.assertFalse(remove_word(self.path, "かか", "花歌"))
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines()[:3], mine)
        self.assertEqual([w.surface for w in read_words(self.path)], ["機器"])

    def test_a_word_that_cannot_be_typed_is_not_registered(self):
        for reading, surface, pos in (("oyayubi", "親指", "名詞"), ("オヤユビ", "親指", "名詞"),
                                      ("おやゆび", "", "名詞"), ("おやゆび", "親指", "動詞")):
            with self.subTest(reading=reading, surface=surface, pos=pos):
                with self.assertRaises(ValueError):
                    add_word(self.path, reading, surface, pos)
        self.assertFalse(self.path.exists())

    def test_personal_word_appears_in_conversion_until_removed(self):
        size = pos_ids().noun + 1
        lex = MozcLex({}, set(), array("h", [0]) * (size * size), size)
        session = ImeSession(_lex=lex,
                             personal=PersonalLexicon(self.path), prediction="off")
        session.load()
        keys = Keys(lambda msg: dispatch(session, msg))

        add_word(self.path, "かか", "花歌")
        session._sync_personal()
        keys.tap("W")
        keys.tap("W")
        self.assertEqual(keys.tap(SPACE)["composition"], "花歌")
        self.assertEqual(keys.tap(ENTER)["commit"], "花歌")

        remove_word(self.path, "かか", "花歌")
        session._sync_personal()
        keys.tap("W")
        keys.tap("W")
        self.assertEqual(keys.tap(SPACE)["composition"], "かか")

    def test_registering_a_known_word_while_typing_puts_it_first(self):
        size = pos_ids().noun + 1
        noun = pos_ids().noun
        lex = MozcLex({"かか": [Entry("佳歌", "かか", noun, noun, 3000),
                               Entry("花歌", "かか", noun, noun, 5000)]},
                      {"か", "かか"}, array("h", [0]) * (size * size), size)
        session = ImeSession(_lex=lex, personal=PersonalLexicon(self.path), prediction="off")
        session.load()
        keys = Keys(lambda msg: dispatch(session, msg))
        keys.tap("W")
        self.assertEqual(keys.tap("W")["composition"], "佳歌")
        add_word(self.path, "かか", "花歌")  # the default cost is below 佳歌's
        session._sync_personal()
        self.assertEqual(keys.tap(SPACE)["composition"], "花歌")

    def test_conversion_survives_an_unreadable_personal_dictionary(self):
        size = pos_ids().noun + 1
        lex = MozcLex({}, set(), array("h", [0]) * (size * size), size)
        args = argument_parser().parse_args([
            "--personal-file", str(self.path), "--learning", "off", "--prediction", "tab",
        ])
        self.path.mkdir()  # stat works, but the directory cannot be read as a file
        session = load_session(args, lex=lex)
        keys = Keys(lambda msg: dispatch(session, msg))

        self.assertEqual(keys.tap("W")["composition"], "か")
        self.assertEqual(keys.tap(ENTER)["commit"], "か")

        def convert():
            session._sync_personal()
            keys.tap("W")
            keys.tap("W")
            keys.tap(SPACE)
            return keys.tap(ENTER)["commit"]

        self.path.rmdir()
        add_word(self.path, "かか", "花歌")
        self.assertEqual(convert(), "花歌")

        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(convert(), "花歌")

        self.path.rmdir()
        add_word(self.path, "かか", "佳歌")
        self.assertEqual(convert(), "佳歌")

if __name__ == "__main__":
    unittest.main()
