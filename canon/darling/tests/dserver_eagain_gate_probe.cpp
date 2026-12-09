// D329: a darlingserver reply refused with EAGAIN because its receiver's queue is full (net.unix.max_dgram_qlen; the
// receiver is not connected to the listener) is retried on D325's 10 ms timer, not on the EPOLLOUT edge the refused
// attempt raises itself (the kernel frees the skb it had allocated, and unix_write_space wakes the writer while the
// listener has room). Before, darlingserver's epoll thread spun at tens of thousands of passes per 400 ms for as long as
// the receiver stayed full (security read P3 of #2438). A reply refused because the listener's own send buffer is full
// is not gated: the kernel's EPOLLOUT at three quarters free is real and is honored at once.
// src/message.cpp is compiled unchanged; the send/wait loop below mirrors server.cpp's epoll loop (D246 EPOLLOUT and
// eventfd arming, D325 retryTimeoutMs() bound and 10 ms tick while blocked). sendmmsg is wrapped
// (-Wl,--wrap=sendmmsg) only to count calls. Usage: dserver_eagain_gate_probe DIR (a private directory for the sockets).
#include <darlingserver/message.hpp>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <functional>
#include <string>
#include <vector>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

using namespace DarlingServer;
static int fails;
#define CHECK(c, what) do { int ok_ = (c); std::printf("%s %s\n", ok_ ? "PASS" : "FAIL", what); if (!ok_) fails++; } while (0)

static long sendCalls;
extern "C" int __real_sendmmsg(int fd, struct mmsghdr* v, unsigned int n, int f);
extern "C" int __wrap_sendmmsg(int fd, struct mmsghdr* v, unsigned int n, int f) {
	sendCalls++;
	return __real_sendmmsg(fd, v, n, f);
}

static double nowMs() { return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

struct Server {
	sockaddr_un addr{};
	int listener = -1, wakeupFD = -1, ep = -1;
	MessageQueue outbox;
	bool canWrite = true, wakeArmed = true;

	explicit Server(const std::string& path) {
		addr.sun_family = AF_UNIX;
		std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path.c_str());
		unlink(path.c_str());
		listener = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
		if (bind(listener, (sockaddr*)&addr, sizeof(addr)) != 0) { std::perror("bind"); _exit(2); }
		wakeupFD = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
		ep = epoll_create1(EPOLL_CLOEXEC);
		epoll_event e{};
		e.events = EPOLLIN | EPOLLET; e.data.ptr = this; epoll_ctl(ep, EPOLL_CTL_ADD, listener, &e);
		e.events = EPOLLIN | EPOLLONESHOT; e.data.ptr = &wakeupFD; epoll_ctl(ep, EPOLL_CTL_ADD, wakeupFD, &e);
		outbox.setMessageArrivalNotificationCallback([this] { eventfd_write(wakeupFD, 1); });
	}

	// a client RPC socket made like mldr's __mldr_create_rpc_socket: connected to the listener, then autobound
	int client() {
		int s = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
		if (connect(s, (sockaddr*)&addr, sizeof(addr)) != 0) { std::perror("connect"); _exit(2); }
		sa_family_t fam = AF_UNIX;
		if (bind(s, (sockaddr*)&fam, sizeof(fam)) != 0) { std::perror("autobind"); _exit(2); }
		return s;
	}

	// one pass of server.cpp's loop: send while writable, (re)arm the eventfd and EPOLLOUT, wait. Returns false without
	// waiting when done() holds after the send.
	bool pass(const std::function<bool()>& done) {
		if (canWrite) canWrite = outbox.sendMany(listener);
		if (done()) return false;
		if (canWrite != wakeArmed) {
			if (canWrite) { eventfd_t v; eventfd_read(wakeupFD, &v); }
			epoll_event s{}; s.data.ptr = &wakeupFD; s.events = canWrite ? (EPOLLIN | EPOLLONESHOT) : 0;
			epoll_ctl(ep, EPOLL_CTL_MOD, wakeupFD, &s);
			wakeArmed = canWrite;
			epoll_event l{}; l.data.ptr = this; l.events = EPOLLIN | EPOLLET | (canWrite ? 0 : EPOLLOUT);
			epoll_ctl(ep, EPOLL_CTL_MOD, listener, &l);
		}
		static constexpr int unwritableRetryMs = 10;
		int sendRetryMs = outbox.retryTimeoutMs();
		if (sendRetryMs < 0 && !canWrite) sendRetryMs = unwritableRetryMs;
		epoll_event ev[16];
		int n = epoll_wait(ep, ev, 16, sendRetryMs >= 0 ? sendRetryMs : 1000);
		if (sendRetryMs >= 0) canWrite = true;
		for (int i = 0; i < n; i++) {
			if (ev[i].data.ptr == this && (ev[i].events & EPOLLOUT)) canWrite = true;
			if (ev[i].data.ptr == &wakeupFD) wakeArmed = false;
		}
		return true;
	}

	// run passes for up to ms, or until done() is true; returns the number of passes
	long run(double ms, const std::function<bool()>& done = [] { return false; }) {
		long passes = 0;
		double t0 = nowMs();
		while (nowMs() - t0 < ms) {
			passes++;
			if (!pass(done)) break;
		}
		return passes;
	}
};

static Message replyTo(int clientSock, char tag) {
	sockaddr_un a{}; socklen_t l = sizeof(a);
	getsockname(clientSock, (sockaddr*)&a, &l);
	Message m(64, 0);
	m.data().resize(64);
	std::memset(m.data().data(), tag, 64);
	m.setAddress(Address(a, l));
	return m;
}

static bool gotReply(int sock, char tag) {
	char buf[128];
	ssize_t r;
	while ((r = recv(sock, buf, sizeof(buf), MSG_DONTWAIT)) >= 0) {
		if (r == 64 && buf[0] == tag) return true;
	}
	return false;
}

int main(int argc, char** argv) {
	std::setvbuf(stdout, nullptr, _IONBF, 0);
	if (argc != 2) { std::fprintf(stderr, "usage: dserver_eagain_gate_probe DIR\n"); return 2; }
	std::string dir = argv[1];

	// 1. a receiver not connected to the listener, its queue filled to this namespace's max_dgram_qlen by other sockets
	//    (a guest controls its own sockets), so the listener's reply to it is refused with EAGAIN after the skb was made
	{
		Server srv(dir + "/l1");
		int B = srv.client();
		int C = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
		sa_family_t fam = AF_UNIX;
		bind(C, (sockaddr*)&fam, sizeof(fam));
		sockaddr_un ca{}; socklen_t cl = sizeof(ca);
		getsockname(C, (sockaddr*)&ca, &cl);
		std::vector<int> fillers;
		long queued = 0;
		bool full = false;
		while (!full && fillers.size() < 256) {   // a filler stops on its own send buffer; a fresh one refused at once = C is full
			int f = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
			fillers.push_back(f);
			long mine = 0;
			while (sendto(f, "x", 1, MSG_DONTWAIT, (sockaddr*)&ca, cl) == 1) mine++;
			if (errno != EAGAIN) { std::perror("filler sendto"); return 2; }
			queued += mine;
			full = mine == 0;
		}
		if (!full) {
			std::printf("SKIP [receiver-full] could not fill the receiver's queue (max_dgram_qlen too large?)\n");
		} else {
			std::printf("receiver-full: %ld datagrams queued at the receiver by %zu other sockets\n", queued, fillers.size() - 1);
			srv.outbox.sendOrPush(replyTo(C, 'c'), srv.listener);
			CHECK(!srv.outbox.empty(), "[receiver-full] the direct send is refused and the reply is queued");
			srv.outbox.push(replyTo(B, 'b'));   // a reply to a live reader, behind the blocked head

			long calls0 = sendCalls;
			double t0 = nowMs();
			long passes = srv.run(400);
			double wall = nowMs() - t0;
			long calls = sendCalls - calls0;
			std::printf("receiver-full: %ld loop passes and %ld sendmmsg calls in %.0f ms while the receiver stays full\n", passes, calls, wall);
			// the gate allows one attempt per 10 ms (about 40, plus the wake-up each attempt's own edge causes); a spin is
			// tens of thousands, and load only lowers it
			CHECK(passes <= 400, "[receiver-full] the epoll loop does not spin: at most 400 passes in 400 ms");
			CHECK(calls <= 100, "[receiver-full] at most 100 send attempts in 400 ms (one per 10 ms gate)");
			CHECK(calls >= 5, "[receiver-full] the queued reply is still retried on the timer");
			int left = srv.outbox.retryTimeoutMs();
			std::printf("receiver-full: retryTimeoutMs() = %d\n", left);
			CHECK(left >= 0 && left <= 10, "[receiver-full] retryTimeoutMs() bounds the wait to 10 ms");

			// stop right after a refused attempt: the gate is armed, then the receiver reads its queue, and both queued
			// replies go out when the timer is due (not on an edge: the receiver's draining raises none)
			long callsBefore = sendCalls;
			srv.run(1000, [&] { return sendCalls > callsBefore; });
			int armed = srv.outbox.retryTimeoutMs();
			std::printf("receiver-full: right after a refused attempt, retryTimeoutMs() = %d\n", armed);
			CHECK(armed > 0 && armed <= 10, "[receiver-full] right after a refused attempt the next one waits up to 10 ms");
			char buf[64];
			while (recv(C, buf, sizeof(buf), MSG_DONTWAIT) >= 0) {}
			bool cGot = false, bGot = false;
			double d0 = nowMs();
			srv.run(1000, [&] { cGot = cGot || gotReply(C, 'c'); bGot = bGot || gotReply(B, 'b'); return cGot && bGot; });
			double lat = nowMs() - d0;
			std::printf("receiver-full: after the receiver drained, both replies arrived in %.1f ms\n", lat);
			CHECK(cGot && bGot, "[receiver-full] after the receiver drains, its reply and the one behind it arrive");
			CHECK(lat < 500, "[receiver-full] ... on the retry timer, well within 500 ms");
			CHECK(srv.outbox.empty() && srv.outbox.retryTimeoutMs() == -1, "[receiver-full] the queue is empty and the gate is off");
		}
		for (int f : fillers) close(f);
		close(C);
		close(B);
	}

	// 2. a client connected to the listener (mldr's) that stops reading: the listener's own send buffer fills. That
	//    EAGAIN is not gated (the kernel's EPOLLOUT at three quarters free is real), so the reply waits for the edge only
	{
		Server srv(dir + "/l2");
		int A = srv.client(), B = srv.client();
		long pushed = 0;
		while (srv.outbox.empty() && pushed < 100000) { srv.outbox.sendOrPush(replyTo(A, 'a'), srv.listener); pushed++; }
		std::printf("send-buffer-full: %ld replies to the unread client before the first one queued\n", pushed);
		srv.outbox.push(replyTo(B, 'b'));
		CHECK(!srv.outbox.sendMany(srv.listener), "[send-buffer-full] sendMany is refused");
		CHECK(srv.outbox.retryTimeoutMs() == -1, "[send-buffer-full] no retry gate: the next EPOLLOUT edge is honored at once");
		char buf[128];
		while (recv(A, buf, sizeof(buf), MSG_DONTWAIT) >= 0) {}
		CHECK(srv.outbox.sendMany(srv.listener) && srv.outbox.empty(), "[send-buffer-full] once the client reads, the next call sends everything");
		CHECK(gotReply(B, 'b'), "[send-buffer-full] the reply behind arrives");
		close(A);
		close(B);
	}

	std::printf(fails ? "FAILED\n" : "OK\n");
	return fails ? 1 : 0;
}
