"""The engine's request protocol, and a stdio host for tests and evaluation.

The product talks to the engine through yuragi.engine (DESIGN「通信」); this
module holds what both share: dispatch() applies one request to a session and
returns the reply. ``python -m yuragi.ime.server`` serves one session over
stdin/stdout for tests and evaluation only (not a product path).

One JSON object per line:
  {"op":"down","vk":74,"t":123}
  {"op":"up","vk":74,"t":150}
  {"op":"timeout","t":200}
  {"op":"down","vk":65,"t":220,"mods":["shift"]}
  {"op":"down","vk":65,"t":230,"caps_lock":true}  # Caps Lock is on (absent: off)
  {"op":"down","vk":192,"t":240,"keyboard":"jis106"}  # the keyboard it was typed on (absent: the engine's own)
  {"op":"down","vk":39,"t":250,"mods":["shift"]}  # extend focused bunsetsu
  {"op":"down","vk":37,"t":280,"mods":["shift"]}  # shrink focused bunsetsu
  {"op":"reset"}  # focus loss or application-terminated composition; no commit
  {"op":"set_direct","direct":true}
  {"op":"set_mode","mode":"katakana"}
  {"op":"down","vk":9,"t":300}  # Tab: predictions for the input, if any
  {"op":"suggest","t":500}  # poll for an idle prediction
Reply: {"composition":"...","commit":"...","phase":"composing","fsm":"S1","pending":false}
eat: whether the down was consumed (present on down replies). While the LM
      is pending, a down that could be consumed is reserved for later dispatch.
predicting: the candidates are predictions with focus.
suggestion_hint: footer for predictions offered without focus.
suggest_at: optional idle deadline for the TIP to send {"op":"suggest","t":...}.
pending: the conversion awaits the LM (engine).
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import gc
import json
import sys
from pathlib import Path

from yuragi.ime.bunsetsu import Candidate
from yuragi.ime.candidates import candidate_note
from yuragi.ime.key_display import KeyDisplay
from yuragi.ime.session import ImeSession, Layout
from yuragi.chord.fsm import ChordFsm
from yuragi.chord.keys import Keyboard
from yuragi.ime.keyboard_setting import key_keyboards, space_sides
from yuragi.lattice.table import load_table
from yuragi.ime.learning import DEFAULT_LEARNING_PATH, LearningStore
from yuragi.ime.personal import DEFAULT_PERSONAL_PATH, PersonalLexicon
from yuragi.ime.config import DEFAULTS, SETTINGS
from yuragi.ime.predict import DEFAULT_MODE as DEFAULT_PREDICTION, MODES as PREDICTION_MODES


def dispatch(sess: ImeSession, msg: dict) -> dict:
    """Shared protocol path for the engine, the stdio host and transcript tests."""
    if msg.get("op") == "suggest":
        return suggestion_reply(sess, msg)
    commit = apply_op(sess, msg)
    reply = snapshot(sess, msg.get("op"), eat=sess.key_eat, key_global=sess.key_global,
                     again=sess.key_again)
    set_reply_commit(sess, msg, reply, commit)
    if "seq" in msg:
        reply["seq"] = msg["seq"]
    return reply


def set_reply_commit(sess: ImeSession, msg: dict, reply: dict, commit: str) -> None:
    reply["commit"] = commit
    if commit:
        if sess.commit_caret_back:
            reply["commit_caret"] = len(commit) - sess.commit_caret_back
        sess.bind_commit(msg.get("seq"))
    sess.commit_caret_back = 0


def apply_op(sess: ImeSession, msg: dict) -> str:
    """Apply one request to the session; return the committed text."""
    op = msg.get("op")
    commit = ""
    t = int(msg.get("t", 0))
    if op in ("down", "up"):
        down, vk, mods = op == "down", int(msg["vk"]), msg.get("mods")
        if down:
            sess.use_keyboard(msg.get("keyboard"))
        if down and sess.starts_input(vk, mods):
            after = msg.get("after_commit_seq")
            sess.start_input(msg.get("left_context"), after if type(after) is int else None,
                             disconnected=after is None and "after_commit_seq" in msg)
        commit = sess.on_key(down, vk, t, mods=mods, caps_lock=msg.get("caps_lock") is True) or ""
    elif op == "timeout":
        commit = sess.on_timeout(t) or ""
    elif op == "reset":
        sess.reset()
    elif op == "set_direct":
        commit = sess.set_direct(msg["direct"], commit=msg.get("commit") is True) or ""
    elif op == "set_mode":
        commit = sess.set_mode(msg.get("mode")) or ""
    sess.schedule_suggestion(t)
    return commit


def candidate_fields(rows: list[Candidate]) -> dict:
    fields = {"candidates": [c.surface for c in rows],
              "candidate_kinds": [c.kind for c in rows]}
    notes = [candidate_note(c) for c in rows]
    if any(notes):
        fields["candidate_notes"] = notes
    return fields


def suggestion_fields(sess: ImeSession) -> dict:
    fields = {}
    if sess.suggest_at is not None:
        fields["suggest_at"] = sess.suggest_at
    if sess.suggestion is not None:
        rows = sess.suggestion.rows
        display = KeyDisplay(sess.keyboard, sys.platform)
        fields["suggestion_hint"] = display.suggestion_hint(sess.keymap.prediction_keys())
        fields.update(suggesting=True, cand_index=-1, **candidate_fields(rows))
    return fields


def suggestion_reply(sess: ImeSession, msg: dict, *, busy: bool = False) -> dict:
    sess.suggest(int(msg.get("t", 0)), busy=busy)
    reply = {"suggestion_only": True, **suggestion_fields(sess)}
    if "seq" in msg:
        reply["seq"] = msg["seq"]
    return reply


def snapshot(sess: ImeSession, op, *, eat: bool | None = None,
             key_global: str | None = None, again: bool = False) -> dict:
    """The reply for the session's state; the caller fills in commit."""
    fields = candidate_fields(sess.rows)
    reply = {
        "direct": sess.direct,
        "input_mode": sess.input_mode,
        "pass_through": ((sess.direct and op in ("down", "up"))
                         or (op == "down" and eat is False)),
        "phase": sess.phase,
        "composition": sess.composition,
        "commit": "",
        "converted": sess.converted,
        "fsm": sess.fsm.state,
        "n_tokens": len(sess.tokens),
        "timer": sess.fsm.timer_deadline,
        "candidates": fields["candidates"],
        "cand_index": sess.cand_index,
        "segments": sess.segment_snapshot(),
        "focus": sess.focus,
        "candidate_page": sess.candidate_page,
        "candidate_kinds": fields["candidate_kinds"],
        "has_next_page": sess.has_next_page,
        "predicting": sess.predicting,
        "pending": False,
    }
    if ranges := sess.ambiguous_ranges():
        reply["ambiguous_ranges"] = ranges
    if "candidate_notes" in fields:
        reply["candidate_notes"] = fields["candidate_notes"]
    reply.update(suggestion_fields(sess))
    if (caret := sess.caret) is not None:
        reply["caret"] = caret
    if op == "down" and eat is not None:
        reply["eat"] = eat
        if again:
            reply["again"] = True
    # A key's own command, or a lone thumb key found alone by this event (up, timeout, a down).
    if op in ("down", "up", "timeout") and key_global is not None:
        reply["global"] = key_global
    return reply


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--log-text", action="store_true", help="log composition/commit text to stderr (private input)"
    )
    parser.add_argument("--learning-file", type=Path, default=DEFAULT_LEARNING_PATH,
                        help="local UTF-8 JSONL history (written when learning is on)")
    parser.add_argument("--learning", choices=SETTINGS["learning"], default=DEFAULTS["learning"],
                        help="on (the default): learn from conversions; off: neither "
                             "record nor use the history")
    parser.add_argument("--personal-file", type=Path, default=DEFAULT_PERSONAL_PATH,
                        help="the user's word list (JSONL; edit in the management window)")
    parser.add_argument("--prediction", choices=PREDICTION_MODES, default=DEFAULT_PREDICTION,
                        help="offer continuations automatically (auto, the default), "
                             "on Tab (tab), or never (off)")
    lm = parser.add_argument_group("LM: zenz-v2.5 (on by default in the engine)")
    lm.add_argument("--lm-rescore", action="store_true", default=None,
                    help="convert with zenz on Space (needs torch+transformers)")
    lm.add_argument("--no-lm-rescore", action="store_false", dest="lm_rescore",
                    help="convert without the LM (the engine's default is with it)")
    lm.add_argument("--lm-model", default=None,
                    help="HF model id or local directory (default Miwa-Keita/zenz-v2.5-medium)")
    lm.add_argument("--lm-cpu-model", action="append", default=None,
                    help="model for the CPU, tried in order (repeat; default --lm-model)")
    lm.add_argument("--lm-alpha", type=float, default=None,
                    help="weight of zenz's reading NLL (default 1)")
    lm.add_argument("--lm-k", type=int, default=None,
                    help="k-best surfaces whose readings are compared (default 4)")
    lm.add_argument("--lm-steps", type=int, default=None,
                    help="cap on zenz reviews per kana run (default: until the draft passes)")
    lm.add_argument("--lm-review-ms", type=float, default=None,
                    help="reviews after a kana run's first stop this long after the "
                         "conversion started (default zenz.REVIEW_BUDGET_MS)")
    lm.add_argument("--lm-threads", type=int, default=None, help="torch CPU threads (default 4)")
    lm.add_argument("--lm-device", choices=("cuda", "mps", "cpu"), default=None,
                    help="force a device (default: try CUDA devices, the Mac's GPU, then the CPU)")
    lm.add_argument("--lm-timing", action="store_true",
                    help="log the LM's time per conversion to stderr (no text)")
    return parser


class LmTooSlow(RuntimeError):
    """Every device/model took longer than the calibration limit: convert without the LM.

    fastest_ms: the best calibration time among them (None if none got that far)."""

    def __init__(self, message: str, fastest_ms: float | None = None):
        super().__init__(message)
        self.fastest_ms = fastest_ms


def lm_candidates(args) -> list[tuple[str, str]]:
    """(device, model) in the order they are tried (CONVERSION「装置とモデル」).

    Each CUDA device with --lm-model, then the CPU with each --lm-cpu-model (with
    --lm-model if none is given). A Mac's GPU (MPS) is not tried: it is slower than the
    CPU there (PERFORMANCE §5.1). --lm-device: that device and --lm-model only."""
    from yuragi.ime.zenz import DEFAULT_MODEL, cuda_devices

    model = args.lm_model or DEFAULT_MODEL
    device = args.lm_device
    if device is not None:
        return [(device, model)]
    cpu_models = args.lm_cpu_model or [model]
    return [(d, model) for d in cuda_devices()] + [("cpu", m) for m in cpu_models]


def build_converter(args, *, warm_conversion=None, calibration=None, log=None):
    """Return the first converter that completes placement and warm-up and, given
    calibration(converter) -> ms, whose time is within the calibration limit.

    The last candidate's failure is raised; LmTooSlow if none was fast enough."""
    from yuragi.ime.zenz import (CALIBRATION_LIMIT_MS, DEFAULT_ALPHA, DEFAULT_K, DEFAULT_STEPS,
                                DEFAULT_THREADS, REVIEW_BUDGET_MS, ZenzConverter, ZenzModel)

    budget = args.lm_review_ms
    if log is None:
        def log(message):
            print(message, file=sys.stderr, flush=True)
    # A developer's --require-lm takes the last candidate however slow it is.
    keep_last = getattr(args, "require_lm", False)

    def prepare(device, model):
        converter = ZenzConverter(
            ZenzModel(model,
                      threads=DEFAULT_THREADS if args.lm_threads is None else args.lm_threads,
                      device=device),
            alpha=DEFAULT_ALPHA if args.lm_alpha is None else args.lm_alpha,
            k=DEFAULT_K if args.lm_k is None else args.lm_k,
            steps=DEFAULT_STEPS if args.lm_steps is None else args.lm_steps,
            review_budget_ms=REVIEW_BUDGET_MS if budget is None else budget,
            # A batch of dictionary candidates can exceed the conversion deadline on CPU.
            rank_candidates=device != "cpu")
        converter.warm_up()
        if warm_conversion is not None:
            warm_conversion(converter)
        return converter

    candidates = lm_candidates(args)
    fastest = None
    for index, (device, model) in enumerate(candidates):
        last = index == len(candidates) - 1
        name = Path(model).name or model
        try:
            converter = prepare(device, model)
        except Exception as exc:
            if last:
                raise
            log(f"LM startup failed: {name} on {device} ({type(exc).__name__})")
        else:
            if calibration is None:
                return converter
            ms = converter.calibration_ms = calibration(converter)
            log(f"LM calibration: {name} on {device}: {ms:.0f} ms")
            if ms <= CALIBRATION_LIMIT_MS or (keep_last and last):
                return converter
            log(f"LM too slow: {name} on {device} (limit {CALIBRATION_LIMIT_MS} ms)")
            fastest = ms if fastest is None else min(fastest, ms)
            converter = None
        # Collect cycles from the failed or rejected model before trying a fresh one.
        gc.collect()
    raise LmTooSlow("no device and model within the calibration limit", fastest)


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


def load_layouts(args, keyboard: Keyboard) -> dict[str | None, Layout]:
    """What the engine's sessions type with, by the keyboard a key names (docs/MACOS.md §5.1).

    keyboard: the one of a key that names none (None): what the engine decided when it
    started (docs/JIS.md §2).
    """
    keyboards = {None: keyboard, **key_keyboards(args.keyboard)}
    faces = own_faces(args.kana_file)
    layouts = {}
    for name, keyboard in keyboards.items():
        table = load_table(keyboard.kana)
        for key in table["keys"].keys() & faces.keys():
            table["keys"][key].update(faces[key])
        layouts[name] = Layout(keyboard, table, space_sides(keyboard, args.space_thumb))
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


def new_fsm(args) -> ChordFsm:
    """The chord FSM with the user's timings (config.json)."""
    return ChordFsm(chord_wait_ms=args.chord_wait, sequential_split_ms=args.sequential_split,
                    thumb_join_ms=args.thumb_join)


def load_session(args, *, lex=None) -> ImeSession:
    """Load expensive resources once, for the engine's sessions or the stdio host.

    lex: an already loaded lexicon (the engine loads it itself).
    """
    store = LearningStore(args.learning_file) if args.learning == "on" else None
    sess = ImeSession(_learning=store, _lex=lex, personal=PersonalLexicon(args.personal_file),
                      prediction=args.prediction)
    sess.load()
    if sess.prediction != "off":
        # Sort the base readings once. Personal additions have their own small index.
        sess.predict_index.keys(sess._lex)
    sess._sync_personal()
    return sess


def process_request(sess: ImeSession, msg: dict, *, log_text=False, lm_timing=False) -> dict:
    converter = sess.lm
    if converter is not None:
        converter.last = {}
    reply = dispatch(sess, msg)
    if lm_timing and converter is not None and converter.last:
        print(json.dumps({"lm": {k: round(v, 3) if isinstance(v, float) else v
                                 for k, v in converter.last.items()}}),
              file=sys.stderr, flush=True)
    if log_text and "composition" in reply:
        print(json.dumps({"composition": reply["composition"], "commit": reply["commit"]},
                         ensure_ascii=False), file=sys.stderr, flush=True)
    return reply


def main() -> None:
    args = argument_parser().parse_args()  # a developer's host: the command line only
    if args.lm_rescore is None:
        args.lm_rescore = False  # the stdio host converts without the LM unless asked
    # Pipes default to cp1252 on Windows; Japanese composition must be UTF-8.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    with freeze_after_dictionary_load():
        sess = load_session(args)
    if args.lm_rescore:
        # A machine without torch/transformers still gets a working IME.
        try:
            sess.lm = build_converter(args)
        except Exception as exc:
            print(f"LM unavailable ({type(exc).__name__}); continuing without it",
                  file=sys.stderr, flush=True)
        else:
            gc.freeze()  # keep the model out of full collections too
    print(json.dumps({"ok": True, "msg": "ready"}, ensure_ascii=True), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if msg.get("op") == "quit":
            break
        reply = process_request(sess, msg, log_text=args.log_text, lm_timing=args.lm_timing)
        print(
            json.dumps(
                reply,
                ensure_ascii=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Exception messages (e.g. invalid int input) may contain request text.
        print(f"server error: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1)
