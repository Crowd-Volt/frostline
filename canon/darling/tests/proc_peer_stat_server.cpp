/* D351 host probe, darlingserver half: the real internal-include/darlingserver/peer_stat.hpp (parse and pidfd pin) against
 * canned stat lines and live child processes, and the bridge that answers the client half's dserver_rpc_proc_peer_stat
 * the way Call::ProcPeerStat does (registry lookup, then PeerStat::lookup, ESRCH and zero fields for anything else).
 * Built by run_proc_peer_stat_test.sh; FL_NO_D351 = the tree has no D351 (the client half then shows the old answer). */
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <map>
#include <poll.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); exit(1); } } while (0)

struct Entry {
	pid_t pid;
	int fd;
	bool dead;
	pid_t id() const { return pid; }
	bool isDead() const { return dead; }
	int lifetimeFD() const { return fd; }
};

static std::map<int, Entry> registry;   // NSID -> entry, as processRegistry().lookupEntryByNSID
extern "C" {
int fl_rpc_calls = 0;
}

extern "C" void fl_register(int pid, int fd) { registry[pid] = Entry{pid, fd, false}; }
extern "C" void fl_unregister(int pid) { registry.erase(pid); }

#ifndef FL_NO_D351
#include <darlingserver/peer_stat.hpp>
using DarlingServer::PeerStat::Fields;
namespace PeerStat = DarlingServer::PeerStat;

/* Call::ProcPeerStat::processCall, minus the transport and the caller's own registration */
extern "C" int dserver_rpc_proc_peer_stat(int32_t pid, uint64_t* comm_lo, uint64_t* comm_hi, uint8_t* state, int32_t* ppid,
		int32_t* pgid, int32_t* sid, int32_t* tty_nr, int64_t* priority, int64_t* nice, uint64_t* starttime) {
	fl_rpc_calls++;
	int code = -ESRCH;
	Fields fields;
	auto it = registry.find(pid);
	if (it != registry.end()) {
		code = PeerStat::lookup(&it->second, fields);
	}
	if (code != 0) {
		code = -ESRCH;
		fields = Fields();
	}
	uint64_t comm[2] = {0, 0};
	memcpy(comm, fields.comm, sizeof(comm));
	*comm_lo = comm[0]; *comm_hi = comm[1]; *state = (uint8_t)fields.state; *ppid = fields.ppid; *pgid = fields.pgid;
	*sid = fields.sid; *tty_nr = fields.ttyNr; *priority = fields.priority; *nice = fields.nice; *starttime = fields.starttime;
	return code;
}

static bool zero(const Fields& f) {
	for (char c : f.comm) {
		if (c) return false;
	}
	return !f.state && !f.ppid && !f.pgid && !f.sid && !f.ttyNr && !f.priority && !f.nice && !f.starttime;
}

static bool same(const Fields& a, const Fields& b) {
	return !memcmp(a.comm, b.comm, sizeof(a.comm)) && a.state == b.state && a.ppid == b.ppid && a.pgid == b.pgid &&
		a.sid == b.sid && a.ttyNr == b.ttyNr && a.priority == b.priority && a.nice == b.nice && a.starttime == b.starttime;
}

/* the fields read independently (sscanf after the last ')'), to compare the header's parse with */
static Fields independent(pid_t pid) {
	char path[64], line[2048];
	snprintf(path, sizeof(path), "/proc/%d/stat", (int)pid);
	FILE* f = fopen(path, "re");
	CHECK(f && fgets(line, sizeof(line), f));
	fclose(f);
	Fields out;
	char* open = strchr(line, '(');
	char* close = strrchr(line, ')');
	CHECK(open && close && close > open);
	size_t n = (size_t)(close - open - 1);
	memcpy(out.comm, open + 1, n < 15 ? n : 15);
	long long prio, nice;
	unsigned long long start;
	int ppid, pgid, sid, tty;
	char st;
	CHECK(sscanf(close + 1, " %c %d %d %d %d %*d %*u %*u %*u %*u %*u %*u %*u %*d %*d %lld %lld %*d %*d %llu", &st, &ppid, &pgid,
		&sid, &tty, &prio, &nice, &start) == 8);
	out.state = st; out.ppid = ppid; out.pgid = pgid; out.sid = sid; out.ttyNr = tty;
	out.priority = prio; out.nice = nice; out.starttime = start;
	return out;
}

static int pidfd_of(pid_t pid) {
	int fd = (int)syscall(SYS_pidfd_open, pid, 0);
	CHECK(fd >= 0);
	return fd;
}

/* a child that waits for its pipe to close (state S), named `name` */
static pid_t sleeper(const char* name, int* release) {
	int p[2];
	CHECK(pipe(p) == 0);
	pid_t pid = fork();
	CHECK(pid >= 0);
	if (pid == 0) {
		for (int fd = 3; fd < 1024; fd++) {   // no copy of another sleeper's pipe: each ends when its own closes
			if (fd != p[0]) close(fd);
		}
		prctl(PR_SET_NAME, name, 0, 0, 0);
		char c;
		while (read(p[0], &c, 1) < 0 && errno == EINTR) {}
		_exit(0);
	}
	close(p[0]);
	*release = p[1];
	for (int i = 0; i < 1000; i++) {   // until the child has named itself
		char path[64], line[256] = {0};
		snprintf(path, sizeof(path), "/proc/%d/comm", (int)pid);
		FILE* f = fopen(path, "re");
		if (f) {
			fgets(line, sizeof(line), f);
			fclose(f);
		}
		if (!strncmp(line, name, strlen(name)) && line[strlen(name)] == '\n') return pid;
		usleep(1000);
	}
	CHECK(!"the child never named itself");
	return -1;
}

static void wait_exited(int pidfd) {
	struct pollfd p = { pidfd, POLLIN, 0 };
	CHECK(poll(&p, 1, 5000) == 1);
}

static double now_us() {
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e6 + t.tv_nsec / 1e3;
}

static void parse_rules() {
	Fields f;
	/* a plain line; negative priority and nice; tty and a 64-bit start */
	CHECK(PeerStat::parse("123 (cat) S 1 120 119 34816 120 4194304 100 0 0 0 1 2 0 0 -2 -5 1 0 18446744073709551615 1000 50\n",
		123, f));
	CHECK(!strcmp(f.comm, "cat") && f.state == 'S' && f.ppid == 1 && f.pgid == 120 && f.sid == 119 && f.ttyNr == 34816);
	CHECK(f.priority == -2 && f.nice == -5 && f.starttime == UINT64_MAX);
	/* comm is guest-controlled and may hold ") S 1 2 3 ": the fields come after the LAST ')' */
	CHECK(PeerStat::parse("77 (a) S 1 2 3 ) R 5 6 7 8 9 10 11 12 13 14 15 16 17 18 20 3 1 0 555 0\n", 77, f));
	CHECK(!strcmp(f.comm, "a) S 1 2 3 ") && f.state == 'R' && f.ppid == 5 && f.pgid == 6 && f.sid == 7 && f.ttyNr == 8);
	CHECK(f.priority == 20 && f.nice == 3 && f.starttime == 555);
	/* comm at most 15 bytes and NUL-terminated (the kernel's TASK_COMM_LEN), whatever the text holds */
	CHECK(PeerStat::parse("9 (abcdefghijklmnopqrstu) S 1 2 3 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 7 0\n", 9, f));
	CHECK(!strcmp(f.comm, "abcdefghijklmno") && f.starttime == 7);
	/* no answer from a line that is another pid's, cut short, or malformed: never a partial one */
	const char* bad[] = {
		"124 (cat) S 1 120 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 555 0\n",        // another pid's
		"123 (cat) S 1 120 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 555",             // cut inside starttime
		"123 (cat) S 1 120 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 ",                // cut before starttime
		"123 (cat S 1 120 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 555 0\n",          // no ')'
		"123 (cat) S 1 x 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 555 0\n",           // not a number
		"123 (cat) S 99999999999 120 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 555 0\n", // ppid past 32 bits
		"123 (cat)  1 120 119 0 120 0 0 0 0 0 0 0 0 0 20 0 1 0 555 0\n",          // no state
		"",
	};
	for (const char* line : bad) {
		CHECK(!PeerStat::parse(line, 123, f));
		CHECK(zero(f));
	}
	/* the live line of this process, against an independent read */
	char text[PeerStat::readSize];
	CHECK(PeerStat::readStat(getpid(), text, sizeof(text)));
	CHECK(PeerStat::parse(text, getpid(), f));
	Fields mine = independent(getpid());
	CHECK(!strcmp(f.comm, mine.comm) && f.ppid == mine.ppid && f.pgid == mine.pgid && f.sid == mine.sid);
	CHECK(f.nice == mine.nice && f.priority == mine.priority && f.starttime == mine.starttime);
	puts("PASS server parse: the nine fields, comm to the last paren, bounded comm, no partial answer");
}

static void pin_rules() {
	Fields f;
	int releaseA, releaseB;
	pid_t a = sleeper("peerA", &releaseA), b = sleeper("peerB", &releaseB);
	int fdA = pidfd_of(a), fdB = pidfd_of(b);
	auto read = PeerStat::readStat;

	/* a live registered process: its fields, as /proc says */
	Entry live{a, fdA, false};
	CHECK(PeerStat::lookup(&live, f) == 0);
	CHECK(same(f, independent(a)));
	CHECK(!strcmp(f.comm, "peerA") && f.ppid == getpid() && f.state == 'S');

	/* everything else: -ESRCH and every field 0 */
	int pipefd[2];
	CHECK(pipe(pipefd) == 0);
	Entry refused[] = {
		{a, fdA, true},        // retired entry
		{a, -1, false},        // no lifetime descriptor
		{a, pipefd[0], false}, // a client lifetime pipe, not a pidfd
		{a, fdB, false},       // the pidfd names another live process
		{b, fdA, false},
	};
	for (const Entry& e : refused) {
		CHECK(PeerStat::lookup(&e, f) == -ESRCH);
		CHECK(zero(f));
	}
	CHECK(PeerStat::lookup((const Entry*)nullptr, f) == -ESRCH && zero(f));   // no entry (host pid, other device, unknown)

	/* Darling's container mode (/proc's pids are not the guests'): never answered */
	DarlingServer::Identity::guestLevel() = 1;
	CHECK(PeerStat::lookup(&live, f) == -ESRCH && zero(f));
	DarlingServer::Identity::guestLevel() = 0;

	/* the process exits between the read and the answer: the second pin refuses what was read */
	int releaseC;
	pid_t c = sleeper("peerC", &releaseC);
	int fdC = pidfd_of(c);
	Entry racing{c, fdC, false};
	bool read_once = false;
	auto read_then_die = [&](pid_t pid, char* buffer, size_t size) {
		bool ok = read(pid, buffer, size);
		kill(c, SIGKILL);
		wait_exited(fdC);
		read_once = true;
		return ok;
	};
	CHECK(PeerStat::lookup(&racing, f, read_then_die, PeerStat::pinned<Entry>) == -ESRCH && zero(f) && read_once);

	/* an exited process: as a zombie (not reaped), then reaped, then its pid number on another live process (a reused pid:
	 * the entry's pidfd still names the dead one) */
	CHECK(PeerStat::lookup(&racing, f) == -ESRCH && zero(f));
	CHECK(waitpid(c, nullptr, 0) == c);
	CHECK(PeerStat::lookup(&racing, f) == -ESRCH && zero(f));
	Entry reused{b, fdC, false};
	CHECK(PeerStat::lookup(&reused, f) == -ESRCH && zero(f));

	/* an exited entry costs no file read */
	int reads = 0;
	auto counting = [&](pid_t pid, char* buffer, size_t size) { reads++; return read(pid, buffer, size); };
	Entry dead{c, fdC, false};
	CHECK(PeerStat::lookup(&dead, f, counting, PeerStat::pinned<Entry>) == -ESRCH && reads == 0);

	/* timing: a registered process, a pid with no entry (the host's, another device's, one that does not exist: one path),
	 * a retired entry */
	const int n = 4000;
	Entry retired{a, fdA, true};
	double t0 = now_us();
	for (int i = 0; i < n; i++) PeerStat::lookup(&live, f);
	double t1 = now_us();
	for (int i = 0; i < n; i++) PeerStat::lookup((const Entry*)nullptr, f);
	double t2 = now_us();
	for (int i = 0; i < n; i++) PeerStat::lookup(&retired, f);
	double t3 = now_us();
	printf("ROW server_lookup_us registered=%.2f unregistered=%.3f retired=%.3f n=%d\n", (t1 - t0) / n, (t2 - t1) / n,
		(t3 - t2) / n, n);

	close(releaseA); close(releaseB); close(releaseC);
	waitpid(a, nullptr, 0); waitpid(b, nullptr, 0);
	close(fdA); close(fdB); close(fdC); close(pipefd[0]); close(pipefd[1]);
	puts("PASS server pin: only a live registered process whose pidfd names it; dead, zombie, reaped, reused, raced, "
		"unpinned and container-mode lookups are ESRCH with every field 0");
}

extern "C" int fl_server_tests(void) {
	parse_rules();
	pin_rules();
	return 0;
}
#else
extern "C" int fl_server_tests(void) {
	puts("FAIL the tree has no internal-include/darlingserver/peer_stat.hpp (D351)");
	return 1;
}
#endif
