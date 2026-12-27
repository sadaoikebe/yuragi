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
import gc
import json
import sys
from pathlib import Path

from yuragi.ime.bunsetsu import Candidate
from yuragi.ime.candidates import candidate_note
from yuragi.ime.key_display import KeyDisplay
from yuragi.ime.session import ImeSession
from yuragi.ime.learning import DEFAULT_LEARNING_PATH
from yuragi.ime.personal import DEFAULT_PERSONAL_PATH
from yuragi.ime.config import DEFAULTS, SETTINGS
from yuragi.ime.loading import build_converter, freeze_after_dictionary_load, load_session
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
    fields = {"candidates": [c.surface for c in rows]}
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
    reply = {
        "direct": sess.direct,
        "input_mode": sess.input_mode,
        "phase": sess.phase,
        "composition": sess.composition,
        "commit": "",
        "converted": sess.converted,
        "fsm": sess.fsm.state,
        "n_tokens": len(sess.tokens),
        "timer": sess.fsm.timer_deadline,
        "cand_index": sess.cand_index,
        "segments": sess.segment_snapshot(),
        "focus": sess.focus,
        "candidate_page": sess.candidate_page,
        "has_next_page": sess.has_next_page,
        "predicting": sess.predicting,
        "pending": False,
    }
    reply.update(candidate_fields(sess.rows))
    if ranges := sess.ambiguous_ranges():
        reply["ambiguous_ranges"] = ranges
    reply.update(suggestion_fields(sess))
    if (caret := sess.caret) is not None:
        reply["caret"] = caret
    if op == "down" and eat is not None:
        reply["eat"] = eat
        if again:
            reply["again"] = True
    # A key's own command, or a lone thumb key found alone by this event (up, timeout, a down)
    # or by one that waited for the LM (resolve).
    if op in ("down", "up", "timeout", "resolve") and key_global is not None:
        reply["global"] = key_global
        if key_global == "open_word_register":
            reply["word"], reply["reading"] = sess.word_registration()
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
    lm = parser.add_argument_group("LM: zenz-v2.5")
    lm.add_argument("--lm-rescore", action="store_true",
                    help="convert with zenz on Space (needs torch+transformers)")
    lm.add_argument("--lm-model", default=None,
                    help="HF model id or local directory (default Miwa-Keita/zenz-v2.5-medium)")
    lm.add_argument("--lm-cpu-model", action="append", default=None,
                    help="model for the CPU, tried in order (repeat; default --lm-model)")
    lm.add_argument("--lm-alpha", type=float, default=argparse.SUPPRESS,
                    help="weight of zenz's reading NLL (default 1)")
    lm.add_argument("--lm-k", type=int, default=argparse.SUPPRESS,
                    help="k-best surfaces whose readings are compared (default 4)")
    lm.add_argument("--lm-steps", type=int, default=argparse.SUPPRESS,
                    help="cap on zenz reviews per kana run (default: until the draft passes)")
    lm.add_argument("--lm-review-ms", type=float, default=argparse.SUPPRESS,
                    help="reviews after a kana run's first stop this long after the "
                         "conversion started (default zenz.REVIEW_BUDGET_MS)")
    lm.add_argument("--lm-threads", type=int, default=argparse.SUPPRESS, help="torch CPU threads (default 4)")
    lm.add_argument("--lm-device", choices=("cuda", "mps", "cpu"), default=None,
                    help="force a device (default: try CUDA devices, the Mac's GPU, then the CPU)")
    lm.add_argument("--lm-timing", action="store_true",
                    help="log the LM's time per conversion to stderr (no text)")
    return parser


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
    settings = vars(args)
    # Pipes default to cp1252 on Windows; Japanese composition must be UTF-8.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    with freeze_after_dictionary_load():
        sess = load_session(settings)
    if settings["lm_rescore"]:
        # A machine without torch/transformers still gets a working IME.
        try:
            sess.lm = build_converter(settings)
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
        reply = process_request(sess, msg, log_text=args.log_text, lm_timing=settings["lm_timing"])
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
