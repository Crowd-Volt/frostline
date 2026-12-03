#!/usr/bin/env bash
# D297: the semaphore wait restart (mach_traps.c), cut from the tree and compiled on the host against the scripted server in
# semaphore_restart_host.c. It runs a guest signal handler at every hook point between a suspend-aborted send and the next one,
# which a device cannot do on purpose.
set -euo pipefail
darling=$(realpath "${1:?usage: run_semaphore_restart_test.sh DARLING_TREE}")
tests=$(dirname "$(realpath "$0")")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
traps="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/mach/impl/mach_traps.c"
awk '/^ \* Frostline D297: a thread suspend/ { on = 1; print "/*" } /^kern_return_t clock_sleep_trap_impl\(/ { on = 0 } on' \
    "$traps" > "$tmp/d297_section.inc"
grep -q 'semaphore_timedwait_signal_trap_impl' "$tmp/d297_section.inc" || { echo "FAIL no D297 section in $traps"; exit 1; }
"${CC:-cc}" -std=gnu11 -O1 -Wall -Werror -Wno-unused-function -I "$tmp" "$tests/semaphore_restart_host.c" -o "$tmp/probe"
"$tmp/probe"
