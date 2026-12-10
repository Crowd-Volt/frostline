#!/usr/bin/env bash
# D331: darlingserver opens <prefix>/private/var/log/dserver.log once, in Server::Server before the socket is bound, by
# descriptor below the prefix: O_NOFOLLOW on every folder, mkdirat for a missing one, and always a new file made with
# O_EXCL after whatever was at the name is renamed to dserver.log.1, so a live guest re-planting there gets nothing past
# it. Log::_log writes to that descriptor, never opens the log by path, and still copies to stderr without one. The probe
# drives dserver_frostline_log_open_beneath, logFileFd and Log::openFile cut out of the tree's real logging.cpp; on a
# tree without D331 it drives the old open (create_directories + open by path).
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_log_open_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
cxx=${CXX:-c++}
flags=(-std=gnu++17 -O2 -Wall -I"$tmp")
rc=0

# print the named top-level function of a source file verbatim, through its closing "}"
extract() {
    awk -v n="$2(" '
        !on && /^[^[:space:]#]/ && (index($0, n) == 1 || index($0, " " n)) { on = 1 }
        on { print }
        on && /^};?$/ { on = 0; found = 1 }
        END { exit found ? 0 : 1 }
    ' "$1"
}

if grep -q '^extern "C" int dserver_frostline_log_open_beneath(' "$root/src/logging.cpp"; then
    arm=after
    { extract "$root/src/logging.cpp" dserver_frostline_log_open_beneath
      grep -m1 '^static std::atomic<int> logFileFd' "$root/src/logging.cpp"
      extract "$root/src/logging.cpp" 'void DarlingServer::Log::openFile'; } > "$tmp/log_open.inc"
    # the server opens the log before it binds its socket, and _log never opens it by path
    awk '/^DarlingServer::Server::Server\(/ { on = 1 } on && /Log::openFile\(_prefix\)/ { opened = 1 }
         on && /bind\(_listenerSocket/ { exit opened ? 0 : 1 } END { if (!opened) exit 1 }' "$root/src/server.cpp" \
        && echo "PASS the-server-opens-the-log-before-it-binds" \
        || { echo "FAIL the-server-opens-the-log-before-it-binds"; rc=1; }
    extract "$root/src/logging.cpp" 'void DarlingServer::Log::_log' > "$tmp/log_fn"
    if grep -Eq '(^|[^_a-z])f?open(at)?\(|create_directories|ofstream|open_beneath|::open' "$tmp/log_fn"; then
        echo "FAIL log-lines-never-open-the-log-by-path"; rc=1
    else
        echo "PASS log-lines-never-open-the-log-by-path"
    fi
    # without a log file (the open failed) the DSERVER_LOG_STDERR copy still goes to stderr: only the file write waits on it
    if grep -q 'logFile < 0' "$tmp/log_fn" || ! grep -q 'if (logFile >= 0)' "$tmp/log_fn"; then
        echo "FAIL no-log-file-keeps-the-stderr-copy"; rc=1
    else
        echo "PASS no-log-file-keeps-the-stderr-copy"
    fi
else
    arm=before
    flags+=(-DOLD_OPEN)
fi
echo "arm=$arm"
"$cxx" "${flags[@]}" -o "$tmp/probe" "$tests/dserver_log_open_probe.cpp"
mkdir "$tmp/s"
timeout 120 "$tmp/probe" "$tmp/s" || rc=1
exit $rc
