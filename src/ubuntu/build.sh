#!/bin/sh
# Builds out/Yuragi-ubuntu-<CPU>.deb (docs/UBUNTU.md §7): the input program and its registration
# with IBus, for the CPU of this machine. Runs on Ubuntu 26.04 with the IBus library's headers.
#   TAG=<tag>  the version it is (default: dev): it reads versions/<tag>/engine.json
set -eu
cd "$(dirname "$0")"
TAG=${TAG:-dev}
PYTHON=${PYTHON:-python3}
# The package's version: the tag's numbers (v0.5.1 -> 0.5.1), 0.0.0 for a tag that is not a release's.
VERSION=$(printf '%s\n' "$TAG" | sed -n 's/^v\([0-9][0-9]*\(\.[0-9][0-9]*\)\{0,2\}\).*/\1/p')
VERSION=${VERSION:-0.0.0}
case "$(uname -m)" in
    x86_64) CPU=x86_64 ;;
    aarch64) CPU=arm64 ;;
    *) echo "unsupported CPU: $(uname -m)" >&2; exit 1 ;;
esac
cmake -S . -B out/build -DCMAKE_BUILD_TYPE=Release -DYURAGI_TAG="$TAG" -DPython3_EXECUTABLE="$(command -v "$PYTHON")"
cmake --build out/build -j 4
ctest --test-dir out/build --output-on-failure
PACKAGE=out/package
rm -rf "$PACKAGE"
mkdir -p "$PACKAGE/DEBIAN" "$PACKAGE/usr/libexec/yuragi-ime" "$PACKAGE/usr/share/ibus/component"
install -m 755 -s out/build/yuragi-input "$PACKAGE/usr/libexec/yuragi-ime/yuragi-input"
sed "s/__TAG__/$TAG/" yuragi.xml > "$PACKAGE/usr/share/ibus/component/yuragi.xml"
chmod 644 "$PACKAGE/usr/share/ibus/component/yuragi.xml"
cat > "$PACKAGE/DEBIAN/control" <<CONTROL
Package: yuragi-ime
Version: $VERSION
Architecture: $(dpkg --print-architecture)
Maintainer: yuragi <https://github.com/sadaoikebe/yuragi>
Depends: ibus, libibus-1.0-5
Description: Yuragi input program for IBus
 The part of Yuragi that IBus starts. The conversion engine is installed per user by setup-ubuntu.sh.
CONTROL
dpkg-deb --root-owner-group --build "$PACKAGE" "out/Yuragi-ubuntu-$CPU.deb"
echo "built $(pwd)/out/Yuragi-ubuntu-$CPU.deb ($TAG)"
