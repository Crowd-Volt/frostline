// D362: a fault at a TPIDRRO site bound in the simulator shared cache, taken while another thread re-protects that page
// (the TLS guard's r-x -> rwx -> r-x patch of libdyld __tlv_get_addr), waits for r-x as D63 does for an image's own file.
// run_tpidrro_cached_reprotect_test.sh compiles the tree's real mldr elfcalls/tpidrro.c into this file. A private r-x
// mapping of a scratch file stands in for the cache: one site is bound in it the way tpidrro_prebind binds a cached site
// (bound_cached, bound_file_pc), and tpidrro_site_at is called against the live mapping, with the kernel's own
// PROCMAP_QUERY and process_vm_readv. Each case starts from an unrevoked binding and the page r-x. tpidrro.c's notes go to a
// pipe, so a case can require the wait's own line ("waited N x 100us, ...") or its absence, not only a time.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <time.h>
#include <unistd.h>

int mldr_diag_fd = -1; /* mldr.c's; main points it at a pipe the probe reads */
unsigned long long mldr_diag_dev, mldr_diag_ino;

#include "tpidrro.c"

#define PAGE 0x1000
#define SITE_OFF (PAGE + 0x674) /* the site's file offset: the second page, as libdyld +0x15674 in its cache page */

// the libdyld __tlv_get_addr site's pinned words, the last at the site, as the tree's generated pin table has them
// (run_tpidrro_cached_reprotect_test.sh reads them from tpidrro_emulation.c)
#ifndef PIN_WORDS
#error "build with -DPIN_WORDS=<the four pinned words>"
#endif
static const uint32_t words[4] = { PIN_WORDS };
static const uint32_t branch = 0x14000400; // what the TLS guard writes over the mrs: a b to its island

static char path[] = "/tmp/tpidrro-cached-XXXXXX";
static char path2[] = "/tmp/tpidrro-other-XXXXXX";
static unsigned char* map;
static uint64_t pc;
static int failures;
static int diag_rd = -1;

static double now_ms(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

static void map_cache(int fd)
{
	map = mmap(NULL, 2 * PAGE, PROT_READ | PROT_EXEC, MAP_PRIVATE, fd, 0);
	if (map == MAP_FAILED)
	{
		perror("mmap");
		exit(2);
	}
	pc = (uint64_t) (uintptr_t) (map + SITE_OFF);
}

// bind site 0 in "the cache" as tpidrro_prebind does for a cached site, from the live mapping
static void bind(void)
{
	struct procmap_query q;
	if (query(pc, &q) != 0)
	{
		perror("PROCMAP_QUERY");
		exit(2);
	}
	memset(&bound[0], 0, sizeof(bound[0]));
	bound[0].site = 0;
	bound[0].pc = pc;
	bound[0].image_base = (uint64_t) (uintptr_t) map;
	bound[0].vma_start = q.vma_start;
	bound[0].vma_end = q.vma_end;
	bound[0].vma_offset = q.vma_offset;
	bound[0].inode = q.inode;
	bound[0].dev_major = q.dev_major;
	bound[0].dev_minor = q.dev_minor;
	bound_image[0] = 0;
	bound_cached[0] = 1;
	bound_file_pc[0] = SITE_OFF;
	bound_nwords[0] = 4;
	memcpy(bound_words[0], words, sizeof(words));
	bound_pid = getpid();
	__atomic_store_n(&revoked[0], 0, __ATOMIC_SEQ_CST);
	__atomic_store_n(&bound_count, 1, __ATOMIC_RELEASE);
}

// the wait's line, if the last lookup wrote one
enum { NOTE_NONE, NOTE_ACCEPTED, NOTE_DECLINED_AT_BOUND, NOTE_DECLINED_EARLY };
static const char* const note_names[] = { "no wait line", "waited, accepted", "waited 500, declined", "waited <500, declined" };
static char note[256];

static int read_note(void)
{
	ssize_t n = read(diag_rd, note, sizeof(note) - 1);
	int waits = -1;
	char how[64] = "";
	note[n > 0 ? n : 0] = 0;
	if (n <= 0)
		return NOTE_NONE;
	note[strcspn(note, "\n")] = 0;
	if (sscanf(note, "darling: tpidrro-emulation bound page was being re-protected: waited %d x 100us, %63[^:]", &waits, how) != 2
			|| waits < 1 || waits > 500)
		return -1;
	if (strcmp(how, "r-x again") == 0)
		return NOTE_ACCEPTED;
	if (strcmp(how, "still not r-x") == 0)
		return waits == 500 ? NOTE_DECLINED_AT_BOUND : NOTE_DECLINED_EARLY;
	return -1;
}

static void check(const char* name, int got, int want, double ms, double min_ms, double max_ms, int want_note)
{
	int got_note = read_note();
	int ok = got == want && ms >= min_ms && ms <= max_ms && got_note == want_note;
	printf("%s %s: tpidrro_site_at=%d (want %d) in %.1f ms (want %.0f-%.0f), %s (want %s)%s%s\n", ok ? "PASS" : "FAIL", name,
		got, want, ms, min_ms, max_ms, got_note < 0 ? "an unexpected line" : note_names[got_note], note_names[want_note],
		note[0] ? ": " : "", note);
	failures += !ok;
}

static int lookup(double* ms)
{
	struct tpidrro_bound_site out;
	__atomic_store_n(&reprotect_noted, 0, __ATOMIC_RELAXED); // tpidrro.c notes the wait once per process: once per case here
	double t0 = now_ms();
	int r = tpidrro_site_at(pc, &out);
	*ms = now_ms() - t0;
	return r;
}

// the TLS guard's sequence on the site's page, in another thread: rwx, write the branch over the mrs, hold, then r-x
// again (or, for the cases that end the wait early, an anonymous mapping over the page, or no page at all)
enum { AFTER_RX, AFTER_ANON, AFTER_UNMAP };
struct guard
{
	int hold_ms;
	int write_branch;
	int after;
	volatile int writable;
};

static void* guard_thread(void* arg)
{
	struct guard* g = arg;
	unsigned char* page = map + PAGE;
	if (mprotect(page, PAGE, PROT_READ | PROT_WRITE | PROT_EXEC) != 0)
	{
		perror("mprotect rwx");
		exit(2);
	}
	if (g->write_branch)
		__atomic_store_n((uint32_t*) (uintptr_t) (pc - 8), branch, __ATOMIC_RELEASE);
	__atomic_store_n(&g->writable, 1, __ATOMIC_RELEASE);
	struct timespec ts = { g->hold_ms / 1000, (g->hold_ms % 1000) * 1000000L };
	nanosleep(&ts, NULL);
	if (g->after == AFTER_RX && mprotect(page, PAGE, PROT_READ | PROT_EXEC) != 0)
	{
		perror("mprotect back");
		exit(2);
	}
	if (g->after == AFTER_ANON
			&& mmap(page, PAGE, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) == MAP_FAILED)
	{
		perror("mmap anon");
		exit(2);
	}
	if (g->after == AFTER_UNMAP && munmap(page, PAGE) != 0)
	{
		perror("munmap");
		exit(2);
	}
	return NULL;
}

static int during_guard(int hold_ms, int write_branch, int after, double* ms)
{
	struct guard g = { hold_ms, write_branch, after, 0 };
	pthread_t t;
	pthread_create(&t, NULL, guard_thread, &g);
	while (!__atomic_load_n(&g.writable, __ATOMIC_ACQUIRE))
		;
	int r = lookup(ms);
	pthread_join(t, NULL);
	return r;
}

// put the page back to the file's bytes, r-x, and bind again
static void reset(int fd)
{
	munmap(map, 2 * PAGE);
	map_cache(fd);
	bind();
}

int main(void)
{
	double ms = 0;
	int r;
	int fd = mkstemp(path);
	if (fd < 0)
	{
		perror("mkstemp");
		return 2;
	}
	unlink(path);
	unsigned char file[2 * PAGE];
	memset(file, 0, sizeof(file));
	memcpy(file + SITE_OFF - 12, words, sizeof(words));
	if (write(fd, file, sizeof(file)) != (ssize_t) sizeof(file))
	{
		perror("write");
		return 2;
	}
	int fd2 = mkstemp(path2); // another file with the same bytes
	if (fd2 < 0 || write(fd2, file, sizeof(file)) != (ssize_t) sizeof(file))
	{
		perror("other file");
		return 2;
	}
	unlink(path2);
	int diag[2];
	struct stat st;
	if (pipe2(diag, O_CLOEXEC | O_NONBLOCK) != 0 || fstat(diag[1], &st) != 0)
	{
		perror("pipe");
		return 2;
	}
	diag_rd = diag[0];
	mldr_diag_fd = diag[1];
	mldr_diag_dev = st.st_dev;
	mldr_diag_ino = st.st_ino;
	maps_fd = open("/proc/self/maps", O_RDONLY | O_CLOEXEC);
	if (maps_fd < 0)
	{
		perror("/proc/self/maps");
		return 2;
	}
	map_cache(fd);
	bind();
	{
		struct procmap_query q;
		if (query(pc, &q) != 0)
		{
			printf("SKIP: PROCMAP_QUERY unavailable (errno %d): the emulation needs Linux 6.11+\n", errno);
			return 0;
		}
	}

	// "at once" is under 25 ms: a scheduler hiccup on a loaded runner stays under it, and a wait (500 sleeps of 100 us,
	// at least 50 ms) does not

	// the bound page as mapped: accepted at once
	r = lookup(&ms);
	check("bound-rx", r, 1, ms, 0, 25, NOTE_NONE);

	// a protection change elsewhere in the cache's mapping splits it; the site's page is still the file, r-x
	reset(fd);
	mprotect(map, PAGE, PROT_READ);
	r = lookup(&ms);
	check("split-elsewhere", r, 1, ms, 0, 25, NOTE_NONE);

	// the fault: the guard holds the page rwx for 20 ms and writes its branch over the mrs (not the faulting load); the
	// lookup waits (its own line says so) and accepts
	reset(fd);
	r = during_guard(20, 1, AFTER_RX, &ms);
	check("guard-window-20ms", r, 1, ms, 0, 200, NOTE_ACCEPTED);
	r = lookup(&ms);
	check("guard-window-after", r, 1, ms, 0, 25, NOTE_NONE);

	// held writable past the bound (1 s): declined after all 500 sleeps (each overshoots, so it ends well under the hold
	// but not at exactly 50 ms), and the image's binding revoked
	reset(fd);
	r = during_guard(1000, 0, AFTER_RX, &ms);
	check("held-writable-1s", r, TPIDRRO_SITE_MAPPING_CHANGED, ms, 45, 900, NOTE_DECLINED_AT_BOUND);
	r = lookup(&ms);
	check("revoked-after", r, TPIDRRO_SITE_REVOKED, ms, 0, 25, NOTE_NONE);

	// held rwx, then an anonymous mapping over the page 10 ms in: the wait stops at once, declined, revoked
	reset(fd);
	r = during_guard(10, 0, AFTER_ANON, &ms);
	check("replaced-by-anon-mid-wait", r, TPIDRRO_SITE_MAPPING_CHANGED, ms, 0, 45, NOTE_DECLINED_EARLY);

	// held rwx, then the page unmapped 10 ms in: the wait stops at once, unmapped, revoked
	reset(fd);
	r = during_guard(10, 0, AFTER_UNMAP, &ms);
	check("unmapped-mid-wait", r, TPIDRRO_SITE_UNMAPPED, ms, 0, 45, NOTE_NONE);

	// back to r-x but the faulting load itself rewritten: refused, as before
	reset(fd);
	mprotect(map + PAGE, PAGE, PROT_READ | PROT_WRITE);
	*(uint32_t*) (uintptr_t) pc = branch;
	mprotect(map + PAGE, PAGE, PROT_READ | PROT_EXEC);
	r = lookup(&ms);
	check("load-word-rewritten", r, TPIDRRO_SITE_WORDS_CHANGED, ms, 0, 25, NOTE_NONE);

	// another mapping at pc (anonymous rwx, not the cache file): refused at once, no wait
	reset(fd);
	if (mmap(map + PAGE, PAGE, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) == MAP_FAILED)
	{
		perror("mmap anon");
		return 2;
	}
	r = lookup(&ms);
	check("anonymous-at-pc", r, TPIDRRO_SITE_MAPPING_CHANGED, ms, 0, 25, NOTE_NONE);

	// another file with the same bytes, private rw-, at pc with the same file offset: refused at once, no wait
	reset(fd);
	if (mmap(map + PAGE, PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, fd2, PAGE) == MAP_FAILED)
	{
		perror("mmap other file");
		return 2;
	}
	r = lookup(&ms);
	check("other-file-rw-at-pc", r, TPIDRRO_SITE_MAPPING_CHANGED, ms, 0, 25, NOTE_NONE);

	// the cache file mapped shared at pc: refused at once, no wait
	reset(fd);
	if (mmap(map + PAGE, PAGE, PROT_READ | PROT_EXEC, MAP_SHARED | MAP_FIXED, fd, PAGE) == MAP_FAILED)
	{
		perror("mmap shared");
		return 2;
	}
	r = lookup(&ms);
	check("shared-at-pc", r, TPIDRRO_SITE_MAPPING_CHANGED, ms, 0, 25, NOTE_NONE);

	// the same file at another offset at pc, r-x: refused at once, no wait
	reset(fd);
	if (mmap(map + PAGE, PAGE, PROT_READ | PROT_EXEC, MAP_PRIVATE | MAP_FIXED, fd, 0) == MAP_FAILED)
	{
		perror("mmap other offset");
		return 2;
	}
	r = lookup(&ms);
	check("other-offset-at-pc", r, TPIDRRO_SITE_MAPPING_CHANGED, ms, 0, 25, NOTE_NONE);

	printf("%s: %d failure(s)\n", failures ? "FAIL" : "PASS", failures);
	return failures ? 1 : 0;
}
