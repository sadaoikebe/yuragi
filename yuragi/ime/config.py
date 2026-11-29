"""The engine's settings file, ~/.yuragi-ime/config.json.

Eight settings, each one of its values (the first is the default):

  learning     "on" or "off": learn from conversions (DESIGN「学習履歴のファイル」)
  prediction   "auto", "tab" or "off": continuations of unconverted input
  lm_rescore   true or false: rescore the candidates with the language model
  keyboard     "auto" or "kb232": a JIS keyboard the OS cannot tell from the standard one
               (docs/JIS.md §2)
  space_thumb  "auto", "right" or "left": the thumb that presses Space on a JIS keyboard
               ("auto": either, decided at conversion)
  chord_wait, sequential_split, thumb_join
               milliseconds, in a range: the chord timings CHORD_WAIT_MS, SEQUENTIAL_SPLIT_MS and
               THUMB_JOIN_MS (docs/JIS-FSM.md §3)

A key the engine does not know is ignored. A timing outside its range becomes the
nearest one in it, and any other value the setting does not have becomes the default. No file
means the defaults; a file that cannot be used (broken JSON) means the defaults
too, and the engine logs why. The engine reads the file when it starts; the management
window (admin_ui) edits it. The TIP keeps its own tip.json (read by the C++ side).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

from yuragi.chord.fsm import THUMB_JOIN_MS, SEQUENTIAL_SPLIT_MS, CHORD_WAIT_MS

DEFAULT_RUNTIME_DIR = Path.home() / ".yuragi-ime"  # the user's data: config.json, logs, ...
CONFIG_NAME = "config.json"


def _range(default: int, first: int, last: int) -> tuple:
    """Every millisecond of a range, the default first."""
    return (default, *(ms for ms in range(first, last + 1) if ms != default))


RANGES = {"chord_wait": (50, 250), "sequential_split": (0, 40), "thumb_join": (10, 60)}
SETTINGS = {
    "learning": ("on", "off"),
    "prediction": ("auto", "tab", "off"),
    "lm_rescore": (True, False),
    "keyboard": ("auto", "kb232"),
    "space_thumb": ("auto", "right", "left"),
    "chord_wait": _range(CHORD_WAIT_MS, *RANGES["chord_wait"]),
    "sequential_split": _range(SEQUENTIAL_SPLIT_MS, *RANGES["sequential_split"]),
    "thumb_join": _range(THUMB_JOIN_MS, *RANGES["thumb_join"]),
}
DEFAULTS = {name: values[0] for name, values in SETTINGS.items()}


def _fit(name: str, value):
    """A value the setting has: a timing is brought into its range, and anything else the
    setting does not have is the default."""
    if name in RANGES:
        first, last = RANGES[name]
        try:
            return min(max(int(value), first), last)
        except (TypeError, ValueError, OverflowError):  # no number
            return DEFAULTS[name]
    return value if value in SETTINGS[name] else DEFAULTS[name]


def _object(path: Path) -> dict:
    """The file's whole object; raises ValueError when it cannot be used."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))  # a BOM is fine
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return raw


def stored(path: Path) -> dict:
    """The file's settings, as written; raises ValueError when it cannot be used."""
    return {key: value for key, value in _object(path).items() if key in SETTINGS}


def load(path: Path) -> dict:
    """Every setting: the file's value, fitted to the setting, or the default."""
    try:
        return {**DEFAULTS, **{name: _fit(name, value) for name, value in stored(path).items()}}
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        print(f"{path}: not used, built-in defaults instead ({exc})", file=sys.stderr)
        return dict(DEFAULTS)


def write_json(path: Path, raw: dict) -> None:
    """Replace the file atomically."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            json.dump(raw, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def set_setting(path: Path, key: str, value) -> None:
    """Write one setting into the file. A broken file raises ValueError (it is
    not overwritten). What this version does not know stays in the file: it
    is another version's."""
    raw = _object(path)
    raw[key] = value
    write_json(path, raw)
