// D462: the shared mappings of a process, asked of Linux one by one, against the lines of its /proc/<pid>/maps (0BSD). The tree's own procmap.hpp, compiled alone.
#include <darlingserver/procmap.hpp>
#include <algorithm>
#include <csignal>
#include <cstdlib>
#include <ctime>
#include <string>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <vector>

static std::vector<std::string> seen(pid_t pid, bool text) {
	std::vector<std::string> all;
	bool ok = dserverSharedRegions(pid, [&](const struct dserver_procmap_query& q) {
		char one[256];
		snprintf(one, sizeof(one), "%lx-%lx flags %lx offset %lx %x:%x %lu", (long)q.vma_start, (long)q.vma_end, (long)q.vma_flags, (long)q.vma_offset, q.dev_major, q.dev_minor, (long)q.inode);
		all.push_back(one);
	}, text);
	if (!ok) all.push_back("cannot be read");
	return all;
}

int main() {
	int to[2], back[2], differ = 0, regions = 0;
	long page = sysconf(_SC_PAGESIZE);
	char c = 0;
	if (pipe(to) || pipe(back)) return 2;
	pid_t child = fork();
	if (child == 0) {   // it maps, unmaps and protects; one step at each word
		prctl(PR_SET_PDEATHSIG, SIGKILL);
		std::vector<std::pair<char*, long>> mine;
		unsigned seed = 462;
		int file = open("/proc/self/exe", O_RDONLY);
		for (int i = 0; i < 2000; i++) mmap(nullptr, page, i % 2 ? PROT_READ : PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);   // a process has many
		while (read(to[0], &c, 1) == 1) {
			for (int k = 0; k < 6; k++) {
				long pages = 1 + rand_r(&seed) % 20;
				int kind = rand_r(&seed) % 8;
				if (kind < 5) {
					int fd = kind == 0 ? file : kind == 1 ? -1 : memfd_create("a name with a space\nand a line", 0);
					if (kind > 1 && ftruncate(fd, 64 * page)) _exit(3);
					int protection = kind == 0 ? PROT_READ : rand_r(&seed) % 8;
					char* at = (char*)mmap(nullptr, pages * page, protection, (kind == 4 ? MAP_PRIVATE : MAP_SHARED) | (fd < 0 ? MAP_ANONYMOUS : 0), fd, fd < 0 ? 0 : (rand_r(&seed) % 4) * page);
					if (at != MAP_FAILED) mine.push_back({ at, pages });
					if (fd >= 0 && fd != file) close(fd);
				} else if (!mine.empty()) {
					auto& [at, pages] = mine[rand_r(&seed) % mine.size()];
					long from = rand_r(&seed) % pages;
					if (kind == 5) munmap(at + from * page, page); else mprotect(at + from * page, page, rand_r(&seed) % 2 ? PROT_READ : PROT_NONE);
				}
			}
			if (write(back[1], &c, 1) != 1) break;
		}
		_exit(0);
	}
	for (int i = 0; i < 400; i++) {
		if (write(to[1], &c, 1) != 1 || read(back[0], &c, 1) != 1) { printf("FAIL the other process has ended\n"); return 1; }
		auto asked = seen(child, false), text = seen(child, true);
		regions += text.size();
		if (asked != text && differ++ < 3) printf("differ after step %d: %zu asked, %zu in the text\n", i, asked.size(), text.size());
	}
	// the processor's time of this thread, and the best of ten turns each: the clock on the wall counts what else the machine does
	auto took = [&](bool text) {
		timespec a, b;
		clock_gettime(CLOCK_THREAD_CPUTIME_ID, &a);
		for (int i = 0; i < 20; i++) seen(child, text);
		clock_gettime(CLOCK_THREAD_CPUTIME_ID, &b);
		return ((b.tv_sec - a.tv_sec) * 1e9 + b.tv_nsec - a.tv_nsec) / 20e3;
	};
	double text = took(true), asked = took(false);
	for (int turn = 1; turn < 10; turn++) {
		text = std::min(text, took(true));
		asked = std::min(asked, took(false));
	}
	kill(child, SIGKILL);
	waitpid(child, nullptr, 0);
	bool gone = seen(child, false) == seen(child, true);
	bool ok = !differ && regions > 4000 && gone && asked * 2 < text;
	printf("%s %d shared mappings of a process that changes them, asked one by one and read as text: %d of 400 steps differ; %.0f us against %.0f; a process that is gone: %s\n", ok ? "PASS" : "FAIL",
		regions, differ, asked, text, gone ? "the same" : "not the same");
	return !ok;
}
