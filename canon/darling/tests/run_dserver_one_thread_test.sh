#!/usr/bin/env bash
# The server's one thread receives the calls and runs them: dserver_one_thread_probe.c says what is asked. A fresh darlingserver (--unprivileged-prefix, no phone;
# it refuses root), the tree's generated rpc.h for the call layouts.   run_dserver_one_thread_test.sh DARLING_TREE DARLINGSERVER   (a server built for this host)
set -uo pipefail
tree=$(realpath "${1:?usage: run_dserver_one_thread_test.sh DARLING_TREE DARLINGSERVER}")
ds=$(realpath "${2:?darlingserver binary}")
here=$(dirname "$(realpath "$0")")
w=$(mktemp -d /tmp/done.XXXXXX) # short: the socket's path must fit sun_path
src=$tree/src/external/darlingserver
server=
trap '[ -z "$server" ] || kill "$server" 2>/dev/null; rm -rf -- "$w"' EXIT
python3 -B "$src/scripts/generate-rpc-wrappers.py" "$w/gen/include/darlingserver/rpc.h" "$w/gen/internal-include/darlingserver/rpc.internal.h" "$w/gen/src/rpc.c" '"../include/darlingserver/rpc.h"' || exit 2
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-attributes -Wno-unused-value -include stdarg.h -pthread -I"$w/gen/include" -I"$src/include" -o "$w/probe" "$here/dserver_one_thread_probe.c" || exit 2
mkdir "$w/p"
"$ds" --unprivileged-prefix "$w/p" > "$w/server.log" 2>&1 &
server=$!
for _ in $(seq 100); do [ -S "$w/p/.darlingserver.sock" ] && break; sleep 0.1; done
timeout 120 "$w/probe" "$w/p" "$server"
rc=$?
kill -0 "$server" 2>/dev/null || { echo "FAIL the server has ended"; rc=1; }
[ "$rc" = 0 ] || tail -n 5 "$w/server.log"
exit "$rc"
