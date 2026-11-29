#!/bin/sh
# ゆらぎ (macOS) のアンインストールの本体。手順は DESIGN「アンインストール」、MACOS.md §6.3
#
#   sh uninstall.sh [--remove-data] [--yes]
#
# リリースの uninstall-mac.sh (packaging/mac/uninstall-entry.sh) が、入っている版のこのファイルを呼ぶ。
# 入力プログラムと ~/Library/Application Support/yuragi-ime を消す。管理者権限は使わない。
# 利用者のデータ (~/.yuragi-ime) と記録 (~/Library/Logs/yuragi-ime) は、--remove-data を付けたときだけ消す。
set -eu

REMOVE_DATA=""
YES=""
for option in "$@"; do
    case "$option" in
        --remove-data) REMOVE_DATA=1 ;;
        --yes) YES=1 ;;
        *) echo "usage: sh uninstall.sh [--remove-data] [--yes]"; exit 2 ;;
    esac
done

ID="io.github.yuragi.inputmethod.Yuragi"
DEST="$HOME/Library/Input Methods/Yuragi.app"
LOCAL="$HOME/Library/Application Support/yuragi-ime"
USER_DATA="$HOME/.yuragi-ime"
LOGS="$HOME/Library/Logs/yuragi-ime"
cd "$HOME"   # 自分を含むフォルダを消すので外に出る

if [ -n "$REMOVE_DATA" ] && [ -e "$USER_DATA" ]; then
    echo "学習データ・登録した単語・設定も削除します: $USER_DATA ($(du -sk "$USER_DATA" | cut -f 1) KB)"
    if [ -z "$YES" ]; then
        printf "削除すると元に戻せません。続行しますか? [y/N] "
        read -r answer
        case "$answer" in [Yy]*) ;; *) echo "キャンセルしました。何も変更していません。"; exit 1 ;; esac
    fi
fi

echo "== 入力ソースの一覧から削除と、入力プログラムの終了"
# 入力プログラムは、有効なほかの入力ソースを選んでから止める (MACOS.md §6.3)。
CTL="$DEST/Contents/MacOS/ctl"
if [ -x "$CTL" ]; then
    if ! "$CTL" leave >/dev/null; then
        echo "エラー: ゆらぎ以外に選べる入力ソースがないため、入力プログラムを止められません。システム設定で入力ソース (ABC など) を追加して選んでから、もう一度実行してください。何も削除していません。" >&2
        exit 1
    fi
    for source in "$ID.Roman" "$ID.Japanese" "$ID"; do "$CTL" disable "$source" >/dev/null; done
fi
pkill -f "Input Methods/Yuragi.app/Contents" || true
# 許可の記録も消す。止まり切ってから (動いている間にアクセシビリティを外すと、キーボードとマウスが止まる)、
# アプリを消す前に (MACOS.md §6.2)。OS がまだ知らないアプリ (一度も使っていない) には記録もなく、
# tccutil はエラーを返すので、それでは止まらない。
while pgrep -qf "Input Methods/Yuragi.app/Contents"; do sleep 0.1; done
for service in ListenEvent Accessibility; do tccutil reset "$service" "$ID" >/dev/null 2>&1 || true; done
echo "  OK"

echo "== プログラムの削除"
rm -rf "$DEST" "$LOCAL"
echo "  OK"
if [ -n "$REMOVE_DATA" ]; then
    rm -rf "$USER_DATA" "$LOGS"
    echo "  削除: $USER_DATA"
fi

echo ""
echo "アンインストールが完了しました。"
if [ -z "$REMOVE_DATA" ]; then echo "学習データ・登録した単語・設定 ($USER_DATA) は残しています。"; fi
