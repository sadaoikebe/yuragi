"""When the engine calibrates a slow LM once more (CONVERSION「装置とモデル」)."""
from __future__ import annotations

from argparse import Namespace
import io
import unittest
from unittest import mock

from yuragi.engine import Engine
from yuragi.ime import server
from yuragi.ime.zenz import CALIBRATION_LIMIT_MS


class LmRetryTest(unittest.TestCase):
    """An LM too slow at a busy moment (sign-in) is calibrated once more; a far slower PC
    is not loaded again and again."""

    def retry(self, engine, fastest_ms):
        with mock.patch("sys.stderr", io.StringIO()):
            return engine.lm_retry_after(server.LmTooSlow("too slow", fastest_ms))

    def test_once_more_only_near_the_limit(self):
        engine = Engine(None, Namespace(data_dir=None))
        self.assertIsNone(self.retry(engine, 3 * CALIBRATION_LIMIT_MS))
        self.assertIsNotNone(self.retry(engine, 351))  # the sign-in of 2026-11-20
        self.assertIsNone(self.retry(engine, 351))
        self.assertIsNone(engine.lm_retry_after(RuntimeError("no kernel image")))


if __name__ == "__main__":
    unittest.main()
