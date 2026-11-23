/* Darling D256-D260 box probe (0BSD; lane darling-identity). A plain Linux driver runs a REAL darlingserver
 * (--unprivileged-prefix) and raw RPC clients in one unprivileged pid namespace, and reports for each identity hole whether
 * the server lets it through. No device, no launchd, no Apple file: the same kind of setup as dserver_dead_client_test.c.
 *
 *   unshare -Urpf --mount-proc dserver_identity_probe DARLINGSERVER PREFIX      (run_dserver_identity_probe.sh does this)
 *
 * The driver is pid 1 and root of an outer user namespace (it picks pids through ns_last_pid). darlingserver refuses root,
 * so it runs in an inner user namespace as uid 1000 (mapped to the outer root, the real user). Each client joins that inner
 * namespace, drops every capability and allows any ptracer (so darlingserver can copy out into it, as mldr's D253 grant
 * would allow the checked server). Prints `ROW key=value`; exit 0 unless the probe itself failed.
 * Only probe processes it starts are ever named: never run it against a device's server. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>
#include <linux/capability.h>

typedef struct { uint32_t number; int32_t pid, tid; uint32_t arch; } hdr_t;
typedef struct { uint32_t number; int32_t code; } rhdr_t;
struct checkin { hdr_t h; struct { bool is_fork; uint64_t stack_hint __attribute__((aligned(8))); int32_t pipe; } b; };
struct tfp { hdr_t h; struct { uint32_t target_tport; int32_t pid; uint64_t t __attribute__((aligned(8))); } b; };
struct idq { hdr_t h; struct { int32_t pidfd; } b; };
struct idr { rhdr_t h; struct { uint32_t val[8]; uint64_t eid __attribute__((aligned(8))); } b; };
struct listr { rhdr_t h; struct { uint64_t count __attribute__((aligned(8))); int32_t fd; } b; };
struct dproc { uint32_t pid; uint64_t port_count; };
enum { CHECKIN = 1, TASK_SELF_TRAP = 33, MACH_REPLY_PORT = 36, TASK_FOR_PID = 53, IDENTITY_FOR_PIDFD = 94,
       ARM64 = 4, X86_64 = 2 };
#define DEBUG_LIST_PROCESSES (0x80000000u | 80u)
#define NOREPLY 9999

static struct sockaddr_un srv;
static int userns = -1;

static void die(const char* what) { printf("ROW probe_error=%s errno=%d\n", what, errno); fflush(stdout); exit(3); }

static uint32_t arch(void) {
#if defined(__aarch64__)
	return ARM64;
#else
	return X86_64;
#endif
}

static int sock_new(void) {
	int s = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	sa_family_t fam = AF_UNIX;
	if (s < 0 || bind(s, (struct sockaddr*)&fam, sizeof(fam)) < 0) die("socket");
	struct timeval tv = { 2, 0 };
	setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
	return s;
}

/* send `msg` (with one descriptor when fd >= 0), receive the reply (and one descriptor into *rfd); NOREPLY when dropped */
static int call(int s, void* msg, size_t len, void* reply, size_t rlen, int fd, int* rfd) {
	struct iovec iov = { msg, len };
	char cbuf[CMSG_SPACE(sizeof(int))] = {0};
	struct msghdr mh = { .msg_name = &srv, .msg_namelen = sizeof(srv), .msg_iov = &iov, .msg_iovlen = 1 };
	if (fd >= 0) {
		mh.msg_control = cbuf; mh.msg_controllen = sizeof(cbuf);
		struct cmsghdr* c = CMSG_FIRSTHDR(&mh);
		c->cmsg_level = SOL_SOCKET; c->cmsg_type = SCM_RIGHTS; c->cmsg_len = CMSG_LEN(sizeof(int));
		memcpy(CMSG_DATA(c), &fd, sizeof(int));
	}
	if (sendmsg(s, &mh, 0) != (ssize_t)len) return -errno;
	struct iovec riov = { reply, rlen };
	char rc[CMSG_SPACE(sizeof(int))] = {0};
	struct msghdr rh = { .msg_iov = &riov, .msg_iovlen = 1, .msg_control = rc, .msg_controllen = sizeof(rc) };
	ssize_t r = recvmsg(s, &rh, 0);
	if (r < 0) return (errno == EAGAIN || errno == EWOULDBLOCK) ? NOREPLY : -errno;
	if (rfd) {
		*rfd = -1;
		struct cmsghdr* c = CMSG_FIRSTHDR(&rh);
		if (c && c->cmsg_type == SCM_RIGHTS) memcpy(rfd, CMSG_DATA(c), sizeof(int));
	}
	return r < (ssize_t)sizeof(rhdr_t) ? -EPROTO : ((rhdr_t*)reply)->code;
}

static void hdr(hdr_t* h, uint32_t n, int32_t pid, int32_t tid) { h->number = n; h->pid = pid; h->tid = tid; h->arch = arch(); }
static int32_t me(void) { return getpid(); }
static int32_t mytid(void) { return (int32_t)syscall(SYS_gettid); }

static int checkin(int s, int32_t pid, int32_t tid, int pipe_fd) {
	struct checkin c = {0}; hdr(&c.h, CHECKIN, pid, tid); c.b.stack_hint = (uint64_t)(uintptr_t)&c; c.b.pipe = pipe_fd >= 0 ? 0 : -1;
	rhdr_t r = {0}; return call(s, &c, sizeof(c), &r, sizeof(r), pipe_fd, NULL);
}
static int trap0(int s, uint32_t n, int32_t pid, int32_t tid, uint32_t* name) {
	hdr_t h; hdr(&h, n, pid, tid);
	struct { rhdr_t h; uint32_t name; } r = {0};
	int code = call(s, &h, sizeof(h), &r, sizeof(r), -1, NULL); if (name) *name = r.name; return code;
}
static int task_for_pid(int s, uint32_t self, int32_t target, uint32_t* out) {
	struct tfp c = {0}; hdr(&c.h, TASK_FOR_PID, me(), mytid()); c.b.target_tport = self; c.b.pid = target; c.b.t = (uint64_t)(uintptr_t)out;
	rhdr_t r = {0}; return call(s, &c, sizeof(c), &r, sizeof(r), -1, NULL);
}
static int identity(int s, int32_t target, uint32_t* v5, uint32_t* v7) {
	int fd = (int)syscall(SYS_pidfd_open, target, 0);
	if (fd < 0) return -1000 - errno;
	struct idq c = {0}; hdr(&c.h, IDENTITY_FOR_PIDFD, me(), mytid()); c.b.pidfd = 0;
	struct idr r = {0}; int code = call(s, &c, sizeof(c), &r, sizeof(r), fd, NULL);
	close(fd); *v5 = r.b.val[5]; *v7 = r.b.val[7]; return code;
}
/* the port count darlingserver lists for Darling pid `nsid`, -1 when it has no such entry */
static long ports_of(int s, int32_t nsid) {
	hdr_t h; hdr(&h, DEBUG_LIST_PROCESSES, me(), mytid());
	struct listr r = {0}; int fd = -1;
	if (call(s, &h, sizeof(h), &r, sizeof(r), -1, &fd) != 0 || fd < 0) return -2;
	struct dproc p; long found = -1;
	while (read(fd, &p, sizeof(p)) == sizeof(p)) if ((int32_t)p.pid == nsid) found = (long)p.port_count;
	close(fd); return found;
}

/* ---- clients: each runs commands from the driver over a pipe pair, inside the server's user namespace ---- */
typedef struct { char op; int32_t a, b, c; } cmd_t;
typedef struct { int32_t code; uint32_t u1, u2; int64_t l; } res_t;
typedef struct { pid_t pid; int to, from; } client_t;

static void client_loop(int in, int out) {
	if (setns(userns, CLONE_NEWUSER) != 0) _exit(90);
	struct __user_cap_header_struct ch = { _LINUX_CAPABILITY_VERSION_3, 0 };
	struct __user_cap_data_struct cd[2] = {{0}};
	if (syscall(SYS_capset, &ch, cd) != 0) _exit(91);
	prctl(PR_SET_DUMPABLE, 1);   /* dropping capabilities cleared it; darlingserver must be able to write our memory */
	prctl(PR_SET_PTRACER, PR_SET_PTRACER_ANY);
	prctl(PR_SET_PDEATHSIG, SIGKILL);
	int s = sock_new(); uint32_t self = 0, out_name = 0; cmd_t c;
	while (read(in, &c, sizeof(c)) == sizeof(c)) {
		res_t r = {0};
		switch (c.op) {
		case 'C': r.code = checkin(s, c.a ? c.a : me(), c.b ? c.b : mytid(), c.c ? 0 : -1); break;   /* c: 1 = lifetime pipe at fd 0 */
		case 'S': r.code = trap0(s, TASK_SELF_TRAP, me(), mytid(), &self); r.u1 = self; break;
		case 'R': r.code = trap0(s, MACH_REPLY_PORT, c.a ? c.a : me(), c.b ? c.b : mytid(), &r.u1); break;
		case 'P': out_name = 0; r.code = task_for_pid(s, self, c.a, &out_name); r.u1 = out_name; break;
		case 'I': r.code = identity(s, c.a, &r.u1, &r.u2); break;
		case 'L': r.l = ports_of(s, c.a); break;
		case 'F': {   /* fork a child of this client that checks in and waits */
			pid_t k = fork();
			if (k == 0) { int ks = sock_new(); checkin(ks, me(), mytid(), -1); for (;;) pause(); }
			r.code = k; break; }
		case 'Q': _exit(0);
		}
		if (write(out, &r, sizeof(r)) != sizeof(r)) _exit(92);
	}
	_exit(0);
}

static void set_next_pid(pid_t want) {
	int fd = open("/proc/sys/kernel/ns_last_pid", O_WRONLY);
	char b[32]; int n = snprintf(b, sizeof(b), "%d", want - 1);
	if (fd < 0 || write(fd, b, n) != n) die("ns_last_pid");
	close(fd);
}

/* pipe_rd >= 0: the client gets it as fd 0 (its checkin can send it as a lifetime pipe) */
static client_t spawn(pid_t want, int pipe_rd) {
	int a[2], b[2];
	if (pipe(a) || pipe(b)) die("pipe");
	if (want > 0) set_next_pid(want);
	pid_t p = fork();
	if (p < 0) die("fork");
	if (p == 0) {
		if (pipe_rd >= 0) dup2(pipe_rd, 0);
		close(a[1]); close(b[0]); client_loop(a[0], b[1]);
	}
	close(a[0]); close(b[1]);
	if (want > 0 && p != want) die("pid-control");
	return (client_t){ p, a[1], b[0] };
}
static res_t cmd(client_t* c, char op, int32_t a, int32_t b, int32_t x) {
	cmd_t m = { op, a, b, x }; res_t r = { -7777, 0, 0, 0 };
	if (write(c->to, &m, sizeof(m)) != sizeof(m) || read(c->from, &r, sizeof(r)) != sizeof(r)) die("client-gone");
	return r;
}
static void quit(client_t* c) { cmd_t m = { 'Q', 0, 0, 0 }; if (write(c->to, &m, sizeof(m)) != sizeof(m)) die("quit"); int st; waitpid(c->pid, &st, 0); }

static const char* said(int code) { return code == NOREPLY ? "dropped" : (code == 0 ? "ok" : "error"); }

int main(int argc, char** argv) {
	setvbuf(stdout, NULL, _IOLBF, 0);
	if (argc < 3 || getpid() != 1) { fprintf(stderr, "usage: unshare -Urpf --mount-proc %s DARLINGSERVER PREFIX\n", argv[0]); return 2; }
	srv.sun_family = AF_UNIX; snprintf(srv.sun_path, sizeof(srv.sun_path), "%s/.darlingserver.sock", argv[2]);
	/* darlingserver as uid 1000 of an inner user namespace */
	int go[2], ready[2]; if (pipe(go) || pipe(ready)) die("pipe");
	pid_t ds = fork();
	if (ds == 0) {
		if (unshare(CLONE_NEWUSER)) _exit(80);
		char b = 'u'; close(go[1]); close(ready[0]);
		if (write(ready[1], &b, 1) != 1 || read(go[0], &b, 1) != 1) _exit(81);
		execl(argv[1], argv[1], "--unprivileged-prefix", argv[2], (char*)NULL); _exit(82);
	}
	char rb; close(ready[1]); if (read(ready[0], &rb, 1) != 1) die("userns-child");
	char path[64], map[] = "1000 0 1";
	snprintf(path, sizeof(path), "/proc/%d/setgroups", ds); int f = open(path, O_WRONLY); if (f < 0 || write(f, "deny", 4) != 4) die("setgroups"); close(f);
	snprintf(path, sizeof(path), "/proc/%d/uid_map", ds); f = open(path, O_WRONLY); if (f < 0 || write(f, map, strlen(map)) < 0) die("uid_map"); close(f);
	snprintf(path, sizeof(path), "/proc/%d/gid_map", ds); f = open(path, O_WRONLY); if (f < 0 || write(f, map, strlen(map)) < 0) die("gid_map"); close(f);
	snprintf(path, sizeof(path), "/proc/%d/ns/user", ds); userns = open(path, O_RDONLY | O_CLOEXEC); if (userns < 0) die("userns");
	if (write(go[1], "g", 1) != 1) die("go");
	for (int i = 0; i < 100 && access(srv.sun_path, F_OK) != 0; ++i) usleep(100000);
	if (access(srv.sun_path, F_OK) != 0) die("no-server-socket");

	/* D256 ghost: q checks in as pid 300, which nobody uses; then the real 300 checks in */
	client_t q = spawn(0, -1), w;
	res_t r = cmd(&q, 'C', 300, 0, 0);
	printf("ROW ghost_checkin=%s\n", said(r.code));
	printf("ROW ghost_listed=%d\n", ports_of(sock_new(), 300) >= 0);
	client_t v = spawn(300, -1);
	r = cmd(&v, 'C', 0, 0, 0);
	printf("ROW ghost_victim_checkin=%s\n", said(r.code));

	/* D258 thread aliasing: w names x's thread in a reply-port call. Mach port names are allocated in order in each task's
	 * space (and debug_list_processes' port count reads 0 on a core without extended debug), so: w first takes 8 names of
	 * its own; then x takes one (x1), w's aliased call takes one (wa), x takes one more (x2). In x's space wa follows x1 and
	 * x2 skips one; in w's own space wa would be w's 9th name and x2 would follow x1. */
	w = spawn(0, -1); cmd(&w, 'C', 0, 0, 0);
	client_t x = spawn(0, -1); cmd(&x, 'C', 0, 0, 0);
	uint32_t wlast = 0;
	for (int i = 0; i < 8; ++i) wlast = cmd(&w, 'R', 0, 0, 0).u1;
	uint32_t x1 = cmd(&x, 'R', 0, 0, 0).u1;
	r = cmd(&w, 'R', w.pid, x.pid, 0);
	uint32_t wa = r.u1;
	res_t r2 = cmd(&x, 'R', 0, 0, 0);
	printf("ROW alias_call=%s names w_last=%u x1=%u aliased=%u x2=%u\n", said(r.code), wlast, x1, wa, r2.u1);
	printf("ROW alias_in_victim_space=%d\n", r.code == 0 && wa > x1 && wa < r2.u1);
	printf("ROW alias_victim_still_answered=%s\n", said(r2.code));

	/* D259 task_for_pid: w for x (strangers), w for its own fork child */
	cmd(&w, 'S', 0, 0, 0);
	r = cmd(&w, 'P', x.pid, 0, 0);
	printf("ROW tfp_stranger_kr=%d name=%u\n", r.code, r.u1);
	res_t k = cmd(&w, 'F', 0, 0, 0); usleep(200000);
	r = cmd(&w, 'P', k.code, 0, 0);
	printf("ROW tfp_own_child_kr=%d name=%u\n", r.code, r.u1);
	r = cmd(&w, 'P', w.pid, 0, 0);
	printf("ROW tfp_self_kr=%d\n", r.code);

	/* D257 stale: a's lifetime pipe write end stays open here; a takes 8 port names and exits; b gets a's pid. A fresh task
	 * gives b the same first name a got; the dead task gives b the name after a's last. */
	int lp[2]; if (pipe(lp)) die("pipe");
	client_t a = spawn(500, lp[0]);
	cmd(&a, 'C', 0, 0, 1);
	uint32_t a1 = cmd(&a, 'R', 0, 0, 0).u1, alast = a1;
	for (int i = 0; i < 7; ++i) alast = cmd(&a, 'R', 0, 0, 0).u1;
	quit(&a); usleep(300000);
	printf("ROW stale_entry_after_death=%d\n", ports_of(sock_new(), 500) >= 0);
	client_t b = spawn(500, -1);
	r = cmd(&b, 'C', 0, 0, 0);
	uint32_t b1 = cmd(&b, 'R', 0, 0, 0).u1;
	printf("ROW stale_reuse_checkin=%s names a_first=%u a_last=%u b_first=%u\n", said(r.code), a1, alast, b1);
	printf("ROW stale_inherited=%d\n", r.code == 0 && b1 > alast);

	/* D260 identity by pidfd: x (checked in), an unregistered client, b (checked in on a reused pid) */
	uint32_t v5 = 0, v7 = 0;
	r = cmd(&w, 'I', x.pid, 0, 0); printf("ROW query_live=%s code=%d val5_is_pid=%d val7=%u\n", said(r.code), r.code, r.u1 == (uint32_t)x.pid, r.u2);
	client_t u = spawn(0, -1);
	r = cmd(&w, 'I', u.pid, 0, 0); printf("ROW query_not_checked_in_code=%d\n", r.code);
	r = cmd(&w, 'I', b.pid, 0, 0); printf("ROW query_reused_code=%d val5_is_pid=%d\n", r.code, r.u1 == (uint32_t)b.pid);
	(void)v5; (void)v7;
	close(lp[1]);
	kill(ds, SIGTERM);
	printf("ROW done=1\n");
	return 0;
}
