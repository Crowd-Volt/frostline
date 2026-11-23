#include <cstdlib>
#include <cstring>
/**
 * This file is part of Darling.
 *
 * Copyright (C) 2021 Darling developers
 *
 * Darling is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * Darling is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with Darling.  If not, see <http://www.gnu.org/licenses/>.
 */

#include "darlingserver/registry.hpp"
#include <darlingserver/thread.hpp>
#include <darlingserver/process.hpp>
#include <darlingserver/call.hpp>
#include <darlingserver/server.hpp>
#include <darlingserver/logging.hpp>

/* lab 2 C32: microthread context switches without a syscall. glibc's aarch64 getcontext/setcontext save and restore the
 * signal mask with rt_sigprocmask on every switch: 5.1 of darlingserver's 15.3 syscalls per RPC (MEASURED lab 2 tp-sn-j,
 * 1.88 M in a 40 s cold launch). darlingserver never changes a thread's signal mask (it only installs handlers), so the mask
 * a context would restore is always the one the thread already has. These do what glibc's do, in glibc's ucontext layout
 * (so glibc's makecontext and __startcontext's setcontext(uc_link) keep working), minus the mask syscall; getcontext still
 * stores the thread's real mask (read once per thread) into uc_sigmask, for any glibc setcontext that restores it. */
#if defined(__aarch64__) && !DSERVER_ASAN
#include <signal.h>
#include <cstddef>
static_assert(offsetof(ucontext_t, uc_mcontext.regs) == 184 && offsetof(ucontext_t, uc_mcontext.sp) == 432 &&
	offsetof(ucontext_t, uc_mcontext.pc) == 440 && offsetof(ucontext_t, uc_mcontext.__reserved) == 464, "glibc aarch64 ucontext layout");
extern "C" int dserver_getcontext_regs(ucontext_t*) __attribute__((returns_twice));
extern "C" void dserver_setcontext(const ucontext_t*) __attribute__((noreturn));
asm(R"(
	.text
	.p2align 2
	.globl dserver_getcontext_regs
	.type dserver_getcontext_regs, %function
dserver_getcontext_regs:
	str	xzr, [x0, #184]
	stp	x18, x19, [x0, #328]
	stp	x20, x21, [x0, #344]
	stp	x22, x23, [x0, #360]
	stp	x24, x25, [x0, #376]
	stp	x26, x27, [x0, #392]
	stp	x28, x29, [x0, #408]
	str	x30, [x0, #424]
	str	x30, [x0, #440]
	mov	x2, sp
	str	x2, [x0, #432]
	add	x2, x0, #464
	movz	w3, #0x8001
	movk	w3, #0x4650, lsl #16
	str	w3, [x2]
	mov	w3, #528
	str	w3, [x2, #4]
	add	x3, x2, #144
	stp	q8, q9, [x3], #32
	stp	q10, q11, [x3], #32
	stp	q12, q13, [x3], #32
	stp	q14, q15, [x3], #32
	mrs	x4, fpsr
	str	w4, [x2, #8]
	mrs	x4, fpcr
	str	w4, [x2, #12]
	str	xzr, [x2, #528]
	mov	x0, #0
	ret
	.size dserver_getcontext_regs, .-dserver_getcontext_regs

	.p2align 2
	.globl dserver_setcontext
	.type dserver_setcontext, %function
dserver_setcontext:
	ldp	x18, x19, [x0, #328]
	ldp	x20, x21, [x0, #344]
	ldp	x22, x23, [x0, #360]
	ldp	x24, x25, [x0, #376]
	ldp	x26, x27, [x0, #392]
	ldp	x28, x29, [x0, #408]
	ldr	x30, [x0, #424]
	ldr	x2, [x0, #432]
	mov	sp, x2
	add	x2, x0, #464
	ldr	w1, [x2]
	movz	w3, #0x8001
	movk	w3, #0x4650, lsl #16
	cmp	w1, w3
	b.ne	1f
	add	x3, x2, #144
	ldp	q8, q9, [x3], #32
	ldp	q10, q11, [x3], #32
	ldp	q12, q13, [x3], #32
	ldp	q14, q15, [x3], #32
	ldr	w4, [x2, #8]
	msr	fpsr, x4
	ldr	w4, [x2, #12]
	msr	fpcr, x4
1:
	ldr	x16, [x0, #440]
	ldp	x2, x3, [x0, #200]
	ldp	x4, x5, [x0, #216]
	ldp	x6, x7, [x0, #232]
	ldp	x0, x1, [x0, #184]
	br	x16
	.size dserver_setcontext, .-dserver_setcontext
)");
static void dserver_fill_sigmask(ucontext_t* uc) {
	static thread_local bool have = false;
	static thread_local sigset_t mask;
	if (!have) { pthread_sigmask(SIG_BLOCK, nullptr, &mask); have = true; }
	uc->uc_sigmask = mask;
}
#define getcontext(uc) (dserver_fill_sigmask(uc), dserver_getcontext_regs(uc))
#define setcontext(uc) dserver_setcontext(uc)
#endif
#include <atomic>
#include <fcntl.h>
#include <mutex>
#include <unordered_map>

/* Dead-thread reap support (duct-tape task.c dtape_task_reap_dead_threads): the Linux start time
 * (stat field 22) recorded when a thread registers distinguishes it from a later thread that
 * reuses its tid. Kept beside Thread rather than in it so the class layout is unchanged. */
static std::mutex linuxStartTimesLock;
static std::unordered_map<const DarlingServer::Thread*, unsigned long long> linuxStartTimes;

static bool readLinuxStartTime(pid_t pid, pid_t tid, unsigned long long& out) {
	char path[96];
	snprintf(path, sizeof(path), "/proc/%d/task/%d/stat", pid, tid);
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	char buf[1024];
	ssize_t n = read(fd, buf, sizeof(buf) - 1);
	close(fd);
	if (n <= 0) {
		return false;
	}
	buf[n] = '\0';
	char* p = strrchr(buf, ')');
	if (!p || p[1] != ' ') {
		return false;
	}
	p += 2; // field 3 (state)
	for (int field = 3; field < 22; ++field) {
		p = strchr(p, ' ');
		if (!p) {
			return false;
		}
		++p;
	}
	out = strtoull(p, nullptr, 10);
	return true;
}

/* 0: alive on Linux (or not checkable); 1: gone from Linux and already dead to the server;
 * 2: gone from Linux but the server never saw it die. Never called under a duct-tape lock. */
extern "C" int dserver_thread_reap_state(void* thread_context) {
	auto thread = static_cast<DarlingServer::Thread*>(thread_context);
	auto process = thread->process();
	if (!process || thread->id() < 0) {
		return 0;
	}
	// lab 3 v53 L3-0301(b): only a thread the server already saw die (Checkout -> notifyDead) can be dequeued, so the Linux
	// check is needed only for those. Every task_threads() call ran it for every thread of the process (libobjc's cache
	// scan: one /proc open+read per thread per scan). The cost: a thread gone from Linux that never checked out is no
	// longer counted ("linux-dead-not-checked-out" in the reap report); it was never dequeued either way.
	// (b) Never wait for the thread's lock here (this runs for every thread on every task_threads call, inside the
	// server's microthreads; 0301's blocking isDead() is the suspect of a tts35 hang): a busy lock takes the old path.
	bool busy = false;
	if (!thread->isDeadNoWait(&busy) && !busy) {
		return 0;
	}
	unsigned long long start = 0;
	bool linuxAlive = false;
	if (readLinuxStartTime(process->id(), thread->id(), start)) {
		std::unique_lock lock(linuxStartTimesLock);
		auto it = linuxStartTimes.find(thread);
		linuxAlive = it == linuxStartTimes.end() || it->second == start;
	}
	if (linuxAlive) {
		return 0;
	}
	return thread->isDead() ? 1 : 2;
}

extern "C" void dserver_thread_reap_report(unsigned int scanned, unsigned int dequeued, unsigned int unchecked) {
	static DarlingServer::Log reapLog("reap");
	static std::atomic<unsigned long long> passes{0}, totalDequeued{0}, totalUnchecked{0};
	auto pass = ++passes;
	auto dq = (totalDequeued += dequeued);
	auto uc = (totalUnchecked += unchecked);
	if (pass <= 20 || (pass & 255) == 0) {
		reapLog.error() << "dead-thread reap pass " << pass << ": scanned " << scanned << ", dequeued " << dequeued << ", linux-dead-not-checked-out " << unchecked << " (totals " << dq << "/" << uc << ")" << reapLog.endLog;
	}
}
#include <filesystem>
#include <fstream>

#include <sys/mman.h>
#include <signal.h>

#include <darlingserver/duct-tape.h>
#include <atomic>
#include <mutex>
#include <unordered_map>

#include <sys/syscall.h>

#if DSERVER_ASAN
	#include <sanitizer/asan_interface.h>
#endif

#include <rtsig.h>

#include <assert.h>

#include <limits>
#include <sys/ptrace.h>
#include <sys/user.h>
#include <sys/wait.h>
#include <vector>
#if defined(__aarch64__)
#include <sys/uio.h>
#include <elf.h>

/* lab 3 0220: which of two replies belongs to an interrupted call. A reply's header carries its call number; on a collision
 * the reply matching the frame's interrupted call is kept and the other dropped (logged), instead of throwing (an uncaught
 * throw terminated darlingserver, and every RPC of every process then failed with -111). */
static bool lab3ReplyMatchesCall(DarlingServer::Message& reply, const std::shared_ptr<DarlingServer::Call>& call) {
	if (!call || reply.data().size() < sizeof(dserver_rpc_replyhdr_t)) {
		return false;
	}
	auto header = reinterpret_cast<const dserver_rpc_replyhdr_t*>(reply.data().data());
	return static_cast<unsigned int>(header->number) == static_cast<unsigned int>(call->number());
}

static unsigned int lab3ReplyNumber(DarlingServer::Message& reply) {
	return reply.data().size() < sizeof(dserver_rpc_replyhdr_t) ? 0u : static_cast<unsigned int>(reinterpret_cast<const dserver_rpc_replyhdr_t*>(reply.data().data())->number);
}
#endif

// 64KiB should be enough for us
#define THREAD_STACK_SIZE (64 * 1024ULL)
#define USE_THREAD_GUARD_PAGES 1
#define IDLE_THREAD_STACK_COUNT 8

static thread_local std::shared_ptr<DarlingServer::Thread> currentThreadVar = nullptr;
static thread_local bool returningToThreadTop = false;
static thread_local ucontext_t backToThreadTopContext;
static thread_local libsimple_lock_t* unlockMeWhenSuspending = nullptr;
static thread_local std::function<void()> currentContinuation = nullptr;

/**
 * Our microthreads use cooperative multitasking, so we don't really use interrupts per-se.
 * Rather, this is an indication to our cooperative scheduler that the microthread is doing something and
 * expects to continue to have control of the executing thread. If it calls a function/method that
 * would cause it to relinquish control of the thread, this should be considered an error.
 *
 * This is primarily of use for debugging duct-tape code and ensuring certain assumptions made in the duct-tape code hold true.
 */
static thread_local uint64_t interruptDisableCount = 0;

#if DSERVER_ASAN
	static thread_local void* asanOldFakeStack = nullptr;
	static thread_local const void* asanOldStackBottom = nullptr;
	static thread_local size_t asanOldStackSize = 0;
#endif

static DarlingServer::Log threadLog("thread");

/*
 * Lost microthread wakeup (Frostline 0012).
 *
 * duct-tape's thread_block_parameter() checks TH_WAIT under the XNU thread lock, drops that lock and only then
 * suspends the microthread through the thread_suspend hook. A waker running on another native thread can run in
 * that gap; the S2C reply handler is one (epoll thread: Call::callFromMessage -> dtape_semaphore_up ->
 * thread_unblock -> resume()). resume() used to find `_suspended == false` and return, so the wakeup was dropped
 * and the microthread slept for good once it suspended (render-watchdog freeze g89: CA's server thread stranded
 * in a darlingserver receive after an S2C round trip whose reply it had already sent).
 *
 * thread_block_parameter() now opens a wait window for the microthread that is about to suspend
 * (dserver_thread_wait_window_enter(), server.cpp, called under the XNU thread lock). A resume() that finds the
 * thread inside its window marks it woken; the next suspend() closes the window and, if it was woken, returns at
 * once. That is exactly what the resume() would have caused had it arrived just after the suspension.
 * The window state is kept beside Thread rather than in it, so the class layout is unchanged.
 */
namespace {
	enum : uint8_t {
		waitWindowOpen = 1,
		waitWindowWoken = 2,
	};
	std::mutex waitWindowLock;
	std::unordered_map<const DarlingServer::Thread*, uint8_t> waitWindows;
};

void dserverThreadWaitWindowOpen(const DarlingServer::Thread* thread) {
	std::lock_guard guard(waitWindowLock);
	waitWindows[thread] = waitWindowOpen;
};

/* lab 3 0227: a wait window opened by a waiter that then found it need not sleep (its condition already held) */
void dserverThreadWaitWindowCancel(const DarlingServer::Thread* thread) {
	std::lock_guard guard(waitWindowLock);
	waitWindows.erase(thread);
};

// caller holds `thread->_rwlock` (shared is enough: suspend() closes the window under the exclusive lock)
static bool waitWindowWakeLocked(const DarlingServer::Thread* thread) {
	std::lock_guard guard(waitWindowLock);
	auto it = waitWindows.find(thread);
	if (it == waitWindows.end()) {
		return false;
	}
	it->second = waitWindowWoken;
	return true;
};

// caller holds `thread->_rwlock` exclusively; returns whether the window was woken
static bool waitWindowCloseLocked(const DarlingServer::Thread* thread) {
	std::lock_guard guard(waitWindowLock);
	auto it = waitWindows.find(thread);
	if (it == waitWindows.end()) {
		return false;
	}
	bool woken = it->second == waitWindowWoken;
	waitWindows.erase(it);
	return woken;
};

DarlingServer::StackPool DarlingServer::Thread::stackPool(IDLE_THREAD_STACK_COUNT, THREAD_STACK_SIZE, USE_THREAD_GUARD_PAGES);

DarlingServer::Thread::Thread(std::shared_ptr<Process> process, NSID nsid, void* stackHint):
	_nstid(nsid),
	_process(process)
{
	_tid = -1;

	for (const auto& entry: std::filesystem::directory_iterator("/proc/" + std::to_string(process->id()) + "/task")) {
		std::ifstream statusFile(entry.path() / "status");
		std::string line;

		while (std::getline(statusFile, line)) {
			if (line.substr(0, sizeof("NSpid") - 1) == "NSpid") {
				auto pos = line.find_last_of('\t');
				std::string id;

				if (pos != line.npos) {
					id = line.substr(pos + 1);
				}

				if (id.empty()) {
					throw std::runtime_error("Failed to parse thread ID");
				}

				if (std::stoi(id) != _nstid) {
					continue;
				}

				_tid = std::stoi(entry.path().filename().string());

				break;
			}
		}
	}

	// if we can't determine the thread id from procfs, try some other more costly methods.
	if (_tid == -1) {
		std::vector<pid_t> ids;
		auto& registry = threadRegistry();
		for (const auto& entry: std::filesystem::directory_iterator("/proc/" + std::to_string(process->id()) + "/task")) {
			pid_t currentId = std::stoi(entry.path().filename().string());
			// Skip threads that are already registered, as we're sure they're not the ones we want.
			if (registry.lookupEntryByID(currentId).has_value()) {
				continue;
			}
			ids.push_back(currentId);
		}

		// we're sure this is the thread we want as this is the only unregistered thread.
		if (ids.size() == 1) {
			_tid = ids[0];
		} else if (stackHint != nullptr) {
			pid_t chosenId = -1;
			intptr_t nearest = std::numeric_limits<intptr_t>::max();

			for (auto id : ids) {
				if (ptrace(PTRACE_ATTACH, id, 0, 0) == -1) {
					continue;
				}

				int status;
				int waitStatus = waitpid(id, &status, 0);

				if (waitStatus < 0) {
					continue;
				}

#if defined(__aarch64__)
				struct user_regs_struct regs;
				struct iovec iov = { &regs, sizeof(regs) };
				if (ptrace(PTRACE_GETREGSET, id, (void*)NT_PRSTATUS, &iov) == -1) {
					continue;
				}
				intptr_t stackDiff = (intptr_t)stackHint - (intptr_t)regs.sp;
				if (stackDiff >= 0 && stackDiff < nearest) {
#elif defined(__x86_64__)
				struct user_regs_struct regs;
				if (ptrace(PTRACE_GETREGS, id, 0, &regs) == -1) {
					continue;
				}
				intptr_t stackDiff = (intptr_t)stackHint - (intptr_t)regs.rsp;
				if (stackDiff >= 0 && stackDiff < nearest) {
#else
	#error Unsupported architecture
				if (true) {
#endif
					chosenId = id;
					nearest = stackDiff;
				}

				// this is critical: we're tracing a process but cannot detach from it, and it'll not run normally.
				if (ptrace(PTRACE_DETACH, id, 0, 0) == -1) {
					throw std::system_error(errno, std::generic_category(), "Failed to detach from process.");
				}
			}

			_tid = chosenId;
		}
	}

	if (_tid == -1) {
		throw std::system_error(ESRCH, std::generic_category(), "Failed to find thread ID within darlingserver's namespace");
	}

	// NOTE: it's okay to use raw `this` without a shared pointer because the duct-taped thread will always live for less time than this Thread instance
	_dtapeThread = dtape_thread_create(process->_dtapeTask, _nstid, this);
	_s2cPerformSempahore = dtape_semaphore_create(process->_dtapeTask, 1);
	_s2cReplySempahore = dtape_semaphore_create(process->_dtapeTask, 0);
	_s2cInterruptEnterSemaphore = dtape_semaphore_create(process->_dtapeTask, 0);
	_s2cInterruptExitSemaphore = dtape_semaphore_create(process->_dtapeTask, 0);

	threadLog.info() << "New thread created with ID " << _tid << " and NSID " << _nstid << " for process with ID " << (process ? process->id() : -1) << " and NSID " << (process ? process->nsid() : -1);

	unsigned long long start = 0;
	if (process && readLinuxStartTime(process->id(), _tid, start)) {
		std::unique_lock lock(linuxStartTimesLock);
		linuxStartTimes[this] = start;
	}
};

DarlingServer::Thread::Thread(KernelThreadConstructorTag tag):
	_tid(-1),
	_process(Process::kernelProcess())
{
	static uint64_t kernelThreadIDCounter = DTAPE_KERNEL_THREAD_ID_THRESHOLD;
	static std::mutex kernelThreadIDCounterLock;

	std::unique_lock idLock(kernelThreadIDCounterLock);
	_nstid = kernelThreadIDCounter++;
	if (kernelThreadIDCounter == 0) {
		kernelThreadIDCounter = DTAPE_KERNEL_THREAD_ID_THRESHOLD;
	}
	idLock.unlock();

	_dtapeThread = dtape_thread_create(Process::kernelProcess()->_dtapeTask, _nstid, this);
};

void DarlingServer::Thread::registerWithProcess() {
	std::unique_lock lock(_process->_rwlock);
	_process->_threads[_nstid] = shared_from_this();
};

DarlingServer::Thread::~Thread() noexcept(false) {
	threadLog.info() << *this << ": thread being destroyed" << threadLog.endLog;

	{
		std::unique_lock lock(linuxStartTimesLock);
		linuxStartTimes.erase(this);
	}

	{
		std::lock_guard guard(waitWindowLock);
		waitWindows.erase(this);
	}

	if (_stack.isValid()) {
		stackPool.free(_stack);
	}

	if (!_process) {
		return;
	}

	std::unique_lock lock(_process->_rwlock);
	auto it = _process->_threads.begin();
	while (it != _process->_threads.end()) {
		if (it->first == _nstid) {
			break;
		}
		++it;
	}
	if (it == _process->_threads.end()) {
		throw std::runtime_error("Thread was not registered with Process");
	}
	_process->_threads.erase(it);

	if (_process->_threads.empty()) {
		// if this was the last thread in the process, it has died, so unregister it.
		// this should already be handled by the process' pidfd monitor, but just in case, we also handle it here.
		lock.unlock();
		_process->notifyDead();
	}
};

DarlingServer::Thread::ID DarlingServer::Thread::id() const {
	return _tid;
};

DarlingServer::Thread::NSID DarlingServer::Thread::nsid() const {
	return _nstid;
};

DarlingServer::EternalID DarlingServer::Thread::eternalID() const {
	return _eid;
};

void DarlingServer::Thread::_setEternalID(EternalID eid) {
	_eid = eid;
};

std::shared_ptr<DarlingServer::Process> DarlingServer::Thread::process() const {
	return _process;
};

std::shared_ptr<DarlingServer::Call> DarlingServer::Thread::pendingCall() const {
	std::shared_lock lock(_rwlock);
	return _pendingCall;
};

#include <stdio.h>
#include <queue>
#include <cerrno>
#include <cstdlib>

/* lab 3 0228: counters for the S2C interrupt hold and the microthread run guard (first lines only, then every 1000th) */
static std::atomic<unsigned long> lab3Counts[5];
static const char* const lab3CountNames[5] = {"s2c-interrupt-held", "held-reply", "spurious-run-skipped", "dropped-run-rescheduled", "dropped-run"};
static void lab3Count(int which, int tid) {
	unsigned long n = ++lab3Counts[which];
	if (n <= 20 || n % 1000 == 0) {
		dprintf(2, "darlingserver: lab3-0228 %s n=%lu tid=%d\n", lab3CountNames[which], n, tid);
	}
}

/* lab 3 0228: hold an interrupt_enter while the active call waits for its own S2C reply (a copyout into the client). XNU never
 * aborts a copyout for a signal or a suspension; the client answers the S2C call from its interrupt_enter wait (0228 client
 * side), the call completes, and doneWorking schedules the interrupt as any other deferred one. Caller holds _rwlock. */
void DarlingServer::Thread::_lab3DeferInterruptLocked(std::shared_ptr<Call> interrupt) {
	std::queue<std::shared_ptr<Call>> ordered;   // it arrived before any interrupt already queued
	ordered.push(interrupt);
	while (!_pendingInterrupts.empty()) {
		ordered.push(_pendingInterrupts.front());
		_pendingInterrupts.pop();
	}
	_pendingInterrupts.swap(ordered);
	_lab3InterruptDeferred = true;
	lab3Count(0, (int)_tid);
};

/* lab 3 0228: the client has sent an interrupt_enter that is not yet being processed: it is held during an S2C copyout,
 * or queued behind the call that was pending when it arrived (setPendingCall), until doneWorking schedules it. The client
 * is in its signal handler, waiting for interrupt_enter's reply. Caller holds _rwlock. */
bool DarlingServer::Thread::_lab3InterruptQueuedLocked() const {
	return _lab3InterruptDeferred || (!_pendingInterrupts.empty() && _pendingInterrupts.front() && _pendingInterrupts.front()->number() == Call::Number::InterruptEnter);
};

bool DarlingServer::Thread::setPendingCall(std::shared_ptr<Call> newPendingCall) {
	std::unique_lock lock(_rwlock);
	if (newPendingCall && newPendingCall->number() == Call::Number::InterruptEnter && _s2cSelfWait && !_pendingCall) {
		_lab3DeferInterruptLocked(newPendingCall);
		return false;
	}
	if (newPendingCall && _pendingCall) {
		if (newPendingCall->number() == Call::Number::InterruptEnter) {
			// InterruptEnter calls can occur after we receive a call but before we start processing it,
			// so we need to handle this case gracefully. we do so by saving the interrupt and scheduling
			// it to be processed once the pending call becomes active and suspends or exits.
			_pendingInterrupts.push(newPendingCall);
			return true;
		} else {
			throw std::runtime_error("Thread's pending call overwritten while active");
		}
	}
	_pendingCall = newPendingCall;
	return true;
};

std::shared_ptr<DarlingServer::Call> DarlingServer::Thread::activeCall() const {
	std::shared_lock lock(_rwlock);
	return _activeCall;
};

void DarlingServer::Thread::makePendingCallActive() {
	std::unique_lock lock(_rwlock);
	_activeCall = _pendingCall;
	_pendingCall = nullptr;
};

void DarlingServer::Thread::_deactivateCallLocked(std::shared_ptr<Call> expectedCall) {
	if ((_interruptedForSignal ? _interrupts.top().interruptedCall : _activeCall).get() != expectedCall.get()) {
		throw std::runtime_error("Upon deactivating the active call found active/interrupted call != expected call");
	}
	(_interruptedForSignal ? _interrupts.top().interruptedCall : _activeCall) = nullptr;
};

void DarlingServer::Thread::deactivateCall(std::shared_ptr<Call> expectedCall) {
	std::unique_lock lock(_rwlock);
	_deactivateCallLocked(expectedCall);
};

DarlingServer::Address DarlingServer::Thread::address() const {
	std::shared_lock lock(_rwlock);
	return _address;
};

void DarlingServer::Thread::setAddress(Address address) {
	std::unique_lock lock(_rwlock);
	_address = address;
};

void DarlingServer::Thread::setThreadHandles(uintptr_t pthreadHandle, uintptr_t dispatchQueueAddress) {
	dtape_thread_set_handles(_dtapeThread, pthreadHandle, dispatchQueueAddress);
};

bool DarlingServer::Thread::waitingForReply() const {
	std::shared_lock lock(_rwlock);
	return !!_activeCall;
};

/*
 * IMPORTANT
 * ===
 *
 * The way that microthread handling/switching is done here is... not pretty, to say the least.
 * The problem is that, in order to use XNU's Mach IPC code, we need a way to interrupt execution of a "thread" and then resume from the same point.
 * Actual threads are too heavyweight, so instead we use our own form of microthreads with cooperative multitasking.
 * Using actual threads for each managed thread would be much simpler and far less hacky, but far more resource-intensive.
 */

static const auto microthreadLog = DarlingServer::Log("microthread");

// this runs in the context of the microthread (i.e. with the microthread's stack active)
void DarlingServer::Thread::microthreadWorker() {
#if DSERVER_ASAN
	__sanitizer_finish_switch_fiber(asanOldFakeStack, &asanOldStackBottom, &asanOldStackSize);
	asanOldFakeStack = nullptr;
#endif

	currentContinuation = nullptr;
	currentThreadVar->makePendingCallActive();
	{
		/* lab 3 v46 L3-0267: an exception from one call's processing used to escape the microthread and terminate
		 * darlingserver (std::terminate), taking every client of the session down. A std::system_error here means the
		 * call failed on its client (dead process, unreadable memory, a failed host call): log it, fail that one call
		 * with the error if it is still waiting for its reply, and carry on.
		 *
		 * lab 3 v52 L3-0294: NO local here may own anything. processCall() rarely returns: every XNU trap leaves through
		 * syscallReturn()'s setcontext, and a call that suspends with a continuation has this stack discarded, so a
		 * destructor of a local in this frame never runs. v46 held a std::shared_ptr<Call> copy of _activeCall here:
		 * every Mach/BSD trap call leaked one reference, so every trap's Call (with its request Message) and, through
		 * its weak_ptr, its Thread's make_shared block stayed allocated forever (lab 4 t43: ~2,000 Calls and 73 Thread
		 * blocks per app, +1.24 MB per --app-only cycle). Only plain values live in this frame now; the catch block
		 * (which does return here normally) takes its own reference from the thread, under the lock. */
		Call* const callRaw = currentThreadVar->_activeCall.get();
		const Call::Number callNumber = callRaw->number();
		try {
			callRaw->processCall();
		} catch (const std::system_error& e) {
			auto self = currentThreadVar;
			std::shared_ptr<Call> call;
			{
				std::shared_lock lock(self->_rwlock);
				auto& pending = (self->_interruptedForSignal && !self->_interrupts.empty()) ? self->_interrupts.top().interruptedCall : self->_activeCall;
				if (pending.get() == callRaw) {
					call = pending;   // still waiting for its reply: the thread's reference keeps it alive
				}
			}
			dprintf(2, "darlingserver: lab3-v46 call-failed tid=%d call=%s errno=%d (%s) replied=%d\n", (int)self->id(),
				Call::callNumberToString(callNumber), e.code().value(), e.what(), call ? 1 : 0);
			if (call) {
				self->pushCallReply(call, call->lab3FailureReply(-e.code().value()));
			}
		} catch (const std::exception& e) {
			/* lab 3 v82 (D187, review 4.35 F1): any other exception from one call's processing (a malformed request, a
			 * call that cannot send a basic reply, an allocation failure, an out-of-range value) escaped the microthread and
			 * terminated darlingserver for every process of the device. It now fails only that call, as above, with -EFAULT.
			 * DARLINGSERVER_STRICT=1 rethrows (debugging). */
			static int strict = -1;
			if (strict < 0) {
				const char* s = getenv("DARLINGSERVER_STRICT");
				strict = s && s[0] == '1';
			}
			if (strict) {
				throw;
			}
			auto self = currentThreadVar;
			std::shared_ptr<Call> call;
			{
				std::shared_lock lock(self->_rwlock);
				auto& pending = (self->_interruptedForSignal && !self->_interrupts.empty()) ? self->_interrupts.top().interruptedCall : self->_activeCall;
				if (pending.get() == callRaw) {
					call = pending;
				}
			}
			static unsigned d187n;
			unsigned n = ++d187n;
			if (n <= 16 || !(n & (n - 1))) {
				dprintf(2, "darlingserver: d187-call-threw tid=%d call=%s what=%.160s replied=%d n=%u\n", (int)self->id(),
					Call::callNumberToString(callNumber), e.what(), call ? 1 : 0, n);
			}
			if (call) {
				self->pushCallReply(call, call->lab3FailureReply(-EFAULT));
			}
		}
	}

	/* verdict21: a call that kills its own thread (Checkout: notifyDead, then Call::_thread.reset() so the reply goes
	 * directly through the server) never deactivates itself on that thread. The dead thread kept `_activeCall`, so
	 * doneWorking's `_dead && !_activeCall` never held, _scheduleRelease() never ran, and every checked-out client
	 * thread kept its Thread, duct-taped XNU thread and Checkout call (with its request Message) for the life of the
	 * server: soak run 157 constructed 4,272 client threads in 5 min, checked out 4,246 and disposed 0, and
	 * darlingserver's heap grew ~8 MB/min. Nothing replies to a dead thread any more, so retire its finished call here.
	 * Live threads are untouched: their replies deactivate their calls as before. */
	{
		auto self = currentThreadVar;
		std::unique_lock lock(self->_rwlock);
		if (self->_dead && self->_activeCall && !self->_interruptedForSignal) {
			self->_activeCall = nullptr;
		}
	}

	if (currentThreadVar->_handlingInterruptedCall) {
		currentThreadVar->_didSyscallReturnDuringInterrupt = true;
#if DSERVER_ASAN
		__sanitizer_start_switch_fiber(NULL, currentThreadVar->_stack.base, currentThreadVar->_stack.size);
#endif
		setcontext(&currentThreadVar->_syscallReturnHereDuringInterrupt);
	} else {
#if DSERVER_ASAN
		// we're exiting normally, so we might not re-enter this microthread; tell ASAN to drop the fake stack
		__sanitizer_start_switch_fiber(NULL, asanOldStackBottom, asanOldStackSize);
#endif

		setcontext(&backToThreadTopContext);
	}
	__builtin_unreachable();
};

void DarlingServer::Thread::microthreadContinuation() {
#if DSERVER_ASAN
	__sanitizer_finish_switch_fiber(asanOldFakeStack, &asanOldStackBottom, &asanOldStackSize);
	asanOldFakeStack = nullptr;
#endif

	currentContinuation = currentThreadVar->_continuationCallback;
	// FIXME: we probably should never see `currentContinuation == nullptr`
	if (currentContinuation) {
		currentThreadVar->_continuationCallback = nullptr;
		currentContinuation();
		currentContinuation = nullptr;
	}

	if (currentThreadVar->_handlingInterruptedCall) {
		currentThreadVar->_didSyscallReturnDuringInterrupt = true;
#if DSERVER_ASAN
		__sanitizer_start_switch_fiber(NULL, currentThreadVar->_stack.base, currentThreadVar->_stack.size);
#endif
		setcontext(&currentThreadVar->_syscallReturnHereDuringInterrupt);
	} else {
#if DSERVER_ASAN
		// see microthreadWorker()
		__sanitizer_start_switch_fiber(NULL, asanOldStackBottom, asanOldStackSize);
#endif
		setcontext(&backToThreadTopContext);
	}
	__builtin_unreachable();
};

void DarlingServer::Thread::doWork() {
	// NOTE: this method MUST NOT use any local variables that require destructors.
	//       this method is actually major UB because the compiler is free to do whatever it likes with the stack,
	//       but we know what reasonable compilers (i.e. GCC and Clang) do with it and we're specifically targeting Clang, so it's okay for us.

	_rwlock.lock();

	if (_deferralState != DeferralState::NotDeferred) {
		microthreadLog.debug() << _tid << "(" << _nstid << "): execution was deferred" << microthreadLog.endLog;
		_deferralState = DeferralState::DeferredPending;
		_rwlock.unlock();
		return;
	}

	if (_running) {
		// this is probably an error
		microthreadLog.warning() << _tid << "(" << _nstid << "): attempt to re-run already running microthread on another thread" << microthreadLog.endLog;
		// lab 3 0228: not an error: a wakeup (resume()) or a call arriving between a suspend() and doneWorking lands here, and
		// was lost (the call slept until something else woke the thread). doneWorking runs us again once.
		_lab3DroppedRun = true;
		lab3Count(4, (int)_tid);
		_rwlock.unlock();
		return;
	}

	if (_terminating) {
		goto doneWorking;
	}

	if (_dead && !_activeCall) {
		// should be impossible, since this should be handled in `notifyDead`, but just in case
		_terminating = true;
		goto doneWorking;
	}

	// lab 3 0228: an interrupt_enter that arrived while the call was still running, before it began waiting for its own S2C
	// reply, is held like one arriving during that wait (setPendingCall)
	if (!_pendingCallOverride && _pendingCall && _pendingCall->number() == Call::Number::InterruptEnter && _suspended && _s2cSelfWait) {
		_lab3DeferInterruptLocked(_pendingCall);
		_pendingCall = nullptr;
	}
	// lab 3 0228: resume a call parked in thread_block_parameter() only if something woke it. A run with nothing pending and
	// the wait still unsatisfied (a held interrupt's run, a rescheduled dropped run, a second scheduling of one wakeup) used
	// to resume it anyway: the wait returned THREAD_WAITING ("semaphore_block" panic, or a semaphore taken without a signal).
	// Checked before dtape_thread_entering(), which clears TH_WAIT.
	//
	// D229 (lab 3 v131): with a pending call override too. An interrupt_enter that finds the interrupted call's wait already
	// satisfied (a sender woken by the receiver's dequeue, D136/D146 keep that result) resumes the call on its saved stack
	// with _pendingCallOverride set. The call can go on into a new wait before it returns (the receive half of the same
	// mach_msg trap). The run that the satisfied wait's thread_unblock scheduled is still queued; it used to pass here because
	// of the override and resumed the new, unsatisfied receive: its continuation read THREAD_WAITING and darlingserver
	// panicked ("ipc_mqueue_receive_results: strange wait_result", iSH, lab 2 4/1874 launches, lab 3 v131 1/32). A run
	// with no pending call never has anything else to do, override or not.
	if (_suspended && !_pendingCall && _dtapeThread && dtape_thread_block_wait_unsatisfied(_dtapeThread)) {
		lab3Count(2, (int)_tid);
		if (_pendingCallOverride) {
			static unsigned long d229 = 0;
			unsigned long n = __atomic_add_fetch(&d229, 1, __ATOMIC_RELAXED);
			if (n <= 64 || !(n & (n - 1)))
				dprintf(2, "darlingserver: d229-stale-run-kept-waiting n=%lu tid=%d (a run under a pending call override found its wait unsatisfied)\n", n, (int)_tid);
		}
		_rwlock.unlock();
		return;
	}
	if (_dtapeThread) {
		dtape_thread_block_wait_done(_dtapeThread);
	}

	_running = true;
	currentThreadVar = shared_from_this();
	dtape_thread_entering(_dtapeThread);

	returningToThreadTop = false;
	_rwlock.unlock();

	_runningCondvar.notify_all();

	getcontext(&backToThreadTopContext);

	if (returningToThreadTop) {
		// someone jumped back to the top of the microthread
		// (that means either the microthread has been suspended or it has finished)

#if DSERVER_ASAN
		__sanitizer_finish_switch_fiber(asanOldFakeStack, &asanOldStackBottom, &asanOldStackSize);
		asanOldFakeStack = nullptr;
#endif

		_rwlock.lock();

		if (!_suspended || _continuationCallback) {
			// we discard the old stack when either:
			//   * we exit normally (i.e. without suspending); this includes syscall returns.
			//   * or when we suspend with a continuation callback.
			stackPool.free(_stack);
		}

		//microthreadLog.debug() << _tid << "(" << _nstid << "): microthread returned to top" << microthreadLog.endLog;
		goto doneWorking;
	} else {
		returningToThreadTop = true;

		_rwlock.lock();

		if (!_pendingCallOverride && _pendingCall && _pendingCall->number() == Call::Number::InterruptEnter) {
			_interrupts.emplace();
			_interrupts.top().savedStack = _stack;
			_stack = StackPool::Stack();
			_interruptedContinuation = _continuationCallback;
			_continuationCallback = nullptr;
			_interrupts.top().interruptedCall = _activeCall;
			_activeCall = nullptr;
		}

		if (_continuationCallback && _pendingCall) {
			// we can only have one of the two
			throw std::runtime_error("Thread has both a pending call and a pending continuation");
		}

		if (_suspended && (_pendingCallOverride || !_pendingCall)) {
			if (_pendingCallOverride) {
				microthreadLog.info() << _tid << "(" << _nstid << "): thread was suspended with a pending call override and is now resuming with a pending call" << microthreadLog.endLog;
			}
			// we were in the middle of processing a call and we need to resume now
			_suspended = false;
			_resumeContext.uc_link = &backToThreadTopContext;
			_rwlock.unlock();

			if (_continuationCallback) {
				// for continuations, we discard the old stack and start with a new one
				assert(!_stack.isValid());
				stackPool.allocate(_stack);

				// we also ahve to set up the resume context properly with the new stack
				_resumeContext.uc_stack.ss_sp = _stack.base;
				_resumeContext.uc_stack.ss_size = _stack.size;
				_resumeContext.uc_stack.ss_flags = 0;
				_resumeContext.uc_link = &backToThreadTopContext;
				makecontext(&_resumeContext, microthreadContinuation, 0);
			} else {
				// otherwise, we expect to have a valid stack to continue where we left off
				assert(_stack.isValid());
			}

#if DSERVER_ASAN
			__sanitizer_start_switch_fiber(&asanOldFakeStack, _stack.base, _stack.size);
#endif

			setcontext(&_resumeContext);
		} else {
			if (!_pendingCall) {
				// if we don't actually have a pending call, we have nothing to do
				goto doneWorking;
			}
			_suspended = false;
			_rwlock.unlock();

			// we might've had a valid stack if we're overwriting a previous suspension, so handle that.
			if (_stack.isValid()) {
				stackPool.free(_stack);
			}

			stackPool.allocate(_stack);

			ucontext_t newContext;
			getcontext(&newContext);
			newContext.uc_stack.ss_sp = _stack.base;
			newContext.uc_stack.ss_size = _stack.size;
			newContext.uc_stack.ss_flags = 0;
			newContext.uc_link = &backToThreadTopContext;
			makecontext(&newContext, microthreadWorker, 0);

#if DSERVER_ASAN
			__sanitizer_start_switch_fiber(&asanOldFakeStack, _stack.base, _stack.size);
#endif

			setcontext(&newContext);
		}

		// inform the compiler that it shouldn't do anything that would live past the setcontext calls
		__builtin_unreachable();
	}

doneWorking:
	// we must be holding `_rwlock` when we get here
	if (_running) {
		dtape_thread_exiting(_dtapeThread);
		currentThreadVar = nullptr;
		_running = false;
	}
	bool canRelease = false;
	if (_dead) {
		threadLog.debug() << *this << ": dead thread returning. active call? " << (!!_activeCall ? "true" : "false") << " terminating? " << (_terminating ? "true" : "false") << threadLog.endLog;
	}
	if (_dead && !_activeCall && !_terminating) {
		// this is the case when `notifyDead` notified us we were dead
		// but we had an active call and had to finish it first
		_terminating = true;
		canRelease = true;
	}
	if (_terminating && !_dead) {
		// this will not destroy our thread immediately;
		// the worker thread invoker still holds a reference on us
		_rwlock.unlock();
		notifyDead();
	} else {
		// if we have any pending interrupts, schedule them to be processed now
		// (we've just finished or suspended a call, so now's the time to handle interrupts)
		bool lab3Scheduled = false;
		if (!_terminating && !_dead && !_pendingInterrupts.empty() && !_s2cSelfWait) {   /* lab 3 0228: not during an S2C copyout */
			if (_pendingCall) {
				throw std::runtime_error("Need to schedule interrupt for processing, but thread has pending call");
			}

			_pendingCall = _pendingInterrupts.front();
			_pendingInterrupts.pop();

			Server::sharedInstance().scheduleThread(shared_from_this());
			lab3Scheduled = true;
		}
		// lab 3 0228: run once more for a run dropped while we were running (see the top of doWork)
		if (_lab3DroppedRun && !_terminating && !_dead) {
			_lab3DroppedRun = false;
			if (!lab3Scheduled) {
				lab3Count(3, (int)_tid);
				Server::sharedInstance().scheduleThread(shared_from_this());
			}
		}

		_rwlock.unlock();
	}
	if (unlockMeWhenSuspending) {
		libsimple_lock_unlock(unlockMeWhenSuspending);
		unlockMeWhenSuspending = nullptr;
	}
	_runningCondvar.notify_all();
	if (canRelease) {
		_scheduleRelease();
	}
	return;
};

void DarlingServer::Thread::suspend(std::function<void()> continuationCallback, libsimple_lock_t* unlockMe) {
	if (this != currentThreadVar.get()) {
		throw std::runtime_error("Attempt to suspend thread other than current thread");
	}

	if (interruptDisableCount > 0) {
		throw std::runtime_error("Attempt to suspend thread while interrupts disabled");
	}

	_rwlock.lock();
	if (waitWindowCloseLocked(this)) {
		// woken between thread_block_parameter()'s TH_WAIT check and here (see waitWindows): don't sleep
		_rwlock.unlock();
		if (unlockMe) {
			libsimple_lock_unlock(unlockMe);
		}
		return;
	}
	_suspended = true;
	_rwlock.unlock();

	unlockMeWhenSuspending = unlockMe;

	getcontext(&_resumeContext);

	_rwlock.lock();
	if (_suspended) {
		if (continuationCallback) {
			// when suspendeding with a continuation, the current continuation and call are discarded (since they can no longer be safely returned to)
			currentContinuation = nullptr;

			_continuationCallback = continuationCallback;
		}
		// jump back to the top of the microthread
		_rwlock.unlock();

#if DSERVER_ASAN
		// if we have a continuation, we don't expect to come back here
		__sanitizer_start_switch_fiber((continuationCallback) ? nullptr : &asanOldFakeStack, asanOldStackBottom, asanOldStackSize);
#endif

		setcontext(&backToThreadTopContext);
		__builtin_unreachable();
	} else {
		// we've been resumed

		// make sure we don't have a continuation when we get here;
		// if we do, that means that doWork() failed to do its job for the continuation case
		assert(!_continuationCallback);

		_rwlock.unlock();

#if DSERVER_ASAN
		__sanitizer_finish_switch_fiber(asanOldFakeStack, &asanOldStackBottom, &asanOldStackSize);
		asanOldFakeStack = nullptr;
#endif
	}
};

void DarlingServer::Thread::resume() {
	{
		std::shared_lock lock(_rwlock);
		if (!_suspended) {
			// if it has committed to suspending (thread_block_parameter() opened its wait window),
			// the coming suspend() sees this wake and returns at once instead of sleeping (see waitWindows)
			waitWindowWakeLocked(this);
			// maybe we should throw an error here?
			return;
		}
	}

	Server::sharedInstance().scheduleThread(shared_from_this());
};

void DarlingServer::Thread::terminate() {
	if (_process) {
		if (_process.get() != Process::kernelProcess().get()) {
			throw std::runtime_error("terminate() called on non-kernel thread");
		}
	} else {
		throw std::runtime_error("terminate() called on non-kernel thread");
	}

	_rwlock.lock();
	_terminating = true;

	if (currentThreadVar.get() == this) {
		// if it's the current thread, just suspend it;
		// when we return to the "top" of the microthread,
		// doWork() will see that it's terminating and clean up
		_rwlock.unlock();
		suspend();
		throw std::runtime_error("terminate() on current kernel thread returned");
	} else {
		// if it's not the current thread and it's not currently running, just tell it died;
		// it should die once the caller releases their reference(s) on us
		if (!_running) {
			_rwlock.unlock();
			notifyDead();
		} else {
			// otherwise, if it IS running, once it returns to the microthread "top" and sees `_terminating = true`, it'll unregister itself
			_rwlock.unlock();
		}
	}
};

std::shared_ptr<DarlingServer::Thread> DarlingServer::Thread::currentThread() {
	return currentThreadVar;
};

void DarlingServer::Thread::setupKernelThread(std::function<void()> startupCallback) {
	std::unique_lock lock(_rwlock);
	_continuationCallback = startupCallback;
	_suspended = true;
	getcontext(&_resumeContext);
};

void DarlingServer::Thread::startKernelThread(std::function<void()> startupCallback) {
	setupKernelThread(startupCallback);
	resume();
};

void DarlingServer::Thread::impersonate(std::shared_ptr<Thread> thread) {
	std::shared_ptr<Thread> oldThread;

	if (thread) {
		// prevent the thread from running while we're impersonating it
		// FIXME: this may lead to blocking natively while we're on a microthread.
		//        we would prefer to block using duct-taped facilities instead.
		{
			std::unique_lock lock(thread->_rwlock);
			thread->_deferLocked(true, lock);
			thread->_running = true;
		}
		thread->_runningCondvar.notify_all();
	}

	{
		std::unique_lock lock(_rwlock);
		oldThread = _impersonating;
		_impersonating = thread;
	}

	if (oldThread) {
		{
			std::unique_lock lock(oldThread->_rwlock);
			oldThread->_running = false;
			oldThread->_undeferLocked(lock);
		}
		oldThread->_runningCondvar.notify_all();
	}
};

std::shared_ptr<DarlingServer::Thread> DarlingServer::Thread::impersonatingThread() const {
	std::shared_lock lock(_rwlock);
	return _impersonating;
};

void DarlingServer::Thread::interruptDisable() {
	++interruptDisableCount;
};

void DarlingServer::Thread::interruptEnable() {
	if (interruptDisableCount-- == 0) {
		throw std::runtime_error("interruptEnable() called when already enabled");
	}
};

void DarlingServer::Thread::syscallReturn(int resultCode) {
	if (!currentThreadVar) {
		throw std::runtime_error("syscallReturn() called with no current thread");
	}

	{
		auto call = (currentThreadVar->_interruptedForSignal) ? currentThreadVar->_interrupts.top().interruptedCall : currentThreadVar->_activeCall;
		if (!call || !call->isXNUTrap()) {
			throw std::runtime_error("Attempt to return from syscall on thread with no active syscall");
		}
		if (call->isBSDTrap()) {
			call->sendBSDReply(resultCode, currentThreadVar->_bsdReturnValue);
		} else {
			call->sendBasicReply(resultCode);
		}
	}

	if (currentThreadVar->_interruptedForSignal) {
		currentThreadVar->_didSyscallReturnDuringInterrupt = true;
#if DSERVER_ASAN
		if (currentThreadVar->_handlingInterruptedCall) {
			__sanitizer_start_switch_fiber(nullptr, currentThreadVar->_stack.base, currentThreadVar->_stack.size);
		}
#endif
		setcontext(&currentThreadVar->_syscallReturnHereDuringInterrupt);
		__builtin_unreachable();
	}

	// jump back to the top of the thread
#if DSERVER_ASAN
	__sanitizer_start_switch_fiber(nullptr, asanOldStackBottom, asanOldStackSize);
#endif
	setcontext(&backToThreadTopContext);
	__builtin_unreachable();
};

static std::queue<std::function<void()>> kernelAsyncRunnerQueue;

// we have to use a regular lock here because it needs to be lockable from both a microthread and normal thread context.
// additionally, it's only locked for brief periods.
//
// we use libsimple_lock_t so we can pass it to `suspend` to unlock it after suspending.
// XXX: we could use a std::mutex if we add an overload to `suspend` for it.
static libsimple_lock_t kernelAsyncRunnerQueueLock;
static dtape_semaphore_t* kernelAsyncRunnerQueueSempahore = nullptr;
static uint64_t kernelAsyncRunnersAvailable = 0;
static std::vector<std::shared_ptr<DarlingServer::Thread>> permanentKernelAsyncRunners;

#define MAX_PERMANENT_KERNEL_RUNNERS 10

/*
 * lab 3 v46 L3-0269: kernel async runners drain the queue and never sleep past a queued job for long.
 *
 * kernelAsync() pushes a job and raises the runners' semaphore once; each runner used to take one token and then pop
 * one job. The two counts drifted apart: lab 3 v46 snapshots of a stalled WikipediaUnitTests run showed one job queued
 * while two runners slept on the semaphore (queued=1 available=2, 50 s apart, with jobs still flowing), i.e. a token
 * short. Every job then ran only when the next push brought a token. Under load that is latency; once the system is
 * quiet, waiting for that very job (a Mach port kqchan modify/read reply or notification: these all run here), it is a
 * hang: the RunningBoard stub's workloop never got its message, the app's sync XPC request never got its reply.
 * Whatever loses the token, the queue is now the truth: an awake runner runs every queued job before it sleeps, and it
 * sleeps at most LAB3_KASYNC_RECHECK_NS, so a lost token delays a job by at most that much. A runner that times out and
 * finds work logs it ("kasync-recovered", first 20, then every 1000th). Temporary runners still exit once idle.
 */
#define LAB3_KASYNC_RECHECK_NS (200ull * 1000ull * 1000ull)
static std::atomic<unsigned long> lab3KasyncRecovered{0};

static void kernelAsyncRunnerThreadWorker(bool permanent, std::shared_ptr<DarlingServer::Thread> self) {
	bool idled = false;
	bool woken = false;   // this wake took a token: it pays for the first job; each further job takes one if raised
	for (;;) {
		libsimple_lock_lock(&kernelAsyncRunnerQueueLock);
		while (!kernelAsyncRunnerQueue.empty()) {
			if (woken) {
				woken = false;
			} else {
				(void)dtape_semaphore_down_timed(kernelAsyncRunnerQueueSempahore, 0);   // never blocks
			}
			{
				auto func = kernelAsyncRunnerQueue.front();
				kernelAsyncRunnerQueue.pop();
				libsimple_lock_unlock(&kernelAsyncRunnerQueueLock);
				func();
			}
			idled = false;
			libsimple_lock_lock(&kernelAsyncRunnerQueueLock);
		}
		if (!permanent && idled) {
			libsimple_lock_unlock(&kernelAsyncRunnerQueueLock);
			break;
		}
		// we're going to wait for work; we're available now.
		++kernelAsyncRunnersAvailable;
		libsimple_lock_unlock(&kernelAsyncRunnerQueueLock);

		int result = dtape_semaphore_down_timed(kernelAsyncRunnerQueueSempahore, LAB3_KASYNC_RECHECK_NS);
		woken = result == 0;

		libsimple_lock_lock(&kernelAsyncRunnerQueueLock);
		--kernelAsyncRunnersAvailable;
		bool stranded = result != 0 && !kernelAsyncRunnerQueue.empty();
		libsimple_lock_unlock(&kernelAsyncRunnerQueueLock);
		if (stranded) {
			unsigned long n = ++lab3KasyncRecovered;
			if (n <= 20 || n % 1000 == 0) {
				dprintf(2, "darlingserver: lab3-v46 kasync-recovered n=%lu (a queued job had no runner awake)\n", n);
			}
		}
		if (result != 0) {
			idled = true;   // timed out or interrupted: drain what is queued (above), then a temporary runner exits
		}
	}

	self = nullptr;
	DarlingServer::Thread::currentThread()->terminate();
	__builtin_unreachable();
};


void DarlingServer::Thread::kernelAsync(std::function<void()> fn) {
	static bool inited = []() {
		kernelAsyncRunnerQueueSempahore = dtape_semaphore_create(Process::kernelProcess()->_dtapeTask, 0);
		return true;
	}();

	libsimple_lock_lock(&kernelAsyncRunnerQueueLock);
	kernelAsyncRunnerQueue.push(fn);
	if (kernelAsyncRunnersAvailable == 0) {
		// we need to get some work done, but there are no workers available.
		// if we have less workers than the max permanent number of workers,
		// let's spawn a permanent worker. otherwise, just spawn a temporary worker.
		auto thread = std::make_shared<Thread>(KernelThreadConstructorTag());
		auto permanent = permanentKernelAsyncRunners.size() < MAX_PERMANENT_KERNEL_RUNNERS;
		thread->startKernelThread(std::bind(kernelAsyncRunnerThreadWorker, permanent, thread));
		if (permanent) {
			permanentKernelAsyncRunners.push_back(std::move(thread));
		}
	}
	libsimple_lock_unlock(&kernelAsyncRunnerQueueLock);

	// increment the semaphore to let workers know there's work available.
	dtape_semaphore_up(kernelAsyncRunnerQueueSempahore);
};

void DarlingServer::Thread::kernelSync(std::function<void()> fn) {
	std::mutex mutex;
	std::condition_variable condvar;
	bool done = false;

	kernelAsync([&]() {
		fn();

		{
			std::unique_lock lock2(mutex);
			done = true;
		}

		// notify all, but there should only be one thread waiting
		condvar.notify_all();
	});

	{
		std::unique_lock lock(mutex);
		condvar.wait(lock, [&]() {
			return done;
		});
	}
};

std::shared_ptr<DarlingServer::Thread> DarlingServer::Thread::threadForPort(uint32_t thread_port) {
	// prevent the target thread from dying by taking the global thread registry lock
	auto registryLock = threadRegistry().scopedLock();

	dtape_thread_t* thread_handle = dtape_thread_for_port(thread_port);
	if (!thread_handle) {
		return nullptr;
	}

	Thread* thread = static_cast<Thread*>(dtape_thread_context(thread_handle));
	if (!thread) {
		return nullptr;
	}

	return thread->shared_from_this();
};

void DarlingServer::Thread::loadStateFromUser(uint64_t threadState, uint64_t floatState) {
	int ret = dtape_thread_load_state_from_user(_dtapeThread, threadState, floatState);
	if (ret != 0) {
		throw std::system_error(-ret, std::generic_category());
	}
};

void DarlingServer::Thread::saveStateToUser(uint64_t threadState, uint64_t floatState) {
	int ret = dtape_thread_save_state_to_user(_dtapeThread, threadState, floatState);
	if (ret != 0) {
		throw std::system_error(-ret, std::generic_category());
	}
};

int DarlingServer::Thread::pendingSignal() const {
	std::shared_lock lock(_rwlock);
	return (_interrupts.empty()) ? 0 : _interrupts.top().signal;
};

int DarlingServer::Thread::setPendingSignal(int signal) {
	std::unique_lock lock(_rwlock);
	int pendingSignal;
	if (_interrupts.empty()) {
		throw std::runtime_error("Can't set pending signal with no active interrupts");
	} else {
		pendingSignal = _interrupts.top().signal;
		_interrupts.top().signal = signal;
	}
	return pendingSignal;
};

void DarlingServer::Thread::processSignal(int bsdSignalNumber, int linuxSignalNumber, int code, uintptr_t signalAddress, uintptr_t threadStateAddress, uintptr_t floatStateAddress) {
	loadStateFromUser(threadStateAddress, floatStateAddress);

	{
		std::unique_lock lock(_rwlock);
		_interrupts.top().signal = 0;
		_processingSignal = true;
	}

	dtape_thread_process_signal(_dtapeThread, bsdSignalNumber, linuxSignalNumber, code, signalAddress);

	// LLDB commonly suspends the thread upon reception of an exception and assumes
	// that the thread will stay suspended after replying to the exception message,
	// until thread_resume() is called.
	dtape_thread_wait_while_user_suspended(_dtapeThread);

	{
		std::unique_lock lock(_rwlock);
		_processingSignal = false;
	}

	saveStateToUser(threadStateAddress, floatStateAddress);
};

void DarlingServer::Thread::handleSignal(int signal) {
	std::unique_lock lock(_rwlock);
	if (_processingSignal) {
		_interrupts.top().signal = signal;
	} else {
		throw std::runtime_error("Attempt to handle signal while not processing signal");
	}
};

void DarlingServer::Thread::setPendingCallOverride(bool pendingCallOverride) {
	std::unique_lock lock(_rwlock);
	_pendingCallOverride = pendingCallOverride;
};

/*
 * server-to-client (S2C) calls are used by darlingserver to invoke certain functions within managed processes
 * for which there is no in-server alterative.
 *
 * for example, memory allocation can only be done by the managed process itself; there is no Linux syscall to allocate memory in another process.
 * therefore, we have to ask the process to do it for us.
 *
 * an alternative to this system is ptrace. we can attach to the managed process and execute any function we like.
 * this is made even easier by the fact that we have our own code in the managed process, meaning we can help out the server by
 * providing thunks for it to execute that already include a debug trap.
 * the problem with this alternative is that there's no good way to tell when the child is done executing the function:
 *   * we could block with waitpid, but then that would block the worker thread for an indeterminate amount of time (and we want to avoid that).
 *   * we could have the main event loop poll periodically, but polling is undesirable.
 * additionally, if someone else is already ptracing that process, we lose the ability to execute code with this approach.
 * therefore, we have this RPC-based system instead.
 *
 * in order to perform an S2C call, however, the target thread MUST be waiting for a message from the server.
 * thus, when we want to perform an S2C call on a thread that isn't waiting for a message, we send it a real-time signal
 * to ask it to execute the S2C call. the signal is handled with the normal wrappers (interrupt_enter and interrupt_exit)
 * to properly handle the case when we may be accidentally interrupting an ongoing call in the thread (since we may have raced
 * with thread trying to perform a server call).
 */

static DarlingServer::Log s2cLog("s2c");

std::optional<DarlingServer::Message> DarlingServer::Thread::_s2cPerform(Message&& call, dserver_s2c_msgnum_t expectedReplyNumber, size_t expectedReplySize) {
	std::optional<Message> reply = std::nullopt;
	bool usingInterrupt = false;

	// make sure we're the only one performing an S2C call on this thread
	if (!dtape_semaphore_down_simple(_s2cPerformSempahore)) {
		// got interrupted while waiting
		return std::nullopt;
	}

	s2cLog.debug() << *this << ": Going to perform S2C call" << s2cLog.endLog;

	{
		std::unique_lock lock(_rwlock);

		if (_activeCall && currentThread().get() == this) {
			// lab 3 0228: a copyout into our own client thread (e.g. a reply's out-of-line memory): interrupt_enter is held
			// until it completes (setPendingCall, doWork), as XNU never aborts a copyout for a signal or a suspension
			_s2cSelfWait = true;
		}

		if (!_activeCall) {
			// signal the thread that we want to perform an S2C call and wait for it to give us the green light
			lock.unlock();
			s2cLog.debug() << *this << ": Sending S2C signal" << s2cLog.endLog;
			usingInterrupt = true;
			sendSignal(LINUX_SIGRTMIN + 1);
			if (!dtape_semaphore_down_simple(_s2cInterruptEnterSemaphore)) {
				// got interrupted while waiting
				dtape_semaphore_up(_s2cPerformSempahore);
				return std::nullopt;
			}
			s2cLog.debug() << *this << ": Got green light to perform S2C call" << s2cLog.endLog;
			lock.lock();
		} else if (currentThread().get() != this) {
			// we have an active call, so the client is waiting for a reply and is able to perform an S2C call,
			// but we're not the active thread. thus, in order to guarantee the client doesn't receive a reply
			// and stop waiting before we get a chance to perform our S2C call, let's make sure replies are deferred.
			_deferReplyForS2C = true;
		}

		call.setAddress(_address);
	}

	// at least for now, in order to wait for the S2C reply, we need the calling thread to be a microthread,
	// so that waiting on the duct-taped semaphore will work
	if (!currentThread()) {
		dtape_semaphore_up(_s2cPerformSempahore);
		throw std::runtime_error("Must be in a microthread (any microthread) to wait for S2C reply");
	}

	s2cLog.debug() << *this << ": Going to send S2C message" << s2cLog.endLog;

	// send the call
	Server::sharedInstance().sendMessage(std::move(call));

	// now let's wait for the reply
	if (!dtape_semaphore_down_simple(_s2cReplySempahore)) {
		// got interrupted while waiting
		// lab 3 0226: the call is already on the client's socket and the client still answers it. Record that its reply is
		// abandoned: before, the late reply stayed in _s2cReply, where this thread's next S2C call took it as its own (an
		// mmap returning the previous request's address, every later one shifted by one) or, colliding with that call's own
		// reply, made darlingserver throw "Received S2C reply but thread already had one pending" and exit (every client then
		// traps: "interrupt_enter failed with code -111").
		{
			std::unique_lock lock(_rwlock);
			_s2cAbandonedReplies++;
			_s2cSelfWait = false;   // lab 3 0228 (the thread is dying: only that clears this wait now)
		}
		dtape_semaphore_up(_s2cPerformSempahore);
		return std::nullopt;
	}

	s2cLog.debug() << *this << ": Received S2C reply" << s2cLog.endLog;

	// extract the reply
	{
		std::unique_lock lock(_rwlock);

		if (!_s2cReply) {
			// impossible, but just in case
			dtape_semaphore_up(_s2cPerformSempahore);
			throw std::runtime_error("S2C reply semaphore incremented, but no reply present");
		}

		reply = std::move(_s2cReply);
		_s2cReply = std::nullopt;
		_s2cSelfWait = false;   // lab 3 0228: held interrupts run once the call suspends or finishes (doneWorking)

		// if we had replies deferred, now's the time to send them
		if (_deferReplyForS2C) {
			_deferReplyForS2C = false;
			if (_deferredReply) {
				Server::sharedInstance().sendMessage(std::move(*_deferredReply));
				_deferredReply = std::nullopt;
			}
		}
	}

	s2cLog.debug() << *this << ": Done performing S2C call" << s2cLog.endLog;

	// we're done performing the call; allow others to have a chance at performing an S2C call on this thread
	dtape_semaphore_up(_s2cPerformSempahore);

	if (usingInterrupt) {
		// if we used the S2C signal to perform the call, then the s2c_perform call is currently waiting for us to finish;
		// let it know that we're done
		s2cLog.debug() << *this << ": Allowing thread to resume from S2C interrupt" << s2cLog.endLog;
		dtape_semaphore_up(_s2cInterruptExitSemaphore);
	}

	// partially validate the reply

	if (reply->data().size() != expectedReplySize) {
		throw std::runtime_error("Invalid S2C reply: unxpected size");
	}

	auto replyHeader = reinterpret_cast<dserver_s2c_replyhdr_t*>(reply->data().data());
	if (replyHeader->s2c_number != expectedReplyNumber) {
		throw std::runtime_error("Invalid S2C reply: unexpected S2C reply number");
	}

	return std::move(*reply);
};

uintptr_t DarlingServer::Thread::_mmap(uintptr_t address, size_t length, int protection, int flags, int fd, off_t offset, int& outErrno) {
	// XXX: not sure if we want to force all allocations in 32-bit processes to be in the 32-bit address space.
	//      for now, we leave it up to the caller.
#if 0
	auto process = _process.lock();

	if (!process) {
		throw std::runtime_error("Cannot perform mmap without valid process");
	}

	if (process->architecture() == Process::Architecture::i386 || process->architecture() == Process::Architecture::ARM32) {
		flags |= MAP_32BIT;
	}
#endif

	Message callMessage(sizeof(dserver_s2c_call_mmap_t), (fd < 0) ? 0 : 1);
	auto call = reinterpret_cast<dserver_s2c_call_mmap_t*>(callMessage.data().data());

	call->header.call_number = dserver_callnum_s2c;
	call->header.s2c_number = dserver_s2c_msgnum_mmap;
	call->address = address;
	call->length = length;
	call->protection = protection;
	call->flags = flags;
	call->fd = (fd < 0) ? -1 : 0;
	call->offset = offset;

	if (fd >= 0) {
		auto dupfd = dup(fd);
		if (dupfd < 0) {
			outErrno = errno;
			return (uintptr_t)MAP_FAILED;
		}
		callMessage.pushDescriptor(dupfd);
	}

	s2cLog.debug() << "Performing _mmap with address=" << call->address << ", length=" << call->length << ", protection=" << call->protection << ", flags=" << call->flags << ", fd=" << call->fd << " (" << fd << ")" << ", offset=" << call->offset << s2cLog.endLog;

	auto maybeReplyMessage = _s2cPerform(std::move(callMessage), dserver_s2c_msgnum_mmap, sizeof(dserver_s2c_reply_mmap_t));
	if (!maybeReplyMessage) {
		s2cLog.debug() << "_mmap call interrupted" << s2cLog.endLog;
		outErrno = EINTR;
		return (uintptr_t)MAP_FAILED;
	}

	auto replyMessage = std::move(*maybeReplyMessage);
	auto reply = reinterpret_cast<dserver_s2c_reply_mmap_t*>(replyMessage.data().data());

	s2cLog.debug() << "_mmap returned address=" << reply->address << ", errno_result=" << reply->errno_result << s2cLog.endLog;

	outErrno = reply->errno_result;
	return reply->address;
};

int DarlingServer::Thread::_munmap(uintptr_t address, size_t length, int& outErrno) {
	Message callMessage(sizeof(dserver_s2c_call_munmap_t), 0);
	auto call = reinterpret_cast<dserver_s2c_call_munmap_t*>(callMessage.data().data());

	call->header.call_number = dserver_callnum_s2c;
	call->header.s2c_number = dserver_s2c_msgnum_munmap;
	call->address = address;
	call->length = length;

	s2cLog.debug() << "Performing _munmap with address=" << call->address << ", length=" << call->length << s2cLog.endLog;

	auto maybeReplyMessage = _s2cPerform(std::move(callMessage), dserver_s2c_msgnum_munmap, sizeof(dserver_s2c_reply_munmap_t));
	if (!maybeReplyMessage) {
		s2cLog.debug() << "_munmap call interrupted" << s2cLog.endLog;
		outErrno = EINTR;
		return -1;
	}

	auto replyMessage = std::move(*maybeReplyMessage);
	auto reply = reinterpret_cast<dserver_s2c_reply_munmap_t*>(replyMessage.data().data());

	s2cLog.debug() << "_munmap returned return_value=" << reply->return_value << ", errno_result=" << reply->errno_result << s2cLog.endLog;

	outErrno = reply->errno_result;
	return reply->return_value;
};

int DarlingServer::Thread::_mprotect(uintptr_t address, size_t length, int protection, int& outErrno) {
	Message callMessage(sizeof(dserver_s2c_call_mprotect_t), 0);
	auto call = reinterpret_cast<dserver_s2c_call_mprotect_t*>(callMessage.data().data());

	call->header.call_number = dserver_callnum_s2c;
	call->header.s2c_number = dserver_s2c_msgnum_mprotect;
	call->address = address;
	call->length = length;
	call->protection = protection;

	s2cLog.debug() << "Performing _mprotect with address=" << call->address << ", length=" << call->length << ", protection=" << call->protection << s2cLog.endLog;

	auto maybeReplyMessage = _s2cPerform(std::move(callMessage), dserver_s2c_msgnum_mprotect, sizeof(dserver_s2c_reply_mprotect_t));
	if (!maybeReplyMessage) {
		s2cLog.debug() << "_mprotect call interrupted" << s2cLog.endLog;
		outErrno = EINTR;
		return -1;
	}

	auto replyMessage = std::move(*maybeReplyMessage);
	auto reply = reinterpret_cast<dserver_s2c_reply_mprotect_t*>(replyMessage.data().data());

	s2cLog.debug() << "_mprotect returned return_value=" << reply->return_value << ", errno_result=" << reply->errno_result << s2cLog.endLog;

	outErrno = reply->errno_result;
	return reply->return_value;
};

int DarlingServer::Thread::_msync(uintptr_t address, size_t size, int sync_flags, int& outErrno) {
	Message callMessage(sizeof(dserver_s2c_call_msync_t), 0);
	auto call = reinterpret_cast<dserver_s2c_call_msync_t*>(callMessage.data().data());

	call->header.call_number = dserver_callnum_s2c;
	call->header.s2c_number = dserver_s2c_msgnum_msync;
	call->address = address;
	call->size = size;
	call->sync_flags = sync_flags;

	s2cLog.debug() << "Performing _msync with address=" << call->address << ", size=" << call->size << ", sync_flags=" << call->sync_flags << s2cLog.endLog;

	auto maybeReplyMessage = _s2cPerform(std::move(callMessage), dserver_s2c_msgnum_msync, sizeof(dserver_s2c_reply_msync_t));
	if (!maybeReplyMessage) {
		s2cLog.debug() << "_msync call interrupted" << s2cLog.endLog;
		outErrno = EINTR;
		return -1;
	}

	auto replyMessage = std::move(*maybeReplyMessage);
	auto reply = reinterpret_cast<dserver_s2c_reply_msync_t*>(replyMessage.data().data());

	s2cLog.debug() << "_msync returned return_value=" << reply->return_value << ", errno_result=" << reply->errno_result << s2cLog.endLog;

	outErrno = reply->errno_result;
	return reply->return_value;
};

uintptr_t DarlingServer::Thread::allocatePages(size_t pageCount, int protection, uintptr_t addressHint, bool fixed, bool overwrite) {
	int err = 0;
	int flags = MAP_PRIVATE | MAP_ANONYMOUS;
	if (fixed && overwrite) {
		flags |= MAP_FIXED;
	} else if (fixed) {
		flags |= MAP_FIXED_NOREPLACE;
	}
	auto result = _mmap(addressHint, pageCount * sysconf(_SC_PAGESIZE), protection, flags, -1, 0, err);
	if (result == (uintptr_t)MAP_FAILED) {
		throw std::system_error(err, std::generic_category(), "S2C mmap call failed");
	}
	return result;
};

void DarlingServer::Thread::freePages(uintptr_t address, size_t pageCount) {
	int err = 0;
	if (_munmap(address, pageCount * sysconf(_SC_PAGESIZE), err) < 0) {
		throw std::system_error(err, std::generic_category(), "S2C munmap call failed");
	}
};

uintptr_t DarlingServer::Thread::mapFile(int fd, size_t pageCount, int protection, uintptr_t addressHint, size_t pageOffset, bool fixed, bool overwrite) {
	int err = 0;
	// lab 2 C36: DSERVER_MAP_FILE_PRIVATE in the protection asks for a copy-on-write mapping of a sealed memfd (server.cpp hook)
	bool privateMapping = (protection & 0x40000000) != 0;
	protection &= ~0x40000000;
	int flags = privateMapping ? MAP_PRIVATE : MAP_SHARED;
	if (fixed && overwrite) {
		flags |= MAP_FIXED;
	} else if (fixed) {
		flags |= MAP_FIXED_NOREPLACE;
	}
	auto result = _mmap(addressHint, pageCount * sysconf(_SC_PAGESIZE), protection, flags, fd, pageOffset * sysconf(_SC_PAGESIZE), err);
	if (result == (uintptr_t)MAP_FAILED) {
		throw std::system_error(err, std::generic_category(), "S2C mmap call failed");
	}
	return result;
};

void DarlingServer::Thread::changeProtection(uintptr_t address, size_t pageCount, int protection) {
	int err = 0;
	if (_mprotect(address, pageCount * sysconf(_SC_PAGESIZE), protection, err) < 0) {
		throw std::system_error(err, std::generic_category(), "S2C mprotect call failed");
	}
};

void DarlingServer::Thread::syncMemory(uintptr_t address, size_t size, int sync_flags) {
	int err = 0;
	if (_msync(address, size, sync_flags, err) < 0) {
		throw std::system_error(err, std::generic_category(), "S2C msync call failed");
	}
};

void DarlingServer::Thread::waitUntilRunning() {
	std::shared_lock lock(_rwlock);
	_runningCondvar.wait(lock, [&]() {
		return _running;
	});
};

void DarlingServer::Thread::waitUntilNotRunning() {
	std::shared_lock lock(_rwlock);
	_runningCondvar.wait(lock, [&]() {
		return !_running;
	});
};

void DarlingServer::Thread::_deferLocked(bool wait, std::unique_lock<std::shared_mutex>& lock) {
	if (_deferralState == DeferralState::NotDeferred) {
		_deferralState = DeferralState::DeferredNotPending;
	}

	if (wait) {
		_runningCondvar.wait(lock, [&]() {
			return !_running;
		});
	}
};

void DarlingServer::Thread::defer(bool wait) {
	std::unique_lock lock(_rwlock);
	_deferLocked(wait, lock);
};

void DarlingServer::Thread::_undeferLocked(std::unique_lock<std::shared_mutex>& lock) {
	DeferralState previousDeferralState;

	previousDeferralState = _deferralState;
	_deferralState = DeferralState::NotDeferred;

	if (previousDeferralState == DeferralState::DeferredPending) {
		Server::sharedInstance().scheduleThread(shared_from_this());
	}
};

void DarlingServer::Thread::undefer() {
	std::unique_lock lock(_rwlock);
	_undeferLocked(lock);
};

uint32_t* DarlingServer::Thread::bsdReturnValuePointer() {
	return &_bsdReturnValue;
};

void DarlingServer::Thread::logToStream(Log::Stream& stream) const {
	stream << "[T:" << _tid << "(" << _nstid << ")]";
};

void DarlingServer::Thread::pushCallReply(std::shared_ptr<Call> expectedCall, Message&& reply) {
	std::unique_lock lock(_rwlock);

	if (expectedCall) {
		_deactivateCallLocked(expectedCall);
	}

	if (_interruptedForSignal) {
		auto& frame = _interrupts.top();
		if (frame.savedReply) {
			bool newMatches = lab3ReplyMatchesCall(reply, frame.interruptedCall);
			bool oldMatches = lab3ReplyMatchesCall(*frame.savedReply, frame.interruptedCall);
			threadLog.warning() << *this << ": new reply (number " << lab3ReplyNumber(reply) << ") collides with the saved reply (number " << lab3ReplyNumber(*frame.savedReply) << "); keeping the " << ((newMatches && !oldMatches) ? "new" : "saved") << " one (lab 3 0220)" << threadLog.endLog;
			if (newMatches && !oldMatches) {
				frame.savedReply = std::move(reply);
			}
		} else {
			frame.savedReply = std::move(reply);
		}
	} else if (_lab3InterruptQueuedLocked()) {
		// lab 3 0228: the call completed while an interrupt_enter for it was queued (held during its S2C copyout, or queued
		// behind it in setPendingCall); the client is inside that interrupt, in its handler, waiting for interrupt_enter's
		// reply. Deliver this reply after interrupt_exit, as for an interrupted call. Sent now, it reached the client's
		// interrupt_enter wait, which pushed it back; the push could beat doneWorking's scheduling of the queued interrupt and
		// was then dropped (0220: no interrupt to keep it for), leaving the thread waiting for it for good (lab 3 tts35: the
		// tts worker stuck in mach_port_deallocate on stock canon4.14 and on 0226).
		lab3Count(1, (int)_tid);
		if (_pendingSavedReply) {
			threadLog.warning() << *this << ": held reply collides with a pending saved reply; keeping the newer (lab 3 0228)" << threadLog.endLog;
		}
		_pendingSavedReply = std::move(reply);
	} else if (_deferReplyForS2C) {
		_deferredReply = std::move(reply);
	} else if (!_dead) {
		Server::sharedInstance().sendMessage(std::move(reply));
	}
};

DarlingServer::Thread::RunState DarlingServer::Thread::getRunState() const {
	auto process = this->process();
	if (!process || isDead()) {
		return RunState::Dead;
	}

	std::ifstream file("/proc/" + std::to_string(process->id()) + "/task/" + std::to_string(id()) + "/stat");
	std::string line;
	if (!std::getline(file, line)) {
		return RunState::Dead;
	}

	auto endOfComm = line.find(')');
	if (endOfComm == std::string::npos) {
		return RunState::Dead;
	}

	if (line.size() <= endOfComm + 2) {
		return RunState::Dead;
	}

	switch (line[endOfComm + 2]) {
		case 'R':
			return RunState::Running;
		case 'S':
			return RunState::Interruptible;
		case 'D':
			return RunState::Uninterruptible;
		case 'T':
			return RunState::Stopped;
		default:
			return RunState::Dead;
	}
};

int DarlingServer::Thread::waitWhileUserSuspended(uintptr_t threadStateAddress, uintptr_t floatStateAddress) {
	/* lab 3 v46 L3-0267: copyin fails with EFAULT when the client's state is unreadable, which includes a client that died
	 * (SIGKILL, exit) after sending thread_suspended. This was the one call path where that EFAULT escaped processCall: the
	 * std::system_error terminated darlingserver and every client of the session got -111 (lab 3 v45 cp-v45-2,
	 * "terminate ... std::system_error what(): Bad address"; reproduced by v46 dserver_dead_client_test). As in
	 * Sigprocess, the call now fails with the error instead. */
	try {
		loadStateFromUser(threadStateAddress, floatStateAddress);
	} catch (const std::system_error& e) {
		threadLog.warning() << *this << ": thread_suspended: client state unreadable (" << e.code() << "); not waiting (lab 3 v46)" << threadLog.endLog;
		return -e.code().value();
	}
	dtape_thread_wait_while_user_suspended(_dtapeThread);
	try {
		saveStateToUser(threadStateAddress, floatStateAddress);
	} catch (std::system_error e) {
		// if we fail to save the state back to the process, that likely means the process died or was killed while waiting.
		// it's nothing to worry about. just log it and move on.
		threadLog.warning() << *this << ": failed to save state back to user in waitWhileUserSuspended: " << e.code() << " (" << e.what() << ")" << threadLog.endLog;
	}
	return 0;
};

void DarlingServer::Thread::sendSignal(int signal) const {
	if (isDead()) {
		return;
	}
	if (_process) {
		if (syscall(SYS_tgkill, _process->id(), id(), signal) < 0) {
			int code = errno;
			throw std::system_error(code, std::generic_category());
		}
	} else {
		throw std::system_error(ESRCH, std::generic_category());
	}
};

void DarlingServer::Thread::jumpToResume(void* stack, size_t stackSize) {
#if DSERVER_ASAN
	__sanitizer_start_switch_fiber(&asanOldFakeStack, stack, stackSize);
#endif
	setcontext(&_resumeContext);
	__builtin_unreachable();
};

void DarlingServer::Thread::notifyDead() {
	bool canRelease = false;

	{
		std::unique_lock lock(_rwlock);
		if (_dead) {
			return;
		}

		threadLog.info() << *this << ": thread dying" << threadLog.endLog;
		_dead = true;

		if (!_activeCall) {
			// if we have no active call, we won't ever need to run again,
			// so set `_terminating` to make sure that doesn't happen
			_terminating = true;
			canRelease = true;
		}
	}

	// keep ourselves alive until the duct-taped context is done
	_selfReference = shared_from_this();

	dtape_thread_dying(_dtapeThread);

	if (canRelease) {
		_scheduleRelease();
	} else {
		resume();
	}

	threadRegistry().unregisterEntry(shared_from_this());
};

bool DarlingServer::Thread::isDead() const {
	std::shared_lock lock(_rwlock);
	return _dead;
};

bool DarlingServer::Thread::isDeadNoWait(bool* busy) const {
	std::shared_lock lock(_rwlock, std::try_to_lock);
	if (!lock.owns_lock()) {
		*busy = true;
		return false;
	}
	*busy = false;
	return _dead;
};

void DarlingServer::Thread::_dispose() {
	threadLog.debug() << *this << ": dispose thread context" << threadLog.endLog;
	_selfReference = nullptr;
};

void DarlingServer::Thread::_scheduleRelease() {
	// schedule the duct-taped thread to be released
	// dtape_thread_release needs a microthread context, so we call it within a kernel microthread
	threadLog.debug() << *this << ": scheduling release" << threadLog.endLog;
	kernelAsync([self = shared_from_this()]() {
		if (self->_s2cPerformSempahore) {
			dtape_semaphore_destroy(self->_s2cPerformSempahore);
			self->_s2cPerformSempahore = nullptr;
		}
		if (self->_s2cReplySempahore) {
			dtape_semaphore_destroy(self->_s2cReplySempahore);
			self->_s2cReplySempahore = nullptr;
		}
		if (self->_s2cInterruptEnterSemaphore) {
			dtape_semaphore_destroy(self->_s2cInterruptEnterSemaphore);
			self->_s2cInterruptEnterSemaphore = nullptr;
		}
		if (self->_s2cInterruptExitSemaphore) {
			dtape_semaphore_destroy(self->_s2cInterruptExitSemaphore);
			self->_s2cInterruptExitSemaphore = nullptr;
		}
		dtape_thread_release(self->_dtapeThread);
		self->_dtapeThread = nullptr;
	});
};

static thread_local std::function<void()> interruptedContinuation = nullptr;

void DarlingServer::Thread::_handleInterruptEnterForCurrentThread() {
	// FIXME: this currently does not work properly if the thread was suspended waiting for a lock

	{
		std::unique_lock lock(currentThreadVar->_rwlock);

		if (currentThreadVar->_pendingSavedReply) {
			auto& frame = currentThreadVar->_interrupts.top();
			if (frame.savedReply) {
				bool newMatches = lab3ReplyMatchesCall(*currentThreadVar->_pendingSavedReply, frame.interruptedCall);
				bool oldMatches = lab3ReplyMatchesCall(*frame.savedReply, frame.interruptedCall);
				threadLog.warning() << *currentThreadVar << ": pending saved reply (number " << lab3ReplyNumber(*currentThreadVar->_pendingSavedReply) << ") collides with the saved reply (number " << lab3ReplyNumber(*frame.savedReply) << "); keeping the " << ((newMatches && !oldMatches) ? "pending" : "saved") << " one (lab 3 0220)" << threadLog.endLog;
				if (newMatches && !oldMatches) {
					frame.savedReply = std::move(*currentThreadVar->_pendingSavedReply);
				}
			} else {
				frame.savedReply = std::move(*currentThreadVar->_pendingSavedReply);
			}
			currentThreadVar->_pendingSavedReply = std::nullopt;
		}
		currentThreadVar->_lab3InterruptDeferred = false;   // lab 3 0228: the held interrupt is now being entered

		currentThreadVar->_interruptedForSignal = true;

		interruptedContinuation = currentThreadVar->_interruptedContinuation;
		currentThreadVar->_interruptedContinuation = nullptr;
	}

	dtape_thread_sigexc_enter(currentThreadVar->_dtapeThread);

	currentThreadVar->_didSyscallReturnDuringInterrupt = false;
	getcontext(&currentThreadVar->_syscallReturnHereDuringInterrupt);

	if (!currentThreadVar->_didSyscallReturnDuringInterrupt) {
		if (interruptedContinuation) {
			interruptedContinuation();
		} else if (currentThreadVar->_interrupts.top().interruptedCall) {
			currentThreadVar->_handlingInterruptedCall = true;
			currentThreadVar->_pendingCallOverride = true;
			currentThreadVar->jumpToResume(currentThreadVar->_interrupts.top().savedStack.base, currentThreadVar->_interrupts.top().savedStack.size);
		}
	} else if (currentThreadVar->_handlingInterruptedCall) {
#if DSERVER_ASAN
		const void* dummy;
		size_t dummy2;
		__sanitizer_finish_switch_fiber(nullptr, &dummy, &dummy2);
#endif

		currentThreadVar->_handlingInterruptedCall = false;
		currentThreadVar->_pendingCallOverride = false;
	}

	interruptedContinuation = nullptr;

	{
		std::unique_lock lock(currentThreadVar->_rwlock);

		if (currentThreadVar->_interrupts.top().savedStack.isValid()) {
			stackPool.free(currentThreadVar->_interrupts.top().savedStack);
		}

		currentThreadVar->_interruptedForSignal = false;
		currentThreadVar->_interrupts.top().interruptedCall = nullptr;
	}

	dtape_thread_sigexc_enter2(currentThreadVar->_dtapeThread);
};

/* Frostline D39: diagnostic snapshot of one microthread (read under its lock; nothing is modified). */
std::string DarlingServer::Thread::frostlineSnapshotLine() const {
	std::shared_lock lock(_rwlock);
	auto describe = [](const std::shared_ptr<Call>& call) -> std::string {
		if (!call)
			return "-";
		return Call::callNumberToString(call->number());
	};
	std::string line = "tid=" + std::to_string(_tid) + " nstid=" + std::to_string(_nstid);
	line += " pid=" + std::string(_process ? std::to_string(_process->nsid()) : "-");
	line += " suspended=" + std::to_string(_suspended) + " running=" + std::to_string(_running);
	line += " dead=" + std::to_string(_dead) + " terminating=" + std::to_string(_terminating);
	line += " active=" + describe(_activeCall) + " pending=" + describe(_pendingCall);
	line += " interrupts=" + std::to_string(_interrupts.size()) + " pending_interrupts=" + std::to_string(_pendingInterrupts.size());
	line += " defer_s2c=" + std::to_string(_deferReplyForS2C);
	line += " s2c_self=" + std::to_string(_s2cSelfWait) + " int_held=" + std::to_string(_lab3InterruptDeferred) + " s2c_reply=" + std::to_string(!!_s2cReply) + " dropped_run=" + std::to_string(_lab3DroppedRun);   /* lab 3 0228 diag */
	if (_dtapeThread) {   /* lab 3 v48 L3-0274 diag: the XNU wait state (racy reads) */
		uint32_t d[5];
		dtape_thread_lab3_describe(_dtapeThread, d);
		char buf[160];
		snprintf(buf, sizeof(buf), " th_state=0x%x wait_result=%d hint=%u ith_state=0x%x waitq_type=%d block_wait=%d", d[0], (int)d[1], d[2], d[3], (int)d[4] - 1,
			(int)dtape_thread_block_wait_satisfied(_dtapeThread) + 2 * (int)dtape_thread_block_wait_unsatisfied(_dtapeThread));
		line += buf;
		char ipc[320];   /* lab 3 v85 D196 (DIAG): the port a receive waits on and the last send (receiver pid, queue n/q) */
		dtape_thread_lab3_ipc_describe(_dtapeThread, ipc, sizeof(ipc));
		line += ipc;
	}
	return line;
}

/*
 * lab 3 v48 L3-0274: the receiver watchdog. Once a second (Server loop) every client microthread that is suspended with
 * nothing pending is checked for the two shapes of a lost receiver wakeup (verdict47 §3):
 *   resume:   its wait was satisfied (TH_WAIT clear, thread_block_parameter() parked) but the microthread was never run;
 *   stranded: it still waits on a port receive while that port already holds a message (the post did not find it).
 * A shape seen at two consecutive checks (1-2 s) is logged with the thread's XNU state and recovered: resume() runs the
 * parked wait once more; a stranded receive is interrupted (mach_msg returns MACH_RCV_INTERRUPTED in the server and
 * libsystem_kernel's mach_msg() retries the receive, which takes the queued message). DARLINGSERVER_LAB3_WAKEWATCH=log
 * logs without recovering, =0 turns the watchdog off.
 */
namespace {
	struct Lab3WakeEntry { int kind; uint64_t firstUs; uint64_t waitq; unsigned int wrN; };   // wrN: lab 3 v50 L3-0289
	std::unordered_map<const DarlingServer::Thread*, Lab3WakeEntry> lab3WakeEntries;
	unsigned long lab3WakeCounts[4];
};

void DarlingServer::Thread::lab3WakeWatch(uint64_t monoUs) {
	static int mode = -1;   // 0 off, 1 log, 2 log + recover
	if (mode < 0) {
		const char* e = getenv("DARLINGSERVER_LAB3_WAKEWATCH");
		mode = (e && strcmp(e, "0") == 0) ? 0 : (e && strcmp(e, "log") == 0) ? 1 : 2;
		dprintf(2, "darlingserver: lab3-v48 wakewatch mode=%d\n", mode);
	}
	if (dtape_lab3_bsl_enabled()) {   // lab 3 v49 L3-0275 (DIAG): unanswered bootstrap requests, long reply waits
		dtape_lab3_bsl_scan();
		static std::unordered_map<const Thread*, std::pair<uint64_t, uint64_t>> longWaits;   // thread -> {waitq, first seen}
		static std::unordered_map<const Thread*, uint64_t> logged;   // thread -> waitq logged
		std::unordered_map<const Thread*, std::pair<uint64_t, uint64_t>> nextWaits;
		for (auto& thread: threadRegistry().copyEntries()) {
			uint64_t wq = 0;
			{
				std::shared_lock lock(thread->_rwlock);
				if (!thread->_suspended || thread->_running || thread->_dead || thread->_terminating || !thread->_dtapeThread ||
				    !dtape_thread_lab3_reply_wait(thread->_dtapeThread, &wq, NULL, 0)) {
					continue;
				}
			}
			auto it = longWaits.find(thread.get());
			uint64_t first = (it != longWaits.end() && it->second.first == wq) ? it->second.second : monoUs;
			nextWaits[thread.get()] = {wq, first};
			auto lg = logged.find(thread.get());
			if (monoUs - first < 15000000ull || (lg != logged.end() && lg->second == wq)) {
				continue;
			}
			char buf[640] = {0};
			std::shared_lock lock(thread->_rwlock);
			if (thread->_dtapeThread && dtape_thread_lab3_reply_wait(thread->_dtapeThread, &wq, buf, sizeof(buf))) {
				uint32_t d[5] = {0};
				dtape_thread_lab3_describe(thread->_dtapeThread, d);
				dprintf(2, "darlingserver: lab3-v49 long-reply-wait tid=%d nstid=%d pid=%d waited_ms>=%llu th_state=0x%x hint=%u ith_state=0x%x %s mono_us=%llu\n",
					(int)thread->_tid, (int)thread->_nstid, thread->_process ? (int)thread->_process->nsid() : -1,
					(unsigned long long)((monoUs - first) / 1000), d[0], d[2], d[3], buf, (unsigned long long)monoUs);
				logged[thread.get()] = wq;
			}
		}
		longWaits.swap(nextWaits);
	}
	if (mode == 0) {
		return;
	}
	std::unordered_map<const Thread*, Lab3WakeEntry> next;
	for (auto& thread: threadRegistry().copyEntries()) {
		int kind = 0;
		uint64_t waitq = 0;
		uint32_t thState = 0;
		{
			std::shared_lock lock(thread->_rwlock);
			if (!thread->_suspended || thread->_running || thread->_dead || thread->_terminating || thread->_pendingCall ||
			    thread->_pendingCallOverride || !thread->_dtapeThread) {
				continue;
			}
			// lab 3 v49 L3-0279: a receiver parked again on the port whose message was handed to it and never consumed
			uint64_t rport = 0;
			if (dtape_thread_lab3_rescue_handoff(thread->_dtapeThread, mode == 2, &rport)) {
				static unsigned long rescued = 0;
				dprintf(2, "darlingserver: lab3-v49 handoff-rescued n=%lu tid=%d nstid=%d pid=%d port=%#llx recovered=%s mono_us=%llu\n", ++rescued,
					(int)thread->_tid, (int)thread->_nstid, thread->_process ? (int)thread->_process->nsid() : -1, (unsigned long long)rport,
					mode == 2 ? "yes" : "no", (unsigned long long)monoUs);
				continue;
			}
			if (thread->_interrupts.empty() && dtape_thread_block_wait_satisfied(thread->_dtapeThread)) {
				kind = 1;
			} else if (dtape_thread_lab3_receive_stranded(thread->_dtapeThread, &waitq, &thState)) {
				kind = 2;
			} else if (thread->_interrupts.empty() && dtape_thread_lab3_rewaited(thread->_dtapeThread, false)) {
				kind = 3;   // lab 3 v59 L3-0328: woken, then TH_WAIT again on no waitq (see duct-tape.h)
			}
		}
		if (!kind) {
			continue;
		}
		auto it = lab3WakeEntries.find(thread.get());
		unsigned int wrN = dtape_thread_lab3_wr_count(thread->_dtapeThread);   // lab 3 v50 L3-0289
		if (it == lab3WakeEntries.end() || it->second.kind != kind || (kind == 2 && it->second.waitq != waitq)) {
			next[thread.get()] = Lab3WakeEntry{kind, monoUs, waitq, wrN};
			continue;
		}
		if (it->second.wrN != wrN) {
			// lab 3 v50 L3-0289: the thread waited or got a result again since the first sighting: progress, not stuck
			static unsigned long progressed = 0;
			unsigned long p = ++progressed;
			if (p <= 16 || !(p & (p - 1)))
				dprintf(2, "darlingserver: lab3-v50 wake-watch progressed n=%lu kind=%d tid=%d writes=%u mono_us=%llu\n", p, kind,
					(int)thread->_tid, wrN - it->second.wrN, (unsigned long long)monoUs);
			next[thread.get()] = Lab3WakeEntry{kind, monoUs, waitq, wrN};
			continue;
		}
		uint64_t stuckMs = (monoUs - it->second.firstUs) / 1000;
		unsigned long n = ++lab3WakeCounts[kind];
		int kr = 0;
		if (mode == 2) {
			if (kind == 1) {
				thread->resume();
			} else if (kind == 3) {
				if (dtape_thread_lab3_rewaited(thread->_dtapeThread, true))   // lab 3 v59 L3-0328
					thread->resume();
			} else {
				kr = dtape_thread_lab3_receive_unstrand(thread->_dtapeThread, waitq);
			}
		}
		uint32_t d[5] = {0};
		dtape_thread_lab3_describe(thread->_dtapeThread, d);
		dprintf(2, "darlingserver: lab3-v48 lost-wakeup kind=%s n=%lu tid=%d nstid=%d pid=%d stuck_ms>=%llu th_state=0x%x wait_result=%d hint=%u ith_state=0x%x waitq_type=%d recovered=%s kr=%d mono_us=%llu\n",
			kind == 1 ? "resume" : kind == 3 ? "rewaited" : "stranded", n, (int)thread->_tid, (int)thread->_nstid,
			thread->_process ? (int)thread->_process->nsid() : -1, (unsigned long long)stuckMs, thState ? thState : d[0], (int)d[1], d[2], d[3],
			(int)d[4] - 1, mode == 2 ? "yes" : "no", kr, (unsigned long long)monoUs);
		if (thread->_dtapeThread)
			dtape_thread_lab3_wr_dump(thread->_dtapeThread, "lost-wakeup");   // lab 3 v50 L3-0287
	}
	lab3WakeEntries.swap(next);
}
