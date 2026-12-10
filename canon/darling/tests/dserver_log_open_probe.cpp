// D331 host probe: darlingserver's dserver.log is opened once, below the prefix by descriptor, as a new file every time.
// run_dserver_log_open_test.sh cuts the tree's real dserver_frostline_log_open_beneath, its logFileFd and
// Log::openFile out of src/logging.cpp into log_open.inc. Built with -DOLD_OPEN for a tree without D331, it uses the open
// darlingserver did before (std::filesystem::create_directories + open by path, as in Log::_log's first call), so the same
// cases show the change. The race cases fork a live guest that re-plants at the name while the server opens.
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>
#include <atomic>
#include <filesystem>
#include <string>

#ifdef OLD_OPEN
static int log_open(const char* prefix) {
	std::filesystem::path path(std::string(prefix) + "/private/var/log/dserver.log");
	std::error_code ec;
	std::filesystem::create_directories(path.parent_path(), ec);
	return open(path.c_str(), O_WRONLY | O_APPEND | O_CREAT, S_IRUSR | S_IWUSR | S_IRGRP | S_IROTH);
}
#else
namespace DarlingServer {
struct Log {
	static void openFile(const std::string& prefix);
};
}
#include "log_open.inc"
static int log_open(const char* prefix) { return dserver_frostline_log_open_beneath(prefix); }
#endif

static void must(int r) { (void)r; }

static std::string base;
static int failures;

static std::string slurp(const std::string& p) {
	FILE* f = fopen(p.c_str(), "rb");
	if (!f) return "<none>";
	std::string s;
	char buf[4096];
	size_t n;
	while ((n = fread(buf, 1, sizeof(buf), f)) > 0) s.append(buf, n);
	fclose(f);
	return s;
}

static void spit(const std::string& p, const char* text) {
	FILE* f = fopen(p.c_str(), "wb");
	fputs(text, f);
	fclose(f);
}

static void check(const char* name, bool ok, const std::string& why) {
	printf("%s %s%s%s\n", ok ? "PASS" : "FAIL", name, ok ? "" : ": ", ok ? "" : why.c_str());
	if (!ok) failures++;
}

// a fresh prefix and an account-owned canary outside it
static std::string fresh(const char* name, std::string& canary) {
	std::string p = base + "/" + name + "/prefix";
	std::filesystem::create_directories(p);
	canary = base + "/" + name + "/canary";
	spit(canary, "canary\n");
	chmod(canary.c_str(), 0600);
	return p;
}

// open in a child with a deadline, so a FIFO that blocks the open is a failure, not a hang
static int open_and_write(const std::string& prefix, const char* line) {
	pid_t pid = fork();
	if (pid == 0) {
		alarm(5);
		int fd = log_open(prefix.c_str());
		if (fd < 0) _exit(3);
		if (write(fd, line, strlen(line)) < 0) _exit(4);
		_exit(0);
	}
	int status = 0;
	waitpid(pid, &status, 0);
	if (WIFSIGNALED(status)) return 100 + WTERMSIG(status);
	return WEXITSTATUS(status);
}

static bool regular_one_link(const std::string& p) {
	struct stat st;
	return lstat(p.c_str(), &st) == 0 && S_ISREG(st.st_mode) && st.st_nlink == 1;
}

int main(int argc, char** argv) {
	if (argc != 2) {
		fprintf(stderr, "usage: %s SCRATCH\n", argv[0]);
		return 2;
	}
	base = argv[1];
	std::string canary, log;

	{   // a new prefix: the folders and the file are made, a line lands in it
		std::string p = fresh("new", canary);
		log = p + "/private/var/log/dserver.log";
		int rc = open_and_write(p, "one\n");
		check("new-prefix-makes-the-log", rc == 0 && slurp(log) == "one\n" && regular_one_link(log), "rc=" + std::to_string(rc));
	}
	{   // the log that is there is kept as dserver.log.1; the server writes to a new file
		std::string p = fresh("keep", canary);
		std::filesystem::create_directories(p + "/private/var/log");
		log = p + "/private/var/log/dserver.log";
		spit(log, "old\n");
		int rc = open_and_write(p, "new\n");
		check("the-previous-log-is-kept-as-dot-1", rc == 0 && slurp(log) == "new\n" && slurp(log + ".1") == "old\n",
			"rc=" + std::to_string(rc) + " log=" + slurp(log) + " .1=" + slurp(log + ".1"));
	}
	{   // a folder at the name: moved away, the log is made
		std::string p = fresh("dir", canary);
		std::filesystem::create_directories(p + "/private/var/log/dserver.log/sub");
		log = p + "/private/var/log/dserver.log";
		int rc = open_and_write(p, "line\n");
		check("a-folder-at-the-name-is-moved-away", rc == 0 && regular_one_link(log) && slurp(log) == "line\n", "rc=" + std::to_string(rc));
	}
	{   // a listening socket at the name: replaced
		std::string p = fresh("sock", canary);
		std::filesystem::create_directories(p + "/private/var/log");
		log = p + "/private/var/log/dserver.log";
		int s = socket(AF_UNIX, SOCK_STREAM, 0);
		struct sockaddr_un a = {};
		a.sun_family = AF_UNIX;
		strncpy(a.sun_path, log.c_str(), sizeof(a.sun_path) - 1);
		must(bind(s, (struct sockaddr*)&a, sizeof(a)));
		must(listen(s, 1));
		int rc = open_and_write(p, "line\n");
		close(s);
		check("a-socket-at-the-name-is-replaced", rc == 0 && regular_one_link(log), "rc=" + std::to_string(rc));
	}
	{   // a link at the name to an account file: replaced, never written through
		std::string p = fresh("symlink", canary);
		std::filesystem::create_directories(p + "/private/var/log");
		log = p + "/private/var/log/dserver.log";
		must(symlink(canary.c_str(), log.c_str()));
		int rc = open_and_write(p, "line\n");
		check("a-link-at-the-name-is-not-followed", slurp(canary) == "canary\n" && regular_one_link(log) && slurp(log) == "line\n",
			"rc=" + std::to_string(rc) + " canary=" + slurp(canary));
	}
	{   // a hard link to an account file: replaced, the file is not appended to
		std::string p = fresh("hardlink", canary);
		std::filesystem::create_directories(p + "/private/var/log");
		log = p + "/private/var/log/dserver.log";
		must(link(canary.c_str(), log.c_str()));
		int rc = open_and_write(p, "line\n");
		check("a-hard-link-at-the-name-is-not-the-log", slurp(canary) == "canary\n" && regular_one_link(log),
			"rc=" + std::to_string(rc) + " canary=" + slurp(canary));
	}
	{   // a FIFO with nobody reading: the open does not block, the FIFO is replaced
		std::string p = fresh("fifo", canary);
		std::filesystem::create_directories(p + "/private/var/log");
		log = p + "/private/var/log/dserver.log";
		must(mkfifo(log.c_str(), 0644));
		int rc = open_and_write(p, "line\n");
		check("a-fifo-at-the-name-neither-blocks-nor-stays", rc == 0 && regular_one_link(log), "rc=" + std::to_string(rc));
	}
	{   // a FIFO with a reader (the guest holding it open): replaced, nothing reaches the reader
		std::string p = fresh("fifo-reader", canary);
		std::filesystem::create_directories(p + "/private/var/log");
		log = p + "/private/var/log/dserver.log";
		must(mkfifo(log.c_str(), 0644));
		int reader = open(log.c_str(), O_RDONLY | O_NONBLOCK);
		int rc = open_and_write(p, "secret\n");
		char buf[64];
		ssize_t got = read(reader, buf, sizeof(buf));
		close(reader);
		check("a-read-fifo-gets-nothing", got <= 0 && regular_one_link(log), "rc=" + std::to_string(rc) + " got=" + std::to_string(got));
	}
	{   // a link in place of a folder on the way: refused, nothing is made where it points
		const char* steps[] = { "log", "var", "private" };
		for (const char* step : steps) {
			std::string name = std::string("folder-") + step;
			std::string p = fresh(name.c_str(), canary);
			std::string away = base + "/" + name + "/away";
			std::filesystem::create_directories(away);
			std::string parent = p;
			if (strcmp(step, "private")) parent += "/private";
			if (!strcmp(step, "log")) parent += "/var";
			std::filesystem::create_directories(parent);
			must(symlink(away.c_str(), (parent + "/" + step).c_str()));
			int rc = open_and_write(p, "line\n");
			bool empty = std::filesystem::is_empty(away);
			check(("a-linked-" + std::string(step) + "-folder-is-refused").c_str(), rc != 0 && empty,
				"rc=" + std::to_string(rc) + " made-in-target=" + (empty ? "no" : "yes"));
		}
	}
	{   // the descriptor is kept: a link planted after the open does not move the writes
		std::string p = fresh("after", canary);
		log = p + "/private/var/log/dserver.log";
		int fd = log_open(p.c_str());
		std::string moved = log + ".away";
		must(rename(log.c_str(), moved.c_str()));
		must(symlink(canary.c_str(), log.c_str()));
		ssize_t w = fd >= 0 ? write(fd, "late\n", 5) : -1;
		if (fd >= 0) close(fd);
		check("a-link-planted-after-the-open-moves-nothing", w == 5 && slurp(canary) == "canary\n" && slurp(moved) == "late\n",
			"w=" + std::to_string(w) + " canary=" + slurp(canary));
	}
	{   // a live guest re-planting at the name while the server opens (a generation >= 2 server on a prefix whose guest
		// escaped the kill): no open may ever be the canary's inode; with nothing planted at a given moment there is a log
		const char* modes[] = { "symlink-replant", "hardlink-replant", "hardlink-then-drop" };
		const int n = 20000;
		for (int mode = 0; mode < 3; ++mode) {
			std::string p = fresh((std::string("race-") + modes[mode]).c_str(), canary);
			std::filesystem::create_directories(p + "/private/var/log");
			log = p + "/private/var/log/dserver.log";
			pid_t guest = fork();
			if (guest == 0) {
				for (;;) {
					if (mode == 0) { unlink(log.c_str()); must(symlink(canary.c_str(), log.c_str())); }
					else if (mode == 1) { unlink(log.c_str()); must(link(canary.c_str(), log.c_str())); }
					else { must(link(canary.c_str(), log.c_str())); unlink(log.c_str()); }
				}
			}
			struct stat cs;
			stat(canary.c_str(), &cs);
			int opened = 0, on_canary = 0;
			for (int i = 0; i < n; i++) {
				int fd = log_open(p.c_str());
				if (fd < 0) continue;
				opened++;
				struct stat fs;
				if (fstat(fd, &fs) == 0 && fs.st_dev == cs.st_dev && fs.st_ino == cs.st_ino) {
					if (!on_canary++) must(write(fd, "LEAK\n", 5));
				}
				close(fd);
			}
			kill(guest, SIGKILL);
			waitpid(guest, nullptr, 0);
			check((std::string("a-live-guest-never-gets-the-log-") + modes[mode]).c_str(),
				on_canary == 0 && slurp(canary) == "canary\n",
				std::to_string(on_canary) + " of " + std::to_string(n) + " opens were the canary (" + std::to_string(opened) + " opened)");
		}
	}
#ifndef OLD_OPEN
	{   // Log::openFile keeps the first descriptor: a second call closes its own and leaks nothing
		std::string p1 = fresh("openfile-1", canary), p2 = fresh("openfile-2", canary);
		auto fds = []() { int k = 0; DIR* d = opendir("/proc/self/fd"); while (readdir(d)) k++; closedir(d); return k; };
		DarlingServer::Log::openFile(p1);
		int first = logFileFd.load();
		int before = fds();
		DarlingServer::Log::openFile(p2);
		int after = fds();
		struct stat a, b;
		bool same = first >= 0 && fstat(first, &a) == 0 && stat((p1 + "/private/var/log/dserver.log").c_str(), &b) == 0 &&
			a.st_ino == b.st_ino && logFileFd.load() == first;
		check("open-file-keeps-the-first-descriptor", same && after == before,
			"first=" + std::to_string(first) + " now=" + std::to_string(logFileFd.load()) + " fds " + std::to_string(before) + "->" + std::to_string(after));
	}
#endif
	printf("%s %d failure(s)\n", failures ? "FAIL" : "PASS", failures);
	return failures ? 1 : 0;
}
