#!/bin/sh
# Removes what dev-install.sh put in place. The user's data (~/.yuragi-ime) and the logs stay.
set -u
cd "$(dirname "$0")"
ID=io.github.yuragi.inputmethod.Yuragi
DEST="$HOME/Library/Input Methods/Yuragi.app"
"$DEST/Contents/MacOS/ctl" leave >/dev/null 2>&1
for m in "$ID.Roman" "$ID.Japanese" "$ID"; do "$DEST/Contents/MacOS/ctl" disable "$m" >/dev/null 2>&1; done
pkill -f "Input Methods/Yuragi.app/Contents"
# The permission records go too: once it has ended, before the app (docs/MACOS.md §6.2). tccutil fails for an
# app the OS does not know, which has none.
while pgrep -qf "Input Methods/Yuragi.app/Contents"; do sleep 0.1; done
for service in ListenEvent Accessibility; do tccutil reset "$service" "$ID" >/dev/null 2>&1; done
rm -rf "$DEST" "$HOME/Library/Application Support/yuragi-ime/versions/dev"
echo "removed"
