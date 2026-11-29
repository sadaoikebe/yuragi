#!/bin/sh
# Removes what dev-install.sh put in place. The user's data (~/.yuragi-ime) and the logs stay.
set -u
cd "$(dirname "$0")"
ID=io.github.yuragi.inputmethod.Yuragi
DEST="$HOME/Library/Input Methods/Yuragi.app"
"$DEST/Contents/MacOS/ctl" select com.apple.keylayout.ABC >/dev/null 2>&1
for m in "$ID.Roman" "$ID.Japanese" "$ID"; do "$DEST/Contents/MacOS/ctl" disable "$m" >/dev/null 2>&1; done
pkill -f "Input Methods/Yuragi.app/Contents"
rm -rf "$DEST" "$HOME/Library/Application Support/yuragi-ime/versions/dev"
echo "removed"
