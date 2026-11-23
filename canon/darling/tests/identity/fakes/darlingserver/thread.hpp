/* Host-test stand-in for darlingserver/thread.hpp (0BSD). Its constructor runs the real tid lookup of Thread::Thread
 * (thread-tid.inc, from thread.cpp with or without the series: the /proc search and, before D258, the fallback that
 * guessed the only unregistered thread or ptrace-attached the caller's threads). No microthread, task or semaphores. */
#ifndef IDENTITY_FAKE_THREAD_HPP
#define IDENTITY_FAKE_THREAD_HPP
#include <sys/types.h>
#include <memory>

namespace DarlingServer {
	class Process;

	class Thread : public std::enable_shared_from_this<Thread> {
	public:
		using ID = pid_t;
		using NSID = pid_t;

		ID _tid = -1;
		NSID _nstid;
		uint64_t _eid = ~0ull;
		std::shared_ptr<Process> _process;
		Address _address;
		bool _dead = false;
		int _pendingSignal = 0;

		Thread(std::shared_ptr<Process> process, NSID nsid, void* stackHint);   // the real lookup: admission_harness.cpp
		Thread(std::shared_ptr<Process> process, NSID nsid, ID tid): _tid(tid), _nstid(nsid), _process(process) {}   // a server kernel thread
		ID id() const { return _tid; }
		NSID nsid() const { return _nstid; }
		uint64_t eternalID() const { return _eid; }
		void _setEternalID(uint64_t eid) { _eid = eid; }
		std::shared_ptr<Process> process() const { return _process; }
		void setAddress(Address a) { _address = a; }
		Address address() const { return _address; }
		void registerWithProcess();
		void notifyDead();
		bool isDead() const { return _dead; }
		void setPendingSignal(int signal) { _pendingSignal = signal; }
	};
};
#endif
