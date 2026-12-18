#!/bin/bash
# sweep.sh OUT NAME [LOSS...]: taps, keys and a scrolling screen at 270 ms round trip and each loss, one line of JSON each in OUT
out=$1 name=$2; shift 2; here=$(cd "$(dirname "$0")" && pwd); mkdir -p "$out"
for loss in "${@:-0 5 15}"; do for l in $loss; do
    (LINK_SCROLL=1 LINK_V=1 timeout 280 "$here/rig.sh" 270 "$l" node "$here/measure.mjs" > "$out/$name-scroll-$l.txt" 2>&1) &
    (LINK_V=1 timeout 400 "$here/rig.sh" 270 "$l" node "$here/measure.mjs" > "$out/$name-tap-$l.txt" 2>&1) &
done; done; wait
for f in "$out/$name"-*; do echo "$(basename "$f" .txt): $(grep first_picture "$f" || tail -1 "$f" | cut -c1-200)"; done
