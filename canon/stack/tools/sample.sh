#!/bin/bash
# frostline-canon3 sampler: sample.sh PREFIX OUT [PERIOD=15]. Read-only /proc, one JSON line per period:
# darlingserver fds / memfd / darling-memory-entry memfds / RSS, app Linux threads, app total and main-thread CPU
# ticks (main thread = the app's thread group leader), trustd/securityd CPU ticks. Stops when the run's
# darlingserver is gone (after it was seen) or after 60 s without one. Capped at 2 MB.
P="$1"; OUT="$2"; PERIOD="${3:-15}"; T0=$(date +%s); SEEN=0
ticks(){ awk '{print $14+$15}' "/proc/$1/stat" 2>/dev/null || echo null; }
while [ "$(stat -c %s "$OUT" 2>/dev/null || echo 0)" -lt 2000000 ]; do
  DS=$(for p in $(pgrep -x darlingserver); do grep -qa "$P" /proc/$p/cmdline 2>/dev/null && echo $p; done | head -1)
  APP=$(for p in $(pgrep -f "${APP_MATCH:-DemoAppDev.app/DemoAppDev}"); do echo "$(ls /proc/$p/task 2>/dev/null | wc -l) $p"; done | sort -rn | head -1 | cut -d" " -f2)
  TD=$(pgrep -f "runtime-resources/usr/libexec/trustd" | head -1); SD=$(pgrep -f "runtime-resources/usr/libexec/securityd" | head -1)
  NOW=$(( $(date +%s) - T0 ))
  if [ -n "$DS" ]; then
    SEEN=1
    FD=$(ls /proc/$DS/fd 2>/dev/null | wc -l); L=$(ls -l /proc/$DS/fd 2>/dev/null)
    MF=$(grep -c memfd <<< "$L"); ME=$(grep -c 'memfd:darling-memory-entry' <<< "$L")
    RSS=$(awk '/VmRSS/{print $2}' /proc/$DS/status 2>/dev/null)
    TH=null; ACPU=null; MCPU=null
    if [ -n "$APP" ]; then TH=$(ls /proc/$APP/task | wc -l); ACPU=$(ticks $APP); MCPU=$(awk '{print $14+$15}' /proc/$APP/task/$APP/stat 2>/dev/null || echo null); fi
    PF=$(df -Pk "$P" 2>/dev/null | awk 'NR==2{gsub("%","",$5); print $4","$5}'); PFK=${PF%%,*}; PFP=${PF##*,}   # the device prefix's own file system (a tmpfs): free KB, used %
    echo "{\"t\":$NOW,\"wall\":$(date +%s.%N),\"prefix_free_kb\":${PFK:-null},\"prefix_used_pct\":${PFP:-null},\"ds\":$DS,\"ds_fds\":$FD,\"ds_memfd\":$MF,\"ds_memory_entry\":$ME,\"ds_rss_kb\":${RSS:-null},\"ds_cpu\":$(ticks $DS),\"app\":${APP:-null},\"app_threads\":$TH,\"app_cpu\":$ACPU,\"main_cpu\":$MCPU,\"trustd_cpu\":$( [ -n "$TD" ] && ticks $TD || echo null),\"securityd_cpu\":$( [ -n "$SD" ] && ticks $SD || echo null)}" >> "$OUT"
  else
    echo "{\"t\":$NOW,\"ds\":null}" >> "$OUT"
    if [ $SEEN = 1 ] || [ $NOW -gt 300 ]; then break; fi
  fi
  sleep "$PERIOD"
done
