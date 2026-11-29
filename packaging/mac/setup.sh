#!/bin/sh
# ゆらぎ (macOS) のインストールと更新。手順は MACOS.md §4.6・§6.3、DESIGN「インストール・更新・アンインストール」
#
#   sh setup-mac.sh [--yes] [--asset-dir <フォルダ>]
#
# --asset-dir: リリースのアセット (Yuragi-macos-arm64.zip・yuragi-source.zip) を GitHub からではなく
#   このフォルダから取る (公開前の版を実機で試すため)。
#
# インストールも更新も同じ手順。利用者のデータ (~/.yuragi-ime) は消さない。管理者権限は使わない。
set -eu

YES=""
ASSET_DIR=""
while [ $# -gt 0 ]; do
    case "$1" in
        --yes) YES=1 ;;
        --asset-dir) ASSET_DIR=$(cd "$2" && pwd); shift ;;
        *) echo "usage: sh setup-mac.sh [--yes] [--asset-dir <folder>]"; exit 2 ;;
    esac
    shift
done

REPO="sadaoikebe/yuragi"
TAG="__TAG__"                            # リリース時に workflow が刻む
# 同梱の Python: 移動できる形の CPython (astral-sh/python-build-standalone)。pip はこの中のものを使う。
PYTHON_VERSION="3.13.18"
PYTHON_BUILD="20261124"
PYTHON_SHA256="296f0903cccda15a5c9d3d8393cd2204718aeffd9b095a00f812d75c7b1c0967"
ID="io.github.yuragi.inputmethod.Yuragi"
DEST="$HOME/Library/Input Methods/Yuragi.app"
LOCAL="$HOME/Library/Application Support/yuragi-ime"
SHARED="$LOCAL/shared"
VERSIONS="$LOCAL/versions"
STAGING="$LOCAL/staging"
USER_DATA="$HOME/.yuragi-ime"
# この中で動かす Python は、利用者の環境の影響を受けない (src/mac/Launch.swift と同じ)。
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

# 配布用のスクリプトであることと、動作環境を確認する。
case "$TAG" in __*) fail "この setup-mac.sh はリリース版ではありません。リリースページの setup-mac.sh を使ってください。" ;; esac
say "ゆらぎ $TAG セットアップ"
say ""
say "== 動作環境の確認"
[ "$(uname -m)" = "arm64" ] || fail "Apple シリコンの Mac が必要です。"
OS=$(sw_vers -productVersion)
[ "${OS%%.*}" -ge 13 ] || fail "macOS 13 以降が必要です (この Mac: $OS)。"
FREE=$(df -k "$HOME" | awk 'NR == 2 { print int($4 / 1024 / 1024) }')
[ "$FREE" -ge 3 ] || fail "ディスクの空きが不足しています (必要: 3GB、空き: ${FREE}GB)。"
say "  macOS ${OS}、ディスク空き ${FREE}GB  OK"
say ""
say "次のものをダウンロードします (取得済みのものは省略):"
say "  ゆらぎ本体・入力プログラム (GitHub Releases、約 5MB)"
say "  Python $PYTHON_VERSION (github.com/astral-sh/python-build-standalone、約 25MB)"
say "  PyTorch・transformers ほか (PyPI、約 100MB)"
say "  Mozc 辞書 (github.com/google/mozc、約 93MB)"
say "  言語モデル zenz-v2.5-small・zenz-v2.5-medium (huggingface.co、約 790MB)"
say "ライセンス一覧: https://github.com/$REPO/blob/$TAG/NOTICE.md"
if [ -n "$YES" ]; then
    say "ライセンスに同意して続行しますか? [Y/n] Y (--yes)"
else
    printf "ライセンスに同意して続行しますか? [Y/n] "
    read -r answer
    case "$answer" in ""|[Yy]*) ;; *) fail "キャンセルしました。" ;; esac
fi

BASE_URL="https://github.com/$REPO/releases/download/$TAG"
get_asset() {  # <名前> <置き場所>
    if [ -n "$ASSET_DIR" ]; then cp "$ASSET_DIR/$1" "$2"; else curl -fsSL "$BASE_URL/$1" -o "$2"; fi
}
# 共有物は無ければ作る。作りかけの名前で作って、できたら改名する (途中で止まったものは次に作り直す)。
new_shared() {  # <できあがりの場所> <作る関数 (作りかけのフォルダを受け取る)>
    if [ -e "$1" ]; then return; fi
    rm -rf "$1.partial"
    mkdir -p "$1.partial"
    "$2" "$1.partial"
    mv "$1.partial" "$1"
}

# 配布物を作業フォルダーに取得して展開する。
say ""
say "== ゆらぎ本体のダウンロード"
STAGE="$STAGING/$TAG"
# staging は自分の作業場: 前回の途中のものがあれば消して作り直す。
rm -rf "$STAGE"
DOWNLOAD="$STAGE/download"
mkdir -p "$DOWNLOAD"
get_asset yuragi-source.zip "$DOWNLOAD/yuragi-source.zip"
get_asset Yuragi-macos-arm64.zip "$DOWNLOAD/Yuragi-macos-arm64.zip"
STAGE_APP="$STAGE/app"
ditto -x -k "$DOWNLOAD/yuragi-source.zip" "$STAGE_APP"
ditto -x -k "$DOWNLOAD/Yuragi-macos-arm64.zip" "$STAGE"

# 同梱ランタイム: Python の版とロックファイル (torch と依存の版とハッシュ) で名前が決まる。中身が同じなら共有する。
REQUIREMENTS="$STAGE_APP/packaging/mac/requirements.txt"
RUNTIME="$SHARED/runtime/py$PYTHON_VERSION-$PYTHON_BUILD-$(shasum -a 256 "$REQUIREMENTS" | cut -c 1-12)"
build_runtime() {
    say "== Python ランタイムの作成 ($(basename "$RUNTIME"))"
    name="cpython-$PYTHON_VERSION+$PYTHON_BUILD-aarch64-apple-darwin-install_only_stripped.tar.gz"
    curl -fsSL "https://github.com/astral-sh/python-build-standalone/releases/download/$PYTHON_BUILD/$name" -o "$DOWNLOAD/$name"
    [ "$(shasum -a 256 "$DOWNLOAD/$name" | cut -d " " -f 1)" = "$PYTHON_SHA256" ] || fail "SHA-256 不一致: $name"
    tar -xzf "$DOWNLOAD/$name" -C "$1" --strip-components 1
    # ロックファイルのとおりに入れる (--require-hashes: 書いていないもの・ハッシュの違うものは入らない)。
    # pip は利用者の設定 (pip.conf・PIP_* の環境変数) もキャッシュも使わない (--isolated --no-cache-dir)。
    say "== PyTorch と依存パッケージのインストール"
    "$1/bin/python3" -m pip install --isolated --no-cache-dir --no-warn-script-location --disable-pip-version-check \
        --require-hashes --only-binary :all: -r "$REQUIREMENTS"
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
# 言語モデル (CONVERSION「装置とモデル」): GPU 用の medium と CPU 用の small。
# どれを使うかは、エンジンが起動のたびに実測して決める。
get_model() {  # <名前>: 置き場所を MODEL_DIR に入れる
    MODEL_NAME=$1
    revision=$(sed -n "s/^MODEL_$1 = (\"[^\"]*\", \"\([0-9a-f]*\)\")\$/\1/p" "$STAGE_APP/packaging/fetch_model.py")
    [ -n "$revision" ] || fail "packaging/fetch_model.py に MODEL_$1 がありません。"
    MODEL_DIR="$SHARED/model/$revision"
    new_shared "$MODEL_DIR" build_model
}
build_model() {
    say "== 言語モデルのダウンロード (zenz-v2.5-$MODEL_NAME)"
    "$PYTHON" "$STAGE_APP/packaging/fetch_model.py" "$MODEL_NAME" "$1"
}
get_model medium
MEDIUM=$MODEL_DIR
get_model small
SMALL=$MODEL_DIR
CACHE="$SHARED/cache"
mkdir -p "$CACHE"

write_engine_json() {  # <書く場所> <app> [エンジンに足す引数...]
    out=$1
    app=$2
    shift 2
    "$PYTHON" - "$out" "$PYTHON" "$app" "$DICT" "$CACHE" "$MEDIUM" "$SMALL" "$@" <<'PY'
import json, sys
out, python, app, dict_dir, cache, medium, small, *extra = sys.argv[1:]
with open(out, "w", encoding="utf-8") as f:
    json.dump({"python": python, "app": app,
               "args": ["-m", "yuragi.engine", "--dict-dir", dict_dir, "--cache-dir", cache,
                        "--lm-model", medium, "--lm-cpu-model", small, *extra],
               "admin_args": ["-m", "yuragi.ime.admin_service", "--dict-dir", dict_dir]},
              f, ensure_ascii=False, indent=1)
PY
}

# 本物の入力プログラムで試運転する。専用のフォルダーを使い、利用者の学習履歴や個人辞書から分ける。
# --require-lm: LM を読み込んで暖機できなければ失敗にする (LM なしのまま「完了」にしない)。
mkdir "$STAGE/selftest-data"
write_engine_json "$STAGE/engine.json" "$STAGE_APP" --data-dir "$STAGE/selftest-data" --require-lm
say ""
say "== 動作テスト (初回は辞書の準備に数分かかります)"
"$STAGE/Yuragi.app/Contents/MacOS/Yuragi" --selftest "$STAGE/engine.json" >"$STAGE/selftest.txt" 2>&1 ||
    fail "動作テストが失敗しました (終了コード $?)。ログ: $STAGE/selftest.txt"
say "  変換  OK"

# 試運転を終えたファイルをインストール先に移す。
say ""
say "== 新しい版への切り替え"
# 入力プログラムは、有効なほかの入力ソースを選んでから止めて置き換える (MACOS.md §6.3)。
# ゆらぎを選んでいたなら、置き換えたあとで選び直す (新しい版が起動する)。
CTL="$STAGE/Yuragi.app/Contents/MacOS/ctl"
WAS=$("$CTL" current | cut -d " " -f 1)
"$CTL" leave >/dev/null ||
    fail "ゆらぎ以外に選べる入力ソースがないため、入力プログラムを止められません。システム設定で入力ソース (ABC など) を追加して選んでください。"
VERSION="$VERSIONS/$TAG"
mkdir -p "$VERSIONS"
if [ -e "$VERSION" ]; then mv "$VERSION" "$VERSION.old-$$"; fi
mv "$STAGE" "$VERSION"
rm -rf "$VERSION/selftest-data"
write_engine_json "$VERSION/engine.json" "$VERSION/app"
pkill -f "Input Methods/Yuragi.app/Contents" || true
UPDATE=""
if [ -e "$DEST" ]; then UPDATE=1; fi   # その場で置き換える: 入力メニューに残る (MACOS.md §6.3)
rm -rf "$DEST"
mkdir -p "$(dirname "$DEST")"
mv "$VERSION/Yuragi.app" "$DEST"
SWITCHED=1
CTL="$DEST/Contents/MacOS/ctl"
# 登録は入力プログラム本体が行う (MACOS.md §6.3): まだ有効でなければ、有効にして選ぶ。有効なら何も変えない。
"$DEST/Contents/MacOS/Yuragi" --register >/dev/null
case "$WAS" in "$ID".*) "$CTL" select "$WAS" >/dev/null ;; esac
mkdir -p "$USER_DATA"
say "  入力プログラム: $DEST  OK"

# 新しい版が使うファイルを残し、旧版と作業ファイルを片付ける。
# 名前を変えてから消す: 消しかけで止まっても、完成品の名前では残らない (new_shared は名前で再利用を決める)。
discard() { if mv "$1" "$1.partial" 2>/dev/null; then rm -rf "$1.partial"; fi; }
for item in "$VERSIONS"/*; do
    if [ "$item" != "$VERSION" ]; then discard "$item"; fi
done
for item in "$SHARED"/runtime/* "$SHARED"/dict/* "$SHARED"/model/*; do
    case "$item" in "$RUNTIME"|"$DICT"|"$MEDIUM"|"$SMALL") ;; *) discard "$item" ;; esac
done
CACHE_NAME=$(cd "$VERSION/app" && "$PYTHON" -c "from yuragi.lattice.mozc_dict import cache_name; print(cache_name())")
for item in "$CACHE"/*; do
    if [ "$item" != "$CACHE/$CACHE_NAME" ]; then discard "$item"; fi
done
rm -rf "$STAGING" "$VERSION/download" "$VERSION/selftest.txt"

say ""
say "ゆらぎ $TAG のインストールが完了しました。"
say ""
if [ -n "$UPDATE" ]; then
    say "そのまま使えます。再起動は不要です。"
else
    # アプリを消して入れ直したあとは、ログインし直すまで入力メニューに出ない。プログラムからは有効にできない (MACOS.md §6.3)。
    say "使い始めるまでの手順:"
    say "  1. Mac からログアウトして、ログインし直します。"
    say "  2. 入力メニューに「ひらがな (Yuragi)」が無ければ、"
    say "     システム設定 > キーボード > 入力ソース > 編集 > ＋ > 日本語 で「Yuragi」を追加します。"
    say "  3. 入力メニューで「ひらがな (Yuragi)」を選びます。"
    say "  4. 許可を求める表示が 2 回出ます。1 回目は「入力監視」、2 回目は「アクセシビリティ」で、別の許可です。"
    say "     どちらも、表示からシステム設定を開き、一覧の「Yuragi」をオンにします。"
    say "     「入力監視」をオンにすると、Yuragi を終了して開き直すか聞かれます。開き直します。"
    say "     表示が出ないときは、入力メニューの「許可の設定を開く」で同じ一覧が開きます。"
fi
say "更新: インストールと同じ 1 行を再実行します。"
say "アンインストール (ターミナル):"
# 取得できたときだけ実行する (取得に失敗して空のファイルが走らないように)。
say "  f=\$(mktemp) && curl -fsSL https://github.com/$REPO/releases/download/$TAG/uninstall-mac.sh -o \"\$f\" && sh \"\$f\""
say "  学習データ・登録した単語・設定 ($USER_DATA) は残ります。"
