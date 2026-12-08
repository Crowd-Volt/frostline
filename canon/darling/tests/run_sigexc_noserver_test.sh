#!/usr/bin/env bash
# D309: a signal on a thread without a darlingserver connection is passed on to the process (or, for a fault, on the
# main thread or once the server is gone, gets its default action) instead of aborting the process.
# sigexc_noserver_probe.c drives the tree's own handle_signal_without_server() and its helpers, cut out of sigexc.c,
# and mldr's own __darling_thread_rpc_socket() and __darling_thread_terminate(), cut out of elfcalls/threads.c, with real
# threads and signals.
set -euo pipefail
darling=$(realpath "${1:?usage: run_sigexc_noserver_test.sh DARLING_TREE}")
src=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/signal/sigexc.c
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
awk '/^static bool sigexc_is_thread_fault\(/ { grab = 1 } /^void sigexc_handler\(/ { exit } grab { print }' "$src" > "$tmp/noserver.inc"
grep -q 'handle_signal_without_server' "$tmp/noserver.inc" || { echo "FAIL: sigexc.c has no handle_signal_without_server()"; exit 1; }
threads=$darling/src/startup/mldr/elfcalls/threads.c
awk '/^int __darling_thread_rpc_socket\(void\) \{/ { grab = 1 } grab { print } grab && /^\};?$/ { exit }' "$threads" > "$tmp/rpc_socket.inc"
grep -q '__darling_thread_rpc_socket' "$tmp/rpc_socket.inc" || { echo "FAIL: threads.c has no __darling_thread_rpc_socket()"; exit 1; }
awk '/^int __darling_thread_terminate\(void\* stackaddr,/ { grab = 1 } grab { print } grab && /^}$/ { exit }' "$threads" > "$tmp/terminate.inc"
grep -q '__builtin_unreachable' "$tmp/terminate.inc" || { echo "FAIL: threads.c has no __darling_thread_terminate()"; exit 1; }
here=$(dirname "$(realpath "$0")")
${CC:-cc} -std=gnu11 -O1 -pthread -I"$tmp" -o "$tmp/probe" "$here/sigexc_noserver_probe.c" "$here/sigexc_noserver_shim.c" \
    "$here/sigexc_noserver_mldr.c"
"$tmp/probe"
