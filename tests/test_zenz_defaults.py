"""Building the zenz converter: device choice and fallback. No torch: the
model and torch are stand-ins.
"""
from __future__ import annotations

from argparse import Namespace
import io
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

from yuragi.engine import Engine
from yuragi.ime import loading, server, zenz


class DeviceStartupTest(unittest.TestCase):
    def setUp(self):
        self.devices = 2
        self.placement_failures = set()
        self.warmup_failures = set()
        self.placed = []
        self.warmed = []
        self.model_loads = []
        torch = SimpleNamespace(
            cuda=SimpleNamespace(device_count=lambda: self.devices),
            set_num_threads=lambda threads: None,
        )

        def place(device):
            self.placed.append(device)
            if device in self.placement_failures:
                raise RuntimeError("model placement failed")
            return SimpleNamespace(eval=lambda: None)

        def load_model(name, **options):
            self.model_loads.append(options)
            return SimpleNamespace(to=place)

        tokenizer = SimpleNamespace(
            eos_token_id=1, byte_decoder={"a": 97}, get_vocab=lambda: {"a": 0},
        )
        transformers = SimpleNamespace(
            AutoModelForCausalLM=SimpleNamespace(from_pretrained=load_model),
            GPT2Tokenizer=SimpleNamespace(from_pretrained=lambda *a, **kw: tokenizer),
        )
        self.enterContext(mock.patch.dict(sys.modules, {"torch": torch, "transformers": transformers}))
        self.enterContext(mock.patch.object(zenz, "usable_cpus", return_value=8))
        self.enterContext(mock.patch.object(zenz.ZenzModel, "review", autospec=True,
                                            side_effect=self.warm_up))
        self.enterContext(mock.patch("sys.stderr", new_callable=io.StringIO))

    def warm_up(self, model, *_):
        self.warmed.append(model.device)
        if model.device in self.warmup_failures:
            raise RuntimeError("model inference failed")

    def build(self, *argv):
        return loading.build_converter(
            vars(server.argument_parser().parse_args(argv)))

    def test_a_device_that_fails_hands_over_to_the_next(self):
        # Only the fallback loop is real here: the failures are stand-ins.
        with self.subTest("placement fails on the only GPU: reload on the CPU"):
            self.devices = 1
            self.placement_failures = {"cuda:0"}
            converter = self.build()
            self.assertEqual(converter.model.device, "cpu")
            self.assertFalse(converter.rank_candidates)
            self.assertEqual(self.placed, ["cuda:0", "cpu"])
            self.assertEqual(len(self.model_loads), 2)
            self.assertTrue(all(o["local_files_only"] for o in self.model_loads))  # no network
            self.assertEqual(self.warmed, ["cpu"])

        with self.subTest("the engine's warm-up conversion fails on a GPU: the next GPU"):
            self.devices = 2
            self.placement_failures, self.warmed = set(), []
            conversions = []

            def convert(lex, converter):
                device = converter.model.device
                conversions.append(device)
                if device == "cuda:0":
                    raise RuntimeError("warm-up conversion failed")

            engine = Engine(None, Namespace(data_dir=None))
            engine.loaded = SimpleNamespace(_lex=object())
            engine.layouts = {None: SimpleNamespace(table={"keys": {}})}
            request = SimpleNamespace(decode=convert)
            settings = vars(server.argument_parser().parse_args([]))
            converter = engine.load_lm(settings, request)
            self.assertEqual(converter.model.device, "cuda:1")
            self.assertEqual(self.warmed, ["cuda:0", "cuda:1"])
            self.assertEqual(conversions, ["cuda:0", "cuda:1"])

        with self.subTest("a device named on the command line is not replaced"):
            self.placed, self.warmed = [], []
            self.warmup_failures = {"cuda"}
            with self.assertRaisesRegex(RuntimeError, "model inference failed"):
                self.build("--lm-device", "cuda")
            self.assertEqual(self.placed, ["cuda"])
            self.assertEqual(self.warmed, ["cuda"])


if __name__ == "__main__":
    unittest.main()
