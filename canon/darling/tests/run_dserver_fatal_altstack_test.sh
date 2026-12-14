#!/usr/bin/env bash
# D367 (#3039): a fatal signal that a darlingserver work-queue worker takes (one of the threads that run the microthreads)
# leaves the same d187-fatal-signal line as one on the main thread, and the line names the thread (tid=, thread=main or
# worker). sigaltstack is per thread and only the main thread had one, so a worker whose stack ran out could not run the
# handler: darlingserver ended with no line. The probe drives the tree's real fatal-signal code, cut out of
# src/darlingserver.cpp; on a tree without D367 (no dserver_worker_fatal_altstack) a worker gets no alternate stack, as
# before, and worker-stack-overflow fails. The server Frostline runs (--unprivileged-prefix) installed no handler at all
# before D367; the after arm checks that its branch of main does.
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_fatal_altstack_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
cxx=${CXX:-c++}
flags=(-std=gnu++17 -O0 -Wall -Wno-unused-function -pthread -I"$tmp")
rc=0

# the fatal-signal code: from its first static through the line before main (the formatter, the handler, its installer and,
# with D367, the per-worker alternate stack)
awk '/^static int dserver_fatal_backtrace/ { on = 1 } /^int main\(/ { on = 0 } on { print }' "$root/src/darlingserver.cpp" \
    > "$tmp/fatal.inc"
grep -q '^static void dserver_fatal_signal(' "$tmp/fatal.inc" || { echo "FAIL no dserver_fatal_signal in src/darlingserver.cpp"; exit 2; }
if grep -q '^void dserver_worker_fatal_altstack(void)' "$tmp/fatal.inc"; then
    arm=after
    # every work item runs through Server::_worker: it takes its alternate stack before the thread's work
    awk '/^void DarlingServer::Server::_worker\(/ { on = 1 } on && /dserver_worker_fatal_altstack\(\)/ { got = 1 }
         on && /doWork\(\)/ { exit got ? 0 : 1 } END { if (!got) exit 1 }' "$root/src/server.cpp" \
        && echo "PASS the-worker-takes-its-stack-before-work" \
        || { echo "FAIL the-worker-takes-its-stack-before-work"; rc=1; }
    # Frostline starts each device's server with --unprivileged-prefix, a branch of main that returns before the container
    # launch's installer: it installs the handler itself, before its Server exists (sealed .38 never did, lab 7 12-14)
    awk '/--unprivileged-prefix"\) == 0/ { on = 1 } on && /dserver_install_fatal_signal_log\(\)/ { got = 1 }
         on && /new DarlingServer::Server/ { exit got ? 0 : 1 } END { if (!got) exit 1 }' "$root/src/darlingserver.cpp" \
        && echo "PASS the-unprivileged-prefix-server-logs-its-fatal-signal" \
        || { echo "FAIL the-unprivileged-prefix-server-logs-its-fatal-signal"; rc=1; }
else
    arm=before
    flags+=(-DOLD_FATAL)
fi
echo "arm=$arm"
"$cxx" "${flags[@]}" -o "$tmp/probe" "$tests/dserver_fatal_altstack_probe.cpp"
timeout 120 "$tmp/probe" || rc=1
exit $rc
