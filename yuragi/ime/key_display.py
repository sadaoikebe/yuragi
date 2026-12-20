"""Key labels for settings and candidate windows. The editor saves the original chord."""

from collections.abc import Iterable

from yuragi.chord.keys import Chord, Keyboard

# An omitted key keeps its name. None hides a row until the user presses the key.
# A whole combination takes precedence over its last key (KEYBIND §4.1).
_COMMON = {
    "Left": "←", "Right": "→", "Up": "↑", "Down": "↓", "ImeOn": None, "ImeOff": None,
    "NumpadAdd": "テンキー +", "NumpadSubtract": "テンキー −", "NumpadMultiply": "テンキー *",
    "NumpadDivide": "テンキー /", "NumpadDecimal": "テンキー .",
    **{f"Numpad{i}": f"テンキー {i}" for i in range(10)},
}
_KB232 = {"Space": "空白", "Backspace": "後退", "Esc": "取消", "Tab": "タブ", "]": None}
_MAC = {"Ctrl": "Control", "Alt": "Option", "Backspace": "Delete", "Delete": "⌦", "Enter": "Return",
        "半角/全角": None, "ひらがな": None, "カタカナ": None}
_MAC_JIS = {"無変換": "英数", "変換": "かな", "\\": "_"}
_WINDOWS_US = {
    "漢字": "Alt+`", "英数": "Shift+CapsLock", "ひらがな": "Ctrl+CapsLock",
    "カタカナ": "Alt+CapsLock", "Ctrl+半角/全角": "Ctrl+`",
    "Alt+`": None, "Ctrl+`": None, "Shift+CapsLock": None, "Ctrl+CapsLock": None, "Alt+CapsLock": None,
}


class KeyDisplay:
    def __init__(self, keyboard: Keyboard, platform: str):
        self.keyboard = keyboard
        self.platform = platform
        us = keyboard.name == "ansi101"
        mac = platform == "darwin"
        windows = platform == "win32"
        self.title = "US 配列" if us else "日本語配列"
        names = _COMMON.copy()
        if not windows:
            names.update({f"F{i}": None for i in range(13, 25)})
        if mac:
            names.update({"英数": None, "漢字": None, "CapsLock": None, "Insert": None})
        if us:
            names.update({"無変換": None, "変換": None, "半角/全角": None})
            names.update(_WINDOWS_US if windows else {"英数": None, "漢字": None, "ひらがな": None, "カタカナ": None})
        else:
            names["カタカナ"] = "Shift+ひらがな"
            if not mac:
                names.update({"漢字": "Alt+半角/全角", "Alt+半角/全角": None})
            if windows:
                names.update({"CapsLock": None, "Shift+CapsLock": "Shift+英数"})

        if keyboard.name == "kb232":
            self.title = "富士通 FMV-KB232"
            names.update(_KB232)
        elif mac:
            self.title = "Mac " + self.title
            names.update(_MAC)
            if not us:
                names.update(_MAC_JIS)
        elif windows:
            self.title = "Windows " + self.title

        self._names = names
        self._added: dict[str, Chord] = {}
        self.chords: dict[str, Chord] = {}
        self.modifiers = "・".join(names.get(m, m) for m in ("Shift", "Ctrl", "Alt"))

    def _visible(self, chord: Chord) -> bool:
        label = self._names.get(str(chord), self._names.get(chord.key, chord.key))
        return label is not None and self.keyboard.code(chord) is not None

    def suggestion_hint(self, keys: Iterable[Chord]) -> str:
        # Prefer Tab, then fewer modifiers, independent of the binding order.
        key = min((k for k in keys if self._visible(k)),
                  key=lambda k: (k != Chord("Tab"), k.mods.bit_count(), str(k)), default=None)
        return f"{self.label(key)} で選択" if key else "予測候補"

    def label(self, chord: Chord) -> str:
        name = str(chord)
        if label := self._names.get(name):
            return label
        return "+".join(self._names.get(part) or part for part in name.split("+"))

    def pick(self, chord: Chord) -> None:
        label = self.label(chord)
        if label in self._added or str(chord) not in self.chords:
            self._added[label] = chord

    def set_rows(self, chords: Iterable[Chord]) -> None:
        # A key actually received takes precedence over a binding with the same label.
        shown = {self.label(k): k for k in set(chords) if self._visible(k)}
        shown.update(self._added)
        ordered = sorted(shown.items(), key=lambda item: item[0].casefold())
        self.chords = {str(key): key for _, key in ordered}
