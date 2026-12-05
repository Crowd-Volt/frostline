/* Host-test stand-in for darlingserver/process.hpp (0BSD). It holds the members darlingserver's own code reads, so the
 * harness compiles the real Process::Process body (process-ctor.inc, from process.cpp with or without the series), the
 * real death-time task release (death-release.inc) and the call handlers around it. notifyDead does what the real one
 * does to the registries (process and its threads unregistered, marked dead). No ports or kqchannels. */
#ifndef IDENTITY_FAKE_PROCESS_HPP
#define IDENTITY_FAKE_PROCESS_HPP
#include <sys/types.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <cerrno>
#include <map>
#include <memory>
#include <shared_mutex>
#include <string>
#include <system_error>
#include <vector>
#include <darlingserver/dtape.hpp>
#ifdef WITH_IDENTITY
#include <darlingserver/identity.hpp>
#endif

namespace DarlingServer {
	using EternalID = uint64_t;
	class Thread;

	class FD {
	public:
		int _fd;
		explicit FD(int fd): _fd(fd) {}
		~FD() {
			if (_fd >= 0) {
				close(_fd);
			}
		}
		int fd() const { return _fd; }
	};

	class Process : public std::enable_shared_from_this<Process> {
	public:
		using ID = pid_t;
		using NSID = pid_t;
		enum class Architecture { Invalid, i386, x86_64, ARM32, ARM64 };
		struct Bare {};

		ID _pid;
		NSID _nspid;
		Architecture _architecture = Architecture::ARM64;
		std::shared_ptr<FD> _pidfd;
		EternalID _eid = ~0ull;
		mutable std::shared_mutex _rwlock;
		bool _dead = false;
		bool _rootProcess = false;
		std::weak_ptr<Process> _parentProcess;
		std::weak_ptr<Process> _tracerProcess;
		std::map<pid_t, std::weak_ptr<Thread>> _threads;
		std::shared_ptr<FD> _vchrootDescriptor;
		std::string _cachedVchrootPath;
		std::vector<uint32_t> _groups;
		std::string _executablePath;   // D303: what mldr reported (set_executable_path)
		dtape_task_t* _dtapeTask = nullptr;
		dtape_semaphore_t* _dtapeForkWaitSemaphore = nullptr;

		Process(ID id, NSID nsid, Architecture architecture, int pipe);   // the real body: admission_harness.cpp
		Process(Bare, ID id, NSID nsid): _pid(id), _nspid(nsid) {}        // a test-made entry (kernel process, ghost)
		ID id() const { return _pid; }
		NSID nsid() const { return _nspid; }
		EternalID eternalID() const { return _eid; }
		void _setEternalID(EternalID eid) { _eid = eid; }
		int lifetimeFD() const { return _pidfd ? _pidfd->fd() : -1; }
		bool isDead() const {
			std::shared_lock lock(_rwlock);
			return _dead;
		}
		std::shared_ptr<Process> parentProcess() const { return _parentProcess.lock(); }
		std::string executablePath() const {   // as process.cpp
			std::shared_lock lock(_rwlock);
			return _executablePath;
		}
		void setExecutablePath(std::string path) {
			std::unique_lock lock(_rwlock);
			_executablePath = std::move(path);
		}
		std::shared_ptr<Process> tracerProcess() const {
			std::shared_lock lock(_rwlock);
			return _tracerProcess.lock();
		}
		bool setTracerProcess(std::shared_ptr<Process> tracer) {   // as process.cpp
			std::unique_lock lock(_rwlock);
			if (!_tracerProcess.expired()) {
				return false;
			}
			_tracerProcess = tracer;
			return true;
		}
#ifdef WITH_IDENTITY
		bool linuxProcessExited() const { return _pidfd && Identity::exited(_pidfd->fd()); }
#endif
		void notifyDead();
	};
};
#endif
