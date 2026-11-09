#!/bin/bash
# pswatch.sh ROOTPID OUT: every 2 s, append the process tree under ROOTPID plus any process whose
# args name the lab tree (catches reparented daemons): "pid ppid nlwp cputime comm args" (<=220 chars), so the
# sender/target pids in sigkill.bt output can be named. Lab processes only; capped at 5 MB.
root=$1; out=$2
while kill -0 "$root" 2>/dev/null && [ "$(stat -c %s "$out" 2>/dev/null || echo 0)" -lt 5000000 ]; do
  { echo "@ $(date +%H:%M:%S)"
    ps -eo pid=,ppid=,nlwp=,time=,comm=,args= | awk -v r="$root" '
      { pp[$1] = $2; line[$1] = substr($0, 1, 220); if (index($0, "/run/ios-linux-lab-1000/")) lab[$1] = 1 }
      END { for (p in pp) { if (p in lab) { print line[p]; continue }
                            q = p; for (i = 0; i < 64 && q > 1; i++) { if (q == r) { print line[p]; break }; q = pp[q] } } }'
  } >> "$out"
  sleep 2
done
# the drive is over (the variant's own end-of-run SIGKILLs happen before it exits): stop the tracer
sleep 5
sudo -n pkill -INT -f '^bpftrace -q sigkill\.bt' 2>/dev/null
