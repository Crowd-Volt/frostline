#!/usr/bin/env bash
# D369: Server::_worker catches only D369ThreadLeft, the throw doWork makes after it has left the thread:
# it ends that thread's process and goes on. Any other throw still leaves the worker and ends the server. The tree's real
# _worker (src/external/darlingserver/src/server.cpp) and D369ThreadLeft (internal-include/darlingserver/thread.hpp) are cut
# out and run on the host against model types (dserver_worker_catch_probe.cpp).
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_worker_catch_test.sh DARLING_TREE}")
ds=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0

# from its signature line through the first line that closes it at column 0
awk '/^void DarlingServer::Server::_worker\(/ { on = 1 } on { print } on && /^};?$/ { exit }' "$ds/src/server.cpp" > "$tmp/worker.inc"
grep -q 'doWork' "$tmp/worker.inc" || { echo "FAIL no Server::_worker in $ds/src/server.cpp"; exit 2; }
# the type, from its line through the first line that closes it
awk '/struct D369ThreadLeft/ { on = 1 } on { print } on && /^[[:space:]]*};$/ { exit }' "$ds/internal-include/darlingserver/thread.hpp" > "$tmp/type.inc"
grep -q 'D369ThreadLeft' "$tmp/type.inc" || { echo "FAIL no D369ThreadLeft in $ds/internal-include/darlingserver/thread.hpp"; exit 2; }
${CXX:-c++} -std=gnu++17 -O1 -Wall -Wno-unused-function -pthread -DWORKER_INC="\"$tmp/worker.inc\"" -DD369_TYPE_INC="\"$tmp/type.inc\"" \
    -o "$tmp/probe" "$tests/dserver_worker_catch_probe.cpp"
"$tmp/probe"
