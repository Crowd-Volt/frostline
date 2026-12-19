#!/usr/bin/env bash
# D370 (upstream darlingserver #236 and c6c6528fd): Thread::kernelSync's caller gets its callback's throw back instead of
# never hearing of it (upstream's runner drops work that throws; this tree's runner has no catch), and the runner notifies under the completion
# lock, so the caller cannot return and destroy its condition variable first. The tree's real kernelSync is cut from
# src/external/darlingserver/src/thread.cpp and run on the host against a model runner (dserver_kernel_sync_probe.cpp).
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_kernel_sync_test.sh DARLING_TREE}")
src=$darling/src/external/darlingserver/src/thread.cpp
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0

# from its signature line through the first line that closes it at column 0
awk '/^void DarlingServer::Thread::kernelSync\(/ { on = 1 } on { print } on && /^};?$/ { exit }' "$src" > "$tmp/kernel_sync.inc"
grep -q 'kernelAsync' "$tmp/kernel_sync.inc" || { echo "FAIL no Thread::kernelSync in $src"; exit 2; }
${CXX:-c++} -std=gnu++17 -O1 -Wall -pthread -DKERNEL_SYNC_INC="\"$tmp/kernel_sync.inc\"" -o "$tmp/probe" \
    "$tests/dserver_kernel_sync_probe.cpp"
"$tmp/probe"
