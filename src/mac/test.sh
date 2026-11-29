#!/bin/sh
# Builds and runs the tests of the input program's parts that need no running input program (tests/).
set -eu
cd "$(dirname "$0")"
mkdir -p out
swiftc -swift-version 5 -parse-as-library KeyOrder.swift tests/KeyOrderTests.swift -o out/key-order-test
out/key-order-test
swiftc -swift-version 5 -parse-as-library Keys.swift tests/KeysTests.swift -o out/keys-test
out/keys-test ../../data/keyboards
