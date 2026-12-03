#!/bin/sh
# ゆらぎ (Ubuntu) のインストールと更新。手順は docs/UBUNTU.md §7、DESIGN「インストール・更新・アンインストール」
#
#   sh setup-ubuntu.sh [--yes] [--asset-dir <フォルダ>]
#
# --asset-dir: リリースのアセット (Yuragi-ubuntu-<CPU>.deb・yuragi-source.zip) を GitHub からではなく
#   このフォルダから取る (公開前の版を実機で試すため)。
#
# インストールも更新も同じ手順。利用者のデータ (~/.yuragi-ime) は消さない。
# 管理者権限は、入力プログラムのパッケージを入れるときだけ使う。
set -eu

YES=""
ASSET_DIR=""
while [ $# -gt 0 ]; do
    case "$1" in
        --yes) YES=1 ;;
        --asset-dir) ASSET_DIR=$(cd "$2" && pwd); shift ;;
        *) echo "usage: sh setup-ubuntu.sh [--yes] [--asset-dir <folder>]"; exit 2 ;;
    esac
    shift
done

REPO="sadaoikebe/yuragi"
TAG="__TAG__"                            # リリース時に workflow が刻む
# 同梱の Python: 移動できる形の CPython (astral-sh/python-build-standalone)。pip はこの中のものを使う。
PYTHON_VERSION="3.13.18"
PYTHON_BUILD="20261124"
LOCAL="$HOME/.local/share/yuragi-ime"
SHARED="$LOCAL/shared"
VERSIONS="$LOCAL/versions"
STAGING="$LOCAL/staging"
USER_DATA="$HOME/.yuragi-ime"
# この中で動かす Python は、利用者の環境の影響を受けない (src/ubuntu/engine.cpp と同じ)。
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1 PYTHONUTF8=1

say() { echo "$1"; }
fail() { echo "エラー: $1" >&2; exit 1; }
SWITCHED=""
# 途中で止まったとき (fail も、失敗したコマンドも) は、切り替えが済んだかどうかを伝える。
trap 'if [ $? -ne 0 ]; then
    if [ -n "$SWITCHED" ]; then echo "新しい版への切り替えは済んでいます。その後の処理でエラーが発生しました。"
    else echo "新しい版への切り替えを完了できませんでした。"; fi
    echo "セットアップを再実行してください。"
fi' EXIT

case "$TAG" in __*) fail "この setup-ubuntu.sh はリリース版ではありません。リリースページの setup-ubuntu.sh を使ってください。" ;; esac
case "$(uname -m)" in
    x86_64) CPU=x86_64; TRIPLE=x86_64-unknown-linux-gnu ;;
    aarch64) CPU=arm64; TRIPLE=aarch64-unknown-linux-gnu ;;
    *) fail "この CPU ($(uname -m)) には対応していません。" ;;
esac
say "ゆらぎ $TAG セットアップ"
say ""
say "次のものをダウンロードします (取得済みのものは省略):"
say "  ゆらぎ本体・入力プログラム (GitHub Releases、約 5MB)"
say "  Python $PYTHON_VERSION (github.com/astral-sh/python-build-standalone、約 30MB)"
say "  PyTorch (CPU 用)・transformers ほか (download.pytorch.org・PyPI、約 200MB)"
say "  Mozc 辞書 (github.com/google/mozc、約 93MB)"
say "  言語モデル zenz-v2.5-small (huggingface.co、約 180MB)"
say "ライセンス一覧: https://github.com/$REPO/blob/$TAG/NOTICE.md"
if [ -n "$YES" ]; then
    say "ライセンスに同意して続行しますか? [Y/n] Y (--yes)"
else
    printf "ライセンスに同意して続行しますか? [Y/n] "
    read -r answer
    case "$answer" in ""|[Yy]*) ;; *) fail "キャンセルしました。" ;; esac
fi

# 取得と展開は Ubuntu の Python で行う (IBus が必要とするので、入っている)。
download() {  # <URL> <置き場所>
    /usr/bin/python3 -c 'import shutil, sys, urllib.request
with urllib.request.urlopen(sys.argv[1]) as r, open(sys.argv[2], "wb") as f: shutil.copyfileobj(r, f)' "$1" "$2"
}
BASE_URL="https://github.com/$REPO/releases/download/$TAG"
get_asset() {  # <名前> <置き場所>
    if [ -n "$ASSET_DIR" ]; then cp "$ASSET_DIR/$1" "$2"; else download "$BASE_URL/$1" "$2"; fi
}
# 共有物は無ければ作る。作りかけの名前で作って、できたら改名する (途中で止まったものは次に作り直す)。
new_shared() {  # <できあがりの場所> <作る関数 (作りかけのフォルダを受け取る)>
    if [ -e "$1" ]; then return; fi
    rm -rf "$1.partial"
    mkdir -p "$1.partial"
    "$2" "$1.partial"
    mv "$1.partial" "$1"
}

# 段 1: staging/<tag> に、ソースと、この CPU 用の入力プログラムのパッケージを取得する。
say ""
say "== ゆらぎ本体のダウンロード"
STAGE="$STAGING/$TAG"
# staging は自分の作業場: 前回の途中のものがあれば消して作り直す。
rm -rf "$STAGE"
DOWNLOAD="$STAGE/download"
mkdir -p "$DOWNLOAD"
PACKAGE="Yuragi-ubuntu-$CPU.deb"
get_asset yuragi-source.zip "$DOWNLOAD/yuragi-source.zip"
get_asset "$PACKAGE" "$STAGE/$PACKAGE"
STAGE_APP="$STAGE/app"
/usr/bin/python3 -m zipfile -e "$DOWNLOAD/yuragi-source.zip" "$STAGE_APP"

# 同梱ランタイム: Python の版と、この CPU のロックファイル (torch と依存の版とハッシュ) で名前が決まる。
REQUIREMENTS="$STAGE_APP/packaging/ubuntu/requirements-$CPU.txt"
RUNTIME="$SHARED/runtime/py$PYTHON_VERSION-$PYTHON_BUILD-$(sha256sum "$REQUIREMENTS" | cut -c 1-12)"
build_runtime() {
    say "== Python ランタイムの作成 ($(basename "$RUNTIME"))"
    name="cpython-$PYTHON_VERSION+$PYTHON_BUILD-$TRIPLE-install_only_stripped.tar.gz"
    download "https://github.com/astral-sh/python-build-standalone/releases/download/$PYTHON_BUILD/$name" "$DOWNLOAD/$name"
    tar -xzf "$DOWNLOAD/$name" -C "$1" --strip-components 1
    # ロックファイルのとおりに入れる。torch は CPU 用の配布元から取る。
    # pip は利用者の設定 (pip.conf・PIP_* の環境変数) もキャッシュも使わない (--isolated --no-cache-dir)。
    say "== PyTorch と依存パッケージのインストール"
    "$1/bin/python3" -m pip install --isolated --no-cache-dir --no-warn-script-location --disable-pip-version-check \
        --require-hashes --only-binary :all: --index-url https://download.pytorch.org/whl/cpu \
        --extra-index-url https://pypi.org/simple -r "$REQUIREMENTS"
}
new_shared "$RUNTIME" build_runtime
PYTHON="$RUNTIME/bin/python3"

# 辞書の置き場所の名前は、取得元の google/mozc のコミット (yuragi/lattice/mozc_dict.py)。
DICT="$SHARED/dict/$(cd "$STAGE_APP" && "$PYTHON" -c "from yuragi.lattice.mozc_dict import UPSTREAM_COMMIT; print(UPSTREAM_COMMIT)")"
build_dict() {
    say "== Mozc 辞書のダウンロード"
    (cd "$STAGE_APP" && "$PYTHON" -m tools.eval.fetch_mozc_dict --out "$1")
}
new_shared "$DICT" build_dict
# 言語モデル (CONVERSION「装置とモデル」): CPU 用の small だけ。
revision=$(sed -n "s/^MODEL_small = (\"[^\"]*\", \"\([0-9a-f]*\)\")\$/\1/p" "$STAGE_APP/packaging/fetch_model.py")
[ -n "$revision" ] || fail "packaging/fetch_model.py に MODEL_small がありません。"
SMALL="$SHARED/model/$revision"
build_model() {
    say "== 言語モデルのダウンロード (zenz-v2.5-small)"
    "$PYTHON" "$STAGE_APP/packaging/fetch_model.py" small "$1"
}
new_shared "$SMALL" build_model
CACHE="$SHARED/cache"
mkdir -p "$CACHE"

write_engine_json() {  # <書く場所> <app>
    "$PYTHON" - "$1" "$PYTHON" "$2" "$DICT" "$CACHE" "$SMALL" <<'PY'
import json, sys
out, python, app, dict_dir, cache, small = sys.argv[1:]
with open(out, "w", encoding="utf-8") as f:
    json.dump({"python": python, "app": app,
               "args": ["-m", "yuragi.engine", "--dict-dir", dict_dir, "--cache-dir", cache,
                        "--lm-cpu-model", small],
               "admin_args": ["-m", "yuragi.ime.admin_service", "--dict-dir", dict_dir],
               "settings": app + "/src/ubuntu/settings/settings.py"},
              f, ensure_ascii=False, indent=1)
PY
}

# 段 2: staging/<tag> を versions/<tag> へ改名する。
say ""
say "== 新しい版への切り替え"
VERSION="$VERSIONS/$TAG"
mkdir -p "$VERSIONS"
if [ -e "$VERSION" ]; then mv "$VERSION" "$VERSION.old-$$"; fi
mv "$STAGE" "$VERSION"
write_engine_json "$VERSION/engine.json" "$VERSION/app"
mkdir -p "$USER_DATA"

# 段 3: 管理者権限で、パッケージを入れる。入力プログラムと IBus への登録ファイルが置かれる。
FIRST=""
if [ ! -e /usr/share/ibus/component/yuragi.xml ]; then FIRST=1; fi
say "== 入力プログラムのインストール (管理者のパスワードを聞かれます)"
sudo apt-get install -y "$VERSION/$PACKAGE"
SWITCHED=1

# 段 4: IBus に、登録の控えの作り直しと、起動し直しを頼む。動いている入力プログラムは止まり、
# 入力ソースが選ばれたときに新しいものが起動する。
ibus write-cache
ibus restart || true   # IBus が動いていないとき (ログインしていない端末など) は、次に動いたときに読む
say "  入力プログラム: /usr/libexec/yuragi-ime/yuragi-input  OK"

# 新しい版が使うファイルを残し、旧版と作業ファイルを片付ける。
# 名前を変えてから消す: 消しかけで止まっても、完成品の名前では残らない (new_shared は名前で再利用を決める)。
discard() { if mv "$1" "$1.partial" 2>/dev/null; then rm -rf "$1.partial"; fi; }
for item in "$VERSIONS"/*; do
    if [ "$item" != "$VERSION" ]; then discard "$item"; fi
done
for item in "$SHARED"/runtime/* "$SHARED"/dict/* "$SHARED"/model/*; do
    case "$item" in "$RUNTIME"|"$DICT"|"$SMALL") ;; *) discard "$item" ;; esac
done
CACHE_NAME=$(cd "$VERSION/app" && "$PYTHON" -c "from yuragi.lattice.mozc_dict import cache_name; print(cache_name())")
for item in "$CACHE"/*; do
    if [ "$item" != "$CACHE/$CACHE_NAME" ]; then discard "$item"; fi
done
rm -rf "$STAGING" "$VERSION/download" "$VERSION/$PACKAGE"

say ""
say "ゆらぎ $TAG のインストールが完了しました。"
say ""
# 段 5: 初めて入れたときは、入力ソースを足す手順を案内する。
if [ -n "$FIRST" ]; then
    say "使い始めるまでの手順:"
    say "  1. 「設定」の「キーボード」を開き、「入力ソース」の「＋ 入力ソースを追加」を押します。"
    say "  2. 「日本語」を選び、「ゆらぎ（JIS）」か「ゆらぎ（US）」を足します。"
    say "     日本語のキーボードなら JIS、英語のキーボードなら US です。"
    say "  3. 画面の上端の入力ソースの表示で、ゆらぎを選びます。"
else
    say "そのまま使えます。"
fi
say "更新: インストールと同じ手順を再実行します。"
say "アンインストール (端末):"
# 取得できたときだけ実行する (取得に失敗して空のファイルが走らないように)。
say "  f=\$(mktemp) && wget -qO \"\$f\" https://github.com/$REPO/releases/download/$TAG/uninstall-ubuntu.sh && sh \"\$f\""
say "  学習データ・登録した単語・設定 ($USER_DATA) は残ります。"
