/* Darling D256-D263, D303 host harness (0BSD; lane darling-identity). Runs darlingserver's own code against real Linux
 * processes: Call::callFromMessage's process and thread lookup (admission-block.inc), Process::Process
 * (process-ctor.inc), the tid lookup of Thread::Thread (thread-tid.inc), the task release of Process::notifyDead
 * (death-release.inc) and the call handlers the series changes (call-*.inc). test_darling_identity.py extracts them
 * from the unmodified Darling source (fixtures/) with or without the series' hunks. Run as pid 1 of a new pid namespace
 * (`unshare -Urpf --mount-proc`), so it can pick the next pid (ns_last_pid), reuse a reaped one at will, and make the
 * nested pid namespaces any guest can make.
 *
 * Stand-ins: fakes/darlingserver/{message,process,thread,dtape}.hpp (no ports or replies; a counted task); the real
 * registry.hpp. The server's pidfd death monitor never runs here: that is the window the server loop leaves between a
 * death and the next message it reads, the window D257 is about.
 *
 * Cost is measured, not assumed: every fopen, opendir and poll the code under test makes (identity.hpp's /proc reads and
 * pidfd polls) and every ptrace call is counted at the libc boundary (kernelReads, ptraceCalls).
 *
 *   admission_harness SCENARIO     prints `ROW key=value` and `EVENT name` lines; exit 0 unless the harness itself failed
 */
#include <sys/types.h>
#include <sys/prctl.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/un.h>
#include <sys/user.h>
#include <sys/vfs.h>
#include <sys/wait.h>
#include <elf.h>
#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <unistd.h>
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <shared_mutex>
#include <string>
#include <system_error>
#include <thread>
#include <unordered_map>
#include <vector>

/* ---- the kernel cost of the code under test ---- */
static std::atomic<unsigned long> kernelReads{0};
static std::atomic<unsigned long> ptraceCalls{0};
static FILE* countedFopen(const char* path, const char* mode) { ++kernelReads; return fopen(path, mode); }
static DIR* countedOpendir(const char* path) { ++kernelReads; return opendir(path); }
static int countedPoll(struct pollfd* fds, nfds_t n, int timeout) { ++kernelReads; return poll(fds, n, timeout); }
static long countedPtrace(int request, pid_t pid, void* addr, void* data) {
	++ptraceCalls;
	return ptrace((enum __ptrace_request)request, pid, addr, data);
}
#define fopen(...) countedFopen(__VA_ARGS__)
#define opendir(...) countedOpendir(__VA_ARGS__)
#define poll(...) countedPoll(__VA_ARGS__)

#include <darlingserver/registry.hpp>

#undef fopen
#undef opendir
#undef poll

using namespace DarlingServer;

/* ---- the wire types and server pieces the code names ---- */
#define DSERVER_CALL_UNMANAGED_FLAG 0x80000000U
#define DSERVER_EXTENDED_DEBUG 0
enum : uint32_t { dserver_callnum_checkin = 1U, dserver_callnum_task_self_trap = 33U };
typedef struct dserver_rpc_callhdr { uint32_t number; pid_t pid; pid_t tid; uint32_t architecture; } dserver_rpc_callhdr_t;
typedef struct { bool is_fork; uint64_t stack_hint __attribute__((aligned(8))); int32_t lifetime_listener_pipe; } dserver_call_checkin_t;
typedef struct { dserver_rpc_callhdr_t header; dserver_call_checkin_t body; } dserver_rpc_call_checkin_t;
#ifndef PIDFD_THREAD
#define PIDFD_THREAD O_EXCL
#endif

namespace DarlingServer {
	struct FakeLog {
		struct Line {
			template<class T> Line& operator<<(const T&) { return *this; }
		};
		int endLog = 0;
		Line error() { return Line(); }
		Line debug() { return Line(); }
		Line info() { return Line(); }
		Line warning() { return Line(); }
	};
	struct Server {
		std::vector<std::weak_ptr<Process>> monitored;
		static Server& sharedInstance() { static Server s; return s; }
		void monitorProcess(std::shared_ptr<Process> p) { monitored.push_back(p); }   // never fires: see the header
	};
	Registry<Process>& processRegistry() { static Registry<Process> r; return r; }
	Registry<Thread>& threadRegistry() { static Registry<Thread> r; return r; }
};
static FakeLog callLog, processLog;

/* the series' log helper (call.cpp identityEvent): here every event is printed */
static void identityEvent(const char* what, unsigned& count, int, int, int, int) {
	++count;
	printf("EVENT %s\n", what);
}

/* ---- the fakes' bodies that need the registries ---- */
void Process::notifyDead() {
	decltype(_threads) threads;
	{
		std::unique_lock lock(_rwlock);
		if (_dead) {
			return;
		}
		_dead = true;
		threads = _threads;
	}
	for (auto& [nstid, weak]: threads) {
		if (auto t = weak.lock()) {
			t->notifyDead();
		}
	}
	processRegistry().unregisterEntry(shared_from_this());
}

void Thread::registerWithProcess() {
	_process->_threads[_nstid] = shared_from_this();
}

void Thread::notifyDead() {
	if (_dead) {
		return;
	}
	_dead = true;
	threadRegistry().unregisterEntry(shared_from_this());
}

/* ---- darlingserver's own code ---- */
#define fopen(...) countedFopen(__VA_ARGS__)
#define opendir(...) countedOpendir(__VA_ARGS__)
#define poll(...) countedPoll(__VA_ARGS__)

Process::Process(ID id, NSID nsid, Architecture architecture, int pipe): _pid(id), _nspid(nsid), _architecture(architecture) {
#include "process-ctor.inc"
}

Thread::Thread(std::shared_ptr<Process> process, NSID nsid, void* stackHint): _nstid(nsid), _process(process) {
#define ptrace(...) countedPtrace(__VA_ARGS__)
#include "thread-tid.inc"
#undef ptrace
}

static std::shared_ptr<int> admitBlock(Message& requestMessage, dserver_rpc_callhdr_t* header, std::shared_ptr<Process>& process, std::shared_ptr<Thread>& thread) {
#include "admission-block.inc"
	return std::make_shared<int>(1);
}

/* Process::notifyDead's task release (it runs in a kernel microthread there) */
static void releaseAtDeath(std::shared_ptr<Process> self) {
#include "death-release.inc"
}

struct FakeCall {
	std::weak_ptr<Thread> _thread;
	std::vector<long long> reply;
	template<class... A> void _sendReply(A... values) { reply = { (long long)values... }; }
};
struct SetTracerCall: FakeCall { struct { int32_t target; int32_t tracer; } _body; void processCall(); };
struct PtraceSigexcCall: FakeCall { struct { int32_t target; bool enabled; } _body; void processCall(); };
struct PtraceThupdateCall: FakeCall { struct { int32_t target; int32_t signum; } _body; void processCall(); };
struct DebugListPortsCall: FakeCall { struct { uint32_t process; } _body; void processCall(); };
struct TaskIdentityCall: FakeCall { struct { int pidfd; } _body; void processCall(); };

#ifdef HAVE_D262_HELPERS
#include "d262-helpers.inc"
#endif
void SetTracerCall::processCall() {
#include "call-SetTracer.inc"
}
void PtraceSigexcCall::processCall() {
#include "call-PtraceSigexc.inc"
}
void PtraceThupdateCall::processCall() {
#include "call-PtraceThupdate.inc"
}
void DebugListPortsCall::processCall() {
#include "call-DebugListPorts.inc"
}
#ifdef HAVE_TASK_IDENTITY
void TaskIdentityCall::processCall() {
#include "call-TaskIdentityForPidfd.inc"
}
#endif

#undef fopen
#undef opendir
#undef poll

/* ---- driving it ---- */
struct Admitted {
	std::string outcome;   // ok | dropped | threw
	std::shared_ptr<Process> process;
	std::shared_ptr<Thread> thread;
};

static Message message(pid_t credentialsPid, uint32_t number, pid_t headerPid, pid_t headerTid, int socket, int lifetimePipe = -1, uint64_t stackHint = 0) {
	Message m;
	m._pid = credentialsPid;
	m._address = Address(socket);
	if (number == dserver_callnum_checkin) {
		dserver_rpc_call_checkin_t c = {};
		c.header = { number, headerPid, headerTid, 4 };
		c.body.lifetime_listener_pipe = -1;
		c.body.stack_hint = stackHint;
		if (lifetimePipe >= 0) {
			c.body.lifetime_listener_pipe = 0;
			m._fds.push_back(lifetimePipe);
		}
		m._data.assign((uint8_t*)&c, (uint8_t*)&c + sizeof(c));
	} else {
		dserver_rpc_callhdr_t h = { number, headerPid, headerTid, 4 };
		m._data.assign((uint8_t*)&h, (uint8_t*)&h + sizeof(h));
	}
	return m;
}

static Admitted admit(Message m) {
	Admitted a;
	auto* header = reinterpret_cast<dserver_rpc_callhdr_t*>(m.data().data());
	try {
		a.outcome = admitBlock(m, header, a.process, a.thread) ? "ok" : "dropped";
	} catch (const std::exception& e) {
		a.outcome = "threw";
	}
	if (a.outcome != "ok") {
		a.process = nullptr;
		a.thread = nullptr;
	}
	return a;
}

/* every registered entry, as text: a refused call must leave it as it was */
static std::string registryState() {
	std::vector<std::string> lines;
	for (auto& p: processRegistry().copyEntries()) {
		lines.push_back("P " + std::to_string(p->id()) + " " + std::to_string(p->nsid()) + " " + std::to_string(p->eternalID()) + " " + std::to_string(p->isDead()) + " " + std::to_string(p->_threads.size()));
	}
	for (auto& t: threadRegistry().copyEntries()) {
		lines.push_back("T " + std::to_string(t->id()) + " " + std::to_string(t->nsid()) + " " + std::to_string(t->address().socket) + " " + std::to_string(t->isDead()) + " " + std::to_string(t->_pendingSignal));
	}
	std::sort(lines.begin(), lines.end());
	std::string out;
	for (auto& l: lines) {
		out += l + "\n";
	}
	return out;
}

/* ---- real processes ---- */
static void die(const char* what) {
	printf("ROW harness_error=%s errno=%d\n", what, errno);
	fflush(stdout);
	exit(3);
}

static void setNextPid(pid_t want) {
	int fd = open("/proc/sys/kernel/ns_last_pid", O_WRONLY | O_CLOEXEC);
	if (fd < 0) {
		die("ns_last_pid");
	}
	char buf[32];
	int n = snprintf(buf, sizeof(buf), "%d", (int)want - 1);
	if (write(fd, buf, n) != n) {
		die("ns_last_pid-write");
	}
	close(fd);
}

static int threadControl[2] = {-1, -1};

static void* extraThread(void* arg) {
	int out = (int)(intptr_t)arg;
	pid_t tid = (pid_t)syscall(SYS_gettid);
	if (write(out, &tid, sizeof(tid)) != sizeof(tid)) {
		_exit(9);
	}
	char c;
	while (read(threadControl[0], &c, 1) < 0 && errno == EINTR) {}
	return nullptr;   // the thread ends; its process stays
}

/* a client process that only waits; at `want` when want > 0; with `threads` extra threads whose tids land in tids */
static pid_t spawnThreads(pid_t want, int threads, std::vector<pid_t>* tids) {
	int report[2];
	if (threads > 0 && (pipe(report) != 0 || pipe(threadControl) != 0)) {
		die("pipe");
	}
	if (want > 0) {
		setNextPid(want);
	}
	pid_t p = fork();
	if (p < 0) {
		die("fork");
	}
	if (p == 0) {
		prctl(PR_SET_PDEATHSIG, SIGKILL);
		for (int i = 0; i < threads; ++i) {
			pthread_t t;
			pthread_create(&t, nullptr, extraThread, (void*)(intptr_t)report[1]);
			pthread_detach(t);
		}
		for (;;) {
			pause();
		}
	}
	if (want > 0 && p != want) {
		die("pid-control");
	}
	for (int i = 0; i < threads; ++i) {
		pid_t tid;
		if (read(report[0], &tid, sizeof(tid)) != sizeof(tid)) {
			die("thread-report");
		}
		if (tids) {
			tids->push_back(tid);
		}
	}
	if (threads > 0) {
		close(report[0]);
		close(report[1]);
	}
	return p;
}

static pid_t spawn(pid_t want = 0, pid_t* extraTid = nullptr) {
	std::vector<pid_t> tids;
	pid_t p = spawnThreads(want, extraTid ? 1 : 0, &tids);
	if (extraTid) {
		*extraTid = tids[0];
	}
	return p;
}

/* a process that execs /bin/cat with `env` as its whole environment (so /proc/<pid>/environ holds it). It is returned
 * only once the new program has echoed a byte: the kernel switches /proc/<pid>/exe (and closes CLOEXEC fds) before it has
 * set up the new environment, so neither says that environ can be read. The write end of its stdin stays open: cat then
 * waits for more until it is killed. */
static pid_t spawnExec(const std::vector<std::string>& env) {
	int in[2], out[2];
	if (pipe2(in, O_CLOEXEC) != 0 || pipe2(out, O_CLOEXEC) != 0) {
		die("pipe");
	}
	pid_t p = fork();
	if (p < 0) {
		die("fork");
	}
	if (p == 0) {
		prctl(PR_SET_PDEATHSIG, SIGKILL);
		if (dup2(in[0], 0) != 0 || dup2(out[1], 1) != 1) {
			_exit(126);
		}
		std::vector<char*> envp;
		for (auto& e: env) {
			envp.push_back(const_cast<char*>(e.c_str()));
		}
		envp.push_back(nullptr);
		char* argv[] = { const_cast<char*>("cat"), nullptr };
		execve("/bin/cat", argv, envp.data());
		_exit(127);
	}
	close(in[0]);
	close(out[1]);
	char byte = 'x';
	if (write(in[1], &byte, 1) != 1 || read(out[0], &byte, 1) != 1) {
		die("exec");
	}
	close(out[0]);
	return p;
}

/* a chain of n processes, each the child of the one before, the first the harness's child (at `want` if > 0); the first
 * is a child subreaper when asked. No PDEATHSIG: a middle one is killed on purpose and its child must outlive it. */
static std::vector<pid_t> spawnChain(int n, bool firstIsSubreaper = false, pid_t want = 0) {
	int report[2];
	if (pipe(report) != 0) {
		die("pipe");
	}
	if (want > 0) {
		setNextPid(want);
	}
	pid_t first = fork();
	if (first < 0) {
		die("fork");
	}
	if (first == 0) {
		if (firstIsSubreaper) {
			prctl(PR_SET_CHILD_SUBREAPER, 1);
		}
		int index = 0;
		while (index + 1 < n) {
			pid_t c = fork();
			if (c < 0) {
				_exit(8);
			}
			if (c > 0) {
				break;
			}
			++index;
		}
		int rec[2] = { index, (int)getpid() };
		if (write(report[1], rec, sizeof(rec)) != sizeof(rec)) {
			_exit(9);
		}
		for (;;) {
			pause();
		}
	}
	std::vector<pid_t> pids(n, 0);
	for (int i = 0; i < n; ++i) {
		int rec[2];
		if (read(report[0], rec, sizeof(rec)) != sizeof(rec) || rec[0] < 0 || rec[0] >= n) {
			die("chain-report");
		}
		pids[rec[0]] = rec[1];
	}
	close(report[0]);
	close(report[1]);
	return pids;
}

static int nestedThreadReport[2] = {-1, -1};

static void* nestedThread(void*) {
	pid_t tid = (pid_t)syscall(SYS_gettid);
	if (write(nestedThreadReport[1], &tid, sizeof(tid)) != sizeof(tid)) {
		_exit(9);
	}
	for (;;) {
		pause();
	}
	return nullptr;
}

static pid_t statusNSpid(const char* path, int* depth, pid_t* first) {
	FILE* f = ::fopen(path, "re");
	*depth = 0;
	if (!f) {
		return -1;
	}
	char line[512];
	pid_t last = -1;
	while (fgets(line, sizeof(line), f)) {
		if (strncmp(line, "NSpid:", 6) == 0) {
			char* save = nullptr;
			for (char* t = strtok_r(line + 6, " \t\n", &save); t; t = strtok_r(nullptr, " \t\n", &save)) {
				if (*depth == 0 && first) {
					*first = atoi(t);
				}
				last = atoi(t);
				++*depth;
			}
			break;
		}
	}
	fclose(f);
	return last;
}

/* a guest process in a pid namespace of its own making (unshare(CLONE_NEWUSER | CLONE_NEWPID): no privilege needed),
 * where its own pid is `innermost` and, with innerTid > 0, a second thread's own tid is innerTid. Returns its pid in the
 * harness's namespace (what SO_PASSCRED would report); *serverTid = that thread's tid there. */
static pid_t spawnNested(pid_t innermost, pid_t innerTid, pid_t* serverTid) {
	int ready[2];
	if (pipe(ready) != 0 || pipe(nestedThreadReport) != 0) {
		die("pipe");
	}
	pid_t h = fork();
	if (h < 0) {
		die("fork");
	}
	if (h == 0) {
		prctl(PR_SET_PDEATHSIG, SIGKILL);
		if (unshare(CLONE_NEWUSER | CLONE_NEWPID) != 0) {
			_exit(20);
		}
		pid_t i = fork();   // pid 1 of the new namespace, every capability in the new user namespace
		if (i != 0) {
			for (;;) {
				pause();
			}
		}
		auto nextPid = [](pid_t want) {
			int fd = open("/proc/sys/kernel/ns_last_pid", O_WRONLY | O_CLOEXEC);
			char b[32];
			int n = snprintf(b, sizeof(b), "%d", (int)want - 1);
			bool ok = fd >= 0 && write(fd, b, n) == n;
			if (fd >= 0) {
				close(fd);
			}
			return ok;
		};
		if (!nextPid(innermost)) {
			_exit(22);
		}
		pid_t t = fork();
		if (t != 0) {
			for (;;) {
				pause();
			}
		}
		if (getpid() != innermost) {
			_exit(24);
		}
		if (innerTid > 0) {
			if (!nextPid(innerTid)) {
				_exit(25);
			}
			pthread_t th;
			pthread_create(&th, nullptr, nestedThread, nullptr);
			pid_t got = 0;
			if (read(nestedThreadReport[0], &got, sizeof(got)) != sizeof(got) || got != innerTid) {
				_exit(26);
			}
		}
		char c = 1;
		if (write(ready[1], &c, 1) != 1) {
			_exit(27);
		}
		for (;;) {
			pause();
		}
	}
	char c;
	if (read(ready[0], &c, 1) != 1) {
		die("nested-ready");
	}
	close(ready[0]);
	close(ready[1]);
	pid_t found = -1;
	if (DIR* d = ::opendir("/proc")) {
		while (struct dirent* e = readdir(d)) {
			if (e->d_name[0] < '0' || e->d_name[0] > '9') {
				continue;
			}
			char path[96];
			snprintf(path, sizeof(path), "/proc/%s/status", e->d_name);
			int depth = 0;
			pid_t first = -1;
			if (statusNSpid(path, &depth, &first) == innermost && depth == 2) {
				found = first;
			}
		}
		closedir(d);
	}
	if (found <= 0) {
		die("nested-find");
	}
	if (serverTid) {
		*serverTid = -1;
		char dir[64];
		snprintf(dir, sizeof(dir), "/proc/%d/task", (int)found);
		if (DIR* d = ::opendir(dir)) {
			while (struct dirent* e = readdir(d)) {
				if (e->d_name[0] < '0' || e->d_name[0] > '9') {
					continue;
				}
				char path[128];
				snprintf(path, sizeof(path), "%s/%s/status", dir, e->d_name);
				int depth = 0;
				if (statusNSpid(path, &depth, nullptr) == innerTid && depth == 2) {
					*serverTid = atoi(e->d_name);
				}
			}
			closedir(d);
		}
	}
	return found;
}

static void killReap(pid_t p) {
	kill(p, SIGKILL);
	int st;
	waitpid(p, &st, 0);
}

static void killNoReap(pid_t p) {
	kill(p, SIGKILL);
	siginfo_t si;
	waitid(P_PID, p, &si, WEXITED | WNOWAIT);   // exited, still a zombie: the pid stays taken
}

static pid_t ppidOf(pid_t p) {
	char path[64];
	snprintf(path, sizeof(path), "/proc/%d/status", (int)p);
	FILE* f = ::fopen(path, "re");
	if (!f) {
		return -1;
	}
	char line[256];
	pid_t r = -1;
	while (fgets(line, sizeof(line), f)) {
		if (strncmp(line, "PPid:", 5) == 0) {
			r = atoi(line + 5);
			break;
		}
	}
	fclose(f);
	return r;
}

/* kill p (a middle process of a chain) and wait until its child c has been given to a reaper */
static void killMiddle(pid_t p, pid_t c) {
	kill(p, SIGKILL);
	for (int i = 0; i < 2000 && ppidOf(c) == p; ++i) {
		usleep(1000);
	}
	if (ppidOf(c) == p) {
		die("reparent");
	}
}

static bool exists(const char* fmt, int a, int b = 0) {
	char path[96];
	snprintf(path, sizeof(path), fmt, a, b);
	return access(path, F_OK) == 0;
}

static const char* lifetimeKind(int fd) {
	struct statfs s;
	if (fd < 0 || fstatfs(fd, &s) != 0) {
		return "none";
	}
	if ((long)s.f_type == 0x50494446) {
		return "pidfd";
	}
	if ((long)s.f_type == 0x50495045) {
		return "pipe";
	}
	char path[64], target[128] = {0};
	snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
	if (readlink(path, target, sizeof(target) - 1) > 0 && strncmp(target, "pipe:", 5) == 0) {
		return "pipe";
	}
	return "pidfd";   // anon-inode pidfd (kernels before pidfs)
}

static bool readyNow(int fd) {
	struct pollfd p = { fd, POLLIN, 0 };
	return ::poll(&p, 1, 0) > 0;
}

static int openFds() {
	int n = 0;
	if (DIR* d = ::opendir("/proc/self/fd")) {
		while (struct dirent* e = readdir(d)) {
			n += e->d_name[0] != '.';
		}
		closedir(d);
	}
	return n - 1;   // the directory's own descriptor
}

static int pidfdOf(pid_t p, unsigned flags = 0) {
	return (int)syscall(SYS_pidfd_open, p, flags);
}

static std::shared_ptr<Process> entryOf(pid_t pid) {
	auto e = processRegistry().lookupEntryByID(pid);
	return e ? *e : nullptr;
}

#define ROW(fmt, ...) printf("ROW " fmt "\n", __VA_ARGS__)

/* ---- scenarios ---- */
static void ghost() {
	// D256: a call naming a pid nobody uses yet
	pid_t q = spawn();
	pid_t x = 300;
	if (exists("/proc/%d", x)) {
		die("ghost-pid-in-use");
	}
	auto g = admit(message(q, dserver_callnum_checkin, x, q, 20));
	ROW("ghost_outcome=%s", g.outcome.c_str());
	ROW("ghost_registered=%d", g.process && g.process->nsid() == x && g.process->id() == q);
	pid_t v = spawn(x);
	auto r = admit(message(v, dserver_callnum_checkin, v, v, 10));
	ROW("ghost_victim_checkin=%s", r.outcome.c_str());
	ROW("ghost_victim_entry_own=%d", r.process && r.process->id() == v && r.process->nsid() == v);
	// the ghost's creator keeps acting as the pid it named (its calls run in a task whose audit token says val[5] = x)
	auto use = admit(message(q, dserver_callnum_task_self_trap, x, q, 20));
	ROW("ghost_usable_by_creator=%d", use.outcome == "ok" && use.process && use.process->nsid() == x);
	// a live, registered pid named by another process: refused before and after (the credentials check)
	pid_t w = spawn();
	auto rw = admit(message(w, dserver_callnum_checkin, w, w, 30));
	auto h = admit(message(q, dserver_callnum_task_self_trap, w, q, 20));
	ROW("ghost_live_pid_named=%s", rw.outcome == "ok" ? h.outcome.c_str() : "setup-failed");
}

static void nestedNamespace() {
	// review F1: a guest in a pid namespace of its own making picks the pid and tids it sees for itself
	pid_t nt = -1;
	pid_t n = spawnNested(300, 0, nullptr);
	ROW("nested_server_pid_differs=%d", n != 300);
	auto inner = admit(message(n, dserver_callnum_checkin, 300, 300, 50));   // the pid it chose for itself
	ROW("nested_claim_own_ns_pid=%s", inner.outcome.c_str());
	ROW("nested_registered_as_300=%d", (bool)processRegistry().lookupEntryByNSID(300));
	auto outer = admit(message(n, dserver_callnum_checkin, n, n, 50));       // its pid in the server's namespace
	ROW("nested_claim_server_pid=%s", outer.outcome.c_str());
	pid_t real = spawn(300);
	auto r = admit(message(real, dserver_callnum_checkin, real, real, 51));
	ROW("nested_real_300_checkin=%s", r.outcome.c_str());
	ROW("nested_real_300_entry_own=%d", r.process && r.process->id() == real);
	// a live victim's thread: the attacker's own namespace gives one of its threads the victim's tid
	pid_t vt = 0;
	pid_t v = spawn(0, &vt);
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 60));
	auto rvt = admit(message(v, dserver_callnum_task_self_trap, v, vt, 61));
	if (rv.outcome != "ok" || rvt.outcome != "ok") {
		die("nested-victim");
	}
	pid_t a = spawnNested(350, vt, &nt);
	auto ac = admit(message(a, dserver_callnum_checkin, 350, 350, 70));
	std::string before = registryState();
	auto hit = admit(message(a, dserver_callnum_task_self_trap, 350, vt, 70));
	ROW("nested_attacker_checkin=%s", ac.outcome.c_str());
	ROW("nested_victim_thread_call=%s", hit.outcome.c_str());
	ROW("nested_victim_thread_alive=%d", !rvt.thread->isDead());
	ROW("nested_victim_thread_registered=%d", (bool)threadRegistry().lookupEntryByNSID(vt) && *threadRegistry().lookupEntryByNSID(vt) == rvt.thread);
	ROW("nested_victim_task_alive=%d", !rv.process->isDead());
	ROW("nested_victim_socket_kept=%d", rvt.thread->address().socket == 61);
	ROW("nested_call_changed_nothing=%d", ac.outcome != "ok" && before == registryState());
#ifdef WITH_IDENTITY
	std::shared_ptr<Process> e;
	int code = Identity::lookupByPidfd(processRegistry(), pidfdOf(n), e);
	ROW("nested_query=%s", code == -EPERM ? "EPERM" : code == 0 ? "0" : code == -EAGAIN ? "EAGAIN" : "other");
#endif
}

static void foreignPidAndTid() {
	// review F2: a call naming a live process's pid (and tid) is refused before anything about a thread changes
	pid_t vt = 0;
	pid_t v = spawn(0, &vt);
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 100));
	pid_t q = spawn();
	auto rq = admit(message(q, dserver_callnum_checkin, q, q, 200));
	if (rv.outcome != "ok" || rq.outcome != "ok") {
		die("f2-checkins");
	}
	std::string s0 = registryState();
	auto a = admit(message(q, dserver_callnum_task_self_trap, v, v, 200));
	ROW("f2_named_thread_outcome=%s", a.outcome.c_str());
	ROW("f2_victim_reply_socket_kept=%d", rv.thread->address().socket == 100);
	ROW("f2_named_thread_changed_nothing=%d", s0 == registryState());
	std::string s1 = registryState();
	auto b = admit(message(q, dserver_callnum_task_self_trap, v, vt, 200));   // the victim's thread nobody registered yet
	ROW("f2_unregistered_thread_outcome=%s", b.outcome.c_str());
	ROW("f2_rogue_thread_registered=%d", (bool)threadRegistry().lookupEntryByNSID(vt));
	ROW("f2_unregistered_thread_changed_nothing=%d", s1 == registryState());
}

static void staleMonitorLate() {
	// D257: the dead process's entry is still registered when the reused pid's checkin arrives
	pid_t a = spawn(200);
	auto r1 = admit(message(a, dserver_callnum_checkin, a, a, 10));
	if (r1.outcome != "ok") {
		die("first-checkin");
	}
	uint64_t e1 = r1.process->eternalID();
	killReap(a);
	pid_t b = spawn(a);
	auto r2 = admit(message(b, dserver_callnum_checkin, b, b, 11));
	ROW("stale_outcome=%s", r2.outcome.c_str());
	ROW("stale_inherited=%d", r2.process && r2.process->eternalID() == e1);
	ROW("stale_fresh_entry=%d", r2.process && r2.process->eternalID() != e1 && !r2.process->isDead());
	ROW("stale_old_entry_dead=%d", r1.process->isDead());
}

static void staleNonCheckin() {
	// review F4: the new process on the reused pid skips checkin and sends any other call from its own socket
	pid_t a = spawn(220);
	auto r1 = admit(message(a, dserver_callnum_checkin, a, a, 10));
	if (r1.outcome != "ok") {
		die("first-checkin");
	}
	uint64_t e1 = r1.process->eternalID();
	killReap(a);
	pid_t b = spawn(a);
	auto r2 = admit(message(b, dserver_callnum_task_self_trap, b, b, 12));
	ROW("noncheckin_outcome=%s", r2.outcome.c_str());
	ROW("noncheckin_inherited=%d", r2.process && r2.process->eternalID() == e1);
	ROW("noncheckin_old_entry_dead=%d", r1.process->isDead());
	ROW("noncheckin_fresh_entry=%d", r2.process && r2.process->eternalID() != e1 && !r2.process->isDead());
	// the steady path: a known thread of a live process on its own socket asks the kernel nothing
	pid_t p = spawn();
	auto rp = admit(message(p, dserver_callnum_checkin, p, p, 30));
	unsigned long k0 = kernelReads;
	int ok = 0;
	for (int i = 0; i < 1000; ++i) {
		ok += admit(message(p, dserver_callnum_task_self_trap, p, p, 30)).outcome == "ok";
	}
	ROW("hot_path_calls_ok=%d", ok);
	ROW("hot_path_kernel_reads=%lu", kernelReads - k0);
	unsigned long k1 = kernelReads;
	auto moved = admit(message(p, dserver_callnum_task_self_trap, p, p, 31));   // a socket the thread did not use before
	ROW("new_socket_outcome=%s", moved.outcome.c_str());
	ROW("new_socket_kernel_reads=%lu", kernelReads - k1);
	(void)rp;
}

static void staleLifetimePipe() {
	// D257: a client lifetime pipe whose write end another process holds keeps the entry after death
	int p[2];
	if (pipe2(p, O_CLOEXEC) != 0) {
		die("pipe");
	}
	pid_t a = spawn(210);
	auto r1 = admit(message(a, dserver_callnum_checkin, a, a, 10, dup(p[0])));
	if (r1.outcome != "ok") {
		die("first-checkin");
	}
	uint64_t e1 = r1.process->eternalID();
	ROW("pipe_entry_watches=%s", lifetimeKind(r1.process->lifetimeFD()));
	killReap(a);
	ROW("pipe_death_visible=%d", readyNow(r1.process->lifetimeFD()));   // what the server's death monitor would see
	pid_t b = spawn(a);
	auto r2 = admit(message(b, dserver_callnum_checkin, b, b, 11));
	ROW("pipe_inherited=%d", r2.process && r2.process->eternalID() == e1);
	close(p[1]);
	close(p[0]);
}

static void execRecheckin() {
	// a Darwin exec checks in again from the same live process: same entry, before and after
	pid_t a = spawn();
	auto r1 = admit(message(a, dserver_callnum_checkin, a, a, 10));
	auto r2 = admit(message(a, dserver_callnum_checkin, a, a, 10));
	ROW("exec_outcome=%s", r2.outcome.c_str());
	ROW("exec_same_entry=%d", r1.process && r2.process == r1.process);
	ROW("exec_same_thread=%d", r1.thread && r2.thread == r1.thread);
}

static void threadAlias() {
	// D258: a call that names another process's thread
	pid_t v = spawn();
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 10));
	pid_t q = spawn();
	auto rq = admit(message(q, dserver_callnum_checkin, q, q, 20));
	if (rv.outcome != "ok" || rq.outcome != "ok") {
		die("alias-checkins");
	}
	auto r = admit(message(q, dserver_callnum_task_self_trap, q, v, 20));
	ROW("alias_outcome=%s", r.outcome.c_str());
	ROW("alias_on_victim_thread=%d", r.thread && r.thread == rv.thread);
	ROW("alias_task_of=%d", r.thread ? (int)r.thread->process()->id() : 0);
	ROW("alias_victim_reply_socket_moved=%d", rv.thread->address().socket != 10);
	ROW("alias_victim=%d", (int)v);
}

static void kernelThreadAlias() {
	// D258: a call that names a server kernel thread (ids from 1<<22)
	auto kernel = std::make_shared<Process>(Process::Bare{}, -1, 0);
	processRegistry().registerEntry(kernel, true);
	auto kt = std::make_shared<Thread>(kernel, (pid_t)(1 << 22), (pid_t)-1);
	threadRegistry().registerEntry(kt, true);
	pid_t q = spawn();
	auto rq = admit(message(q, dserver_callnum_checkin, q, q, 20));
	auto r = admit(message(q, dserver_callnum_task_self_trap, q, 1 << 22, 20));
	ROW("kthread_outcome=%s", r.outcome.c_str());
	ROW("kthread_on_kernel_thread=%d", r.thread && r.thread == kt);
	(void)rq;
}

static void staleThreadTidReuse() {
	// D258: a thread of a live process exits without notice; a new process gets that tid as its pid
	pid_t t2 = 0;
	pid_t v = spawn(400, &t2);
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 10));
	auto rt = admit(message(v, dserver_callnum_task_self_trap, v, t2, 11));
	if (rv.outcome != "ok" || rt.outcome != "ok" || !rt.thread || rt.thread->process() != rv.process) {
		die("tid-registration");
	}
	if (write(threadControl[1], "x", 1) != 1) {
		die("thread-end");
	}
	for (int i = 0; i < 2000 && exists("/proc/%d/task/%d", v, t2); ++i) {
		usleep(1000);
	}
	if (exists("/proc/%d/task/%d", v, t2)) {
		die("thread-still-there");
	}
	pid_t q = spawn(t2);
	auto r = admit(message(q, dserver_callnum_checkin, q, q, 30));
	ROW("tidreuse_outcome=%s", r.outcome.c_str());
	ROW("tidreuse_runs_in_task_of=%s", !r.thread ? "none" : (r.thread->process()->id() == v ? "old-owner" : (r.thread->process()->id() == q ? "caller" : "other")));
	ROW("tidreuse_old_thread_retired=%d", rt.thread->isDead());
}

static void unlistedThread() {
	// review F5: a tid the kernel does not list in the caller's process
	std::vector<pid_t> one;
	pid_t q = spawnThreads(0, 1, &one);
	auto rq = admit(message(q, dserver_callnum_checkin, q, q, 20));
	if (rq.outcome != "ok") {
		die("f5-checkin");
	}
	auto r = admit(message(q, dserver_callnum_task_self_trap, q, 888888, 20));
	ROW("unlisted_outcome=%s", r.outcome.c_str());
	ROW("unlisted_registered=%d", (bool)threadRegistry().lookupEntryByNSID(888888));
	auto k = admit(message(q, dserver_callnum_task_self_trap, q, (1 << 22) + 5, 20));
	ROW("unlisted_kernel_range_registered=%d", (bool)threadRegistry().lookupEntryByNSID((1 << 22) + 5));
	std::vector<pid_t> two;
	pid_t q2 = spawnThreads(0, 2, &two);
	auto rq2 = admit(message(q2, dserver_callnum_checkin, q2, q2, 21));
	unsigned long p0 = ptraceCalls;
	auto m = admit(message(q2, dserver_callnum_checkin, q2, 777777, 21, -1, 0x7fff0000));
	ROW("unlisted_multi_outcome=%s", m.outcome.c_str());
	ROW("unlisted_multi_registered=%d", (bool)threadRegistry().lookupEntryByNSID(777777));
	ROW("unlisted_ptrace_calls=%lu", ptraceCalls - p0);
	(void)k;
	(void)rq2;
}

static void foreignThreadCost() {
	// review F6: what a refused call naming another process's thread costs the server loop, by the caller's thread count
	pid_t v = spawn();
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 10));
	if (rv.outcome != "ok") {
		die("f6-victim");
	}
	for (int k: {8, 64}) {
		std::vector<pid_t> tids;
		pid_t q = spawnThreads(0, k, &tids);
		auto rq = admit(message(q, dserver_callnum_checkin, q, q, 20 + k));
		unsigned long k0 = kernelReads;
		auto r = admit(message(q, dserver_callnum_task_self_trap, q, v, 20 + k));
		ROW("cost_outcome_%d=%s", k, r.outcome.c_str());
		ROW("cost_kernel_reads_%d=%lu", k, kernelReads - k0);
		(void)rq;
	}
}

#ifdef WITH_IDENTITY
static int lookup(int fd, std::shared_ptr<Process>* out = nullptr) {
	std::shared_ptr<Process> e;
	int code = Identity::lookupByPidfd(processRegistry(), fd, e);
	if (out) {
		*out = e;
	}
	return code;
}

static const char* errName(int code) {
	switch (code) {
		case 0: return "0";
		case -EBADF: return "EBADF";
		case -ESRCH: return "ESRCH";
		case -EAGAIN: return "EAGAIN";
		case -ESTALE: return "ESTALE";
		case -EPERM: return "EPERM";
		default: return "other";
	}
}

static void identityQuery() {
	// D260: task_identity_for_pidfd's decision (identity.hpp lookupByPidfd)
	pid_t v = spawn();
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 10));
	std::shared_ptr<Process> e;
	int fv = pidfdOf(v);
	ROW("query_live=%s", errName(lookup(fv, &e)));
	ROW("query_live_is_entry=%d", e && e == rv.process);
	pid_t u = spawn();
	ROW("query_not_checked_in=%s", errName(lookup(pidfdOf(u))));
	// stale: the entry is the dead earlier process's; the pidfd names the new one on the same pid
	pid_t a = spawn(500);
	auto ra = admit(message(a, dserver_callnum_checkin, a, a, 11));
	killReap(a);
	pid_t b = spawn(a);
	int fb = pidfdOf(b);
	ROW("query_stale=%s", errName(lookup(fb)));
	auto rb = admit(message(b, dserver_callnum_checkin, b, b, 12));
	ROW("query_after_reuse_checkin=%s", errName(lookup(fb, &e)));
	ROW("query_after_reuse_is_new_entry=%d", e && e == rb.process && e != ra.process);
	// exited, not reaped (a zombie keeps its pid)
	pid_t z = spawn();
	admit(message(z, dserver_callnum_checkin, z, z, 13));
	int fz = pidfdOf(z);
	killNoReap(z);
	ROW("query_exited=%s", errName(lookup(fz)));
	// a ghost entry (D256 stops new ones; the query refuses one that exists)
	pid_t g = spawn();
	auto ghost = std::make_shared<Process>(Process::Bare{}, g, g + 7);
	ghost->_pidfd = std::make_shared<FD>(pidfdOf(g));
	processRegistry().registerEntry(ghost);
	ROW("query_ghost=%s", errName(lookup(pidfdOf(g))));
	int p[2];
	if (pipe(p) != 0) {
		die("pipe");
	}
	ROW("query_not_a_pidfd=%s", errName(lookup(p[0])));
	ROW("query_rule=%s", Identity::onPidfs(fv) ? "pidfs-inode" : "both-alive-same-pid");
}

static void threadPidfd() {
	// review F8: a thread pidfd (PIDFD_THREAD, Linux 6.9+) names one thread, not the process
	pid_t t = 0;
	pid_t q = spawn(0, &t);
	auto rq = admit(message(q, dserver_callnum_checkin, q, q, 10));
	int leader = pidfdOf(q, PIDFD_THREAD);
	ROW("tpidfd_supported=%d", leader >= 0);
	if (leader < 0) {
		return;
	}
	ROW("tpidfd_leader=%s", errName(lookup(leader)));
	ROW("tpidfd_worker=%s", errName(lookup(pidfdOf(t, PIDFD_THREAD))));
	ROW("tpidfd_process=%s", errName(lookup(pidfdOf(q))));
	(void)rq;
}

static bool may(const std::shared_ptr<Process>& a, const std::shared_ptr<Process>& b) {
	return Identity::mayControl(a.get(), b.get());
}

static void control() {
	// D259 (review F7): identity.hpp mayControl over real process trees (darlingserver asks it in task_for_pid)
	auto reg = [](pid_t p, int sock) {
		auto r = admit(message(p, dserver_callnum_checkin, p, p, sock));
		if (r.outcome != "ok") {
			die("control-checkin");
		}
		return r.process;
	};
	auto c1 = spawnChain(3);                     // R -> M -> G
	auto R = reg(c1[0], 10), M = reg(c1[1], 11), G = reg(c1[2], 12);
	pid_t s1 = spawn(), s2 = spawn(), x = spawn();   // two siblings (children of the harness) and a stranger
	auto S1 = reg(s1, 13), S2 = reg(s2, 14), X = reg(x, 15);
	ROW("control_self=%d", may(G, G));
	ROW("control_parent=%d", may(M, G));
	ROW("control_grandparent=%d", may(R, G));
	ROW("control_child_to_parent=%d", may(G, M));
	ROW("control_sibling=%d", may(S1, S2));
	ROW("control_stranger=%d", may(X, G));
	ROW("control_null=%d", Identity::mayControl<Process>(nullptr, G.get()));
	auto c2 = spawnChain(3);                     // R2 -> (not a Darling process) -> G2
	auto R2 = reg(c2[0], 20), G2 = reg(c2[2], 22);
	ROW("control_through_non_darling=%d", may(R2, G2));
	killMiddle(c1[1], c1[2]);                    // M exits: G goes to the namespace's init
	ROW("control_after_mid_exit=%d", may(R, G));
	auto c3 = spawnChain(3, true);               // R3 is a child subreaper
	auto R3 = reg(c3[0], 30), G3 = reg(c3[2], 32);
	killMiddle(c3[1], c3[2]);                    // G3 goes to R3
	ROW("control_subreaper_after_mid_exit=%d", may(R3, G3));
	killNoReap(c2[0]);                           // R2 exits (still a zombie)
	ROW("control_dead_ancestor=%d", may(R2, G2));
	// a dead process's entry whose pid now belongs to the target's real parent: the pid matches, the process does not
	pid_t old = spawn(700);
	auto Old = reg(old, 40);
	killReap(old);
	auto c4 = spawnChain(2, false, old);         // B (on old's pid, not checked in) -> T
	auto T4 = reg(c4[1], 41);
	ROW("control_dead_entry_on_reused_pid=%d", may(Old, T4));
#ifdef HAVE_LINUX_ANCESTOR
	// the walk reads pids twice: a link that changed between its reads (a middle process died, its pid reused) fails
	int calls = 0;
	auto changed = [&calls](pid_t p) -> pid_t {
		++calls;
		if (p == 100) return calls <= 2 ? 200 : 1;   // first read: parent 200; second read: reparented to init
		if (p == 200) return 300;
		return -1;
	};
	ROW("control_walk_reread_catches_change=%d", !Identity::isLinuxAncestor(300, 100, changed));
	auto steady = [](pid_t p) -> pid_t { return p == 100 ? 200 : p == 200 ? 300 : -1; };
	ROW("control_walk_steady=%d", Identity::isLinuxAncestor(300, 100, steady));
#endif
	(void)S1;
	(void)X;
}

static void taskIdentityRace() {
	// review F3: task_identity_for_pidfd copies a task's token while a Darwin exec replaces the task and the death release
	// frees it, on other threads
#ifdef HAVE_TASK_IDENTITY
	unsigned long replies = 0, ok = 0;
	const int rounds = 30;
	for (int round = 0; round < rounds; ++round) {
		pid_t p = spawn();
		auto rp = admit(message(p, dserver_callnum_checkin, p, p, 10 + round));
		if (rp.outcome != "ok" || !rp.process->_dtapeTask) {
			die("race-checkin");
		}
		auto proc = rp.process;
		int fd = pidfdOf(p);
		std::atomic<bool> stop{false};
		std::thread reader([&] {
			while (!stop) {
				TaskIdentityCall c;
				c._body.pidfd = fd;
				c.processCall();
				++replies;
				ok += !c.reply.empty() && c.reply[0] == 0;
			}
		});
		for (int i = 0; i < 40; ++i) {
			{
				// process.cpp Process::notifyCheckin's exec swap: under the process's lock, a new task replaces the old,
				// which is released
				std::unique_lock lock(proc->_rwlock);
				auto oldTask = proc->_dtapeTask;
				proc->_dtapeTask = dtape_task_create(oldTask, proc->_nspid, proc.get(), 0);
				dtape_task_release(oldTask);
			}
			usleep(50);
		}
		{
			std::unique_lock lock(proc->_rwlock);   // Process::notifyDead marks it dead first...
			proc->_dead = true;
		}
		releaseAtDeath(proc);                        // ...and releases the task later (the real lambda body)
		usleep(200);
		stop = true;
		reader.join();
		close(fd);
		killReap(p);
	}
	ROW("race_rounds=%d", rounds);
	ROW("race_replies_nonzero=%d", replies > 0 && ok > 0);
	ROW("race_task_faults=%lu", taskFaults.load());
#else
	ROW("scenario_absent=%s", "task-identity-race");
#endif
}
#endif

static void ctorChecks() {
	// review F8: Process::Process takes its parent from /proc by pid
	// (a) the entry under the parent's pid is a dead process's (the pid's new owner has not checked in)
	pid_t a = spawn(600);
	auto ra = admit(message(a, dserver_callnum_checkin, a, a, 10));
	if (ra.outcome != "ok") {
		die("ctor-a");
	}
	killReap(a);
	auto chain = spawnChain(2, false, a);        // B (on a's pid, not checked in) -> C
	auto rc = admit(message(chain[1], dserver_callnum_checkin, chain[1], chain[1], 11));
	ROW("ctor_child_outcome=%s", rc.outcome.c_str());
	ROW("ctor_dead_parent_adopted=%d", rc.process && rc.process->parentProcess() == ra.process);
	ROW("ctor_dead_parent_task_inherited=%d", rc.process && rc.process->_dtapeTask && rc.process->_dtapeTask->parent == ra.process->_dtapeTask);
	// (b) a process that exited before its entry was made gets none
	pid_t z = spawn();
	killNoReap(z);
	auto rz = admit(message(z, dserver_callnum_checkin, z, z, 12));
	ROW("ctor_exited_outcome=%s", rz.outcome.c_str());
	ROW("ctor_exited_registered=%d", (bool)entryOf(z));
}

static void debugList() {
	// D261: debug_list_ports from a process that never checked in
	pid_t v = spawn();
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 10));
	int f0 = openFds();
	DebugListPortsCall c;
	c._body.process = (uint32_t)v;
	c.processCall();
	ROW("debug_code=%lld", c.reply.empty() ? 99 : c.reply[0]);
	ROW("debug_listed_ports=%lld", c.reply.size() > 1 ? c.reply[1] : -1);
	ROW("debug_server_fds_left_open=%d", openFds() - f0 - (c.reply.size() > 2 && c.reply[2] >= 0 ? 1 : 0));
	(void)rv;
}

static void tracerCalls() {
	// D262: set_tracer, ptrace_sigexc and ptrace_thupdate from a process that is neither the target nor related to it
	pid_t vt = 0;
	pid_t v = spawn(0, &vt);
	auto rv = admit(message(v, dserver_callnum_checkin, v, v, 10));
	auto rvt = admit(message(v, dserver_callnum_task_self_trap, v, vt, 11));
	pid_t q = spawn();
	auto rq = admit(message(q, dserver_callnum_checkin, q, q, 20));
	auto chain = spawnChain(2);                  // P -> C
	auto rp = admit(message(chain[0], dserver_callnum_checkin, chain[0], chain[0], 30));
	auto rc = admit(message(chain[1], dserver_callnum_checkin, chain[1], chain[1], 31));
	if (rv.outcome != "ok" || rvt.outcome != "ok" || rq.outcome != "ok" || rp.outcome != "ok" || rc.outcome != "ok") {
		die("d262-checkins");
	}
	auto from = [](FakeCall& call, const Admitted& who) { call._thread = who.thread; };
	SetTracerCall st;
	from(st, rq);
	st._body = { v, q };
	st.processCall();
	ROW("trace_stranger_set_tracer=%lld", st.reply[0]);
	ROW("trace_stranger_became_tracer=%d", rv.process->tracerProcess() == rq.process);
	PtraceSigexcCall se;
	from(se, rq);
	se._body = { v, true };
	se.processCall();
	ROW("trace_stranger_sigexc=%lld", se.reply[0]);
	ROW("trace_stranger_sigexc_applied=%d", rv.process->_dtapeTask->sigexc || rv.process->_dtapeTask->resumed > 0);
	PtraceThupdateCall tu;
	from(tu, rq);
	tu._body = { vt, 9 };
	tu.processCall();
	ROW("trace_stranger_thupdate=%lld", tu.reply[0]);
	ROW("trace_stranger_signal_queued=%d", rvt.thread->_pendingSignal == 9);
	// what stays allowed: the parent attaches to its child; the child names its parent with PT_TRACE_ME; a process on itself
	SetTracerCall attach;
	from(attach, rp);
	attach._body = { chain[1], chain[0] };
	attach.processCall();
	ROW("trace_parent_attach=%lld", attach.reply[0]);
	PtraceSigexcCall parentSigexc;
	from(parentSigexc, rp);
	parentSigexc._body = { chain[1], true };
	parentSigexc.processCall();
	ROW("trace_parent_sigexc=%lld", parentSigexc.reply[0]);
	auto chain2 = spawnChain(2);
	auto rp2 = admit(message(chain2[0], dserver_callnum_checkin, chain2[0], chain2[0], 40));
	auto rc2 = admit(message(chain2[1], dserver_callnum_checkin, chain2[1], chain2[1], 41));
	SetTracerCall traceMeStranger;
	from(traceMeStranger, rc2);
	traceMeStranger._body = { 0, q };
	traceMeStranger.processCall();
	ROW("trace_me_names_stranger=%lld", traceMeStranger.reply[0]);
	SetTracerCall traceMe;
	from(traceMe, rc2);
	traceMe._body = { 0, chain2[0] };
	traceMe.processCall();
	ROW("trace_me_names_parent=%lld", traceMe.reply[0]);
	PtraceSigexcCall self;
	from(self, rv);
	self._body = { v, true };
	self.processCall();
	ROW("trace_self_sigexc=%lld", self.reply[0]);
	(void)rp2;
}

static void portDonor() {
	// D263: DARLING_BOOTSTRAP_DONOR_PID in a process with no Darling parent
	pid_t d = spawnExec({});                     // a device root (no Darling parent), as DisplayHost
	auto rd = admit(message(d, dserver_callnum_checkin, d, d, 10));
	auto chain = spawnChain(2);                  // P -> C: C has a Darling parent
	auto rp = admit(message(chain[0], dserver_callnum_checkin, chain[0], chain[0], 11));
	auto rc = admit(message(chain[1], dserver_callnum_checkin, chain[1], chain[1], 12));
	pid_t gone = spawnExec({});
	auto rg = admit(message(gone, dserver_callnum_checkin, gone, gone, 13));
	if (rd.outcome != "ok" || rp.outcome != "ok" || rc.outcome != "ok" || rg.outcome != "ok") {
		die("d263-checkins");
	}
	killNoReap(gone);
	auto takes = [](pid_t donor, int sock) {
		pid_t n = spawnExec({ "DARLING_BOOTSTRAP_DONOR_PID=" + std::to_string(donor) });
		auto rn = admit(message(n, dserver_callnum_checkin, n, n, sock));
		auto donorEntry = entryOf(donor);
		return rn.outcome == "ok" && donorEntry && rn.process->_dtapeTask && rn.process->_dtapeTask->parent == donorEntry->_dtapeTask;
	};
	ROW("donor_device_root=%d", takes(d, 20));
	ROW("donor_app_child=%d", takes(chain[1], 21));
	ROW("donor_dead_root=%d", takes(gone, 22));
	(void)rp;

	// D303: DisplayHost's stages below a device root. A chain of real processes, each registered under its Linux parent
	// (chain[0] has no Darling parent: a device root), each given the path its mldr would report.
	static const std::string displayHost = "/state/.display-bootstrap-x/DisplayHost";
	int sock = 30;
	auto chainOf = [&](const std::vector<std::string>& paths) {
		auto pids = spawnChain((int)paths.size());
		for (size_t i = 0; i < pids.size(); ++i) {
			auto r = admit(message(pids[i], dserver_callnum_checkin, pids[i], pids[i], sock++));
			if (r.outcome != "ok") {
				die("d303-checkins");
			}
			entryOf(pids[i])->setExecutablePath(paths[i]);
		}
		return pids;
	};
	auto stage = chainOf({ displayHost, displayHost, displayHost, displayHost });    // device host: R, S2, G1, G2
	entryOf(d)->setExecutablePath(displayHost);
	ROW("donor_root_with_path=%d", takes(d, sock++));
	ROW("donor_stage_1=%d", takes(stage[1], sock++));                                 // plain launch: the second stage
	ROW("donor_stage_3=%d", takes(stage[3], sock++));                                 // device host: a generation's second stage
	auto deep = chainOf({ displayHost, displayHost, displayHost, displayHost, displayHost });
	ROW("donor_stage_4_deep=%d", takes(deep[4], sock++));
	auto app = chainOf({ displayHost, displayHost, "/apps/Settings.app/Settings", "/apps/Settings.app/Settings" });
	ROW("donor_app=%d", takes(app[2], sock++));                                       // an app of the plain launch
	ROW("donor_app_forked_child=%d", takes(app[3], sock++));                          // its child, still the app's image
	auto daemon = chainOf({ displayHost, displayHost, "/runtime/usr/libexec/trustd" });
	ROW("donor_daemon=%d", takes(daemon[2], sock++));
	auto under = chainOf({ displayHost, displayHost, "/apps/A.app/A", displayHost });
	ROW("donor_stage_path_below_app=%d", takes(under[3], sock++));                    // DisplayHost's path under an app: refused
	auto other = chainOf({ "/tools/flibtool", displayHost });
	ROW("donor_other_root_image=%d", takes(other[1], sock++));                        // not the root's image
	auto unset = chainOf({ displayHost, "" });
	ROW("donor_no_path=%d", takes(unset[1], sock++));                                 // forked, not yet exec'd
	auto claimed = chainOf({ displayHost, displayHost, displayHost });
	ROW("donor_claimed_path=%d", takes(claimed[2], sock++));                          // residual: an app claiming the path
	auto dead = chainOf({ displayHost, displayHost, displayHost });
	kill(dead[1], SIGKILL);                                                           // its parent chain[0] never reaps it
	for (int i = 0; i < 500; ++i) {
		char st = 0;
		FILE* f = fopen(("/proc/" + std::to_string(dead[1]) + "/stat").c_str(), "r");
		if (f) {
			char comm[64];
			int pid = 0;
			if (fscanf(f, "%d %63s %c", &pid, comm, &st) != 3) st = 0;
			fclose(f);
		}
		if (st == 'Z') break;
		usleep(2000);
	}
	ROW("donor_stage_dead_parent=%d", takes(dead[2], sock++));
	auto deadRoot = chainOf({ displayHost, displayHost });
	killNoReap(deadRoot[0]);
	ROW("donor_stage_dead_root=%d", takes(deadRoot[1], sock++));
	auto noPaths = chainOf({ "", "" });                                               // a root and child that reported no image
	ROW("donor_no_paths=%d", takes(noPaths[1], sock++));
	auto unlisted = chainOf({ displayHost, displayHost, displayHost });
	entryOf(unlisted[1])->notifyDead();                                                   // its entry leaves the registry, alive or not
	ROW("donor_parent_entry_gone=%d", takes(unlisted[2], sock++));
	auto ended = chainOf({ displayHost, displayHost });
	entryOf(ended[1])->_dead = true;                                                  // its death being recorded: no task to copy
	ROW("donor_entry_dead=%d", takes(ended[1], sock++));
}

int main(int argc, char** argv) {
	setvbuf(stdout, nullptr, _IOLBF, 0);
	if (argc < 2) {
		return 2;
	}
	if (getpid() != 1) {
		die("not-pid-1");   // needs `unshare -Urpf --mount-proc`
	}
	std::string s = argv[1];
	if (s == "ghost") ghost();
	else if (s == "nested-namespace") nestedNamespace();
	else if (s == "foreign-pid-and-tid") foreignPidAndTid();
	else if (s == "stale-monitor-late") staleMonitorLate();
	else if (s == "stale-noncheckin") staleNonCheckin();
	else if (s == "stale-lifetime-pipe") staleLifetimePipe();
	else if (s == "exec-recheckin") execRecheckin();
	else if (s == "thread-alias") threadAlias();
	else if (s == "kernel-thread-alias") kernelThreadAlias();
	else if (s == "stale-thread-tid-reuse") staleThreadTidReuse();
	else if (s == "unlisted-thread") unlistedThread();
	else if (s == "foreign-thread-cost") foreignThreadCost();
	else if (s == "debug-list") debugList();
	else if (s == "tracer-calls") tracerCalls();
	else if (s == "port-donor") portDonor();
	else if (s == "ctor-checks") ctorChecks();
#ifdef WITH_IDENTITY
	else if (s == "identity-query") identityQuery();
	else if (s == "thread-pidfd") threadPidfd();
	else if (s == "control") control();
	else if (s == "task-identity-race") taskIdentityRace();
#endif
	else {
		printf("ROW scenario_absent=%s\n", s.c_str());
	}
	fflush(stdout);
	return 0;
}
