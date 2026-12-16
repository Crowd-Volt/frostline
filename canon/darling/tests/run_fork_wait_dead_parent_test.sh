#!/usr/bin/env bash
# D368: a forked child's check-in, a fork wait or an exec check-in that the server handles after the process (or its
# parent) died finds no fork-wait semaphore and no task, and darlingserver keeps running. Before D368 the child's check-in
# raised the dead parent's cleared fork-wait semaphore and darlingserver died with SIGSEGV at address 0x8 (lab 7: a
# DisplayHost killed mid-frame while the server was frozen with it). The real Process check-in, fork wait and death
# functions are cut from the tree's darlingserver/src/process.cpp and the real dtape_semaphore_* functions from
# duct-tape/src/semaphore.c; s2c_death_sem_model.c models XNU's semaphores and fork_wait_dead_parent_probe.cpp runs the
# scenarios.
set -euo pipefail
darling=$(realpath "${1:?usage: run_fork_wait_dead_parent_test.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
root=$darling/src/external/darlingserver
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0

awk -v names="notifyCheckin notifyDead waitForChildAfterFork" '
    BEGIN { n = split(names, list, " "); for (i = 1; i <= n; i++) want[list[i]] = 1 }
    !grab && /^[A-Za-z].*DarlingServer::Process::[A-Za-z0-9_]+\(/ {
        match($0, /DarlingServer::Process::[A-Za-z0-9_]+\(/)
        name = substr($0, RSTART + 24, RLENGTH - 25)
        if (name in want) { grab = 1; found[name] = 1 }
    }
    grab { print }
    grab && /^};?$/ { grab = 0 }
    END { for (name in found) printf "%s\n", name > "/dev/stderr" }
' "$root/src/process.cpp" > "$tmp/fork_wait_extracted.inc" 2> "$tmp/found"
for name in notifyCheckin notifyDead waitForChildAfterFork; do
    grep -qx "$name" "$tmp/found" || { echo "FAIL: Process::$name not found in $root/src/process.cpp"; exit 2; }
done
wait_returns_bool=0
grep -q '^bool DarlingServer::Process::waitForChildAfterFork(' "$tmp/fork_wait_extracted.inc" && wait_returns_bool=1

awk '
    /^[a-z].* dtape_semaphore_(create|destroy|up|down|down_simple)\(/ { grab = 1 }
    grab { print }
    grab && /^};?$/ { grab = 0 }
' "$root/duct-tape/src/semaphore.c" > "$tmp/semaphore_functions.c"
[[ $(grep -c '^[a-z].* dtape_semaphore_' "$tmp/semaphore_functions.c") == 5 ]] || {
    echo "FAIL: dtape_semaphore_* functions not found in $root/duct-tape/src/semaphore.c"; exit 2; }
cat "$tests/s2c_death_sem_model.c" "$tmp/semaphore_functions.c" > "$tmp/sem_model.c"

"${CC:-cc}" -std=gnu11 -O1 -Wall -Werror=implicit-function-declaration -c "$tmp/sem_model.c" -o "$tmp/sem_model.o"
"${CXX:-c++}" -std=gnu++17 -O1 -Wall -Wno-unused-function -pthread -DWAIT_RETURNS_BOOL=$wait_returns_bool -I "$tmp" \
    -c "$tests/fork_wait_dead_parent_probe.cpp" -o "$tmp/probe.o"
"${CXX:-c++}" -pthread "$tmp/probe.o" "$tmp/sem_model.o" -o "$tmp/probe"
"$tmp/probe"
