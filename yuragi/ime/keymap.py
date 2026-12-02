"""Keymap presets and user overrides, compiled for lookup by phase and chord."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from functools import cache
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from yuragi.chord.keys import DEFAULT_KEYBOARD, MODE_KEYS, SPACE, WIN, Chord, Keyboard
from . import config
from .commands import COMMANDS, Command, INPUT, SEND_KEYS

PRESET_PATH = Path(__file__).resolve().parents[1] / "data" / "keymaps" / "ms-ime.json"
DEFAULT_PRESET = "ms-ime"
# The preset used when keymap.json names none: on a Mac, the keys of the Japanese input of macOS.
PLATFORM_PRESET = "macos" if sys.platform == "darwin" else DEFAULT_PRESET
KEYMAP_NAME = "keymap.json"
CUSTOM = "custom"

PARENT = {
    "direct": "global",
    "empty": "global",
    "composing": "global",
    "converting": "global",
    "selecting": "converting",
    "resizing": "converting",
    "predicting": "composing",
    "editing": "converting",
}

type BindingKey = tuple[str, Chord]
type Bindings = dict[BindingKey, str | None]


def ime_key(chord: Chord) -> bool:
    """無変換 or 変換 alone: like MS-IME's key assignment, its global row is its function
    with no input and in direct input (KEYBIND §4.2)."""
    return chord.thumb and chord != SPACE


def chord_allowed(phase: str, chord: Chord) -> bool:
    """The same on every keyboard (KEYBIND §4.2)."""
    return not (
        (chord.key in MODE_KEYS and chord.mods)  # Windows makes these with the modifier
        or (chord.alt_only and phase != "global")
        or (chord.character and phase in ("empty", "composing"))
        or (chord.typing and phase == "direct")
        or (chord.typing and phase == "global" and not ime_key(chord))
    )


def command_allowed(phase: str, chord: Chord, command: Command) -> bool:
    if phase not in command.phases:
        return False
    if phase == "global" and ime_key(chord):
        return command.where == "tip"  # the TIP runs it, also while the IME is off
    # A ThumbTap runs after down. Commands that need to return the original
    # stroke or ask the TIP to act require a regular key request.
    return chord != SPACE or (
        command.where == "engine" and command.key == "eat"
        and not (phase in ("converting", "editing") and command.passes_at_edge)
    )


def implemented(command: Command) -> bool:
    return command.run is not None or command.where == "tip"


def merged_bindings(base: Bindings, overrides: Bindings) -> Bindings:
    # A key given a global command leaves the phase rows, except a key sent in place of another:
    # where a phase binds it (Ctrl+H while composing), that row stays first.
    # 無変換/変換 leave only the empty row: with input they convert as before (MS-IME).
    global_keys = {chord for (phase, chord), command_id in overrides.items()
                   if phase == "global" and command_id is not None
                   and implemented(COMMANDS[command_id]) and command_id not in SEND_KEYS}
    rows = {key: command for key, command in base.items()
            if key[0] == "global" or key[1] not in global_keys
            or (ime_key(key[1]) and key[0] != "empty")}
    for key, command in overrides.items():
        if command is None:
            rows.pop(key, None)
        else:
            rows[key] = command
    return rows


class Keymap:
    def __init__(self, bindings: Bindings, unbound_input: str = "commit_and_pass"):
        self._unbound_input = COMMANDS[unbound_input]
        rows: dict[str, dict[Chord, Command]] = {phase: {} for phase in (*PARENT, "global")}
        for (phase, chord), command_id in bindings.items():
            command = COMMANDS[command_id]
            if implemented(command):
                rows[phase][chord] = command

        # Keep global fallbacks separate from bindings scoped to a phase. A phase
        # inherits only the parent's rows whose command works in it (KEYBIND §5.4).
        for phase, parent in PARENT.items():
            if parent != "global":
                inherited = {chord: command for chord, command in rows[parent].items()
                             if phase in command.phases}
                rows[phase] = inherited | rows[phase]
        self._rows = MappingProxyType({phase: MappingProxyType(row) for phase, row in rows.items()})

    def lookup(self, phase: str, chord: Chord) -> Command | None:
        return self._rows[phase].get(chord) or self._rows["global"].get(chord)

    def command_for(self, phase: str, chord: Chord) -> Command:
        command = self.lookup(phase, chord)
        if command is not None:
            return command
        if phase in INPUT and not chord.alt_only and not chord.mods & WIN:
            return self._unbound_input
        return COMMANDS["pass_through"]

    def eat_table(self, keyboard: Keyboard) -> dict:
        """The table the TIP looks keys up in (KEYBIND §7.1), in the keyboard's key codes."""
        def coded(phase: str) -> list[tuple[int, Command]]:
            rows = ((keyboard.code(chord), command) for chord, command in self._rows[phase].items()
                    if not chord.typing or (phase == "global" and ime_key(chord)))
            return sorted(((code, command) for code, command in rows if code is not None),
                          key=lambda row: row[0])

        phases = {}
        for phase in self._rows:
            if phase in ("global", "direct"):
                continue
            row = {"eat": [], "pass": []}
            for code, command in coded(phase):
                row["pass" if command.key == "pass" else "eat"].append(code)
            if phase in INPUT:
                row["rest"] = "eat"
            phases[phase] = row
        table = {
            "characters": keyboard.character_vks(),  # the keys typing goes to the engine with
            "phases": phases,
            "global": [{"code": code, "command": command.id} for code, command in coded("global")],
        }
        canonical = json.dumps(table, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return {"rev": sha256(canonical).hexdigest()[:12], **table}


def _read_object(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("JSON オブジェクトが必要です")
    return raw


def _read_binding(row, *, allow_remove: bool) -> tuple[BindingKey, str | None]:
    if (not isinstance(row, list) or len(row) != 3
            or not isinstance(row[0], str) or not isinstance(row[1], str)
            or not (isinstance(row[2], str) or (allow_remove and row[2] is None))):
        raise ValueError("[局面, キー, 機能] の形式ではありません")
    phase, name, command_id = row
    if phase not in PARENT and phase != "global":
        raise ValueError(f"知らない局面: {phase!r}")
    try:
        chord = Chord.parse(name)
    except ValueError as exc:
        raise ValueError(f"読めないキー: {name!r}") from exc
    if not chord_allowed(phase, chord):
        raise ValueError(f"{name} は {phase} に割り当てられません")
    if command_id is not None:
        command = COMMANDS.get(command_id)
        if command is None:
            raise ValueError(f"知らない機能: {command_id!r}")
        if not command_allowed(phase, chord, command):
            raise ValueError(f"{command.label} は {phase} の {name} に割り当てられません")
    return (phase, chord), command_id


@dataclass(frozen=True)
class Preset:
    label: str
    bindings: Bindings
    unbound_input: str


def _read_preset(name: str) -> Preset:
    if name == DEFAULT_PRESET:
        path = PRESET_PATH
    elif name != CUSTOM and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        path = PRESET_PATH.with_name(name + ".json")
    else:
        raise ValueError(f"知らないプリセット: {name!r}")
    raw = _read_object(path)
    label, bindings = raw.get("label"), raw.get("bindings")
    if raw.get("name") != name or not isinstance(label, str) or not isinstance(bindings, list):
        raise ValueError(f"プリセット {name} の形式が不正です")
    unbound_input = raw.get("unbound_input", "commit_and_pass")
    if unbound_input not in ("commit_and_pass", "noop"):
        raise ValueError(f"割り当ての無いキーの機能が不正です: {unbound_input!r}")
    rows = dict(_read_binding(row, allow_remove=False) for row in bindings)
    return Preset(label, rows, unbound_input)


@cache
def _default_preset() -> Preset:
    return _read_preset(DEFAULT_PRESET)


@cache
def default_keymap() -> Keymap:
    preset = _default_preset()
    return Keymap(preset.bindings, preset.unbound_input)


@dataclass
class Custom:
    """The user's own keys: a preset and the rows that differ from it (KEYBIND §5.3)."""
    base: str
    overrides: Bindings = field(default_factory=dict)
    name: str = ""


@dataclass
class KeymapSettings:
    presets: dict[str, Preset]
    use: str = DEFAULT_PRESET  # a preset's name, or CUSTOM: customs[selected]
    customs: list[Custom] = field(default_factory=list)
    selected: int = 0
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def used(self) -> str | int:
        """What typing uses: a preset's name, or the place in `customs` of one of the user's own."""
        return self.selected if self.use == CUSTOM else self.use

    def choose(self, target: str | int) -> None:
        if isinstance(target, int):
            self.use, self.selected = CUSTOM, target
        else:
            self.use = target

    def bindings(self, target: str | int | None = None) -> Bindings:
        """The rows of `target` (default: of what is used)."""
        target = self.used if target is None else target
        if isinstance(target, int):
            custom = self.customs[target]
            return merged_bindings(self.presets[custom.base].bindings, custom.overrides)
        return self.presets[target].bindings

    def compile(self) -> Keymap:
        if self.use == DEFAULT_PRESET:
            return default_keymap()
        used = self.used
        preset = self.presets[self.customs[used].base if isinstance(used, int) else used]
        return Keymap(self.bindings(), preset.unbound_input)

    def copy(self, preset: str) -> int:
        """A preset is never changed: the user's own keys start as a copy of one. Its place in
        `customs`. It is used from now if the preset was."""
        names = {custom.name for custom in self.customs}
        base = self.presets[preset].label + " のコピー"
        name = next(n for n in (base, *(f"{base} {i}" for i in range(2, len(names) + 3))) if n not in names)
        self.customs.append(Custom(preset, name=name))
        if self.use == preset:
            self.choose(len(self.customs) - 1)
        return len(self.customs) - 1

    def remove(self, index: int) -> None:
        """Drops one of the user's own. If it was used, the preset it was made from is."""
        base = self.customs.pop(index).base
        if self.use == CUSTOM:
            if self.selected == index:
                self.use, self.selected = base, 0
            elif self.selected > index:
                self.selected -= 1

    def save(self, data_dir: Path) -> None:
        raw = {"version": 1, "use": self.use}
        if self.use == CUSTOM:
            raw["selected"] = self.selected
        if self.customs:
            raw["customs"] = [{
                "base": custom.base, **({"name": custom.name} if custom.name else {}),
                "overrides": [[phase, str(chord), custom.overrides[phase, chord]] for phase, chord
                              in sorted(custom.overrides, key=lambda key: (key[0], str(key[1])))],
            } for custom in self.customs]
        config.write_json(data_dir / KEYMAP_NAME, raw)


def load_keymap(data_dir: Path, *, list_presets: bool = False) -> KeymapSettings:
    """Use the same parser for the engine and the editor; only the engine applies it to typing."""
    settings = KeymapSettings({DEFAULT_PRESET: _default_preset()})

    def load_preset(name) -> str:
        if not isinstance(name, str):
            raise ValueError("プリセット名がありません")
        if name not in settings.presets:
            try:
                settings.presets[name] = _read_preset(name)
            except (OSError, ValueError) as exc:
                raise ValueError(f"プリセット {name!r} を使えません ({exc})") from exc
        return name

    try:
        raw = _read_object(data_dir / KEYMAP_NAME)
    except FileNotFoundError:
        settings.use = load_preset(PLATFORM_PRESET)
    except (OSError, ValueError) as exc:
        settings.error = f"{KEYMAP_NAME} を読めません ({exc})"
    else:
        try:
            use = raw.get("use", PLATFORM_PRESET)
            # "custom": the form of the file that holds a single set.
            listed = raw["customs"] if "customs" in raw else [raw["custom"]] if "custom" in raw else []
            selected = raw.get("selected", 0)
            try:
                if not isinstance(listed, list) or (use == CUSTOM and not (
                        type(selected) is int and 0 <= selected < len(listed))):
                    raise ValueError("ユーザー定義の形式が不正です")
                for number, item in enumerate(listed, 1):
                    if not isinstance(item, dict) or not isinstance(item.get("overrides"), list):
                        raise ValueError("ユーザー定義の形式が不正です")
                    custom = Custom(load_preset(item.get("base")))
                    if isinstance(item.get("name"), str):
                        custom.name = item["name"].strip()
                    where = "差分" if len(listed) == 1 else f"ユーザー定義 {number} の差分"
                    for index, row in enumerate(item["overrides"], 1):
                        try:
                            key, command = _read_binding(row, allow_remove=True)
                        except ValueError as exc:
                            settings.notes.append(f"{where} {index} 行目: {exc}")
                            continue
                        if command is not None and not implemented(COMMANDS[command]):
                            continue
                        if key in custom.overrides:
                            settings.notes.append(f"{where} {index} 行目: 同じ局面とキーの前の行を無視しました")
                        custom.overrides[key] = command
                    settings.customs.append(custom)
            except ValueError as exc:
                if use == CUSTOM:
                    raise
                settings.customs.clear()
                settings.notes.append(str(exc))
            if use == CUSTOM:
                settings.use, settings.selected = CUSTOM, selected
            else:
                settings.use = load_preset(use)
        except ValueError as exc:
            settings.customs.clear()
            settings.error = str(exc)

    if list_presets:
        for path in sorted(PRESET_PATH.parent.glob("*.json")):
            if path.stem not in settings.presets:
                try:
                    load_preset(path.stem)
                except ValueError:
                    continue
        # The same order whichever is used: the default, then by name.
        settings.presets = {name: settings.presets[name] for name in (
            DEFAULT_PRESET, *sorted(name for name in settings.presets if name != DEFAULT_PRESET))}
    return settings


if __name__ == "__main__":
    # CMake compiles this same preset into the TIP for use before hello.
    import sys

    serialized = json.dumps(default_keymap().eat_table(DEFAULT_KEYBOARD), separators=(",", ":"))
    Path(sys.argv[1]).write_text(
        '#pragma once\n'
        f'inline constexpr char kDefaultKeyTable[] = R"keymap({serialized})keymap";\n',
        encoding="utf-8")
