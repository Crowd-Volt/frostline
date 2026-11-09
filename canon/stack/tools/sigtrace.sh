#!/bin/bash
# canon4.7 H09: sigtrace.sh RUNSH_PID BOUND_S OUT  (root, via sudo -n): the bpftrace signal trace (tools/sigkill.bt) into OUT,
# capped at 2 MB, stopped by its exact PID when the session's run.sh (RUNSH_PID) exits or after BOUND_S.
RUNSH=$1; BOUND=$2; OUT=$3; HERE=$(dirname "$(readlink -f "$0")")
bpftrace -q "$HERE/sigkill.bt" > "$OUT" 2>&1 &
BT=$!
end=$((SECONDS + BOUND))
while [ $SECONDS -lt $end ] && kill -0 "$RUNSH" 2>/dev/null && kill -0 "$BT" 2>/dev/null; do
  [ "$(stat -c %s "$OUT" 2>/dev/null || echo 0)" -ge 2000000 ] && break
  sleep 2
done
kill -INT "$BT" 2>/dev/null; sleep 1; kill -KILL "$BT" 2>/dev/null; wait "$BT" 2>/dev/null
truncate -s "<2000000" "$OUT" 2>/dev/null; true
