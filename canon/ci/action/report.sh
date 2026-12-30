#!/usr/bin/env bash
# The report action's one step: report.py over FL_RESULTS into FL_REPORT, the job summary, and the output result. Exits 0 when the
# report is red: the action's last step fails the job, after the report is uploaded and the comment is posted.
set -uo pipefail
[[ ${FL_RESULTS:-} && ${FL_REPORT:-} == /* ]] || { echo "::error::FL_RESULTS and an absolute FL_REPORT are needed" >&2; exit 1; }
rm -rf -- "$FL_REPORT"
python3 -I "${BASH_SOURCE[0]%/*}/report.py" "$FL_RESULTS" --out "$FL_REPORT"
rc=$?
case $rc in
  0) result=passed ;;
  1) result=failed ;;
  *)
    echo "::error::no report over the shards: no job left results, or they cannot be read" >&2
    [[ -z ${GITHUB_STEP_SUMMARY:-} ]] || printf '### ❌ iOS tests did not run\n\nNo job of the matrix left results.\n' >> "$GITHUB_STEP_SUMMARY"
    exit 1 ;;
esac
[[ -z ${GITHUB_OUTPUT:-} ]] || echo "result=$result" >> "$GITHUB_OUTPUT"
# GitHub shows no step summary at all when it is over 1 MiB: report.py names at most 50 tests a suite, so this cut is for long messages
[[ -z ${GITHUB_STEP_SUMMARY:-} ]] || head -c 1000000 -- "$FL_REPORT/summary.md" >> "$GITHUB_STEP_SUMMARY"
exit 0
