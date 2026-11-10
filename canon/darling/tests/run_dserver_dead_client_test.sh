#!/bin/bash
# lab 3 v46 (L3-0267): darlingserver survives clients that die mid-RPC and calls that fail on client memory.
#   run_dserver_dead_client_test.sh DARLINGSERVER [N]     exit 0 = pass
# Builds the plain-Linux client, starts DARLINGSERVER --unprivileged-prefix in a temporary prefix (no namespace, no
# launchd; refuses root), runs the client, and checks the server is still alive and never logged "terminate called".
set -u
DS=$1; N=${2:-300}; D=$(cd "$(dirname "$0")" && pwd); W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
gcc -O1 -Wall -o "$W/client" "$D/dserver_dead_client_test.c" || exit 2
mkdir -p "$W/pfx"; ulimit -c 0
"$DS" --unprivileged-prefix "$W/pfx" > "$W/server.log" 2>&1 & S=$!
for i in $(seq 1 100); do [ -S "$W/pfx/.darlingserver.sock" ] && break; sleep 0.1; done
timeout 300 "$W/client" "$W/pfx" "$N"; rc=$?
sleep 1; alive=0; kill -0 $S 2>/dev/null && alive=1; kill $S 2>/dev/null; wait $S 2>/dev/null
grep -a "terminate called\|what():" "$W/server.log" && rc=8
[ $alive = 1 ] || { echo "FAIL: darlingserver died"; rc=9; }
echo "client rc=$rc server_alive=$alive"; exit $rc
