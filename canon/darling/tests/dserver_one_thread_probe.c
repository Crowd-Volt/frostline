/* The server's one thread receives the calls and runs them (0BSD). Plain Linux processes ask a darlingserver that runs alone, with the call
 * layouts of the tree's own rpc.h. ROW name PASS|FAIL detail; exit 0 = all PASS.
 *   switches   a call that comes alone lets the server's threads sleep once, not twice: it is not handed from one to another
 *   threads    a thread that is new to the server costs it two reads of /proc, not three and a list of the process's threads
 *   messages   two threads send each other a Mach message in turn, 4,000 times: each arrives once and in its order
 *   timers     a receive with a timeout of 40 ms ends as timed out, not early and not 200 ms late, while six processes ask without a pause
 *   parked     a receive without a timeout keeps waiting while its thread's process asks other things, and ends when a message comes
 *   deaths     forty processes are killed in the middle of their calls: a seventh thread's calls are answered within a second all the time
 * Usage: dserver_one_thread_probe PREFIX SERVER_PID */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <darlingserver/rpc.h>
#include <darlingserver/rpc-supplement.h>

enum { SEND = 1, RCV = 2, RCV_TIMEOUT = 0x100, RIGHT_RECEIVE = 1, TIMED_OUT = 0x10004003 };
struct message { uint32_t bits, size, remote, local, voucher; int32_t id; uint32_t count; char rest[256]; };

static struct sockaddr_un server;
static int server_pid, failed;
static __thread int sock = -1;
static uint32_t task;

static void row(const char* name, bool ok, const char* format, ...)
{
	char detail[256];
	va_list a;
	va_start(a, format);
	vsnprintf(detail, sizeof detail, format, a);
	va_end(a);
	printf("ROW %s %s %s\n", name, ok ? "PASS" : "FAIL", detail);
	fflush(stdout);
	failed |= !ok;
}

static double ms(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

static void head(dserver_rpc_callhdr_t* h, dserver_callnum_t n)
{
	h->number = n;
	h->pid = getpid();
	h->tid = (pid_t) syscall(SYS_gettid);
#if defined(__aarch64__)
	h->architecture = dserver_rpc_architecture_arm64;
#else
	h->architecture = dserver_rpc_architecture_x86_64;
#endif
}

/* the answer's code; a missing answer ends the probe */
static int ask(void* call, size_t size, void* answer, size_t room)
{
	if (send(sock, call, size, 0) != (ssize_t) size || recv(sock, answer, room, 0) < (ssize_t) sizeof(dserver_rpc_replyhdr_t))
	{
		printf("ROW answer FAIL no answer to call %d: %s\n", ((dserver_rpc_callhdr_t*) call)->number, strerror(errno));
		exit(1);
	}
	return ((dserver_rpc_replyhdr_t*) answer)->code;
}

#define CALL(type, ...) ({ dserver_rpc_call_##type##_t c_ = { __VA_ARGS__ }; head(&c_.header, dserver_callnum_##type); ask(&c_, sizeof c_, answer, sizeof answer); })

static void enter(void)
{
	char answer[512];
	sa_family_t family = AF_UNIX;
	struct timeval limit = { 20, 0 };
	sock = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (connect(sock, (struct sockaddr*) &server, sizeof server) || bind(sock, (struct sockaddr*) &family, sizeof family))
	{
		perror("socket");
		exit(2);
	}
	setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
	prctl(PR_SET_PTRACER, PR_SET_PTRACER_ANY, 0, 0, 0); /* the server writes a port's name and a message into this process */
	if (CALL(checkin, .body = { .stack_hint = (uint64_t) &limit, .lifetime_listener_pipe = -1 }))
	{
		printf("ROW checkin FAIL\n");
		exit(1);
	}
	CALL(task_self_trap);
	task = ((dserver_rpc_reply_task_self_trap_t*) answer)->body.port_name;
}

static uint32_t port(void)
{
	char answer[512];
	uint32_t name = 0;
	int code = CALL(mach_port_allocate, .body = { .target = task, .right = RIGHT_RECEIVE, .name = (uint64_t) &name });
	if (code || !name)
	{
		printf("ROW port FAIL code %d name %u\n", code, name);
		exit(1);
	}
	return name;
}

static int message(struct message* m, int option, uint32_t from, uint32_t timeout)
{
	char answer[512];
	return CALL(mach_msg_overwrite, .body = { .msg = (uint64_t) m, .option = option, .send_size = option & SEND ? 28 : 0,
	    .rcv_size = option & RCV ? sizeof *m : 0, .rcv_name = from, .timeout = timeout });
}

static long sleeps(void) /* of all threads of the server, of their own will */
{
	char path[600], line[128];
	long all = 0, n;
	snprintf(path, sizeof path, "/proc/%d/task", server_pid);
	DIR* d = opendir(path);
	for (struct dirent* e; d && (e = readdir(d));)
	{
		snprintf(path, sizeof path, "/proc/%d/task/%s/status", server_pid, e->d_name);
		FILE* f = e->d_name[0] == '.' ? NULL : fopen(path, "r");
		while (f && fgets(line, sizeof line, f))
			if (sscanf(line, "voluntary_ctxt_switches: %ld", &n) == 1)
				all += n;
		if (f)
			fclose(f);
	}
	if (d)
		closedir(d);
	return all;
}

static long reads(void) /* of the server: files, not sockets */
{
	char path[64], line[128];
	long n = -1;
	snprintf(path, sizeof path, "/proc/%d/io", server_pid);
	FILE* f = fopen(path, "r");
	while (f && fgets(line, sizeof line, f) && sscanf(line, "syscr: %ld", &n) != 1) {}
	if (f)
		fclose(f);
	return n;
}

static void* comes_and_goes(void* x) { enter(); close(sock); return x; }

static uint32_t there, here;
static void* turns(void* x)
{
	long wrong = 0;
	enter();
	for (uint32_t i = 0; i < 4000; i++)
	{
		struct message m = { 0 };
		if (message(&m, RCV, there, 0) || m.count != i)
			wrong++;
		m = (struct message) { .bits = 20 /* MAKE_SEND */, .size = 28, .remote = here, .count = i * 3 };
		if (message(&m, SEND, 0, 0))
			wrong++;
	}
	return (void*) wrong;
}

static void hammer(void)
{
	char answer[512];
	enter();
	for (;;)
	{
		CALL(thread_self_trap);
		uint32_t name = ((dserver_rpc_reply_thread_self_trap_t*) answer)->body.port_name;
		if (CALL(mach_port_deallocate, .body = { .target = task, .name = name }))
			exit(1);
		struct message m = { 0 };
		if (message(&m, RCV | RCV_TIMEOUT, port(), 1) != TIMED_OUT)
			exit(1);
	}
}

static pid_t hammers(void)
{
	pid_t p = fork();
	if (p == 0)
	{
		prctl(PR_SET_PDEATHSIG, SIGKILL);
		hammer();
	}
	return p;
}

static uint32_t parked_at;
static int parked_code = -1;
static void* parked(void* x)
{
	struct message m = { 0 };
	enter();
	parked_code = message(&m, RCV, parked_at, 0);
	return (void*) (uintptr_t) m.count;
}

int main(int argc, char** argv)
{
	char answer[512];
	pthread_t t;
	void* back;
	server.sun_family = AF_UNIX;
	snprintf(server.sun_path, sizeof server.sun_path, "%s/.darlingserver.sock", argv[1]);
	server_pid = atoi(argv[2]);
	enter();

	const int calls = 3000;
	long before = sleeps();
	for (int i = 0; i < calls; i++)
	{
		CALL(uidgid, .body = { .new_uid = -1, .new_gid = -1 });
		usleep(50); /* alone: the server sleeps before the next one comes */
	}
	double each = (double) (sleeps() - before) / calls;
	row("switches", each < 1.5, "%.2f sleeps of the server a call", each);

	const int threads = 300;
	double begin = ms();
	before = reads();
	for (int i = 0; i < threads; i++)
	{
		pthread_create(&t, NULL, comes_and_goes, NULL);
		pthread_join(t, NULL);
	}
	each = (double) (reads() - before) / threads;
	row("threads", before > 0 && each < 1.5, "%.2f reads of files a thread, %.0f us until it is there", each, (ms() - begin) * 1000 / threads);

	there = port();
	here = port();
	pthread_create(&t, NULL, turns, NULL);
	long wrong = 0;
	begin = ms();
	for (uint32_t i = 0; i < 4000; i++)
	{
		struct message m = { .bits = 20, .size = 28, .remote = there, .count = i };
		if (message(&m, SEND, 0, 0))
			wrong++;
		m = (struct message) { 0 };
		if (message(&m, RCV, here, 0) || m.count != i * 3)
			wrong++;
	}
	pthread_join(t, &back);
	row("messages", wrong == 0 && back == NULL, "%ld and %ld wrong, %.1f us for one there and back", wrong, (long) back, (ms() - begin) / 4);

	parked_at = port();
	pthread_create(&t, NULL, parked, NULL);
	pid_t asking[6];
	for (int i = 0; i < 6; i++)
		asking[i] = hammers();
	double shortest = 1e9, longest = 0;
	int codes = 0;
	for (int i = 0; i < 40; i++)
	{
		struct message m = { 0 };
		begin = ms();
		codes += message(&m, RCV | RCV_TIMEOUT, here, 40) != TIMED_OUT;
		double took = ms() - begin;
		shortest = took < shortest ? took : shortest;
		longest = took > longest ? took : longest;
	}
	row("timers", codes == 0 && shortest >= 39.5 && longest < 240, "40 ms took %.1f to %.1f, %d not timed out", shortest, longest, codes);

	bool waited = parked_code == -1;
	struct message m = { .bits = 20, .size = 28, .remote = parked_at, .count = 4711 };
	int sent = message(&m, SEND, 0, 0);
	pthread_join(t, &back);
	row("parked", waited && sent == 0 && parked_code == 0 && (uintptr_t) back == 4711, "waited %d, sent %d, received %d with %ld", waited, sent, parked_code, (long) back);

	longest = 0;
	int ended = 0;
	for (int round = 0; round < 40; round++)
	{
		int i = round % 6, status;
		kill(asking[i], SIGKILL);
		waitpid(asking[i], &status, 0);
		ended += WIFEXITED(status);
		asking[i] = hammers();
		for (int k = 0; k < 200; k++)
		{
			begin = ms();
			CALL(uidgid, .body = { .new_uid = -1, .new_gid = -1 });
			longest = ms() - begin > longest ? ms() - begin : longest;
		}
	}
	for (int i = 0; i < 6; i++)
	{
		int status;
		ended += waitpid(asking[i], &status, WNOHANG) > 0;
		kill(asking[i], SIGKILL);
		waitpid(asking[i], &status, 0);
	}
	row("deaths", longest < 1000 && ended == 0, "slowest answer %.1f ms, %d processes had ended by themselves", longest, ended);
	return failed;
}
