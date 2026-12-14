#!/usr/bin/env bash
# D366: a kqchan request holds the duct-taped thread and task of the client thread it acts for. The real Thread
# impersonation and S2C release functions are cut from the tree's darlingserver/src/thread.cpp, and the current-thread and
# current-task hooks and the death resume from src/server.cpp; impersonate_hold_probe.cpp runs them on stand-in Thread and
# Process classes with counted duct-taped threads and tasks.
set -euo pipefail
darling=$(realpath "${1:?usage: run_impersonate_hold_test.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
root=$darling/src/external/darlingserver
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0

awk -v names="impersonate impersonatingDtapeThread impersonatingDtapeTask impersonatingThread _s2cFinishRelease isDead" '
    BEGIN { n = split(names, list, " "); for (i = 1; i <= n; i++) want[list[i]] = 1 }
    !grab && /^[A-Za-z].*DarlingServer::Thread::[A-Za-z0-9_]+\(/ {
        match($0, /DarlingServer::Thread::[A-Za-z0-9_]+\(/)
        name = substr($0, RSTART + 23, RLENGTH - 24)
        if (name in want) { grab = 1; found[name] = 1 }
    }
    grab { print }
    grab && /^};?$/ { grab = 0 }
    END { for (name in found) printf "%s\n", name > "/dev/stderr" }
' "$root/src/thread.cpp" > "$tmp/thread_extracted.inc" 2> "$tmp/found"
for name in impersonate impersonatingDtapeThread impersonatingDtapeTask impersonatingThread _s2cFinishRelease isDead; do
    grep -qx "$name" "$tmp/found" || { echo "FAIL: Thread::$name not found in $root/src/thread.cpp"; exit 2; }
done

awk '
    /^static std::(mutex|unordered_map<void\*, std::weak_ptr<DarlingServer::Thread>>) impersonatedWait/ { print; next }
    /^static void (publish|retire)ImpersonatedWaitOwner\(/ || /^void DarlingServer::Server::resumeImpersonatingWaiter\(/ { top = 1 }
    top { print }
    top && /^};?$/ { top = 0 }
    /^\tstatic dtape_(task|thread)_t\* dtape_hook_current_(task|thread)\(void\) \{/ {
        hook = 1; match($0, /current_(task|thread)/); print "struct Hooks_" substr($0, RSTART + 8, RLENGTH - 8) " {" }
    hook { print }
    hook && /^\t};?$/ { hook = 0; print "};" }
' "$root/src/server.cpp" > "$tmp/server_extracted.inc"
for want in impersonatedWaitMutex impersonatedWaitOwners publishImpersonatedWaitOwner resumeImpersonatingWaiter dtape_hook_current_task dtape_hook_current_thread; do
    grep -q "$want" "$tmp/server_extracted.inc" || { echo "FAIL: $want not found in $root/src/server.cpp"; exit 2; }
done

"${CXX:-c++}" -std=gnu++17 -O1 -Wall -Wno-unused-function -pthread -I "$tmp" "$tests/impersonate_hold_probe.cpp" -o "$tmp/probe"
"$tmp/probe"
