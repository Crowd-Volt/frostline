#!/usr/bin/env bash
# D462: a thread that ends signals the semaphore of whoever waits for it, and asks darlingserver for no signal when it was given none, as XNU's
# bsdthread_terminate does (a thread of a dispatch queue never has one). The tree's own bsdthread_terminate.c is compiled as it is; the calls that it
# makes are stand-ins that write down their order.    run_thread_end_test.sh DARLING_TREE
set -euo pipefail
darling=$(realpath "${1:?usage: run_thread_end_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
source=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/bsdthread/bsdthread_terminate.c
# its headers are iOS's: each is an empty file here, and t.c says what they would
grep -o '^#include <[^>]*>' "$source" | sed 's/.*<\(.*\)>/\1/' | grep -v '^std' | while read -r header; do
	mkdir -p "$tmp/i/$(dirname "$header")"
	: > "$tmp/i/$header"
done
cat > "$tmp/t.c" <<'C'
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef int kern_return_t;
typedef unsigned ipc_space_t, mach_port_name_t;
static char did[256];
static void say(const char *what, long of) { snprintf(did + strlen(did), sizeof did - strlen(did), "%s(%ld) ", what, of); }
static int mach_task_self(void) { return 259; }
static int mach_driver_get_fd(void) { return 5; }
static void guard_table_remove(int fd) { say("unguard", fd); }
static void sigexc_thread_exit(void) { say("signals", 0); }
static unsigned long pthread_obj_size = 4096;
#include SOURCE
kern_return_t mach_port_deallocate(ipc_space_t task, mach_port_name_t name) { (void)task; say("port", name); return 0; }
int semaphore_signal_trap_impl(int name) { say("signal", name); return name ? 0 : 15; }
void _xtrace_thread_exit(void) {}
void __lab3_rx_forget(int socket) { say("forget", socket); }
int __darling_thread_terminate(void *stack, unsigned long freesize, unsigned long size) { (void)stack; (void)size; say("end", freesize); return 0; }

static int bad;
static void row(const char *what, int port, int semaphore, const char *wanted)
{
	did[0] = 0;
	sys_bsdthread_terminate((void *)(uintptr_t)65536, 77, port, semaphore);
	int ok = strcmp(did, wanted) == 0;
	printf("ROW %s %s: %s\n", ok ? "PASS" : "FAIL", what, did);
	bad |= !ok;
}

int main(void)
{
	row("nobody waits for it: no signal is asked for", 1027, 0, "port(1027) unguard(5) signals(0) forget(5) end(77) ");
	row("somebody waits: told once, after the thread's own name is gone", 1027, 2051, "port(1027) signal(2051) unguard(5) signals(0) forget(5) end(77) ");
	row("no name of its own", 0, 2051, "signal(2051) unguard(5) signals(0) forget(5) end(77) ");
	return bad;
}
C
"${CC:-cc}" -std=gnu11 -O1 -g -Wall -DBSDTHREAD_WRAP_LINUX_PTHREAD -DSOURCE="\"$source\"" -I"$tmp/i" -o "$tmp/t" "$tmp/t.c"
"$tmp/t"
