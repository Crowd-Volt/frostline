#!/usr/bin/env bash
# The server asks its socket once for a message that comes alone, not twice, and loses none (dserver_receive_once_probe.cpp).   run_dserver_receive_once_test.sh DARLING_TREE
set -euo pipefail
root=$(realpath "${1:?usage: run_dserver_receive_once_test.sh DARLING_TREE}")/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
"${CXX:-c++}" -std=gnu++17 -O2 -Wall -Wno-reorder -Wno-sign-compare -pthread -I"$root/internal-include" -I"$root/include" -Wl,--wrap=recvmmsg \
    -o "$tmp/probe" "$tests/dserver_receive_once_probe.cpp" "$root/src/message.cpp"
mkdir "$tmp/s"
timeout 60 "$tmp/probe" "$tmp/s"
