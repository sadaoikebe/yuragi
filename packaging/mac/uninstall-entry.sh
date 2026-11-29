#!/bin/sh
# ゆらぎ (macOS) のアンインストールの入口。手順は DESIGN「アンインストール」
#
# リリースには uninstall-mac.sh の名前で、setup-mac.sh と並べて置く。README の 1 行で取得して実行する。
#   sh uninstall-mac.sh [--remove-data] [--yes]
#
# 入っている版 (入力プログラムの Info.plist の YuragiTag) を見つけて、その版に入っている本体
# (packaging/mac/uninstall.sh) を呼ぶ。本体はその版の置き場所を知っているので、消すのは入れた版自身に任せる。
# 引数はそのまま本体に渡す (--remove-data を付けたときだけ利用者のデータも消す)。
set -eu

DEST="$HOME/Library/Input Methods/Yuragi.app"
TAG=$(plutil -extract YuragiTag raw "$DEST/Contents/Info.plist" 2>/dev/null || true)
if [ "$TAG" = "dev" ]; then
    echo "エラー: 開発用の版 (dev) です。リポジトリの src/mac/dev-uninstall.sh で削除してください。" >&2
    exit 1
fi
BODY="$HOME/Library/Application Support/yuragi-ime/versions/$TAG/app/packaging/mac/uninstall.sh"
if [ -n "$TAG" ] && [ -f "$BODY" ]; then
    echo "ゆらぎ $TAG アンインストール"
    exec sh "$BODY" "$@"
fi

echo "ゆらぎはインストールされていません。"
# README の「全部消す場合」の 1 行は、先にアンインストールしたあとでも利用者のデータを消す
# (本体の --remove-data と同じく、場所と大きさを見せて確かめてから)。
USER_DATA="$HOME/.yuragi-ime"
case " $* " in *" --remove-data "*) ;; *) exit 0 ;; esac
if [ ! -e "$USER_DATA" ]; then exit 0; fi
echo "学習データ・登録した単語・設定を削除します: $USER_DATA ($(du -sk "$USER_DATA" | cut -f 1) KB)"
case " $* " in *" --yes "*) ;; *)
    printf "削除すると元に戻せません。続行しますか? [y/N] "
    read -r answer
    case "$answer" in [Yy]*) ;; *) echo "キャンセルしました。何も変更していません。"; exit 1 ;; esac ;;
esac
rm -rf "$USER_DATA" "$HOME/Library/Logs/yuragi-ime"
echo "  削除: $USER_DATA"
