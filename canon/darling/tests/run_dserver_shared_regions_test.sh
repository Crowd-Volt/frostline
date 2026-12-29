#!/usr/bin/env bash
# D462: the server asks Linux for a process's shared mappings (PROCMAP_QUERY) and gets what the lines of /proc/<pid>/maps say, in less than half the time.
#   run_dserver_shared_regions_test.sh DARLING_TREE
set -euo pipefail
tree=$(realpath "${1:?usage: run_dserver_shared_regions_test.sh DARLING_TREE}")
here=$(dirname "$(realpath "$0")")
w=$(mktemp -d); trap 'rm -rf -- "$w"' EXIT
[ -e "$tree/src/external/darlingserver/internal-include/darlingserver/procmap.hpp" ] || { echo "FAIL the server reads the whole list as text (no procmap.hpp)"; exit 1; }
"${CXX:-c++}" -std=c++17 -O1 -g -Wall -I"$tree/src/external/darlingserver/internal-include" -o "$w/probe" "$here/dserver_shared_regions_probe.cpp"
timeout 120 "$w/probe"
