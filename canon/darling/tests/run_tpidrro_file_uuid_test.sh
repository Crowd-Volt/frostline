#!/usr/bin/env bash
# D391: mldr reads and hashes a pinned image's file once per process start, however many runtime builds the table holds: a row
# of another build is refused by the file's own LC_UUID, before the file is read whole. What is accepted stays the same: the
# pinned UUID with other bytes is still refused by its SHA-256. tpidrro_file_uuid_probe.c compiles the tree's own mldr
# elfcalls/tpidrro.c and calls tpidrro_prebind on Mach-O files it writes and maps itself. On a tree without D391
# one-build-of-three fails (three whole reads instead of one). D439: two builds of one iOS version have dyld_sim files with one
# UUID and other bytes; without it two-builds-one-uuid-first fails (two whole reads instead of one).
set -euo pipefail
darling=$(realpath "${1:?usage: run_tpidrro_file_uuid_test.sh DARLING_TREE}")
mldr=$darling/src/startup/mldr/elfcalls
[[ -f $mldr/tpidrro.c ]] || { echo "FAIL: no $mldr/tpidrro.c"; exit 2; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
${CC:-cc} -std=gnu11 -O1 -g -Wall -Wno-unused-function -pthread -I"$mldr" -o "$tmp/probe" \
    "$(dirname "$(realpath "$0")")/tpidrro_file_uuid_probe.c"
mkdir "$tmp/root"
timeout 60 "$tmp/probe" "$tmp/root"
