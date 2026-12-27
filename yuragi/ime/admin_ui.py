"""What the settings window does: word registration, learning, settings, keys, status.

A thin shell over personal and config, on the same files the engine uses.
The windows (Windows: src/settings, macOS: src/mac/settings) reach it through admin_service.

Everything the window shows is Japanese: setting names, values, descriptions,
status and messages come from the tables here.

Word and learning changes reach a running engine at its next conversion or
keystroke; timings at reload_data, and other settings when the engine starts.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime
import io
from pathlib import Path
from uuid import uuid4

from . import broker_client, config, keymap, personal, word_import
from .learning import Confirmation, LearningStore



@dataclass(frozen=True)
class Outcome:
    """What an action did, for the status line; ok=False is shown as an error."""
    ok: bool
    message: str


@dataclass(frozen=True)
class SettingText:
    label: str
    help: str
    values: dict | None = None  # config value -> label for choices, None for timings


# The settings config.json holds, in the order the window lists them.
SETTINGS: dict[str, SettingText] = {
    "keyboard": SettingText(
        "キーボード", "親指シフトキーボードを使うときに選びます。US キーボードでは使いません。",
        {"auto": "標準（US・JIS）", "kb232": "富士通 FMV-KB232"}),
    "learning": SettingText(
        "学習", "確定した変換を覚えて、次から先頭に出します。",
        {"on": "学習する", "off": "使わない"}),
    "prediction": SettingText(
        "入力の予測", "学習した内容と辞書から続きの候補を出します。"
        "「キー」画面で「入力中」の「予測候補」に割り当てたキーで選べます。",
        {"auto": "自動で出す", "tab": "キー操作で出す", "off": "使わない"}),
    "lm_rescore": SettingText(
        "言語モデル", "変換するとき、言語モデル（zenz-v2.5）が読みと直前に確定した文から"
        "変換の結果を選びます。使わないときは、辞書だけで変換します。",
        {True: "使う", False: "使わない"}),
    "space_thumb": SettingText(
        "スペースバーの親指", "スペースバーを押す親指を決めます。US キーボードでは使いません。",
        {"auto": "ゆらぎ（自動）", "right": "右親指", "left": "左親指"}),
    "chord_wait": SettingText(
        "同時打鍵待機時間", "文字キーと親指キーを押す時刻のずれがこの時間より短ければ、同時打鍵になります。"),
    "sequential_split": SettingText(
        "逐次打鍵分離時間", "先のキーを離す直前に次のキーを押したとき、両方を押していた時間がこの時間より短ければ、"
        "同時打鍵ではなく順に打ったものとして扱います。"),
    "thumb_join": SettingText(
        "親指キー重複時間", "1 回の親指の打鍵でスペースバーと無変換・変換の両方を押したとき、"
        "押す時刻のずれがこの時間までなら、1 回の打鍵として扱います。US キーボードでは使いません。"),
}

LEARNING_STATES = {"on": "学習中", "off": "使わない設定"}
ENGINE_STATES = {"ready": "動作中", "starting": "起動中", "down": "停止中"}
WARNINGS = {
    "lm": "言語モデルを使えません（辞書だけで変換しています）",
    "keymap": "キー設定を読み込めませんでした（「キー」画面を確認してください）",
}
STOP_REASONS = {
    "exited": "変換エンジンが繰り返し止まった（理由は記録のフォルダの engine.log）",
    "hang": "変換エンジンが反応しなくなった",
}


def import_summary(name: str, source: word_import.WordList, plan: word_import.ImportPlan) -> tuple[str, str]:
    lines = [f"{name}　{source.encoding}", ""]
    for w in plan.words[:5]:
        lines.append(f"{w.reading[:30]} → {w.surface[:40]}（{w.pos}）")
    if plan.words:
        lines.append("")
    lines.append(f"新しく登録できる単語　{len(plan.words):,} 件")
    if plan.registered:
        lines.append(f"登録済みの単語　{plan.registered:,} 件")
    if source.errors:
        lines.append(f"取り込めない行　{len(source.errors):,} 件")
    if plan.optional:
        lines.append("未対応の品詞を名詞にすると、短縮よみなども通常の変換候補になります。")
    lines.append("登録済みの単語と学習履歴はそのまま残ります。")
    if (plan.words or plan.optional) and plan.original:
        lines.append("登録前に個人辞書をバックアップします。")

    details = []
    if source.japanist:
        details.append(f"Japanist 形式　読みを補った行 {source.filled:,} 件")
    if source.duplicates:
        details.append(f"ファイル内の重複 {source.duplicates:,} 件")
    if plan.optional:
        details.append(f"未対応の品詞 {len(plan.optional):,} 件（先頭 100 件まで）")
        for number, label, w in plan.optional[:100]:
            details.append(f"{number} 行目　{w.reading[:30]} → {w.surface[:40]}（{label[:30]}）")
    if source.errors:
        details.append("取り込めない行（先頭 100 件まで）")
        details.extend(f"{n} 行目　{reason}" for n, reason in source.errors[:100])
    return "\n".join(lines), "\n".join(details)


class AdminModel:
    """The window's behaviour, on the engine's files; every change re-reads them."""

    def __init__(self, runtime_dir: Path | None = None):
        self.runtime_dir = runtime_dir or config.DEFAULT_RUNTIME_DIR
        self.config_file = self.runtime_dir / config.CONFIG_NAME
        # The engine's files (yuragi.engine: --data-dir).
        self.personal_file = self.runtime_dir / "personal_lexicon.jsonl"
        self.learning_file = self.runtime_dir / "learning.jsonl"
        self._preview: tuple[str, word_import.ImportPlan] | None = None

    # -- word registration (personal lexicon) --------------------------------

    def words(self) -> list[personal.Word]:
        return personal.scan_words(self.personal_file)[0]

    def preview_import(self, path: Path) -> dict:
        self._preview = None
        source = word_import.read_import(path)
        plan = word_import.plan_import(personal.snapshot(self.personal_file), source)
        summary, details = import_summary(path.name, source, plan)
        token = uuid4().hex
        if plan.words or plan.optional:
            self._preview = token, plan
        return {"count": len(plan.words), "optional": len(plan.optional),
                "summary": summary, "details": details, "token": token}

    def import_words(self, token: str, as_nouns: bool) -> Outcome:
        if not self._preview or token != self._preview[0]:
            return Outcome(False, "もう一度取り込み内容を確認してください。")
        _, plan = self._preview
        self._preview = None
        words = plan.selected(as_nouns)
        if not words:
            return Outcome(False, "登録する単語がありません。")
        backup = personal.append_words(self.personal_file, plan.original, words)
        broker_client.reload_data()
        message = f"{len(words):,} 件を個人辞書に登録しました。"
        if backup:
            message += f" 登録前の辞書の控えは {backup} です。"
        return Outcome(True, message)

    def add_word(self, reading: str, surface: str, pos: str = "名詞",
                 cost: str = "") -> Outcome:
        reading, surface, cost = reading.strip(), surface.strip(), cost.strip()
        try:
            cost_value = int(cost) if cost else personal.DEFAULT_COST
        except ValueError:
            return Outcome(False, f"コストは整数で入力してください（「{cost}」は使えません）")
        if not cost and any(w.reading == reading and w.surface == surface for w in self.words()):
            return Outcome(False, f"登録済みです: {reading} → {surface}")
        try:
            word = personal.add_word(self.personal_file, reading, surface, pos, cost_value)
        except ValueError as exc:
            return Outcome(False, str(exc))
        broker_client.reload_data()
        return Outcome(True, f"登録しました: {word.reading} → {word.surface}"
                             f"（{word.pos}、コスト {word.cost}）")

    def remove_word(self, reading: str, surface: str) -> Outcome:
        if not personal.remove_word(self.personal_file, reading, surface):
            return Outcome(False, f"登録されていません: {reading} → {surface}")
        broker_client.reload_data()
        return Outcome(True, f"削除しました: {reading} → {surface}")

    # -- learning --------------------------------------------------------------

    def values(self) -> dict:
        """The settings the engine would use (a broken file: its note is the engine's)."""
        with contextlib.redirect_stderr(io.StringIO()):
            return config.load(self.config_file)

    def learning_store(self) -> LearningStore | None:
        """The history read once: what one refresh of the window shows comes from it."""
        return LearningStore(self.learning_file) if self.learning_file.exists() else None

    @staticmethod
    def pairs(store: LearningStore) -> list[Confirmation]:
        """The surviving (reading, surface) pairs of a history read once, most recent first."""
        return sorted(store.records(), key=lambda row: -row.timestamp)

    def learned(self) -> list[Confirmation]:
        store = self.learning_store()
        return self.pairs(store) if store is not None else []

    @staticmethod
    def learned_row(pair: Confirmation) -> dict:
        """A learned pane row: last confirmed is empty for a time no date can show (a hand edit)."""
        try:
            when = datetime.fromtimestamp(pair.timestamp).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            when = ""
        return {"reading": pair.reading, "surface": pair.surface, "when": when,
                "word": pair.user_word}

    def learning_counts(self, pairs: list[Confirmation], registered: int, values: dict) -> str:
        words = sum(p.user_word for p in pairs)
        return (f"学習: {LEARNING_STATES[values['learning']]} ・ 学習した変換 {len(pairs)} 件"
                f"（うち未知語の自動学習 {words} 件） ・ 登録した単語 {registered} 件")

    def forget(self, reading: str, surface: str) -> Outcome:
        if not self.learning_file.exists():
            return Outcome(False, "学習履歴がまだありません")
        if not LearningStore(self.learning_file).suppress_pairs([(reading, surface)]):
            return Outcome(False, f"学習していません: {reading} → {surface}")
        broker_client.reload_data()
        return Outcome(True, f"忘れました: {reading} → {surface}")

    def promote(self, reading: str, surface: str, pos: str = "名詞") -> Outcome:
        if not self.learning_file.exists():
            return Outcome(False, "学習履歴がまだありません")
        try:
            if not LearningStore(self.learning_file).has_pair(reading, surface):
                return Outcome(False, f"学習していません: {reading} → {surface}")
            word = personal.add_word(self.personal_file, reading, surface, pos)
        except ValueError as exc:
            return Outcome(False, str(exc))
        broker_client.reload_data()
        return Outcome(True, f"単語登録しました: {word.reading} → {word.surface}（{word.pos}）。"
                             "学習履歴を消しても残ります")

    # -- settings --------------------------------------------------------------

    def setting_rows(self, key_row: dict, values: dict) -> dict:
        """The first pane's rows. key_row: the keys typing uses, listed after the keyboard."""
        settings, timings = [], []
        for name, text in SETTINGS.items():
            row = {"name": name, "label": text.label, "help": text.help}
            if text.values is None:
                _, first, last = config.TIMINGS[name]
                timings.append(dict(row, value=values[name], first=first, last=last))
            else:
                settings.append(dict(row, choices=list(text.values.values()),
                                     index=list(text.values).index(values[name])))
            if name == "keyboard":
                settings.append(key_row)
        return {"settings": settings, "timings": timings}

    def set_setting(self, name: str, value: int) -> Outcome:
        """Write a setting by choice index or timing in ms. Timings apply at once, others on restart."""
        if name not in SETTINGS:
            return Outcome(False, f"知らない設定です: {name}")
        text = SETTINGS[name]
        timing = text.values is None
        if timing:
            _, first, last = config.TIMINGS[name]
        else:
            keys = list(text.values)
            first, last = 0, len(keys) - 1
        if type(value) is not int or not first <= value <= last:
            return Outcome(False, f"「{text.label}」は {first}〜{last} の値にしてください")
        value, shown = (value, f"{value} ミリ秒") if timing else (keys[value], text.values[keys[value]])
        try:
            if not config.set_setting(self.config_file, name, value):
                return Outcome(True, f"「{text.label}」は変更ありません。")
        except ValueError as exc:
            return Outcome(False, f"設定ファイル {self.config_file} を保存できません（{exc}）")
        message = f"「{text.label}」を「{shown}」にしました。"
        if timing:
            broker_client.reload_data()
        elif not self.restart_engine().ok:
            message += "変換エンジンが次に起動したときに反映されます。"
        return Outcome(True, message)

    def key_settings(self) -> keymap.KeymapSettings:
        return keymap.load_keymap(self.runtime_dir, list_presets=True)

    def save_keys(self, settings: keymap.KeymapSettings) -> Outcome:
        try:
            settings.save(self.runtime_dir)
        except (OSError, ValueError) as exc:
            return Outcome(False, f"キー設定を保存できませんでした（{exc}）")
        reply = broker_client.reload_keymap() or {}
        result = reply.get("keymap_reload")
        if result == "applied":
            return Outcome(True, "キー設定を保存して反映しました")
        if result == "failed":
            return Outcome(False, f"保存しましたが、反映できませんでした（{reply.get('reason', '理由不明')}）")
        if result == "deferred":
            return Outcome(True, "キー設定を保存しました。エンジンの次の起動時に反映します")
        return Outcome(True, "キー設定を保存しました。すぐに効かない場合は、エンジンを起動し直してください")

    # -- status ----------------------------------------------------------------

    def status_rows(self, broker: dict | None) -> list[tuple[str, str]]:
        """What the status pane shows (DESIGN「メニュー」), in Japanese.
        broker: the broker's status read once for the whole pane."""
        rows = []
        if broker is None:
            rows.append(("変換エンジン", "ゆらぎの常駐プログラムが動いていません"))
        else:
            rows.append(("変換エンジン", ENGINE_STATES.get(broker["state"], broker["state"])))
        warnings = [WARNINGS.get(w, w) for w in (broker or {}).get("warnings", [])]
        rows.append(("注意", "、".join(warnings) if warnings else "なし"))
        stop = broker_client.last_stop(self.runtime_dir / "logs")
        rows.append(("最後に止まった理由",
                     f"{STOP_REASONS.get(stop['stopped'], stop['stopped'])}"
                     f"（{stop['time'].replace('T', ' ')}）"
                     if stop else "なし"))

        rows.append(("学習", LEARNING_STATES[self.values()["learning"]]))
        store = self.learning_store()
        if store is not None:
            pairs = self.pairs(store)
            rows += [("学習した変換", f"{len(pairs)} 件"),
                     ("　うち未知語の自動学習", f"{sum(p.user_word for p in pairs)} 件"),
                     ("学習履歴の行数", f"{store.lines} 行"),
                     ("学習履歴の読めなかった行", f"{store.skipped} 行")]
        else:
            rows.append(("学習した変換", "0 件（学習履歴はまだありません）"))
        words, skipped = personal.scan_words(self.personal_file)
        rows += [("登録した単語", f"{len(words)} 件"),
                 ("個人辞書の読めなかった行", f"{skipped} 行"),
                 ("設定ファイル", str(self.config_file)
                  + ("" if self.config_file.exists()
                     else "（まだありません。すべて既定値で動いています）")),
                 ("学習履歴のファイル", str(self.learning_file)),
                 ("個人辞書のファイル", str(self.personal_file))]
        return rows

    def restart_engine(self) -> Outcome:
        """DESIGN「メニュー」: the broker's "retry" starts the engine again (new settings)."""
        if broker_client.retry():
            return Outcome(True, "変換エンジンを新しい設定で起動し直します")
        return Outcome(False, "ゆらぎの常駐プログラムが動いていません")

