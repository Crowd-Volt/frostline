#!/usr/bin/env bash
# The preview action's run half (preview/action.yml): the app at the base commit, then at the pull request's head, each on a
# device with its flow captured as a review bundle (review/capture.py and pack.py), then review/preview/diff.py over the two
# bundles. Writes FL_OUT/page (index.html, assets/, diff.json, summary.md), FL_OUT/bundles/{base,head} (with FL_DEVICE_TYPES
# {base,head}-TYPE for each), FL_OUT/timings.json,
# and the step outputs verdict, page, bundles and sentence. Exits 0 when the diff was written, whatever it found: the
# action's last step fails the job on a broken head flow, after the page is uploaded.
#
# Each side's app is one of:
#   FL_BASE_APP / FL_HEAD_APP           a simulator .app each (a native app: the pull request's own CI built them)
#   FL_RN_SHELL + FL_BASE_PROJECT / FL_HEAD_PROJECT
#                                       one React Native release build, with each commit's JavaScript put in on Linux
#                                       (frostline rn push, canon/ci/action/rn-push.sh)
# Each side's flow is FL_BASE_FLOW / FL_HEAD_FLOW (a Maestro flow file whose takeScreenshot steps name the states), or the
# default smoke flow: launch the app, let it settle, one state named launch.
# FL_FORWARD names ports of servers on this runner that the app reaches while the device is up (forward.py); FL_BEFORE_FLOW is
# a command run before each run of a flow, to put the app's backend back to one known state.
# FL_DEVICE_TYPES names the devices (iphone-17, ipad-a16): each side's app runs its flow on each of them, one after the other, and the
# page shows them beside each other. Default: one device, the kit's own default type.
set -uo pipefail
. "${BASH_SOURCE[0]%/*}/md.sh"
HERE=$(cd "${BASH_SOURCE[0]%/*}" && pwd)
ROOT=$(cd "$HERE/../../.." && pwd)    # the action's checkout: review/ sits here

fail() {
  echo "::error::$1" >&2
  if [[ ${FL_ERRORS:-} == /* && ! -L $FL_ERRORS && ( ! -e $FL_ERRORS || -f $FL_ERRORS ) ]]; then
    mkdir -p -- "${FL_ERRORS%/*}" && printf '%s\n' "$1" >> "$FL_ERRORS"
  fi
  exit 1
}
out() { [[ -z ${GITHUB_OUTPUT:-} ]] || echo "$1=$2" >> "$GITHUB_OUTPUT"; }
now() { date +%s.%N; }
since() { python3 -c 'import sys; print(round(float(sys.argv[2]) - float(sys.argv[1]), 1))' "$1" "$(now)"; }

[[ ${FL_OUT:-} == /* ]] || fail "FL_OUT must be an absolute path."
work=${FL_WORK:-${RUNNER_TEMP:-/tmp}/frostline-preview-work}
[[ $work == /* ]] || fail "FL_WORK must be an absolute path."
mode=
if [[ -n ${FL_RN_SHELL:-} ]]; then
  [[ -z ${FL_BASE_APP:-}${FL_HEAD_APP:-} ]] || fail "Set base-app and head-app, or rn-shell with base-project and head-project: not both."
  [[ -n ${FL_BASE_PROJECT:-} && -n ${FL_HEAD_PROJECT:-} ]] || fail "rn-shell needs base-project and head-project: the two checkouts, dependencies installed."
  mode=rn
else
  [[ -n ${FL_BASE_APP:-} && -n ${FL_HEAD_APP:-} ]] || fail "Set base-app and head-app (simulator .app folders), or rn-shell with base-project and head-project."
  mode=app
fi
for f in "${FL_BASE_FLOW:-}" "${FL_HEAD_FLOW:-}"; do
  [[ -z $f || -f $f ]] || fail "A flow must be one Maestro flow file: $f is not a file."
done
read -r -a forward <<< "$(tr ',\n' '  ' <<< "${FL_FORWARD:-}")"
for f in "${forward[@]}"; do
  [[ $f =~ ^[1-9][0-9]{0,4}$ ]] && (( f <= 65535 )) || fail "forward takes port numbers, like 3000 or 3000,4000: not $(md_text "$f")"
done
types=() slugs=()
type_slug() { tr -cs 'a-z0-9\n' '-' <<< "${1,,}" | sed 's/^-*//; s/-*$//'; }
while IFS= read -r one; do
  one=$(sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//' <<< "$one")
  [[ -n $one ]] || continue
  [[ $one =~ ^[A-Za-z0-9][A-Za-z0-9\ ._\(\)-]{0,60}$ ]] || fail "device-types takes device types, like iphone-17 or iphone-17, ipad-a16: not $(md_text "$one")"
  for seen in "${types[@]}"; do [[ $(type_slug "$seen") != "$(type_slug "$one")" ]] || fail "device-types names $one twice."; done
  types+=("$one") slugs+=("$(type_slug "$one")")
done <<< "$(tr ',' '\n' <<< "${FL_DEVICE_TYPES:-}")"
mkdir -p "$FL_OUT" "$work"
rm -rf -- "$FL_OUT/page" "$FL_OUT/bundles"
mkdir -p "$FL_OUT/bundles"
started=$(now)
# install: from the action's first step to this one, when the action marks it
install_s=null
[[ -z ${FL_INSTALL_STARTED:-} ]] || install_s=$(since "$FL_INSTALL_STARTED")
declare -A took=()

# pack.py makes the pictures' display copies with ffmpeg, which GitHub's runner images do not ship
if ! command -v ffmpeg > /dev/null; then
  t=$(now)
  sudo -n apt-get install -y -qq --no-install-recommends ffmpeg > /dev/null 2>&1 ||
    { sudo -n apt-get update -qq > /dev/null 2>&1 && sudo -n apt-get install -y -qq --no-install-recommends ffmpeg > /dev/null 2>&1; } ||
    fail "ffmpeg is missing and could not be installed: the review bundles need it."
  took[ffmpeg]=$(since "$t")
fi

# the bundle id from the app's Info.plist (binary or XML), for the smoke flow's appId
bundle_id() {
  python3 -I -c 'import plistlib, sys
with open(sys.argv[1] + "/Info.plist", "rb") as f:
    print(plistlib.load(f)["CFBundleIdentifier"])' "$1"
}
# the app's name as the home screen shows it, for the page's title; nothing when it has none
app_title() {
  python3 -I -c 'import plistlib, sys
with open(sys.argv[1] + "/Info.plist", "rb") as f:
    p = plistlib.load(f)
print(" ".join(str(p.get("CFBundleDisplayName") or p.get("CFBundleName") or "").split())[:80])' "$1" 2> /dev/null || true
}
smoke_flow() {   # APP DEST
  local id
  id=$(bundle_id "$1") || fail "The app has no CFBundleIdentifier in $1/Info.plist."
  [[ $id =~ ^[A-Za-z0-9.-]+$ ]] || fail "The app's bundle id is not a plain bundle id: $(md_text "$id")"
  cat > "$2" << EOF
# the preview's default flow: the app's first screen once it settles
appId: $id
name: Launch
---
- launchApp:
    clearState: true
- waitForAnimationToEnd:
    timeout: 15000
- takeScreenshot: launch
EOF
}

# the app's own localhost:PORT, or the device's address where the kit cannot map that, carried to this runner (forward.py)
forward_pid=
forward_said=
forward_up() {
  (( ${#forward[@]} )) || return 0
  rm -f -- "$work/forward.json"
  python3 -I "$HERE/forward.py" --device "$device" --ready "$work/forward.json" "${forward[@]}" > "$work/forward.log" 2>&1 &
  forward_pid=$!
  until [[ -s $work/forward.json ]]; do
    kill -0 "$forward_pid" 2> /dev/null || break
    sleep 0.2
  done
  grep -q '"ok": true' "$work/forward.json" 2> /dev/null || { cat "$work/forward.log" >&2; fail "The app cannot reach this runner's servers (forward: ${forward[*]}); forward.py's words are above."; }
  if [[ -z $forward_said ]] && grep -q '"localhost": false' "$work/forward.json"; then
    forward_said=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["address"])' "$work/forward.json")
    printf '\n'   # an annotation starts its line, and before-flow's output may have left one open
    echo "::notice::This kit cannot map the app's own localhost: the app reaches this runner's ports ${forward[*]} at $forward_said."
  fi
}
forward_down() {
  [[ -n $forward_pid ]] || return 0
  kill "$forward_pid" 2> /dev/null
  wait "$forward_pid" 2> /dev/null
  forward_pid=
}
trap forward_down EXIT

rn_shell=${FL_RN_SHELL:-}
title=
notes=()
bundles=()
broken() { python3 -I -c 'import json, sys; sys.exit(0 if (json.load(open(sys.argv[1]))).get("flow", {}).get("result") == "broken" else 1)' "$1/bundle.json"; }
broke_line() {
  python3 -I -c 'import json, sys
b = json.load(open(sys.argv[1])).get("flow", {}).get("broke_at") or {}
print(("step %s %s: %s" % (b.get("step", "?"), b.get("cmd") or "", b.get("error") or ""))[:200])' "$1/bundle.json"
}
first_device=pv-$(printf '%s' "${RUNNER_NAME:-runner}-${GITHUB_JOB:-job}" | sha1sum | cut -c1-10)
device=$first_device
# The first launch on a new runner starts iOS without the shared cache: slower, and with several times the memory. When that first
# launch is a large app, its flow runs out of time, and a 16 GiB runner then refuses the app's next launch, since the app is now
# known to need that much (MEASURED 2026-12-22, a 34 MB JavaScript app: "takes about 11.9 GiB", refused in 3 of 4 jobs). So iOS's
# own Settings goes first; the cache is built in the background, while the base's app is made, and is waited for before its launch.
warming=
warm() {
  ! FROSTLINE_DEVICE=$device frostline status --json 2> /dev/null | python3 -I -c 'import json, sys
try:
    ready = json.loads(sys.stdin.read())["shared_cache"]["ready"]
except (ValueError, KeyError, TypeError):
    ready = False
sys.exit(0 if ready else 1)' || return 0
  local t=$(now)
  if FROSTLINE_DEVICE=$device frostline up settings > "$work/up-warm.json"; then
    warming=1
  else
    echo "::warning::the runner's first launch (Settings) failed; the app's own launch does the one-time work instead"
  fi
  FROSTLINE_DEVICE=$device frostline down --wait > /dev/null || true
  took[warm]=$(since "$t")
}
warmed() {
  [[ -n $warming ]] || return 0
  warming=
  local t=$(now)
  frostline wait --for cache-ready --timeout 900 > "$work/cache.json" ||
    echo "::warning::the shared cache was not ready in 900 s; the launches below are slower without it"
  took[cache_wait]=$(since "$t")
}
on_device() {   # INDEX of types: its own device and up's words for it, `on` for a sentence and `k`, which names its files and times
  up_type=() on='' k=$s device=$first_device
  (( ${#types[@]} )) || return 0
  up_type=(--device-type "${types[$1]}")
  (( $1 == 0 )) || device=$first_device-$1
  (( ${#types[@]} > 1 )) || return 0
  on=" on ${types[$1]}"
  k=$s-$(type_slug "${types[$1]}")
}
side() {   # base|head: make the app, then capture its flow on each device and pack the bundles; prints nothing, adds to bundles_<side>
  local s=$1 app project flow rev t answer
  t=$(now)
  if [[ $mode == rn ]]; then
    project=$([[ $s == base ]] && echo "$FL_BASE_PROJECT" || echo "$FL_HEAD_PROJECT")
    answer=$(mktemp)
    # the action's own rn push step, once per side; it writes its app to a step-output file of our own
    FL_APP='' FL_RN_SHELL=$rn_shell FL_RN_PROJECT=$project FL_RN_OUT="$work/rn-$s" GITHUB_OUTPUT=$answer \
      FL_RN_ENTRY_FILE=${FL_RN_ENTRY_FILE:-} FL_RN_HERMESC=${FL_RN_HERMESC:-} bash "$HERE/rn-push.sh" ||
      fail "The $s commit's JavaScript did not go into rn-shell (rn push above). A native change needs a new shell from a Mac."
    app=$(sed -n 's/^app=//p' "$answer" | tail -1)
    rm -f -- "$answer"
    # the base's app records the native code it fits: as the head's shell, a native change in the pull request stops the push
    [[ $s != base ]] || rn_shell=$app
    took[rn_push_$s]=$(since "$t")
  else
    app=$([[ $s == base ]] && echo "$FL_BASE_APP" || echo "$FL_HEAD_APP")
  fi
  app=${app%/}
  [[ -d $app && $app == *.app ]] || fail "The $s app must be a simulator .app folder: $app"
  title=$(app_title "$app")   # the head's comes last
  frostline app add "$app" --name "preview-$s" --no-warm > "$work/add-$s.json" || fail "frostline app add refused the $s app ($app)."
  flow=$([[ $s == base ]] && echo "${FL_BASE_FLOW:-}" || echo "${FL_HEAD_FLOW:-}")
  if [[ -z $flow ]]; then
    flow="$work/smoke-$s.yaml"
    smoke_flow "$app" "$flow"
  fi
  rev=$([[ $s == base ]] && echo "${FL_BASE_REV:-}" || echo "${FL_HEAD_REV:-}")
  # a run that broke goes once more: the first launch on a new runner does one-time work, and a flow's first wait can run
  # out during it (MEASURED 12-21: the base's first flow took 110 s and its 60 s wait for the first screen broke). The page
  # says when a side needed its second run.
  warmed
  local i on k up_type
  for (( i = 0; i < (${#types[@]} ? ${#types[@]} : 1); i++ )); do
    on_device "$i"
    run_flow
  done
  took[$s]=$(since "$t")
}
run_flow() {   # one side on one device: side()'s words, and on_device()'s
  local try t2 rc refused bid
  for try in 1 2; do
    if [[ -n ${FL_BEFORE_FLOW:-} ]]; then
      t2=$(now)
      FL_SIDE=$s FL_DEVICE_TYPE=${up_type[1]:-} bash -eo pipefail -c "$FL_BEFORE_FLOW" || fail "before-flow failed before the $s flow$on (its output is above)."
      took[before_$k]=$(since "$t2")
    fi
    t2=$(now)
    # one clock on every picture (9:41, full bars): a time that differs between before and after is no change of the app
    if ! FROSTLINE_DEVICE=$device frostline up "preview-$s" --status-bar-941 "${up_type[@]}" > "$work/up-$k.json"; then
      refused=$(grep -o '"message":"[^"]*"' "$work/up-$k.json" | head -1 | cut -d'"' -f4)
      (( try == 2 )) || fail "frostline up for the $s app$on failed: $refused"
      # the first run's bundle is still there: its page shows the step that broke
      notes+=(--note "The $s app did not start a second time$on ($refused): what follows is its first run.")
      echo "::warning::the $s app did not start a second time$on: $refused"
      try=1
      break
    fi
    took[up_$k]=$(since "$t2")
    forward_up
    t2=$(now)
    rm -rf -- "$work/capture-$k"
    # no clips: the page shows states, and a take costs memory on a small runner
    FROSTLINE_DEVICE=$device python3 -I "$ROOT/review/capture.py" "$flow" --out "$work/capture-$k" --no-record
    rc=$?
    took[flow_$k]=$(since "$t2")
    bid=$(python3 -I "$ROOT/review/pack.py" "$work/capture-$k" --into "$work/store" --app-name "preview-$s" \
        --revision "${rev:-unknown}" --repo "${GITHUB_REPOSITORY:-}" --label "$s" --host "github-${RUNNER_ARCH:-}" --app "$app") ||
      fail "review/pack.py could not make the $s bundle$on (its error is above; the flow needs a takeScreenshot step)."
    if [[ -n $forward_pid ]] && ! kill -0 "$forward_pid" 2> /dev/null; then
      notes+=(--note "The app lost this runner's servers during the $s flow$on: $(tail -1 "$work/forward.log" | cut -c1-200).")
      echo "::warning::the app lost this runner's servers during the $s flow$on: $(tail -1 "$work/forward.log" | cut -c1-200)"
    fi
    forward_down
    FROSTLINE_DEVICE=$device frostline down --wait > /dev/null || true
    broken "$work/store/$bid" || break
    if (( try == 1 )); then
      notes+=(--note "The $s flow broke on its first run$on ($(broke_line "$work/store/$bid")) and was run once more.")
      echo "::warning::the $s flow broke on its first run$on ($(broke_line "$work/store/$bid" | tr '\r\n' '  ')); running it once more"
    fi
  done
  cp -a -- "$work/store/$bid" "$FL_OUT/bundles/$k"
  bundles+=("--$s" "$FL_OUT/bundles/$k")   # diff.py pairs the first --base with the first --head
  took[tries_$k]=$try
}

# a device this kit does not have is said now, not after the app was made and iOS started; a kit whose list cannot be read says it at `up`
if (( ${#types[@]} )); then
  unknown=$(frostline device types --json 2> /dev/null | python3 -I -c 'import json, re, sys
key = lambda t: re.sub("[^a-z0-9]+", "", str(t).lower())
try:
    rows = json.loads(sys.stdin.read())["types"]
    known = {key(n) for r in rows for n in (r["id"], r["name"], *(r.get("covers") or []))}
    ids = [r["id"] for r in rows if not r.get("requires_runtime")]
except (ValueError, KeyError, TypeError):
    sys.exit()
for t in sys.argv[1:]:
    if key(t) not in known:
        print("this kit has no device %s. It has: %s" % (t, ", ".join(ids)))
        break' "${types[@]}")
  [[ -z $unknown ]] || fail "device-types: $unknown"
fi

warm
side base
side head

t=$(now)
ignore=()
while IFS= read -r re; do [[ -z $re ]] || ignore+=(--ignore "$re"); done <<< "${FL_IGNORE:-}"
answer=$(python3 -I "$ROOT/review/preview/diff.py" "${bundles[@]}" --out "$FL_OUT/page" \
  "${ignore[@]}" "${notes[@]}" --pr-url "${FL_PR_URL:-}" --run-url "${FL_RUN_URL:-}" --repo-url "${FL_REPO_URL:-}" "--title=$title") || fail "review/preview/diff.py could not compare the two bundles."
took[diff]=$(since "$t")
read_answer() { python3 -I -c 'import json, sys; print(json.loads(sys.stdin.read())[sys.argv[1]])' "$1" <<< "$answer"; }

{
  printf '{"install_s": %s, "preview_s": %s' "$install_s" "$(since "$started")"
  for name in "${!took[@]}"; do printf ', "%s_s": %s' "$name" "${took[$name]}"; done
  printf '}\n'
} > "$FL_OUT/timings.json"
python3 -I -c 'import json, sys
t = json.load(open(sys.argv[1]))
on = sys.argv[2:]   # with several devices, each one its own rows
each = lambda side, what: [("%s: %s, %s" % (side.capitalize(), what, d), "%s_%s-%s_s" % (what, side, d)) for d in on]
rows = [("Install", "install_s"), ("First launch on the runner", "warm_s"), ("Waiting for the shared cache", "cache_wait_s"), ("Base: rn push", "rn_push_base_s"), ("Base: up", "up_base_s"), ("Base: flow", "flow_base_s"),
        *[r for pair in zip(each("base", "up"), each("base", "flow")) for r in pair],
        ("Base, all", "base_s"), ("Head: rn push", "rn_push_head_s"), ("Head: up", "up_head_s"), ("Head: flow", "flow_head_s"),
        *[r for pair in zip(each("head", "up"), each("head", "flow")) for r in pair],
        ("Head, all", "head_s"), ("Diff", "diff_s")]
print("\n<details><summary>Timings</summary>\n\n| Phase | Seconds |\n| --- | --- |")
for name, k in rows:
    if t.get(k) is not None:
        print("| %s | %s |" % (name, t[k]))
print("\n</details>")' "$FL_OUT/timings.json" "${slugs[@]}" >> "$FL_OUT/page/summary.md"
cat "$FL_OUT/timings.json"

out verdict "$(read_answer verdict)"
out sentence "$(read_answer sentence | tr '\r\n' '  ')"
out page "$FL_OUT/page"
out bundles "$FL_OUT/bundles"
