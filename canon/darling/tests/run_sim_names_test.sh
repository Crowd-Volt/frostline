#!/usr/bin/env bash
# D412: on a runtime build that sim_names.c knows, the runtime's own loader compares names through mldr; the answer to every question is
# the one of Apple's function. sim_names_probe.c compiles the tree's own mldr elfcalls/sim_names.c and tpidrro.c, asks it 2,352 questions
# and leads it into images that it writes and maps itself: the known build, one with another UUID, one with each word changed. arm64 only.
# D434: libraries that stand in the place of ones in the cache are added in 1,296 orders, and the loader's question after them is asked each time.
# D435: a list of libraries is changed 60,000 times, and the place where the walk for a name begins is compared with asking one by one; the two
# loops of the loader are entered in an image as their registers are there.
# D446: the same of the loader of iOS 26.5, in sim_names_loops_probe.c: its five loops, its own list of libraries after 60,000 changes, and an
# image with each word changed.
set -euo pipefail
darling=$(realpath "${1:?usage: run_sim_names_test.sh DARLING_TREE}")
mldr=$darling/src/startup/mldr/elfcalls
[[ -f $mldr/sim_names.c ]] || { echo "FAIL: no $mldr/sim_names.c"; exit 2; }
[[ $(uname -m) == aarch64 ]] || { echo "SKIP: arm64 only"; exit 0; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
here=$(dirname "$(realpath "$0")")
${CC:-cc} -std=gnu11 -O1 -g -Wall -Wno-unused-function -pthread -I"$mldr" -o "$tmp/probe" "$here/sim_names_probe.c" "$mldr/sim_names.c" "$mldr/tpidrro.c"
${CC:-cc} -std=gnu11 -O1 -g -Wall -Wno-unused-function -pthread -I"$mldr" -o "$tmp/loops" "$here/sim_names_loops_probe.c" "$mldr/tpidrro.c"
mkdir "$tmp/root" "$tmp/root2"
timeout 60 "$tmp/probe" "$tmp/root"
timeout 60 "$tmp/loops" "$tmp/root2"
