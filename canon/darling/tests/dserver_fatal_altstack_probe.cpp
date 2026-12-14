// D367 host probe: darlingserver's fatal-signal line is written for a signal taken on a work-queue worker too, and names
// the thread. run_dserver_fatal_altstack_test.sh cuts the tree's real fatal-signal code out of src/darlingserver.cpp (from
// dserver_fatal_backtrace to main) into fatal.inc: the line formatter, dserver_fatal_signal, dserver_install_fatal_signal_log
// and, with D367, dserver_worker_fatal_altstack, which Server::_worker calls before each work item. Built with
// -DOLD_FATAL for a tree without D367, a worker never calls it, as before. Each case runs in a forked child, the
// child's stderr is read back, and the child must end by the signal (the handler re-raises it). SEC-3056: a worker's
// alternate stack has a guard page below it (F4), and SIGTERM, the runner's normal stop, is not taken (F5). The alternate
// stack's size is checked only on arm64 (sigaltstack refuses less than MINSIGSTKSZ 5120 there): the core build runs this.
#include <dirent.h>
#include <errno.h>
#include <execinfo.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>
#include <atomic>
#include <string>
#include <thread>

#include "fatal.inc"

#ifdef OLD_FATAL
static void worker_start(void) {}
#else
static void worker_start(void) { dserver_worker_fatal_altstack(); }
#endif

static int failures;

// exhaust this thread's stack: each frame keeps a page the compiler cannot drop
static volatile int deeper = 1;
static int __attribute__((noinline)) overflow(int depth) {
	volatile char frame[4096];
	frame[0] = (char)depth;
	frame[sizeof frame - 1] = (char)depth;
	return (deeper ? overflow(depth + 1) : 0) + frame[0] + frame[sizeof frame - 1];
}

static std::atomic<long> worker_tid{0};

struct child_result {
	int status;
	std::string err;
	pid_t pid;
};

// run fn in a child with the handler installed; stderr comes back through a pipe
static child_result in_child(void (*fn)(void)) {
	int p[2];
	if (pipe(p) != 0) {
		perror("pipe");
		exit(2);
	}
	fflush(stdout);
	pid_t pid = fork();
	if (pid == 0) {
		close(p[0]);
		dup2(p[1], 2);
		close(p[1]);
		dserver_install_fatal_signal_log();
		fn();
		_exit(0);
	}
	close(p[1]);
	child_result r = { 0, "", pid };
	char buf[512];
	ssize_t n;
	while ((n = read(p[0], buf, sizeof buf)) > 0) {
		r.err.append(buf, (size_t)n);
	}
	close(p[0]);
	waitpid(pid, &r.status, 0);
	return r;
}

// the one fatal line, or "" (and the tid and thread fields it names)
static std::string fatal_line(const std::string& err) {
	size_t at = err.find("darlingserver: d187-fatal-signal ");
	if (at == std::string::npos) {
		return "";
	}
	size_t end = err.find('\n', at);
	return err.substr(at, end == std::string::npos ? std::string::npos : end - at);
}

static long field(const std::string& line, const char* name) {
	std::string key = std::string(" ") + name + "=";
	size_t at = line.find(key);
	return at == std::string::npos ? -1 : strtol(line.c_str() + at + key.size(), NULL, 10);
}

static void check(const char* name, bool ok, const child_result& r, const std::string& line) {
	printf("%s %s: %s; %s\n", ok ? "PASS" : "FAIL", name,
		WIFSIGNALED(r.status) ? (std::string("ended by signal ") + std::to_string(WTERMSIG(r.status))).c_str() : "did not end by a signal",
		line.empty() ? "no d187-fatal-signal line" : line.c_str());
	failures += !ok;
}

// a work-queue worker whose stack runs out (as a deep recursion in a call's processing would)
static void worker_overflow(void) {
	std::thread t([] {
		worker_start();
		overflow(0);
	});
	t.join();
}

// the main thread's stack runs out (it has had its alternate stack since D187)
static void main_overflow(void) { overflow(0); }

// another process sends SIGSEGV to one worker thread (tgkill): the handler runs on that worker
static void worker_wait(void) {
	std::thread t([] {
		worker_start();
		worker_tid = syscall(SYS_gettid);
		for (;;) {
			pause();
		}
	});
	t.join();
}

// workers come and go (a temporary worker ends after 15 s idle): each one's alternate stack goes with it
static int mappings(void) {
	FILE* f = fopen("/proc/self/maps", "r");
	int n = 0, c;
	if (!f) {
		return -1;
	}
	while ((c = fgetc(f)) != EOF) {
		n += c == '\n';
	}
	fclose(f);
	return n;
}

// SEC-3056 F4: the page below a worker's alternate stack is a guard (no access), so a handler that overruns it faults
static bool guard_below_altstack(void) {
	stack_t ss = {};
	if (sigaltstack(NULL, &ss) != 0 || (ss.ss_flags & SS_DISABLE) || !ss.ss_sp) {
		return false;
	}
	FILE* f = fopen("/proc/self/maps", "r");
	if (!f) {
		return false;
	}
	unsigned long lo, hi;
	char perms[8];
	bool guard = false;
	char rest[512];
	while (fscanf(f, "%lx-%lx %7s", &lo, &hi, perms) == 3) {
		guard |= hi == (unsigned long)(uintptr_t)ss.ss_sp && strcmp(perms, "---p") == 0;
		if (!fgets(rest, sizeof rest, f)) {
			break;
		}
	}
	fclose(f);
	return guard;
}

// SEC-3056 F5: a normal stop (the runner's SIGTERM) is not a fatal signal: no line, and the default action as before D187
static void stop_by_sigterm(void) {
	std::thread t([] {
		worker_start();
		kill(getpid(), SIGTERM);
		for (;;) {
			pause();
		}
	});
	t.join();
}

int main(void) {
	// 1. a worker's stack overflow: the line, on the worker, by SIGSEGV
	child_result r = in_child(worker_overflow);
	std::string line = fatal_line(r.err);
	check("worker-stack-overflow", WIFSIGNALED(r.status) && WTERMSIG(r.status) == SIGSEGV && field(line, "sig") == SIGSEGV
		&& field(line, "code") > 0 && field(line, "sender_pid") == 0
		&& line.find(" thread=worker") != std::string::npos && field(line, "tid") > 0 && field(line, "tid") != r.pid, r, line);

	// 2. the main thread's stack overflow: the line, on the main thread (tid = the pid)
	r = in_child(main_overflow);
	line = fatal_line(r.err);
	check("main-stack-overflow", WIFSIGNALED(r.status) && WTERMSIG(r.status) == SIGSEGV
		&& line.find(" thread=main") != std::string::npos && field(line, "tid") == r.pid, r, line);

	// 3. SIGSEGV sent to one worker by another process: that worker's tid, the sender's pid, si_code SI_TKILL
	{
		int p[2];
		if (pipe(p) != 0) {
			return 2;
		}
		fflush(stdout);
		pid_t pid = fork();
		if (pid == 0) {
			close(p[0]);
			dup2(p[1], 2);
			close(p[1]);
			dserver_install_fatal_signal_log();
			worker_wait();
			_exit(0);
		}
		close(p[1]);
		// the worker's tid: the child's one thread that is not the main thread
		long tid = -1;
		for (int i = 0; i < 200 && tid < 0; i++) {
			char path[64];
			snprintf(path, sizeof path, "/proc/%d/task", (int)pid);
			if (DIR* d = opendir(path)) {
				while (struct dirent* e = readdir(d)) {
					long t = strtol(e->d_name, NULL, 10);
					if (t > 0 && t != pid) {
						tid = t;
					}
				}
				closedir(d);
			}
			if (tid < 0) {
				usleep(10000);
			}
		}
		usleep(50000);   // the worker is past worker_start
		syscall(SYS_tgkill, pid, tid, SIGSEGV);
		child_result k = { 0, "", pid };
		char buf[512];
		ssize_t n;
		while ((n = read(p[0], buf, sizeof buf)) > 0) {
			k.err.append(buf, (size_t)n);
		}
		close(p[0]);
		waitpid(pid, &k.status, 0);
		line = fatal_line(k.err);
		check("worker-sent-sigsegv", WIFSIGNALED(k.status) && WTERMSIG(k.status) == SIGSEGV && field(line, "tid") == tid
			&& field(line, "sender_pid") == getpid() && line.find(" code=-6 ") != std::string::npos
			&& line.find(" thread=worker") != std::string::npos, k, line);
	}

	// 4. 200 short-lived workers: no alternate stack is left behind when a worker ends
	{
		dserver_install_fatal_signal_log();
		int before = mappings();
		for (int i = 0; i < 200; i++) {
			std::thread t([] { worker_start(); });
			t.join();
		}
		int after = mappings();
		bool ok = before > 0 && after - before < 8;
		printf("%s workers-release-their-stack: /proc/self/maps %d lines before, %d after 200 workers\n", ok ? "PASS" : "FAIL",
			before, after);
		failures += !ok;
	}

	// 5. a worker's alternate stack has a guard page right below it
	{
		static std::atomic<int> guarded{-1};
		std::thread t([] {
			worker_start();
			guarded = guard_below_altstack();
		});
		t.join();
		printf("%s worker-altstack-has-a-guard-page\n", guarded == 1 ? "PASS" : "FAIL");
		failures += guarded != 1;
	}

	// 6. SIGTERM ends the server by its default action and writes no fatal line
	r = in_child(stop_by_sigterm);
	line = fatal_line(r.err);
	check("sigterm-is-a-stop-not-a-fatal-signal", WIFSIGNALED(r.status) && WTERMSIG(r.status) == SIGTERM && line.empty(), r, line);

	printf("%s: %d failure(s)\n", failures ? "FAIL" : "PASS", failures);
	return failures ? 1 : 0;
}
