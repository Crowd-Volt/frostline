#!/usr/bin/env bash
# The action's job summary, written last and whatever happened before it (the step runs if: always()). It is the tests'
# FL_OUT/summary.md when run.sh got that far; otherwise it names the step that stopped the job, with the refusal the step kept
# in FL_ERRORS. Then the links. Never more than GitHub's 1 MiB for one step's summary: a longer one is cut at a line and says so.
# It never fails the job. Idea from x86sim's CI cleanup step (x86sim #704, GPL-3.0-or-later): the idea only, no code taken.
# Untrusted text goes in through md_text; a linked or non-regular summary.md or error.txt is never read, and of
# error.txt at most 4 KiB.
set -uo pipefail
. "${BASH_SOURCE[0]%/*}/md.sh"
[[ -n ${GITHUB_STEP_SUMMARY:-} ]] || exit 0
[[ ${FL_OUT:-} == /* ]] || { echo "::warning::no job summary: FL_OUT must be an absolute path" >&2; exit 0; }
plain() { [[ -f $1 && ! -L $1 ]]; }
https() { [[ $1 =~ ^https://[^[:space:]\(\)\<\>]+$ ]]; }

body=$(mktemp) || { echo "::warning::no job summary: no temporary file" >&2; exit 0; }
trap 'rm -f -- "$body"' EXIT
if plain "$FL_OUT/summary.md"; then
  cat -- "$FL_OUT/summary.md" > "$body"
else
  stopped=()
  for step in "Check the runner=${FL_OUTCOME_PRE:-}" "Install Frostline=${FL_OUTCOME_INSTALL:-}" \
      "Put the JavaScript into the React Native build=${FL_OUTCOME_RN:-}" "Run the tests=${FL_OUTCOME_RUN:-}"; do
    case ${step#*=} in
      failure) stopped+=("- **${step%%=*}** failed: its log says why") ;;
      cancelled) stopped+=("- **${step%%=*}** was cancelled") ;;
    esac
  done
  (( ${#stopped[@]} )) || exit 0   # nothing ran and nothing failed (an install-only job): no summary
  {
    echo "### ❌ iOS tests did not run"
    echo
    printf '%s\n' "${stopped[@]}"
    if [[ ${FL_ERRORS:-} == /* ]] && plain "$FL_ERRORS" && [[ -s $FL_ERRORS ]]; then
      echo
      head -c 4096 -- "$FL_ERRORS" | while IFS= read -r line || [[ -n $line ]]; do printf '> %s\n' "$(md_text "$line")"; done
    fi
  } > "$body"
fi
links=()
! https "${FL_RECORDING_URL:-}" || links+=("[▶ Recording${FL_RECORDED:+ of $(md_text "$FL_RECORDED")}]($FL_RECORDING_URL)")
! https "${FL_RESULTS_URL:-}" || links+=("[Results]($FL_RESULTS_URL)")
if (( ${#links[@]} )); then
  line=${links[0]}
  for link in "${links[@]:1}"; do line+=" · $link"; done
  printf '\n%s\n' "$line" >> "$body"
fi

# GitHub refuses a step summary over 1 MiB and then shows none: cut at the last whole line that fits, under a note
cap=$((1024 * 1024))
note=$'\n_The summary was cut here: GitHub keeps at most 1 MiB. The results artifact has all of it._\n'
if (( $(wc -c < "$body") > cap )); then
  # bytes, not characters (LC_ALL=C); sed drops the last, possibly partial, line
  { head -c $((cap - $(printf '%s' "$note" | wc -c))) -- "$body" | LC_ALL=C sed '$d'; printf '%s' "$note"; } >> "$GITHUB_STEP_SUMMARY" ||
    echo "::warning::the job summary could not be written" >&2
else
  cat -- "$body" >> "$GITHUB_STEP_SUMMARY" || echo "::warning::the job summary could not be written" >&2
fi
exit 0   # a summary never fails the job
