"""The settings window's work, for the windows (Windows: src/settings, macOS: src/mac/settings).

  python -m yuragi.ime.admin_service [--runtime-dir DIR] [--dict-dir DIR]

One JSON object per line on stdin ({"op": ..., ...}), one reply per line on stdout.
The work is AdminModel's (admin_ui), on the same files; the key editor's rules are
keymap's. Everything shown comes from here in Japanese: the window only lays it out.

A change replies {"ok", "message"}; the window then asks for what it shows again.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from yuragi.chord.keys import Chord, modifier_bits
from . import broker_client, keymap, personal
from .admin_ui import AdminModel, Outcome
from .commands import COMMANDS
from .key_display import KeyDisplay
from .keyboard_setting import key_keyboards, system_keyboard

FOLLOW_PRESET = "プリセットに従う"
REMOVE = "割り当てを外す"
PHASES = {
    "global": "常時", "empty": "入力なし", "composing": "入力中", "converting": "変換中",
    "selecting": "候補選択中", "resizing": "文節長変更中", "predicting": "予測の候補",
    "editing": "文節内入力",
}


def cell(rows, compiled, phase, chord) -> str:
    """What a key does in a phase, as the table shows it."""
    command_id = rows.get((phase, chord))
    if command_id is not None and not keymap.implemented(COMMANDS[command_id]):
        return COMMANDS[command_id].label + "（未実装）"
    command = compiled.lookup(phase, chord)
    if command is None:
        return "–"
    return command.label if command_id is not None else command.label + "（継承）"


class KeyEditor:
    """The key settings, as the window shows and changes them. Every change is written and
    told to the engine at once. The 「キー」 pane shows the keys typing uses: a preset, or one of
    the user's own, picked in its list (select())."""

    def __init__(self, model: AdminModel):
        self.model = model
        self.settings: keymap.KeymapSettings | None = None
        self.keyboard = system_keyboard()
        self.display = KeyDisplay(self.keyboard, sys.platform)

    def _open(self) -> keymap.KeymapSettings:
        if self.settings is None:
            self.settings = self.model.key_settings()
        return self.settings

    def _options(self) -> list[tuple[str, str | int]]:
        """Each key setting's shown name and what choosing it uses: a preset's name, or a
        custom's place in customs."""
        settings = self._open()
        return ([(preset.label, name) for name, preset in settings.presets.items()]
                + [(custom.name or "ユーザー定義", index)
                   for index, custom in enumerate(settings.customs)])

    def _selection(self) -> tuple[list[str], int]:
        options = self._options()
        used = self._open().used
        return ([label for label, _ in options],
                next(i for i, (_, target) in enumerate(options) if target == used))

    def setting(self) -> dict:
        """The first pane's row for the keys typing uses: the same choice as view()."""
        choices, selected = self._selection()
        return {
            "name": "keys", "label": "キー操作",
            "help": "キーボードとは別に選びます。切り替えても自分の設定は残ります。",
            "index": selected, "choices": choices,
        }

    def _save(self) -> Outcome:
        settings = self._open()
        self.settings = None  # the next view or change reads keymap.json as it is now
        return self.model.save_keys(settings)

    def select(self, index: int) -> Outcome:
        """What typing uses from now."""
        options = self._options()
        if type(index) is not int or not 0 <= index < len(options):
            return Outcome(False, "「キー操作」は一覧から選んでください")
        self._open().choose(options[index][1])
        return self._save()

    def _display_for(self, keyboard: str | None) -> KeyDisplay:
        # Mac and Ubuntu supply the layout. Windows uses the system's Japanese driver.
        layouts = key_keyboards(self.model.values()["keyboard"])
        layout = layouts.get(keyboard or self.keyboard.name, self.keyboard)
        if layout == self.display.keyboard and sys.platform == self.display.platform:
            return self.display
        return KeyDisplay(layout, sys.platform)

    def view(self, keyboard: str | None = None) -> dict:
        self.display = self._display_for(keyboard)
        settings = self._open()
        rows = settings.bindings()
        compiled = settings.compile()
        self.display.set_rows(key for _, key in rows)
        own = settings.use == keymap.CUSTOM
        presets, selected = self._selection()
        return {
            "keyboard": self.display.title,
            "modifiers": self.display.modifiers,
            "presets": presets,
            "selected": selected,
            "custom": own,
            "name": settings.customs[settings.selected].name if own else "",
            "notes": ([settings.error] if settings.error else []) + settings.notes,
            "phases": list(PHASES.values()),
            "rows": [{"key": name, "label": self.display.label(key),
                      "cells": [cell(rows, compiled, phase, key) for phase in PHASES]}
                     for name, key in self.display.chords.items()],
        }

    def rename(self, name: str) -> Outcome:
        settings, name = self._open(), name.strip()
        if settings.use != keymap.CUSTOM:
            return Outcome(False, "名前を変えられるのは、自分で作ったキー設定です")
        if not name:
            return Outcome(False, "名前を入れてください")
        if any(label == name and target != settings.used for label, target in self._options()):
            return Outcome(False, f"「{name}」という名前のキー設定が、もうあります")
        settings.customs[settings.selected].name = name
        return self._save()

    def delete(self) -> Outcome:
        settings = self._open()
        if settings.use != keymap.CUSTOM:
            return Outcome(False, "削除できるのは、自分で作ったキー設定です")
        settings.remove()
        return self._save()

    def _choices(self, phase: str, chord: Chord) -> dict[str, str]:
        return {cmd.label: cmd.id for cmd in COMMANDS.values()
                if keymap.command_allowed(phase, chord, cmd) and keymap.implemented(cmd)}

    def detail(self, key: str) -> dict:
        """What one key does in each phase, and what it can be given there."""
        settings, chord = self._open(), self.display.chords[key]
        active = settings.customs[settings.selected].overrides if settings.use == keymap.CUSTOM else {}
        rows = settings.bindings()
        compiled = settings.compile()
        phases = []
        for phase, label in PHASES.items():
            allowed = keymap.chord_allowed(phase, chord)
            picked = FOLLOW_PRESET
            if (phase, chord) in active:
                command = active[phase, chord]
                picked = REMOVE if command is None else COMMANDS[command].label
            phases.append({"id": phase, "label": label, "picked": picked,
                           "now": cell(rows, compiled, phase, chord),
                           "choices": [FOLLOW_PRESET, REMOVE, *self._choices(phase, chord)]
                           if allowed else []})
        return {"key": key, "label": self.display.label(chord), "phases": phases}

    def assign(self, key: str, phase: str, choice: str) -> Outcome:
        settings, chord = self._open(), self.display.chords[key]
        if phase not in PHASES or not keymap.chord_allowed(phase, chord):
            return Outcome(False, f"{self.display.label(chord)} は「{PHASES.get(phase, phase)}」に割り当てられません")
        choices = self._choices(phase, chord)
        if choice not in (FOLLOW_PRESET, REMOVE, *choices):
            return Outcome(False, f"{self.display.label(chord)} に「{choice}」は割り当てられません")
        if settings.use != keymap.CUSTOM:
            if choice == FOLLOW_PRESET:
                return Outcome(True, "")  # a preset as it is: nothing to copy it for
            settings.copy()
        overrides = settings.customs[settings.selected].overrides
        if choice == FOLLOW_PRESET:
            overrides.pop((phase, chord), None)
        else:
            overrides[phase, chord] = choices.get(choice)
        return self._save()

    def press(self, vk: int, mods: list[str], keyboard: str | None = None) -> dict:
        """A key pressed in the window: its row, added when the table has none.
        keyboard: the one it was pressed on, where the window knows (docs/MACOS.md §5.1)."""
        self._open()
        if "win" in mods:
            name = {"darwin": "Command", "win32": "Windows"}.get(sys.platform, "Super")
            return {"ok": False, "message": f"{name} を使うキーは割り当てられません"}
        display = self._display_for(keyboard)
        chord = display.keyboard.chord(vk, modifier_bits(mods, set()))
        try:
            Chord.parse(str(chord))
        except ValueError:
            return {"ok": False, "message": "このキーは割り当てに使えません"}
        if not any(keymap.chord_allowed(phase, chord) for phase in PHASES):
            return {"ok": False, "message": f"{display.label(chord)} は割り当てに使えません"}
        self.display = display
        self.display.pick(chord)
        return {"ok": True, "message": "", "key": str(chord)}


class Service:
    def __init__(self, model: AdminModel):
        self.model = model
        self.keys = KeyEditor(model)

    def state(self) -> dict:
        m = self.model
        values = m.values()
        words = m.words()
        pairs = m.learned()
        learned = [m.learned_row(pair) for pair in pairs]
        rows = m.setting_rows(self.keys.setting(), values)
        return {
            "words": [{"reading": w.reading, "surface": w.surface, "pos": w.pos, "cost": w.cost}
                      for w in words],
            "learned": learned,
            "counts": m.learning_counts(pairs, len(words), values),
            **rows,
            "pos": list(personal.POS),
            "default_cost": personal.DEFAULT_COST,
        }

    def status(self) -> dict:
        broker = broker_client.status()
        return {"engine": broker["state"] if broker else "",
                "rows": [list(row) for row in self.model.status_rows(broker)]}

    def handle(self, msg: dict):
        m, keys, op = self.model, self.keys, msg.get("op")
        if op == "state":
            return self.state()
        if op == "status":
            return self.status()
        if op == "preview_import":
            return m.preview_import(Path(msg["path"]))
        if op == "import_words":
            return m.import_words(msg["token"], msg.get("as_nouns") is True)
        if op == "add_word":
            return m.add_word(msg["reading"], msg["surface"], msg["pos"], msg.get("cost", ""))
        if op == "remove_word":
            return m.remove_word(msg["reading"], msg["surface"])
        if op == "forget":
            return m.forget(msg["reading"], msg["surface"])
        if op == "promote":
            return m.promote(msg["reading"], msg["surface"], msg["pos"])
        if op == "set_setting":
            if msg["name"] == "keys":
                return keys.select(msg["value"])
            return m.set_setting(msg["name"], msg["value"])
        if op == "restart":
            return m.restart_engine()
        if op == "keys":
            return keys.view(msg.get("keyboard"))
        if op == "key_rename":
            return keys.rename(msg["name"])
        if op == "key_delete":
            return keys.delete()
        if op == "key_detail":
            return keys.detail(msg["key"])
        if op == "key_assign":
            return keys.assign(msg["key"], msg["phase"], msg["choice"])
        if op == "key_press":
            return keys.press(msg["vk"], msg["mods"], msg.get("keyboard"))
        return Outcome(False, f"知らない操作です: {op}")

    def reply(self, line: str) -> dict:
        """One request's answer. Whatever goes wrong is said in the window."""
        try:
            answer = self.handle(json.loads(line))
        except Exception as exc:  # a file that cannot be written, a request without its field
            answer = Outcome(False, f"できませんでした（{exc}）")
        if isinstance(answer, Outcome):
            return {"ok": answer.ok, "message": answer.message}
        return answer


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runtime-dir", type=Path, default=None)
    parser.add_argument("--dict-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.dict_dir is not None:
        from yuragi.lattice import mozc_dict
        mozc_dict.DICT_DIR = args.dict_dir
    service = Service(AdminModel(args.runtime_dir))
    # Bytes: the replies are UTF-8 whatever the locale says.
    for line in sys.stdin.buffer:
        text = line.decode("utf-8", "replace").strip()
        if text:
            sys.stdout.buffer.write(json.dumps(service.reply(text), ensure_ascii=False).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
