#!/bin/sh
# ゆらぎ (Ubuntu) のアンインストール。手順は docs/UBUNTU.md §7、DESIGN「アンインストール」
#
# リリースには uninstall-ubuntu.sh の名前で、setup-ubuntu.sh と並べて置く。README の 1 行で取得して実行する。
#   sh uninstall-ubuntu.sh [--remove-data] [--yes]
#
# 入力プログラムのパッケージと ~/.local/share/yuragi-ime を消す。管理者権限は、パッケージを消すときだけ使う。
# 入力ソースの一覧に残った「ゆらぎ」は、入力プログラムが無ければデスクトップが出さないので、触らない。
# 利用者のデータ (~/.yuragi-ime) は、--remove-data を付けたときだけ消す。先にアンインストールしたあとでも消せる。
set -eu

REMOVE_DATA=""
YES=""
for option in "$@"; do
    case "$option" in
        --remove-data) REMOVE_DATA=1 ;;
        --yes) YES=1 ;;
        *) echo "usage: sh uninstall-ubuntu.sh [--remove-data] [--yes]"; exit 2 ;;
    esac
done

LOCAL="$HOME/.local/share/yuragi-ime"
USER_DATA="$HOME/.yuragi-ime"
INSTALLED=""
if dpkg-query -W -f '${Status}' yuragi-ime 2>/dev/null | grep -q " installed$"; then INSTALLED=1; fi

PROGRAM=""
if [ -n "$INSTALLED" ] || [ -e "$LOCAL" ]; then PROGRAM=1; fi
if [ -z "$PROGRAM" ]; then
    echo "ゆらぎはインストールされていません。"
    if [ -z "$REMOVE_DATA" ] || [ ! -e "$USER_DATA" ]; then exit 0; fi
fi
if [ -n "$REMOVE_DATA" ] && [ -e "$USER_DATA" ]; then
    echo "学習データ・登録した単語・設定も削除します: $USER_DATA ($(du -sk "$USER_DATA" | cut -f 1) KB)"
    if [ -z "$YES" ]; then
        printf "削除すると元に戻せません。続行しますか? [y/N] "
        read -r answer
        case "$answer" in [Yy]*) ;; *) echo "キャンセルしました。何も変更していません。"; exit 1 ;; esac
    fi
fi

if [ -n "$INSTALLED" ]; then
    echo "== 入力プログラムの削除 (管理者のパスワードを聞かれます)"
    sudo apt-get remove -y yuragi-ime
    # IBus に、登録の控えの作り直しと、起動し直しを頼む。動いている入力プログラムは止まる。
    ibus write-cache
    ibus restart || true   # IBus が動いていないときは、次に動いたときに読む
fi
if [ -e "$LOCAL" ]; then
    echo "== プログラムの削除"
    rm -rf "$LOCAL"
    echo "  削除: $LOCAL"
fi
if [ -n "$REMOVE_DATA" ] && [ -e "$USER_DATA" ]; then
    rm -rf "$USER_DATA"
    echo "  削除: $USER_DATA"
fi

if [ -z "$PROGRAM" ]; then exit 0; fi
echo ""
echo "アンインストールが完了しました。"
if [ -z "$REMOVE_DATA" ] && [ -e "$USER_DATA" ]; then echo "学習データ・登録した単語・設定 ($USER_DATA) は残しています。"; fi
