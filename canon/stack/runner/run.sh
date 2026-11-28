#!/bin/bash
# One fully instrumented Frostline launch: fresh DNS-SD build,
# monitor+perf, launcher, bounded stop. Args: RUNDIR BOUND [CACHE]
# frostline-canon3 (main lab) variant of run.sh: the launcher reads the core record, runner and runtime
# additions from the canon3 recipe ($RECIPE, verified against $RECIPE_SHA). APP_SECONDS (600|1380),
# CANON3_VARIANT and CANON3_CENSUS come from drive.py.
set -u
RUN="$1"; BOUND="${2:-600}"; CACHE="${3:-off}"
OVERLAY=()
if [ -n "${4:-}" ]; then
  OVERLAY=(--dev-overlay-source="$4")
  unset FROSTLINE_APP_DATA_STORE FROSTLINE_GEO_CACHE_DIR
fi
: "${RECIPE:?RECIPE must name the canon3 recipe}"; : "${RECIPE_SHA:?RECIPE_SHA must name its digest}"
# canon4.10 H13: installed mode (FROSTLINE_HOME = the kit, FROSTLINE_STATE = writable state, FROSTLINE_CACHE = setup cache)
R="${FROSTLINE_STATE:-/run/ios-linux-lab-1000}"
if [ -n "${FROSTLINE_HOME:-}" ]; then
  STACK="$FROSTLINE_HOME/stack"; cd "$R" || exit 2
  DNS_BUILD_PY="$FROSTLINE_HOME/frostline/runtime/arm-dnssd/build.py"
  DNS_ARCHIVE="${FROSTLINE_CACHE:-$R/cache}/upstream/mDNSResponder-641cdf73ef46e1824895cbc44ad8ac7647da2479.tar.gz"
  export ARM_RUNTIME_OUTPUT_ROOT="$R"
  KILLRUN="sudo -n python3 -B $STACK/tools/killrun.py --state $R"
else
  STACK=/run/ios-linux-lab-1000/frostline-canon3/stack; cd "$R/fastloop-speed" || exit 2
  DNS_BUILD_PY="$R/tool/fastloop-app5-taskBfix/runtime-verdict10/arm-dnssd/build.py"
  DNS_ARCHIVE="$R/arm-dnssd/verdict10-fresh2/product/upstream.tar.gz"
  KILLRUN="sudo -n python3 -B $STACK/tools/killrun.py"
fi
mkdir -p "$RUN"; rm -f "$RUN/timeline.jsonl" "$RUN/wrapper-phase.jsonl" "$RUN/phases.jsonl"
NS="dn-$(python3 -c 'import secrets;print(secrets.token_hex(4))')"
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
# canon4.11: an installed kit mounts through its path-checked helper (sudoers); the lab keeps sudo -n mount/umount
if [ -n "${FROSTLINE_HOME:-}" ]; then
  MNT_HELPER=(sudo -n /usr/bin/python3 -B "$FROSTLINE_HOME/stack/tools/frostline_mount.py")
  do_tmpfs(){ "${MNT_HELPER[@]}" tmpfs "$PREFIX" "$PREFIX_BYTES" 2>/dev/null; }
  do_umount(){ "${MNT_HELPER[@]}" umount "$1" 2>/dev/null; }
else
  do_tmpfs(){ sudo -n mount -t tmpfs -o "size=$PREFIX_BYTES,mode=0700,uid=$(id -u),gid=$(id -g),nosuid,nodev" tmpfs "$PREFIX" 2>/dev/null; }
  do_umount(){ sudo -n umount -l -- "$1"; }
fi
# lab 3 v163: the app run's host-owned control folder R/control/<run name>/ (run.py makes it, mode 0700; no guest write root
# contains it). The teardown marker and the final-save marker live there, never in the prefix, which the device can write.
# The app run is named by this launch's controller record (launch.stdout -> controller -> app.stdout; no launch grants it).
control_dir(){
  local ctl app name
  ctl=$(grep -o '"controller": "[^"]*"' "$RUN/launch.stdout" 2>/dev/null | tail -n 1 | sed 's/^"controller": "//; s/"$//')
  [ -n "$ctl" ] || return 1
  app=$(head -n 1 "$ctl/app.stdout" 2>/dev/null)
  name=${app##*/}
  [[ "$name" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$ ]] || return 1
  [ -d "$R/control/$name" ] && [ ! -L "$R/control/$name" ] || return 1
  printf '%s\n' "$R/control/$name"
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
  # lab 2 t154: geod's caches (GeoServices, com.apple.geod tiles) belong to the device: save them here, in the same down step,
  # because this teardown kills the runner before its own end-of-launch save (MEASURED: geo_cache_end absent from killed
  # launches). The same directory run.py's geo_cache_dir() picks; no timer in the runner. Refresh only, never into a home.
  GEO_DIR="${FROSTLINE_GEO_CACHE_DIR:-}"
  [ -z "$GEO_DIR" ] && [ -n "${FROSTLINE_APP_DATA_STORE:-}" ] && GEO_DIR="$(dirname "$FROSTLINE_APP_DATA_STORE")/.frostline-geo"
  if [ -n "$GEO_DIR" ] && [ "${FROSTLINE_GEO_DEVICE_CACHE:-}" != 0 ] && [ -n "${FROSTLINE_HOME:-}" ]; then
    python3 -B "$FROSTLINE_HOME/frostline/runtime/demoapp-launch/geo_cache.py" save "$PREFIX" "$GEO_DIR" \
      > "$RUN/geo-save.json" 2>&1 || true
  fi
  if [ "$PREFIX_TMPFS" = 1 ]; then do_umount "$PREFIX"; fi
  # lab 4 L4-0095 (canon4.12 r18; replaces r16's block, same order): remove this launch's namespace and DNS-SD build output.
  # nsprune.py refuses while anything is mounted below them, a process names them in argv or has its cwd/root inside;
  # frostline up prunes those later (stale, 30 min).
  FROSTLINE_STATE="$R" python3 -B "$STACK/tools/nsprune.py" own "$R/$NS" ${BUILD_OUT:+"$BUILD_OUT"} > "$RUN/ns-prune.json" 2>&1 || true
}
trap cleanup_launch_storage EXIT
PREFIX_BYTES=$(awk '/MemAvailable:/ {printf "%.0f", $2 * 1024 / 8}' /proc/meminfo)
if [ "${FROSTLINE_PREFIX_TMPFS:-auto}" != off ] && [ "${PREFIX_BYTES:-0}" -ge 268435456 ]; then
  if do_tmpfs; then
    PREFIX_TMPFS=1
  fi
fi
BUILD_OUT="$R/arm-dnssd/task7-$NS"
phase(){ printf '{"phase":"%s","t":%s}\n' "$1" "$(date +%s.%N)" >> "$RUN/phases.jsonl"; }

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
if held5353; then echo "UDP/5353 still held by this user:"; sudo -n ss -lunp 2>/dev/null | grep ':5353 '; exit 6; fi
fi

# canon4.6 H08: the DNS-SD build runs while the front starts and the precheck runs (it only needs PREFIX); the launch
# waits for it below.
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
        > "$RUN/dns-build.stdout" 2> "$RUN/dns-build.stderr"; echo $? > "$RUN/dns-build.exit" ) &
else
( python3 -B "$DNS_BUILD_PY" \
      --out "$BUILD_OUT/product" --prefix "$PREFIX" \
      --archive "$DNS_ARCHIVE" \
      > "$RUN/dns-build.stdout" 2> "$RUN/dns-build.stderr"; echo $? > "$RUN/dns-build.exit" ) &
fi
DPID=$!

APPARGS=()
stop_front(){ :; }
printf '{"prefix_tmpfs":%s,"limit_bytes":%s}\n' "$PREFIX_TMPFS" "${PREFIX_BYTES:-0}" > "$RUN/prefix-storage.json"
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
wait "$DPID"
if [ "$(cat "$RUN/dns-build.exit" 2>/dev/null)" != 0 ]; then echo "DNS build failed"; tail -5 "$RUN/dns-build.stderr"; exit 3; fi
phase dns-build-done
BUILD_RECORD="$BUILD_OUT/product/build.json"
BUILD_SHA=$(sha256sum "$BUILD_RECORD" | awk '{print $1}')
echo "prefix=$PREFIX build_sha=$BUILD_SHA"

# canon4.2 H04: the canon copy of lab 2's frame monitor (402x874 frames)
# canon4.19 r1: launch.stdout exists before the monitor starts, so the monitor waits for THIS launch's own run (launch.stdout ->
# controller -> app.stdout) and never adopts the newest run of another launch (the background cache build) in the gap
: > "$RUN/launch.stdout"
python3 -B "$STACK/tools/monitor.py" "$PREFIX" "$RUN" "$BOUND" > "$RUN/monitor.stdout" 2> "$RUN/monitor.stderr" &
MPID=$!
# canon4.6 H08: wait for the monitor's first row (was a fixed 1 s sleep)
for i in $(seq 1 40); do grep -q monitor-start "$RUN/timeline.jsonl" 2>/dev/null && break; sleep 0.05; done
phase launch-start
EXTRA=""
[ "$CACHE" = "on" ] && EXTRA="--cache"
CENSUS=""; [ "${CANON3_CENSUS:-0}" = 1 ] && CENSUS="--census"
python3 -B "$STACK/runner/launch.py" --build-record "$BUILD_RECORD" --build-sha256 "$BUILD_SHA" \
    --recipe "$RECIPE" --recipe-sha256 "$RECIPE_SHA" --variant "${CANON3_VARIANT:-}" --app-seconds "${APP_SECONDS:-600}" $CENSUS \
    "${APPARGS[@]}" "${OVERLAY[@]}" --log "$RUN/wrapper-phase.jsonl" $EXTRA > "$RUN/launch.stdout" 2> "$RUN/launch.stderr"
WEXIT=$?
echo "wrapper-exit=$WEXIT"
# canon4.9 H11: a failed launch (launch.py refused or crashed) ends the run now instead of at the monitor bound
[ "$WEXIT" != 0 ] && kill "$MPID" 2>/dev/null
phase launch-returned
wait "$MPID"
echo "monitor-exit=$?"
# the launcher returns once the app unit is started; the app uses the front until the monitor bound ends
stop_front

# Stop the instrumented run (measurement already captured). canon4.1 H03: only this launch's processes, selected by
# their argv tokens under this run's private paths ($PREFIX, $R/$NS, $BUILD_OUT) and their descendants
# (stack/tools/killrun.py); no pkill by name or pattern. (canon4 also stopped a fastloop "perf record" and "sleep 420"
# that canon's run.sh never starts; dropped.)
# canon4.9 H11 + P81: tell the runner this is a teardown, so it skips its 60 s wait for a relaunch request, and the periodic
# app-data saves stop (lab 3 v163: in the run's host-owned control folder, not the prefix)
# Standby restore and bind take the same control-directory lock.
TEARDOWN_CTL=$(control_dir) && (
  flock -x 9 && : > "$TEARDOWN_CTL/teardown"
) 9< "$TEARDOWN_CTL" 2>/dev/null || true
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
# canon4.25 goal 1 (lab 3 v55 L3-0308): cfprefsd writes dirty preferences only on its 10 s tick or when it gets SIGTERM
# (_CFPrefsSynchronizer synchronizeForDaemonTermination), so a value set in the last 10 s before down was lost to the KILL
# below. TERM this launch's own cfprefsd first (its PIDs from killrun's list of this launch's processes; the program path
# ends in /cfprefsd) and give it up to 1 s to write; the app data save then sees the values.
if [ -n "${FROSTLINE_APP_DATA_STORE:-}" ] && [ "${FROSTLINE_CFPREFS_FLUSH:-on}" != off ]; then
  CFP=""
  for p in $($KILLRUN --list LIST "$PREFIX" "$R/$NS" 2>/dev/null | awk '$1=="owned"{print $2}'); do
    tr '\0' '\n' < /proc/$p/cmdline 2>/dev/null | grep -qx '.*/usr/sbin/cfprefsd' && CFP="$CFP $p"
  done
  for p in $CFP; do kill -TERM "$p" 2>/dev/null; done
  for i in $(seq 1 20); do left=""; for p in $CFP; do [ -d /proc/$p ] && left="$left $p"; done; [ -z "$left" ] && break; sleep 0.05; done
  echo "cfprefsd flush: term=[$CFP] left=[$left]"
fi
$KILLRUN KILL "$PREFIX" "$R/$NS" 2>&1 | tail -3
# canon4.9 H11: stop this run's private DNS-SD daemon next. The runner inside the app unit waits for it to exit (its
# record), so waiting for the unit first was a circular wait that only the 60 s timeout broke (every down took ~80 s).
# TERM first so serve.py can finish its lifecycle record, then KILL. It also holds host UDP/5353, which the next
# fresh build refuses to share.
$KILLRUN TERM "$BUILD_OUT" 2>&1 | tail -3
[ -n "${FROSTLINE_DEVICE:-}${FROSTLINE_SHARE_5353:-}" ] || for i in $(seq 1 10); do ss -lun 2>/dev/null | grep -q ':5353 ' || break; sleep 0.5; done   # L4-0097: solo only
$KILLRUN KILL "$BUILD_OUT" "$PREFIX" "$R/$NS" 2>&1 | tail -3
# Then wait only while THIS run's app unit is still active (its name is in launch.stdout) and clear its failed state.
# The old loop waited for any listed ios-linux-app-h85 unit; a killed unit stays listed (failed) until reset.
UNIT=$(grep -o '"unit": "ios-linux-app-h85[^"]*"' "$RUN/launch.stdout" 2>/dev/null | head -1 | cut -d'"' -f4)
for i in $(seq 1 120); do
  if [ -n "$UNIT" ]; then
    case "$(systemctl --user is-active "$UNIT" 2>/dev/null)" in (active|activating|deactivating|reloading) ;; (*) break;; esac
  else
    systemctl --user list-units --state=active,activating,deactivating --no-legend 2>/dev/null | grep -q 'ios-linux-app-h85' || break
  fi
  sleep 0.5
done
[ -n "$UNIT" ] && systemctl --user reset-failed "$UNIT" 2>/dev/null
[ -n "${FROSTLINE_DEVICE:-}${FROSTLINE_SHARE_5353:-}" ] || for i in $(seq 1 120); do   # L4-0097: solo only (other devices keep 5353 held)
  ss -lun 2>/dev/null | grep -q ':5353 ' || break
  sleep 0.5
done
# canon4.10 (lab 4 gap 11): the lab launcher's read-only observers for THIS launch (unit names derived from the paths it
# printed) end with the launch instead of at their own 680/690 s bound. Exact unit names only.
for o in $(awk '$1=="OBSERVER"{print "ios-linux-obs-" substr($2, match($2, /[^/]+$/))} $1=="OWNED_PORTRAIT_FRAME_OBSERVER"{print "ios-linux-opobs85-" substr($2, match($2, /[^/]+$/))}' "$RUN/launch.stdout" 2>/dev/null); do
  systemctl --user stop "$o" 2>/dev/null || true
done
phase cleanup-done
echo "--- leftover processes"
$KILLRUN --list LIST "$PREFIX" "$R/$NS" "$BUILD_OUT"; true
echo "prefix=$PREFIX"
