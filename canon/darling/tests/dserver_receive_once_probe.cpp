// The server's queue (src/message.cpp, compiled unchanged) receives until fewer messages come than it asked for, and none is lost: the loop is the
// server's own, an epoll set with the listener edge-triggered. Eight senders send 20,000 numbered messages each in bursts of random length.
// Usage: dserver_receive_once_probe DIR (a private directory for the socket)
#include <darlingserver/message.hpp>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

using namespace DarlingServer;
static std::atomic<long> receives{0};
extern "C" int __real_recvmmsg(int fd, struct mmsghdr* v, unsigned int n, int f, struct timespec* t);
extern "C" int __wrap_recvmmsg(int fd, struct mmsghdr* v, unsigned int n, int f, struct timespec* t) {
	receives++;
	return __real_recvmmsg(fd, v, n, f, t);
}

int main(int argc, char** argv) {
	const uint32_t senders = 8, each = 20000;
	sockaddr_un a{};
	a.sun_family = AF_UNIX;
	std::snprintf(a.sun_path, sizeof(a.sun_path), "%s/s", argv[1]);
	int listener = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0), ep = epoll_create1(EPOLL_CLOEXEC), pass = 1;
	setsockopt(listener, SOL_SOCKET, SO_PASSCRED, &pass, sizeof(pass));
	if (bind(listener, (sockaddr*)&a, sizeof(a)) != 0) { std::perror("bind"); return 2; }
	epoll_event e{};
	e.events = EPOLLIN | EPOLLET;
	epoll_ctl(ep, EPOLL_CTL_ADD, listener, &e);
	MessageQueue inbox;
	std::vector<uint32_t> next(senders + 1, 0);
	long got = 0, wrong = 0, silent = 0;
	auto take = [&](long most) {
		bool canRead = false;
		while (got < most) {
			if (canRead) {
				canRead = inbox.receiveMany(listener);
				while (auto m = inbox.pop()) {
					uint32_t n[2];
					std::memcpy(n, m->data().data(), sizeof(n));
					wrong += m->data().size() != sizeof(n) || n[0] > senders || next[n[0]]++ != n[1];
					got++;
				}
				continue;
			}
			int r = epoll_wait(ep, &e, 1, 3000);
			if (r <= 0) { silent++; break; }
			canRead = true;
		}
	};
	int alone = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	connect(alone, (sockaddr*)&a, sizeof(a));
	for (uint32_t i = 0; i < 1000; i++) {
		uint32_t n[2] = { senders, i };
		send(alone, n, sizeof(n), 0);
		take(i + 1);
	}
	std::printf("%s one message that comes alone is one receive: %ld receives for 1000\n", receives <= 1000 && !wrong && !silent ? "PASS" : "FAIL", receives.load());
	bool ok = receives <= 1000 && !wrong && !silent;
	// more than one receive asks for (16) are there before the first one, and none comes after them: nothing else would say that some are left
	uint32_t waiting = 0;
	for (; waiting < 40; waiting++) {
		uint32_t n[2] = { senders, 1000 + waiting };
		if (send(alone, n, sizeof(n), MSG_DONTWAIT) < 0) break;
	}
	take(1000 + waiting);
	bool all = got == 1000 + waiting && !wrong && !silent;
	if (waiting <= 16) std::printf("SKIP this Linux lets only %u messages wait (net.unix.max_dgram_qlen)\n", waiting);
	else std::printf("%s all that wait are received at once: %ld of %u\n", all ? "PASS" : "FAIL", got - 1000, waiting);
	ok = ok && all;
	std::vector<std::thread> t;
	for (uint32_t s = 0; s < senders; s++) t.emplace_back([=] {
		int c = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
		connect(c, (sockaddr*)&a, sizeof(a));
		unsigned seed = s;
		for (uint32_t i = 0; i < each; i++) {
			uint32_t n[2] = { s, i };
			send(c, n, sizeof(n), 0);
			if (rand_r(&seed) % 40 == 0) usleep(rand_r(&seed) % 120);
		}
	});
	const long before = got;
	take(before + (long)senders * each);
	for (auto& x : t) x.join();
	ok = ok && got == before + (long)senders * each && !wrong && !silent;
	std::printf("%s eight senders in bursts: %ld messages, %ld out of order, %ld waits in vain\n", ok ? "PASS" : "FAIL", got - before, wrong, silent);
	return !ok;
}
