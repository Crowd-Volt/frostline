#!/usr/bin/env bash
# The ParityLab pull request job's steps (.github/workflows/paritylab.yml), on a throwaway GitHub-hosted arm64 runner.
#   paritylab.sh build    start the Go builds in the background, beside the install
#   paritylab.sh kit      put this checkout into the installed release kit (pr_kit.py), restart the core
#   paritylab.sh check    fetch the release's sample app and run gate.py against the Mac's recordings
#   paritylab.sh report   list the changed files the device did not run
# This script, pr_kit.py and gate.py with its floor are the base commit's (the workflow takes them out of it); what they put
# in the kit is FL_REPO, the pull request's checkout.
# Needs RUNNER_TEMP, FL_REPO, FL_RELEASE (the kit's tag) and, for kit, FL_BASE (the pull request's base commit).
set -euo pipefail
JUDGE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
ROOT=${FL_REPO:?}
fail() { echo "::error::$1" >&2; exit 1; }
[[ ${RUNNER_TEMP:-} == /* ]] || fail "RUNNER_TEMP must be an absolute path."
[[ ${FL_RELEASE:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9._+-]*$ ]] || fail "FL_RELEASE must be a release tag."
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
work=$RUNNER_TEMP/paritylab
built=$work/built
pr_kit=$JUDGE/canon/ci/action/pr_kit.py

go_builds() {
  bash "$ROOT/canon/go/cmd/frostline-core/build.sh" "$built/frostline-core"
  bash "$ROOT/canon/go/cmd/frostline/build.sh" "$built" linux-arm64
}

build() {
  mkdir -p "$built"
  nohup bash "${BASH_SOURCE[0]}" build-now > "$work/build.log" 2>&1 < /dev/null &
  echo "the Go builds run beside the install (pid $!)"
}

build_now() {
  local code=0 t=$SECONDS
  (go_builds) || code=$?
  echo "go builds: exit $code after $((SECONDS - t)) s"
  echo "$code" > "$work/build.exit"
}

kit() {
  local t=$SECONDS
  # the builds are bounded: a compile that hangs must not use up the job
  timeout 300 bash -c 'until [[ -f $1 ]]; do sleep 1; done' _ "$work/build.exit" || fail "The Go builds did not finish."
  cat "$work/build.log"
  [[ $(cat "$work/build.exit") == 0 ]] || fail "canon/go does not build: see this step's log."
  echo "waited $((SECONDS - t)) s for the builds"
  python3 -B "$pr_kit" plan --repo "$ROOT" --release "$FL_RELEASE" --base "${FL_BASE:?}" > "$work/plan.json"
  cat "$work/plan.json"
  sudo --preserve-env=RUNNER_ENVIRONMENT python3 -B "$pr_kit" apply --repo "$ROOT" --plan "$work/plan.json" --built "$built"
  # from before the first program of the changed kit starts, to the end of the device run (report)
  sudo nohup python3 -B "$JUDGE/canon/ci/action/opened.py" /opt/frostline "$work/opened.txt" > "$work/opened.log" 2>&1 < /dev/null &
  timeout 30 bash -c 'until [[ -f $1 ]]; do sleep 0.2; done' _ "$work/opened.txt.ready" || { cat "$work/opened.log"; fail "The file watch did not start."; }
  systemctl --user restart frostline-core.service
  frostline --version
}

report() {
  touch "$work/opened.txt.stop"
  if ! timeout 30 bash -c 'until [[ -f $1 ]]; do sleep 0.2; done' _ "$work/opened.txt"; then
    cat "$work/opened.log"
    : > "$work/opened.none"    # nothing is known to have run, so every changed script is listed
  fi
  local list=$work/opened.txt count
  [[ -f $list ]] || list=$work/opened.none
  python3 -B "$pr_kit" report --plan "$work/plan.json" --opened "$list" > "$work/not-run.json"
  count=$(jq length "$work/not-run.json")
  echo "changed files the device did not run: $count"
  jq -r 'to_entries[] | "  \(.key): \(.value)"' "$work/not-run.json"
  [[ -z ${GITHUB_OUTPUT:-} ]] || echo "not_run=$count" >> "$GITHUB_OUTPUT"
  (( count > 0 )) || return 0
  echo "::warning::$count changed files of this pull request did not run on the device"
  [[ -z ${GITHUB_STEP_SUMMARY:-} ]] || {
    printf '### Not tested: %s changed files did not run on the device\n\n```text\n' "$count"
    jq -r 'to_entries[:200][] | "\(.key): \(.value)"' "$work/not-run.json"
    printf '```\n'
  } >> "$GITHUB_STEP_SUMMARY"
}

check() {
  # the app comes from the release, checked against the SHA256SUMS whose signature install.sh has verified
  local app sums
  mkdir -p "$work/app"
  gh release download "$FL_RELEASE" --repo "${FL_REPOSITORY:-crowd-volt/frostline}" -p 'frostline-sample-paritylab-*.tar.gz' --dir "$work/app" --clobber
  app=("$work"/app/frostline-sample-paritylab-*.tar.gz)
  sums=$(cd "$work/app" && sha256sum -- "$(basename "${app[0]}")")
  grep -Fqx -- "$sums" "$RUNNER_TEMP/frostline-kit/SHA256SUMS" || fail "The sample app is not the one the release's SHA256SUMS names."
  tar -xzf "${app[0]}" --no-same-owner -C "$work/app"
  python3 -B "$JUDGE/canon/valtools/paritylab/gate.py" check --app "$work/app/frostline-sample-paritylab/ParityLab.app" \
    --device paritylab --out "$work/results"
}

case ${1:-} in
  build) build ;;
  build-now) build_now ;;
  kit) kit ;;
  check) check ;;
  report) report ;;
  *) fail "usage: paritylab.sh build|kit|check|report" ;;
esac
