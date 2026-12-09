#!/usr/bin/env bash
# D326: an S2C call another thread waits for on a thread that dies (a debugger's mach_vm_protect on a stopped task that is
# then killed) fails with ESRCH; the thread's release never destroys an S2C semaphore under a waiter (XNU wakes the waiter
# with THREAD_RESTART and dtape_semaphore_down_simple panics: darlingserver aborts) nor after the task that owns it. The
# real Thread S2C/death/release functions are cut from the tree's darlingserver/src/thread.cpp and the real dtape_semaphore_*
# functions from duct-tape/src/semaphore.c; s2c_death_sem_model.c models XNU's semaphores and task teardown, and
# s2c_death_probe.cpp runs the scenarios with real caller threads.
set -euo pipefail
darling=$(realpath "${1:?usage: run_s2c_death_test.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
root=$darling/src/external/darlingserver
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0

# every Thread member function the scenarios reach; the ones D326 adds are absent before it
awk -v names="_s2cPerform _s2cPerformPinned _s2cPin _s2cUnpin _s2cWakeWaiters _s2cRetire _s2cFinishRelease _s2cFailIfDead _mprotect notifyDead isDead _scheduleRelease" '
    BEGIN { n = split(names, list, " "); for (i = 1; i <= n; i++) want[list[i]] = 1 }
    !grab && /^[A-Za-z].*DarlingServer::Thread::[A-Za-z0-9_]+\(/ {
        match($0, /DarlingServer::Thread::[A-Za-z0-9_]+\(/)
        name = substr($0, RSTART + 23, RLENGTH - 24)
        if (name in want) { grab = 1; found[name] = 1 }
    }
    grab { print }
    grab && /^};?$/ { grab = 0 }
    END { for (name in found) printf "%s\n", name > "/dev/stderr" }
' "$root/src/thread.cpp" > "$tmp/s2c_death_extracted.inc" 2> "$tmp/found"
for name in _s2cPerform _mprotect notifyDead isDead _scheduleRelease; do
    grep -qx "$name" "$tmp/found" || { echo "FAIL: Thread::$name not found in $root/src/thread.cpp"; exit 2; }
done

awk '
    /^[a-z].* dtape_semaphore_(create|destroy|up|down|down_simple)\(/ { grab = 1 }
    grab { print }
    grab && /^};?$/ { grab = 0 }
' "$root/duct-tape/src/semaphore.c" > "$tmp/semaphore_functions.c"
[[ $(grep -c '^[a-z].* dtape_semaphore_' "$tmp/semaphore_functions.c") == 5 ]] || {
    echo "FAIL: dtape_semaphore_* functions not found in $root/duct-tape/src/semaphore.c"; exit 2; }
cat "$tests/s2c_death_sem_model.c" "$tmp/semaphore_functions.c" > "$tmp/sem_model.c"

"${CC:-cc}" -std=gnu11 -O1 -Wall -Werror=implicit-function-declaration -c "$tmp/sem_model.c" -o "$tmp/sem_model.o"
"${CXX:-c++}" -std=gnu++17 -O1 -Wall -Wno-unused-function -pthread -I "$tmp" -c "$tests/s2c_death_probe.cpp" -o "$tmp/probe.o"
"${CXX:-c++}" -pthread "$tmp/probe.o" "$tmp/sem_model.o" -o "$tmp/probe"
"$tmp/probe"
