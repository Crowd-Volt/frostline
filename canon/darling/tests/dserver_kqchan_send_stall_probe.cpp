// D325: a kqchan's outbox, like the server's, is left with messages when sendmmsg() fails with ENOBUFS, ENOMEM or
// ETOOMANYREFS, and those errors promise no writable event on the channel's socket; a one-shot retry timer must send it
// again. Adapted from darlinghq/darlingserver tests/host/kqchan_send_stall_test.cpp (80c71af, GPL-3.0) to our tree.
// It runs the real Kqchan::setup(), ~Kqchan() and send methods cut out of src/kqchan.cpp (KQCHAN_SEND_INC), the real
// Monitor and monitor registry cut out of src/server.cpp (MONITOR_REGISTRATION_INC), the unchanged src/message.cpp and
// src/utility.cpp, a native epoll loop that dispatches like Server::start(), and a sendmmsg wrapped with
// -Wl,--wrap=sendmmsg to fail on request. Everything else of Kqchan, Process and Server is a stand-in.
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <vector>
#include <fcntl.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/timerfd.h>
#include <unistd.h>

#include <darlingserver/kqchan.hpp>

static int fails;
#define CHECK(c, what) do { int ok_ = (c); std::printf("%s %s\n", ok_ ? "PASS" : "FAIL", what); if (!ok_) fails++; } while (0)

static std::atomic<int> failures_left{0};
static std::atomic<long> calls{0};
static int failure_errno = ENOBUFS;

extern "C" int __real_sendmmsg(int fd, struct mmsghdr* msgvec, unsigned int vlen, int flags);
extern "C" int __wrap_sendmmsg(int fd, struct mmsghdr* msgvec, unsigned int vlen, int flags) {
	calls++;
	if (failures_left.load() > 0) {
		failures_left--;
		errno = failure_errno;
		return -1;
	}
	return __real_sendmmsg(fd, msgvec, vlen, flags);
}

// stand-in for src/logging.cpp (which pulls in the whole server); prints nothing
const DarlingServer::Log::EndLog DarlingServer::Log::endLog{};
DarlingServer::Log::Log(std::string category): _category(category) {}
DarlingServer::Log::Stream DarlingServer::Log::debug() const { return Stream(Type::Debug, *this); }
DarlingServer::Log::Stream DarlingServer::Log::info() const { return Stream(Type::Info, *this); }
DarlingServer::Log::Stream DarlingServer::Log::warning() const { return Stream(Type::Warning, *this); }
DarlingServer::Log::Stream DarlingServer::Log::error() const { return Stream(Type::Error, *this); }
DarlingServer::Log::Stream::Stream(Type type, const Log& log): _type(type), _log(log), _on(false) {}
DarlingServer::Log::Stream::~Stream() {}
DarlingServer::Log::Stream& DarlingServer::Log::Stream::operator<<(EndLog) { return *this; }
DarlingServer::Log::Stream& DarlingServer::Log::Stream::operator<<(const Loggable& loggable) {
	loggable.logToStream(*this);
	return *this;
}

static DarlingServer::Log kqchanLog("kqchan");

namespace DarlingServer {

class Process {
public:
	int unregistered = 0;
	void unregisterKqchan(std::shared_ptr<Kqchan>) { unregistered++; }
};

// stand-in for the Server: the production member types of the monitor registry (the real methods are included below)
// and the dispatch of Server::start()
class Server {
public:
	int _epollFD = epoll_create1(EPOLL_CLOEXEC);
	int _wakeupFD = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
	std::vector<std::shared_ptr<Monitor>> _monitors, _monitorsWaitingToDie;
	std::mutex _monitorsLock;
	int dispatched = 0; // callbacks run by pumpUntil()

	static Server& sharedInstance() {
		static Server server;
		return server;
	}

	void addMonitor(std::shared_ptr<Monitor>);
	void removeMonitor(std::shared_ptr<Monitor>);

	size_t monitorCount() {
		std::scoped_lock lock(_monitorsLock);
		return _monitors.size();
	}

	// runs the event loop until done() or the time limit; returns whether done() became true
	template<class F>
	bool pumpUntil(F done, int limitMs) {
		auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds(limitMs);
		for (;;) {
			if (done()) {
				return true;
			}
			auto left = std::chrono::duration_cast<std::chrono::milliseconds>(end - std::chrono::steady_clock::now()).count();
			if (left <= 0) {
				return false;
			}
			struct epoll_event events[16];
			int ret = epoll_wait(_epollFD, events, 16, (int)std::min<long long>(left, 5));
			for (int i = 0; i < ret; ++i) {
				std::shared_ptr<Monitor> alive;
				{
					std::scoped_lock lock(_monitorsLock);
					for (const auto& monitor: _monitors) {
						if (monitor.get() == events[i].data.ptr) {
							alive = monitor;
						}
					}
				}
				if (alive) {
					dispatched++;
					alive->_callback(alive, static_cast<Monitor::Event>(events[i].events & (EPOLLIN | EPOLLOUT | EPOLLERR | EPOLLHUP | EPOLLRDHUP)));
				}
			}
			std::scoped_lock lock(_monitorsLock);
			_monitorsWaitingToDie.clear();
		}
	}
};

Kqchan::Kqchan(std::shared_ptr<DarlingServer::Process> process): _debugID(0), _process(process) {}
uintptr_t Kqchan::_idForProcess() const { return 0; }
void Kqchan::_processMessages() {}
std::shared_ptr<Kqchan> Kqchan::sharedFromRoot() { return nullptr; }
void Kqchan::logToStream(Log::Stream& stream) const { stream << "[kq]"; }

}; // namespace DarlingServer

using namespace DarlingServer;

#include MONITOR_REGISTRATION_INC
#include KQCHAN_SEND_INC

class TestChannel: public Kqchan, public std::enable_shared_from_this<TestChannel> {
public:
	TestChannel(std::shared_ptr<DarlingServer::Process> process): Kqchan(process) {}
	std::shared_ptr<Kqchan> sharedFromRoot() override { return shared_from_this(); }
	int open() { return setup(); }
	void send(char tag) {
		Message m(64, 0);
		m.data().resize(64);
		std::memset(m.data().data(), tag, m.data().size());
		_outbox.push(std::move(m));
	}
	void sendWithDescriptor(char tag, int fd) {
		Message m(64, 1);
		m.data().resize(64);
		std::memset(m.data().data(), tag, m.data().size());
		m.pushDescriptor(fd);
		_outbox.push(std::move(m));
	}
	bool queued() { return !_outbox.empty(); }
};

static bool gotTag(int peer, char tag) {
	char buf[128];
	return recv(peer, buf, sizeof(buf), MSG_DONTWAIT) == 64 && buf[0] == tag;
}

static bool readable(int fd) {
	return recv(fd, nullptr, 0, MSG_PEEK | MSG_DONTWAIT | MSG_TRUNC) >= 0;
}

int main() {
	std::setvbuf(stdout, nullptr, _IONBF, 0); // keep PASS/FAIL lines in order with the server's stderr lines
	Server& server = Server::sharedInstance();
	if (server._epollFD < 0 || server._wakeupFD < 0) {
		std::perror("epoll/eventfd");
		return 2;
	}

	const int errors[] = { ENOBUFS, ENOMEM, ETOOMANYREFS };
	for (int err : errors) {
		std::string name = std::string("[") + (err == ENOBUFS ? "ENOBUFS" : err == ENOMEM ? "ENOMEM" : "ETOOMANYREFS") + "]";
		auto process = std::make_shared<Process>();
		auto channel = std::make_shared<TestChannel>(process);
		int peer = channel->open();
		// the monitor's first events (the socket is writable from the start) are not the writable edge this test is about
		server.pumpUntil([] { return false; }, 20);
		CHECK(server.monitorCount() == 1, (name + " a healthy channel watches only its socket").c_str());

		failure_errno = err;
		failures_left = 1000;
		auto t0 = std::chrono::steady_clock::now();
		channel->send('a');
		channel->send('b');
		double took = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
		std::printf("INFO %s two pushes took %.1f ms\n", name.c_str(), took);
		CHECK(channel->queued(), (name + " the refused messages stay in the outbox").c_str());
		failures_left = 0; // the next send works, if anything makes one
		bool delivered = server.pumpUntil([&] { return readable(peer); }, 1000);
		CHECK(delivered, (name + " the messages left in the outbox are sent again without a writable event").c_str());
		server.pumpUntil([] { return false; }, 20);
		CHECK(gotTag(peer, 'a') && gotTag(peer, 'b') && !readable(peer), (name + " in order, once each").c_str());
		CHECK(!channel->queued(), (name + " the outbox is empty").c_str());
		CHECK(server.monitorCount() == 1, (name + " the drained channel gives back its retry timer (security read LOW-4)").c_str());

		// a retry that fails again waits for the next one (ETOOMANYREFS would also start its 200 ms give-up: use ENOBUFS)
		failure_errno = err == ETOOMANYREFS ? ENOBUFS : err;
		failures_left = 4;
		channel->send('c');
		delivered = server.pumpUntil([&] { return readable(peer); }, 1000);
		CHECK(delivered && gotTag(peer, 'c') && failures_left == 0, (name + " repeated failures are retried until the message goes out").c_str());

		// nothing more is due: the timer was read and not re-armed, so it does not keep firing
		// (reading the messages above made the socket's own writable edge fire; let that pass first)
		server.pumpUntil([] { return false; }, 20);
		int before = server.dispatched;
		server.pumpUntil([] { return false; }, 50);
		CHECK(server.dispatched == before, (name + " an expired timer stays quiet once the outbox is empty").c_str());

		// the peer hangs up: neither monitor is left, and the process forgets the channel
		close(peer);
		server.pumpUntil([&] { return process->unregistered > 0; }, 1000);
		CHECK(process->unregistered == 1 && server.monitorCount() == 0, (name + " a hung-up peer removes the channel's monitors").c_str());
	}

	{
		// a channel freed without a hang-up (its process died) while its retry timer is armed
		auto process = std::make_shared<Process>();
		auto channel = std::make_shared<TestChannel>(process);
		int peer = channel->open();
		server.pumpUntil([] { return false; }, 20);
		failure_errno = ENOBUFS;
		failures_left = 1 << 30;
		channel->send('d');
		size_t armed = server.monitorCount();
		channel.reset();
		size_t after = server.monitorCount();
		failures_left = 0;
		server.pumpUntil([] { return false; }, 20);
		CHECK(armed == 2 && after == 1, "[freed] a stalled channel watches a retry timer, and freeing it removes that monitor");
		// the socket monitor is the existing teardown's business (the peer's hang-up); end it the same way
		close(peer);
		server.pumpUntil([] { return false; }, 50);
		std::scoped_lock lock(server._monitorsLock);
		server._monitors.clear();
	}

	{
		// a peer that does not read: the socket is full (EAGAIN), which waits for the writable edge, not for a timer
		auto process = std::make_shared<Process>();
		auto channel = std::make_shared<TestChannel>(process);
		int peer = channel->open();
		server.pumpUntil([] { return false; }, 20);
		failures_left = 0;
		for (int i = 0; i < 3000; ++i) {
			channel->send('x');
		}
		server.pumpUntil([] { return false; }, 50);
		CHECK(channel->queued() && server.monitorCount() == 1, "[EAGAIN] a full socket keeps the outbox and makes no retry timer");
		close(peer);
		server.pumpUntil([&] { return process->unregistered > 0; }, 1000);
		CHECK(process->unregistered == 1 && server.monitorCount() == 0, "[EAGAIN] a hung-up peer still removes the monitor");
	}

	{
		// security read MED-1: a real ETOOMANYREFS on the channel's SOCK_SEQPACKET socket. The refused send frees the
		// packet the kernel had allocated, which raises a writable edge; the channel must retry on its timer, not on
		// that edge. Count the send attempts and the callbacks the event loop runs while the refusal lasts.
		int inflight[2] = {-1, -1};
		bool setupOk = socketpair(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0, inflight) == 0;
		int devnull = ::open("/dev/null", O_RDONLY | O_CLOEXEC);
		int carried = dup(devnull);   // made before the limit drops; the queued message owns it
		setupOk = setupOk && devnull >= 0 && carried >= 0;
		auto sendFd = [](int s, int fd) {
			char c = 'x';
			iovec iov{&c, 1};
			char cbuf[CMSG_SPACE(sizeof(int))];
			msghdr h{};
			h.msg_iov = &iov;
			h.msg_iovlen = 1;
			h.msg_control = cbuf;
			h.msg_controllen = sizeof(cbuf);
			cmsghdr* cm = CMSG_FIRSTHDR(&h);
			cm->cmsg_level = SOL_SOCKET;
			cm->cmsg_type = SCM_RIGHTS;
			cm->cmsg_len = CMSG_LEN(sizeof(int));
			std::memcpy(CMSG_DATA(cm), &fd, sizeof(int));
			return sendmsg(s, &h, MSG_DONTWAIT) == 1 ? 0 : errno;
		};
		for (int i = 0; i < 64; ++i) sendFd(inflight[0], devnull);   // 64 descriptors in flight, never read
		rlimit saved;
		getrlimit(RLIMIT_NOFILE, &saved);
		rlimit low = saved;
		low.rlim_cur = 32;
		setrlimit(RLIMIT_NOFILE, &low);
		int probe[2];
		setupOk = setupOk && socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, probe) == 0;
		bool kernelRefuses = setupOk && sendFd(probe[0], devnull) == ETOOMANYREFS;
		if (setupOk) {
			close(probe[0]);
			close(probe[1]);
		}
		if (!setupOk) {
			CHECK(false, "[ETOOMANYREFS real] setup (socketpairs, /dev/null, dup)");
		} else if (!kernelRefuses) {
			std::printf("SKIP [ETOOMANYREFS real] the kernel does not refuse descriptors in flight beyond RLIMIT_NOFILE (CAP_SYS_RESOURCE?)\n");
		} else {
			auto process = std::make_shared<Process>();
			auto channel = std::make_shared<TestChannel>(process);
			int peer = channel->open();
			server.pumpUntil([] { return false; }, 20);
			failures_left = 0;
			calls = 0;
			int before = server.dispatched;
			channel->sendWithDescriptor('a', carried);
			carried = -1;
			channel->send('p');
			double pAt = -1;
			auto t0 = std::chrono::steady_clock::now();
			server.pumpUntil([&] {
				if (pAt < 0 && readable(peer)) {
					pAt = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
				}
				return false;
			}, 400);
			long attempts = calls.load();
			int callbacks = server.dispatched - before;
			std::printf("INFO [ETOOMANYREFS real] 400 ms: %ld send attempts, %d event-loop callbacks, the next message went out at %.0f ms\n", attempts, callbacks, pAt);
			CHECK(attempts <= 40 && callbacks <= 100, "[ETOOMANYREFS real] the refused send is retried on the timer, not on its own writable edge (no spin)");
			// Lower bound that load cannot break: the give-up needs a refusal at least 200 ms after the first one, so however
			// late the wake-ups come there are at least two refused attempts plus the send of the next message (3 calls);
			// the 195 ms bound on its arrival shows the head was held for the window (whole-ms server clock, hence 195).
			CHECK(attempts >= 3 && pAt >= 195, "[ETOOMANYREFS real] the head was refused across calls for about 200 ms");
			CHECK(gotTag(peer, 'p') && !readable(peer) && !channel->queued(), "[ETOOMANYREFS real] then it is dropped and the next message is delivered");
			CHECK(server.monitorCount() == 1, "[ETOOMANYREFS real] the drained channel gives back its retry timer");
			close(peer);
			server.pumpUntil([&] { return process->unregistered > 0; }, 1000);
		}
		setrlimit(RLIMIT_NOFILE, &saved);
		if (carried >= 0) close(carried);
		close(inflight[0]);
		close(inflight[1]);
		close(devnull);
	}

	std::printf(fails ? "FAILED\n" : "OK\n");
	return fails ? 1 : 0;
}
