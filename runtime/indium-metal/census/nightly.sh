#!/bin/bash
# Shader census, nightly (lab 3 v137). Run from a box that reaches every corpus box over ssh (cron, no sleeps):
#   CENSUS_BOXES=boxes.json CENSUS_STORE_SSH='ssh census-box' CENSUS_STORE=/path/store CENSUS_WORK=/path/on/census-box \
#   CENSUS_REPORT=/path/CENSUS-shaders.md bash nightly.sh
# CENSUS_WORK on the census box holds shcensus, helper.metallib, flmsl-plugin.so (see README.md) and these env names:
#   CENSUS_FLMSLC (flmslc.py), CENSUS_INDIUM_SRC (Indium tree), CENSUS_INDIUM_BUILD (its host build).
# Exit 0 with a report, 2 setup, 3 run failed. One line per step; the last line is CENSUS DONE|FAILED.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
: "${CENSUS_BOXES:?}" "${CENSUS_STORE_SSH:?}" "${CENSUS_STORE:?}" "${CENSUS_WORK:?}" "${CENSUS_REPORT:?}"
: "${CENSUS_FLMSLC:?}" "${CENSUS_INDIUM_SRC:?}" "${CENSUS_INDIUM_BUILD:?}"
t0=$(date +%s)
echo "CENSUS pull start $(date -u +%FT%TZ)"
python3 "$HERE/shadercorpus.py" pull --config "$CENSUS_BOXES" --store "$CENSUS_STORE" --store-ssh "$CENSUS_STORE_SSH" \
  || { echo "CENSUS FAILED step=pull"; exit 3; }
$CENSUS_STORE_SSH "cd $CENSUS_WORK && cp ~/.cache/flshc/shadercorpus.py . && \
  timeout 1700 python3 shadercorpus.py run --store $CENSUS_STORE --tool ./shcensus --helper helper.metallib \
    --flmslc $CENSUS_FLMSLC --plugin \$PWD/flmsl-plugin.so --lib-dir $CENSUS_INDIUM_BUILD --indium-src $CENSUS_INDIUM_SRC && \
  python3 shadercorpus.py report --store $CENSUS_STORE --indium-src $CENSUS_INDIUM_SRC --out $CENSUS_STORE/CENSUS-shaders.md" \
  || { echo "CENSUS FAILED step=run"; exit 3; }
# lab 3 v138: the report's first line is the diff against the previous run with another receipt (a night with the same
# toolchain and no new shaders reruns nothing; its line then names the last change)
$CENSUS_STORE_SSH "cd $CENSUS_WORK && python3 shadercorpus.py diff --store $CENSUS_STORE" > "$CENSUS_REPORT.diff" \
  || { echo "CENSUS FAILED step=diff"; exit 3; }
{ cat "$CENSUS_REPORT.diff"; echo; $CENSUS_STORE_SSH "cat $CENSUS_STORE/CENSUS-shaders.md"; } > "$CENSUS_REPORT.tmp" \
  && mv "$CENSUS_REPORT.tmp" "$CENSUS_REPORT" || { echo "CENSUS FAILED step=copy"; exit 3; }
echo "$(head -1 "$CENSUS_REPORT.diff")"
echo "CENSUS DONE wall_s=$(( $(date +%s) - t0 )) report=$CENSUS_REPORT"
