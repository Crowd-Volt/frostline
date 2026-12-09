#!/usr/bin/env bash
# D325: a darlingserver reply or kqchan message that sendmmsg refuses with ENOBUFS, ENOMEM or ETOOMANYREFS stays queued
# and is sent again on a short timer; sendMany neither sleeps on the caller's thread nor drops it (ETOOMANYREFS alone
# gives up on a head after 200 ms). The probes are darlinghq/darlingserver's tests/host/message_send_stall_test.cpp
# (d50967d) and kqchan_send_stall_test.cpp (80c71af), GPL-3.0, adapted to the tree's real message.cpp, kqchan.cpp and
# server.cpp monitor registry, with sendmmsg wrapped (-Wl,--wrap=sendmmsg) to fail on request.
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_send_stall_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
cxx=${CXX:-c++}
flags=(-std=gnu++17 -O2 -Wall -Wno-reorder -Wno-sign-compare -pthread -I"$root/internal-include" -I"$root/include")

# print each named top-level function of a source file verbatim, through its closing "};", "}" or empty body "{};"
extract() {
    local src=$1 name
    shift
    for name in "$@"; do
        awk -v n="$name(" '
            !on && /^[^[:space:]#]/ && (index($0, n) == 1 || index($0, " " n)) { on = 1 }
            on { print }
            on && (/^};?$/ || /^[ \t]*[{][}];$/) { on = 0; found = 1 }
            END { exit found ? 0 : 1 }
        ' "$src" || { echo "extract: $name not found in $src" >&2; exit 1; }
        echo
    done
}

# 1. the server's reply queue: the real message.cpp
defs=()
grep -q 'retryTimeoutMs' "$root/internal-include/darlingserver/message.hpp" && defs+=(-DDSERVER_HAS_RETRY_TIMEOUT)
"$cxx" "${flags[@]}" "${defs[@]}" -Wl,--wrap=sendmmsg -o "$tmp/send" "$tests/dserver_send_stall_probe.cpp" "$root/src/message.cpp"
mkdir "$tmp/s"
send_rc=0
timeout 60 "$tmp/send" "$tmp/s" > "$tmp/send.out" 2>&1 || send_rc=$?
cat "$tmp/send.out"

# 2. a kqchan's outbox: Kqchan::setup(), ~Kqchan() and the send methods cut out of kqchan.cpp, the monitor registry
#    and Monitor methods cut out of server.cpp
mkdir -p "$tmp/stub/darlingserver"
printf '%s\n' '#pragma once' '// stand-in for the duct-tape header; kqchan.hpp only names this type' \
    'typedef struct dtape_kqchan_mach_port dtape_kqchan_mach_port_t;' > "$tmp/stub/darlingserver/duct-tape.h"
extract "$root/src/server.cpp" DarlingServer::Server::addMonitor DarlingServer::Server::removeMonitor \
    DarlingServer::Monitor::Monitor DarlingServer::Monitor::fd > "$tmp/monitor.inc"
extract "$root/src/kqchan.cpp" DarlingServer::Kqchan::setup DarlingServer::Kqchan::~Kqchan > "$tmp/kqchan.inc"
for name in _sendQueued _armSendRetry _stopMonitoring; do   # absent before D325
    if grep -q "^void DarlingServer::Kqchan::$name(" "$root/src/kqchan.cpp"; then
        extract "$root/src/kqchan.cpp" "DarlingServer::Kqchan::$name" >> "$tmp/kqchan.inc"
    fi
done
"$cxx" -I"$tmp/stub" "${flags[@]}" -DMONITOR_REGISTRATION_INC="\"$tmp/monitor.inc\"" -DKQCHAN_SEND_INC="\"$tmp/kqchan.inc\"" \
    -Wl,--wrap=sendmmsg -o "$tmp/kqchan" "$tests/dserver_kqchan_send_stall_probe.cpp" "$root/src/message.cpp" "$root/src/utility.cpp"
kq_rc=0
timeout 60 "$tmp/kqchan" > "$tmp/kqchan.out" 2>&1 || kq_rc=$?
cat "$tmp/kqchan.out"
skipped=$(cat "$tmp/send.out" "$tmp/kqchan.out" | grep -c '^SKIP' || true)

if [ "$send_rc" -ne 0 ] || [ "$kq_rc" -ne 0 ]; then
    echo "D325 send stall FAILED (reply queue rc=$send_rc, kqchan rc=$kq_rc)"
    exit 1
fi
if [ "$skipped" -gt 0 ]; then
    echo "D325 send stall PASSED with $skipped real-ETOOMANYREFS checks SKIPPED (the kernel did not refuse; no spin guard ran)"
else
    echo "D325 send stall PASSED"
fi
