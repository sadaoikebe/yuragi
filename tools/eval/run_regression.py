"""Run conversion regression gates: python3 -m tools.eval.run_regression."""

from __future__ import annotations

from itertools import islice

from yuragi.ime.candidates import candidates
from yuragi.lattice.mozc_dict import BOS_ID, load_lex
from yuragi.lattice.table import load_table, reverse_table
from yuragi.lattice.token_viterbi import decode_tokens, paths


def main() -> int:
    try:
        reverse = reverse_table(load_table())
        lex = load_lex()
    except Exception as exc:
        print(f"FAIL setup error: {exc}")
        return 1

    def tokens(reading: str) -> list[dict]:
        return [reverse[kana] for kana in reading]

    def best(reading: str) -> tuple[bool, str]:
        result = decode_tokens(tokens(reading), lex)
        return result.surface == reading, f"surface={result.surface!r}"

    def check_nbest(reading: str, expected: set[str], *, exclude: bool) -> tuple[bool, str]:
        surfaces = [path.surface for path in islice(paths(tokens(reading), lex), 8)]
        matches = expected.intersection(surfaces)
        passed = not matches if exclude else matches == expected
        return passed, f"surfaces={surfaces!r}"

    def offers(reading: str, spelling: str) -> tuple[bool, str]:
        for row in candidates(tokens(reading), lex, BOS_ID, BOS_ID):
            if row.surface == spelling and row.reading == reading:
                return True, f"{reading} → {spelling}"
        return False, f"missing {spelling} for {reading}"

    gates = (
        ("おはよう 1-best", lambda: best("おはよう")),
        ("どうぞ 1-best", lambda: best("どうぞ")),
        ("どうぞ n-best excludes 王族 and 翁",
         lambda: check_nbest("どうぞ", {"王族", "翁"}, exclude=True)),
        ("きどく n-best includes 既読 and 記憶",
         lambda: check_nbest("きどく", {"既読", "記憶"}, exclude=False)),
        # RID pruning loses 既読 before the rest of the phrase.
        ("きどくにない n-best includes 既読にない and 記憶にない",
         lambda: check_nbest("きどくにない", {"既読にない", "記憶にない"}, exclude=False)),
        ("ぼく offers 木", lambda: offers("ぼく", "木")),
        ("かっこ offers 「」", lambda: offers("かっこ", "「」")),
    )
    all_passed = True
    for name, gate in gates:
        try:
            passed, detail = gate()
        except Exception as exc:
            passed, detail = False, f"error: {exc}"
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")
        all_passed &= passed
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
