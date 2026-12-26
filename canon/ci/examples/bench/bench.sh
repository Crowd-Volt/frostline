#!/usr/bin/env bash
# Frostline public bench: how long a start takes (cold and warm), a density ladder with a small flow, and cost per working
# phone-hour at a price you give. Drives only the documented `frostline` CLI and reads /proc. README.md says what each
# number means. Needs bash 4+, jq, awk and a Frostline box (arm64 Linux) with no devices of yours up.
set -euo pipefail

VERSION=1
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PROC=${BENCH_PROC:-/proc}
SAMPLE_S=${BENCH_SAMPLE_S:-2}   # seconds between /proc readings (tests shorten it)

usage() {
  cat <<'EOF'
usage: bench.sh --app APP --price-per-hour PRICE [options]
       bench.sh --compare A.json B.json [--tolerance PCT]

  --app APP              a simulator .app folder (added with `frostline app add`) or the name of an added app
  --price-per-hour P     what one hour of this box costs you (list price, on-demand, or your own); required
  --currency C           label for the price (default USD)
  --flow FILE            the flow each device repeats in the ladder (default: flow.yaml next to this script)
  --warm-runs N          warm starts to time (default 5)
  --ladder LIST          device counts to try, ascending, comma-separated (default 1,2,4,6,8,12,16)
  --baseline-seconds S   how long the box is read before each rung starts its devices (default 10)
  --idle-seconds S       how long each rung sits idle before it is measured (default 60)
  --flow-seconds S       how long each rung's devices repeat the flow (default 180)
  --p95-bound-ms MS      a rung passes only if the p95 flow step time is at most this (default 3000)
  --reserve-mib MIB      never start a rung that would leave less than this much RAM (default: 10% of RAM, at least 2048)
  --settle-seconds S     wait this long after downs before a baseline, and after ups before the idle window (default 20)
  --background-wait S    before each measured step, wait up to this long for the kit's background work to end (default 900)
  --minutes M            session length passed to `frostline up` (default 30)
  --skip-cold            leave out the cold start (it is only cold on the first run after a reboot or app add)
  --skip-ladder          the starts only
  --out DIR              where bench.json, table.txt and the raw replies go (default ./bench-UTCSTAMP)
  --compare A B          print how far each number moved between two bench.json records
  --tolerance PCT        --compare: a number holds when it moved at most this many percent (default 10)
EOF
}

# align: tab-separated rows on stdin as space-aligned columns (no dependency on column(1))
align() {
  awk -F'\t' '{ for (i=1; i<=NF; i++) { c[NR,i]=$i; if (length($i)>w[i]) w[i]=length($i) } if (NF>nf) nf=NF; n=NR }
    END { for (r=1; r<=n; r++) { line=""; for (i=1; i<=nf; i++) line=line sprintf(i<nf ? "%-" w[i]+2 "s" : "%s", c[r,i]); sub(/ +$/, "", line); print line } }'
}
die() { echo "bench: $*" >&2; exit 2; }
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; }
num_ok() { [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; }

# ---------------------------------------------------------------------------------------------------------- compare
compare() {
  local a=$1 b=$2 tol=$3
  [ -r "$a" ] && [ -r "$b" ] || die "--compare needs two readable bench.json files"
  jq -rn --slurpfile A "$a" --slurpfile B "$b" --argjson tol "$tol" '
    def rows($r): $r.results | to_entries[] | select(.value.value | type == "number") | {k: .key, v: .value.value, l: .value.label};
    ($A[0]) as $x | ($B[0]) as $y
    | "kit \($x.kit.release) -> \($y.kit.release)   host \($x.host.nproc) vCPU/\($x.host.mem_total_mib) MiB -> \($y.host.nproc) vCPU/\($y.host.mem_total_mib) MiB",
      (["number", "A", "B", "moved %", "verdict"] | @tsv),
      ([rows($x)] | map({(.k): .}) | add) as $ra
    | ([rows($y)] | map({(.k): .}) | add) as $rb
    | ($ra | keys[]) as $k
    | select($rb[$k] != null)
    | ($ra[$k].v) as $va | ($rb[$k].v) as $vb
    | (if $va == 0 then (if $vb == 0 then 0 else null end) else (($vb - $va) / $va * 100) end) as $pct
    | [$k, ($va | tostring), ($vb | tostring), (if $pct == null then "n/a" else ($pct * 10 | round / 10 | tostring) end),
       (if $pct == null then "no base" elif ($pct | fabs) <= $tol then "holds" else "MOVED" end)] | @tsv' | align
}

# ------------------------------------------------------------------------------------------------------------- args
APP= PRICE= CURRENCY=USD FLOW=$HERE/flow.yaml WARM_RUNS=5 LADDER=1,2,4,6,8,12,16 BASE_S=10 IDLE_S=60 FLOW_S=180 P95_MS=3000
RESERVE_MIB= MINUTES=30 SETTLE_S=20 BG_WAIT_S=900 SKIP_COLD=0 SKIP_LADDER=0 OUT= CMP_A= CMP_B= TOL=10
while [ $# -gt 0 ]; do
  case $1 in
    --app) APP=${2:?}; shift 2 ;;
    --price-per-hour) PRICE=${2:?}; shift 2 ;;
    --currency) CURRENCY=${2:?}; shift 2 ;;
    --flow) FLOW=${2:?}; shift 2 ;;
    --warm-runs) WARM_RUNS=${2:?}; shift 2 ;;
    --ladder) LADDER=${2:?}; shift 2 ;;
    --baseline-seconds) BASE_S=${2:?}; shift 2 ;;
    --idle-seconds) IDLE_S=${2:?}; shift 2 ;;
    --flow-seconds) FLOW_S=${2:?}; shift 2 ;;
    --p95-bound-ms) P95_MS=${2:?}; shift 2 ;;
    --reserve-mib) RESERVE_MIB=${2:?}; shift 2 ;;
    --minutes) MINUTES=${2:?}; shift 2 ;;
    --settle-seconds) SETTLE_S=${2:?}; shift 2 ;;
    --background-wait) BG_WAIT_S=${2:?}; shift 2 ;;
    --skip-cold) SKIP_COLD=1; shift ;;
    --skip-ladder) SKIP_LADDER=1; shift ;;
    --out) OUT=${2:?}; shift 2 ;;
    --compare) CMP_A=${2:?}; CMP_B=${3:?}; shift 3 ;;
    --tolerance) TOL=${2:?}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown option $1" ;;
  esac
done
command -v jq >/dev/null || die "needs jq: sudo apt-get install -y jq"
if [ -n "$CMP_A" ]; then num_ok "$TOL" || die "--tolerance takes a number"; compare "$CMP_A" "$CMP_B" "$TOL"; exit 0; fi

[ -n "$APP" ] || { usage >&2; die "--app is required"; }
[ -n "$PRICE" ] || { usage >&2; die "--price-per-hour is required: the bench never assumes a price"; }
num_ok "$PRICE" || die "--price-per-hour takes a number, such as 0.80"
for v in warm-runs:WARM_RUNS baseline-seconds:BASE_S idle-seconds:IDLE_S flow-seconds:FLOW_S p95-bound-ms:P95_MS minutes:MINUTES \
         settle-seconds:SETTLE_S background-wait:BG_WAIT_S; do
  var=${v#*:}; num_ok "${!var}" || die "--${v%%:*} takes a number"
done
[[ $LADDER =~ ^[0-9]+(,[0-9]+)*$ ]] || die "--ladder takes ascending counts such as 1,2,4,8"
IFS=, read -r -a RUNGS <<<"$LADDER"
prev=0; for n in "${RUNGS[@]}"; do [ "$n" -gt "$prev" ] || die "--ladder must ascend from 1 or more"; prev=$n; done
[ "$SKIP_LADDER" = 1 ] || [ -r "$FLOW" ] || die "no flow file at $FLOW"
command -v frostline >/dev/null || die "no frostline on PATH (install a kit first: docs/install.md)"
command -v awk >/dev/null || die "needs awk"

OUT=${OUT:-./bench-$(date -u +%Y%m%dT%H%M%SZ)}
mkdir -p "$OUT/raw"
OUT=$(cd "$OUT" && pwd)
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)

# ---------------------------------------------------------------------------------------------------------- helpers
# fl DEVICE NAME ARGS...: run frostline as device DEVICE, keep the reply as raw/NAME.json, print the last JSON line.
# frostline runs as a background child whose PID goes to raw/NAME.pid until it ends, so an interrupted run can stop it
# by that exact PID (async children of a script ignore Ctrl-C, and an orphaned `up` would start a device after cleanup).
fl() {
  local dev=$1 name=$2; shift 2
  local rc=0 pid
  FROSTLINE_DEVICE=$dev frostline "$@" >"$OUT/raw/$name.json" 2>"$OUT/raw/$name.err" &
  pid=$!
  echo "$pid" >"$OUT/raw/$name.pid"
  wait "$pid" || rc=$?
  rm -f "$OUT/raw/$name.pid"
  tail -n 1 "$OUT/raw/$name.json" | jq -c . 2>/dev/null || echo '{"ok":false,"error":"no JSON reply"}'
  return $rc
}
now_ns() { date +%s%N; }
# deadline_ns SECONDS: now plus SECONDS (fractions kept: --flow-seconds 0.5 is half a second, not none), in ns
deadline_ns() { echo $(( $(now_ns) + $(awk -v s="$1" 'BEGIN { printf "%.0f", s * 1e9 }') )); }
mem_avail_kib() { awk '/^MemAvailable:/ {print $2; exit}' "$PROC/meminfo"; }
# cpu_jiffies: "busy total" from the first line of /proc/stat: user..steal (guest is already in user and nice); busy
# excludes idle and iowait
cpu_jiffies() { awk 'NR==1 {t=0; for (i=2; i<=9 && i<=NF; i++) t+=$i; print t-$5-$6, t; exit}' "$PROC/stat"; }

# sample_window SECONDS FILE: every SAMPLE_S seconds write "t mem_avail_kib busy total" lines, for SECONDS
sample_window() {
  local end f=$2
  end=$(deadline_ns "$1")
  : >"$f"
  while :; do
    echo "$(date +%s) $(mem_avail_kib) $(cpu_jiffies)" >>"$f"
    [ "$(now_ns)" -lt "$end" ] || break
    sleep "$SAMPLE_S"
  done
}

# window_stats FILE NPROC: JSON {mem_avail_min_kib, mem_avail_max_kib, cores_busy, cores_busy_min, cores_busy_max, seconds}
window_stats() {
  awk -v n="$2" '
    { t[NR]=$1; m[NR]=$2; b[NR]=$3; tt[NR]=$4 }
    END {
      mn=m[1]; mx=m[1]; for (i=1; i<=NR; i++) { if (m[i]<mn) mn=m[i]; if (m[i]>mx) mx=m[i] }
      lo=-1; hi=0
      for (i=2; i<=NR; i++) { d=tt[i]-tt[i-1]; if (d>0) { c=(b[i]-b[i-1])/d*n; if (lo<0||c<lo) lo=c; if (c>hi) hi=c } }
      tot=tt[NR]-tt[1]; avg=(tot>0)?(b[NR]-b[1])/tot*n:0; if (lo<0) lo=avg
      printf "{\"mem_avail_min_kib\":%d,\"mem_avail_max_kib\":%d,\"cores_busy\":%.4f,\"cores_busy_min\":%.4f,\"cores_busy_max\":%.4f,\"seconds\":%d}\n", mn, mx, avg, lo, hi, t[NR]-t[1]
    }' "$1"
}

# stats over numbers on stdin: JSON {n, median, min, max, p95}
num_stats() {
  sort -g | awk '{ v[NR]=$1 } END {
    if (NR==0) { print "{\"n\":0,\"median\":null,\"min\":null,\"max\":null,\"p95\":null}"; exit }
    med=(NR%2)?v[(NR+1)/2]:(v[NR/2]+v[NR/2+1])/2; i=int(0.95*NR+0.999999); if (i<1) i=1; if (i>NR) i=NR
    printf "{\"n\":%d,\"median\":%.6g,\"min\":%.6g,\"max\":%.6g,\"p95\":%.6g}\n", NR, med, v[1], v[NR], v[i] }'
}

STARTED_DEVICES=()
CHILDREN=()
# stop_cli: TERM each frostline call still running, by the PID fl recorded, after checking that PID is still frostline
stop_cli() {
  local f pid left=()
  for f in "$OUT"/raw/*.pid; do
    [ -e "$f" ] || continue
    pid=$(cat "$f" 2>/dev/null) || continue
    if [[ $pid =~ ^[0-9]+$ ]] && tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | grep -q frostline; then
      kill -TERM "$pid" 2>/dev/null && left+=("$pid")
    fi
    rm -f "$f"
  done
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    local alive=0
    for pid in "${left[@]:-}"; do [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && alive=1; done
    [ "$alive" = 0 ] && break
    sleep 0.5
  done
}
cleanup() {
  local rc=$?
  trap - INT TERM
  for p in "${CHILDREN[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null || true; done
  [ -n "${OUT:-}" ] && [ -d "$OUT/raw" ] && stop_cli
  for d in "${STARTED_DEVICES[@]:-}"; do
    [ -n "$d" ] && FROSTLINE_DEVICE=$d frostline down --wait --json >/dev/null 2>&1 || true
  done
  # an up whose client was stopped may still be booting in the core: down any bench-N device still listed, for about 10 s
  if [ "$rc" != 0 ]; then
    local left
    for _ in 1 2 3 4 5; do
      left=$(frostline device list --json 2>/dev/null | jq -r '.devices // [] | .[] | select((.device // "") | test("^bench-[0-9]+$")) | .device' 2>/dev/null || true)
      [ -n "$left" ] || break
      for d in $left; do FROSTLINE_DEVICE=$d frostline down --wait --json >/dev/null 2>&1 || true; done
      sleep 2
    done
  fi
  exit $rc
}
trap cleanup EXIT
trap 'exit 130' INT TERM

down_dev() {
  fl "$1" "$2" down --wait --json >/dev/null || true
  local keep=() d
  for d in "${STARTED_DEVICES[@]:-}"; do [ "$d" != "$1" ] && [ -n "$d" ] && keep+=("$d"); done
  STARTED_DEVICES=("${keep[@]:-}")
}

# bg_idle NAME: wait up to --background-wait seconds for the kit's own background work (a shared-cache build, or the
# load-order pass the first launch of a new build starts, which waits for a quiet box and then boots a device of its own) to
# end, so it does not land in a measured window. Prints {idle, waited_s, job, error}. A wait that did not end idle (a
# timeout, a stalled job, a kit without this condition) is logged and recorded in the result, not fatal
bg_idle() {
  local r
  r=$(fl bench-pre "$1" wait --for background-idle --timeout "$BG_WAIT_S" --json || true)
  r=$(jq -c '{idle: (.ok == true), waited_s: (.waited_s // null), error: (if .ok == true then null else (.error // "no reply") end),
              job: (if .ok == true then null else (.seen.background // .message // "unknown") end)}' \
    <<<"$r" 2>/dev/null) || r='{"idle":false,"waited_s":null,"error":"no JSON reply","job":"unknown"}'
  if [ "$(jq -r .idle <<<"$r")" != true ]; then
    if [ "$(jq -r .error <<<"$r")" = timeout ]; then
      log "background work still running after ${BG_WAIT_S}s ($(jq -r .job <<<"$r")): measuring anyway, recorded"
    else
      log "the background wait answered $(jq -r .error <<<"$r") ($(jq -r .job <<<"$r" | head -c 200)): measuring anyway, recorded"
    fi
  fi
  echo "$r"
}
# settle WHAT: let the box finish a launch or a teardown before a window is read
settle() { log "$1: settle ${SETTLE_S}s"; if awk -v s="$SETTLE_S" 'BEGIN { exit !(s > 0) }'; then sleep "$SETTLE_S"; fi; }

# --------------------------------------------------------------------------------------------------------- preflight
NPROC=$(nproc)
MEM_TOTAL_KIB=$(awk '/^MemTotal:/ {print $2; exit}' "$PROC/meminfo")
MEM_TOTAL_MIB=$(( MEM_TOTAL_KIB / 1024 ))
[ -z "$RESERVE_MIB" ] || [[ $RESERVE_MIB =~ ^[0-9]+$ ]] || die "--reserve-mib takes a whole number of MiB"
RESERVE_MIB=${RESERVE_MIB:-$(( MEM_TOTAL_MIB / 10 > 2048 ? MEM_TOTAL_MIB / 10 : 2048 ))}
ARCH=$(uname -m)
KERNEL=$(uname -r)
OS=$( . /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-unknown}" || echo unknown)
CPU_MODEL=$(awk -F': *' '/^(model name|CPU part)/ {print $2; exit}' "$PROC/cpuinfo" 2>/dev/null || true)
[ "$ARCH" = aarch64 ] || [ -n "${BENCH_ANY_ARCH:-}" ] || die "Frostline runs on arm64 Linux; this is $ARCH"

VER=$(fl bench-pre version version --json || true)
KIT=$(jq -r '.release // .version // "unknown"' <<<"$VER")
LIVE=$(fl bench-pre devices device list --json || true)
LIVE_N=$(jq '[.devices // [] | .[] | select(.internal != true and (.state // "") != "ended")] | length' <<<"$LIVE" 2>/dev/null || true)
[ -n "$LIVE_N" ] || die "frostline device list gave no JSON reply: see $OUT/raw/devices.json and devices.err"
[ "$LIVE_N" = 0 ] || die "$LIVE_N device(s) of yours are up; the bench measures the box, so run 'frostline down --all --wait' first"

log "kit $KIT, $NPROC vCPU, $MEM_TOTAL_MIB MiB RAM, kernel $KERNEL, output $OUT"

# ---------------------------------------------------------------------------------------------------------------- app
COLD_CONDITION="first up of an app added before this run (the box may hold it in cache): reboot and use --app PATH for a cold number"
if [ -d "$APP" ]; then
  LISTED=$(fl bench-pre apps-before app list --json || true)
  ADD=$(fl bench-pre app-add app add "$APP" --json) || die "frostline app add failed: $(jq -r '.message // .error // .' <<<"$ADD")"
  APP_NAME=$(jq -r '.name // empty' <<<"$ADD")
  [ -n "$APP_NAME" ] || die "app add gave no name: $ADD"
  if [ "$(jq -r '.unchanged // false' <<<"$ADD")" = true ]; then
    COLD_CONDITION="first up after app add, but this build was already added (the box may hold it in cache)"
  else
    COLD_CONDITION="first up after a fresh app add"
  fi
  : "$LISTED"
else
  APP_NAME=$APP
fi
log "app $APP_NAME"

# Two clocks for a start. The wait: from the command to its end, on this script's own clock. The launch's own: boot.first_frame of the
# reply. That one starts later, when the launch step's own program starts, by seconds on a slow disk, so it is no time to compare with
# another tool's.
WAIT_HOW="seconds from the command to its end (this script's clock): what a person waits until the app is on screen and ready"
LAUNCH_HOW="the launch's own clock, from the start of the launch step's program, which comes after the command and the service's part, up to the first app frame on screen. A person waits longer"

# up_once DEVICE NAME: up APP on DEVICE; prints "first_frame_s wall_s ok field" and keeps the reply. field is the reply
# field the first frame came from (boot.first_frame; up_s when a kit has no boot record; none, and first_frame_s null). The caller adds DEVICE
# to STARTED_DEVICES first, in its own shell, so an interrupted run still downs it.
up_once() {
  local t0 t1 r
  t0=$(now_ns)
  r=$(fl "$1" "$2" up "$APP_NAME" --minutes "$MINUTES" --json || true)
  t1=$(now_ns)
  jq -r --arg wall "$(awk -v a="$t0" -v b="$t1" 'BEGIN {printf "%.3f", (b-a)/1e9}')" \
    '(if .boot.first_frame != null then [.boot.first_frame, "boot.first_frame"] elif .up_s != null then [.up_s, "up_s"] else ["null", "none"] end) as $f
     | "\($f[0]) \($wall) \(.ok == true and (.state // "ready") == "ready") \($f[1])"' <<<"$r"
}

# -------------------------------------------------------------------------------------------------------- first frame
COLD_JSON=null
COLD_START=null
BG_COLD=null
if [ "$SKIP_COLD" = 0 ]; then
  BG_COLD=$(bg_idle bg-cold)
  settle cold
  log "cold start ($COLD_CONDITION)"
  STARTED_DEVICES+=(bench-1)
  up_once bench-1 cold-up >"$OUT/cold-up.txt"
  read -r ff wall ok field <"$OUT/cold-up.txt"
  [ "$ok" = true ] || die "the cold up failed: see $OUT/raw/cold-up.json"
  [ "$field" != none ] || die "the cold up's reply has no first frame (boot.first_frame or up_s): see $OUT/raw/cold-up.json"
  # one_sample SECONDS HOW: a number of one start
  one_sample() {
    jq -n --argjson v "$1" --arg how "$2" --argjson w "$wall" --arg c "$COLD_CONDITION" \
      '{value: $v, unit: "s", label: "MEASURED", n: 1, wall_s: $w, condition: $c,
        drift: "unknown: one sample. Rerun after a reboot and compare the two records (--compare)", how: $how}'
  }
  COLD_START=$(one_sample "$wall" "\`frostline up\`: $WAIT_HOW")
  COLD_JSON=$(one_sample "$ff" "boot.first_frame of \`frostline up --json\`: $LAUNCH_HOW" | jq --arg field "$field" '.field = $field')
  down_dev bench-1 cold-down
fi

log "warm start x$WARM_RUNS"
: >"$OUT/warm.txt"; : >"$OUT/warm-wall.txt"; : >"$OUT/warm-fields.txt"; : >"$OUT/warm-bg.jsonl"
for i in $(seq 1 "$WARM_RUNS"); do
  # before every warm up: the first launch of a new build (--skip-cold) starts a load-order pass between two samples
  bg_idle "bg-warm-$i" >>"$OUT/warm-bg.jsonl"
  settle "warm $i"   # the background pass ends by tearing down its own device: let that finish before the up
  STARTED_DEVICES+=(bench-1)
  up_once bench-1 "warm-up-$i" >"$OUT/warm-up.txt"
  read -r ff wall ok field <"$OUT/warm-up.txt"
  [ "$ok" = true ] || die "warm up $i failed: see $OUT/raw/warm-up-$i.json"
  [ "$field" != none ] || die "warm up $i's reply has no first frame (boot.first_frame or up_s): see $OUT/raw/warm-up-$i.json"
  echo "$ff" >>"$OUT/warm.txt"; echo "$wall" >>"$OUT/warm-wall.txt"; echo "$field" >>"$OUT/warm-fields.txt"
  down_dev bench-1 "warm-down-$i"
done
BG_WARM=$(jq -sc '{idle: (map(.idle) | all), waits: length, waited_s: (map(.waited_s // 0) | add), error: (map(.error) | map(select(. != null)) | first),
                   job: (map(.job) | map(select(. != null)) | first)}' "$OUT/warm-bg.jsonl")
# median_of FILE HOW: a number of all warm starts
median_of() {
  jq -n --argjson s "$(num_stats <"$1")" --arg how "$2" \
    '{value: $s.median, unit: "s", label: "MEASURED", n: $s.n, min: $s.min, max: $s.max,
    drift: (if $s.n < 2 then "unknown: one sample. Use --warm-runs 3 or more"
            else {spread_pct: (if $s.median > 0 then (($s.max - $s.min) / $s.median * 1000 | round / 10) else null end),
                  note: "max minus min over the samples, as a percent of the median"} end), how: $how}'
}
OF_WARM="over N ups of the same app, each after a down of the last (the box has it in cache)"
WARM_START=$(median_of "$OUT/warm-wall.txt" "median $OF_WARM: $WAIT_HOW")
WARM_JSON=$(median_of "$OUT/warm.txt" "median boot.first_frame $OF_WARM: $LAUNCH_HOW" |
  jq --arg fields "$(sort -u "$OUT/warm-fields.txt" | paste -sd, -)" '.field = $fields')

# ------------------------------------------------------------------------------------------------------------- ladder
# flow_loop RUNG DEVICE SECONDS FILE: repeat the flow until SECONDS pass; one summary line per run into FILE
flow_loop() {
  local rung=$1 dev=$2 end f=$4 i=0 r
  end=$(deadline_ns "$3")
  : >"$f"
  while [ "$(now_ns)" -lt "$end" ]; do
    i=$((i + 1))
    r=$(fl "$dev" "rung-$rung-flow-$dev-$i" test flow "$FLOW" --app "$APP_NAME" --json || true)
    jq -c --argjson i "$i" --arg dev "$dev" '{device: $dev, run: $i, ok: (.ok == true and (.failed // 0) == 0), passed: (.passed // 0), failed: (.failed // 0),
      flow_s: (.flow_s // null), step_ms: [.steps // [] | .[] | .ms // empty]}' <<<"$r" >>"$f" ||
      echo "{\"device\":\"$dev\",\"run\":$i,\"ok\":false,\"passed\":0,\"failed\":1,\"flow_s\":null,\"step_ms\":[]}" >>"$f"
  done
}

LADDER_FILE=$OUT/ladder.jsonl
: >"$LADDER_FILE"
STOP_WHY= STOP_KIND=   # kind: guard (next rung not tried), full (the kit admits no more devices on this box), up (another up refusal or
                       # failure, such as the account's slot cap), window (no usable flow results), flow (flows failed or slow)
LAST_ACTIVE_MIB=
if [ "$SKIP_LADDER" = 0 ]; then
  for n in "${RUNGS[@]}"; do
    BG=$(bg_idle "bg-rung-$n")
    settle "rung $n"
    base_avail=$(mem_avail_kib)
    if [ -n "$LAST_ACTIVE_MIB" ]; then
      need=$(awk -v n="$n" -v m="$LAST_ACTIVE_MIB" 'BEGIN {printf "%d", n*m*1.2}')
      if [ $(( base_avail / 1024 - need )) -lt "$RESERVE_MIB" ]; then
        STOP_WHY="memory guard: $n devices would need about $need MiB of the $(( base_avail / 1024 )) MiB available (reserve $RESERVE_MIB MiB)"
        STOP_KIND=guard; log "$STOP_WHY"; break
      fi
    fi
    log "rung $n: baseline"
    sample_window "$BASE_S" "$OUT/rung-$n-base.txt"
    BASE=$(window_stats "$OUT/rung-$n-base.txt" "$NPROC")

    log "rung $n: up $n devices at once"
    pids=()
    for i in $(seq 1 "$n"); do
      STARTED_DEVICES+=("bench-$i")
      ( up_once "bench-$i" "rung-$n-up-$i" >"$OUT/rung-$n-up-$i.txt" ) &
      pids+=($!)
    done
    CHILDREN=("${pids[@]}")
    for p in "${pids[@]}"; do wait "$p" || true; done
    CHILDREN=()
    up_ok=0 first_bad=; : >"$OUT/rung-$n-ff.txt"; : >"$OUT/rung-$n-wall.txt"
    for i in $(seq 1 "$n"); do
      read -r ff wall ok field <"$OUT/rung-$n-up-$i.txt" || ok=false
      if [ "$ok" = true ]; then
        up_ok=$((up_ok + 1)); echo "$wall" >>"$OUT/rung-$n-wall.txt"; [ "$field" = none ] || echo "$ff" >>"$OUT/rung-$n-ff.txt"
      else first_bad=${first_bad:-$i}; fi
    done
    FF=$(num_stats <"$OUT/rung-$n-ff.txt") WAITED=$(num_stats <"$OUT/rung-$n-wall.txt")

    IDLE=null ACTIVE=null RSS=null DCPU=null pass=false why= refusal=null
    if [ "$up_ok" -lt "$n" ]; then
      msg=$(tail -n 1 "$OUT/raw/rung-$n-up-$first_bad.json" 2>/dev/null | jq -r '.message // .error // empty' 2>/dev/null | head -c 300 || true)
      refusal=$(tail -n 1 "$OUT/raw/rung-$n-up-$first_bad.json" 2>/dev/null |
        jq -c '{error: (.error // null), reason: (.reason // null), limit: (.limit // null)}' 2>/dev/null) || refusal=null
      [ -n "$refusal" ] || refusal=null
      why="$up_ok of $n devices came up: ${msg:-no JSON reply from bench-$first_bad (raw/rung-$n-up-$first_bad.err)}"
    else
      settle "rung $n"
      log "rung $n: idle ${IDLE_S}s"
      sample_window "$IDLE_S" "$OUT/rung-$n-idle.txt"
      IDLE=$(window_stats "$OUT/rung-$n-idle.txt" "$NPROC")
      : >"$OUT/rung-$n-rss.txt"; : >"$OUT/rung-$n-dcpu.txt"
      for i in $(seq 1 "$n"); do
        r=$(fl "bench-$i" "rung-$n-stats-$i" frame stats --seconds 5 --json || true)
        jq -r '.total_rss_mb // empty' <<<"$r" >>"$OUT/rung-$n-rss.txt" 2>/dev/null || true
        jq -r '.total_cpu_pct // empty' <<<"$r" >>"$OUT/rung-$n-dcpu.txt" 2>/dev/null || true
      done
      RSS=$(num_stats <"$OUT/rung-$n-rss.txt")
      DCPU=$(num_stats <"$OUT/rung-$n-dcpu.txt")

      log "rung $n: flow ${FLOW_S}s on each device"
      pids=()
      for i in $(seq 1 "$n"); do
        flow_loop "$n" "bench-$i" "$FLOW_S" "$OUT/rung-$n-flow-$i.jsonl" &
        pids+=($!)
      done
      CHILDREN=("${pids[@]}")
      sample_window "$FLOW_S" "$OUT/rung-$n-active.txt"
      for p in "${pids[@]}"; do wait "$p" || true; done
      CHILDREN=()
      ACTIVE=$(window_stats "$OUT/rung-$n-active.txt" "$NPROC")
      cat "$OUT"/rung-"$n"-flow-*.jsonl >"$OUT/rung-$n-flows.jsonl"
    fi
    for i in $(seq 1 "$n"); do down_dev "bench-$i" "rung-$n-down-$i"; done

    RUNG=$(jq -n --argjson n "$n" --argjson up_ok "$up_ok" --argjson base "$BASE" --argjson idle "$IDLE" --argjson active "$ACTIVE" \
      --argjson ff "$FF" --argjson waited "$WAITED" --argjson rss "$RSS" --argjson dcpu "$DCPU" --argjson bg "$BG" --argjson p95b "$P95_MS" --arg why "$why" --argjson refusal "$refusal" --slurpfile flows <(cat "$OUT/rung-$n-flows.jsonl" 2>/dev/null) '
      def kib2mib: . / 1024 | . * 10 | round / 10;
      ($flows | map(.step_ms) | add // [] | sort) as $ms
      | ($ms | length) as $k
      | (if $k > 0 then $ms[([($k * 0.95 | ceil) - 1, 0] | max)] else null end) as $p95
      | ($flows | length) as $runs
      | ([$flows[] | select(.ok)] | length) as $okruns
      | {devices: $n, up_ok: $up_ok, start_s: $waited, first_frame_s: $ff, frame_stats_rss_mb: $rss, device_process_cpu_pct: $dcpu, background: $bg,
         baseline: $base, idle: $idle, active: $active,
         flow: {runs: $runs, passed_runs: $okruns, steps: $k, step_ms_p50: (if $k > 0 then $ms[($k / 2 | floor)] else null end),
                step_ms_p95: $p95, devices_with_runs: ($flows | map(.device) | unique | length)},
         refusal: $refusal,
         # full: the kit refused because the box holds as many devices as it admits, and the devices of the bench fill it.
         # A memory refusal (devices booting at once reserve memory together) or a box partly held by others is an up stop
         stop_kind: (if $why == "" then "flow"
                     elif ($refusal.error == "full" and $refusal.limit.name == "devices" and ($refusal.limit.value | type) == "number"
                           and $up_ok >= $refusal.limit.value) then "full"
                     else "up" end),   # refined below: a window too short is not the box limit
         idle_mib_per_device: (if $idle != null then (($base.mem_avail_min_kib - $idle.mem_avail_min_kib) / $n | kib2mib) else null end),
         active_mib_per_device: (if $active != null then (($base.mem_avail_min_kib - $active.mem_avail_min_kib) / $n | kib2mib) else null end),
         idle_cores_per_device: (if $idle != null then (($idle.cores_busy - $base.cores_busy) / $n * 1000 | round / 1000) else null end),
         active_cores_per_device: (if $active != null then (($active.cores_busy - $base.cores_busy) / $n * 1000 | round / 1000) else null end),
         steps_per_s: (if $active != null and $active.seconds > 0 then ($k / $active.seconds * 100 | round / 100) else null end)}
      | .pass = ($why == "" and $runs > 0 and $okruns == $runs and $p95 != null and $p95 <= $p95b and .flow.devices_with_runs == $n)
      | .why = (if $why != "" then $why elif $runs == 0 then "no flow run finished"
                elif $okruns < $runs then "\($runs - $okruns) of \($runs) flow runs failed"
                elif $p95 == null then "the flow replies carried no step times (steps[].ms)"
                elif $p95 > $p95b then "p95 step \($p95) ms is over the \($p95b) ms bound"
                elif .flow.devices_with_runs < $n then "only \(.flow.devices_with_runs) of \($n) devices finished a flow run: lengthen --flow-seconds"
                else "" end)
      | .stop_kind = (if .stop_kind == "up" or .stop_kind == "full" then .stop_kind
                      elif ($runs == 0 or $p95 == null or (.flow.devices_with_runs < $n and $okruns == $runs and $p95 <= $p95b)) then "window"
                      else "flow" end)')
    echo "$RUNG" >>"$LADDER_FILE"
    pass=$(jq -r .pass <<<"$RUNG")
    LAST_ACTIVE_MIB=$(jq -r '.active_mib_per_device // empty' <<<"$RUNG")
    log "rung $n: pass=$pass $(jq -r .why <<<"$RUNG")"
    if [ "$pass" != true ]; then STOP_WHY="rung $n failed: $(jq -r .why <<<"$RUNG")"; STOP_KIND=$(jq -r .stop_kind <<<"$RUNG"); break; fi
  done
fi

# ------------------------------------------------------------------------------------------------------------ results
FINISHED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
jq -n --slurpfile ladder "$LADDER_FILE" --argjson cold "$COLD_JSON" --argjson warm "$WARM_JSON" \
  --argjson cold_start "$COLD_START" --argjson warm_start "$WARM_START" --arg wait_how "$WAIT_HOW" --arg launch_how "$LAUNCH_HOW" \
  --arg started "$STARTED" --arg finished "$FINISHED" --arg kit "$KIT" --arg arch "$ARCH" --arg kernel "$KERNEL" \
  --arg os "$OS" --arg cpu "$CPU_MODEL" --argjson nproc "$NPROC" --argjson mem "$MEM_TOTAL_MIB" \
  --arg app "$APP_NAME" --arg flow "$(basename "$FLOW")" --argjson price "$PRICE" --arg cur "$CURRENCY" \
  --argjson warm_runs "$WARM_RUNS" --arg ladder "$LADDER" --argjson base_s "$BASE_S" --argjson idle_s "$IDLE_S" --argjson flow_s "$FLOW_S" \
  --argjson p95b "$P95_MS" --argjson reserve "$RESERVE_MIB" --arg stop "$STOP_WHY" --arg stop_kind "$STOP_KIND" --argjson skip_ladder "$SKIP_LADDER" \
  --argjson settle_s "$SETTLE_S" --argjson bg_wait_s "$BG_WAIT_S" --argjson bg_cold "$BG_COLD" --argjson bg_warm "$BG_WARM" \
  --argjson ver "$VERSION" '
  def r1: . * 10 | round / 10; def r3: . * 1000 | round / 1000;
  ($ladder | map(select(.pass))) as $ok
  | ($ok | last) as $best
  | ($ladder | map(select(.pass | not)) | first) as $failed
  | ($ladder | map(.devices)) as $tried
  | ($ladder | map(select(.idle != null))) as $idlerungs
  | ($best // ($idlerungs | last)) as $big
  | ($ladder | first | .baseline.mem_avail_min_kib // null) as $avail0
  | {schema: "frostline-bench/\($ver)", started_utc: $started, finished_utc: $finished,
     host: {arch: $arch, nproc: $nproc, mem_total_mib: $mem, kernel: $kernel, os: $os, cpu_model: $cpu},
     kit: {release: $kit},
     inputs: {app: $app, flow: $flow, price_per_hour: $price, currency: $cur, warm_runs: $warm_runs, ladder: $ladder,
              baseline_seconds: $base_s, idle_seconds: $idle_s, flow_seconds: $flow_s, p95_bound_ms: $p95b, reserve_mib: $reserve,
              settle_seconds: $settle_s, background_wait_seconds: $bg_wait_s},
     background: {before_cold: $bg_cold, before_warm: $bg_warm,
                  note: "the kit background work (shared-cache build, load-order pass) waited for before each step; idle false = it ran into the step"},
     labels: {MEASURED: "read from this run: the clock of this script, a reply of the frostline CLI or /proc, or a median/difference of such readings",
              INFERRED: "computed from measured numbers plus an input or an assumption named in how"},
     results: ({start_warm_s: $warm_start} + (if $cold != null then {start_cold_s: $cold_start} else {} end)
       + {first_frame_warm_s: $warm} + (if $cold != null then {first_frame_cold_s: $cold} else {} end)),
     ladder: $ladder,
     ladder_stopped: (if $stop == "" then (if $skip_ladder == 1 then "skipped" else "every rung passed" end) else $stop end),
     ladder_stop_kind: (if $stop_kind == "" then null else $stop_kind end)}
  # over_starts STATS HOW: the start of the ups at the top passing rung, on one of the two clocks
  | def over_starts($s; $how): {value: ($s.median // null), unit: "s", label: "MEASURED", n: ($s.n // 0), min: ($s.min // null), max: ($s.max // null),
      drift: {spread_pct: (if ($s.median // 0) > 0 then (($s.max - $s.min) / $s.median * 100 | r1) else null end)}, how: $how};
  if $skip_ladder == 1 then . else
    .results += {
      working_phones: {value: ($best.devices // 0), unit: "devices", label: "MEASURED",
        drift: (if $stop_kind == "flow" then {note: "rung granularity: the true count is at least this and below \($failed.devices)", below: $failed.devices}
                elif $stop_kind == "full" then ($failed.refusal.limit.value) as $k
                  | if $best == null then {note: "no rung passed; the kit admits \($k) devices on this box", at_most: $k}
                    elif $best.devices >= $k then {note: "the kit admits \($k) devices on this box and every flow passed at \($k): the box limit under this kit", at_most: $k}
                    else {note: "the kit admits \($k) devices on this box; counts from \($best.devices + 1) to \($k) were not tried (add them to --ladder)", at_most: $k} end
                elif $stop_kind == "up" then {note: "rung \($failed.devices) stopped because a device did not come up (an account slot cap or a failed up): the box limit is not measured"}
                elif $stop_kind == "guard" then {note: "the next rung was not tried (memory guard): the box limit is not measured"}
                elif $stop_kind == "window" then {note: "rung \($failed.devices) had no usable flow results (a window too short or no step times): the box limit is not measured"}
                else {note: "every rung passed; the box may hold more (extend --ladder)"} end),
        how: "the most devices that all came up and repeated the flow for the window with every run passing and p95 step time within the bound"},
      start_under_load_s: over_starts($best.start_s; "median of the ups at the top passing rung, all started at once: \($wait_how)"),
      first_frame_under_load_s: over_starts($best.first_frame_s; "median boot.first_frame of the ups at the top passing rung, all started at once: \($launch_how)"),
      idle_mib_per_device: {value: ($big.idle_mib_per_device // null), unit: "MiB", label: "MEASURED", at_devices: ($big.devices // null),
        drift: {per_rung: ($idlerungs | map({devices, value: .idle_mib_per_device})), note: "how the value moves with the device count"},
        how: "drop in MemAvailable (lowest sample in the idle window against the lowest before the rung started), divided by the device count, at the top passing rung (else the biggest rung measured)"},
      active_mib_per_device: {value: ($big.active_mib_per_device // null), unit: "MiB", label: "MEASURED", at_devices: ($big.devices // null),
        drift: {per_rung: ($idlerungs | map({devices, value: .active_mib_per_device}))},
        how: "the same, over the window in which every device repeats the flow"},
      frame_stats_rss_mb_per_device: {value: ($big.frame_stats_rss_mb.median // null), unit: "MB", label: "MEASURED", at_devices: ($big.devices // null),
        drift: {min: ($big.frame_stats_rss_mb.min // null), max: ($big.frame_stats_rss_mb.max // null)},
        how: "median total_rss_mb of `frostline frame stats --json` per device while idle; RSS counts shared pages in every device, so it is above the box-level number"},
      idle_cores_per_device: {value: ($big.idle_cores_per_device // null), unit: "cores", label: "MEASURED", at_devices: ($big.devices // null),
        drift: {per_rung: ($idlerungs | map({devices, value: .idle_cores_per_device})),
                window_min_max_cores: [($big.idle.cores_busy_min // null), ($big.idle.cores_busy_max // null)]},
        how: "busy CPU time from /proc/stat over the idle window (after --settle-seconds), less the box before the rung (after its background work ended and --settle-seconds), divided by the device count. It counts host work for the devices too, such as frostline-core"},
      idle_device_process_cores_per_device: {value: (if $big.device_process_cpu_pct.median != null then ($big.device_process_cpu_pct.median / 100 | r3) else null end),
        unit: "cores", label: "MEASURED", at_devices: ($big.devices // null),
        drift: {min: (if $big.device_process_cpu_pct.min != null then ($big.device_process_cpu_pct.min / 100 | r3) else null end),
                max: (if $big.device_process_cpu_pct.max != null then ($big.device_process_cpu_pct.max / 100 | r3) else null end)},
        how: "median total_cpu_pct / 100 of `frostline frame stats --seconds 5 --json` per idle device: the processes of the device only, not host services. Read in 5 s windows after the idle window, against the mean of idle_cores_per_device over it: compare the two as a rough split, not to the last digit"},
      active_cores_per_device: {value: ($best.active_cores_per_device // null), unit: "cores", label: "MEASURED", at_devices: ($best.devices // null),
        drift: {per_rung: ($ladder | map(select(.active != null)) | map({devices, value: .active_cores_per_device})),
                window_min_max_cores: [($best.active.cores_busy_min // null), ($best.active.cores_busy_max // null)]},
        how: "the same, over the flow window, at the top passing rung"},
      step_ms_p95: {value: ($best.flow.step_ms_p95 // null), unit: "ms", label: "MEASURED", at_devices: ($best.devices // null),
        drift: {p50: ($best.flow.step_ms_p50 // null), per_rung: ($ladder | map({devices, value: .flow.step_ms_p95}))},
        how: "95th percentile of every flow step time (ms in the test flow reply) at the top passing rung"},
      devices_per_vcpu: {value: (if $best then ($best.devices / $nproc | r3) else 0 end), unit: "devices/vCPU", label: "INFERRED",
        drift: "as working_phones, divided by vCPUs", how: "working_phones / nproc. Assumes the same ratio on another box shape: measure there to be sure"},
      devices_per_gib: {value: (if $best then ($best.devices / ($mem / 1024) | r3) else 0 end), unit: "devices/GiB", label: "INFERRED",
        drift: "as working_phones, divided by GiB", how: "working_phones / RAM in GiB, with the same assumption"},
      cost_per_phone_hour: {value: (if ($best.devices // 0) > 0 then ($price / $best.devices | r3) else null end), unit: "\($cur)/phone-hour", label: "INFERRED",
        drift: (if $stop_kind == "flow" and ($best.devices // 0) > 0 then {low: ($price / ($failed.devices - 1) | r3), high: ($price / $best.devices | r3), note: "from the rung granularity of working_phones"}
                elif ($best.devices // 0) == 0 then {note: "no rung passed"}
                elif $stop_kind == "full" then ($failed.refusal.limit.value) as $k
                  | {low: ($price / ([$k, $best.devices] | max) | r3), high: ($price / $best.devices | r3),
                     note: "between working_phones and the \($k) devices the kit admits on this box"}
                else {note: "the ladder did not reach the box limit (\(if $stop_kind == "" then "every rung passed" else $stop_kind end)): a box that holds more devices costs less per phone"} end),
        how: "--price-per-hour \($price) \($cur) / working_phones. The price is your input; the bench does not know what you pay"},
      idle_devices_by_memory: {value: (if ($big.idle_mib_per_device // 0) > 0 and $avail0 != null then (($avail0 / 1024 - $reserve) / $big.idle_mib_per_device | floor) else null end),
        unit: "devices", label: "INFERRED",
        drift: "a projection past the ladder: memory only, not CPU or the per-account slot cap; it moves with idle_mib_per_device",
        how: "(MemAvailable before the first rung - reserve) / idle_mib_per_device"}
    } end
  # each number read at one rung says whether the kit background work was idle before that rung (false: it may have run into it)
  | .results |= with_entries(.value.at_devices as $d
      | if $d != null then .value.background_idle = ([$ladder[] | select(.devices == $d) | .background.idle] | first) else . end)' >"$OUT/bench.json"

# --------------------------------------------------------------------------------------------------------------- table
{
  jq -r '"Frostline bench  kit \(.kit.release)  \(.host.nproc) vCPU  \(.host.mem_total_mib) MiB  \(.host.arch)  app \(.inputs.app)  \(.finished_utc)"' "$OUT/bench.json"
  echo
  jq -r '(["number", "value", "unit", "label", "drift"] | @tsv),
    (.results | to_entries[] | .value as $v | [.key, ($v.value | tostring), $v.unit, $v.label,
      ($v.drift | if type == "string" then .[0:56]
        elif type != "object" then ""
        elif .spread_pct != null then "spread \(.spread_pct)% over \($v.n // "?") samples"
        elif .low != null then "\(.low) to \(.high)"
        elif .below != null then "at least \($v.value), below \(.below)"
        elif .at_most != null then "at least \($v.value), at most \(.at_most)"
        elif .per_rung != null then "by rung " + ([.per_rung[] | "\(.devices):\(.value)"] | join(" "))
        elif .min != null then "\(.min) to \(.max)"
        else (.note // "")[0:56] end)] | @tsv)' "$OUT/bench.json" |
    align
  echo
  jq -r '"ladder: " + ([.ladder[] | "\(.devices)\(if .pass then "ok" else "x" end)"] | join(" ")) + "   stopped: \(.ladder_stopped)"' "$OUT/bench.json"
  echo "record: $OUT/bench.json"
} | tee "$OUT/table.txt"
