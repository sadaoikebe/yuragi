#!/bin/sh
# Builds and runs the tests of the input program's parts that need no running input program (tests/).
set -eu
cd "$(dirname "$0")"
mkdir -p out
swiftc -swift-version 5 -parse-as-library KeyOrder.swift tests/KeyOrderTests.swift -o out/key-order-test
out/key-order-test
swiftc -swift-version 5 -parse-as-library Keys.swift tests/KeysTests.swift -o out/keys-test
out/keys-test ../../data/keyboards

# The same table and reply parser as the app. Keep standalone runs independent of build.sh.
ROOT=$(cd ../.. && pwd)
PYTHON=${PYTHON:-$ROOT/.venv/bin/python}
if [ ! -x "$PYTHON" ]; then PYTHON=python3; fi
mkdir -p out/tests
(cd "$ROOT" && "$PYTHON" -m yuragi.ime.keymap src/mac/out/tests/default_keymap.h)
clang++ -std=c++17 -fobjc-arc -I../tip -Iout/tests -c logic.mm -o out/tests/logic.o
clang++ -std=c++17 -c ../broker/broker_core.cpp -o out/tests/broker_core.o
swiftc -swift-version 5 -parse-as-library -import-objc-header logic.h InputSession.swift tests/InputSessionTests.swift \
    out/tests/logic.o out/tests/broker_core.o -lc++ -o out/input-session-test
(cd "$ROOT" && "$PYTHON" -m src.mac.tests.session_cases) > out/tests/session.jsonl
out/input-session-test < out/tests/session.jsonl
