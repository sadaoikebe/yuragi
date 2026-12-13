"""The settings window (docs/UBUNTU.md §5), in GTK on the system's Python.

  python3 settings.py <engine.json> [--pane words]

The work is done by yuragi.ime.admin_service on the bundled runtime (engine.json's
admin_args): one request line, one reply line. Everything shown comes from there in
Japanese: this lays it out, as the Windows and macOS windows do. One window: started
again while it is open, the open one comes to the front.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

UNREACHABLE = "ゆらぎの設定を読み書きできません"
PANES = [("general", "一般"), ("words", "単語登録"), ("learning", "学習"), ("keys", "キー"), ("status", "状態")]
KEYS_JSON = Path(__file__).resolve().parent.parent / "keys.json"
MODIFIERS = {Gdk.keyval_from_name(name) for name in (
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Super_L", "Super_R",
    "Meta_L", "Meta_R", "ISO_Level3_Shift")}


class Service:
    """admin_service as a child process. A call returns None when it cannot be started or went
    away; the next call starts it again."""

    def __init__(self, config: Path):
        self.config = config
        self.child: subprocess.Popen | None = None

    def call(self, op: str, **args) -> dict | None:
        if not self._start():
            return None
        try:
            self.child.stdin.write((json.dumps({"op": op, **args}) + "\n").encode("utf-8"))
            self.child.stdin.flush()
            line = self.child.stdout.readline()
        except OSError:
            line = b""
        if not line:
            self._stop()
            return None
        return json.loads(line)

    def _start(self) -> bool:
        if self.child and self.child.poll() is None:
            return True
        try:
            config = json.loads(self.config.read_text(encoding="utf-8"))
            python, app, args = config["python"], config["app"], config["admin_args"]
        except (OSError, ValueError, KeyError):
            return False
        # As the engine is started (DESIGN「エンジンの起動のしかた」).
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
        env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1", HF_HUB_OFFLINE="1")
        try:
            self.child = subprocess.Popen([python, *args], cwd=app, env=env, stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return True

    def _stop(self) -> None:
        if self.child:
            self.child.kill()
        self.child = None


class Keys:
    """A key pressed in the window, as the engine's key code: keys.json read as the input
    program reads it (docs/UBUNTU.md §4.2)."""

    def __init__(self):
        table = json.loads(KEYS_JSON.read_text(encoding="utf-8"))
        self.characters = {name: {int(position): int(vk, 16) for position, vk in keys.items()}
                           for name, keys in table["characters"].items()}
        self.names = {}
        for row in table["names"]:
            keyval = Gdk.keyval_from_name(row[0])
            self.names.setdefault(keyval, (int(row[1], 16), int(row[3] if len(row) > 3 else row[1], 16)))

    @staticmethod
    def keyboard() -> str:
        """The keyboard of the input source that is selected: the window's key events carry none."""
        try:
            gi.require_version("IBus", "1.0")
            from gi.repository import IBus
            engine = IBus.Bus().get_global_engine()
            name = engine.get_name() if engine else ""
        except (ImportError, ValueError, GLib.Error):
            name = ""
        return "ansi101" if name == "yuragi-us" else "jis106"

    def vk(self, event: Gdk.EventKey, keyboard: str) -> int:
        """0: a key the engine has no name for."""
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        # GTK's key codes are IBus's plus 8.
        found = self.characters.get(keyboard, {}).get(event.hardware_keycode - 8)
        if found:
            return found
        named = self.names.get(event.keyval)
        return (named[1] if shift else named[0]) if named else 0

    @staticmethod
    def mods(event: Gdk.EventKey) -> list[str]:
        state = event.state
        return [name for name, mask in (("shift", Gdk.ModifierType.SHIFT_MASK),
                                        ("ctrl", Gdk.ModifierType.CONTROL_MASK),
                                        ("alt", Gdk.ModifierType.MOD1_MASK),
                                        ("win", Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.MOD4_MASK))
                if state & mask]


def label(text: str, *classes: str, xalign: float = 0, wrap: bool = False, selectable: bool = False) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=xalign, wrap=wrap, selectable=selectable)
    for name in classes:
        widget.get_style_context().add_class(name)
    return widget


def clear(box: Gtk.Container) -> None:
    for child in box.get_children():
        box.remove(child)


def confirm(parent: Gtk.Window, text: str, button: str, detail: str = "") -> bool:
    dialog = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.QUESTION,
                               buttons=Gtk.ButtonsType.NONE, text=text, secondary_text=detail or None)
    dialog.add_buttons("キャンセル", Gtk.ResponseType.CANCEL, button, Gtk.ResponseType.OK)
    answer = dialog.run()
    dialog.destroy()
    return answer == Gtk.ResponseType.OK


def table_view(columns: list[str], types: list) -> tuple[Gtk.TreeView, Gtk.ListStore, Gtk.ScrolledWindow]:
    store = Gtk.ListStore(*types)
    view = Gtk.TreeView(model=store)
    for index, title in enumerate(columns):
        view.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=index))
        view.get_column(index).set_resizable(True)
    scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scroll.add(view)
    return view, store, scroll


def bar(*widgets: Gtk.Widget, end: Gtk.Widget | None = None) -> Gtk.Box:
    box = Gtk.Box(spacing=12, margin=8)
    for widget in widgets:
        box.pack_start(widget, False, False, 0)
    if end:
        box.pack_end(end, False, False, 0)
    return box


class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, config: Path, pane: str):
        super().__init__(application=app, title="ゆらぎ 設定", default_width=940, default_height=620)
        self.config = config
        self.service = Service(config)
        self.keys = Keys()
        self.state: dict = {}
        self.key_selected: str | None = None

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE)
        builders = {"general": self.general, "words": self.words, "learning": self.learning,
                    "keys": self.key_pane, "status": self.status}
        self.boxes: dict[str, Gtk.Box] = {}
        for name, title in PANES:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.boxes[name] = box
            self.stack.add_titled(box, name, title)
        self.builders = builders
        self.unavailable = self.unavailable_view()
        self.stack.add_named(self.unavailable, "unavailable")
        sidebar = Gtk.StackSidebar(stack=self.stack)
        sidebar.set_size_request(170, -1)
        self.notice = label("", wrap=True, selectable=True)
        self.notice_bar = Gtk.Box(spacing=6, margin=8)
        self.notice_icon = Gtk.Image()
        self.notice_bar.pack_start(self.notice_icon, False, False, 0)
        self.notice_bar.pack_start(self.notice, True, True, 0)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.pack_start(self.stack, True, True, 0)
        right.pack_start(Gtk.Separator(), False, False, 0)
        right.pack_start(self.notice_bar, False, False, 0)
        body = Gtk.Box()
        body.pack_start(sidebar, False, False, 0)
        body.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)
        body.pack_start(right, True, True, 0)
        self.add(body)
        self.set_size_request(760, 460)
        self.stack.connect("notify::visible-child-name", lambda *_: self.show_pane())
        # The engine writes these files too (learning): shown as they are when the window comes back.
        self.connect("notify::is-active", lambda *_: self.is_active() and self.reload())
        self.show_all()
        self.notice_bar.hide()
        self.open(pane)

    # -- calls -------------------------------------------------------------------------------

    def get(self, op: str, **args) -> dict | None:
        reply = self.service.call(op, **args)
        if reply is None:
            self.stack.set_visible_child_name("unavailable")
            return None
        if set(reply) == {"ok", "message"} and op in ("state", "status", "keys", "key_detail", "preview_import"):
            self.tell(reply)  # a request that failed answers with why
            return None
        return reply

    def act(self, op: str, quiet: bool = False, **args) -> dict:
        outcome = self.service.call(op, **args) or {"ok": False, "message": UNREACHABLE}
        if not quiet or not outcome["ok"]:
            self.tell(outcome)
        self.reload()
        return outcome

    def tell(self, outcome: dict | None) -> None:
        if not outcome or not outcome.get("message"):
            self.notice_bar.hide()
            return
        self.notice.set_text(outcome["message"])
        self.notice_icon.set_from_icon_name("emblem-ok-symbolic" if outcome["ok"] else "dialog-warning-symbolic",
                                            Gtk.IconSize.MENU)
        self.notice_bar.show()

    def open(self, pane: str) -> None:
        names = [name for name, _ in PANES]
        self.stack.set_visible_child_name(pane if pane in names else "general")
        self.reload()

    def reload(self) -> None:
        state = self.get("state")
        if state is None:
            return
        self.state = state
        if self.stack.get_visible_child_name() == "unavailable":
            self.stack.set_visible_child_name("general")
        self.show_pane(keep_notice=True)

    def show_pane(self, keep_notice: bool = False) -> None:
        name = self.stack.get_visible_child_name()
        if name not in self.builders:
            return
        if not keep_notice:
            self.tell(None)  # a message belongs to the pane it came from
        box = self.boxes[name]
        clear(box)
        self.builders[name](box)
        box.show_all()

    def unavailable_view(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.CENTER, margin=30)
        box.pack_start(Gtk.Image.new_from_icon_name("dialog-warning-symbolic", Gtk.IconSize.DIALOG), False, False, 0)
        box.pack_start(label(UNREACHABLE, xalign=0.5), False, False, 0)
        box.pack_start(label(f"起動のしかたを書いたファイルを使えません。入れ直してください。\n{self.config}",
                             "dim-label", xalign=0.5, selectable=True), False, False, 0)
        again = Gtk.Button(label="もう一度試す", halign=Gtk.Align.CENTER)
        again.connect("clicked", lambda *_: self.reload())
        box.pack_start(again, False, False, 0)
        return box

    # -- 一般 -----------------------------------------------------------------------------------

    def general(self, box: Gtk.Box) -> None:
        grid = Gtk.Grid(column_spacing=24, row_spacing=14, margin=20)
        for row, setting in enumerate(self.state.get("settings", [])):
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            texts.pack_start(label(setting["label"]), False, False, 0)
            texts.pack_start(label(setting["help"], "dim-label", wrap=True), False, False, 0)
            grid.attach(texts, 0, row, 1, 1)
            grid.attach(self.slider(setting) if setting["slider"] else self.choice(setting), 1, row, 1, 1)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.add(grid)
        box.pack_start(scroll, True, True, 0)

    def choice(self, setting: dict) -> Gtk.Widget:
        combo = Gtk.ComboBoxText(valign=Gtk.Align.CENTER)
        for text in setting["choices"]:
            combo.append_text(text)
        if setting["value"] in setting["choices"]:
            combo.set_active(setting["choices"].index(setting["value"]))
        combo.connect("changed", lambda c: GLib.idle_add(
            lambda: self.act("set_setting", name=setting["name"], value=c.get_active_text()) and False))
        return combo

    def slider(self, setting: dict) -> Gtk.Widget:
        """The choices are the milliseconds of a range, one each. The knob stops every 5; it is
        saved once it has stayed still for 0.4 seconds, and goes back when saving fails."""
        choices, saved = setting["choices"], setting["value"]
        box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, len(choices) - 1, 5)
        scale.set_draw_value(False)
        scale.set_size_request(200, -1)
        scale.set_value(choices.index(saved))
        shown = label(saved, xalign=1)
        shown.set_width_chars(8)
        pending = {"source": 0}

        def moved(_):
            index = int(round(scale.get_value() / 5) * 5)
            index = min(max(index, 0), len(choices) - 1)
            shown.set_text(choices[index])
            if pending["source"]:
                GLib.source_remove(pending["source"])
                pending["source"] = 0
            if choices[index] != saved:
                pending["source"] = GLib.timeout_add(400, save, index)

        def save(index):
            pending["source"] = 0
            if not self.act("set_setting", name=setting["name"], value=choices[index])["ok"]:
                scale.set_value(choices.index(saved))
            return False

        scale.connect("value-changed", moved)
        box.pack_start(scale, False, False, 0)
        box.pack_start(shown, False, False, 0)
        return box

    # -- 単語登録 -------------------------------------------------------------------------------

    def words(self, box: Gtk.Box) -> None:
        box.pack_start(label("個人辞書に登録した単語は、学習履歴を消しても残ります。", "dim-label"), False, False, 8)
        words = self.state.get("words", [])
        view, store, scroll = table_view(["読み", "単語", "品詞", "コスト"], [str, str, str, str])
        for word in words:
            store.append([word["reading"], word["surface"], word["pos"], str(word["cost"])])
        box.pack_start(scroll if words else label("登録した単語はありません。＋ で登録します。", "dim-label",
                                                   xalign=0.5), True, True, 0)
        add = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
        add.set_tooltip_text("単語を登録")
        add.connect("clicked", lambda *_: self.add_word())
        remove = Gtk.Button.new_from_icon_name("list-remove-symbolic", Gtk.IconSize.BUTTON)
        remove.set_tooltip_text("選んだ単語を削除")
        remove.set_sensitive(False)
        view.get_selection().connect("changed", lambda s: remove.set_sensitive(s.get_selected()[1] is not None))

        def removed(*_):
            model, row = view.get_selection().get_selected()
            if row is None:
                return
            reading, surface = model[row][0], model[row][1]
            if confirm(self, f"{reading} → {surface} を削除しますか？", "削除"):
                self.act("remove_word", reading=reading, surface=surface)

        remove.connect("clicked", removed)
        box.pack_start(Gtk.Separator(), False, False, 0)
        load = Gtk.Button(label="ファイルから取り込む…")
        load.connect("clicked", lambda *_: self.import_words())
        box.pack_start(bar(add, remove, load, end=label(f"{len(words)} 件", "dim-label")), False, False, 0)

    def import_words(self) -> None:
        picker = Gtk.FileChooserDialog(title="タブ区切りファイルを選択（文字コードは自動判別）", transient_for=self,
                                       action=Gtk.FileChooserAction.OPEN, modal=True)
        picker.add_buttons("キャンセル", Gtk.ResponseType.CANCEL, "開く", Gtk.ResponseType.OK)
        path = picker.get_filename() if picker.run() == Gtk.ResponseType.OK else None
        picker.destroy()
        if not path:
            return
        plan = self.get("preview_import", path=path)
        if not plan:
            return
        dialog = Gtk.Dialog(title="単語の取り込み", transient_for=self, modal=True)
        available = plan["count"] + plan["optional"]
        dialog.add_button("キャンセル" if available else "閉じる", Gtk.ResponseType.CANCEL)
        scroll = Gtk.ScrolledWindow(min_content_width=510, min_content_height=340, margin=12)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.add(label(plan["summary"], wrap=True, selectable=True))
        if plan["details"]:
            details = Gtk.Expander(label="詳細")
            details.add(label(plan["details"], wrap=True, selectable=True))
            content.add(details)
        scroll.add(content)
        dialog.get_content_area().add(scroll)
        as_nouns = Gtk.CheckButton(label=f'未対応の品詞 {plan["optional"]} 件も名詞として登録する')
        if available:
            register = dialog.add_button("登録", Gtk.ResponseType.OK)

            def update_count(*_):
                count = plan["count"] + (plan["optional"] if as_nouns.get_active() else 0)
                register.set_label(f"{count} 件を登録")
                register.set_sensitive(count > 0)

            update_count()
            if plan["optional"]:
                dialog.get_content_area().add(as_nouns)
                as_nouns.connect("toggled", update_count)
        dialog.show_all()
        accepted = dialog.run() == Gtk.ResponseType.OK
        include = as_nouns.get_active()
        dialog.destroy()
        if accepted:
            self.act("import_words", token=plan["token"], as_nouns=include)

    def add_word(self) -> None:
        dialog = Gtk.Dialog(title="単語を登録", transient_for=self, modal=True)
        dialog.add_buttons("キャンセル", Gtk.ResponseType.CANCEL, "登録", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=16)
        reading, surface, cost = Gtk.Entry(activates_default=True), Gtk.Entry(activates_default=True), Gtk.Entry(
            activates_default=True, placeholder_text=str(self.state.get("default_cost", "")))
        pos = Gtk.ComboBoxText()
        for name in self.state.get("pos", []):
            pos.append_text(name)
        names = self.state.get("pos", [])
        pos.set_active(names.index("名詞") if "名詞" in names else 0)
        for row, (text, widget) in enumerate([("読み", reading), ("単語", surface), ("品詞", pos), ("コスト", cost)]):
            grid.attach(label(text), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
        grid.attach(label("コストは小さいほど上位に出ます。", "dim-label"), 0, 4, 2, 1)
        error = label("", "error", wrap=True)
        grid.attach(error, 0, 5, 2, 1)
        dialog.get_content_area().add(grid)
        ok = dialog.get_widget_for_response(Gtk.ResponseType.OK)
        filled = lambda *_: ok.set_sensitive(bool(reading.get_text() and surface.get_text()))  # noqa: E731
        reading.connect("changed", filled)
        surface.connect("changed", filled)
        filled()
        dialog.show_all()
        while dialog.run() == Gtk.ResponseType.OK:
            outcome = self.service.call("add_word", reading=reading.get_text(), surface=surface.get_text(),
                                        pos=pos.get_active_text(), cost=cost.get_text()) \
                or {"ok": False, "message": UNREACHABLE}
            if outcome["ok"]:
                self.tell(outcome)
                break
            error.set_text(outcome["message"])
        dialog.destroy()
        self.reload()

    # -- 学習 -----------------------------------------------------------------------------------

    def learning(self, box: Gtk.Box) -> None:
        learned = self.state.get("learned", [])
        search = Gtk.SearchEntry(placeholder_text="読みか変換で検索", margin=8)
        box.pack_start(label("変換の選び直しは自動で学習します。学習履歴を消しても残したい言葉は、個人辞書に登録できます。",
                             "dim-label", wrap=True), False, False, 8)
        view, store, scroll = table_view(["読み", "変換", "最後の確定", "未知語の自動学習"], [str, str, str, str])
        empty = label("学習した変換はまだありません。" if not learned else "見つかりません。", "dim-label", xalign=0.5)
        stack = Gtk.Stack()
        stack.add_named(scroll, "table")
        stack.add_named(empty, "empty")

        def fill(*_):
            text = search.get_text().strip()
            store.clear()
            for pair in learned:
                if not text or text in pair["reading"] or text in pair["surface"]:
                    store.append([pair["reading"], pair["surface"], pair["when"], "✓" if pair["word"] else ""])
            stack.show_all()
            stack.set_visible_child_name("table" if len(store) else "empty")

        search.connect("search-changed", fill)
        box.pack_start(search, False, False, 0)
        box.pack_start(stack, True, True, 0)
        fill()

        def selected():
            model, row = view.get_selection().get_selected()
            return (model[row][0], model[row][1]) if row is not None else None

        forget = Gtk.Button(label="忘れる", sensitive=False)

        def forgot(*_):
            pair = selected()
            if pair and confirm(self, f"{pair[0]} → {pair[1]} の学習を忘れますか？", "忘れる"):
                self.act("forget", reading=pair[0], surface=pair[1])

        forget.connect("clicked", forgot)
        menu = Gtk.Menu()
        for pos in self.state.get("pos", []):
            item = Gtk.MenuItem(label=pos)
            item.connect("activate", lambda _, p=pos: (pair := selected()) and self.act(
                "promote", reading=pair[0], surface=pair[1], pos=p))
            menu.append(item)
        menu.show_all()
        promote = Gtk.MenuButton(label="個人辞書に登録", popup=menu, sensitive=False)
        promote.set_tooltip_text("選んだ変換を、品詞を選んで単語登録します。学習履歴を消しても残ります。")

        def changed(selection):
            on = selection.get_selected()[1] is not None
            forget.set_sensitive(on)
            promote.set_sensitive(on)

        view.get_selection().connect("changed", changed)
        box.pack_start(Gtk.Separator(), False, False, 0)
        box.pack_start(bar(forget, promote, end=label(self.state.get("counts", ""), "dim-label")), False, False, 0)

    # -- キー -----------------------------------------------------------------------------------

    def key_pane(self, box: Gtk.Box) -> None:
        keys = self.get("keys", keyboard=Keys.keyboard())
        if keys is None:
            return
        presets = Gtk.ComboBoxText()
        for text in keys["presets"]:
            presets.append_text(text)
        presets.set_active(keys["selected"])
        presets.connect("changed", lambda c: GLib.idle_add(lambda: self.key_act("key_preset", index=c.get_active())
                                                           and False))
        header = [label("キー設定"), presets]
        if keys["custom"]:
            rename = Gtk.Button(label="名前を変更…")
            rename.connect("clicked", lambda *_: self.rename_keys(keys["name"]))
            delete = Gtk.Button(label="削除…")
            delete.connect("clicked", lambda *_: confirm(
                self, f"「{keys['presets'][keys['selected']]}」を削除しますか？", "削除",
                "このキー設定で変えた割り当ては消えます。もとにしたプリセットに戻ります。") and self.key_act("key_delete"))
            header += [rename, delete]
        if keys["notes"]:
            notes = Gtk.Button(label=f"読み込みの記録（{len(keys['notes'])}）")
            notes.connect("clicked", lambda *_: self.key_notes(keys["notes"]))
            header.append(notes)
        box.pack_start(bar(*header, end=label(keys["keyboard"], "dim-label")), False, False, 0)
        box.pack_start(Gtk.Separator(), False, False, 0)

        # Keep the keymap name in a hidden last column. Labels depend on the keyboard.
        key_column = 1 + len(keys["phases"])
        view, store, scroll = table_view(["キー", *keys["phases"]], [str] * (key_column + 1))
        for row in keys["rows"]:
            store.append([row["label"], *row["cells"], row["key"]])
        box.pack_start(scroll, True, True, 0)
        for row in store:
            if row[key_column] == self.key_selected:
                view.get_selection().select_iter(row.iter)
                GLib.idle_add(lambda path=row.path: view.scroll_to_cell(path, None, False, 0, 0) and False)
                break
        else:
            self.key_selected = None
        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.pack_start(detail, False, False, 0)
        self.key_detail(detail)

        def changed(selection):
            model, row = selection.get_selected()
            key = model[row][key_column] if row is not None else None
            if key != self.key_selected:
                self.key_selected = key
                clear(detail)
                self.key_detail(detail)
                detail.show_all()

        view.get_selection().connect("changed", changed)
        press = Gtk.Button(label="キーを押して選ぶ…")
        press.set_tooltip_text("押したキーの行を選びます。表に無いキーは行を足します。")
        press.connect("clicked", lambda *_: self.press_key())
        box.pack_start(Gtk.Separator(), False, False, 0)
        box.pack_start(bar(press), False, False, 0)

    def key_detail(self, box: Gtk.Box) -> None:
        """What the selected key does in each phase."""
        if not self.key_selected:
            return
        detail = self.get("key_detail", key=self.key_selected)
        if detail is None:
            return
        box.pack_start(Gtk.Separator(), False, False, 0)
        box.pack_start(label(detail["label"]), False, False, 6)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=12, column_homogeneous=True)
        for index, phase in enumerate(detail["phases"]):
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            cell.pack_start(label(phase["label"], "dim-label"), False, False, 0)
            if phase["allowed"]:
                combo = Gtk.ComboBoxText()
                for number, choice in enumerate(phase["choices"]):
                    # "As the preset", when picked, says what that is here.
                    shown = choice
                    if number == 0 and phase["picked"] == choice and phase["now"] != "–":
                        shown = f"{choice}（{phase['now']}）"
                    combo.append(choice, shown)
                combo.set_active_id(phase["picked"])
                combo.connect("changed", lambda c, p=phase["id"]: GLib.idle_add(
                    lambda: self.key_act("key_assign", key=detail["key"], phase=p, choice=c.get_active_id()) and False))
                cell.pack_start(combo, False, False, 0)
            else:
                cell.pack_start(label("割り当てられません", "dim-label"), False, False, 0)
            grid.attach(cell, index % 4, index // 4, 1, 1)
        box.pack_start(grid, False, False, 0)

    def key_act(self, op: str, **args) -> None:
        self.tell(self.service.call(op, **args) or {"ok": False, "message": UNREACHABLE})
        self.reload()  # the first pane lists the user's own keys by name

    def press_key(self) -> None:
        """Waits for a key: its row is selected, or added when the table has none."""
        dialog = Gtk.Dialog(title="キーを押して選ぶ", transient_for=self, modal=True)
        dialog.add_buttons("キャンセル", Gtk.ResponseType.CANCEL)
        area = dialog.get_content_area()
        area.set_spacing(10)
        area.set_margin_top(20)
        area.set_margin_bottom(10)
        area.set_margin_start(24)
        area.set_margin_end(24)
        area.add(Gtk.Image.new_from_icon_name("input-keyboard-symbolic", Gtk.IconSize.DIALOG))
        area.add(label("キーを押してください", xalign=0.5))
        area.add(label("Shift・Ctrl・Alt と組み合わせられます。", "dim-label", xalign=0.5))
        message = label("", "error", xalign=0.5)
        area.add(message)
        keyboard = Keys.keyboard()

        def pressed(_, event):
            if event.keyval in MODIFIERS:  # Shift and the like are waited past
                return True
            vk = self.keys.vk(event, keyboard)
            if not vk:
                message.set_text("このキーは割り当てに使えません")
                return True
            reply = self.service.call("key_press", vk=vk, mods=Keys.mods(event), keyboard=keyboard) \
                or {"ok": False, "message": UNREACHABLE}
            if reply["ok"] and reply.get("key"):
                self.key_selected = reply["key"]
                dialog.response(Gtk.ResponseType.OK)
            else:
                message.set_text(reply["message"])
            return True

        dialog.connect("key-press-event", pressed)
        dialog.show_all()
        dialog.run()
        dialog.destroy()
        self.show_pane(keep_notice=True)

    def rename_keys(self, current: str) -> None:
        dialog = Gtk.Dialog(title="キー設定の名前を変更", transient_for=self, modal=True)
        dialog.add_buttons("キャンセル", Gtk.ResponseType.CANCEL, "変更", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        name = Gtk.Entry(text=current, placeholder_text="ユーザー定義",
                         activates_default=True, margin=16)
        dialog.get_content_area().add(name)
        dialog.show_all()
        if dialog.run() == Gtk.ResponseType.OK:
            text = name.get_text()
            dialog.destroy()
            self.key_act("key_rename", name=text)
        else:
            dialog.destroy()

    def key_notes(self, notes: list[str]) -> None:
        dialog = Gtk.Dialog(title="キー設定の読み込みの記録", transient_for=self, modal=True, default_width=480)
        dialog.add_buttons("閉じる", Gtk.ResponseType.CLOSE)
        scroll = Gtk.ScrolledWindow(min_content_height=180, margin=12)
        scroll.add(label("\n".join(notes), wrap=True, selectable=True))
        dialog.get_content_area().add(scroll)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    # -- 状態 -----------------------------------------------------------------------------------

    def status(self, box: Gtk.Box) -> None:
        grid = Gtk.Grid(column_spacing=24, row_spacing=10, margin=20)
        # Shown even when the Python side cannot answer: a bug report wants it most then.
        rows = [["バージョン", self.config.parent.name]]
        status = self.get("status")
        rows += (status or {}).get("rows", [])
        colors = {"ready": "#2ec27e", "starting": "#f6a00c", "down": "#e01b24"}
        for index, row in enumerate(rows):
            grid.attach(label(row[0] if row else ""), 0, index, 1, 1)
            value = Gtk.Box(spacing=6)
            if index == 1 and status is not None:
                dot = label("●")
                color = colors.get(status.get("engine"), "#9a9996")
                dot.set_markup(f'<span foreground="{color}">●</span>')
                value.pack_start(dot, False, False, 0)
            value.pack_start(label(row[-1] if row else "", selectable=True, wrap=True), False, False, 0)
            grid.attach(value, 1, index, 1, 1)
        box.pack_start(grid, False, False, 0)
        restart = Gtk.Button(label="変換エンジンを再起動")
        restart.connect("clicked", lambda *_: self.act("restart"))
        logs = Gtk.Button(label="記録のフォルダを開く")
        logs.connect("clicked", lambda *_: Gio.AppInfo.launch_default_for_uri(
            (Path.home() / ".yuragi-ime" / "logs").as_uri(), None))
        box.pack_start(bar(restart, logs), False, False, 0)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.github.yuragi.Settings",
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window: Window | None = None

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()[1:]
        pane = ""
        if "--pane" in args:
            at = args.index("--pane")
            pane = args[at + 1] if at + 1 < len(args) else ""
            del args[at:at + 2]
        if self.window is None:
            if not args:
                command_line.printerr("usage: settings.py <engine.json> [--pane words]\n")
                return 2
            self.window = Window(self, Path(args[0]), pane)
        self.window.present()
        return 0


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
