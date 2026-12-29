#!/usr/bin/env bash
# D446: on the runtime build that sim_names.c knows, the runtime's own loader finds a loaded library by name through mldr; the answer to every
# question is the one of asking the libraries one by one. sim_names_probe.c compiles the tree's own mldr elfcalls/sim_names.c and tpidrro.c,
# asks for names 2,352 times, changes a list of libraries 200,000 times and compares where the walk begins, enters the five loops with their
# registers as they are there, and is led into images that it writes and maps itself: the known build, one with another UUID, one with each
# word changed. arm64 only.
set -euo pipefail
darling=$(realpath "${1:?usage: run_sim_names_test.sh DARLING_TREE}")
mldr=$darling/src/startup/mldr/elfcalls
[[ -f $mldr/sim_names.c ]] || { echo "FAIL: no $mldr/sim_names.c"; exit 2; }
[[ $(uname -m) == aarch64 ]] || { echo "SKIP: arm64 only"; exit 0; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
here=$(dirname "$(realpath "$0")")
${CC:-cc} -std=gnu11 -O1 -g -Wall -Wno-unused-function -pthread -I"$mldr" -o "$tmp/probe" "$here/sim_names_probe.c" "$mldr/tpidrro.c"
mkdir "$tmp/root"
timeout 60 "$tmp/probe" "$tmp/root"
