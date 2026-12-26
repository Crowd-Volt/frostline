#!/usr/bin/env bash
# Tests bench.sh's output shape against the fake frostline in test/fake: no box, no devices. Needs bash, jq, awk.
#   bash canon/ci/examples/bench/test/run.sh
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BENCH=$HERE/../bench.sh
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
fails=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }

run_bench() {   # run_bench NAME ENV... -- ARGS...
  local name=$1; shift
  local envs=()
  while [ "$1" != -- ]; do envs+=("$1"); shift; done; shift
  mkdir -p "$WORK/$name/state" "$WORK/$name/app.app"
  # the fake box's /proc: MemAvailable drops 1 GiB per live device, CPU time stands still
  FAKE_STATE="$WORK/$name/state" FAKE_PROC="$WORK/$name/proc" "$HERE/fake/frostline" device list >/dev/null
  env PATH="$HERE/fake:$PATH" FAKE_STATE="$WORK/$name/state" FAKE_PROC="$WORK/$name/proc" BENCH_PROC="$WORK/$name/proc" \
    BENCH_ANY_ARCH=1 BENCH_SAMPLE_S=0.1 "${envs[@]}" \
    bash "$BENCH" --app "$WORK/$name/app.app" --out "$WORK/$name/out" --warm-runs 3 --baseline-seconds 0.3 --idle-seconds 0.3 --flow-seconds 0.6 \
    --reserve-mib 1 --settle-seconds 0 --background-wait 1 "$@" >"$WORK/$name/stdout" 2>"$WORK/$name/stderr"
}

# 1. a full run: two rungs pass, the third fails because flows fail above 2 devices
rc=0; run_bench full FAKE_FAIL_ABOVE=2 -- --price-per-hour 0.8 --ladder 1,2,3 || rc=$?
J=$WORK/full/out/bench.json
check "full run exits 0" '[ $rc = 0 ]'
check "bench.json is JSON with schema" '[ "$(jq -r .schema "$J")" = frostline-bench/1 ]'
check "every result has a value, unit, label and drift" \
  '[ "$(jq "[.results[] | select((has(\"value\") and has(\"unit\") and has(\"drift\") and has(\"how\") and (.label == \"MEASURED\" or .label == \"INFERRED\")) | not)] | length" "$J")" = 0 ]'
check "the expected numbers are there" \
  '[ "$(jq -r ".results | [\"start_cold_s\",\"start_warm_s\",\"start_under_load_s\",\"first_frame_cold_s\",\"first_frame_warm_s\",\"working_phones\",\"first_frame_under_load_s\",\"idle_mib_per_device\",\"active_mib_per_device\",\"idle_cores_per_device\",\"active_cores_per_device\",\"step_ms_p95\",\"devices_per_vcpu\",\"devices_per_gib\",\"cost_per_phone_hour\",\"idle_devices_by_memory\",\"frame_stats_rss_mb_per_device\"] - keys | length" "$J")" = 0 ]'
check "working phones = 2 (rung 3 failed)" '[ "$(jq .results.working_phones.value "$J")" = 2 ]'
check "rung granularity drift names the failed rung" '[ "$(jq .results.working_phones.drift.below "$J")" = 3 ]'
check "cost = price / working phones, INFERRED" \
  '[ "$(jq -r "[.results.cost_per_phone_hour.value, .results.cost_per_phone_hour.label] | @tsv" "$J")" = "$(printf "0.4\tINFERRED")" ]'
check "the price is the input, recorded" '[ "$(jq .inputs.price_per_hour "$J")" = 0.8 ]'
check "warm first frame: median of 3 with a spread" \
  '[ "$(jq ".results.first_frame_warm_s | (.n == 3 and .label == \"MEASURED\" and (.drift.spread_pct | type) == \"number\")" "$J")" = true ]'
check "warm start: median of 3 with a spread" \
  '[ "$(jq ".results.start_warm_s | (.n == 3 and .label == \"MEASURED\" and (.drift.spread_pct | type) == \"number\")" "$J")" = true ]'
check "the start at a rung: one number for each of its devices" \
  '[ "$(jq "[.results.start_under_load_s.n, (.ladder | map(.start_s.n))[]] | @tsv" -r "$J")" = "$(printf "2\t1\t2\t3")" ]'
check "cold start: one sample, drift unknown, says it was a fresh add" \
  '[ "$(jq -r ".results.start_cold_s | [.drift[0:7], .condition] | @tsv" "$J")" = "$(printf "unknown\tfirst up after a fresh app add")" ]'
check "cold first frame: one sample, drift unknown" '[ "$(jq -r .results.first_frame_cold_s.drift "$J" | cut -c1-7)" = unknown ]'
check "cold condition says a fresh add" '[ "$(jq -r .results.first_frame_cold_s.condition "$J")" = "first up after a fresh app add" ]'
check "ladder has 3 rungs, the last failed with a reason" \
  '[ "$(jq -r "[(.ladder | length), .ladder[2].pass, (.ladder[2].why | test(\"flow runs failed\"))] | @tsv" "$J")" = "$(printf "3\tfalse\ttrue")" ]'
check "memory per device = the fake box's 1 GiB, from MemAvailable" \
  '[ "$(jq "[.results.idle_mib_per_device.value, .results.active_mib_per_device.value, .results.idle_mib_per_device.at_devices] | @tsv" -r "$J")" = "$(printf "1024\t1024\t2")" ]'
check "device-process CPU = frame stats total_cpu_pct / 100, at the top passing rung" \
  '[ "$(jq -r "[.results.idle_device_process_cores_per_device.value, .results.idle_device_process_cores_per_device.label, .results.idle_device_process_cores_per_device.at_devices] | @tsv" "$J")" = "$(printf "0.021\tMEASURED\t2")" ]'
check "each rung: background wait, settle, then baseline; settle again after the ups, before the idle window" \
  '[ "$(grep -oE "rung 1: (settle|baseline|up|idle)" "$WORK/full/stderr" | paste -sd, -)" = "rung 1: settle,rung 1: baseline,rung 1: up,rung 1: settle,rung 1: idle" ]'
check "cold and every warm up: background wait, then settle" \
  '[ "$(grep -cE "(cold|warm [0-9]+): settle" "$WORK/full/stderr")" = 4 ]'
check "the background wait passes --background-wait as its timeout" 'grep -q "wait --for background-idle --timeout 1 --json" "$WORK/full/state/calls.log"'
check "background work was waited for and recorded idle" \
  '[ "$(jq "[.background.before_cold.idle, .background.before_warm.idle, (.ladder | map(.background.idle) | all), .inputs.settle_seconds] | @tsv" -r "$J")" = "$(printf "true\ttrue\ttrue\t0")" ]'
check "CPU per device = 0 when /proc/stat stands still" '[ "$(jq .results.idle_cores_per_device.value "$J")" = 0 ]'
check "idle devices by memory = (MemAvailable before the ladder - reserve) / MiB per device" '[ "$(jq .results.idle_devices_by_memory.value "$J")" = 11 ]'
check "a flow stop names its kind" '[ "$(jq -r .ladder_stop_kind "$J")" = flow ]'
check "p95 step time is from the flow replies" '[ "$(jq .results.step_ms_p95.value "$J")" = 250 ]'
check "table prints each number with its label" 'grep -q "^working_phones .* MEASURED" "$WORK/full/stdout" && grep -q "^cost_per_phone_hour .*INFERRED" "$WORK/full/stdout"'
check "table names the record" 'grep -q "record: .*bench.json" "$WORK/full/stdout"'
check "no device is left up" '[ -z "$(ls -A "$WORK/full/state/up")" ]'
check "the host has no name in the record" '! grep -qi "$(hostname)" "$J"'

# 2. the price is required and never assumed
rc=0; run_bench noprice -- --ladder 1 || rc=$?
check "no --price-per-hour: exit 2 and says why" '[ $rc = 2 ] && grep -q "never assumes a price" "$WORK/noprice/stderr"'
rc=0; run_bench badprice -- --price-per-hour cheap --ladder 1 || rc=$?
check "a price that is not a number: exit 2" '[ $rc = 2 ]'

# 3. a device that does not come up stops the ladder there, and the devices it started are downed
rc=0; run_bench slots FAKE_UP_FAIL=bench-2 -- --price-per-hour 1 --ladder 1,2 --skip-cold || rc=$?
J=$WORK/slots/out/bench.json
check "slot refusal: exit 0, working phones 1" '[ $rc = 0 ] && [ "$(jq .results.working_phones.value "$J")" = 1 ]'
check "slot refusal: the reason is the reply message" '[ "$(jq -r ".ladder[1].why | test(\"1 of 2 devices came up: you have 6\")" "$J")" = true ]'
check "slot refusal: no cold number when skipped" '[ "$(jq ".results | has(\"first_frame_cold_s\") or has(\"start_cold_s\")" "$J")" = false ]'
check "slot refusal: no device left up" '[ -z "$(ls -A "$WORK/slots/state/up")" ]'

check "slot refusal: an up stop, so working phones is a floor" '[ "$(jq -r .ladder_stop_kind "$J")" = up ]'

# 3a. the kit admits no more devices on this box: a full stop is the box limit under that admission
rc=0; run_bench full3 FAKE_UP_FULL=bench-3 -- --price-per-hour 1 --ladder 1,2,3 --skip-cold --warm-runs 1 || rc=$?
J=$WORK/full3/out/bench.json
check "box full at the top passing rung: stop full, at most 2, cost 0.5 to 0.5" \
  '[ $rc = 0 ] && [ "$(jq -r "[.results.working_phones.value, .ladder_stop_kind, .results.working_phones.drift.at_most, (.results.working_phones.drift.note | test(\"every flow passed at 2\")), .results.cost_per_phone_hour.drift.low, .results.cost_per_phone_hour.drift.high] | @tsv" "$J")" = "$(printf "2\tfull\t2\ttrue\t0.5\t0.5")" ]'
check "box full: no device left up" '[ -z "$(ls -A "$WORK/full3/state/up")" ]'
check "box full: the table shows the range" 'grep -q "^working_phones .*at least 2, at most 2" "$WORK/full3/stdout"'
# the kit admits 3, the ladder jumps from 1 to 4: the counts between were not tried
rc=0; run_bench fullgap FAKE_UP_FULL=bench-4 FAKE_FULL_AT=3 -- --price-per-hour 1 --ladder 1,4 --skip-cold --warm-runs 1 || rc=$?
J=$WORK/fullgap/out/bench.json
check "box full past a ladder gap: at most 3, not tried, cost 0.333 to 1" \
  '[ $rc = 0 ] && [ "$(jq -r "[.ladder_stop_kind, .results.working_phones.value, .results.working_phones.drift.at_most, (.results.working_phones.drift.note | test(\"not tried\")), .results.cost_per_phone_hour.drift.low, .results.cost_per_phone_hour.drift.high] | @tsv" "$J")" = "$(printf "full\t1\t3\ttrue\t0.333\t1")" ]'
# other people hold part of the box: the bench did not fill it, so this is no box limit
rc=0; run_bench fullothers FAKE_UP_FULL=bench-3 FAKE_FULL_AT=3 -- --price-per-hour 1 --ladder 1,3 --skip-cold --warm-runs 1 || rc=$?
check "box full with others on it: an up stop (a floor)" '[ $rc = 0 ] && [ "$(jq -r .ladder_stop_kind "$WORK/fullothers/out/bench.json")" = up ]'
# a full box short of memory while devices start together is no device limit either
# (3 devices came up, as many as the 3.0 in the memory limit: only the limit name tells them apart)
rc=0; run_bench fullmem FAKE_UP_FULL_MEM=bench-4 -- --price-per-hour 1 --ladder 1,4 --skip-cold --warm-runs 1 || rc=$?
check "box full on memory: an up stop, the refusal kept" \
  '[ $rc = 0 ] && [ "$(jq -r "[.ladder_stop_kind, .ladder[1].refusal.limit.name, .ladder[1].up_ok] | @tsv" "$WORK/fullmem/out/bench.json")" = "$(printf "up\tmemory\t3")" ]'
# full at the first rung: no rung passed, and nothing claims flows passed
rc=0; run_bench fullzero FAKE_UP_FULL=bench-2 FAKE_FULL_AT=1 -- --price-per-hour 1 --ladder 2 --skip-cold --warm-runs 1 || rc=$?
J=$WORK/fullzero/out/bench.json
check "full at the first rung: working phones 0, says no rung passed, no cost" \
  '[ $rc = 0 ] && [ "$(jq -r "[.results.working_phones.value, (.results.working_phones.drift.note | test(\"no rung passed\")), (.results.cost_per_phone_hour.value == null)] | @tsv" "$J")" = "$(printf "0\ttrue\ttrue")" ]'

# 3b. the memory guard: rung 8 would need about 9830 MiB of 12288 with a 5000 MiB reserve, so it is not tried
rc=0; run_bench guard -- --price-per-hour 1 --ladder 1,2,8 --skip-cold --reserve-mib 5000 || rc=$?
J=$WORK/guard/out/bench.json
check "guard: exit 0, working phones 2, two rungs tried" '[ $rc = 0 ] && [ "$(jq "[.results.working_phones.value, (.ladder | length)] | @tsv" -r "$J")" = "$(printf "2\t2")" ]'
check "guard: the stop says so, and claims no upper bound" \
  '[ "$(jq -r .ladder_stop_kind "$J")" = guard ] && jq -r .ladder_stopped "$J" | grep -q "memory guard" && [ "$(jq ".results.working_phones.drift.below, .results.cost_per_phone_hour.drift.low" "$J" | sort -u)" = null ]'

# 3c. bad numbers are refused before anything starts
rc=0; run_bench badreserve -- --price-per-hour 1 --ladder 1 --reserve-mib 10% || rc=$?
check "a --reserve-mib that is not MiB: exit 2, nothing started" '[ $rc = 2 ] && ! grep -q " up " "$WORK/badreserve/state/calls.log"'

# 3d. one warm sample has no spread to show
rc=0; run_bench onewarm -- --price-per-hour 1 --skip-ladder --skip-cold --warm-runs 1 || rc=$?
check "one warm sample: drift unknown, not a 0% spread" '[ $rc = 0 ] && [ "$(jq -r .results.first_frame_warm_s.drift "$WORK/onewarm/out/bench.json" | cut -c1-7)" = unknown ]'

# 3d2. the start is what a person waits, from the command to its end. The launch's own clock starts later: here it says 0.1 s of 0.6
rc=0; run_bench wait FAKE_UP_DELAY=0.6 FAKE_FIRST_FRAME=0.1 -- --price-per-hour 1 --ladder 1 --warm-runs 1 || rc=$?
J=$WORK/wait/out/bench.json
check "a start counts from the command, cold, warm and at a rung" \
  '[ $rc = 0 ] && [ "$(jq "[.results.start_cold_s.value, .results.start_warm_s.value, .results.start_under_load_s.value] | map(. >= 0.6 and . < 6) | all" "$J")" = true ]'
check "the launch's own clock keeps its name and its numbers" \
  '[ "$(jq "[.results.first_frame_cold_s.value, .results.first_frame_warm_s.value, .results.first_frame_under_load_s.value] | unique == [0.1]" "$J")" = true ]'
check "each of the two says which clock it is" \
  '[ "$(jq "[(.results | to_entries[] | select(.key | startswith(\"start_\")) | .value.how | test(\"what a person waits\")), (.results | to_entries[] | select(.key | startswith(\"first_frame_\")) | .value.how | test(\"A person waits longer\"))] | length == 6 and all" "$J")" = true ]'

# 3e. an interrupt during a rung's ups (each in its own subshell) leaves nothing up, even an up that would finish after the
# bench exits: the bench stops the frostline calls it started, not only their subshells
mkdir -p "$WORK/intr/state" "$WORK/intr/app.app"
FAKE_STATE="$WORK/intr/state" FAKE_PROC="$WORK/intr/proc" "$HERE/fake/frostline" device list >/dev/null
env PATH="$HERE/fake:$PATH" FAKE_STATE="$WORK/intr/state" FAKE_PROC="$WORK/intr/proc" BENCH_PROC="$WORK/intr/proc" \
  BENCH_ANY_ARCH=1 BENCH_SAMPLE_S=0.2 FAKE_UP_DELAY=3 \
  bash "$BENCH" --app "$WORK/intr/app.app" --out "$WORK/intr/out" --price-per-hour 1 --skip-cold --warm-runs 1 --ladder 2 \
  --baseline-seconds 1 --settle-seconds 0 --background-wait 1 \
  >"$WORK/intr/stdout" 2>"$WORK/intr/stderr" &
bp=$!
for _ in $(seq 1 150); do grep -q "rung 2: up 2 devices" "$WORK/intr/stderr" 2>/dev/null && break; sleep 0.1; done
sleep 0.5
cat "$WORK"/intr/out/raw/*.pid >"$WORK/intr/pids" 2>/dev/null || true
kill -TERM "$bp"
rc=0; wait "$bp" || rc=$?
sleep 4   # longer than the fake up: an orphaned up would mark its device up by now
check "interrupt: exit 130 and no device up after the slow up would have ended" '[ $rc = 130 ] && [ -z "$(ls -A "$WORK/intr/state/up")" ]'
check "interrupt: the frostline calls it was running are gone" \
  '[ -s "$WORK/intr/pids" ] && ! while read -r p; do kill -0 "$p" 2>/dev/null && exit 0; done <"$WORK/intr/pids"'

# 3f. background work that does not end is recorded, not hidden, and the bench still measures
rc=0; run_bench bgbusy FAKE_BG_BUSY=1 -- --price-per-hour 1 --ladder 1 --skip-cold --warm-runs 1 || rc=$?
J=$WORK/bgbusy/out/bench.json
check "busy background: exit 0, recorded idle false with the job, logged" \
  '[ $rc = 0 ] && [ "$(jq -r "[.background.before_warm.idle, .background.before_warm.job, .results.idle_cores_per_device.background_idle] | @tsv" "$J")" = "$(printf "false\tload-order pass\tfalse")" ] && grep -q "background work still running" "$WORK/bgbusy/stderr"'

# 3g. background work that starts before rung 2 only: the numbers read at rung 2 say so, rung 1 does not
rc=0; run_bench bglate FAKE_BG_BUSY_FROM=3 -- --price-per-hour 1 --ladder 1,2 --skip-cold --warm-runs 1 || rc=$?
J=$WORK/bglate/out/bench.json
check "late background work: flagged on the rung-2 numbers, not on rung 1" \
  '[ $rc = 0 ] && [ "$(jq -r "[.ladder[0].background.idle, .ladder[1].background.idle, .results.idle_cores_per_device.background_idle, .results.step_ms_p95.background_idle, .background.before_warm.idle] | @tsv" "$J")" = "$(printf "true\tfalse\tfalse\tfalse\ttrue")" ]'

# 4. the bench refuses to start while devices of yours are up
mkdir -p "$WORK/busy/state/up"; : >"$WORK/busy/state/up/mine"
rc=0; run_bench busy -- --price-per-hour 1 --ladder 1 || rc=$?
check "busy box: exit 2" '[ $rc = 2 ] && grep -q "device(s) of yours are up" "$WORK/busy/stderr"'
check "busy box: your device is not touched" '[ -e "$WORK/busy/state/up/mine" ]'

# 5. --compare: how far each number moved between two records
jq '.results.first_frame_warm_s.value *= 1.5' "$WORK/full/out/bench.json" >"$WORK/b.json"
out=$(bash "$BENCH" --compare "$WORK/full/out/bench.json" "$WORK/b.json")
check "compare: an unchanged number holds" 'grep -q "^working_phones .* holds" <<<"$out"'
check "compare: a 50% move is MOVED" 'grep -q "^first_frame_warm_s .* 50 .*MOVED" <<<"$out"'

# 6. the bench has no price of its own
check "no price literal in bench.sh" '! grep -nE "PRICE=[0-9]|price_per_hour: [0-9]" "$BENCH"'

[ "$fails" = 0 ] && echo "PASS" || { echo "FAILED: $fails"; exit 1; }
