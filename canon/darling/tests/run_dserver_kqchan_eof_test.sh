#!/usr/bin/env bash
# D474 + D475: connected SEQPACKET EOF terminates receiveMany(), and MSG_TRUNC/MSG_CTRUNC/ENOMEM/ENOBUFS are handled safely.
set -euo pipefail
root=$(realpath "${1:?usage: run_dserver_kqchan_eof_test.sh DARLING_TREE}")/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
"${CXX:-c++}" -std=gnu++17 -O2 -Wall -Wno-reorder -Wno-sign-compare -pthread \
    -I"$root/internal-include" -I"$root/include" -Wl,--wrap=recvmmsg \
    -o "$tmp/probe" "$tests/dserver_kqchan_eof_probe.cpp" "$root/src/message.cpp"
mkdir "$tmp/s"
timeout 30 "$tmp/probe" "$tmp/s"
