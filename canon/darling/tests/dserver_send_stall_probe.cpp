// D325: a darlingserver reply that sendmmsg() refuses with ENOBUFS, ENOMEM or ETOOMANYREFS stays queued and is sent again
// by the owner's timer (MessageQueue::retryTimeoutMs()); sendMany() neither sleeps on the caller's thread nor drops it.
// Adapted from darlinghq/darlingserver tests/host/message_send_stall_test.cpp (d50967d, GPL-3.0) to our message.cpp:
// sendmmsg is wrapped (-Wl,--wrap=sendmmsg) to fail on request and counts its calls; src/message.cpp is compiled
// unchanged. Usage: dserver_send_stall_probe DIR (a private directory for the sockets).
#include <darlingserver/message.hpp>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <fcntl.h>
#include <sys/epoll.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

using namespace DarlingServer;
static int fails;
#define CHECK(c, what) do { int ok_ = (c); std::printf("%s %s\n", ok_ ? "PASS" : "FAIL", what); if (!ok_) fails++; } while (0)

static std::atomic<int> failures_left{0};
static std::atomic<int> calls{0};
static int failure_errno = ENOBUFS;
static char fail_tag = 0; // nonzero: fail only while the first message's payload starts with this byte

extern "C" int __real_sendmmsg(int fd, struct mmsghdr* msgvec, unsigned int vlen, int flags);
extern "C" int __wrap_sendmmsg(int fd, struct mmsghdr* msgvec, unsigned int vlen, int flags) {
	calls++;
	bool taggedHead = !fail_tag || (vlen > 0 && msgvec[0].msg_hdr.msg_iovlen > 0 &&
		static_cast<const char*>(msgvec[0].msg_hdr.msg_iov[0].iov_base)[0] == fail_tag);
	if (taggedHead && failures_left.load() > 0) {
		failures_left--;
		errno = failure_errno;
		return -1;
	}
	return __real_sendmmsg(fd, msgvec, vlen, flags);
}

#ifdef DSERVER_HAS_RETRY_TIMEOUT
static int retryMs(MessageQueue& q) { return q.retryTimeoutMs(); }
#else
static int retryMs(MessageQueue&) { return -2; } // this tree's MessageQueue has no retryTimeoutMs()
#endif

// the owner's timer: wait until the retry is due (at most 50 ms; a tree without the due time answers at once)
static void waitDue(MessageQueue& q) {
	for (int i = 0; i < 50 && retryMs(q) > 0; ++i) {
		std::this_thread::sleep_for(std::chrono::milliseconds(1));
	}
}

static std::string dir;

static sockaddr_un pathAddr(const std::string& name) {
	sockaddr_un a{};
	a.sun_family = AF_UNIX;
	if ((size_t)std::snprintf(a.sun_path, sizeof(a.sun_path), "%s/%s", dir.c_str(), name.c_str()) >= sizeof(a.sun_path)) {
		std::fprintf(stderr, "socket directory too long for sun_path: %s\n", dir.c_str());
		_exit(2);
	}
	return a;
}

static int boundDgram(const std::string& name) {
	int s = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
	sockaddr_un a = pathAddr(name);
	if (s < 0 || bind(s, (sockaddr*)&a, sizeof(a)) != 0) { std::perror("bind"); _exit(2); }
	return s;
}

static Message tagged(const sockaddr_un& to, char tag) {
	Message m(64, 0);
	m.data().resize(64);
	std::memset(m.data().data(), tag, m.data().size());
	m.setAddress(Address(to, sizeof(to)));
	return m;
}

static void queueTo(MessageQueue& q, const sockaddr_un& to, char tag) {
	q.push(tagged(to, tag));
}

static bool gotTag(int peer, char tag) {
	char buf[128];
	return recv(peer, buf, sizeof(buf), MSG_DONTWAIT) == 64 && buf[0] == tag;
}

static bool nothingWaiting(int peer) {
	char buf[128];
	return recv(peer, buf, sizeof(buf), MSG_DONTWAIT | MSG_PEEK) < 0 && errno == EAGAIN;
}

static double msSince(std::chrono::steady_clock::time_point t0) {
	return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
}

int main(int argc, char** argv) {
	if (argc < 2) { std::fprintf(stderr, "usage: %s DIR\n", argv[0]); return 2; }
	std::setvbuf(stdout, nullptr, _IONBF, 0); // keep PASS/FAIL lines in order with the server's stderr lines
	dir = argv[1];
	int server = boundDgram("server.sock");
	int client = boundDgram("client.sock");
	sockaddr_un clientAddr = pathAddr("client.sock");

	const int errors[] = { ENOBUFS, ENOMEM, ETOOMANYREFS };
	for (int err : errors) {
		std::string name = std::string("[") + (err == ENOBUFS ? "ENOBUFS" : err == ENOMEM ? "ENOMEM" : "ETOOMANYREFS") + "]";
		MessageQueue q;
		queueTo(q, clientAddr, 'a');
		queueTo(q, clientAddr, 'b');
		failure_errno = err;
		failures_left = 1000;
		calls = 0;
		bool more = true;
		bool threw = false;
		auto t0 = std::chrono::steady_clock::now();
		try { more = q.sendMany(server); } catch (...) { threw = true; }
		double took = msSince(t0);
		std::printf("INFO %s one sendMany took %.1f ms, %d sendmmsg calls\n", name.c_str(), took, calls.load());
		CHECK(!threw && !more, (name + " sendMany reports that it stopped, without throwing").c_str());
		CHECK(calls.load() == 1, (name + " sendMany tries once and returns: no sleep-and-retry on the caller's thread").c_str());
		CHECK(!q.empty(), (name + " the replies stay queued (none dropped)").c_str());
		int r = retryMs(q);
		CHECK(r >= 0 && r <= 2, (name + " retryTimeoutMs() asks for a retry within 2 ms").c_str());
		failures_left = 0;
		// the owner's loop: after the timeout it sends again
		waitDue(q);
		more = q.sendMany(server);
		CHECK(more && q.empty(), (name + " the next sendMany delivers the queue").c_str());
		CHECK(gotTag(client, 'a') && gotTag(client, 'b') && nothingWaiting(client), (name + " in order, once each").c_str());
		CHECK(retryMs(q) == -1, (name + " an empty queue waits without a time limit").c_str());
	}

	{
		// C23 direct send while the head is stalled: the new reply queues behind it instead of overtaking it
		MessageQueue q;
		queueTo(q, clientAddr, 'a');
		failure_errno = ENOBUFS;
		failures_left = 1000;
		q.sendMany(server);
		q.sendOrPush(tagged(clientAddr, 'b'), server);
		CHECK(nothingWaiting(client) && !q.empty(), "[direct] sendOrPush behind a stalled head queues instead of sending first");
		failures_left = 0;
		waitDue(q);
		q.sendMany(server);
		CHECK(gotTag(client, 'a') && gotTag(client, 'b') && nothingWaiting(client) && q.empty(), "[direct] the retry sends the stalled head, then the queued reply");
	}

	{
		// ENOBUFS lasting longer than a second: still kept (memory comes back; nobody else can resend it)
		MessageQueue q;
		queueTo(q, clientAddr, 'a');
		failure_errno = ENOBUFS;
		failures_left = 1 << 30;
		auto t0 = std::chrono::steady_clock::now();
		calls = 0;
		int wakes = 0;
		while (msSince(t0) < 1300) {
			q.sendMany(server);   // an owner woken every 2 ms, as by other events
			wakes++;
			std::this_thread::sleep_for(std::chrono::milliseconds(2));
		}
		int attempts = calls.load();
		std::printf("INFO [ENOBUFS] 1.3 s stall: %d sendMany calls, %d send attempts\n", wakes, attempts);
		CHECK(attempts <= 1300 / 16 + 20, "[ENOBUFS] a long stall is retried at most every 16 ms, however often the owner calls (security read LOW-4)");
		failures_left = 0;
		waitDue(q);
		q.sendMany(server);
		CHECK(gotTag(client, 'a') && q.empty(), "[ENOBUFS] a reply stalled for 1.3 s is still delivered once memory is back");
	}

	{
		// ETOOMANYREFS can last as long as a client leaves our descriptors unread, and it blocks every reply behind the head:
		// a head is kept through a short run of failures, but dropped alone once it has failed for 200 ms
		failure_errno = ETOOMANYREFS;
		MessageQueue q1;
		queueTo(q1, clientAddr, 'a');
		queueTo(q1, clientAddr, 'b');
		failures_left = 2;
		q1.sendMany(server);
		waitDue(q1);
		q1.sendMany(server);
		waitDue(q1);
		q1.sendMany(server);
		CHECK(gotTag(client, 'a') && gotTag(client, 'b') && nothingWaiting(client) && q1.empty(), "[ETOOMANYREFS] two failures in a row keep the head; the next send delivers both");

		// only messages tagged 'a' fail, so the reply behind it goes out the moment the head is dropped
		MessageQueue q2;
		queueTo(q2, clientAddr, 'a');
		queueTo(q2, clientAddr, 'b');
		fail_tag = 'a';
		failures_left = 1 << 30;
		auto t0 = std::chrono::steady_clock::now();
		double keptFor = -1;
		int rounds = 0;
		while (msSince(t0) < 5000) {
			q2.sendMany(server);
			rounds++;
			if (!nothingWaiting(client)) {
				keptFor = msSince(t0);
				break;
			}
			std::this_thread::sleep_for(std::chrono::milliseconds(2));
		}
		failures_left = 0;
		fail_tag = 0;
		std::printf("INFO [ETOOMANYREFS] the head was dropped after %.0f ms, in sendMany call %d\n", keptFor, rounds);
		// the server's clock counts whole milliseconds, so the drop can come up to 1 ms early by this clock
		CHECK(keptFor >= 195 && rounds >= 2, "[ETOOMANYREFS] a head that keeps failing is kept across calls for about 200 ms");
		CHECK(gotTag(client, 'b') && nothingWaiting(client) && q2.empty(), "[ETOOMANYREFS] then it alone is dropped and the next reply is delivered");
	}

	{
		// security read MED-1: a real ETOOMANYREFS. The kernel allocates the datagram before it attaches the descriptors
		// and frees it when the attach fails, which raises an EPOLLOUT edge on the sender. An owner that calls sendMany on
		// every wake-up (the server loop does) must not turn that into a spin: count its passes and send attempts.
		int inflight[2] = {-1, -1};
		bool setupOk = socketpair(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0, inflight) == 0;
		int devnull = open("/dev/null", O_RDONLY | O_CLOEXEC);
		int carried = dup(devnull);   // made before the limit drops; the queued reply owns it
		setupOk = setupOk && devnull >= 0 && carried >= 0;
		auto sendFd = [](int s, int fd, const sockaddr_un* to) {
			char c = 'x';
			iovec iov{&c, 1};
			char cbuf[CMSG_SPACE(sizeof(int))];
			msghdr h{};
			h.msg_name = (void*)to;
			h.msg_namelen = to ? sizeof(*to) : 0;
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
		for (int i = 0; i < 64; ++i) sendFd(inflight[0], devnull, nullptr);   // 64 descriptors in flight, never read
		rlimit saved;
		getrlimit(RLIMIT_NOFILE, &saved);
		rlimit low = saved;
		low.rlim_cur = 32;
		setrlimit(RLIMIT_NOFILE, &low);
		char drain[128];
		bool kernelRefuses = setupOk && sendFd(server, devnull, &clientAddr) == ETOOMANYREFS;
		while (recv(client, drain, sizeof(drain), MSG_DONTWAIT) >= 0) {}
		if (!setupOk) {
			CHECK(false, "[ETOOMANYREFS real] setup (socketpair, /dev/null, dup)");
		} else if (!kernelRefuses) {
			std::printf("SKIP [ETOOMANYREFS real] the kernel does not refuse descriptors in flight beyond RLIMIT_NOFILE (CAP_SYS_RESOURCE?)\n");
		} else {
			MessageQueue q;
			Message withFd(64, 1);
			withFd.data().resize(64);
			std::memset(withFd.data().data(), 'a', 64);
			withFd.pushDescriptor(carried);
			carried = -1;
			withFd.setAddress(Address(clientAddr, sizeof(clientAddr)));
			q.push(std::move(withFd));
			queueTo(q, clientAddr, 'b');
			int ep = epoll_create1(EPOLL_CLOEXEC);
			epoll_event e{};
			e.events = EPOLLOUT | EPOLLET;
			CHECK(ep >= 0 && epoll_ctl(ep, EPOLL_CTL_ADD, server, &e) == 0, "[ETOOMANYREFS real] setup (epoll)");
			failures_left = 0;
			calls = 0;
			long passes = 0;
			double bAt = -1;
			auto t0 = std::chrono::steady_clock::now();
			while (msSince(t0) < 400) {
				passes++;
				q.sendMany(server);
				if (bAt < 0 && !nothingWaiting(client)) {
					bAt = msSince(t0);
				}
				int r = retryMs(q);
				epoll_event ev[4];
				epoll_wait(ep, ev, 4, r >= 0 ? r : 50);   // as the server loop: the retry timeout, else the idle tick
			}
			close(ep);
			long attempts = calls.load();
			std::printf("INFO [ETOOMANYREFS real] 400 ms: %ld owner passes, %ld send attempts, the next reply went out at %.0f ms\n", passes, attempts, bAt);
			CHECK(passes <= 150 && attempts <= 40, "[ETOOMANYREFS real] the refused send is retried on the timer, not on its own EPOLLOUT edge (no spin)");
			// Lower bound that load cannot break: the give-up needs a refusal at least 200 ms after the first one, so however
			// late the wake-ups come there are at least two refused attempts plus the send of the next message (3 calls);
			// the 195 ms bound on its arrival shows the head was held for the window (whole-ms server clock, hence 195).
			CHECK(attempts >= 3 && bAt >= 195, "[ETOOMANYREFS real] the head was refused across calls for about 200 ms");
			CHECK(gotTag(client, 'b') && nothingWaiting(client) && q.empty(), "[ETOOMANYREFS real] then it is dropped and the next reply is delivered");
		}
		setrlimit(RLIMIT_NOFILE, &saved);
		if (carried >= 0) close(carried);
		close(inflight[0]);
		close(inflight[1]);
		close(devnull);
	}

	{
		// a reply that cannot be sent because the receiver's queue is full
		int slow = boundDgram("slow.sock");
		int small = 4096;
		setsockopt(slow, SOL_SOCKET, SO_RCVBUF, &small, sizeof(small));
		sockaddr_un slowAddr = pathAddr("slow.sock");
		MessageQueue q;
		for (int i = 0; i < 400; ++i) queueTo(q, slowAddr, 'x');
		failures_left = 0;
		bool more = q.sendMany(server);
		CHECK(!more && !q.empty() && retryMs(q) == -1, "[EAGAIN] a full receiver queue keeps the replies and leaves the wake-up to EPOLLOUT");
		close(slow);
	}
	std::printf(fails ? "FAILED\n" : "OK\n");
	return fails ? 1 : 0;
}
