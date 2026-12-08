#!/usr/bin/env bash
# D308: darlingserver's StackPool keeps at most its capacity of returned stacks (a zero-sized cache none) and neither
# returns nor reuses a stack through a C++ allocation. stack_pool_probe.cpp is darlinghq/darlingserver's
# tests/host/stack_pool_test.cpp (5b8fd7d, GPL-3.0), linked here with the tree's real stack-pool.cpp.
set -euo pipefail
darling=$(realpath "${1:?usage: run_stack_pool_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
${CXX:-c++} -std=gnu++17 -O2 -Wall -Wextra -pthread -I"$root/internal-include" -I"$root/include" -o "$tmp/probe" \
    "$(dirname "$(realpath "$0")")/stack_pool_probe.cpp" "$root/src/stack-pool.cpp"
"$tmp/probe"
