#!/usr/bin/env bash
# The action's test half: the XCTest products, then the flows, then a short recording of one flow. Writes FL_OUT/summary.md
# (the job summary, which summary.sh writes, and the pull request comment) and the step outputs result, recording and
# flow-recorded. Exits 0 even when a test fails: the action's last step fails the job, after the results are uploaded and
# the comment is posted.
set -uo pipefail
here=$(cd -- "${BASH_SOURCE[0]%/*}" && pwd)
. "$here/md.sh"   # md_text: untrusted names into the summary

# a refusal is also kept for the job summary (summary.sh): FL_ERRORS, when the action names one, and never through a link
# or into what is not a plain file
fail() {
  echo "::error::$1" >&2
  if [[ ${FL_ERRORS:-} == /* && ! -L $FL_ERRORS && ( ! -e $FL_ERRORS || -f $FL_ERRORS ) ]]; then
    mkdir -p -- "${FL_ERRORS%/*}" && printf '%s\n' "$1" >> "$FL_ERRORS"
  fi
  exit 1
}
out() { [[ -z ${GITHUB_OUTPUT:-} ]] || echo "$1=$2" >> "$GITHUB_OUTPUT"; }
# the release name, from the JSON answer (`frostline --version` is one line of text unless --json asks)
release() {
  frostline version --json 2>/dev/null | python3 -c 'import json, sys
try:
    print(json.load(sys.stdin).get("release") or "?")
except ValueError:
    print("?")'
}
[[ ${FL_OUT:-} == /* && ${FL_REC_DIR:-} == /* ]] || fail "FL_OUT and FL_REC_DIR must be absolute paths."
[[ -n ${FL_XCT_PRODUCTS:-}${FL_FLOWS:-} ]] || fail "Set flows, xctest-products or both."
[[ -z ${FL_FLOWS:-} || -n ${FL_APP:-} ]] || fail "flows need app: the simulator build (.app) they drive."
[[ ${FL_DEVICES:-1} =~ ^[1-8]$ ]] || fail "devices must be 1 to 8."
[[ ${FL_RECORD_SECONDS:-0} =~ ^[0-9]+$ ]] || fail "record-seconds must be a whole number."
FL_XCT_TARGETS=${FL_XCT_TARGETS:-}
[[ $FL_XCT_TARGETS != */* && $FL_XCT_TARGETS != *..* ]] || fail "xctest-targets must be names of test targets, one a line."
[[ -z ${FL_XCT_TARGETS//[[:space:]]/} || -n ${FL_XCT_PRODUCTS:-} ]] || fail "xctest-targets needs xctest-products."
[[ ${FL_XCT_DEVICES:-1} =~ ^[1-8]$ ]] || fail "xctest-devices must be 1 to 8."
[[ ${FL_XCT_ITERATIONS:-1} =~ ^([1-9]|1[0-9]|20)$ ]] || fail "xctest-iterations must be 1 to 20."
[[ ${FL_XCT_ITERATIONS:-1} == 1 || -n ${FL_XCT_PRODUCTS:-} ]] || fail "xctest-iterations needs xctest-products."
[[ ${FL_XCT_COVERAGE:-false} == @(true|false) ]] || fail "xctest-coverage must be true or false."
[[ ${FL_XCT_COVERAGE:-false} == false || -n ${FL_XCT_PRODUCTS:-} ]] || fail "xctest-coverage needs xctest-products."
export FL_XCT_SHARD=${FL_XCT_SHARD:-}
[[ -z $FL_XCT_SHARD || $FL_XCT_SHARD =~ ^[1-9][0-9]*/[1-9][0-9]*$ ]] || fail "xctest-shard must be I/N, for example 1/3."
[[ ${FL_XCT_DEVICES:-1} == 1 && -z $FL_XCT_SHARD${FL_XCT_TIMINGS:-} || -n ${FL_XCT_PRODUCTS:-} ]] || fail "xctest-devices, xctest-shard and xctest-timings need xctest-products."
[[ -z $FL_XCT_SHARD || -z ${FL_FLOWS:-} ]] || fail "xctest-shard splits XCTest only, and every job of the matrix would run all the flows: give flows a job of their own."
# the phone and the iOS that every device of this run is, in frostline's own words (install.sh preflight has read them)
phone=() on=
[[ -z ${FL_DEVICE_TYPE:-} ]] || { phone+=(--device-type "$FL_DEVICE_TYPE"); on=" on $(md_text "$FL_DEVICE_TYPE")"; }
[[ -z ${FL_RUNTIME:-} ]] || { phone+=(--runtime "$FL_RUNTIME"); on+=", iOS $(md_text "$FL_RUNTIME")"; }
mkdir -p "$FL_OUT"
rows=() failed=0 notes=() reds=()

# count testcases and failures in a JUnit file: "total failed"
junit_counts() {
  local total bad
  total=$(grep -o '<testcase[ >]' "$1" 2>/dev/null | wc -l)
  bad=$(grep -oE '<(failure|error)[ >]' "$1" 2>/dev/null | wc -l)
  echo "$total $bad"
}
row() {   # name, rc, junit (may be absent), seconds
  local status counts total=1 bad=0
  if [[ -f $3 ]]; then read -r total bad <<< "$(junit_counts "$3")"; fi
  if [[ $2 == 0 && $bad == 0 ]]; then status=passed; else status=failed; failed=1; ((bad == 0)) && bad=$total; fi
  rows+=("| $1 | $status | $((total - bad)) / $total | $4 s |")
  # each failed test with its reason, and one that passed only when it ran again; and on its line in the pull request, below
  if [[ -f $3 ]] && { [[ $status == failed ]] || grep -q '<flakyFailure' "$3"; }; then
    while IFS= read -r note; do [[ -z $note ]] || notes+=("$note"); done < <(python3 -I "$here/failures.py" notes "$1" "$3")
    reds+=("$3")
  fi
}

# the test targets of the products' only .xctestrun, one a line; nothing when there is one alone, or when frostline has to say what is wrong
xct_targets() {
  python3 -I - "$1" <<'PY'
import glob, os, plistlib, sys
found = [sys.argv[1]] if sys.argv[1].endswith('.xctestrun') else [f for f in glob.glob(os.path.join(glob.escape(sys.argv[1]), '*.xctestrun')) if not os.path.basename(f).startswith('._')]
try:
    with open(found[0], 'rb') as file:
        said = plistlib.load(file)
    configurations = [c for c in said.get('TestConfigurations', []) if c.get('IsEnabled', True)]
    names = [t['BlueprintName'] for c in configurations for t in c['TestTargets']] or [n for n, t in said.items() if isinstance(t, dict) and 'TestBundlePath' in t]
except Exception:
    sys.exit()
names = list(dict.fromkeys(names))
if len(found) == 1 and len(names) > 1 and not any('/' in n or '..' in n or '\n' in n for n in names):
    print('\n'.join(names))
PY
}

if [[ -n ${FL_XCT_PRODUCTS:-} ]]; then
  # one run for each target named, one a line; none named: each that the products have
  products=$FL_XCT_PRODUCTS xctestrun=()
  if [[ $products == *.xctestrun ]]; then   # one test plan of several: the folder holds a file for each
    xctestrun=(--xctestrun "$products") products=$(dirname -- "$products")
  fi
  mapfile -t targets < <(sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//; /^$/d' <<< "$FL_XCT_TARGETS")
  ((${#targets[@]})) || mapfile -t targets < <(xct_targets "$FL_XCT_PRODUCTS")
  ((${#targets[@]})) || targets=('')
  # one device: what the run leaves (its summary, its log, the pictures of failed UI tests) goes to the results as well
  split=()   # several devices, or one shard of a matrix: the call then has a results folder of its own
  if (( ${FL_XCT_DEVICES:-1} > 1 )) || [[ -n $FL_XCT_SHARD ]]; then
    split=(--devices "${FL_XCT_DEVICES:-1}" ${FL_XCT_SHARD:+--shard "$FL_XCT_SHARD"})
    if [[ -n ${FL_XCT_TIMINGS:-} && -f $FL_XCT_TIMINGS ]]; then
      split+=(--timings "$FL_XCT_TIMINGS")
    elif [[ -n ${FL_XCT_TIMINGS:-} ]]; then   # the first run has none; shards that disagree about it are found by the report
      notes+=("- no timings of an earlier run: the test classes are shared out by their number of tests")
    fi
  fi
  [[ ${FL_XCT_COVERAGE:-false} == false ]] || split+=(--enable-code-coverage)
  again=()
  (( ${FL_XCT_ITERATIONS:-1} == 1 )) || again=(--retry-tests-on-failure --test-iterations "$FL_XCT_ITERATIONS")
  for target in "${targets[@]}"; do
    dir=$FL_OUT/xctest${target:+/$target}
    mkdir -p -- "$dir"
    [[ ${#split[@]} == 0 ]] || rm -rf -- "$dir/parts" "$dir/summary.json"   # of an earlier use of the action in this job
    if [[ ${#split[@]} == 0 ]]; then
      rm -rf -- "$dir/run"
      mkdir -p -- "$dir/run"
      left=(--evidence-dir "$dir/run")
    else
      left=("${split[@]}" --output "$dir")
    fi
    t=$SECONDS
    frostline test xctest "$products" "${xctestrun[@]}" ${target:+--target "$target"} "${phone[@]}" "${left[@]}" "${again[@]}" --junit "$dir/junit.xml"
    rc=$?   # before md_text's own answer takes its place
    row "XCTest${target:+ $(md_text "$target")}" "$rc" "$dir/junit.xml" $((SECONDS - t))
    if [[ ${FL_XCT_COVERAGE:-false} == true ]]; then
      notes+=("- XCTest${target:+ $(md_text "$target")}: $(md_text "$(python3 -I - "$dir/summary.json" <<'PY'
import json, sys
try:
    s = json.load(open(sys.argv[1]))
    c = s.get('coverage')
    print('code coverage %.1f %% of %d lines (lcov.info in the results)' % (c['percent'], c['lines']) if c else '; '.join(n for n in s.get('notes') or [] if 'coverage' in n) or 'no code coverage')
except Exception:
    print('no code coverage: the run left no summary')
PY
)")")
    fi
  done
fi

app_name=
if [[ -n ${FL_FLOWS:-} ]]; then
  [[ -d $FL_APP && $FL_APP == *.app ]] || fail "app must be a simulator .app folder."
  # --no-warm: the first `up` below does the app's one-time work; a warm-up launch here only doubles it (probe 12-15: 153 s
  # spent, then bounded out, on a 2 vCPU runner)
  frostline app add "$FL_APP" --no-warm || fail "frostline app add refused $FL_APP."
  app_name=$(basename "$FL_APP" .app)
fi

# A folder of flows is a suite: its flows run on FL_DEVICES devices and write junit.xml. One flow file runs on the
# recorded device below, so a single flow is not run twice.
record_flow=
if [[ -n ${FL_FLOWS:-} && -d $FL_FLOWS ]]; then
  t=$SECONDS
  frostline test flow "$FL_FLOWS" --app "$app_name" --devices "${FL_DEVICES:-1}" "${phone[@]}" --output "$FL_OUT/flows"
  row Flows $? "$FL_OUT/flows/junit.xml" $((SECONDS - t))
  record_flow=${FL_RECORD_FLOW:-}
  if [[ -z $record_flow ]]; then
    record_flow=$(find "$FL_FLOWS" -maxdepth 1 -type f \( -name '*.yaml' -o -name '*.yml' \) ! -name 'config.y*ml' | sort | head -1)
  fi
elif [[ -n ${FL_FLOWS:-} ]]; then
  [[ -f $FL_FLOWS ]] || fail "flows must be a flow file or a folder of flows."
  record_flow=$FL_FLOWS
fi

# The recording: the app up on one device, a background take, one flow on that live device, the take ended.
recording=
if [[ -n $record_flow ]]; then
  single=$([[ $record_flow == "${FL_FLOWS:-}" ]] && echo 1 || echo 0)
  # a folder of its own for each run: the recorder refuses one it recorded into before, even once that is deleted, and a
  # self-hosted runner has the same temp folder in every job (as review/capture.py)
  rec="$FL_OUT/recording-$(date +%s%N)"
  t=$SECONDS
  # bg-idle 12-18 (root's ruling): after the suite, its devices stay as warm standbys, so the recording's up was not the
  # account's first device and could not stop the shared-cache build ("the box is full: 0.0 GiB is free over the reserve of
  # 8.4 GiB"). A hosted runner's box is this job's alone: take every device down first. A self-hosted box may hold other
  # devices of this account (below), so there it is left to the refusal, which names the fix.
  if [[ $single == 0 && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]; then
    frostline down --all --wait > /dev/null || notes+=("- the suite's devices did not go down before the recording")
  fi
  # a device of this runner's own: the box may hold other devices (a review take-over pool, another runner), which a
  # solo launch waits for and `down --all` would stop. One name per runner, not per run: `down` leaves the device a warm
  # standby (probe 12-16), which the runner's next job reuses instead of each run leaving one behind.
  FROSTLINE_DEVICE=ci-$(printf '%s' "${RUNNER_NAME:-runner}-${FL_JOB:-job}" | sha1sum | cut -c1-10)
  export FROSTLINE_DEVICE
  # the runner's last job left this device: its app starts on its own first page, not where that job left it (settings and files stay)
  FROSTLINE_KEPT_SCENE=0 frostline up "$app_name" "${phone[@]}" > "$FL_OUT/up.json" ||
    fail "frostline up $app_name failed: $(grep -o '"message":"[^"]*"' "$FL_OUT/up.json" | head -1 | cut -d'"' -f4)"
  # record --video needs ffmpeg, which GitHub's runner images do not ship
  if (( ${FL_RECORD_SECONDS:-0} > 0 )) && ! command -v ffmpeg > /dev/null; then
    t2=$SECONDS
    if sudo -n apt-get install -y -qq --no-install-recommends ffmpeg > /dev/null 2>&1 ||
      { sudo -n apt-get update -qq > /dev/null 2>&1 && sudo -n apt-get install -y -qq --no-install-recommends ffmpeg > /dev/null 2>&1; }; then
      echo "ffmpeg installed in $((SECONDS - t2)) s"
    else
      notes+=("- no recording: ffmpeg is missing and could not be installed")
    fi
  fi
  review=false
  if [[ ${FL_REVIEW:-false} == true ]]; then
    if [[ -f $GITHUB_ACTION_PATH/review/capture.py ]]; then
      review=true
    else
      notes+=("- no review bundle: this build of the action does not ship review/; the flow is recorded as usual")
    fi
  fi
  if [[ $review == true ]]; then
    # a review bundle (review/FORMAT.md): named states, their trees, the actions and clips, for a link with no device
    review_cap="$FL_OUT/review-capture"
    python3 "$GITHUB_ACTION_PATH/review/capture.py" "$record_flow" --out "$review_cap" --fps 30
    rc=$?
    review_store="${RUNNER_TEMP:-/tmp}/frostline-review"
    if bid=$(python3 "$GITHUB_ACTION_PATH/review/pack.py" "$review_cap" --into "$review_store" \
        --app-name "$app_name" --revision "${FL_REVIEW_REVISION:-${GITHUB_SHA:-unknown}}" --repo "${GITHUB_REPOSITORY:-}" \
        ${FL_REVIEW_BASE:+--base "$FL_REVIEW_BASE"} \
        --label "${GITHUB_HEAD_REF:-${GITHUB_REF_NAME:-}}" --host "github-${RUNNER_ARCH:-}" ${FL_APP:+--app "$FL_APP"}); then
      out review-bundle "$review_store/$bid"
    else
      notes+=("- no review bundle: review/pack.py failed (its error is in the step log; a flow needs takeScreenshot steps to name states)")
    fi
  else
    if (( ${FL_RECORD_SECONDS:-0} > 0 )) && command -v ffmpeg > /dev/null; then
      if ! frostline record "$rec" --background --video --seconds "$FL_RECORD_SECONDS" --fps 15 --quiet > "$rec.json"; then
        cat -- "$rec.json" >&2
        why=$(grep -o '"message":"[^"]*"' "$rec.json" | head -1 | cut -d'"' -f4)
        notes+=("- the recording did not start${why:+: $(md_text "$why")}")
      fi
      rm -f -- "$rec.json"
    fi
    frostline test flow "$record_flow" --output "$FL_OUT/recorded-flow"
    rc=$?
  fi
  if [[ $review != true ]] && (( ${FL_RECORD_SECONDS:-0} > 0 )) && command -v ffmpeg > /dev/null; then
    frostline record --stop "$rec" > /dev/null || true
    # the video alone leaves the runner, under a name unique in the run (an unarchived artifact is named by its file)
    if [[ -f $rec/video.mp4 ]]; then
      mkdir -p "$FL_REC_DIR"
      recording="$FL_REC_DIR/frostline-${FL_JOB:-job}-${GITHUB_RUN_ATTEMPT:-1}.mp4"
      mv -- "$rec/video.mp4" "$recording"
    fi
    rm -rf -- "$rec"
  fi
  frostline down --wait > /dev/null || true
  if (( single )); then
    row "Flow $(md_text "$(basename "$record_flow")")" $rc - $((SECONDS - t))
  elif (( rc != 0 )); then
    notes+=("- the recorded run of $(md_text "$(basename "$record_flow")") failed")
  fi
  out flow-recorded "$(basename "$record_flow")"
fi
out recording "$recording"

{
  if (( failed )); then echo "### ❌ iOS tests failed$on"; else echo "### ✅ iOS tests passed$on"; fi
  echo
  echo "| Run | Result | Passed | Time |"
  echo "| --- | --- | --- | --- |"
  printf '%s\n' "${rows[@]}"
  if (( ${#notes[@]} )); then echo; printf '%s\n' "${notes[@]}"; fi
  echo
  echo "Frostline $(release), on $(grep -m1 '^CPU part' /proc/cpuinfo | awk '{print "CPU part " $NF}'), $(nproc) vCPU."
} > "$FL_OUT/summary.md"
((${#reds[@]} == 0)) || python3 -I "$here/failures.py" annotations "${reds[@]}"
result=$([[ $failed == 0 ]] && echo passed || echo failed)
if [[ -n $FL_XCT_SHARD ]]; then   # what the report over all shards checks each job by (report.py)
  FL_RESULT=$result python3 -I -c 'import json, os, sys
e = os.environ
print(json.dumps({"shard": e["FL_XCT_SHARD"], "result": e["FL_RESULT"], "job": e.get("FL_JOB", "") + "/" + e.get("FL_JOB_INDEX", ""),
                  "attempt": int(e.get("GITHUB_RUN_ATTEMPT") or 1), "targets": sys.argv[1:]}))' ${targets[@]+"${targets[@]}"} > "$FL_OUT/shard.json"
fi
out result "$result"
