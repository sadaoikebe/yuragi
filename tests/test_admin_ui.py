"""The settings window's work (AdminModel) and its line to the broker."""
from __future__ import annotations

from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from yuragi.ime import broker_client, config
from yuragi.ime.admin_ui import SETTINGS, AdminModel


def choice(name: str, value) -> int:
    return list(SETTINGS[name].values).index(value)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.config = self.dir / "config.json"
        self.learning = self.dir / "learning.jsonl"
        self.personal = self.dir / "personal_lexicon.jsonl"
        # Never the broker of the machine running the tests: no broker by default.
        self.broker = {"status": None, "retry": False, "reload_data": None}
        for name in ("status", "retry", "reload_data"):
            patcher = mock.patch.object(broker_client, name,
                                        side_effect=lambda *a, n=name: self.broker[n])
            patcher.start()
            self.addCleanup(patcher.stop)
        self.model = AdminModel(runtime_dir=self.dir)


class SettingsTest(Base):
    def test_saving_one_setting_keeps_what_another_version_wrote(self):
        self.config.write_text('{"learning": "off", "a_later_setting": "x"}', encoding="utf-8")
        self.assertTrue(self.model.set_setting("lm_rescore", choice("lm_rescore", False)).ok)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")),
                         {"learning": "off", "a_later_setting": "x", "lm_rescore": False})

    def test_a_broken_config_file_is_not_used_and_not_overwritten(self):
        self.config.write_text('{"learning":', encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(config.load(self.config), config.DEFAULTS)
        self.assertFalse(self.model.set_setting("lm_rescore", choice("lm_rescore", False)).ok)
        self.assertEqual(self.config.read_text(encoding="utf-8"), '{"learning":')


class ModelTest(Base):
    def test_promoting_a_registered_word_keeps_its_pos_and_cost(self):
        self.personal.write_text(
            '{"reading":"かか","surface":"花歌","pos":"固有名詞","cost":1200}\n', encoding="utf-8")
        self.learning.write_text(
            '{"reading":"かか","surface":"花歌","timestamp":1,"cost":2000,"lid":1851,"rid":1851,'
            '"kind":"span","choice":true}\n', encoding="utf-8")
        outcome = self.model.promote("かか", "花歌", "名詞")
        self.assertFalse(outcome.ok)
        self.assertIn("登録済み", outcome.message)
        self.assertEqual([(w.pos, w.cost) for w in self.model.words()], [("固有名詞", 1200)])

    def test_what_cannot_be_done_is_an_error(self):
        m = self.model
        self.assertFalse(m.set_setting("prediction", 99).ok)
        self.assertFalse(m.add_word("おやゆび", "親指", "名詞", "多め").ok)
        self.assertFalse(self.personal.exists())
        self.assertFalse(m.restart_engine().ok)  # no broker
        with mock.patch.object(broker_client, "reload_keymap",
                               return_value={"keymap_reload": "failed", "reason": "壊れた行"}):
            self.assertFalse(m.save_keys(m.key_settings()).ok)


class SocketClientTest(unittest.TestCase):
    """The macOS line (broker_client._SocketConnection) against a small server."""

    def serve(self, answers):
        import socket
        import threading
        directory = tempfile.TemporaryDirectory(dir="/tmp")  # a socket path is short
        self.addCleanup(directory.cleanup)
        address = str(Path(directory.name) / "s")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(server.close)
        server.bind(address)
        server.listen(1)
        got = []

        def run():
            connection, _ = server.accept()
            with connection, connection.makefile("rwb") as lines:
                for line in lines:
                    request = json.loads(line)
                    got.append(request)
                    for answer in answers.get(request["op"], []):
                        lines.write((json.dumps(answer) + "\n").encode())
                    lines.flush()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        return address, got

    @unittest.skipIf(sys.platform == "win32", "Unix domain socket")
    def test_reload_skips_events_and_returns_the_reply(self):
        address, got = self.serve({
            "hello": [{"proto": 1, "state": "ready", "warnings": []}],
            "reload_keymap": [{"event": "keymap", "keymap": {}}, {"seq": 1, "keymap_reload": "applied"}]})
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(broker_client.reload_keymap(address), {"seq": 1, "keymap_reload": "applied"})
            self.assertIsNone(broker_client.status(address + "-none"))
        self.assertEqual([request["op"] for request in got], ["hello", "reload_keymap"])


@unittest.skipUnless(sys.platform == "win32", "named pipe")
class PipeClientTest(unittest.TestCase):
    """The Windows line (broker_client._Connection) against a small server."""

    def serve(self, lines):
        import _winapi
        import threading
        address = rf"\\.\pipe\yuragi-test-{os.getpid()}-{id(self)}"
        pipe = _winapi.CreateNamedPipe(address, _winapi.PIPE_ACCESS_DUPLEX, 0, 1, 4096, 4096, 0, 0)
        self.addCleanup(_winapi.CloseHandle, pipe)

        def run():
            _winapi.ConnectNamedPipe(pipe)
            _winapi.ReadFile(pipe, 4096)  # hello
            for line in lines:
                _winapi.WriteFile(pipe, (json.dumps(line) + "\n").encode())

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        return address

    def test_status_is_the_hello_reply(self):
        address = self.serve([{"proto": 1, "state": "ready", "warnings": ["lm"]}])
        self.assertEqual(broker_client.status(address), {"state": "ready", "warnings": ["lm"]})

    def test_a_broker_that_does_not_answer_is_given_up_at_the_time_limit(self):
        address = self.serve([])
        self.assertIsNone(broker_client.status(address, timeout=0.1))
        self.assertIsNone(broker_client.status(address + "-none"))


if __name__ == "__main__":
    unittest.main()
