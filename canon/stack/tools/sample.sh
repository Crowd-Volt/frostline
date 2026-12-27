#!/bin/bash
# frostline-canon3 sampler: sample.sh PREFIX OUT [PERIOD=15]. Read-only /proc, one JSON line per period:
# darlingserver fds / memfd / darling-memory-entry memfds / RSS, app Linux threads, app total and main-thread CPU
# ticks (main thread = the app's thread group leader), trustd/securityd CPU ticks. Stops when the run's
# darlingserver is gone (after it was seen) or after 60 s without one. Capped at 2 MB.
# While the server and the app ask for under a hundredth of a processor each look waits one PERIOD longer, four at the most.
# It runs beside every device for as long as the device lives, so a look starts three programs (readlink, df, sleep) and reads the rest itself.
shopt -s nullglob
P="$1"; OUT="$2"; PERIOD="${3:-15}"; SEEN=0 LOOKS=0 WAIT=$PERIOD USED=
printf -v T0 '%(%s)T' -1
SIZE=$(stat -c %s "$OUT" 2>/dev/null || echo 0)
# written to before each look at the app's receipt: a receipt older than it was there at that look
MARK=
{ exec 9> "$OUT.mark"; } 2>/dev/null && { MARK=/dev/fd/9; rm -f -- "$OUT.mark"; }
# REPLY: the processor ticks of a stat file, null when it cannot be read
ticks(){
  local line
  local -a fields
  REPLY=null
  { IFS= read -r line < "$1"; } 2>/dev/null || return 0
  read -r -a fields <<< "${line##*) }"
  REPLY=$((fields[11] + fields[12]))
}

APPM="${APP_MATCH:-DemoAppDev.app/DemoAppDev}"
has(){
  local arg
  local -a args
  [ -n "$1" ] || return 1
  { mapfile -d '' args < "/proc/$1/cmdline"; } 2>/dev/null || return 1
  for arg in "${args[@]}"; do [[ "$arg" == *"$2"* ]] && return 0; done
  return 1
}

proc_start(){
  local line
  local -a fields
  [[ "$1" =~ ^[1-9][0-9]*$ ]] || return 1
  { IFS= read -r line < "/proc/$1/stat"; } 2>/dev/null || return 1
  # Field 2 (comm) may contain spaces and closing parentheses.
  read -r -a fields <<< "${line##*) }"
  [[ ${fields[0]} != [ZX] && ${fields[19]} =~ ^[0-9]+$ ]] || return 1
  REPLY=${fields[19]}
}

device_cgroup(){
  local row
  while IFS= read -r row; do
    case "$row" in
      (0::*ios-linux-app-h85-*.service) REPLY=${row#0::}; return 0 ;;
    esac
  done < "/proc/$1/cgroup" 2>/dev/null
  return 1
}

find_ds(){
  local p
  for p in $(pgrep -x darlingserver); do
    if has "$p" "$P" && proc_start "$p"; then
      DS=$p DS_START=$REPLY
      return
    fi
  done
  DS= DS_START=
}

read_app_pid(){
  python3 -I -S - "$P" <<'PYTHON'
import os
import re
import stat
import sys

# Pin and inspect the receipt before opening it for data. A concurrent rename
# cannot redirect the read to a link, FIFO, or device.
directory = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
try:
    prefix = os.open(sys.argv[1], directory)
    frames = os.open("frames", directory, dir_fd=prefix)
    receipt = os.open("client-pid.txt", os.O_PATH | os.O_NOFOLLOW, dir_fd=frames)
    if not stat.S_ISREG(os.fstat(receipt).st_mode):
        sys.exit(1)
    with open(f"/proc/self/fd/{receipt}", "rb", buffering=0) as stream:
        pid = stream.read(32)
    if not re.fullmatch(rb"[1-9][0-9]{0,9}\n?", pid):
        sys.exit(1)
    print(int(pid))
except OSError:
    sys.exit(1)
PYTHON
}

app_identity(){
  local pid=$1 started arg
  proc_start "$pid" || return 1
  started=$REPLY
  if [[ -n "$DEVICE_CGROUP" ]]; then
    device_cgroup "$pid" && [[ "$REPLY" == "$DEVICE_CGROUP" ]] || return 1
  else
    # Standalone launches have no dedicated unit. Require an exact prefix.
    grep -qzFx -- "__mldr_vchroot=$P" "/proc/$pid/environ" 2>/dev/null || return 1
  fi
  {
    IFS= read -r -d '' arg
    if [[ "$arg" != "$APPM" && "$arg" != */"$APPM" ]]; then
      IFS= read -r -d '' arg || return 1
      [[ "$arg" == "$APPM" || "$arg" == */"$APPM" ]] || return 1
    fi
  } < "/proc/$pid/cmdline" 2>/dev/null || return 1
  proc_start "$pid" && [[ "$REPLY" == "$started" ]]
}

select_app(){
  local pid
  if [[ -z "$DS" ]]; then
    APP= APP_START=
    return
  fi
  # The receipt is read again when it may have changed since the last look, when the app that it named is gone, and at every twentieth look.
  if [[ -n "$APP" && -z "$FROSTLINE_SAMPLE_RESCAN" && "$MARK" -nt "$P/frames/client-pid.txt" ]] && ((LOOKS % 20)) &&
     app_identity "$APP" && [[ "$REPLY" == "$APP_START" ]]; then
    return
  fi
  [[ -z "$MARK" ]] || printf . >&9
  if pid=$(read_app_pid) && app_identity "$pid"; then
    APP=$pid APP_START=$REPLY
    return
  fi
  if [[ -z "$FROSTLINE_SAMPLE_RESCAN" ]] && app_identity "$APP" && [[ "$REPLY" == "$APP_START" ]]; then
    return
  fi
  APP= APP_START=
  [[ -n "$DEVICE_CGROUP" ]] || return 0
  while IFS= read -r pid; do
    if app_identity "$pid"; then
      APP=$pid APP_START=$REPLY
      return
    fi
  done < "/sys/fs/cgroup$DEVICE_CGROUP/cgroup.procs" 2>/dev/null
}

select_daemon(){
  local pid=$1 started=$2 name=$3 match="$P/runtime-resources/usr/libexec/$3"
  SELECTED=
  if [[ -z "$FROSTLINE_SAMPLE_RESCAN" ]] && proc_start "$pid" && [[ "$REPLY" == "$started" ]] && has "$pid" "$match"; then
    SELECTED=$pid
    return
  fi
  if [[ -n "$DEVICE_CGROUP" ]]; then
    while IFS= read -r pid; do
      if has "$pid" "$match" && proc_start "$pid"; then
        SELECTED=$pid
        return
      fi
    done < "/sys/fs/cgroup$DEVICE_CGROUP/cgroup.procs" 2>/dev/null
  else
    for pid in $(ps -C "mldr,mldr32,$name" -o pid=); do
      if has "$pid" "$match" && proc_start "$pid"; then
        SELECTED=$pid
        return
      fi
    done
  fi
}

DS= DS_START= APP= APP_START= TD= TD_START= SD= SD_START=
while [ "$SIZE" -lt 2000000 ]; do
  LOOKS=$((LOOKS + 1))
  if [[ -n "$FROSTLINE_SAMPLE_RESCAN" ]] || ! proc_start "$DS" || [[ "$REPLY" != "$DS_START" ]] || ! has "$DS" "$P"; then
    find_ds
  fi
  DEVICE_CGROUP=
  if [[ -n "$DS" ]] && device_cgroup "$DS"; then DEVICE_CGROUP=$REPLY; fi
  select_app
  if [[ -n "$DS" ]]; then
    select_daemon "$TD" "$TD_START" trustd
    TD=$SELECTED TD_START=$REPLY
    select_daemon "$SD" "$SD_START" securityd
    SD=$SELECTED SD_START=$REPLY
  fi
  printf -v NOW '%(%s)T' -1
  NOW=$((NOW - T0))
  if [ -n "$DS" ]; then
    SEEN=1
    MF=0 ME=0
    LINKS=("/proc/$DS/fd/"*)
    FD=${#LINKS[@]}
    # split from a string, not read as lines: bash reads a pipe one byte a call, and those calls were two fifths of a look
    ROWS=()
    if ((FD)); then
      set -f; IFS=$'\n'
      ROWS=($(readlink -- "${LINKS[@]}" 2>/dev/null))
      set +f; unset IFS
    fi
    for ROW in "${ROWS[@]}"; do
      [[ "$ROW" == *memfd* ]] || continue
      MF=$((MF + 1))
      [[ "$ROW" != *memfd:darling-memory-entry* ]] || ME=$((ME + 1))
    done
    RSS=null
    while read -r KEY VALUE _; do
      if [[ "$KEY" == VmRSS: ]]; then RSS=$VALUE; break; fi
    done 2>/dev/null < "/proc/$DS/status"
    TH=null; ACPU=null; MCPU=null
    if [ -n "$APP" ]; then
      ROWS=("/proc/$APP/task/"*)
      TH=${#ROWS[@]}
      ticks "/proc/$APP/stat"; ACPU=$REPLY
      ticks "/proc/$APP/task/$APP/stat"; MCPU=$REPLY
      if ! proc_start "$APP" || [[ "$REPLY" != "$APP_START" ]]; then
        APP= APP_START= TH=null ACPU=null MCPU=null
      fi
    fi
    { read -r _; read -r _ _ _ PFK PFP _; } <<< "$(df -Pk "$P" 2>/dev/null)"   # the device prefix's own file system (a tmpfs): free KB, used %
    PFP=${PFP%\%}
    ticks "/proc/$DS/stat"; DCPU=$REPLY
    TCPU=null; if [ -n "$TD" ]; then ticks "/proc/$TD/stat"; TCPU=$REPLY; fi
    SCPU=null; if [ -n "$SD" ]; then ticks "/proc/$SD/stat"; SCPU=$REPLY; fi
    LINE="{\"t\":$NOW,\"wall\":${EPOCHREALTIME/,/.},\"prefix_free_kb\":${PFK:-null},\"prefix_used_pct\":${PFP:-null},\"ds\":$DS,\"ds_fds\":$FD,\"ds_memfd\":$MF,\"ds_memory_entry\":$ME,\"ds_rss_kb\":$RSS,\"ds_cpu\":$DCPU,\"app\":${APP:-null},\"app_threads\":$TH,\"app_cpu\":$ACPU,\"main_cpu\":$MCPU,\"trustd_cpu\":$TCPU,\"securityd_cpu\":$SCPU}"
  else
    LINE="{\"t\":$NOW,\"ds\":null}"
  fi
  echo "$LINE" >> "$OUT"
  SIZE=$((SIZE + ${#LINE} + 1))
  if [ -z "$DS" ] && { [ $SEEN = 1 ] || [ $NOW -gt 300 ]; }; then break; fi
  # ticks are hundredths of a second, so fewer of them than the wait had seconds is less than a hundredth of a processor
  if [ -n "$DS" ] && [[ $DCPU != null && $ACPU != null ]]; then
    NOW_USED=$((DCPU + ACPU))
    if [ -n "$USED" ] && ((NOW_USED >= USED && NOW_USED - USED < WAIT)); then
      ((WAIT >= 4 * PERIOD)) || WAIT=$((WAIT + PERIOD))
    else
      WAIT=$PERIOD
    fi
    USED=$NOW_USED
  else
    WAIT=$PERIOD USED=
  fi
  sleep "$WAIT"
done
