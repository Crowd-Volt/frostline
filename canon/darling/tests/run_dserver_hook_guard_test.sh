#!/usr/bin/env bash
# D373: no throw crosses into the duct-tape. Reads the tree's darlingserver: every hook-table entry runs
# through D373Guarded, the memory hooks catch every throw, the kqchan's duct-tape callbacks run through d373NoThrow and
# its read and modify requests answer 0xdead on a throw; then the tree's real memory hooks, d373HookFailed and
# utility.hpp run on the host against a model Process, and its real Process::memoryInfo on this host's /proc
# (dserver_hook_guard_probe.cpp).
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_hook_guard_test.sh DARLING_TREE}")
ds=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
fail=0
check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; fail=1; fi; }

# the hook table, from its line through the line that closes it
awk '/static constexpr dtape_hooks_t dtape_hooks = \{/ { on = 1 } on { print } on && /^\t};$/ { exit }' "$ds/src/server.cpp" > "$tmp/table"
entries=$(grep -cE '^[[:space:]]*\.[a-z_]+ = ' "$tmp/table" || true)
guarded=$(grep -cE '^[[:space:]]*\.[a-z_]+ = DarlingServer::D373Guarded<dtape_hook_[a-z_]+>::call,([[:space:]]*//.*)?$' "$tmp/table" || true)
check "every-hook-table-entry-is-guarded ($guarded of $entries)" '[ "$entries" -ge 40 ] && [ "$guarded" = "$entries" ]'

# the five memory hooks: each from its line through the first line that closes it at its indentation
: > "$tmp/hooks.inc"
for h in allocate_pages free_pages map_file change_protection sync_memory; do
    awk -v h="dtape_hook_task_$h\\\\(" '$0 ~ "static .* " h { on = 1 } on { print } on && /^\t};$/ { exit }' "$ds/src/server.cpp" > "$tmp/$h"
    grep -q "dtape_hook_task_$h(" "$tmp/$h" || { echo "FAIL no dtape_hook_task_$h in $ds/src/server.cpp"; exit 2; }
    check "memory-hook-$h-catches-every-throw" "grep -q 'catch (\\.\\.\\.)' '$tmp/$h'"
    cat "$tmp/$h" >> "$tmp/hooks.inc"
done
# SEC-3512 N1: the memory-info hook too (zeros for a dead process's ESRCH, anything else to the guard)
awk '$0 ~ "static .* dtape_hook_task_get_memory_info\\(" { on = 1 } on { print } on && /^\t};$/ { exit }' "$ds/src/server.cpp" > "$tmp/meminfo"
grep -q 'dtape_hook_task_get_memory_info(' "$tmp/meminfo" || { echo "FAIL no dtape_hook_task_get_memory_info in $ds/src/server.cpp"; exit 2; }
cat "$tmp/meminfo" >> "$tmp/hooks.inc"
awk '/^static void d373HookFailed\(/ { on = 1 } on { print } on && /^}$/ { exit }' "$ds/src/server.cpp" > "$tmp/failed.inc"
grep -q d373HookFailed "$tmp/failed.inc" || { echo "FAIL no d373HookFailed in $ds/src/server.cpp"; exit 2; }

# SEC-3512-delta2 E1: every duct-tape call of the memory-info hook (wrapped over lines or not) fails the call when the hook
# says the task is dead: at least the two task_info flavours, and no call that does not check
read -r calls checked < <(python3 - "$ds"/duct-tape/src/*.c <<'PY'
import re, sys
src = ''.join(open(p, encoding='utf-8').read() for p in sys.argv[1:])
calls = len(re.findall(r'task_get_memory_info\s*\(', src))
checked = len(re.findall(r'if\s*\(\s*!\s*dtape_hooks\s*->\s*task_get_memory_info\s*\([^;{}]*\)\s*\)\s*\{\s*return\s+KERN_INVALID_ARGUMENT\s*;', src))
print(calls, checked)
PY
)
check "task-info-checks-the-memory-info-answer ($checked of $calls calls)" '[ "$calls" -ge 2 ] && [ "$checked" = "$calls" ]'

# the kqchan: its duct-tape callbacks guarded, its requests answered on a throw
kq=$ds/src/kqchan.cpp
check "kqchan-callbacks-are-guarded" '[ "$(grep -c "d373NoThrow(\"kqchan-" "$kq")" -ge 2 ]'
# SEC-3512 N2 and its delta D1: each request's D373 catch, read from code (comments and strings blanked, braces matched),
# answers 0xdead and throws nothing, and so does the helper it calls (dserver_kqchan_census.py)
python3 "$tests/dserver_kqchan_census.py" "$kq" || fail=1

# SEC-3512-delta D3: the tree's real Process::memoryInfo, renamed for the probe's bare RealProcess
awk '/^DarlingServer::Process::MemoryInfo DarlingServer::Process::memoryInfo\(\) const \{/ { on = 1 } on { print } on && /^};?$/ { exit }' \
    "$ds/src/process.cpp" | sed 's/DarlingServer::Process::/RealProcess::/g' > "$tmp/meminfo-body.inc"
grep -q 'RealProcess::memoryInfo() const' "$tmp/meminfo-body.inc" || { echo "FAIL no Process::memoryInfo in $ds/src/process.cpp"; exit 2; }

${CXX:-c++} -std=gnu++17 -O1 -Wall -Wno-unused-function -Wno-catch-value -DUTILITY_INC="\"$ds/internal-include/darlingserver/utility.hpp\"" \
    -DHOOKS_INC="\"$tmp/hooks.inc\"" -DFAILED_INC="\"$tmp/failed.inc\"" -DMEMINFO_INC="\"$tmp/meminfo-body.inc\"" -o "$tmp/probe" "$tests/dserver_hook_guard_probe.cpp"
"$tmp/probe" || fail=1
exit $fail
