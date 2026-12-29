// D448: the part of simple.c that says which image holds an address (images.inc: from its text), once by asking Linux and once by reading
// /proc/self/maps, for every mapping of a process that has libraries, files, anonymous memory and holes. Exit 1 with a red line.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static int refuse, asked, lines;   // ioctl is refused with this errno; how often it was asked; how many bytes of the list were read
static long call(long nr, long a, long b, long c, long d, long e, long f)
{
	if (nr == __NR_ioctl) { asked++; if (refuse) return -refuse; }
	long r = syscall(nr, a, b, c, d, e, f);
	if (nr == __NR_read && r > 0) lines += r;
	return r < 0 ? -errno : r;
}
#define LINUX_SYSCALL(nr, ...) call6(nr, ##__VA_ARGS__, 0, 0, 0, 0, 0, 0)
#define call6(nr, a, b, c, d, e, f, ...) call(nr, (long)(a), (long)(b), (long)(c), (long)(d), (long)(e), (long)(f))
static int __simple_strlen(const char* s) { return strlen(s); }
static unsigned long long __simple_atoi16(const char* s, const char** end) { return strtoull(s, (char**)end, 16); }
struct simple_image_hit { unsigned long long base; int found; char path[200]; };
#include "maps_query.h"
#include "images.inc"

static int red;
static void say(const char* name, int good) { printf("%s %s\n", good ? "ok  " : "FAIL", name); red |= !good; }
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e6 + t.tv_nsec / 1e3; }
static int same(const struct simple_image_hit* a, const struct simple_image_hit* b) { return a->found == b->found && a->base == b->base && !strcmp(a->path, b->path); }

int main(int argc, char** argv)
{
	static struct { unsigned long long start, end; } maps[20000];
	int n = 0, wrong = 0, kinds[3] = { 0 }, by_list = 0;
	const char* dir = argv[1];
	char path[4400], line[4400];

	for (int i = 2; i < argc; i++) dlopen(argv[i], RTLD_NOW);
	for (int i = 0; i < 3000; i++) mmap(NULL, 4096, i & 1 ? PROT_READ : PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	strcpy(path, dir);   // a file whose path is longer than a hit keeps (and not longer than the line that reading takes), one whose name has a blank and an umlaut, one that is gone
	for (int i = 0; i < 6; i++) { strcat(path, "/a-folder-with-a-long-name-xxxxxxxxxxxxxxxxxxxxxxxx"); mkdir(path, 0755); }
	strcat(path, "/libL\xc3\xa4nge 1.dylib");
	for (int gone = 0; gone < 2; gone++)
	{
		if (gone) snprintf(path, sizeof(path), "%s/gone", dir);
		int fd = open(path, O_CREAT | O_RDWR, 0600);
		if (fd < 0 || ftruncate(fd, 1 << 20)) return 2;
		char* whole = mmap(NULL, 1 << 20, PROT_READ, MAP_PRIVATE, fd, 0);   // as a library's code lies: every other part has other rights
		for (int part = 1; part < 40; part += 2) mprotect(whole + part * 16384, 16384, PROT_READ | PROT_WRITE);
		if (gone) unlink(path);
		close(fd);
	}
	// a part of one file right behind the first part of another, where its own first part would lie
	char* two = mmap(NULL, 1 << 20, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	for (int i = 0; i < 2; i++)
	{
		snprintf(path, sizeof(path), "%s/%s", dir, i ? "second" : "first");
		int fd = open(path, O_CREAT | O_RDWR, 0600);
		if (fd < 0 || ftruncate(fd, 1 << 20) || mmap(two + i * 65536, 65536, PROT_READ, MAP_PRIVATE | MAP_FIXED, fd, i * 65536) == MAP_FAILED) return 2;
		close(fd);
	}
	FILE* f = fopen("/proc/self/maps", "r");
	while (n < 20000 && fgets(line, sizeof(line), f)) if (sscanf(line, "%llx-%llx", &maps[n].start, &maps[n].end) == 2) n++;
	fclose(f);
	for (int i = 0; i < n; i += 8)
	{
		unsigned long long at[8]; struct simple_image_hit a[8], b[8];
		for (int k = 0; k < 8; k++) { int m = i + k < n ? i + k : 0; at[k] = k % 3 == 0 ? maps[m].start : k % 3 == 1 ? maps[m].end - 1 : maps[m].start + (maps[m].end - maps[m].start) / 2; }
		if (i % 40 == 0) at[7] = maps[n - 1].end + (1ull << 40), at[6] = 16;   // nothing is mapped there
		refuse = 0; lines = 0; __simple_resolve_images(at, 8, a); by_list += lines > 0;
		refuse = ENOTTY; __simple_resolve_images(at, 8, b);
		for (int k = 0; k < 8; k++) { wrong += !same(&a[k], &b[k]); kinds[a[k].found]++; }
	}
	printf("     %d mappings, %d wrong; %d addresses in images, %d in other memory, %d in none; %d of %d groups read the list\n", n, wrong, kinds[1], kinds[2], kinds[0], by_list, (n + 7) / 8);
	say("asked or read, each address is in the same image at the same base", wrong == 0 && kinds[0] > 10 && kinds[1] > 60 && kinds[2] > 1000);
	unsigned long long behind = (unsigned long long) two + 65536 + 8; struct simple_image_hit a, b;
	refuse = 0; __simple_resolve_images(&behind, 1, &a); refuse = ENOTTY; __simple_resolve_images(&behind, 1, &b);
	say("a part behind another file is not taken as part of that one", same(&a, &b) && a.base == behind - 8 && strstr(a.path, "/second"));
	// what a line of diagnostics asks: eight frames in libraries
	unsigned long long frames[8]; struct simple_image_hit h[8];
	for (int k = 0; k < 8; k++) frames[k] = (unsigned long long) (k & 1 ? (void*) printf : (void*) dlopen) + 4 * k;
	refuse = 0; asked = lines = 0; __simple_resolve_images(frames, 8, h);
	say("eight frames of a program are found with at most 16 questions, and the list is not read", asked > 0 && asked <= 16 && lines == 0 && h[0].found == 1 && strstr(h[0].path, "libc"));
	double t = now(); for (int i = 0; i < 100; i++) __simple_resolve_images(frames, 8, h); double q = (now() - t) / 100;
	refuse = ENOTTY; t = now(); for (int i = 0; i < 10; i++) __simple_resolve_images(frames, 8, h); double r = (now() - t) / 10;
	printf("     eight frames: %.0f us asked, %.0f us read\n", q, r);
	refuse = EINVAL; lines = 0; __simple_resolve_images(frames, 8, h);
	say("where Linux does not know the question, the list is read", lines > 0 && h[0].found == 1);
	return red;
}
