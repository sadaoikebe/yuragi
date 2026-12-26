"""Engine settings, and loading what a session converts with."""
from __future__ import annotations

from contextlib import contextmanager
import gc
import json
from pathlib import Path
import sys

from yuragi.ime.learning import LearningStore
from yuragi.ime.personal import PersonalLexicon
from yuragi.ime.keyboard_setting import key_keyboards, space_sides
from yuragi.ime.session import ImeSession, Layout
from yuragi.chord.keys import Keyboard
from yuragi.lattice.table import load_table


def lm_candidates(settings: dict) -> list[tuple[str, str]]:
    """(device, model) in the order they are tried (CONVERSION「装置とモデル」).

    Each CUDA device with --lm-model, then the CPU with each --lm-cpu-model (with
    --lm-model if none is given). A Mac's GPU (MPS) is not tried: it is slower than the
    CPU there (PERFORMANCE §5.1). --lm-device: that device and --lm-model only."""
    from yuragi.ime.zenz import DEFAULT_MODEL, cuda_devices

    model = settings.get("lm_model") or DEFAULT_MODEL
    device = settings.get("lm_device")
    if device is not None:
        return [(device, model)]
    cpu_models = settings.get("lm_cpu_model") or [model]
    return [(d, model) for d in cuda_devices()] + [("cpu", m) for m in cpu_models]


def build_converter(settings: dict, *, warm_conversion=None, log=None):
    """Return the first converter whose placement and warm-up succeed.

    The last candidate's failure is raised."""
    from yuragi.ime.zenz import (DEFAULT_ALPHA, DEFAULT_K, DEFAULT_STEPS,
                                DEFAULT_THREADS, REVIEW_BUDGET_MS, ZenzConverter, ZenzModel)

    if log is None:
        def log(message):
            print(message, file=sys.stderr, flush=True)

    def prepare(device, model):
        converter = ZenzConverter(
            ZenzModel(model,
                      threads=settings.get("lm_threads", DEFAULT_THREADS),
                      device=device),
            alpha=settings.get("lm_alpha", DEFAULT_ALPHA),
            k=settings.get("lm_k", DEFAULT_K),
            steps=settings.get("lm_steps", DEFAULT_STEPS),
            review_budget_ms=settings.get("lm_review_ms", REVIEW_BUDGET_MS),
            # A batch of dictionary candidates can exceed the conversion deadline on CPU.
            rank_candidates=device != "cpu")
        converter.warm_up()
        if warm_conversion is not None:
            warm_conversion(converter)
        return converter

    candidates = lm_candidates(settings)
    for index, (device, model) in enumerate(candidates):
        last = index == len(candidates) - 1
        name = Path(model).name or model
        try:
            return prepare(device, model)
        except Exception as exc:
            if last:
                raise
            log(f"LM startup failed: {name} on {device} ({type(exc).__name__})")
        # Collect cycles from the failed model before trying a fresh one.
        gc.collect()


@contextmanager
def freeze_after_dictionary_load():
    """Skip automatic collections during startup, then freeze the long-lived dictionary."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
        gc.freeze()
    finally:
        if enabled:
            gc.enable()


def load_layouts(settings: dict, keyboard: Keyboard) -> dict[str | None, Layout]:
    """What the engine's sessions type with, by the keyboard a key names (docs/MACOS.md §5.1).

    keyboard: the one of a key that names none (None): what the engine decided when it
    started (docs/JIS.md §2).
    """
    keyboards = {None: keyboard, **key_keyboards(settings["keyboard"])}
    faces = own_faces(settings["kana_file"])
    layouts = {}
    for name, keyboard in keyboards.items():
        table = load_table(keyboard.kana)
        for key in table["keys"].keys() & faces.keys():
            table["keys"][key].update(faces[key])
        layouts[name] = Layout(keyboard, table, space_sides(keyboard, settings["space_thumb"]))
    return layouts


def own_faces(path: Path) -> dict:
    """The faces the user changed (docs/CONVERSION.md §10): kana.json in the data directory, the
    kana table's "keys" with only the faces to change. No file means none; a file that cannot
    be used means none too, and the log says why."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))  # a BOM is fine
        keys = raw.get("keys") if isinstance(raw, dict) else None
        if not (isinstance(keys, dict) and all(
                isinstance(faces, dict)
                and all(text is None or isinstance(text, str) for text in faces.values())
                for faces in keys.values())):
            raise ValueError('it does not hold "keys" with faces')
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        print(f"{path}: not used ({exc})", file=sys.stderr)
        return {}
    print(f"{path}: the faces of {len(keys)} key(s)", file=sys.stderr)
    return keys


def load_session(settings: dict, *, lex=None) -> ImeSession:
    """Load expensive resources once, for the engine's sessions or the stdio host.

    lex: an already loaded lexicon (the engine loads it itself).
    """
    store = LearningStore(settings["learning_file"]) if settings["learning"] == "on" else None
    sess = ImeSession(_learning=store, _lex=lex, personal=PersonalLexicon(settings["personal_file"]),
                      prediction=settings["prediction"])
    sess.load()
    if sess.prediction != "off":
        # Sort the base readings once. Personal additions have their own small index.
        sess.predict_index.keys(sess._lex)
    sess._sync_personal()
    return sess
