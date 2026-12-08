#!/bin/bash
# D289-D292, D305: raw RPC calls the server must survive. A fresh darlingserver (--unprivileged-prefix, no namespace, no launchd; it
# refuses root) per scenario, the tree's generated rpc.h for the call layouts.
#   [SCENARIOS="interrupt_exit sigprocess exec_checkin parked_call"] run_dserver_safety_test.sh DARLING_TREE DARLINGSERVER
#                                                                exit 0 = every scenario held (INCONCLUSIVE counts as held, loudly)
# Runs only the processes it starts. Needs a darlingserver built for this host (the lab's arm64 core build).
set -u
tree=$(realpath "${1:?usage: run_dserver_safety_test.sh DARLING_TREE DARLINGSERVER}")
ds=$(realpath "${2:?darlingserver binary}")
here=$(cd "$(dirname "$0")" && pwd)
w=$(mktemp -d /tmp/dsafe.XXXXXX); trap 'rm -rf "$w"' EXIT   # short path: the socket path must fit sun_path
src="$tree/src/external/darlingserver"
python3 -B "$src/scripts/generate-rpc-wrappers.py" "$w/gen/include/darlingserver/rpc.h" "$w/gen/internal-include/darlingserver/rpc.internal.h" "$w/gen/src/rpc.c" '"../include/darlingserver/rpc.h"' || exit 2
gcc -O1 -Wall -Wno-attributes -pthread -I"$w/gen/include" -I"$src/include" -o "$w/probe" "$here/dserver_safety_probe.c" || exit 2
fail=0
for scenario in ${SCENARIOS:-interrupt_exit sigprocess exec_checkin parked_call}; do
    mkdir -p "$w/pfx-$scenario"; ulimit -c 0
    "$ds" --unprivileged-prefix "$w/pfx-$scenario" > "$w/server-$scenario.log" 2>&1 & s=$!
    for i in $(seq 1 100); do [ -S "$w/pfx-$scenario/.darlingserver.sock" ] && break; sleep 0.1; done
    timeout 120 "$w/probe" "$scenario" "$w/pfx-$scenario"; rc=$?
    kill $s 2>/dev/null; wait $s 2>/dev/null
    if [ $rc != 0 ]; then
        fail=1; echo "FAIL scenario $scenario rc=$rc; server log tail:"; tail -5 "$w/server-$scenario.log"
    fi
done
[ $fail = 0 ] && echo "PASS darlingserver survives the raw calls of D289-D292 and D305" || exit 1
