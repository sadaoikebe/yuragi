"""Learning as arcs of the lattice (CONVERSION「学習」): the rows a choice
writes, their learned costs and the adjustment on commit, the LM allowance,
suppression and the history file."""
from __future__ import annotations

from contextlib import nullcontext, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.support import Keys, ingest_plain, small_lex
from tests.test_lm_async import TERMINAL
from yuragi.ime import learning_admin
from yuragi.ime.learning import ALLOW_SLACK, Confirmation, LearningStore, default_allow
from yuragi.ime.lm_async import ConnectionPipeline, LmWorker
from yuragi.ime.server import argument_parser, dispatch, load_session
from yuragi.ime.session import ImeSession
from yuragi.ime.zenz import ZenzConverter, ZenzModel, spell
from yuragi.lattice.table import load_table

ENTER, SPACE, LEFT, NEXT, DELETE = 0x0D, 0x20, 0x25, 0x22, 0x2E
NOUN = 1851


class Review:
    """A zenz stand-in: wants `text`; passes a draft that already writes it."""

    def __init__(self, text, *, exact=True, gaps=None):
        self.fix = (spell(text) if isinstance(text, str) else text, exact)
        self.calls = []
        self.measured = []
        self._gaps = gaps

    def reading_nll(self, context, readings):
        return [0.0 for _ in readings]

    def candidate_nll(self, context, candidates):
        return [0.0] * len(candidates)

    def review(self, context, reading, draft, accepted, reachable, allow=()):
        self.calls.append((context, reading, draft, allow))
        text, exact = self.fix
        if spell(draft) == text or not exact and spell(draft).startswith(text):
            return None
        return self.fix

    def gaps(self, context, reading, surface):
        self.measured.append((context, reading, surface))
        return self._gaps(surface) if self._gaps is not None else []


def row(reading, surface, cost, own=None, *, kind="word", parts=None, head=None, lid=NOUN,
        **extra):
    own = cost if own is None else own
    if parts is None and kind == "word":
        parts = ((reading, surface, lid, lid, own),)
    return Confirmation(reading, surface, 1.0, cost, lid, lid, kind, own, parts, head,
                        choice=True, **extra)


class Case(unittest.TestCase):
    lex = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "learning.jsonl"

    def rows(self):
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]

    def store(self):
        return LearningStore(self.path)

    def write(self, *rows):
        self.store()._append(list(rows))

    def session(self, model=None, **kw):
        return ImeSession(_lex=self.lex, _table=load_table(), _learning=self.store(),
                          lm=ZenzConverter(model, **kw) if model else None)

    @staticmethod
    def plain(s, reading):
        s.start_input(None, None, disconnected=True)
        ingest_plain(s, reading, literals="１２、")

    def convert(self, s, reading):
        """Type reading (unambiguous) and convert; the reply."""
        self.plain(s, reading)
        return Keys(lambda msg: dispatch(s, msg)).tap(SPACE)

    @staticmethod
    def select(s, reading, surface):
        """Focus the clause with this reading and select this surface in its list."""
        s.focus = next(i for i, g in enumerate(s.segments) if g.selected.reading == reading)
        s._open_cands()
        stream = s.segments[s.focus].choices
        i = 0
        while stream.ensure(i) and stream.cache[i].surface != surface:
            i += 1
        s._select(i)

    def choose(self, s, text, reading, surface):
        """Convert text, choose surface for the clause with this reading, commit;
        what the conversion showed."""
        shown = self.convert(s, text)["composition"]
        self.select(s, reading, surface)
        dispatch(s, {"op": "down", "vk": ENTER})
        return shown

    def shown(self, s, text):
        composition = self.convert(s, text)["composition"]
        s.reset()
        return composition

    def learned(self, kind, reading, surface):
        return self.store().row((kind, reading, surface))


class ReportTest(Case):
    """The report: キーボード typed on a US keyboard, Space an ambiguous thumb."""
    lex = small_lex("""
きーわーど キーワード 4156
きーぼーど キーボード 4429""")

    def type_keyboard(self, keys):
        keys.plain("k")  # き
        # ー/び, ぼ/わ, ー/び, ど/お: each key inside its own Space press
        for vk in (ord("X"), 0xBE, ord("X"), ord("J")):  # 0xBE: the . key
            keys.send("down", SPACE, step=200)
            keys.send("down", vk, step=20)
            keys.send("up", vk, step=40)
            keys.send("up", SPACE, step=20)
        keys.idle()

    def test_the_chosen_reading_is_converted_the_next_time(self):
        s = ImeSession(_lex=self.lex, _table=load_table(), _learning=self.store())
        keys = Keys(lambda msg: dispatch(s, msg))
        self.type_keyboard(keys)
        self.assertEqual(keys.convert()["composition"], "キーワード")
        reply = keys.tap(SPACE)
        keys.tap(ord("1") + reply["candidates"].index("キーボード"))
        self.assertEqual(keys.tap(ENTER)["commit"], "キーボード")
        self.type_keyboard(keys)
        self.assertEqual(keys.convert()["composition"], "キーボード")


class CostTest(Case):
    lex = small_lex("""
かう 買う 1751
かう 飼う 3107
きかい 機会 0
きかい 機械 0 1841
する する 0
する 刷る 5225
はんが 版画 4000
こうせい 構成 3100
こうせい 校正 5033
こうせい 公正 3717
げんこう 原稿 4713
の の 0 433
を を 0 379
で で 0 349
で デ 100 349
きかん 期間 1000 1931
きかん 機関 1600 1931
せっけい 設計 1000
きかんせっけい 機関設計 2300
さん 酸 600 1931
さん 産 800
えん 円 500 2011
えん 園 700""")

    @classmethod
    def setUpClass(cls):
        # 機械's frequency is in its connection, not in its word cost.
        size = cls.lex.pos_size
        cls.lex.connect[0 * size + 1841] = 1500
        cls.lex.connect[NOUN * size + 2011] = 2000  # 円 does not follow 産

    def test_a_dictionary_word_cheaper_than_the_base_is_beaten(self):
        s = self.session()
        self.assertEqual(self.choose(s, "かう", "かう", "飼う"), "買う")
        self.assertEqual(self.shown(s, "かう"), "飼う")

    def test_a_word_whose_frequency_is_in_its_connection(self):
        s = self.session()
        self.assertEqual(self.choose(s, "きかい", "きかい", "機械"), "機会")
        self.assertEqual(self.shown(s, "きかい"), "機械")

    def test_a_very_cheap_word_is_beaten_only_where_its_pair_comes_again(self):
        s = self.session()
        self.assertEqual(self.choose(s, "はんがをする", "する", "刷る"), "版画をする")
        self.assertEqual(self.shown(s, "する"), "する")  # する is too cheap to beat alone
        self.assertEqual(self.shown(s, "はんがをする"), "版画を刷る")
        # Forgetting the right clause forgets the pair too.
        self.assertTrue(self.store().suppress("する", "刷る"))
        s._learning.sync()
        self.assertEqual(self.shown(s, "はんがをする"), "版画をする")

    def test_choosing_again_raises_the_row_it_rejects(self):
        s = self.session()
        self.assertEqual(self.choose(s, "こうせい", "こうせい", "校正"), "構成")
        first = self.learned("word", "こうせい", "校正")
        self.write(Confirmation(**{**first.__dict__, "allow": 3.0}))
        self.assertEqual(self.choose(s, "こうせい", "こうせい", "公正"), "校正")
        # The LM's allowance went with the rejected row.
        self.assertIsNone(self.learned("word", "こうせい", "校正").allow)
        self.assertEqual(self.shown(s, "こうせい"), "公正")
        # Chosen again: from its base, with the raised one beaten again.
        self.assertEqual(self.choose(s, "こうせい", "こうせい", "校正"), "公正")
        self.assertEqual(self.shown(s, "こうせい"), "校正")

    def test_a_chosen_word_is_lowered_where_one_longer_word_writes_the_text_cheaper(self):
        # 機関設計 is one word too, cheaper than 機関 and 設計: the choice was 機関.
        s = self.session()
        self.assertEqual(self.choose(s, "きかんせっけい", "きかん", "機関"), "期間設計")
        self.assertEqual(self.shown(s, "きかんせっけい"), "機関設計")

    def test_the_clause_is_learned_where_its_changed_word_does_not_bring_it_back(self):
        # 産 for 酸 in 酸円: with 産 alone the conversion would write 産園.
        s = self.session()
        self.assertEqual(self.choose(s, "さんえん", "さんえん", "産円"), "酸円")
        self.assertEqual(self.shown(s, "さんえん"), "産円")

    def test_a_clause_of_particles_only_is_not_learned(self):
        s = self.session()
        self.assertEqual(self.choose(s, "で", "で", "デ"), "で")
        self.assertFalse(self.path.exists() and self.rows())

    def test_no_pair_after_a_literal(self):
        s = self.session()
        self.choose(s, "げんこう、こうせい", "こうせい", "校正")
        self.assertEqual([r["kind"] for r in self.rows()], ["word"])

    def test_a_learned_arc_opens_into_its_words(self):
        # The pair's right clause is its own clause; its left one keeps its words.
        self.write(row("げんこうのこうせい", "原稿の校正", 100, 9851, kind="pair", head=2,
                       parts=(("げんこう", "原稿", NOUN, NOUN, 4713), ("の", "の", 433, 433, 0),
                              ("こうせい", "校正", NOUN, NOUN, 5033))))
        s = self.session()
        reply = self.convert(s, "げんこうのこうせい")
        self.assertEqual([g["surface"] for g in reply["segments"]], ["原稿の", "校正"])
        self.assertEqual([p.surface for p in s.segments[0].selected.words], ["原稿", "の"])

    def test_resizing_converts_with_the_learned_arcs(self):
        self.write(row("こう", "校", 100))
        s = self.session()
        self.convert(s, "こうせい")
        keys = Keys(lambda msg: dispatch(s, msg))
        resized = keys.tap(LEFT, mods=["shift"])
        self.assertEqual([g["surface"] for g in resized["segments"]], ["こうせ", "い"])
        keys.tap(LEFT, mods=["shift"])
        self.assertEqual(keys.tap(SPACE)["segments"][0]["surface"], "校")


class AllowanceTest(Case):
    lex = CostTest.lex

    def test_a_commit_measures_the_allowance_the_lm_needed(self):
        # The LM trails 校 by 2.5 nats at its first byte; 正 is its own pick.
        model = Review("校正", gaps=lambda surface: [(0, 2.5), (3, 0.0)])
        s = self.session(model)
        self.assertEqual(self.choose(s, "こうせい", "こうせい", "公正"), "校正")
        self.assertEqual(self.learned("word", "こうせい", "公正").allow, 2.5 + ALLOW_SLACK)

    def test_nothing_is_written_when_the_lm_has_no_quarrel_or_is_absent(self):
        s = self.session(Review("構成", gaps=lambda surface: [(0, 0.0), (3, 0.0)]))
        self.choose(s, "こうせい", "こうせい", "公正")
        self.assertIsNone(self.learned("word", "こうせい", "公正").allow)
        self.path.write_bytes(b"")
        s = self.session()
        self.choose(s, "こうせい", "こうせい", "公正")
        self.assertIsNone(self.learned("word", "こうせい", "公正").allow)

    def test_a_chosen_again_row_keeps_its_allowance(self):
        model = Review("校正", gaps=lambda surface: [(0, 2.5)])
        s = self.session(model)
        self.choose(s, "こうせい", "こうせい", "公正")
        learned = self.learned("word", "こうせい", "公正")
        self.write(Confirmation(**{**learned.__dict__, "cost": learned.own}))  # as if it lost
        s.lm = None
        s._learning.sync()
        self.assertEqual(self.choose(s, "こうせい", "こうせい", "公正"), "構成")
        self.assertEqual(self.learned("word", "こうせい", "公正").allow, 2.5 + ALLOW_SLACK)

    def test_the_review_passes_the_learned_arcs_allowance(self):
        self.write(row("こうせい", "公正", 100, 3717, allow=4.0),
                   row("げんこう", "原稿", 100, 4713))
        model = Review("公正")
        s = self.session(model)
        self.convert(s, "げんこうのこうせい")
        allow = model.calls[-1][3]
        # (start, end, nats) of each learned arc of the draft, in bytes
        self.assertEqual(allow, ((0, 6, default_allow("げんこう")), (9, 15, 4.0)))

    def test_the_model_lets_a_draft_token_stand_within_the_allowance(self):
        model = ZenzModel.__new__(ZenzModel)
        model.torch = SimpleNamespace(inference_mode=nullcontext)
        model.tok = SimpleNamespace(encode=lambda text, *, add_special_tokens: list(map(ord, text)))
        model.bytes = {ord(c): c.encode() for c in "あいか"}
        model.eos = 0
        a, i, ka = map(ord, "あいか")
        logits = {a: 5.0, ka: 8.0, i: 1.0}
        model._guesses = lambda text, ids: [([a], logits), ([ka, i], logits)]
        review = lambda allow: model.review("", "あい", "あい", b"", allow=allow)
        self.assertEqual(review(()), ("あか".encode(), False))
        self.assertIsNone(review(((3, 6, 7.5),)))  # か leads い by 7 nats
        self.assertEqual(review(((3, 6, 7.0),)), ("あか".encode(), False))
        self.assertEqual(review(((0, 3, 9.0),)), ("あか".encode(), False))  # い is not in the arc

    def test_the_engine_measures_after_the_commit_on_its_worker(self):
        model = Review("校正", gaps=lambda surface: [(0, 2.5)])
        worker = LmWorker(lambda: ZenzConverter(model), self.lex)
        self.addCleanup(lambda: (worker.stop(), worker.thread.join(5)))
        self.assertTrue(worker.wait_until_loaded())
        s = ImeSession(_lex=self.lex, _table=load_table(), _learning=self.store())
        pipe = ConnectionPipeline(s, worker, prefetch="off")
        keys = Keys(pipe.handle)
        self.plain(s, "こうせい")
        reply = keys.tap(SPACE)
        while reply["pending"]:
            pipe.job.done.wait(5)
            reply = pipe.handle(TERMINAL)
        self.assertEqual(reply["composition"], "校正")
        keys.tap(SPACE)
        keys.tap(ord("1") + s.candidates.index("公正"))
        self.assertEqual(keys.tap(ENTER)["commit"], "公正")
        self.assertIsNone(self.learned("word", "こうせい", "公正").allow)  # the commit did not wait
        self.assertTrue(pipe.chores[0].done.wait(5))
        pipe.handle(TERMINAL)
        self.assertEqual(self.learned("word", "こうせい", "公正").allow, 2.5 + ALLOW_SLACK)


class HistoryFileTest(Case):
    lex = CostTest.lex

    def test_learning_off_ignores_history_and_does_not_record_a_choice(self):
        parser = argument_parser()

        def open_candidates(learning):
            args = parser.parse_args([
                "--learning", learning, "--learning-file", str(self.path),
                "--personal-file", str(self.path.with_name("personal.jsonl")),
                "--prediction", "off",
            ])
            session = load_session(args, lex=self.lex)
            keys = Keys(lambda msg: dispatch(session, msg))
            for key in "RAGL":  # こうせい
                keys.tap(key)
            keys.tap(SPACE)
            return keys, keys.tap(SPACE)["candidates"]

        enabled, original = open_candidates("on")
        enabled.tap("2")
        self.assertEqual(enabled.tap(ENTER)["commit"], original[1])
        recorded = self.path.read_bytes()
        self.assertTrue(recorded)
        self.assertEqual(open_candidates("on")[1][0], original[1])

        disabled, candidates = open_candidates("off")
        self.assertEqual(candidates[0], original[0])
        disabled.tap("3")
        self.assertEqual(disabled.tap(ENTER)["commit"], original[2])
        self.assertEqual(self.path.read_bytes(), recorded)

    def test_compaction_keeps_the_latest_row_of_each_key(self):
        # From before choices were told apart (no "choice"): never used, gone.
        legacy = dict(reading="こうせい", surface="厚生", timestamp=1000, cost=5200,
                      lid=NOUN, rid=NOUN)
        self.path.write_text(json.dumps(legacy, ensure_ascii=False) + "\n", encoding="utf-8")
        for cost in (900, 800, 700):
            self.write(row("こうせい", "校正", cost, 5033),
                       row("こうせい", "校正", cost, 5033, kind="span", parts=None))
        self.write(row("げんこうのこうせい", "原稿の校正", 600, 9851, kind="pair", head=1,
                       parts=(("げんこうの", "原稿の", NOUN, 433, 4714),
                              ("こうせい", "校正", NOUN, NOUN, 5033))))
        store = self.store()
        before = (store.records(), list(store.snapshot().learned()))
        self.assertEqual(store.compact_if_needed(min_lines=0), (8, 3))
        store = self.store()
        self.assertEqual((store.records(), list(store.snapshot().learned())), before)
        self.assertEqual({(r["kind"], r["cost"]) for r in self.rows()},
                         {("word", 700), ("span", 700), ("pair", 600)})

    def test_compaction_waits_until_more_than_half_the_rows_can_go(self):
        self.write(row("こうせい", "校正", 900, 5033))
        for _ in range(3):
            self.write(row("こうせい", "構成", 900, 3100))
        before = self.path.read_bytes()  # 4 rows, 2 to keep
        self.assertIsNone(self.store().compact_if_needed(min_lines=0))
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_failed_append_does_not_stop_the_commit_and_the_choice_is_learned_later(self):
        s = self.session()
        self.choose(s, "こうせい", "こうせい", "校正")
        store = s._learning
        view = store.snapshot()

        def partial_write(rows):
            with self.path.open("ab") as out:
                out.write(b'{"reading":')
            raise OSError("append failed")

        with patch.object(store, "_append", side_effect=partial_write):
            with redirect_stderr(io.StringIO()):
                self.choose(s, "こうせい", "こうせい", "公正")
        self.assertEqual(store.records(), list(view.learned()))
        self.choose(s, "こうせい", "こうせい", "公正")
        self.assertIsNotNone(self.learned("word", "こうせい", "公正"))

    def test_the_window_lists_a_pair_as_one_row_and_forgets_it(self):
        self.write(row("げんこうのこうせい", "原稿の校正", 600, 9851, kind="pair", head=1,
                       parts=(("げんこうの", "原稿の", NOUN, 433, 4714),
                              ("こうせい", "校正", NOUN, NOUN, 5033))))
        pairs = learning_admin.pairs(self.store())
        self.assertEqual([(p.reading, p.surface) for p in pairs],
                         [("げんこうのこうせい", "原稿の校正")])
        self.assertTrue(learning_admin.forget(self.path, "げんこうのこうせい", "原稿の校正"))
        self.assertEqual(learning_admin.pairs(self.store()), [])


class KanaPreferenceTest(Case):
    """A word put back into kana stays kana in every context, even where the LM writes it."""
    lex = small_lex("""
ぼく 僕 1354
ぼく ぼく 2425
けっこう 結構 2288
が が 0 332
を を 0 379
で で 0 349""")

    def convert_lm(self, reading, draft):
        s = self.session(Review(draft))
        keys = Keys(lambda msg: dispatch(s, msg))
        self.plain(s, reading)
        return s, keys, keys.tap(SPACE)

    def pick(self, s, keys, surface):
        reply = keys.tap(SPACE)
        while surface not in reply["candidates"] and reply["has_next_page"]:
            reply = keys.tap(NEXT)
        keys.tap(ord("1") + reply["candidates"].index(surface))
        keys.commit()

    def test_kana_choice_outlasts_the_lm_until_the_spelling_is_chosen_again(self):
        s, keys, shown = self.convert_lm("ぼくが", "僕が")
        self.assertEqual(shown["composition"], "僕が")
        self.pick(s, keys, "ぼくが")

        s, keys, other = self.convert_lm("ぼくを", "僕を")  # the LM writes 僕
        self.assertEqual(other["composition"], "ぼくを")
        self.pick(s, keys, "僕を")
        s, keys, again = self.convert_lm("ぼくが", "僕が")
        self.assertEqual(again["composition"], "僕が")

    def test_kana_row_of_a_word_without_a_kana_entry(self):
        s, keys, shown = self.convert_lm("けっこうで", "結構で")
        self.assertEqual(shown["composition"], "結構で")
        self.pick(s, keys, "けっこうで")  # the kana row: no dictionary path

        s, keys, other = self.convert_lm("けっこうが", "結構が")
        self.assertEqual(other["composition"], "けっこうが")
        keys.tap(SPACE)  # the window opens on the next row
        self.assertEqual(keys.tap("1")["composition"], "けっこうが")
        self.assertEqual(keys.tap(DELETE, mods=["ctrl"])["composition"], "結構が")
        s, keys, forgotten = self.convert_lm("けっこうが", "結構が")
        self.assertEqual(forgotten["composition"], "結構が")

    def test_compaction_keeps_the_kana_after_a_later_row_of_the_same_pair(self):
        base = dict(reading="ぼく", surface="ぼく", timestamp=1000, cost=2425, lid=NOUN,
                    rid=NOUN, choice=True, word=True)
        lines = [{**base, "over": "僕"}] + [base] * 4
        self.path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines),
                             encoding="utf-8")
        self.assertEqual(self.store().compact_if_needed(min_lines=0), (5, 2))
        _, _, shown = self.convert_lm("ぼくが", "僕が")
        self.assertEqual(shown["composition"], "ぼくが")


if __name__ == "__main__":
    unittest.main()
