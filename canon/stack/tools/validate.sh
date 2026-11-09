#!/bin/bash
# frostline-canon3 lab validation wrapper (not part of the canonical launch): SIGKILL/SIGPIPE/SIGABRT attribution
# (bpftrace sigkill.bt, timeout- and 5 MB-capped) and a process-tree watch (pswatch.sh, 5 MB cap) around one
# launch.sh run, all in the background.   validate.sh <N> [flow|session] [VARIANT] [CENSUS]
set -u
C=/run/ios-linux-lab-1000/frostline-canon3/stack
N="$1"; MODE="${2:-flow}"; VARIANT="${3:-}"; CENSUS="${4:-1}"
mkdir -p "$C/runs"
if pgrep -x mldr >/dev/null || pgrep -x DisplayHost >/dev/null || pgrep -f '[f]rostline-canon3/stack/runner/drive.py' >/dev/null; then echo busy; exit 3; fi
avail=$(df --output=avail -BG / | tail -1 | tr -dc 0-9); [ "$avail" -gt 50 ] || { echo "disk ${avail}G"; exit 4; }
CAP=$([ "$MODE" = session ] && echo 2100 || echo 1100)
cd "$C/tools"
setsid nohup bash -c "sudo -n timeout $CAP bpftrace -q sigkill.bt 2>&1 | head -c 5000000 > $C/runs/c4.11-$N.sigkill.txt" >/dev/null 2>&1 < /dev/null &
for i in $(seq 1 40); do pgrep -x bpftrace >/dev/null && sleep 3 && break; sleep 0.5; done
setsid nohup "$C/launch.sh" "$N" "$MODE" "$VARIANT" "$CENSUS" > "$C/runs/c4.11-$N.out" 2>&1 < /dev/null &
DP=$!
setsid nohup "$C/tools/pswatch.sh" $DP "$C/runs/c4.11-$N.ps.txt" >/dev/null 2>&1 < /dev/null &
echo "started c4.11-$N pid=$DP mode=$MODE variant=${VARIANT:--} census=$CENSUS"
