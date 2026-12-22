#!/usr/bin/env bash
# The ParityLab pull request job's steps (.github/workflows/paritylab.yml), on a throwaway GitHub-hosted arm64 runner.
#   paritylab.sh build    start the Go builds in the background, beside the install
#   paritylab.sh kit      put this checkout into the installed release kit (pr_kit.py), restart the core
#   paritylab.sh check    fetch the release's sample app and run gate.py against the Mac's recordings
# Needs RUNNER_TEMP, FL_RELEASE (the kit's tag) and, for kit, FL_BASE (the pull request's base commit).
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
fail() { echo "::error::$1" >&2; exit 1; }
[[ ${RUNNER_TEMP:-} == /* ]] || fail "RUNNER_TEMP must be an absolute path."
[[ ${FL_RELEASE:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9._+-]*$ ]] || fail "FL_RELEASE must be a release tag."
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
work=$RUNNER_TEMP/paritylab
built=$work/built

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
  python3 -B "$ROOT/canon/ci/action/pr_kit.py" plan --release "$FL_RELEASE" --base "${FL_BASE:?}" > "$work/plan.json"
  cat "$work/plan.json"
  sudo --preserve-env=RUNNER_ENVIRONMENT python3 -B "$ROOT/canon/ci/action/pr_kit.py" apply --plan "$work/plan.json" --built "$built"
  systemctl --user restart frostline-core.service
  frostline --version
  local missing
  missing=$(jq -r '.not_covered | length' "$work/plan.json")
  [[ -z ${GITHUB_OUTPUT:-} ]] || echo "not_covered=$missing" >> "$GITHUB_OUTPUT"
  if (( missing > 0 )); then
    echo "::warning::$missing native source files of this pull request are NOT in this run: a hosted runner cannot build them"
    [[ -z ${GITHUB_STEP_SUMMARY:-} ]] || {
      echo "### Not covered: native sources"
      echo
      echo "The device runs release $FL_RELEASE's build of these, not this pull request's:"
      echo
      echo '```text'
      jq -r '.not_covered[]' "$work/plan.json"
      echo '```'
    } >> "$GITHUB_STEP_SUMMARY"
  fi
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
  python3 -B "$ROOT/canon/valtools/paritylab/gate.py" check --app "$work/app/frostline-sample-paritylab/ParityLab.app" \
    --device paritylab --out "$work/results"
}

case ${1:-} in
  build) build ;;
  build-now) build_now ;;
  kit) kit ;;
  check) check ;;
  *) fail "usage: paritylab.sh build|kit|check" ;;
esac
