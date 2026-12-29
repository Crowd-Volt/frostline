#!/bin/bash
# D289-D292, D305, D356, D358, D261, D355, D369: raw RPC calls the server must survive. A fresh darlingserver (--unprivileged-prefix, no namespace, no launchd; it
# refuses root) per scenario, the tree's generated rpc.h for the call layouts.
#   [SCENARIOS="interrupt_exit sigprocess exec_checkin parked_call exec_unreadable exec_pending exec_shared_flags debug_list_enosys first_ids first_ids_root call_interrupt_call call_interrupt_call_alone"] run_dserver_safety_test.sh DARLING_TREE DARLINGSERVER
#                                                                exit 0 = every scenario held (INCONCLUSIVE counts as held, loudly; the two call_interrupt_call have none)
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
for scenario in ${SCENARIOS:-interrupt_exit sigprocess exec_checkin parked_call exec_unreadable exec_pending exec_shared_flags debug_list_enosys first_ids first_ids_root call_interrupt_call call_interrupt_call_alone}; do
    mkdir -p "$w/pfx-$scenario"; ulimit -c 0
    # D355: the guest ids follow DARLINGSERVER_GUEST_ROOT; only first_ids_root sets it
    if [ "$scenario" = first_ids_root ]; then root=1; else root=; fi
    # D460: one thread takes the calls in and runs them; only with the worker thread of before can a call come while another one runs
    [ "$scenario" = call_interrupt_call ] && worker=1 || worker=
    env -u DARLINGSERVER_GUEST_ROOT -u DARLINGSERVER_WORKER ${root:+DARLINGSERVER_GUEST_ROOT=1} ${worker:+DARLINGSERVER_WORKER=1} "$ds" --unprivileged-prefix "$w/pfx-$scenario" > "$w/server-$scenario.log" 2>&1 & s=$!
    for i in $(seq 1 100); do [ -S "$w/pfx-$scenario/.darlingserver.sock" ] && break; sleep 0.1; done
    DSERVER_PID=$s timeout 120 "$w/probe" "$scenario" "$w/pfx-$scenario" | tee "$w/out-$scenario"; rc=${PIPESTATUS[0]}
    kill $s 2>/dev/null; wait $s 2>/dev/null
    if [ $rc != 0 ]; then
        fail=1; echo "FAIL scenario $scenario rc=$rc; server log tail:"; tail -5 "$w/server-$scenario.log"
    elif [ "$scenario" = exec_unreadable ]; then
        # D356: the listener's own handling, not the loop's catch, must have taken both: two listener lines, no callback line
        unreadable=$(grep -c 'd356-exec-listener-unreadable' "$w/server-$scenario.log"); caught=$(grep -c 'd356-monitor-callback-failed' "$w/server-$scenario.log")
        if [ "$unreadable" != 2 ] || [ "$caught" != 0 ]; then
            fail=1; echo "FAIL scenario $scenario: listener lines $unreadable (want 2), callback lines $caught (want 0)"
        fi
    elif [ "$scenario" = exec_pending ]; then
        # D358: each replaced listener is settled by the next checkout (bounded lines: the first 8, then powers of two)
        replaced=$(grep -c 'd358-exec-listener-replaced' "$w/server-$scenario.log")
        if [ "$replaced" -lt 8 ]; then
            fail=1; echo "FAIL scenario $scenario: replaced-listener lines $replaced (want at least 8)"
        fi
    elif [ "$scenario" = exec_shared_flags ]; then
        # D358: the replaced listener was read without waiting: EAGAIN (11), its write end still open
        if ! grep -q 'd358-exec-listener-replaced .*result=-1 errno=11 ' "$w/server-$scenario.log"; then
            fail=1; echo "FAIL scenario $scenario: no replaced-listener line with EAGAIN"
        fi
    elif [ "$scenario" = call_interrupt_call ]; then
        # D369: the child was ended by the worker's catch: killed, and a d369-work-threw line
        if ! grep -q '^ROW child=killed' "$w/out-$scenario" || ! grep -q 'd369-work-threw' "$w/server-$scenario.log"; then
            fail=1; echo "FAIL scenario $scenario: want ROW child=killed and a d369-work-threw line ($(grep -c 'd369-work-threw' "$w/server-$scenario.log") lines)"
        fi
    elif [ "$scenario" = call_interrupt_call_alone ] && grep -q 'd369-work-threw' "$w/server-$scenario.log"; then
        fail=1; echo "FAIL scenario $scenario: no two calls of a thread can meet, and still doWork threw"
    fi
    # D373: each server log is read before it is removed: no throw stopped at the duct-tape, no failed kill, no kqchan
    # request that threw. The counts go to the build log as the receipt.
    d373=$(grep -c -E 'd373-(hook-threw|kill-failed|kqchan-request-threw)' "$w/server-$scenario.log")
    echo "SERVERLOG $scenario d369-work-threw=$(grep -c 'd369-work-threw' "$w/server-$scenario.log") d373=$d373"
    if [ "$d373" != 0 ]; then
        fail=1; echo "FAIL scenario $scenario: d373 lines in the server log:"; grep -m 5 -E 'd373-' "$w/server-$scenario.log"
    fi
done
[ $fail = 0 ] && echo "PASS darlingserver survives the raw calls of D289-D292, D305, D356, D358 and D369 (with a worker thread and with one thread, D460), the debug lists are off (D261), and a process with no parent gets the guest ids (D355)" || exit 1
