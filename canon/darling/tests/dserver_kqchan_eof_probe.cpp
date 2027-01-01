// D474 + D475 host probe: MessageQueue::receiveMany() (src/message.cpp, compiled unchanged)
//   - stops cleanly on EOF of a connected SOCK_SEQPACKET peer while preserving any message sent before close (D474)
//   - drops MSG_TRUNC and MSG_CTRUNC messages without queuing them or leaking received file descriptors (D475)
//   - survives ENOMEM and ENOBUFS from recvmmsg() without throwing and keeps readiness for retry (D475)
// Usage: dserver_kqchan_eof_probe DIR
#include <darlingserver/message.hpp>
#include <atomic>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <vector>

using namespace DarlingServer;

static std::atomic<int> injectErrno{0};

extern "C" int __real_recvmmsg(int fd, struct mmsghdr* v, unsigned int n, int f, struct timespec* t);
extern "C" int __wrap_recvmmsg(int fd, struct mmsghdr* v, unsigned int n, int f, struct timespec* t) {
	int err = injectErrno.exchange(0);
	if (err != 0) {
		errno = err;
		return -1;
	}
	return __real_recvmmsg(fd, v, n, f, t);
}

static int countOpenFds() {
	DIR* d = opendir("/proc/self/fd");
	if (!d) return -1;
	int count = 0;
	while (struct dirent* e = readdir(d)) {
		if (e->d_name[0] >= '0' && e->d_name[0] <= '9') {
			count++;
		}
	}
	closedir(d);
	return count;
}

static bool sendWithFds(int sock, const sockaddr_un* dst, size_t payloadLen, const std::vector<int>& fds) {
	std::vector<char> payload(payloadLen, 'A');
	struct iovec iov = { payload.data(), payload.size() };
	std::vector<char> cbuf(fds.empty() ? 0 : CMSG_SPACE(sizeof(int) * fds.size()), 0);
	struct msghdr hdr{};
	hdr.msg_name = const_cast<sockaddr_un*>(dst);
	hdr.msg_namelen = dst ? sizeof(*dst) : 0;
	hdr.msg_iov = &iov;
	hdr.msg_iovlen = 1;
	if (!fds.empty()) {
		hdr.msg_control = cbuf.data();
		hdr.msg_controllen = cbuf.size();
		struct cmsghdr* cmsg = CMSG_FIRSTHDR(&hdr);
		cmsg->cmsg_level = SOL_SOCKET;
		cmsg->cmsg_type = SCM_RIGHTS;
		cmsg->cmsg_len = CMSG_LEN(sizeof(int) * fds.size());
		std::memcpy(CMSG_DATA(cmsg), fds.data(), sizeof(int) * fds.size());
	}
	return sendmsg(sock, &hdr, 0) == static_cast<ssize_t>(payloadLen);
}

int main(int argc, char** argv) {
	if (argc < 2) {
		std::fprintf(stderr, "usage: %s DIR\n", argv[0]);
		return 2;
	}
	bool ok = true;
	auto check = [&](bool cond, const char* name) {
		std::printf("%s %s\n", cond ? "PASS" : "FAIL", name);
		if (!cond) ok = false;
	};

	// 1. D474: connected SOCK_SEQPACKET peer sends one message then closes
	{
		int sp[2];
		if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, sp) != 0) {
			std::perror("socketpair");
			return 2;
		}
		fcntl(sp[0], F_SETFL, O_NONBLOCK);
		MessageQueue q;
		bool sent = sendWithFds(sp[1], nullptr, 32, {});
		close(sp[1]);
		alarm(5);
		int rounds = 0;
		while (q.receiveMany(sp[0], true)) {
			if (++rounds > 16) break;
		}
		alarm(0);
		int got = 0;
		size_t gotLen = 0;
		while (auto m = q.pop()) {
			got++;
			gotLen = m->data().size();
		}
		bool again = q.receiveMany(sp[0], true);
		check(sent && rounds == 0 && got == 1 && gotLen == 32 && !again && q.empty(),
			"seqpacket-eof-preserves-last-message-and-stops");
		close(sp[0]);
	}

	// 2. D474: connected SOCK_SEQPACKET peer closes with no pending messages
	{
		int sp[2];
		if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, sp) != 0) {
			std::perror("socketpair");
			return 2;
		}
		fcntl(sp[0], F_SETFL, O_NONBLOCK);
		close(sp[1]);
		MessageQueue q;
		alarm(5);
		bool more = q.receiveMany(sp[0], true);
		alarm(0);
		check(!more && q.empty(), "seqpacket-eof-empty-peer-stops-immediately");
		close(sp[0]);
	}

	// 3. D475: MSG_TRUNC drops oversized datagram, subsequent normal message arrives
	{
		sockaddr_un addr{};
		addr.sun_family = AF_UNIX;
		std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s/trunc.sock", argv[1]);
		int srv = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
		int cli = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
		int pass = 1;
		setsockopt(srv, SOL_SOCKET, SO_PASSCRED, &pass, sizeof(pass));
		if (bind(srv, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
			std::perror("bind");
			return 2;
		}
		Message probeMsg;
		size_t oversize = probeMsg.data().size() + 256;
		int fdsBefore = countOpenFds();
		int p[2];
		if (pipe2(p, O_CLOEXEC) != 0) return 2;
		bool s1 = sendWithFds(cli, &addr, oversize, { p[0] });
		bool s2 = sendWithFds(cli, &addr, 24, {});
		close(p[0]);
		close(p[1]);
		MessageQueue q;
		q.receiveMany(srv, false);
		int got = 0;
		size_t gotLen = 0;
		while (auto m = q.pop()) {
			got++;
			gotLen = m->data().size();
		}
		int fdsAfter = countOpenFds();
		check(s1 && s2 && got == 1 && gotLen == 24 && fdsBefore == fdsAfter,
			"dgram-msg-trunc-dropped-without-fd-leak");
		close(cli);
		close(srv);
	}

	// 4. D475: MSG_CTRUNC drops message whose SCM_RIGHTS overflow control buffer without leaking fds
	{
		sockaddr_un addr{};
		addr.sun_family = AF_UNIX;
		std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s/ctrunc.sock", argv[1]);
		int srv = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
		int cli = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
		int pass = 1;
		setsockopt(srv, SOL_SOCKET, SO_PASSCRED, &pass, sizeof(pass));
		if (bind(srv, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
			std::perror("bind");
			return 2;
		}
		int fdsBefore = countOpenFds();
		std::vector<int> manyFds;
		for (int i = 0; i < 16; ++i) {
			int p[2];
			if (pipe2(p, O_CLOEXEC) != 0) return 2;
			manyFds.push_back(p[0]);
			close(p[1]);
		}
		bool s1 = sendWithFds(cli, &addr, 16, manyFds);
		bool s2 = sendWithFds(cli, &addr, 20, {});
		for (int fd : manyFds) close(fd);
		MessageQueue q;
		q.receiveMany(srv, false);
		int got = 0;
		size_t gotLen = 0;
		while (auto m = q.pop()) {
			got++;
			gotLen = m->data().size();
		}
		int fdsAfter = countOpenFds();
		check(s1 && s2 && got == 1 && gotLen == 20 && fdsBefore == fdsAfter,
			"dgram-msg-ctrunc-dropped-without-fd-leak");
		close(cli);
		close(srv);
	}

	// 5. D475: ENOMEM and ENOBUFS on recvmmsg do not throw and leave readiness for retry
	{
		int sp[2];
		if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, sp) != 0) return 2;
		fcntl(sp[0], F_SETFL, O_NONBLOCK);
		sendWithFds(sp[1], nullptr, 40, {});
		MessageQueue q;
		bool survived = true;
		bool more1 = false, more2 = false;
		try {
			injectErrno.store(ENOMEM);
			more1 = q.receiveMany(sp[0], true);
			injectErrno.store(ENOBUFS);
			more2 = q.receiveMany(sp[0], true);
			q.receiveMany(sp[0], true);
		} catch (...) {
			survived = false;
		}
		int got = 0;
		size_t gotLen = 0;
		while (auto m = q.pop()) {
			got++;
			gotLen = m->data().size();
		}
		check(survived && more1 && more2 && got == 1 && gotLen == 40,
			"recvmmsg-enomem-enobufs-survives-and-retries");
		close(sp[0]);
		close(sp[1]);
	}

	return ok ? 0 : 1;
}
