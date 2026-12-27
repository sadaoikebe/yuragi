"""The management window's line protocol (yuragi/ime/admin_service.py), on a data folder of its own."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from yuragi.chord.keys import Chord
from yuragi.ime import admin_service, broker_client, keymap
from yuragi.ime.admin_ui import SETTINGS, AdminModel
from yuragi.ime.commands import COMMANDS


def setting_choice(name: str, value) -> int:
    return list(SETTINGS[name].values).index(value)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.service = admin_service.Service(AdminModel(self.dir))
        for name in ("status", "retry", "reload_keymap", "reload_data"):  # no input program here
            patch = mock.patch.object(broker_client, name, return_value=None)
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, op, **fields):
        return self.service.reply(json.dumps({"op": op, **fields}))

    def test_import_saves_only_the_reviewed_words_and_preserves_personal_data(self):
        path = self.dir / "登録単語.txt"
        path.write_text("おやゆび\t親指\t名詞\nにこら\tNICOLA\t固有名詞\tコメント\t分類\n"
                        "にこら\t二虎羅\n", encoding="utf-8-sig")
        db = self.dir / "personal_lexicon.jsonl"
        old = b"# keep\r\nbroken\r\n" + json.dumps(
            dict(reading="おやゆび", surface="親指", pos="姓", cost=123)).encode()
        db.write_bytes(old)
        history = self.dir / "learning.jsonl"
        history.write_bytes(b"# untouched\n")
        plan = self.ask("preview_import", path=str(path))
        self.assertEqual(db.read_bytes(), old)
        self.assertFalse(list(self.dir.glob("*.bak")))
        path.unlink()  # A removable source can go away after preview.
        result = self.ask("import_words", token=plan["token"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(history.read_bytes(), b"# untouched\n")
        self.assertTrue(db.read_bytes().startswith(old))
        backup, = self.dir.glob("*.bak")
        self.assertEqual(backup.read_bytes(), old)
        words = self.ask("state")["words"]
        self.assertCountEqual([(w["surface"], w["pos"]) for w in words],
                              [("親指", "姓"), ("NICOLA", "固有名詞"), ("二虎羅", "名詞")])
        self.assertFalse(self.ask("import_words", token=plan["token"])["ok"])
        broker_client.reload_data.assert_called_once()

    def test_import_rejects_stale_previews_and_handles_write_failure(self):
        path = self.dir / "words.tsv"
        db = self.dir / "personal_lexicon.jsonl"
        path.write_text("あ\t亜", encoding="utf-8")
        token = self.ask("preview_import", path=str(path))["token"]
        path.write_text("い\t伊", encoding="utf-8")
        current = self.ask("preview_import", path=str(path))["token"]
        self.assertFalse(self.ask("import_words", token=token)["ok"])
        self.assertFalse(db.exists())
        db.write_bytes(b"# changed")
        self.assertFalse(self.ask("import_words", token=current)["ok"])
        token = self.ask("preview_import", path=str(path))["token"]
        with mock.patch("yuragi.ime.personal.os.replace", side_effect=OSError("failed")):
            self.assertFalse(self.ask("import_words", token=token)["ok"])
        self.assertEqual(db.read_bytes(), b"# changed")

    def test_japanist_reading_survives_a_skipped_word_but_not_a_bad_reading(self):
        path = self.dir / "words.txt"
        path.write_bytes(("登録単語ファイル\tV02.00\r\nふ\tFujitsu\t未知の品詞\r\n\t富士通\t組織名\r\n"
                          "たかはし\t髙橋\t姓\r\nABC\t不正\t名詞\r\n\t別の語\t名詞").encode("cp932"))
        plan = self.ask("preview_import", path=str(path))
        self.assertTrue(self.ask("import_words", token=plan["token"])["ok"])
        self.assertCountEqual([(w["reading"], w["surface"]) for w in self.ask("state")["words"]],
                              [("ふ", "富士通"), ("たかはし", "髙橋")])

    def test_opt_in_only_adds_valid_unknowns_and_keeps_explicit_pos(self):
        path = self.dir / "words.tsv"
        path.write_text("あ\t亜\t未知の品詞\n\t空欄\t未知の品詞\nABC\t不正\t未知の品詞\n"
                        "い\t伊\t未知の品詞\nい\t伊\t姓\nい\t伊\t未知の品詞\n", encoding="utf-16")
        plan = self.ask("preview_import", path=str(path))
        self.assertTrue(self.ask("import_words", token=plan["token"])["ok"])
        self.assertEqual([w["surface"] for w in self.ask("state")["words"]], ["伊"])
        plan = self.ask("preview_import", path=str(path))
        self.assertEqual(plan["optional"], 1)
        self.assertTrue(self.ask("import_words", token=plan["token"], as_nouns=True)["ok"])
        self.assertCountEqual([(w["surface"], w["pos"]) for w in self.ask("state")["words"]],
                              [("亜", "名詞"), ("伊", "姓")])

    def test_words_are_listed_after_they_are_added(self):
        self.assertTrue(self.ask("add_word", reading="おやゆび", surface="親指", pos="名詞")["ok"])
        state = self.ask("state")
        self.assertEqual([(w["reading"], w["surface"]) for w in state["words"]], [("おやゆび", "親指")])
        self.assertIn("名詞", state["pos"])
        self.assertTrue(self.ask("remove_word", reading="おやゆび", surface="親指")["ok"])
        self.assertEqual(self.ask("state")["words"], [])

    def test_registering_the_same_word_twice_keeps_the_first_and_says_it_is_registered(self):
        self.assertTrue(self.ask("add_word", reading="おやゆび", surface="親指", pos="名詞")["ok"])
        duplicate = self.ask("add_word", reading="おやゆび", surface="親指", pos="姓")
        self.assertFalse(duplicate["ok"])
        self.assertIn("登録済み", duplicate["message"])
        self.assertEqual([(w["surface"], w["pos"]) for w in self.ask("state")["words"]],
                         [("親指", "名詞")])

    def test_registering_a_known_word_with_a_cost_replaces_it(self):
        self.ask("add_word", reading="おやゆび", surface="親指", pos="名詞")
        self.assertTrue(self.ask("add_word", reading="おやゆび", surface="親指", pos="姓", cost="3000")["ok"])
        self.assertEqual([(w["pos"], w["cost"]) for w in self.ask("state")["words"]], [("姓", 3000)])

    def test_a_learned_row_with_a_time_no_date_can_show_is_listed_without_it(self):
        row = {"reading": "おやゆび", "surface": "親指", "cost": 0, "lid": 0, "rid": 0, "choice": True}
        lines = [{**row, "timestamp": 1e20}, {**row, "surface": "オヤユビ", "timestamp": 1.7e9}]
        (self.dir / "learning.jsonl").write_text(
            "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
        learned = self.ask("state")["learned"]
        self.assertEqual([(r["surface"], r["when"] != "") for r in learned],
                         [("親指", False), ("オヤユビ", True)])

    def test_a_request_that_cannot_be_done_says_why(self):
        self.assertFalse(self.ask("add_word", reading="おやゆび")["ok"])  # no surface
        self.assertFalse(self.ask("no_such_op")["ok"])
        self.assertFalse(self.service.reply("{")["ok"])
        self.assertFalse(self.ask("set_setting", name="no_such", value="x")["ok"])

    def test_a_setting_is_written_and_the_engine_restarted(self):
        selected = setting_choice("prediction", "off")
        with mock.patch.object(broker_client, "retry", return_value=True) as retry:
            reply = self.ask("set_setting", name="prediction", value=selected)
        self.assertTrue(reply["ok"])
        retry.assert_called()
        self.assertEqual(json.loads((self.dir / "config.json").read_bytes())["prediction"], "off")
        row = next(s for s in self.ask("state")["settings"] if s["name"] == "prediction")
        self.assertEqual(row["index"], selected)

    def test_a_setting_without_an_engine_waits_for_its_start(self):
        selected = setting_choice("learning", "off")
        reply = self.ask("set_setting", name="learning", value=selected)
        self.assertTrue(reply["ok"])
        self.assertEqual(json.loads((self.dir / "config.json").read_bytes())["learning"], "off")

    def test_status_without_an_input_program(self):
        status = self.ask("status")
        self.assertEqual(status["engine"], "")
        self.assertTrue(status["rows"])

    def test_a_pressed_key_gets_a_row_and_a_command(self):
        self.ask("keys")
        pressed = self.ask("key_press", vk=0x51, mods=["ctrl", "shift"])  # Q
        self.assertEqual(pressed["key"], "Ctrl+Shift+Q")
        table = self.ask("keys")
        row = next(row for row in table["rows"] if row["key"] == pressed["key"])

        composing = next(p for p in self.ask("key_detail", key="Ctrl+Shift+Q")["phases"]
                         if p["id"] == "composing")
        self.assertEqual(composing["picked"], admin_service.FOLLOW_PRESET)
        choice = COMMANDS["cancel"].label
        self.assertIn(choice, composing["choices"])
        self.assertTrue(self.ask("key_assign", key="Ctrl+Shift+Q", phase="composing", choice=choice)["ok"])
        self.assertEqual(next(p for p in self.ask("key_detail", key="Ctrl+Shift+Q")["phases"]
                              if p["id"] == "composing")["picked"], choice)
        saved = keymap.load_keymap(self.dir)  # written at once
        self.assertEqual(saved.compile().command_for("composing", Chord.parse(pressed["key"])).id, "cancel")
        broker_client.reload_keymap.assert_called()

    def test_a_pressed_key_is_named_by_its_keyboard(self):
        self.ask("keys")
        oem_3 = 0xC0  # ` on a US keyboard, @ on a JIS one
        self.assertEqual(self.ask("key_press", vk=oem_3, mods=["ctrl"])["key"], "Ctrl+`")
        self.assertEqual(self.ask("key_press", vk=oem_3, mods=["ctrl"], keyboard="jis106")["key"], "Ctrl+@")

    def key_choice(self):
        row = next(row for row in self.ask("state")["settings"] if row["name"] == "keys")
        return row["choices"], row["index"]

    def select_keys(self, name):
        index = self.ask("keys")["presets"].index(name)
        self.assertTrue(self.ask("set_setting", name="keys", value=index)["ok"])

    def test_editing_mac_eisu_keeps_the_separate_windows_eisu_binding(self):
        self.select_keys("macOS")
        before = keymap.load_keymap(self.dir).compile()
        with mock.patch("sys.platform", "darwin"):
            table = self.ask("keys", keyboard="jis106")
            row, = [row for row in table["rows"] if row["label"] == "英数"]
            pressed = self.ask("key_press", keyboard="jis106", vk=0x1D, mods=[])
            self.assertEqual(pressed["key"], row["key"])
            self.assertTrue(self.ask("key_assign", key=row["key"], phase="global",
                                     choice=COMMANDS["ime_on"].label)["ok"])
        after = keymap.load_keymap(self.dir).compile()
        self.assertEqual(after.command_for("direct", Chord("無変換")).id, "ime_on")
        self.assertEqual(after.command_for("direct", Chord("英数")), before.command_for("direct", Chord("英数")))

    def change_a_row(self, choice):
        pressed = self.ask("key_press", vk=0x51, mods=["ctrl", "shift"])  # Q
        self.ask("keys")
        self.assertTrue(self.ask("key_assign", key=pressed["key"], phase="composing", choice=choice)["ok"])

    def test_both_panes_show_the_key_setting_saved_for_typing(self):
        self.select_keys("Japanist")
        self.service = admin_service.Service(AdminModel(self.dir))  # the window opened again
        table = self.ask("keys")
        choices, selected = self.key_choice()
        self.assertEqual(table["presets"][table["selected"]], choices[selected])
        self.assertEqual(keymap.load_keymap(self.dir).used, "japanist")

    def test_a_change_on_a_preset_makes_the_users_own_copy_of_it(self):
        table = self.ask("keys")
        preset = table["presets"][table["selected"]]
        original = keymap.load_keymap(self.dir).compile().command_for(
            "composing", Chord.parse("Ctrl+Shift+Q"))
        self.change_a_row(COMMANDS["cancel"].label)
        self.assertTrue(self.ask("keys")["custom"])
        self.assertTrue(self.ask("key_rename", name="自分用")["ok"])
        self.select_keys(preset)
        self.assertEqual(
            keymap.load_keymap(self.dir).compile().command_for(
                "composing", Chord.parse("Ctrl+Shift+Q")), original)
        self.select_keys("Japanist")
        self.change_a_row(admin_service.REMOVE)  # a different assignment in the second copy
        self.assertTrue(self.ask("key_delete")["ok"])  # back to the preset it was made from
        deleted = keymap.load_keymap(self.dir)
        self.assertEqual(deleted.used, "japanist")
        self.assertEqual([custom.name for custom in deleted.customs], ["自分用"])
        self.select_keys("自分用")
        used = keymap.load_keymap(self.dir).compile()
        self.assertEqual(used.command_for("composing", Chord.parse("Ctrl+Shift+Q")).id, "cancel")

    def test_a_failed_delete_is_not_written_by_the_next_choice(self):
        self.change_a_row(COMMANDS["cancel"].label)
        self.assertTrue(self.ask("key_rename", name="自分用デモ")["ok"])
        with mock.patch.object(keymap.config, "write_json", side_effect=OSError("書き込み失敗")):
            failed = self.ask("key_delete")
        self.assertFalse(failed["ok"])
        self.select_keys("Japanist")
        self.service = admin_service.Service(AdminModel(self.dir))  # the window opened again
        self.assertEqual(keymap.load_keymap(self.dir).used, "japanist")
        self.select_keys("自分用デモ")
        used = keymap.load_keymap(self.dir).compile()
        self.assertEqual(used.command_for("composing", Chord.parse("Ctrl+Shift+Q")).id, "cancel")

    def test_keys_that_cannot_be_assigned(self):
        self.assertFalse(self.ask("key_press", vk=0x51, mods=["win"])["ok"])
        self.assertFalse(self.ask("key_press", vk=0xE8, mods=[])["ok"])  # a key with no name
        table = self.ask("keys")
        for bad in (-1, len(table["presets"])):
            self.assertFalse(self.ask("set_setting", name="keys", value=bad)["ok"])
        self.assertFalse(self.ask("key_assign", key="Space", phase="global",
                                  choice=admin_service.REMOVE)["ok"])
        self.assertFalse(self.ask("key_rename", name="自分用")["ok"])  # a preset has no name to change


if __name__ == "__main__":
    unittest.main()
