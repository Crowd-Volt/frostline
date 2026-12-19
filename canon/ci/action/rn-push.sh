#!/usr/bin/env bash
# The action's React Native step: put the project's JavaScript into the release build a Mac made once (rn-shell), with
# `frostline rn push --out`, and hand the finished app to the tests as their app. Writes the step output app. A native
# change since that build stops the job with the push's own words: it needs a new Mac build.
set -uo pipefail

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

[[ ${FL_RN_OUT:-} == /* ]] || fail "FL_RN_OUT must be an absolute path."
[[ -z ${FL_APP:-} ]] || fail "Set app or rn-shell, not both: with rn-shell the tests drive the app the push makes."
shell=${FL_RN_SHELL%/}
[[ -d $shell && $shell == *.app ]] || fail "rn-shell must be a simulator .app folder: the Release build for the arm64 simulator."
project=${FL_RN_PROJECT:-.}
[[ -f $project/package.json ]] || fail "rn-project must be the React Native project folder, with its package.json."
[[ -d $project/node_modules ]] || fail "Install the project's dependencies (npm ci) in $project before this action."

args=(rn push --shell "$shell" --project "$project" --out "$FL_RN_OUT/$(basename "$shell")")
[[ -z ${FL_RN_ENTRY_FILE:-} ]] || args+=(--entry-file "$FL_RN_ENTRY_FILE")
if [[ -n ${FL_RN_HERMESC:-} ]]; then
  args+=(--hermesc "$FL_RN_HERMESC")
elif [[ $(uname -m) == aarch64 ]] && ! command -v qemu-x86_64-static > /dev/null && ! command -v qemu-x86_64 > /dev/null; then
  # npm's React Native ships its Hermes compiler for x86-64 Linux only: rn push runs it under qemu-user
  echo "Installing qemu-user-static for React Native's x86-64 Hermes compiler"
  sudo apt-get install -y -qq qemu-user-static > /dev/null ||
    { sudo apt-get update -qq > /dev/null && sudo apt-get install -y -qq qemu-user-static > /dev/null; } ||
    fail "Could not install qemu-user-static; build hermesc for arm64 and pass it as rn-hermesc."
fi

mkdir -p "$FL_RN_OUT"
answer=$(frostline "${args[@]}" --json)
rc=$?
# one JSON answer: ok, app and native; or error, message and, for a native change, the changes
read_answer() {
  python3 -c 'import json, sys
try:
    a = json.loads(sys.stdin.read().strip().splitlines()[-1])
except (ValueError, IndexError):
    a = {}
print(a.get(sys.argv[1]) if not isinstance(a.get(sys.argv[1]), list) else "; ".join(a[sys.argv[1]]))' "$1" <<< "$answer"
}
if [[ $rc != 0 || $(read_answer ok) != True ]]; then
  message=$(read_answer message)
  [[ $message != None ]] || message="frostline rn push exited $rc with no answer; its output is above"
  fail "rn push: $message"
fi
if [[ $(read_answer native) == recorded ]]; then
  echo "::notice::rn-shell had no record of the native code it was built from, so this run recorded the project's." \
    "Use the app this step made (output rn-app) as rn-shell later, and a native change will stop the job."
fi
app=$(read_answer app)
echo "rn push: $(read_answer files) files replaced; export $(read_answer export_s) s, Hermes $(read_answer compile_s) s"
out app "$app"
