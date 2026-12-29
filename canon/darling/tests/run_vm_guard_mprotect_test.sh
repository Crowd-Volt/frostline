#!/usr/bin/env bash
# D464: an mprotect asks for the process's mappings only near a reserved range, and refuses there as it always did: vm_guard_probe.c with the tree's own vm_guard_*.
#   run_vm_guard_mprotect_test.sh DARLING_TREE
set -euo pipefail
tree=$(realpath "${1:?usage: run_vm_guard_mprotect_test.sh DARLING_TREE}")
here=$(dirname "$(realpath "$0")")
w=$(mktemp -d); trap 'rm -rf -- "$w"' EXIT
python3 - "$tree/src/startup/mldr/elfcalls/elfcalls.c" > "$w/cut.inc" <<'P'
import sys
s = open(sys.argv[1]).read()
begin = s.index('#define VM_GUARD_MIN')
end = s.index('#endif', s.index('static long vm_guard_mremap('))
print(s[begin:end])
P
"${CC:-cc}" -std=gnu11 -O1 -g -Wall -Wno-unused-function -pthread -I"$w" -o "$w/probe" "$here/vm_guard_probe.c"
timeout 120 "$w/probe"
