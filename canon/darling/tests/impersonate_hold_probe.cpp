// D366: darlingserver's Thread impersonation (a kqchan request acting for a client thread), cut from the tree's
// src/thread.cpp, and the current-thread and current-task hooks and the death resume, cut from src/server.cpp, by
// run_impersonate_hold_test.sh, on stand-in Thread and Process classes. Duct-taped threads and tasks are counted: a use or a
// release after the last reference exits 71.
#include <array>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <shared_mutex>
#include <stdexcept>
#include <unordered_map>
#include <utility>
#include <unistd.h>

typedef struct dtape_task {
	int refs;
	int destroyed;
} dtape_task_t;
typedef struct dtape_thread {
	int refs;
	int destroyed;
} dtape_thread_t;
typedef struct dtape_semaphore dtape_semaphore_t;

static void gone(const char* what) {
	fprintf(stderr, "USE AFTER FREE: %s\n", what);
	fflush(stderr);
	_exit(71);
}
static void dtape_thread_retain(dtape_thread_t* thread) {
	if (thread->destroyed) gone("dtape_thread_retain of a destroyed duct-taped thread");
	++thread->refs;
}
static void dtape_thread_release(dtape_thread_t* thread) {
	if (thread->destroyed) gone("dtape_thread_release of a destroyed duct-taped thread");
	if (--thread->refs == 0) ++thread->destroyed;
}
static void dtape_task_retain(dtape_task_t* task) {
	if (task->destroyed) gone("dtape_task_retain of a destroyed duct-taped task");
	++task->refs;
}
static void dtape_task_release(dtape_task_t* task) {
	if (task->destroyed) gone("dtape_task_release of a destroyed duct-taped task");
	if (--task->refs == 0) ++task->destroyed;
}
static void dtape_semaphore_destroy(dtape_semaphore_t*) {}

namespace DarlingServer {
	class Thread;

	class Process {
	public:
		mutable std::shared_mutex _rwlock;
		dtape_task_t* _dtapeTask = nullptr;
	};

	class Server {
	public:
		static void resumeImpersonatingWaiter(Thread* thread);
	};

	class Thread : public std::enable_shared_from_this<Thread> {
	public:
		mutable std::shared_mutex _rwlock;
		dtape_thread_t* _dtapeThread = nullptr;
		bool _dead = false;
		bool _running = false;
		std::condition_variable_any _runningCondvar;
		std::shared_ptr<Thread> _impersonating = nullptr;
		dtape_thread_t* _impersonatingDtapeThread = nullptr;
		dtape_task_t* _impersonatingDtapeTask = nullptr;
		std::shared_ptr<Process> _process = nullptr;
		dtape_semaphore_t* _s2cPerformSempahore = nullptr;
		dtape_semaphore_t* _s2cReplySempahore = nullptr;
		dtape_semaphore_t* _s2cInterruptEnterSemaphore = nullptr;
		dtape_semaphore_t* _s2cInterruptExitSemaphore = nullptr;
		int resumes = 0;

		static thread_local std::shared_ptr<Thread> current;
		static std::shared_ptr<Thread> currentThread() { return current; }
		std::shared_ptr<Process> process() const { return _process; }
		template <class Lock> void _deferLocked(bool, Lock&) {}
		template <class Lock> void _undeferLocked(Lock&) {}
		void resume() { ++resumes; }

		bool impersonate(std::shared_ptr<Thread> thread);
		dtape_thread_t* impersonatingDtapeThread() const;
		dtape_task_t* impersonatingDtapeTask() const;
		std::shared_ptr<Thread> impersonatingThread() const;
		void _s2cFinishRelease();
		bool isDead() const;
	};
	thread_local std::shared_ptr<Thread> Thread::current = nullptr;
};

using DarlingServer::Thread;
using DarlingServer::Process;

#include "thread_extracted.inc"
#include "server_extracted.inc"

#define CHECK(cond) do { if (!(cond)) { fprintf(stderr, "  check failed: %s (line %d)\n", #cond, __LINE__); fflush(stderr); _exit(1); } } while (0)

// a client thread of a process: the thread holds a reference on its duct-taped thread, the process on its task
struct Client {
	dtape_thread_t dthread { 1, 0 };
	dtape_task_t dtask { 1, 0 };
	std::shared_ptr<Process> process = std::make_shared<Process>();
	std::shared_ptr<Thread> thread = std::make_shared<Thread>();
	Client() {
		process->_dtapeTask = &dtask;
		thread->_process = process;
		thread->_dtapeThread = &dthread;
	}
	// notifyDead, the S2C release, then D260's task release
	void die() {
		thread->_dead = true;
		thread->_s2cFinishRelease();
		dtape_task_release(std::exchange(process->_dtapeTask, nullptr));
	}
};

int main() {
	// H1: the client dies while a request acts for it; the request keeps a live current thread and task until it ends
	{
		Client client;
		auto kernel = std::make_shared<Thread>();
		Thread::current = kernel;
		CHECK(kernel->impersonate(client.thread));
		CHECK(Hooks_thread::dtape_hook_current_thread() == &client.dthread);
		client.die();
		CHECK(client.thread->_dtapeThread == nullptr);
		CHECK(Hooks_thread::dtape_hook_current_thread() == &client.dthread);
		CHECK(Hooks_task::dtape_hook_current_task() == &client.dtask);
		CHECK(!client.dthread.destroyed && !client.dtask.destroyed);
		CHECK(kernel->impersonate(nullptr));
		CHECK(client.dthread.destroyed == 1 && client.dtask.destroyed == 1);
		CHECK(Hooks_thread::dtape_hook_current_thread() == nullptr);
		printf("PASS H1 a request keeps its client's duct-taped thread and task past the client's death, and drops them once\n");

		// H2: a request for a thread already released runs nothing
		CHECK(!kernel->impersonate(client.thread));
		CHECK(kernel->impersonatingThread() == nullptr && !kernel->impersonatingDtapeThread() && !kernel->impersonatingDtapeTask());
		printf("PASS H2 a request for a released thread is refused\n");
		Thread::current = nullptr;
	}
	// H3: a thread that is dead but not yet released is refused too, and no reference is taken
	{
		Client client;
		auto kernel = std::make_shared<Thread>();
		client.thread->_dead = true;
		CHECK(!kernel->impersonate(client.thread));
		CHECK(client.dthread.refs == 1 && client.dtask.refs == 1);
		printf("PASS H3 a request for a dead thread not yet released is refused, with no reference kept\n");
	}
	// H4: the death resumes the request waiting as the dying thread once; a stale owner is not resumed
	{
		Client client;
		auto kernel = std::make_shared<Thread>();
		Thread::current = kernel;
		CHECK(kernel->impersonate(client.thread));
		publishImpersonatedWaitOwner(client.thread.get(), kernel);
		DarlingServer::Server::resumeImpersonatingWaiter(client.thread.get());
		DarlingServer::Server::resumeImpersonatingWaiter(client.thread.get());
		CHECK(kernel->resumes == 1);
		CHECK(kernel->impersonate(nullptr));
		Thread::current = nullptr;

		Client other;
		auto stale = std::make_shared<Thread>();
		publishImpersonatedWaitOwner(other.thread.get(), stale);
		DarlingServer::Server::resumeImpersonatingWaiter(other.thread.get());
		CHECK(stale->resumes == 0);
		{
			std::lock_guard<std::mutex> lock(impersonatedWaitMutex);
			CHECK(impersonatedWaitOwners.count(other.thread.get()) == 0);
		}
		printf("PASS H4 a death resumes the request waiting as the thread once, and never an owner that stopped acting for it\n");
	}
	printf("IMPERSONATE_HOLD PASS\n");
	return 0;
}
