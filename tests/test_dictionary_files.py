"""The dictionary's files on disk: the cache the engine starts from."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import pickle
import tempfile
import unittest
from unittest.mock import patch

from tools.eval import fetch_mozc_dict
from yuragi.ime.bunsetsu import candidates
from yuragi.lattice import mozc_dict
from yuragi.lattice.table import load_table, reverse_table
from tests.support import small_lex


class Files(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)


class DownloadTest(Files):
    def test_retry_keeps_existing_files_and_replaces_an_interrupted_download(self):
        existing = self.dir / "dictionary00.txt"
        existing.write_bytes(b"existing")
        missing = self.dir / "symbol.tsv"

        upstream = {"symbol/symbol.tsv": b"symbols", "single_kanji/single_kanji.tsv": b"kanji"}
        interrupted = False

        def download(url, path):
            nonlocal interrupted
            self.assertFalse(url.endswith("/dictionary00.txt"), "re-downloaded an existing file")
            if url.endswith("/symbol.tsv") and not interrupted:
                interrupted = True
                Path(path).write_bytes(b"partial")
                raise OSError("connection lost")
            source = url.rsplit("/data/", 1)[-1]
            Path(path).write_bytes(upstream.get(source, b"other"))

        args = ["--out", str(self.dir)]
        with patch("urllib.request.urlretrieve", download), redirect_stdout(io.StringIO()):
            with self.assertRaises(OSError):
                fetch_mozc_dict.main(args)
            self.assertFalse(missing.exists())
            fetch_mozc_dict.main(args)
        with patch("urllib.request.urlretrieve", side_effect=AssertionError("unexpected download")):
            fetch_mozc_dict.main(args)
        self.assertEqual(existing.read_bytes(), b"existing")
        for name, expected in (("symbol.tsv", b"symbols"), ("single_kanji.tsv", b"kanji")):
            path = self.dir / name
            self.assertTrue(path.is_file(), f"missing download: {name}")
            self.assertEqual(path.read_bytes(), expected)


class CacheTest(Files):
    def test_first_start_and_restart_offer_words_and_both_candidate_tables(self):
        for name in mozc_dict.LOADER_FILES:
            (self.dir / name).touch()
        (self.dir / "dictionary00.txt").write_text("ぼく\t1\t1\t100\t僕\n", encoding="utf-8")
        (self.dir / "connection_single_column.txt").write_text("2\n0\n1\n1\n1\n", encoding="utf-8")
        (self.dir / "symbol.tsv").write_text("POS\tCHAR\tReading\n記号\t☆\tぼく\n", encoding="utf-8")
        (self.dir / "single_kanji.tsv").write_text("ぼく\t木\n", encoding="utf-8")
        keys = reverse_table(load_table())
        tokens = [keys[c] for c in "ぼく"]
        with patch.object(mozc_dict, "DICT_DIR", self.dir), patch.object(
                mozc_dict, "CACHE_DIR", self.dir / "cache"), redirect_stderr(io.StringIO()):
            for start in ("first", "restart"):
                with self.subTest(start=start):
                    lex = mozc_dict.load_lex()
                    rows = {c.surface for c in candidates(tokens, lex, 0, 0)}
                    self.assertLessEqual({"僕", "木", "☆"}, rows)

    def test_a_written_cache_reads_back_the_same(self):
        lex = small_lex("き 木 300\nき 気 400\nきしゃ 記者 1000")
        cache = self.dir / "new" / "lex.pkl"  # the folder is made on the first run
        mozc_dict.write_cache(cache, lex)
        self.assertEqual([p.name for p in cache.parent.iterdir()], ["lex.pkl"])  # no temporary file left
        back = mozc_dict.read_cache(cache)
        self.assertEqual((back.by_reading, back.prefixes, back.connect, back.pos_size),
                         (lex.by_reading, lex.prefixes, lex.connect, lex.pos_size))

    def test_a_cache_that_cannot_be_used_is_built_again(self):
        """Written halfway, emptied by a full disk, or left by another version."""
        cache = self.dir / "lex.pkl"
        self.assertIsNone(mozc_dict.read_cache(cache))  # none yet: nothing to say
        mozc_dict.write_cache(cache, small_lex("き 木 300"))
        whole = cache.read_bytes()
        for label, data in (("empty", b""), ("cut", whole[:len(whole) // 2]), ("not a cache", b"hello"),
                            ("another shape", pickle.dumps((1, 2, 3)))):
            with self.subTest(label), redirect_stderr(io.StringIO()) as log:
                cache.write_bytes(data)
                self.assertIsNone(mozc_dict.read_cache(cache))
                self.assertIn("rebuilding", log.getvalue())


if __name__ == "__main__":
    unittest.main()
