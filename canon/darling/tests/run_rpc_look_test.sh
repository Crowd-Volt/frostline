#!/usr/bin/env bash
# A call that waits for nothing looks for its answer before it sleeps (dserver-rpc-defs.h, rpc_receive). The tree's own function is cut out of the header and runs
# against real sockets; every system call it makes is counted. When it looks and when it sleeps is asked with a clock of the test's own and a server that has
# to be woken when nothing came for a while, so that the answer does not depend on how busy this machine is.   run_rpc_look_test.sh DARLING_TREE
set -euo pipefail
darling=$(realpath "${1:?usage: run_rpc_look_test.sh DARLING_TREE}")
header=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/include/linux_premigration/resources/dserver-rpc-defs.h
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
sed -n '/^#define LAB3_S2C_MAGIC/,/^#define dserver_rpc_hooks_receive_message_soon/p' "$header" > "$tmp/receive.h"
# the processor's counter and its pause become the test's
sed -i -E '/^static inline uint64_t rpc_look_ticks/d; s/^#ifdef __aarch64__$/#if 1/; s/__asm__ volatile\("isb"\)/(void)0/' "$tmp/receive.h"
grep -q 'rpc_receive' "$tmp/receive.h" || { echo "FAIL: the header has no rpc_receive"; exit 1; }
cat > "$tmp/probe.c" <<'PROBE'
#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>
#define LINUX_EAGAIN 11
#define dserver_rpc_hooks_msghdr_t struct msghdr
typedef struct { uint32_t call_number; int pid, tid, architecture, s2c_number; } dserver_s2c_callhdr_t;
/* what rpc.h says of one call */
enum { dserver_callnum_mach_msg_overwrite = 77 };
typedef struct { int number; } dserver_rpc_callhdr_t;
typedef struct { uint64_t msg; int32_t option; uint32_t send_size, rcv_size, rcv_name, timeout; } dserver_call_mach_msg_overwrite_t;
typedef struct { dserver_rpc_callhdr_t header; dserver_call_mach_msg_overwrite_t body; } dserver_rpc_call_mach_msg_overwrite_t;
static int looked, slept, executed;
/* the test's clock counts tenths of a us. MODEL: a server that sleeps 5 us after its last answer, and then takes WAKE us more to answer; a client that sleeps
 * takes as long to come back */
#define WAKE 50
static bool model;
static uint64_t clock_now, answer_at, server_idle;
static uint32_t answer[2];
static uint64_t rpc_look_ticks(void)
{
	struct timespec t;
	if (model)
		return clock_now += 1;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 10000000ull + t.tv_nsec / 100;
}
static uint64_t rpc_look_ticks_of(unsigned int us) { return us * 10ull; }
static long model_receive(struct msghdr* m, bool wait)
{
	clock_now += 3;
	if (clock_now < answer_at)
	{
		if (!wait)
			return -EAGAIN;
		clock_now = answer_at + WAKE * 10;
	}
	memcpy(m->msg_iov->iov_base, answer, sizeof answer);
	m->msg_controllen = 0;
	server_idle = answer_at;
	return sizeof answer;
}
static long counted(long nr, long a, long b, long c, long d)
{
	if (nr == __NR_recvmsg)
		*(c & MSG_DONTWAIT ? &looked : &slept) += 1;
	if (nr == __NR_recvmsg && model)
		return model_receive((struct msghdr*)b, !(c & MSG_DONTWAIT));
	long r = syscall(nr, a, b, c, d);
	return r < 0 ? -errno : r;
}
#define PICK(nr, a, b, c, d, ...) counted(nr, (long) (a), (long) (b), (long) (c), (long) (d))
#define LINUX_SYSCALL(...) PICK(__VA_ARGS__, 0, 0, 0, 0, 0)
#define __simple_printf printf
static long lab3_s2c_execute(int socket, struct msghdr* m) { executed++; return 0; }
#include "receive.h"
struct lab3_rx_slot __lab3_rx_table[LAB3_RX_SLOTS];
struct rpc_look __rpc_look;

static int client, server, failed;
static volatile int answer_after; /* us */
static volatile bool first_a_call; /* the server asks something back before it answers */
static double us(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e6 + t.tv_nsec / 1e3; }
static void* serve(void* x)
{
	uint32_t n[8];
	while (recv(server, n, sizeof n, 0) > 0)
	{
		double begin = us();
		if (answer_after > 200)
			usleep(answer_after);
		while (us() - begin < answer_after)
			;
		if (first_a_call)
			send(server, &(dserver_s2c_callhdr_t) { .call_number = LAB3_S2C_MAGIC }, sizeof(dserver_s2c_callhdr_t), 0);
		int fd = dup(0); /* an answer that carries a descriptor */
		char control[CMSG_SPACE(sizeof(int))] = { 0 };
		struct iovec v = { n, 8 };
		struct msghdr m = { .msg_iov = &v, .msg_iovlen = 1, .msg_control = control, .msg_controllen = sizeof control };
		*CMSG_FIRSTHDR(&m) = (struct cmsghdr) { .cmsg_level = SOL_SOCKET, .cmsg_type = SCM_RIGHTS, .cmsg_len = CMSG_LEN(sizeof(int)) };
		memcpy(CMSG_DATA(CMSG_FIRSTHDR(&m)), &fd, sizeof fd);
		sendmsg(server, &m, 0);
		close(fd);
	}
	return NULL;
}

static int wrong;
static void ask(int calls, int pause, bool soon)
{
	static uint32_t number = 5;
	looked = slept = 0;
	for (int i = 0; i < calls; i++)
	{
		uint32_t out[2] = { ++number, ~number }, in[32] = { 0 };
		char control[CMSG_SPACE(sizeof(int))];
		struct iovec v = { in, sizeof in };
		struct msghdr m = { .msg_iov = &v, .msg_iovlen = 1, .msg_control = control, .msg_controllen = sizeof control };
		if (pause)
			usleep(pause);
		send(client, out, sizeof out, 0);
		long r = soon ? dserver_rpc_hooks_receive_message_soon(client, &m) : dserver_rpc_hooks_receive_message(client, &m);
		int fd = -1;
		if (m.msg_controllen >= CMSG_LEN(sizeof(int)))
			memcpy(&fd, CMSG_DATA(CMSG_FIRSTHDR(&m)), sizeof fd);
		if (r != 8 || in[0] != out[0] || in[1] != out[1] || fd < 0 || close(fd))
			wrong++;
	}
}
/* the same calls against the model; between: us from an answer to the next call, after: us that the server needs for one */
static void ask_model(int calls, int between, int after, bool soon)
{
	static uint32_t number = 5;
	looked = slept = 0;
	for (int i = 0; i < calls; i++)
	{
		uint32_t in[32] = { 0 };
		struct iovec v = { in, sizeof in };
		struct msghdr m = { .msg_iov = &v, .msg_iovlen = 1 };
		clock_now += between * 10;
		answer[0] = ++number;
		answer[1] = ~number;
		answer_at = clock_now + (clock_now - server_idle > 50 ? WAKE * 10 : 0) + after * 10;
		if ((soon ? dserver_rpc_hooks_receive_message_soon(77, &m) : dserver_rpc_hooks_receive_message(77, &m)) != 8 || in[0] != number || in[1] != ~number)
			wrong++;
	}
}
#define ROW(name, ok) do { bool ok_ = (ok); printf("%s %s: looked %d times, slept %d times, %d wrong\n", ok_ && !wrong ? "PASS" : "FAIL", name, looked, slept, wrong); failed |= !ok_ || wrong; } while (0)

int main(void)
{
	pthread_t t;
	int pair[2];
	socketpair(AF_UNIX, SOCK_DGRAM, 0, pair);
	client = pair[0];
	server = pair[1];
	pthread_create(&t, NULL, serve, NULL);
	answer_after = 5;
	ask(200, 0, false);
	ROW("a call that may wait goes to sleep at once", looked == 0 && slept == 200);
	ask(200, 1000, true);
	ROW("a call that comes alone goes to sleep at once", looked == 0 && slept == 200);
	ask(3000, 0, true);
	ROW("one that follows another has the right answer", true);
	first_a_call = true;
	ask(500, 0, true);
	ROW("and does what the server asks for in between", executed == 500);
	first_a_call = false;
	model = true;
	ask_model(200, 1000, 5, true);
	ROW("a call that comes alone sleeps at once, by the test's clock too", looked == 0 && slept == 200);
	ask_model(3000, 1, 5, true);
	ROW("one that follows another finds its answer without sleeping, though both slept at first", slept <= 40);
	ask_model(3000, 1, 400, true);
	ROW("where the answers come late it sleeps, and looks at each 16th", slept == 3000 && looked < 3000 / 16 * 100 + 4 * 40);
	ask_model(100, 1, 5, true);
	ROW("and looks again when they come soon, though both sides slept", slept <= 20);
	ask_model(1000, 1, 5, true);
	ROW("and stays with it", slept == 0);
	ask_model(4, 1, 5, false);
	ROW("a call that may wait goes to sleep at once in the middle of all that", looked == 0 && slept == 4);
	model = false;
	const struct { int number, option; uint32_t timeout; bool waits; } messages[] = {
		{ 77, 1, 0, false }, { 77, 1 | 0x10, 0, false }, { 77, 1 | 0x10, 5, true }, { 77, 2, 0, true }, { 77, 3, 0, true }, { 77, 2 | 0x100, 0, false },
		{ 77, 2 | 0x100, 1, true }, { 77, 3 | 0x100, 0, false }, { 78, 1, 0, true } };
	looked = slept = 0;
	bool ok = true;
	for (unsigned i = 0; i < sizeof messages / sizeof *messages; i++)
	{
		dserver_rpc_call_mach_msg_overwrite_t m = { { messages[i].number }, { .option = messages[i].option, .timeout = messages[i].timeout } };
		ok &= rpc_waits_for_nothing(&m.header) == !messages[i].waits;
	}
	ROW("of the Mach messages it looks for those that wait for nothing", ok);
	return failed;
}
PROBE
"${CC:-cc}" -std=gnu11 -O2 -Wall -Wno-unused-function -Wno-unused-parameter -pthread -I"$tmp" -o "$tmp/probe" "$tmp/probe.c"
"$tmp/probe"
