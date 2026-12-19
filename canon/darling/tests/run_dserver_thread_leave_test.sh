#!/usr/bin/env bash
# D373: doWork's own throw leaves the thread as doneWorking does, and releases a dead one;
# the kernel async runner has no catch, so a throw out of kernel work ends the server (D369 removed the one it had). The
# tree's real d369LeaveAndThrow (src/external/darlingserver/src/thread.cpp) is cut out and run on the host inside a model
# Thread (dserver_thread_leave_probe.cpp); the runner is read.
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_thread_leave_test.sh DARLING_TREE}")
ds=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
fail=0

# the runner, from its signature through the first line that closes it at column 0: no try, no catch
awk '/^static void kernelAsyncRunnerThreadWorker\(/ { on = 1 } on { print } on && /^};?$/ { exit }' "$ds/src/thread.cpp" > "$tmp/runner.inc"
grep -q 'func();' "$tmp/runner.inc" || { echo "FAIL no kernelAsyncRunnerThreadWorker running func() in $ds/src/thread.cpp"; exit 2; }
if grep -qwE 'try|catch' "$tmp/runner.inc"; then
    echo "FAIL runner-has-no-catch: kernelAsyncRunnerThreadWorker catches (a throw there must end the server: SEC-2972 F1)"; fail=1
else
    echo "PASS runner-has-no-catch"
fi

# the lambda, from its line through the first line that closes it at its own indentation
awk '/auto d369LeaveAndThrow = \[&\]\(const char\* what\) \{/ { on = 1 } on { print } on && /^\t};$/ { exit }' "$ds/src/thread.cpp" > "$tmp/leave.inc"
grep -q 'throw D369ThreadLeft' "$tmp/leave.inc" || { echo "FAIL no d369LeaveAndThrow in $ds/src/thread.cpp"; exit 2; }
awk '/struct D369ThreadLeft/ { on = 1 } on { print } on && /^[[:space:]]*};$/ { exit }' "$ds/internal-include/darlingserver/thread.hpp" > "$tmp/type.inc"
grep -q 'D369ThreadLeft' "$tmp/type.inc" || { echo "FAIL no D369ThreadLeft in $ds/internal-include/darlingserver/thread.hpp"; exit 2; }
${CXX:-c++} -std=gnu++17 -O1 -Wall -Wno-unused-function -DLEAVE_INC="\"$tmp/leave.inc\"" -DD369_TYPE_INC="\"$tmp/type.inc\"" \
    -o "$tmp/probe" "$tests/dserver_thread_leave_probe.cpp"
"$tmp/probe" || fail=1
exit $fail
