// D326: the S2C call, thread death and release code of darlingserver's Thread (cut from the tree's src/thread.cpp by
// run_s2c_death_test.sh into s2c_death_extracted.inc) on a stand-in Thread class, with the tree's real dtape semaphores over
// the XNU semaphore model in s2c_death_sem_model.c. Callers are real threads; each scenario runs in its own child process,
// so a server panic (exit 70), a use after free (71), a crash or a hang (alarm) fails only that scenario.
#include <array>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <shared_mutex>
#include <stdexcept>
#include <thread>
#include <utility>
#include <vector>
#include <sys/wait.h>
#include <unistd.h>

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
bool model_wait_for_waiters(dtape_semaphore_t* semaphore, int n, int timeout_ms);
bool model_wait_for_held(int n, int timeout_ms);
void model_hold_next_wake_of_this_thread(void);
void model_hold_after_next_waking_signal_of_this_thread(void);
void model_open_gate(void);
int model_count(dtape_semaphore_t* semaphore);
void model_task_init(dtape_task_t* task);
void model_task_retain(dtape_task_t* task);
void model_task_release(dtape_task_t* task);
bool model_task_destroyed(dtape_task_t* task);
int model_task_owned(dtape_task_t* task);
}

// the duct-taped thread holds a reference on its task (dtape_thread_create: task_reference_internal); a released one is
// kept (marked) so that a later use is seen
typedef struct dtape_thread {
	dtape_task_t* task;
	bool released;
} dtape_thread_t;
// a scenario's stand-in for work another worker finishes just as dtape_thread_dying() starts on the thread
static std::function<void()> dyingHook = nullptr;
static void dtape_thread_dying(dtape_thread_t* thread) {
	if (dyingHook) {
		auto hook = std::move(dyingHook);
		dyingHook = nullptr;
		hook();
	}
	if (!thread || thread->released) {
		fprintf(stderr, "USE AFTER FREE: dtape_thread_dying on a %s duct-taped thread\n", thread ? "released" : "NULL");
		fflush(stderr);
		_exit(71);
	}
}
static void dtape_thread_release(dtape_thread_t* thread) {
	if (!thread || thread->released) {
		fprintf(stderr, "USE AFTER FREE: dtape_thread_release of a %s duct-taped thread\n", thread ? "released" : "NULL");
		fflush(stderr);
		_exit(71);
	}
	thread->released = true;
	model_task_release(thread->task);
}

#define LINUX_SIGRTMIN 34
typedef enum { dserver_callnum_s2c = 0x52cca11 } dserver_callnum_t;
typedef enum { dserver_s2c_msgnum_mmap = 1, dserver_s2c_msgnum_munmap, dserver_s2c_msgnum_mprotect, dserver_s2c_msgnum_msync } dserver_s2c_msgnum_t;
typedef struct { uint32_t call_number; dserver_s2c_msgnum_t s2c_number; } dserver_s2c_callhdr_t;
typedef struct { uint32_t call_number; dserver_s2c_msgnum_t s2c_number; } dserver_s2c_replyhdr_t;
typedef struct { dserver_s2c_callhdr_t header; uint64_t address; uint64_t length; int32_t protection; } dserver_s2c_call_mprotect_t;
typedef struct { dserver_s2c_replyhdr_t header; int return_value; int errno_result; } dserver_s2c_reply_mprotect_t;

namespace DarlingServer {
	struct Address {};
	struct Call {};

	class Message {
		std::vector<uint8_t> _data;
	public:
		Message(size_t size, size_t) : _data(size) {}
		std::vector<uint8_t>& data() { return _data; }
		void setAddress(Address) {}
		void pushDescriptor(int fd) { close(fd); }
	};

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

	class Server {
	public:
		std::atomic<int> sent { 0 };
		static Server& sharedInstance() { static Server server; return server; }
		void sendMessage(Message&&) { ++sent; }
		// D366: no thread here is impersonated, so no kernel microthread waits as one
		template <typename T> static void resumeImpersonatingWaiter(T*) {}
	};

	class Thread;
	struct Registry {
		void unregisterEntry(std::shared_ptr<Thread>) {}
	};
	static Registry& threadRegistry() { static Registry registry; return registry; }

	class Thread : public std::enable_shared_from_this<Thread> {
	public:
		mutable std::shared_mutex _rwlock;
		dtape_thread_t* _dtapeThread = nullptr;
		std::shared_ptr<Call> _activeCall = nullptr;
		bool _terminating = false;
		bool _dead = false;
		std::shared_ptr<Thread> _selfReference = nullptr;
		Address _address;
		dtape_semaphore_t* _s2cPerformSempahore = nullptr;
		dtape_semaphore_t* _s2cReplySempahore = nullptr;
		dtape_semaphore_t* _s2cInterruptEnterSemaphore = nullptr;
		dtape_semaphore_t* _s2cInterruptExitSemaphore = nullptr;
		std::optional<Message> _s2cReply = std::nullopt;
		bool _deferReplyForS2C = false;
		std::optional<Message> _deferredReply = std::nullopt;
		unsigned int _s2cAbandonedReplies = 0;
		bool _s2cSelfWait = false;
		size_t _s2cPins = 0;
		bool _s2cRetired = false;
		std::atomic<int> signalsSent { 0 };

		static thread_local std::shared_ptr<Thread> current;
		static std::shared_ptr<Thread> currentThread() { return current; }
		// a kernel microthread runs the job; here it runs at once on the calling thread
		static void kernelAsync(std::function<void()> fn) { fn(); }
		void sendSignal(int) { ++signalsSent; }
		void resume() {}

		// both trees' S2C entry points (before D326 it had no errno out-parameter)
		std::optional<Message> _s2cPerform(Message&& call, dserver_s2c_msgnum_t expectedReplyNumber, size_t expectedReplySize);
		std::optional<Message> _s2cPerform(Message&& call, dserver_s2c_msgnum_t expectedReplyNumber, size_t expectedReplySize, int& outErrno);
		std::optional<Message> _s2cPerformPinned(Message&& call, dserver_s2c_msgnum_t expectedReplyNumber, size_t expectedReplySize, int& outErrno);
		bool _s2cPin(bool evenIfDead);
		void _s2cUnpin();
		void _s2cWakeWaiters();
		void _s2cRetire();
		void _s2cFinishRelease();
		bool _s2cFailIfDead(dtape_semaphore_t* wokenFrom, bool usingInterrupt, int& outErrno);
		int _mprotect(uintptr_t address, size_t length, int protection, int& outErrno);
		void notifyDead();
		bool isDead() const;
		void _scheduleRelease();
	};
	thread_local std::shared_ptr<Thread> Thread::current = nullptr;
};

using DarlingServer::Thread;

static DarlingServer::Log s2cLog("s2c");
static DarlingServer::Log threadLog("thread");

#include "s2c_death_extracted.inc"

// ---------------------------------------------------------------------------------------------------------------------

#define CHECK(cond) do { if (!(cond)) { fprintf(stderr, "  check failed: %s (line %d)\n", #cond, __LINE__); fflush(stderr); _exit(1); } } while (0)

struct Fixture {
	dtape_task_t task;   // the process holds the first reference
	std::shared_ptr<Thread> target;

	explicit Fixture(bool kernelThread = false) {
		model_task_init(&task);
		target = std::make_shared<Thread>();
		target->_dtapeThread = new dtape_thread_t { &task, false };
		model_task_retain(&task);
		if (!kernelThread) {
			// Thread::Thread
			target->_s2cPerformSempahore = dtape_semaphore_create(&task, 1);
			target->_s2cReplySempahore = dtape_semaphore_create(&task, 0);
			target->_s2cInterruptEnterSemaphore = dtape_semaphore_create(&task, 0);
			target->_s2cInterruptExitSemaphore = dtape_semaphore_create(&task, 0);
		}
	}

	bool semaphoresGone() {
		std::shared_lock lock(target->_rwlock);
		return !target->_s2cPerformSempahore && !target->_s2cReplySempahore && !target->_s2cInterruptEnterSemaphore && !target->_s2cInterruptExitSemaphore;
	}
};

// a caller on another (microthread) thread doing mach_vm_protect on the target's task
struct Caller {
	std::atomic<bool> done { false };
	int result = 0;
	int err = 0;
	std::thread thread;

	// as: the thread the call runs on (default: another one; the target itself for a copyout into its own task)
	void start(std::shared_ptr<Thread> target, bool holdAfterWake = false, std::shared_ptr<Thread> as = nullptr) {
		thread = std::thread([this, target, holdAfterWake, as]() {
			Thread::current = as ? as : std::make_shared<Thread>();
			if (holdAfterWake) {
				model_hold_next_wake_of_this_thread();
			}
			result = target->_mprotect(0x10000, 4096, 1, err);
			done = true;
		});
	}

	bool waitDone(int ms) {
		auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
		while (!done && std::chrono::steady_clock::now() < deadline) {
			std::this_thread::sleep_for(std::chrono::milliseconds(1));
		}
		if (done && thread.joinable()) {
			thread.join();
		}
		return done;
	}
};

static void expectDeadFailure(Caller& caller, const char* what) {
	if (!caller.waitDone(10000)) {
		fprintf(stderr, "  %s: the caller still waits 10 s after the death (hang)\n", what);
		fflush(stderr);
		_exit(2);
	}
	if (caller.result != -1 || caller.err != ESRCH) {
		fprintf(stderr, "  %s: the caller returned %d errno %d, want -1 ESRCH\n", what, caller.result, caller.err);
		fflush(stderr);
		_exit(1);
	}
}

// S0: control. A live target answers: green light, reply, resume. Must pass before and after.
static void scenarioLiveCall() {
	Fixture f;
	Caller caller;
	caller.start(f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cInterruptEnterSemaphore, 1, 10000));
	CHECK(f.target->signalsSent == 1);
	dtape_semaphore_up(f.target->_s2cInterruptEnterSemaphore);   // the target's S2CPerform
	auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(10000);
	while (DarlingServer::Server::sharedInstance().sent == 0 && std::chrono::steady_clock::now() < deadline) {
		std::this_thread::sleep_for(std::chrono::milliseconds(1));
	}
	CHECK(DarlingServer::Server::sharedInstance().sent == 1);
	{
		DarlingServer::Message reply(sizeof(dserver_s2c_reply_mprotect_t), 0);
		auto body = reinterpret_cast<dserver_s2c_reply_mprotect_t*>(reply.data().data());
		body->header.s2c_number = dserver_s2c_msgnum_mprotect;
		body->return_value = 0;
		body->errno_result = 0;
		std::unique_lock lock(f.target->_rwlock);
		f.target->_s2cReply = std::move(reply);
	}
	dtape_semaphore_up(f.target->_s2cReplySempahore);   // Call::callFromMessage
	CHECK(caller.waitDone(10000));
	CHECK(caller.result == 0 && caller.err == 0);
	CHECK(model_count(f.target->_s2cInterruptExitSemaphore) == 1);   // the target may resume
	CHECK(model_count(f.target->_s2cPerformSempahore) == 1);
	CHECK(f.target->_s2cPins == 0);
}

// S1: the caller waits for the green light of a stopped target (no active call) that is then killed.
static void scenarioGreenLightWait() {
	Fixture f;
	Caller caller;
	caller.start(f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cInterruptEnterSemaphore, 1, 10000));
	f.target->notifyDead();   // no active call: the release runs at once
	expectDeadFailure(caller, "green-light wait");
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
	CHECK(model_task_owned(&f.task) == 0);
	model_task_release(&f.task);   // the process's reference
	CHECK(model_task_destroyed(&f.task));
}

// S2: the target is in a call of its own (the S2C goes out at once, its reply is deferred); it dies; the release comes
// only when that call ends (doneWorking).
static void scenarioReplyWaitLateRelease() {
	Fixture f;
	f.target->_activeCall = std::make_shared<DarlingServer::Call>();
	Caller caller;
	caller.start(f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cReplySempahore, 1, 10000));
	f.target->notifyDead();   // active call: no release yet
	expectDeadFailure(caller, "reply wait, release later");
	{
		std::unique_lock lock(f.target->_rwlock);
		f.target->_activeCall = nullptr;
		f.target->_terminating = true;
	}
	f.target->_scheduleRelease();   // doneWorking
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
}

// S3: one caller holds the target's S2C slot (green-light wait), a second waits for the slot.
static void scenarioQueuedCaller() {
	Fixture f;
	Caller first, second;
	first.start(f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cInterruptEnterSemaphore, 1, 10000));
	second.start(f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cPerformSempahore, 1, 10000));
	f.target->notifyDead();
	expectDeadFailure(first, "slot holder");
	expectDeadFailure(second, "queued caller");
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
}

// S4: the release job runs before the death's wake-up does (doneWorking queues it once _dead is set; the kernel async
// runners run jobs concurrently).
static void scenarioReleaseBeforeWake() {
	Fixture f;
	f.target->_activeCall = std::make_shared<DarlingServer::Call>();
	Caller caller;
	caller.start(f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cReplySempahore, 1, 10000));
	{
		// notifyDead's locked part, then doneWorking on another worker, before notifyDead goes on
		std::unique_lock lock(f.target->_rwlock);
		f.target->_dead = true;
		f.target->_activeCall = nullptr;
		f.target->_terminating = true;
	}
	f.target->_scheduleRelease();
	expectDeadFailure(caller, "release before the wake-up");
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
}

// S5: the woken caller has not left yet when the release runs and the process drops its task reference: the task (which
// owns the semaphores) must outlive them.
static void scenarioWokenCallerOutlivesProcess() {
	Fixture f;
	Caller caller;
	caller.start(f.target, true);
	CHECK(model_wait_for_waiters(f.target->_s2cInterruptEnterSemaphore, 1, 10000));
	f.target->notifyDead();   // wakes the caller, which is held right after its wake-up; then the release job
	if (!model_wait_for_held(1, 10000)) {
		fprintf(stderr, "  woken caller: the caller was not woken by the death (hang)\n");
		fflush(stderr);
		_exit(2);
	}
	model_task_release(&f.task);   // Process::notifyDead's release job
	model_open_gate();
	expectDeadFailure(caller, "woken caller");
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
	CHECK(model_task_destroyed(&f.task));
}

// S6: a caller that picked the thread before its death starts its call after the release.
static void scenarioCallAfterRelease() {
	Fixture f;
	f.target->notifyDead();
	Caller caller;
	caller.start(f.target);
	expectDeadFailure(caller, "call after release");
	CHECK(f.target->signalsSent == 0);
}

// S8: the dying thread's own call (a copyout into its own task) is what the death wakes; that call ends and the release
// runs (doneWorking, another worker) before notifyDead() goes on to dtape_thread_dying()
static void scenarioOwnCallEndsDuringDeath() {
	Fixture f;
	f.target->_activeCall = std::make_shared<DarlingServer::Call>();
	Caller caller;
	caller.start(f.target, false, f.target);
	CHECK(model_wait_for_waiters(f.target->_s2cReplySempahore, 1, 10000));
	std::thread doneWorking([&]() {
		if (caller.waitDone(10000)) {
			{
				std::unique_lock lock(f.target->_rwlock);
				f.target->_activeCall = nullptr;
				f.target->_terminating = true;
			}
			f.target->_scheduleRelease();
		}
		model_open_gate();
	});
	model_hold_after_next_waking_signal_of_this_thread();
	f.target->notifyDead();
	doneWorking.join();
	expectDeadFailure(caller, "own call woken by the death");
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
	CHECK(model_task_owned(&f.task) == 0);
}

// S9: the dying thread's own call ends by itself and its release runs (doneWorking, another worker) between notifyDead()
// setting _dead and its dtape_thread_dying()
static void scenarioOwnCallEndsBeforeDying() {
	Fixture f;
	f.target->_activeCall = std::make_shared<DarlingServer::Call>();
	auto target = f.target;
	dyingHook = [target]() {
		std::thread doneWorking([target]() {
			{
				std::unique_lock lock(target->_rwlock);
				target->_activeCall = nullptr;
				target->_terminating = true;
			}
			target->_scheduleRelease();
		});
		doneWorking.join();
	};
	f.target->notifyDead();
	CHECK(f.semaphoresGone());
	CHECK(f.target->_dtapeThread == nullptr);
	CHECK(model_task_owned(&f.task) == 0);
}

// S7: a kernel thread (an exiting kernel async runner) has no S2C semaphores (x86sim 1caaa5c).
static void scenarioKernelThreadDeath() {
	Fixture f(true);
	f.target->notifyDead();
	CHECK(f.target->_dtapeThread == nullptr);
}

int main() {
	struct Scenario {
		const char* name;
		void (*run)();
	} scenarios[] = {
		{ "S0 live call answered (control)", scenarioLiveCall },
		{ "S1 green-light wait, target killed", scenarioGreenLightWait },
		{ "S2 reply wait, target killed, released later", scenarioReplyWaitLateRelease },
		{ "S3 slot holder and queued caller, target killed", scenarioQueuedCaller },
		{ "S4 release job runs before the death wake-up", scenarioReleaseBeforeWake },
		{ "S5 woken caller outlives the process's task reference", scenarioWokenCallerOutlivesProcess },
		{ "S6 call on a released thread", scenarioCallAfterRelease },
		{ "S7 kernel thread death", scenarioKernelThreadDeath },
		{ "S8 the dying thread's own call ends and is released during its death", scenarioOwnCallEndsDuringDeath },
		{ "S9 the dying thread's own call ends and is released before dtape_thread_dying", scenarioOwnCallEndsBeforeDying },
	};
	int failed = 0;
	for (auto& scenario: scenarios) {
		fflush(stdout);
		pid_t pid = fork();
		if (pid == 0) {
			alarm(60);
			scenario.run();
			fflush(stderr);
			_exit(0);
		}
		int status = 0;
		waitpid(pid, &status, 0);
		const char* verdict = "PASS";
		char why[64] = "";
		if (WIFEXITED(status) && WEXITSTATUS(status) == 0) {
		} else if (WIFEXITED(status)) {
			verdict = "FAIL";
			int code = WEXITSTATUS(status);
			snprintf(why, sizeof(why), " (%s)", code == 70 ? "server panic" : code == 71 ? "use after free" : code == 2 ? "hang" : "check");
		} else if (WIFSIGNALED(status)) {
			verdict = "FAIL";
			snprintf(why, sizeof(why), " (%s)", WTERMSIG(status) == SIGALRM ? "hang, alarm" : strsignal(WTERMSIG(status)));
		}
		if (*verdict == 'F') {
			failed++;
		}
		printf("%s: %s%s\n", verdict, scenario.name, why);
	}
	if (failed) {
		printf("FAIL: %d of %zu S2C death scenarios\n", failed, sizeof(scenarios) / sizeof(scenarios[0]));
		return 1;
	}
	printf("PASS: S2C calls on a dying thread fail with ESRCH; no semaphore is destroyed under a waiter or after its task\n");
	return 0;
}
