#!/usr/bin/env bash
# What did the pull request do to the app? (preview/action.yml, compare: changes) The flows are played on the old and on the new app and what
# differs is sorted (review/pr/play.py, `frostline review`), then the page and the comment are made (review/pr/say.py).
# Takes the FL_ variables of preview.sh for the two apps, and
#   FL_FLOWS       flow files or folders of the old checkout, one per line; without any the usual places are looked at, then the crawler goes
#   FL_MINUTES     how long all flows together may take; FL_ROUNDS: further looks (dark, large-text)
#   FL_PULL_FILE, FL_PATCH_FILE   the pull request and its change as GitHub gives them (pull.cjs), or FL_TITLE, FL_BODY and FL_NUMBER of the event: words to
#                  compare and to show, never run
#   changes.sh         play and sort; changes.sh fits: can it, here? changes.sh words: the comment (FL_PAGE_URL, FL_RUN_URL)
# Writes FL_OUT/evidence, FL_OUT/recordings, FL_OUT/page, FL_OUT/verdict.json, FL_OUT/pull.json and FL_OUT/timings.json, and the step outputs evidence, number,
# recordings, page, verdict and sentence.
set -uo pipefail
. "${BASH_SOURCE[0]%/*}/md.sh"
HERE=$(cd "${BASH_SOURCE[0]%/*}" && pwd)
ROOT=$(cd "$HERE/../../.." && pwd)

fail() {
  echo "::error::$1" >&2
  if [[ ${FL_ERRORS:-} == /* && ! -L $FL_ERRORS && ( ! -e $FL_ERRORS || -f $FL_ERRORS ) ]]; then
    mkdir -p -- "${FL_ERRORS%/*}" && printf '%s\n' "$1" >> "$FL_ERRORS"
  fi
  exit 1
}
out() { [[ -z ${GITHUB_OUTPUT:-} ]] || echo "$1=$2" >> "$GITHUB_OUTPUT"; }
# What a review prints holds words of the two apps, and the runner takes orders out of a step's log. While COMMAND runs it takes none: only a word that
# nobody else knows ends that. One stream, so that no line comes after its end.
hush=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
hushed() {
  local rc=0
  echo "::stop-commands::$hush"
  "$@" 2>&1 || rc=$?
  echo "::$hush::"
  return "$rc"
}
# A cancelled job gets its signal here and not in what it runs, and has ten seconds. The review goes on by itself with its phones unless it is asked to stop.
play() {
  local child rc=0
  python3 -I "$ROOT/review/pr/play.py" "$@" > "$work/played.json" &
  child=$!
  trap 'kill -TERM "$child" 2> /dev/null' INT TERM
  while kill -0 "$child" 2> /dev/null; do wait "$child"; rc=$?; done
  trap - INT TERM
  return "$rc"
}
field() { python3 -I -c 'import json, sys; print(str(json.load(open(sys.argv[1])).get(sys.argv[2], "")).replace("\n", " "))' "$1" "$2"; }

[[ ${FL_OUT:-} == /* ]] || fail "FL_OUT must be an absolute path."
has_review() { local said; said=$(frostline review 2>&1); [[ $said != *"no verb"* && $said == *'"cmd":"review"'* ]]; }   # called without its two builds it says what is missing
case ${1:-} in
  fits)   # can this Frostline and these inputs do it? If not, preview.sh does what it always did
    kept=${FL_KEPT_DATA:-}
    for one in "device-types=${FL_DEVICE_TYPES:-}" "forward=${FL_FORWARD:-}" "before-flow=${FL_BEFORE_FLOW:-}" "keep-base=${kept/#false/}"; do
      [[ -z ${one#*=} ]] || { echo "::notice::compare: the screens are compared by their trees, since ${one%%=*} is set"; exit 1; }
    done
    has_review || { echo "::notice::compare: this release of Frostline has no \`frostline review\` yet, so the screens are compared by their trees"; exit 1; }
    exit 0 ;;
  words)   # the comment, once the page has an address; nothing when preview.sh wrote its own
    [[ -f $FL_OUT/evidence/files.json || -f $FL_OUT/comment.md ]] || exit 0
    if [[ -f $FL_OUT/evidence/files.json ]]; then
      hushed python3 -I "$ROOT/review/pr/say.py" comment "$FL_OUT/evidence" --pull "$FL_OUT/pull.json" --out "$FL_OUT" --page-url "${FL_PAGE_URL:-$FL_RUN_URL}" || fail "The comment could not be written (say.py above)."
    fi
    mkdir -p "$FL_OUT/page" && cp -- "$FL_OUT/comment.md" "$FL_OUT/page/summary.md"
    out comment "$FL_OUT/comment.md"
    exit 0 ;;
esac
has_review || fail "This release of Frostline has no \`frostline review\`, which compare: changes needs."
work=${FL_WORK:-${RUNNER_TEMP:-/tmp}/frostline-preview-work}
[[ $work == /* ]] || fail "FL_WORK must be an absolute path."
[[ ${FL_MINUTES:-10} =~ ^[0-9]{1,3}$ ]] || fail "minutes takes a whole number: not $(md_text "$FL_MINUTES")"
mkdir -p "$FL_OUT" "$work"
rm -rf -- "$FL_OUT/evidence" "$FL_OUT/recordings" "$FL_OUT/page" "$FL_OUT/verdict.json" "$FL_OUT/comment.md"

if [[ -n ${FL_RN_SHELL:-} ]]; then
  [[ -z ${FL_BASE_APP:-}${FL_HEAD_APP:-} ]] || fail "Set base-app and head-app, or rn-shell with base-project and head-project: not both."
  [[ -n ${FL_BASE_PROJECT:-} && -n ${FL_HEAD_PROJECT:-} ]] || fail "rn-shell needs base-project and head-project: the two checkouts, dependencies installed."
  shell=$FL_RN_SHELL
  for side in base head; do
    answer=$(mktemp)
    project=$([[ $side == base ]] && echo "$FL_BASE_PROJECT" || echo "$FL_HEAD_PROJECT")
    FL_APP='' FL_RN_SHELL=$shell FL_RN_PROJECT=$project FL_RN_OUT="$work/rn-$side" GITHUB_OUTPUT=$answer \
      FL_RN_ENTRY_FILE=${FL_RN_ENTRY_FILE:-} FL_RN_HERMESC=${FL_RN_HERMESC:-} bash "$HERE/rn-push.sh" ||
      fail "The $side commit's JavaScript did not go into rn-shell (rn push above). A native change needs a new shell from a Mac."
    app=$(sed -n 's/^app=//p' "$answer" | tail -1)
    rm -f -- "$answer"
    if [[ $side == base ]]; then before=$app shell=$app; else after=$app; fi   # the base's app records the native code that it fits
  done
else
  [[ -n ${FL_BASE_APP:-} && -n ${FL_HEAD_APP:-} ]] || fail "Set base-app and head-app (simulator .app folders), or rn-shell with base-project and head-project."
  before=${FL_BASE_APP%/} after=${FL_HEAD_APP%/}
fi
for app in "$before" "$after"; do [[ ( -d $app && $app == *.app ) || ( -f $app && $app == *.tar ) ]] || fail "Not a simulator .app folder, or a .tar of one: $(md_text "$app")"; done

if [[ -n ${FL_PULL_FILE:-} && -f $FL_PULL_FILE ]]; then
  cp -- "$FL_PULL_FILE" "$FL_OUT/pull.json"
else
  FL_PULL=$FL_OUT/pull.json python3 -I -c 'import json, os
e = os.environ.get
json.dump({"title": e("FL_TITLE", ""), "body": e("FL_BODY", ""), "url": e("FL_PR_URL", ""), "number": e("FL_NUMBER", "")}, open(e("FL_PULL"), "w"))'
fi
args=(--before "$before" --after "$after" --out "$FL_OUT/evidence" --minutes "${FL_MINUTES:-10}" --rounds "$(tr -d ' \n' <<< "${FL_ROUNDS-auto}")"
      --pull "$FL_OUT/pull.json" --timings "$FL_OUT/timings.json" --recordings "$FL_OUT/recordings" --work "$work"
      --from "base_revision=${FL_BASE_REV:-}" --from "head_revision=${FL_HEAD_REV:-}" --from "repository=${GITHUB_REPOSITORY:-}" --from "repo_url=${FL_REPO_URL:-}"
      --from "built_before=${FL_BUILT_BASE:-}" --from "built_after=${FL_BUILT_HEAD:-}")
[[ -z ${FL_PATCH_FILE:-} || ! -s $FL_PATCH_FILE ]] || args+=(--patch "$FL_PATCH_FILE")
project=${FL_BASE_PROJECT:-}
if [[ -z $project && -n ${FL_FLOWS:-}${FL_BASE_FLOW:-} ]]; then project=$PWD; fi
if [[ -n $project ]]; then
  args+=(--project "$project")
  [[ -z ${FL_HEAD_PROJECT:-} ]] || args+=(--new-project "$FL_HEAD_PROJECT")
  while IFS= read -r one; do [[ -z $one ]] || args+=("--flows=$one"); done <<< "${FL_FLOWS:-${FL_BASE_FLOW:+$(realpath --relative-to="$project" -- "$FL_BASE_FLOW")}}"
fi
hushed play "${args[@]}" || {
  why=$(field "$work/played.json" message)
  python3 -I "$ROOT/review/pr/say.py" none --out "$FL_OUT" --head "${FL_HEAD_REV:-}" --why "$why"
  fail "There is no answer for this pull request: $(md_text "$why")"
}
number=$(field "$work/played.json" evidence)
hushed python3 -I "$ROOT/review/pr/say.py" page "$FL_OUT/evidence" --pull "$FL_OUT/pull.json" --out "$FL_OUT" --number "$number" || fail "The evidence was not taken (say.py above)."
cat "$FL_OUT/timings.json"
out evidence "$FL_OUT/evidence"
out number "$number"
[[ ! -d $FL_OUT/recordings ]] || out recordings "$FL_OUT/recordings"
out page "$FL_OUT/page"
out verdict "$(field "$FL_OUT/verdict.json" verdict)"
out sentence "$(field "$FL_OUT/verdict.json" sentence)"
