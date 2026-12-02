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

from yuragi.chord.keys import KEYBOARDS, Chord, modifier_bits
from . import broker_client, keymap, personal
from .admin_ui import SETTINGS, AdminModel, Outcome
from .commands import COMMANDS
from .keyboard_setting import system_keyboard

KEYS = "keys"  # the first pane's row for the keys typing uses: keymap.json's, not config.json's
FOLLOW_PRESET = "プリセットに従う"
REMOVE = "割り当てを外す"
PHASES = {
    "global": "常時", "empty": "入力なし", "composing": "入力中", "converting": "変換中",
    "selecting": "候補選択中", "resizing": "文節長変更中", "predicting": "予測の候補",
    "editing": "文節内入力",
}


def cell(rows, phase, chord) -> str:
    """What a key does in a phase, as the table shows it."""
    current = phase
    while current:
        command_id = rows.get((current, chord))
        if command_id is not None:
            command = COMMANDS[command_id]
            if keymap.implemented(command):
                return command.label if current == phase else command.label + "（継承）"
            if current == phase:
                return command.label + "（未実装）"
        current = keymap.PARENT.get(current)
    return "–"


class KeyEditor:
    """The key settings, as the window shows and changes them. Every change is written and
    told to the engine at once. `target` is what the 「キー」 pane shows: a preset, or one of the
    user's own. What typing uses is chosen apart from it (use())."""

    def __init__(self, model: AdminModel):
        self.model = model
        self.settings: keymap.KeymapSettings | None = None
        self.target: str | int = keymap.DEFAULT_PRESET
        self.added: set[Chord] = set()
        self.chords: dict[str, Chord] = {}
        self.keyboard = system_keyboard()

    def _open(self) -> keymap.KeymapSettings:
        if self.settings is None:
            self.settings = self.model.key_settings()
            self.target = self.settings.used
        return self.settings

    def _targets(self) -> list[str | int]:
        settings = self._open()
        return [*settings.presets, *range(len(settings.customs))]

    def labels(self) -> list[str]:
        """The names of the presets and of the user's own keys, in the order of _targets()."""
        settings = self._open()
        return [*(preset.label for preset in settings.presets.values()),
                *(custom.name or "ユーザー定義" for custom in settings.customs)]

    def used(self) -> str:
        return self.labels()[self._targets().index(self._open().used)]

    def _save(self) -> Outcome:
        settings = self._open()
        outcome = self.model.save_keys(settings)
        if outcome.ok:
            settings.error = None
            settings.notes.clear()
        return outcome

    def use(self, label: str) -> Outcome:
        """What typing uses from now."""
        labels = self.labels()
        if label not in labels:
            return Outcome(False, "「キー操作」は一覧から選んでください")
        self._open().choose(self._targets()[labels.index(label)])
        return self._save()

    def view(self) -> dict:
        settings, targets = self._open(), self._targets()
        used = settings.used
        rows = settings.bindings(self.target)
        keys = sorted(self.added | {key for _, key in rows}, key=lambda k: str(k).casefold())
        self.chords = {str(key): key for key in keys}
        own = isinstance(self.target, int)
        return {
            "presets": [label + "（使用中）" if target == used else label
                        for target, label in zip(targets, self.labels())],
            "selected": targets.index(self.target),
            "custom": own,
            "name": settings.customs[self.target].name if own else "",
            "notes": ([settings.error] if settings.error else []) + settings.notes,
            "phases": list(PHASES.values()),
            "rows": [{"key": name, "cells": [cell(rows, phase, key) for phase in PHASES]}
                     for name, key in self.chords.items()],
        }

    def select(self, index: int) -> Outcome:
        """The keys the pane shows. What typing uses does not change."""
        self.target = self._targets()[index]
        return Outcome(True, "")

    def rename(self, name: str) -> Outcome:
        settings, name = self._open(), name.strip()
        if not isinstance(self.target, int):
            return Outcome(False, "名前を変えられるのは、自分で作ったキー設定です")
        if not name:
            return Outcome(False, "名前を入れてください")
        labels = self.labels()
        del labels[self._targets().index(self.target)]
        if name in labels:
            return Outcome(False, f"「{name}」という名前のキー設定が、もうあります")
        settings.customs[self.target].name = name
        return self._save()

    def delete(self) -> Outcome:
        settings = self._open()
        if not isinstance(self.target, int):
            return Outcome(False, "削除できるのは、自分で作ったキー設定です")
        index, self.target = self.target, settings.customs[self.target].base
        settings.remove(index)
        return self._save()

    def _choices(self, phase: str, chord: Chord) -> dict[str, str]:
        return {cmd.label: cmd.id for cmd in COMMANDS.values()
                if keymap.command_allowed(phase, chord, cmd) and keymap.implemented(cmd)}

    def detail(self, key: str) -> dict:
        """What one key does in each phase, and what it can be given there."""
        settings, chord = self._open(), self.chords[key]
        active = settings.customs[self.target].overrides if isinstance(self.target, int) else {}
        rows = settings.bindings(self.target)
        phases = []
        for phase, label in PHASES.items():
            allowed = keymap.chord_allowed(phase, chord)
            picked = FOLLOW_PRESET
            if (phase, chord) in active:
                command = active[phase, chord]
                picked = REMOVE if command is None else COMMANDS[command].label
            phases.append({"id": phase, "label": label, "allowed": allowed, "picked": picked,
                           "now": cell(rows, phase, chord),
                           "choices": [FOLLOW_PRESET, REMOVE, *self._choices(phase, chord)]
                           if allowed else []})
        return {"key": key, "phases": phases}

    def assign(self, key: str, phase: str, choice: str) -> Outcome:
        settings, chord = self._open(), self.chords[key]
        if phase not in PHASES or not keymap.chord_allowed(phase, chord):
            return Outcome(False, f"{key} は「{PHASES.get(phase, phase)}」に割り当てられません")
        choices = self._choices(phase, chord)
        if choice not in (FOLLOW_PRESET, REMOVE, *choices):
            return Outcome(False, f"{key} に「{choice}」は割り当てられません")
        if not isinstance(self.target, int):
            if choice == FOLLOW_PRESET:
                return Outcome(True, "")  # a preset as it is: nothing to copy it for
            self.target = settings.copy(self.target)
        overrides = settings.customs[self.target].overrides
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
            return {"ok": False, "message": "Command を使うキーは割り当てられません"}
        chord = KEYBOARDS.get(keyboard, self.keyboard).chord(vk, modifier_bits(mods, set()))
        try:
            Chord.parse(str(chord))
        except ValueError:
            return {"ok": False, "message": "このキーは割り当てに使えません"}
        if not any(keymap.chord_allowed(phase, chord) for phase in PHASES):
            return {"ok": False, "message": f"{chord} は割り当てに使えません"}
        if str(chord) not in self.chords:
            self.added.add(chord)
        return {"ok": True, "message": "", "key": str(chord)}


class Service:
    def __init__(self, model: AdminModel):
        self.model = model
        self.keys = KeyEditor(model)

    def state(self) -> dict:
        m = self.model
        store = m.learning_store()
        learned = []
        for pair in m.learned(store=store):
            reading, surface, when, word = m.learned_row(pair)
            learned.append({"reading": reading, "surface": surface, "when": when, "word": bool(word)})
        return {
            "words": [{"reading": w.reading, "surface": w.surface, "pos": w.pos, "cost": w.cost}
                      for w in m.words()],
            "learned": learned,
            "counts": m.learning_counts(store),
            "settings": self.settings(),
            "pos": list(personal.POS_NAMES),
            "default_cost": personal.DEFAULT_COST,
        }

    def settings(self) -> list[dict]:
        """The rows of the first pane: config.json's, and after the keyboard the keys typing uses."""
        rows = []
        for row in self.model.setting_rows():
            rows.append({"name": row.name, "label": row.label, "help": row.help,
                         "value": row.edit, "choices": row.choices, "slider": row.slider})
            if row.name == "keyboard":
                rows.append({"name": KEYS, "label": "キー操作", "slider": False,
                             "help": "変換や確定などのキーの割り当てを選びます。割り当てを変えたり、"
                                     "自分用のものを作ったりするのは「キー」の画面です。",
                             "value": self.keys.used(), "choices": self.keys.labels()})
        return rows

    def status(self) -> dict:
        broker = broker_client.status()
        return {"engine": broker["state"] if broker else "",
                "rows": [list(row) for row in self.model.status_rows()]}

    def set_setting(self, name: str, value: str) -> Outcome:
        """Write the setting and start the engine again: it reads the file when it starts."""
        if name == KEYS:
            return self.keys.use(value)  # the engine reads the keys again: it is not started again
        if name not in SETTINGS:
            return Outcome(False, f"知らない設定です: {name}")
        outcome = self.model.set_setting(name, value)
        if not outcome.ok:
            return outcome
        # The keyboard and the keys are chosen apart: the keys that go with this keyboard are named.
        if name == "keyboard" and value == SETTINGS[name].values["kb232"] and self.keys.used() != "Japanist":
            outcome = Outcome(True, outcome.message + "Japanist のキー操作にするときは、「キー操作」で選んでください。")
        if self.model.restart_engine().ok:
            return outcome
        return Outcome(True, outcome.message + "変換エンジンが次に起動したときに反映されます。")

    def handle(self, msg: dict):
        m, keys, op = self.model, self.keys, msg.get("op")
        if op == "state":
            return self.state()
        if op == "status":
            return self.status()
        if op == "add_word":
            return m.add_word(msg["reading"], msg["surface"], msg["pos"], msg.get("cost", ""))
        if op == "remove_word":
            return m.remove_word(msg["reading"], msg["surface"])
        if op == "forget":
            return m.forget(msg["reading"], msg["surface"])
        if op == "promote":
            return m.promote(msg["reading"], msg["surface"], msg["pos"])
        if op == "set_setting":
            return self.set_setting(msg["name"], msg["value"])
        if op == "restart":
            return m.restart_engine()
        if op == "keys":
            return keys.view()
        if op == "key_preset":
            return keys.select(msg["index"])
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
