#!/bin/bash
# canon4.7 H09: sigtrace.sh RUNSH_PID BOUND_S OUT  (root, via sudo -n): the bpftrace signal trace (tools/sigkill.bt) into OUT,
# capped at 2 MB, stopped by its exact PID when the session's run.sh (RUNSH_PID) exits or after BOUND_S.
# lab 4 L4-0240 (review #3 R1a): the service user may run this as root with any arguments (sudoers), so nothing from the
# caller reaches bash arithmetic or a root-opened path. RUNSH_PID and BOUND_S must be plain integers (bash evaluated
# `$((SECONDS + BOUND))` as an expression: BOUND='a[$(CMD)]' ran CMD as root). RUNSH_PID must be the caller's process. OUT
# must be STATE/runs/<run>/sigtrace.txt (STATE from /etc/frostline/state) in a run folder the caller owns, and is written
# by a writer that runs as the caller (setpriv), so a planted link only reaches what the caller can write anyway.
set -u
refuse(){ echo "sigtrace: refused: $*" >&2; exit 2; }
RUNSH=${1:-}; BOUND=${2:-}; OUT=${3:-}
[[ $RUNSH =~ ^[1-9][0-9]{0,8}$ && $BOUND =~ ^[0-9]{1,6}$ ]] || refuse "RUNSH_PID and BOUND_S must be plain integers"
# lab 4 L4-0243 (review #4 F7): at most 25 h (the longest session, an exec host's 24 h, plus its 300 s)
(( 10#$BOUND <= 90000 )) || refuse "BOUND_S must be at most 90000"
[[ ${SUDO_UID:-} =~ ^[1-9][0-9]{0,9}$ && ${SUDO_GID:-} =~ ^[0-9]{1,10}$ ]] || refuse "no unprivileged SUDO_UID"
[ "$(stat -c %u "/proc/$RUNSH" 2>/dev/null)" = "$SUDO_UID" ] || refuse "pid $RUNSH is not a process of uid $SUDO_UID"
STATE=$(head -n 1 /etc/frostline/state 2>/dev/null)
[[ $STATE == /?* && $(readlink -f -- "$STATE") == "$STATE" ]] || refuse "no canonical state root in /etc/frostline/state"
REL=${OUT#"$STATE/runs/"}
[[ $OUT == "$STATE/runs/"* && $REL =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,200}/sigtrace\.txt$ ]] || refuse "OUT must be STATE/runs/<run>/sigtrace.txt"
RUNDIR=${OUT%/sigtrace.txt}
[[ ! -L $RUNDIR && -d $RUNDIR && $(readlink -f -- "$RUNDIR") == "$RUNDIR" && $(stat -c %u -- "$RUNDIR") == "$SUDO_UID" ]] ||
  refuse "$RUNDIR is not a run folder owned by uid $SUDO_UID"
HERE=$(dirname "$(readlink -f "$0")")
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT
mkfifo -m 0600 "$T/out" || exit 1
# the writer: the caller's own uid and groups, no new privileges, at most 2 MB
setpriv --reuid="$SUDO_UID" --regid="$SUDO_GID" --clear-groups --no-new-privs -- \
  /bin/sh -c 'exec head -c 2000000 > "$1"' sigtrace-writer "$OUT" < "$T/out" &
W=$!
bpftrace -q "$HERE/sigkill.bt" > "$T/out" 2>&1 &
BT=$!
end=$((SECONDS + 10#$BOUND))
while [ "$SECONDS" -lt "$end" ] && kill -0 "$RUNSH" 2>/dev/null && kill -0 "$BT" 2>/dev/null && kill -0 "$W" 2>/dev/null; do
  sleep 2
done
kill -INT "$BT" 2>/dev/null; sleep 1; kill -KILL "$BT" 2>/dev/null; wait "$BT" 2>/dev/null
wait "$W" 2>/dev/null; true
