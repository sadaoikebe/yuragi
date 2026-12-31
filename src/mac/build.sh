#!/bin/sh
# Builds out/Yuragi.app (with the settings window and ctl inside). Python: $PYTHON, else the repository's .venv.
#   TAG=<tag>  the version it is (default: dev): it reads versions/<tag>/engine.json
set -eu
cd "$(dirname "$0")"
ROOT=$(cd ../.. && pwd)
TAG=${TAG:-dev}
# The version Finder shows: the tag's numbers (v0.5.1 -> 0.5.1), 0.0.0 for a tag that is not a release's.
VERSION=$(printf '%s\n' "$TAG" | sed -n 's/^v\([0-9][0-9]*\(\.[0-9][0-9]*\)\{0,2\}\).*/\1/p')
VERSION=${VERSION:-0.0.0}
PYTHON=${PYTHON:-$ROOT/.venv/bin/python}
APP=out/Yuragi.app
# The oldest macOS the programs run on: the same as LSMinimumSystemVersion in the two Info.plist.
TARGET="-target arm64-apple-macos13.0"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
(cd "$ROOT" && "$PYTHON" -m yuragi.ime.keymap src/mac/out/default_keymap.h)
clang++ $TARGET -std=c++17 -fobjc-arc -O2 -I../tip -Iout -c logic.mm -o out/logic.o
clang++ $TARGET -std=c++17 -O2 -c ../broker/broker_core.cpp -o out/broker_core.o
swiftc $TARGET -O -swift-version 5 -import-objc-header logic.h main.swift Candidates.swift Controller.swift InputSession.swift Engine.swift Launch.swift Peers.swift Keys.swift KeyOrder.swift KeyTap.swift Log.swift Permissions.swift Register.swift SentKeys.swift SelfTest.swift \
    out/logic.o out/broker_core.o -lc++ -o "$APP/Contents/MacOS/Yuragi"
swiftc $TARGET -O -swift-version 5 ctl.swift -o "$APP/Contents/MacOS/ctl"
swiftc -O -swift-version 5 icon.swift -o out/icon
out/icon ゆ "$APP/Contents/Resources/hira.tiff"
out/icon Y "$APP/Contents/Resources/roman.tiff"
cp Info.plist "$APP/Contents/Info.plist"
plutil -replace YuragiTag -string "$TAG" "$APP/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$APP/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$VERSION" "$APP/Contents/Info.plist"
cp -R strings/en.lproj strings/ja.lproj "$APP/Contents/Resources/"
# The settings window: an application of its own inside the bundle (settings/).
SETTINGS="$APP/Contents/Helpers/Yuragi Settings.app"
mkdir -p "$SETTINGS/Contents/MacOS" "$SETTINGS/Contents/Resources"
swiftc $TARGET -O -swift-version 5 -parse-as-library settings/*.swift Launch.swift Keys.swift -o "$SETTINGS/Contents/MacOS/YuragiSettings"
cp settings/Info.plist "$SETTINGS/Contents/Info.plist"
plutil -replace YuragiTag -string "$TAG" "$SETTINGS/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$SETTINGS/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$VERSION" "$SETTINGS/Contents/Info.plist"
rm -rf out/yuragi.iconset
mkdir -p out/yuragi.iconset
sips -s format png "$ROOT/assets/icon/yuragi.ico" --out out/icon-256.png >/dev/null
for size in 16 32 128 256; do
    sips -z $size $size out/icon-256.png --out out/yuragi.iconset/icon_${size}x${size}.png >/dev/null
done
cp out/yuragi.iconset/icon_32x32.png out/yuragi.iconset/icon_16x16@2x.png
cp out/yuragi.iconset/icon_256x256.png out/yuragi.iconset/icon_128x128@2x.png
iconutil -c icns out/yuragi.iconset -o "$SETTINGS/Contents/Resources/yuragi.icns"
# $SIGN_IDENTITY (a Developer ID Application certificate) signs the build to distribute, ready for notarization.
# "Yuragi Dev" (dev-identity.sh) keeps the Input Monitoring permission across builds; ad-hoc loses it.
KEYCHAIN="$HOME/Library/Keychains/yuragi-dev.keychain-db"
if [ -n "${SIGN_IDENTITY:-}" ]; then
    codesign --force --options runtime --timestamp --sign "$SIGN_IDENTITY" "$APP/Contents/MacOS/ctl"
    codesign --force --options runtime --timestamp --sign "$SIGN_IDENTITY" "$SETTINGS"
    codesign --force --options runtime --timestamp --sign "$SIGN_IDENTITY" "$APP"
elif security find-certificate -c "Yuragi Dev" "$KEYCHAIN" >/dev/null 2>&1; then
    security unlock-keychain -p yuragi-dev "$KEYCHAIN"
    codesign --force --keychain "$KEYCHAIN" --sign "Yuragi Dev" "$SETTINGS"
    codesign --force --keychain "$KEYCHAIN" --sign "Yuragi Dev" "$APP"
else
    codesign --force --sign - "$SETTINGS"
    codesign --force --sign - "$APP"
fi
echo "built $APP"
