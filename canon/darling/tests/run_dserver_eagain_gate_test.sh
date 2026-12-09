#!/usr/bin/env bash
# D329: a darlingserver reply refused with EAGAIN because its receiver's queue is full (a receiver not connected to the
# listener, at net.unix.max_dgram_qlen) waits for D325's 10 ms retry timer instead of the EPOLLOUT edge its own refused
# attempt raises, so the epoll thread no longer spins; a reply refused because the listener's send buffer is full still
# waits for the kernel's edge only. The probe compiles the tree's real message.cpp with a mirror of server.cpp's loop.
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_eagain_gate_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
"${CXX:-c++}" -std=gnu++17 -O2 -Wall -Wno-reorder -Wno-sign-compare -pthread -I"$root/internal-include" -I"$root/include" \
    -Wl,--wrap=sendmmsg -o "$tmp/probe" "$tests/dserver_eagain_gate_probe.cpp" "$root/src/message.cpp"
mkdir "$tmp/s"
rc=0
timeout 60 "$tmp/probe" "$tmp/s" > "$tmp/out" 2>&1 || rc=$?
cat "$tmp/out"
if [ "$rc" -ne 0 ]; then
    echo "D329 EAGAIN gate FAILED (rc=$rc)"
    exit 1
fi
if grep -q '^SKIP' "$tmp/out"; then
    echo "D329 EAGAIN gate PASSED with the receiver-full checks SKIPPED"
else
    echo "D329 EAGAIN gate PASSED"
fi
