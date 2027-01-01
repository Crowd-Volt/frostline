#!/bin/bash
# One fully instrumented Frostline launch: fresh DNS-SD build,
# monitor+perf, launcher, bounded stop. Args: RUNDIR BOUND [CACHE]
# frostline-canon3 (main lab) variant of run.sh: the launcher reads the core record, runner and runtime
# additions from the canon3 recipe ($RECIPE, verified against $RECIPE_SHA). APP_SECONDS (600|1380),
# CANON3_VARIANT and CANON3_CENSUS come from the caller (frostline_core).
set -u
RUN="$1"; BOUND="${2:-600}"; CACHE="${3:-off}"
OVERLAY=()
if [ -n "${4:-}" ]; then
  OVERLAY=(--dev-overlay-source="$4")
  unset FROSTLINE_APP_DATA_STORE FROSTLINE_GEO_CACHE_DIR FROSTLINE_DEVICE_DATA
fi
: "${RECIPE:?RECIPE must name the canon3 recipe}"; : "${RECIPE_SHA:?RECIPE_SHA must name its digest}"
# canon4.10 H13: installed mode (FROSTLINE_HOME = the kit, FROSTLINE_STATE = writable state, FROSTLINE_CACHE = setup cache)
R="${FROSTLINE_STATE:-/run/ios-linux-lab-1000}"
if [ -n "${FROSTLINE_HOME:-}" ]; then
  STACK="$FROSTLINE_HOME/stack"; cd "$R" || exit 2
  DNS_BUILD_PY="$FROSTLINE_HOME/frostline/runtime/arm-dnssd/build.py"
  DNS_ARCHIVE="${FROSTLINE_CACHE:-$R/cache}/upstream/mDNSResponder-641cdf73ef46e1824895cbc44ad8ac7647da2479.tar.gz"
  export ARM_RUNTIME_OUTPUT_ROOT="$R"
else
  STACK=/run/ios-linux-lab-1000/frostline-canon3/stack; cd "$R/fastloop-speed" || exit 2
  DNS_BUILD_PY="$R/tool/fastloop-app5-taskBfix/runtime-verdict10/arm-dnssd/build.py"
  DNS_ARCHIVE="$R/arm-dnssd/verdict10-fresh2/product/upstream.tar.gz"
fi
mkdir -p "$RUN"; rm -f "$RUN/timeline.jsonl" "$RUN/wrapper-phase.jsonl" "$RUN/phases.jsonl" "$RUN/prefix-storage.json" "$RUN/dns-build.exit"
read -r NS < /proc/sys/kernel/random/uuid; NS="dn-${NS:0:8}"   # 32 random bits from the kernel, without a Python (25 ms of each boot)
PREFIX="$R/$NS/p"
mkdir -m 700 "$R/$NS"; mkdir -m 700 "$PREFIX"
# Before anything is mounted on it: the supervisor records the prefix from this line, and that record is how `down` finds
# the mounts if this shell is killed.
echo "prefix=$PREFIX"
# canon4.11 (lab 4 L4-0039): a fresh private tmpfs on this launch's prefix, bounded to 1/8 of MemAvailable (>= 256 MiB), owned by
# the launching uid, nosuid,nodev; disk when the mount is refused (an installed service user has no mount right) or
# FROSTLINE_PREFIX_TMPFS=off. Receipt checks, fingerprints, resource-view after() checks and Landlock are unchanged; the prefix
# disappears at unmount (no per-launch disk growth). STOPGAP (lab 4's label): this shell owns the mount lifecycle and SIGKILL
# skips its EXIT trap; removal plan: the launch unit's private mount namespace or the supervisor owns the mount.
PREFIX_TMPFS=0
# canon4.11: an installed kit mounts through its path-checked helper (it asks the namespace service); the lab keeps sudo -n mount/umount
if [ -n "${FROSTLINE_HOME:-}" ]; then
  # the kit's Go helper asks for it without a Python of its own; a kit without one, or with one this box does not run, asks as before
  mnt(){
    local rc=127
    if [ -x "$FROSTLINE_HOME/stack/tools/frostline-resident" ]; then rc=0; "$FROSTLINE_HOME/stack/tools/frostline-resident" mount "$@" || rc=$?; fi
    case $rc in 126|127) /usr/bin/python3 -B "$FROSTLINE_HOME/stack/tools/frostline_mount.py" "$@" ;; *) return "$rc" ;; esac
  }
  do_tmpfs(){ mnt tmpfs "$PREFIX" "$PREFIX_BYTES" 2>/dev/null; }
  do_umount(){ mnt umount "$1" 2>/dev/null; }
else
  do_tmpfs(){ sudo -n mount -t tmpfs -o "size=$PREFIX_BYTES,mode=0700,uid=$(id -u),gid=$(id -g),nosuid,nodev" tmpfs "$PREFIX" 2>/dev/null; }
  do_umount(){ sudo -n umount -l -- "$1"; }
fi
# lab 3 v163: the app run's host-owned control folder R/control/<run name>/ (run.py makes it, mode 0700; no guest write root
# contains it). The teardown marker and the final-save marker live there, never in the prefix, which the device can write.
# The app run is named by this launch's controller (app.stdout's first line; no launch grants it). The controller is this
# launch's own: launch.py names it R/controller-runs/app-h85-I-<unit suffix> from FROSTLINE_LAUNCH_UNIT (launch_names), so
# no record names another run's. #2631: launch.stdout and app.stdout are host records, read defensively: only when a regular
# file and not a link, at most 64 KiB within 2 s (a FIFO or a link swapped in after the check cannot hang teardown).
fl_guest_read(){ [ -f "$1" ] && [ ! -L "$1" ] && timeout -k 1 2 head -c 65536 -- "$1" 2>/dev/null; }
control_dir(){
  local ctl app name u=${FROSTLINE_LAUNCH_UNIT:-}
  [[ "$u" =~ ^ios-linux-app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$ ]] || return 1
  ctl="$R/controller-runs/app-h85-I-${u#ios-linux-app-h85-I-}"
  [ -d "$R/controller-runs" ] && [ ! -L "$R/controller-runs" ] && [ -d "$ctl" ] && [ ! -L "$ctl" ] || return 1
  app=$(fl_guest_read "$ctl/app.stdout" | head -n 1)
  name=${app##*/}
  [[ "$name" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$ ]] || return 1
  [ -d "$R/control/$name" ] && [ ! -L "$R/control/$name" ] || return 1
  printf '%s\n' "$R/control/$name"
}
# a launch without saved data kept geod's and trustd's caches in a throwaway folder of its own control folder (launch.py
# geo_cache_flags): it goes when the launch ends, a real folder only (rm does not follow a link inside it)
drop_launch_geo_cache(){
  local ctl
  ctl=$(control_dir) || return 0
  if [ -d "$ctl/geo-cache" ] && [ ! -L "$ctl/geo-cache" ]; then rm -rf -- "$ctl/geo-cache"; fi
}
cleanup_launch_storage(){
  type stop_front >/dev/null 2>&1 && stop_front
  # lab 4 L4-0052/0053 STOPGAP: the read-only generation view the runner bind-mounted at the prefix (exact path only);
  # removal: the launch unit's mount namespace owns prefix mounts
  if mountpoint -q -- "$PREFIX/runtime-resources" 2>/dev/null; then do_umount "$PREFIX/runtime-resources"; fi
  # canon4.25 goal 1: the application home becomes the app's saved data on this device (frostline up passes the store; the runner
  # wrote .frostline-appdata.json when it restored the last save). Before the prefix goes, after the launch's processes stopped.
  if [ -n "${FROSTLINE_APP_DATA_STORE:-}" ] && [ -f "$PREFIX/.frostline-appdata.json" ]; then
    SAVE_CTL=$(control_dir) || SAVE_CTL=""
    python3 -B "$STACK/tools/appdata.py" save "$PREFIX" "$FROSTLINE_APP_DATA_STORE" ${SAVE_CTL:+--control "$SAVE_CTL"} \
      > "$RUN/appdata-save.json" 2>&1 || true
  fi
  drop_launch_geo_cache
  if [ "$PREFIX_TMPFS" = 1 ]; then do_umount "$PREFIX"; fi
  # what the host showed the device's tree of frostline-apps and appdata (launch.py tree_grant, a claim): before the prune
  # (a device's saved data is shown one store, its lock and the device's caches inside a plain folder per device)
  for shown in "$R/$NS"/v/apps/* "$R/$NS"/v/appdata/*/* "$R/$NS"/v/appdata/*/.[!.]*; do
    if mountpoint -q -- "$shown" 2>/dev/null; then do_umount "$shown"; fi
  done
  # lab 4 L4-0095 (canon4.12 r18; replaces r16's block, same order): remove this launch's namespace and DNS-SD build output.
  # nsprune.py refuses while anything is mounted below them, a process names them in argv or has its cwd/root inside;
  # frostline up prunes those later (stale, 30 min).
  FROSTLINE_STATE="$R" python3 -B "$STACK/tools/nsprune.py" own "$R/$NS" ${BUILD_OUT:+"$BUILD_OUT"} > "$RUN/ns-prune.json" 2>&1 || true
}
trap cleanup_launch_storage EXIT
PREFIX_BYTES=$(awk '/MemAvailable:/ {printf "%.0f", $2 * 1024 / 8}' /proc/meminfo)
mount_prefix(){
  if [ "${FROSTLINE_PREFIX_TMPFS:-auto}" != off ] && [ "${PREFIX_BYTES:-0}" -ge 268435456 ]; then
    if do_tmpfs; then PREFIX_TMPFS=1; fi
  fi
}
BUILD_OUT="$R/arm-dnssd/task7-$NS"
phase(){ printf '{"phase":"%s","t":%s}\n' "$1" "$(date +%s.%N)" >> "$RUN/phases.jsonl"; }
BUILD_RECORD="$BUILD_OUT/product/build.json"
# An installed kit's launcher starts beside the DNS-SD build, which it needs only when it has its command line together (45 ms of each
# boot): it waits for dns-build.exit itself. The lab's launcher takes the record's digest as an argument, and its fixture starts a front first.
BESIDE=0; [ -n "${FROSTLINE_HOME:-}" ] && [ -z "${FROSTLINE_FIXTURE:-}" ] && [ "${FROSTLINE_DNSSD_REUSE:-on}" != off ] && BESIDE=1
# the build's end: its record and digest are named, and only then is its exit written. The supervisor looks into the prefix from that
# line on, so the prefix has its file system before it
build_ended(){
  if [ "$1" = 0 ]; then
    for _ in {1..3000}; do [ -s "$RUN/prefix-storage.json" ] && break; sleep 0.01; done
    BUILD_SHA=$(sha256sum "$BUILD_RECORD" | awk '{print $1}')
    phase dns-build-done
    echo "prefix=$PREFIX build_sha=$BUILD_SHA"
  fi
  echo "$1" > "$RUN/dns-build.exit"
}
build_failed(){ [ "$(cat "$RUN/dns-build.exit" 2>/dev/null)" != 0 ] && { echo "DNS build failed"; tail -5 "$RUN/dns-build.stderr"; }; }

# Preflight: a private DNS-SD daemon still holding host UDP/5353 would make this fresh build refuse to start.
# canon4.1 H03: this run never kills another run's processes; the previous run's own cleanup (below) stops its
# daemon by its private paths. Wait for that, else report the holder and refuse.
# lab 4 L4-0097: a device launch (FROSTLINE_DEVICE) shares the host with other devices' DNS-SD daemons, which hold UDP/5353
# with SO_REUSEPORT for their whole session; serve.py refuses only a listener that is not a Frostline mdnsd. The solo
# path keeps this wait unchanged.
# canon4.15: FROSTLINE_SHARE_5353 (set by frostline up while the background shared-cache build is live) = the device rule
if [ -z "${FROSTLINE_DEVICE:-}${FROSTLINE_SHARE_5353:-}" ]; then
# canon4.23: only this uid's listeners count (the previous run's daemon); another uid's Frostline mdnsd (the installed
# route's service user, or the lab user) shares the port (SO_REUSEADDR), and serve.py refuses anything that is not one.
held5353(){ awk -v u="$(id -u)" 'FNR > 1 { n = split($2, a, ":"); if (a[n] == "14E9" && $8 == u) f = 1 } END { exit !f }' /proc/net/udp /proc/net/udp6 2>/dev/null; }
for i in $(seq 1 30); do
  held5353 || break
  sleep 1
done
if held5353; then echo "UDP/5353 still held by this user:"; ss -lunp 2>/dev/null | grep ':5353 '; exit 6; fi
fi

# canon4.6 H08: the DNS-SD build runs while the front starts and the precheck runs (it only needs PREFIX); the launcher
# waits for it where it needs it. Beside it the prefix gets its file system: a template takes nothing of the prefix but its name (60 ms of each boot).
# canon4.11 H13 (fresh-VM K2): helper steps (DNS-SD build and daemon) run on the host app set, never a literal list
export FROSTLINE_APP_CPUS="${FROSTLINE_APP_CPUS:-$(python3 -B "$STACK/tools/frostline_config.py" --app-cpus "${CANON3_VARIANT:-}")}"
phase dns-build-start
# canon4.11 (lab 4 L4-0054): one DNS-SD template build per input generation in the protected state root, relocated to
# this prefix (same-length path substitution, counts checked); FROSTLINE_DNSSD_REUSE=off = the per-launch build.
# STOPGAP: binary relocation; removal: mDNSResponder takes its socket/PID paths at run time.
if [ "${FROSTLINE_DNSSD_REUSE:-on}" != off ]; then
  # lab 3 0223: an installed kit's prebuilt template (kit_native_prebuilt.py) is used first: no compiler on the user's box
  KITDNS=(); [ -n "${FROSTLINE_HOME:-}" ] && [ -d "$FROSTLINE_HOME/prebuilt-dnssd" ] && KITDNS=(--kit-store "$FROSTLINE_HOME/prebuilt-dnssd")
  DNS_STATE="${FROSTLINE_STATE_DIR:-$R/frostline-state}"
  if [ "${#OVERLAY[@]}" -ne 0 ]; then DNS_STATE="$RUN/dns-state"; fi
  ( python3 -B "$STACK/tools/dnssd_reuse.py" --build-py "$DNS_BUILD_PY" \
        --archive "$DNS_ARCHIVE" --out "$BUILD_OUT/product" --prefix "$PREFIX" \
        --state "$DNS_STATE" "${KITDNS[@]}" \
        > "$RUN/dns-build.stdout" 2> "$RUN/dns-build.stderr"; build_ended $? ) &
else
mount_prefix   # this build looks into the prefix
( python3 -B "$DNS_BUILD_PY" \
      --out "$BUILD_OUT/product" --prefix "$PREFIX" \
      --archive "$DNS_ARCHIVE" \
      > "$RUN/dns-build.stdout" 2> "$RUN/dns-build.stderr"; build_ended $? ) &
fi
DPID=$!
[ "${FROSTLINE_DNSSD_REUSE:-on}" = off ] || mount_prefix
printf '{"prefix_tmpfs":%s,"limit_bytes":%s}\n' "$PREFIX_TMPFS" "${PREFIX_BYTES:-0}" > "$RUN/prefix-storage.json"

# The supervisor names the launch unit before it starts this shell; a bare run.sh (the harness) names it here, so
# that the launcher uses the same name the stop below ends, before the monitor starts, which follows that unit alone,
# and before the fixture's front starts, which admits that unit's device and no other.
if [ -z "${FROSTLINE_LAUNCH_UNIT:-}" ]; then
  FROSTLINE_LAUNCH_UNIT=$(PYTHONPATH="$STACK/tools" python3 -B -c 'import frostline_unit as u; print(u.new_name())') || exit 3
  export FROSTLINE_LAUNCH_UNIT
fi
APPARGS=()
stop_front(){ :; }
if [ -n "${APP_DIR:-}" ]; then APPARGS=(--app-directory "$APP_DIR" --app-receipt-sha256 "$APP_RECEIPT_SHA"); fi
# canon4.9 H11 frostline test: the XCTest run config (launch.py --xct)
if [ -n "${XCT_CONFIG:-}" ]; then APPARGS+=(--xct "$XCT_CONFIG"); fi
if [ -n "${FROSTLINE_FIXTURE:-}" ]; then
  # the lab harness's app fixture (source tree only): it starts its own front and adds its launch arguments
  source "$STACK/harness/dev-launch-support.sh" || exit $?
else
  echo '{"front":false}' > "$RUN/readiness.json"
  phase precheck-done
fi
BUILD_ARG=(--build-ended "$RUN/dns-build.exit")
if [ "$BESIDE" = 0 ]; then
  wait "$DPID"
  if build_failed; then exit 3; fi
  BUILD_ARG=(--build-sha256 "$(sha256sum "$BUILD_RECORD" | awk '{print $1}')")
fi
# the route the controller readers take (frostline_launch._lab_route): an installed kit names both, the lab route neither
echo "frostline_state=${FROSTLINE_STATE:-unset} frostline_home=${FROSTLINE_HOME:-unset}"

# canon4.2 H04: the canon copy of lab 2's frame monitor (402x874 frames)
# canon4.19 r1: launch.stdout exists before the monitor starts, so the monitor waits for THIS launch's own run (launch.stdout ->
# controller -> app.stdout) and never adopts the newest run of another launch (the background cache build) in the gap
: > "$RUN/launch.stdout"
# `up --queue` (ARBITER.md "The queue"): the launch may first wait in line for a team box's device slot, up to FROSTLINE_ADMIT_QUEUE
# seconds, so the monitor's backstop grows by as much (the session's own bound counts from the grant: frostline_core)
case "${FROSTLINE_ADMIT_QUEUE:-}" in [0-9]|[0-9][0-9]|[0-9][0-9][0-9]|[0-9][0-9][0-9][0-9]) QUEUE_S=$((10#$FROSTLINE_ADMIT_QUEUE)) ;; *) QUEUE_S=0 ;; esac
[ "$QUEUE_S" -le 1800 ] || QUEUE_S=0
python3 -B "$STACK/tools/monitor.py" "$PREFIX" "$RUN" "$(awk -v b="$BOUND" -v q="$QUEUE_S" 'BEGIN { print b + q }')" > "$RUN/monitor.stdout" 2> "$RUN/monitor.stderr" &
MPID=$!
# The launch begins beside the monitor, which looks at processes younger than its YOUNG_S and reads what the device says from its first byte:
# the first process of a device comes a second later. (canon4.6 H08 waited for the monitor's first row, 55 ms of each boot.)
phase launch-start
EXTRA=""
[ "$CACHE" = "on" ] && EXTRA="--cache"
CENSUS=""; [ "${CANON3_CENSUS:-0}" = 1 ] && CENSUS="--census"
python3 -B "$STACK/runner/launch_main.py" --build-record "$BUILD_RECORD" "${BUILD_ARG[@]}" \
    --recipe "$RECIPE" --recipe-sha256 "$RECIPE_SHA" --variant "${CANON3_VARIANT:-}" --app-seconds "${APP_SECONDS:-600}" $CENSUS \
    "${APPARGS[@]}" "${OVERLAY[@]}" --log "$RUN/wrapper-phase.jsonl" $EXTRA > "$RUN/launch.stdout" 2> "$RUN/launch.stderr"
WEXIT=$?
echo "wrapper-exit=$WEXIT"
# canon4.9 H11: a failed launch (launch.py refused or crashed) ends the run now instead of at the monitor bound
[ "$WEXIT" != 0 ] && kill "$MPID" 2>/dev/null
wait "$DPID"   # also when the launcher refused before it needed the build, whose output goes with this launch
if build_failed; then kill "$MPID" 2>/dev/null; wait "$MPID"; exit 3; fi
phase launch-returned
wait "$MPID"
echo "monitor-exit=$?"
# the launcher returns once the app unit is started; the app uses the front until the monitor bound ends
stop_front

# Stop the instrumented run (measurement already captured). Every device process of this launch is in its launch unit, whose name
# the supervisor recorded before this shell started (FROSTLINE_LAUNCH_UNIT): the unit is ended by its cgroup, nothing is
# searched for by argv or name.
UNIT="${FROSTLINE_LAUNCH_UNIT:-}"
# canon4.9 H11 + P81: tell the runner this is a teardown, so it skips its 60 s wait for a relaunch request, and the periodic
# app-data saves stop (lab 3 v163: in the run's host-owned control folder, not the prefix)
# Standby restore and bind take the same control-directory lock.
TEARDOWN_CTL=$(control_dir) && (
  flock -x 9 && : > "$TEARDOWN_CTL/teardown"
) 9< "$TEARDOWN_CTL" 2>/dev/null || true
# A device that stands still (it sleeps between calls, or somebody paused it) runs again first: a frozen cfprefsd does not write what
# the app set last and a frozen runner does not answer, so each stop waited out both (3 s and 1 s below) and lost those settings. The
# marker above comes first: the core puts no device to sleep that has it. A thaw of a unit that runs changes nothing.
[ -n "$UNIT" ] && timeout -k 1 10 systemctl --user thaw "$UNIT.service" 2>/dev/null || true
# lab 3 v193 (Wave 2C): a warm-pool standby boots with no app-data store; the runner names the claimed app's own store in
# CONTROL/claim-appdata.json (host-owned) when `up --warm` claims it. Taken only when this launch had no store and only
# when it is $R/appdata/<device>/<bundle id> (no link), so the save below and the cfprefsd flush follow the claimed app.
if [ -z "${FROSTLINE_APP_DATA_STORE:-}" ] && [ -n "${TEARDOWN_CTL:-}" ] && [ -f "$TEARDOWN_CTL/claim-appdata.json" ] && [ ! -L "$TEARDOWN_CTL/claim-appdata.json" ]; then
  CLAIM_STORE=$(python3 -B -I - "$TEARDOWN_CTL/claim-appdata.json" "$R" <<'PY' 2>/dev/null
import json, os, sys
d = json.load(open(sys.argv[1]))
store, bid, base = d.get('store') or '', d.get('bundle_id') or '', os.path.realpath(os.path.join(sys.argv[2], 'appdata'))
parent = os.path.dirname(store)
ok = (bid and os.path.basename(store) == bid and os.path.realpath(os.path.dirname(parent)) == base
      and not os.path.islink(parent) and not os.path.islink(store))
print(store if ok else '')
PY
)
  [ -n "$CLAIM_STORE" ] && export FROSTLINE_APP_DATA_STORE="$CLAIM_STORE" && echo "claim app data store: $CLAIM_STORE"
fi
# bet2 (the core's prepared devices, lifecycle prepared.go): a session a swap moved names its teardown save in CONTROL/swap-appdata.json (host-owned): the store
# of the device it took over ($R/appdata/<device>/<bundle id>, checked as the claim's is), or none ("") for the used session a
# prepared device replaced (its data is the seed the prepared one started from).
if [ -n "${TEARDOWN_CTL:-}" ] && [ -f "$TEARDOWN_CTL/swap-appdata.json" ] && [ ! -L "$TEARDOWN_CTL/swap-appdata.json" ]; then
  SWAP_STORE=$(python3 -B -I - "$TEARDOWN_CTL/swap-appdata.json" "$R" <<'PY' 2>/dev/null
import json, os, sys
d = json.load(open(sys.argv[1]))
store, base = d.get('store'), os.path.realpath(os.path.join(sys.argv[2], 'appdata'))
if store == '':
    print('-')
elif isinstance(store, str):
    parent = os.path.dirname(store)
    ok = (os.path.realpath(os.path.dirname(parent)) == base and not os.path.islink(parent) and not os.path.islink(store))
    print(store if ok else '')
PY
)
  case "$SWAP_STORE" in
    -) unset FROSTLINE_APP_DATA_STORE; echo "swap: no app data save (a prepared device took this device over)" ;;
    "") ;;
    *) export FROSTLINE_APP_DATA_STORE="$SWAP_STORE"; echo "swap app data store: $SWAP_STORE" ;;
  esac
fi
# cfprefsd writes changed preferences only on its 10 s tick, so a value set shortly before down was lost to the kill below. The
# core asks this device's cfprefsd to write now (runtime/linux-uikit-mark/cfprefs_flush.h) and waits for its answer, at most 3 s;
# the app data save then sees the values. The line it prints says what happened. A source tree has no core and flushes nothing.
if [ -n "${FROSTLINE_APP_DATA_STORE:-}" ] && [ "${FROSTLINE_CFPREFS_FLUSH:-on}" != off ] && [ -n "${FROSTLINE_HOME:-}" ]; then
  "$FROSTLINE_HOME/libexec/frostline-core" flush-prefs "$R" "$PREFIX" 2>&1 | tail -3
fi
# root 12-13: before the kill, the runner is asked (SIGTERM, its pid checked against the unit's cgroup) to write
# CONTROL/ended; the status says why: expired (the monitor's --minutes bound), stopped (down: the monitor was signalled), ended
case $([ -f "$RUN/timeline.jsonl" ] && [ ! -L "$RUN/timeline.jsonl" ] && timeout -k 1 2 tail -c 8192 -- "$RUN/timeline.jsonl" 2>/dev/null \
       | grep -o '"event": "monitor-end"[^}]*' | tail -n 1) in
  *'"reason": "bound"'*) ENDING=expired ;; *'"reason": "terminated"'*) ENDING=stopped ;; *) ENDING=ended ;;
esac
[ -n "$UNIT" ] && python3 -B "$STACK/tools/frostline_unit.py" stop "$UNIT" ${TEARDOWN_CTL:+"$TEARDOWN_CTL" "$ENDING"} 2>&1 | tail -3
# canon4.10 (lab 4 gap 11): the lab launcher's read-only observers for THIS launch (unit names derived from the paths it
# printed) end with the launch instead of at their own 680/690 s bound. Exact unit names only: the folder's last name must be
# [A-Za-z0-9_.-] (systemctl takes a name with *, ? or [ as a pattern over all of the account's units), given in full with .service.
for o in $(fl_guest_read "$RUN/launch.stdout" | awk '$1=="OBSERVER"||$1=="OWNED_PORTRAIT_FRAME_OBSERVER"{n=$2; sub(/\/+$/, "", n); sub(/.*\//, "", n); if (n ~ /^[A-Za-z0-9_.-]+$/) print ($1=="OBSERVER" ? "ios-linux-obs-" : "ios-linux-opobs85-") n ".service"}' 2>/dev/null); do
  systemctl --user stop "$o" 2>/dev/null || true
done
phase cleanup-done
echo "--- leftover processes"
[ -n "$UNIT" ] && python3 -B "$STACK/tools/frostline_unit.py" list "$UNIT"; true
echo "prefix=$PREFIX"
