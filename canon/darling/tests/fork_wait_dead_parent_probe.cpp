// D368: darlingserver's Process check-in, fork wait and death (notifyCheckin, waitForChildAfterFork, notifyDead), cut from
// the tree's src/process.cpp by run_fork_wait_dead_parent_test.sh into fork_wait_extracted.inc, on a stand-in Process
// class, with the tree's real dtape semaphores over the XNU semaphore model in s2c_death_sem_model.c. The kernel microthread
// notifyDead schedules runs when the scenario says, as the server's worker runs it after the death. Each scenario runs in
// its own child process, so a crash (the server's SIGSEGV), a server panic (exit 70), a use after free (71) or a hang
// (alarm) fails only that scenario.
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <shared_mutex>
#include <stdexcept>
#include <string>
#include <system_error>
#include <unordered_map>
#include <utility>
#include <vector>
#include <sys/wait.h>
#include <unistd.h>

#ifndef WAIT_RETURNS_BOOL
#define WAIT_RETURNS_BOOL 0
#endif

typedef struct dtape_task dtape_task_t;
typedef struct dtape_semaphore dtape_semaphore_t;
struct dtape_task {
	struct {
		int refs;
		bool destroyed;
		int owned;
	} xnu_task;
};

extern "C" {
dtape_semaphore_t* dtape_semaphore_create(dtape_task_t* owning_task, int initial_value);
void dtape_semaphore_destroy(dtape_semaphore_t* semaphore);
void dtape_semaphore_up(dtape_semaphore_t* semaphore);
bool dtape_semaphore_down_simple(dtape_semaphore_t* semaphore);
int model_count(dtape_semaphore_t* semaphore);
void model_task_init(dtape_task_t* task);
void model_task_release(dtape_task_t* task);
bool model_task_destroyed(dtape_task_t* task);
}

static void gone(const char* what) {
	fprintf(stderr, "USE AFTER FREE: %s\n", what);
	fflush(stderr);
	_exit(71);
}

typedef enum { dserver_rpc_architecture_arm64 = 3 } dserver_rpc_architecture_t;
static int tasksCreated = 0;
static dtape_task_t* dtape_task_create(dtape_task_t* parent, int, void*, dserver_rpc_architecture_t) {
	if (parent && parent->xnu_task.destroyed) gone("dtape_task_create from a destroyed task");
	auto task = new dtape_task_t();
	model_task_init(task);
	++tasksCreated;
	return task;
}
static void dtape_task_release(dtape_task_t* task) {
	if (!task) gone("dtape_task_release of a NULL duct-taped task");
	if (task->xnu_task.destroyed) gone("dtape_task_release of a destroyed duct-taped task");
	model_task_release(task);
}
static void dtape_task_dying(dtape_task_t*) {}

typedef struct dtape_thread {
	bool released;
} dtape_thread_t;
static dtape_thread_t* dtape_thread_create(dtape_task_t* task, int, void*) {
	if (!task || task->xnu_task.destroyed) gone("dtape_thread_create on a missing or destroyed task");
	return new dtape_thread_t();
}
static void dtape_thread_release(dtape_thread_t* thread) {
	if (!thread || thread->released) gone("dtape_thread_release of a NULL or released duct-taped thread");
	thread->released = true;
}

#define NOTE_EXIT 0x80000000u
#define NOTE_FORK 0x40000000u
#define NOTE_EXEC 0x20000000u

namespace DarlingServer {
	class Log {
	public:
		struct EndLog {};
		struct Stream {
			template<class T> Stream& operator<<(const T&) { return *this; }
		};
		EndLog endLog;
		Log(const char*) {}
		Stream debug() { return {}; }
		Stream info() { return {}; }
		Stream warning() { return {}; }
		Stream error() { return {}; }
	};
	static Log processLog("process");

	struct Monitor {};
	struct Kqchan {};

	class Server {
	public:
		static Server& sharedInstance() { static Server server; return server; }
		void removeMonitor(std::shared_ptr<Monitor>) {}
	};

	// the kernel microthreads notifyDead schedules; a scenario runs them as the server's worker would, after the death
	static std::vector<std::function<void()>> kernelQueue;
	static void runKernelQueue() {
		auto queue = std::move(kernelQueue);
		kernelQueue.clear();
		for (auto& job: queue) job();
	}

	class Process;
	class Thread : public std::enable_shared_from_this<Thread> {
	public:
		int _nstid = 0;
		std::shared_ptr<Process> _process = nullptr;
		dtape_thread_t* _dtapeThread = nullptr;
		dtape_semaphore_t* _s2cPerformSempahore = nullptr;
		dtape_semaphore_t* _s2cReplySempahore = nullptr;
		dtape_semaphore_t* _s2cInterruptEnterSemaphore = nullptr;
		dtape_semaphore_t* _s2cInterruptExitSemaphore = nullptr;
		bool dead = false;
		int nsid() const { return _nstid; }
		void notifyDead() { dead = true; }
		static void kernelAsync(std::function<void()> job) { kernelQueue.push_back(std::move(job)); }
	};

	struct ProcessRegistry {
		void unregisterEntry(std::shared_ptr<Process>) {}
	};
	static ProcessRegistry& processRegistry() { static ProcessRegistry registry; return registry; }

	class Process : public std::enable_shared_from_this<Process> {
	public:
		enum class Architecture { ARM64 = 3 };
		mutable std::shared_mutex _rwlock;
		int _pid = 0;
		int _nspid = 0;
		std::unordered_map<int, std::weak_ptr<Thread>> _threads;
		std::unordered_map<uintptr_t, std::shared_ptr<Kqchan>> _kqchannels;
		std::shared_ptr<Monitor> _execListener = nullptr;
		std::shared_ptr<Process> _selfReference = nullptr;
		std::weak_ptr<Process> _parentProcess;
		dtape_task_t* _dtapeTask = nullptr;
		dtape_semaphore_t* _dtapeForkWaitSemaphore = nullptr;
		Architecture _architecture = Architecture::ARM64;
		size_t _execsInFlight = 0;
		bool _dead = false;
		std::vector<std::pair<uint32_t, int64_t>> notes;

		int nsid() const { return _nspid; }
		void _notifyListeningKqchannels(uint32_t event, int64_t data) { notes.emplace_back(event, data); }
		void notifyCheckin(Architecture architecture, bool fromMainThread);
		void notifyDead();
#if WAIT_RETURNS_BOOL
		bool waitForChildAfterFork();
#else
		void waitForChildAfterFork();
#endif
	};

	static const char* architectureToString(Process::Architecture) { return "arm64"; }
}

#include "fork_wait_extracted.inc"

using DarlingServer::Process;
using DarlingServer::Thread;

// a live process as the server holds it after its check-in: a task, a fork-wait semaphore and a main thread
static std::shared_ptr<Process> makeProcess(int pid, std::shared_ptr<Process> parent, std::vector<std::shared_ptr<Thread>>& keep) {
	auto process = std::make_shared<Process>();
	process->_pid = process->_nspid = pid;
	process->_dtapeTask = dtape_task_create(nullptr, pid, process.get(), dserver_rpc_architecture_arm64);
	process->_dtapeForkWaitSemaphore = dtape_semaphore_create(process->_dtapeTask, 0);
	process->_parentProcess = parent;
	auto main = std::make_shared<Thread>();
	main->_nstid = pid;
	main->_process = process;
	main->_dtapeThread = dtape_thread_create(process->_dtapeTask, pid, main.get());
	main->_s2cPerformSempahore = dtape_semaphore_create(process->_dtapeTask, 1);
	main->_s2cReplySempahore = dtape_semaphore_create(process->_dtapeTask, 0);
	main->_s2cInterruptEnterSemaphore = dtape_semaphore_create(process->_dtapeTask, 0);
	main->_s2cInterruptExitSemaphore = dtape_semaphore_create(process->_dtapeTask, 0);
	process->_threads[pid] = main;
	keep.push_back(main);
	return process;
}

static bool sawNote(const Process& process, uint32_t event) {
	for (auto& note: process.notes) if (note.first == event) return true;
	return false;
}

static bool waitForChild(Process& process) {
#if WAIT_RETURNS_BOOL
	return process.waitForChildAfterFork();
#else
	process.waitForChildAfterFork();
	return true;
#endif
}

// a parent (DisplayHost) forks a child; the server handles the parent's death (SIGKILL) and its release before the child's
// queued check-in
static int forkCheckinAfterParentDeath() {
	std::vector<std::shared_ptr<Thread>> keep;
	auto parent = makeProcess(100, nullptr, keep);
	auto child = makeProcess(101, parent, keep);
	parent->notifyDead();
	DarlingServer::runKernelQueue();
	child->notifyCheckin(Process::Architecture::ARM64, true);
	if (parent->_dtapeForkWaitSemaphore) {
		fprintf(stderr, "the dead parent still holds its fork-wait semaphore\n");
		return 1;
	}
	if (!sawNote(*parent, NOTE_FORK)) {
		fprintf(stderr, "no NOTE_FORK for the parent's listeners\n");
		return 1;
	}
	return 0;
}

// the same with the parent's death handled but its release not yet run: the semaphore is still there, the parent is dead
static int forkCheckinBetweenDeathAndRelease() {
	std::vector<std::shared_ptr<Thread>> keep;
	auto parent = makeProcess(100, nullptr, keep);
	auto child = makeProcess(101, parent, keep);
	parent->notifyDead();
	child->notifyCheckin(Process::Architecture::ARM64, true);
	DarlingServer::runKernelQueue();
	return parent->_dtapeForkWaitSemaphore ? 1 : 0;
}

// a live parent: the child's check-in raises the semaphore the parent's fork waits on
static int forkCheckinLiveParent() {
	std::vector<std::shared_ptr<Thread>> keep;
	auto parent = makeProcess(100, nullptr, keep);
	auto child = makeProcess(101, parent, keep);
	child->notifyCheckin(Process::Architecture::ARM64, true);
	if (model_count(parent->_dtapeForkWaitSemaphore) != 1) {
		fprintf(stderr, "fork-wait count %d after the child's check-in, want 1\n", model_count(parent->_dtapeForkWaitSemaphore));
		return 1;
	}
	if (!waitForChild(*parent) || model_count(parent->_dtapeForkWaitSemaphore) != 0) {
		fprintf(stderr, "the parent's fork wait did not take the child's check-in\n");
		return 1;
	}
	return sawNote(*parent, NOTE_FORK) ? 0 : 1;
}

// the parent's own fork-wait call, queued behind its death and release
static int forkWaitAfterOwnDeath() {
	std::vector<std::shared_ptr<Thread>> keep;
	auto parent = makeProcess(100, nullptr, keep);
	parent->notifyDead();
	DarlingServer::runKernelQueue();
	if (waitForChild(*parent)) {
		fprintf(stderr, "a dead process's fork wait reported success\n");
		return 1;
	}
	return 0;
}

// a process killed just after an exec: the new image's check-in is handled after the death and release
static int execCheckinAfterDeath() {
	std::vector<std::shared_ptr<Thread>> keep;
	auto process = makeProcess(100, nullptr, keep);
	process->_execsInFlight = 1;
	process->notifyDead();
	DarlingServer::runKernelQueue();
	int before = tasksCreated;
	process->notifyCheckin(Process::Architecture::ARM64, true);
	if (tasksCreated != before || process->_dtapeTask || process->_dtapeForkWaitSemaphore) {
		fprintf(stderr, "the dead process was given a new task or fork-wait semaphore\n");
		return 1;
	}
	return 0;
}

// a live exec still replaces the task and the fork-wait semaphore
static int execCheckinLive() {
	std::vector<std::shared_ptr<Thread>> keep;
	auto process = makeProcess(100, nullptr, keep);
	auto oldTask = process->_dtapeTask;
	process->_execsInFlight = 1;
	process->notifyCheckin(Process::Architecture::ARM64, true);
	if (process->_dtapeTask == oldTask || !process->_dtapeForkWaitSemaphore || process->_execsInFlight != 0 ||
	    !sawNote(*process, NOTE_EXEC)) {
		fprintf(stderr, "a live exec check-in did not replace the task\n");
		return 1;
	}
	return 0;
}

int main() {
	struct Scenario {
		const char* name;
		int (*run)();
	} scenarios[] = {
		{"fork check-in after the parent's death and release", forkCheckinAfterParentDeath},
		{"fork check-in between the parent's death and release", forkCheckinBetweenDeathAndRelease},
		{"fork check-in of a live parent raises its fork wait", forkCheckinLiveParent},
		{"fork wait queued behind the process's own death", forkWaitAfterOwnDeath},
		{"exec check-in after the process's death and release", execCheckinAfterDeath},
		{"exec check-in of a live process", execCheckinLive},
	};
	int failed = 0;
	for (auto& scenario: scenarios) {
		fflush(stdout);
		pid_t pid = fork();
		if (pid == 0) {
			alarm(10);
			_exit(scenario.run());
		}
		int status = 0;
		waitpid(pid, &status, 0);
		bool ok = WIFEXITED(status) && WEXITSTATUS(status) == 0;
		if (ok) {
			printf("PASS: %s\n", scenario.name);
		} else if (WIFSIGNALED(status)) {
			printf("FAIL: %s: darlingserver ends with signal %d (%s)\n", scenario.name, WTERMSIG(status), strsignal(WTERMSIG(status)));
		} else {
			printf("FAIL: %s: exit %d\n", scenario.name, WEXITSTATUS(status));
		}
		failed += !ok;
	}
	printf("%s: %d of %zu scenarios failed\n", failed ? "FAIL" : "PASS", failed, sizeof(scenarios) / sizeof(scenarios[0]));
	return failed ? 1 : 0;
}
