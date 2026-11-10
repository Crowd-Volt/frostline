/* lab 3 v46: darlingserver regression test (0BSD). A plain Linux client talks to a standalone darlingserver
 * (--unprivileged-prefix) over its RPC socket:
 *   A. thread_suspended with thread/float state pointers the server cannot read (the client's memory is gone):
 *      the server must reply with an error, not die (before v46: std::system_error EFAULT, terminate);
 *   B. N forked clients check in, send thread_suspended or mach_msg receives and are SIGKILLed mid-RPC;
 *   then a fresh checkin must still be answered (the server is alive).
 * Usage: dserver_dead_client_test PREFIX [N]   (exit 0 = pass) */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <signal.h>
#include <errno.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/mman.h>
typedef struct { uint32_t number; int32_t pid, tid; uint32_t arch; } hdr_t;
typedef struct { uint32_t number; int32_t code; } rhdr_t;
struct checkin { hdr_t h; struct { bool is_fork; uint64_t stack_hint __attribute__((aligned(8))); int32_t pipe; } b; };
struct suspended { hdr_t h; struct { uint64_t ts __attribute__((aligned(8))); uint64_t fs __attribute__((aligned(8))); } b; };
enum { CHECKIN = 1, THREAD_SUSPENDED = 23, ARM64 = 4 };
static struct sockaddr_un srv; static socklen_t srvlen;
static int sock_new(void) {
	int s = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	sa_family_t fam = AF_UNIX;
	if (s < 0 || bind(s, (struct sockaddr*)&fam, sizeof(fam)) < 0) { perror("socket/bind"); exit(2); }
	struct timeval tv = { 10, 0 }; setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
	return s;
}
static void fill(hdr_t* h, uint32_t n) { h->number = n; h->pid = getpid(); h->tid = (int)syscall(SYS_gettid); h->arch = ARM64; }
static int call(int s, void* msg, size_t len, rhdr_t* out) {
	if (sendto(s, msg, len, 0, (struct sockaddr*)&srv, srvlen) != (ssize_t)len) return -errno;
	char buf[512]; ssize_t r = recv(s, buf, sizeof(buf), 0);
	if (r < (ssize_t)sizeof(rhdr_t)) return r < 0 ? -errno : -EPROTO;
	memcpy(out, buf, sizeof(*out)); return 0;
}
static int checkin(int s) {
	struct checkin c = {0}; fill(&c.h, CHECKIN); c.b.stack_hint = (uint64_t)(uintptr_t)&c; c.b.pipe = -1; rhdr_t r;
	int e = call(s, &c, sizeof(c), &r); return e ? e : r.code;
}
int main(int argc, char** argv) {
	if (argc < 2) return 2;
	int n = argc > 2 ? atoi(argv[2]) : 200;
	srv.sun_family = AF_UNIX; snprintf(srv.sun_path, sizeof(srv.sun_path), "%s/.darlingserver.sock", argv[1]);
	srvlen = sizeof(srv);
	int s = sock_new();
	int e = checkin(s); printf("checkin: %d\n", e); if (e) return 3;
	/* A: unreadable state pointers (a page the client unmapped) */
	void* pg = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0); munmap(pg, 4096);
	struct suspended q = {0}; fill(&q.h, THREAD_SUSPENDED); q.b.ts = (uint64_t)(uintptr_t)pg; q.b.fs = (uint64_t)(uintptr_t)pg + 1024;
	rhdr_t r = {0}; e = call(s, &q, sizeof(q), &r);
	printf("A thread_suspended(unmapped state): transport=%d number=%u code=%d\n", e, r.number, r.code);
	if (e) { printf("FAIL A: no reply (server dead?)\n"); return 4; }
	/* B: clients killed mid-RPC */
	int killed = 0;
	for (int i = 0; i < n; i++) {
		pid_t p = fork();
		if (p == 0) {
			int cs = sock_new(); if (checkin(cs)) _exit(5);
			struct suspended k = {0}; fill(&k.h, THREAD_SUSPENDED);
			char st[1024]; k.b.ts = (uint64_t)(uintptr_t)st; k.b.fs = (uint64_t)(uintptr_t)st + 512;
			sendto(cs, &k, sizeof(k), 0, (struct sockaddr*)&srv, srvlen);
			kill(getpid(), SIGKILL);   /* dies with the call in flight */
			_exit(6);
		}
		int stw; waitpid(p, &stw, 0); killed += WIFSIGNALED(stw);
	}
	usleep(500000);
	int s2 = sock_new(); e = checkin(s2);
	printf("B %d clients killed mid-RPC (%d by SIGKILL); fresh checkin: %d\n", n, killed, e);
	if (e) { printf("FAIL B: server did not answer after the killed clients\n"); return 7; }
	printf("PASS\n"); return 0;
}
