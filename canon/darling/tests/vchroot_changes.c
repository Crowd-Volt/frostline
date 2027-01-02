// D449: the tree's own vchroot_userspace.c while another process changes the folders under it. After each change some paths are asked twice,
// by every short way the file has and by the walk alone, and both must say the same. argv: ROOT CHANGES [mounts | outside | large]
// outside (D457): the paths leave through /Volumes/SystemRoot, to a folder of the machine's or back into the root by its place on the machine, while
// what is at that name in the root comes, goes, becomes a link and changes its case
// large (D452): the names are asked in a folder of 700, whose names come, go, change their case and their place under the asking process
// before the changes: paths about as long as there is room for
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/openat2.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#define dserver_rpc_vchroot_path(...) (-1)
#define __simple_printf(...) ((void)0)
#define __simple_abort() abort()
#define LC_C_LOCALE 0
#define strncasecmp_l(a, b, n, locale) strncasecmp(a, b, n)
#define LINUX_AT_FDCWD AT_FDCWD
#define LINUX_AT_SYMLINK_NOFOLLOW AT_SYMLINK_NOFOLLOW
#define TEST
#define FROSTLINE_VCHROOT_TEST
bool frostline_test_readonly_view(int fd) { return fd >= 0; }
#define main vchroot_cli_main
#include "vchroot_userspace.c"
#undef main

static unsigned seed = 449;
static int any(int n) { return rand_r(&seed) % n; }
static const char* const names[] = { "a", "b", "c", "A", "B", "Lib", "lib", "x1", "X1", "file" };
enum { NAMES = sizeof(names) / sizeof(names[0]) };
static bool mounts, outside;
static char places[2][400]; // /Volumes/SystemRoot and then the root's own place, and that of a folder beside it
static int here, beside;

// a path of one to four names; as a program spells it
static void some(char* out, int most, bool as_asked)
{
	int n = 1 + any(most);
	*out = 0;
	for (int i = 0; i < n; i++)
	{
		strcat(out, as_asked && any(14) == 0 ? "//" : "/");
		if (as_asked && any(14) == 0) strcat(out, any(2) ? "./" : "../");
		strcat(out, names[any(NAMES)]);
	}
	if (as_asked && any(20) == 0) strcat(out, any(2) ? "/" : "/.");
}

// The changes stay under the folder they begin in. The links made here lead to "/" and "..", and a change that the kernel took through one
// was made in the machine's own root: run by root, this test once put an empty file in the place of /lib. So every path is looked up as in
// the root of a device: "/" and ".." end at BASE. The folder that holds the last name, and that name in *LEAF; or, whole, the thing itself.
static int inside(int base, const char* path, const char** leaf, bool whole)
{
	struct open_how how = { .flags = O_PATH | O_CLOEXEC | (whole ? 0 : O_DIRECTORY), .resolve = RESOLVE_IN_ROOT | RESOLVE_NO_MAGICLINKS };
	char folder[256];
	const char* last = strrchr(path, '/');
	*leaf = last ? last + 1 : path;
	snprintf(folder, sizeof(folder), "%.*s", whole ? (int)strlen(path) : last ? (int)(last - path) : 1, whole || last ? path : ".");
	return syscall(SYS_openat2, base, folder, &how, sizeof(how));
}

static int change_at_exit(void)
{
	char q[256];
	const char* leaf;
	int r = -1, in = -1;
	some(q, 2, false);
	const int what = any(10), low = any(2), link = any(2);
	// Volumes can be a link: what is in it is changed through INSIDE too
	if (what == 2 || what == 3 || what == 4 || what == 6 || what == 9) in = inside(here, "Volumes/SystemRoot", &leaf, false);
	switch (what)
	{
		case 0: case 1: r = mkdirat(here, "Volumes", 0755); break;
		case 2: case 3: r = mkdirat(in, "SystemRoot", 0755); break;
		case 4: if ((r = unlinkat(in, "SystemRoot", AT_REMOVEDIR)) != 0) r = unlinkat(in, "SystemRoot", 0); break;
		case 5: if ((r = unlinkat(here, "Volumes", AT_REMOVEDIR)) != 0) r = unlinkat(here, "Volumes", 0); break;
		case 6: r = link ? symlinkat(low ? q : q + 1, here, "Volumes") : symlinkat(low ? q : q + 1, in, "SystemRoot"); break;
		case 7: r = renameat(here, "Volumes", here, "volumes"); break;
		case 8: r = renameat(here, "volumes", here, "Volumes"); break;
		default: r = low ? renameat(in, "SystemRoot", in, "systemroot") : renameat(in, "systemroot", in, "SystemRoot"); break;
	}
	if (in >= 0) close(in);
	return r == 0;
}

// one change under the root (this process's folder), as an app, its services or the phone's tools make one. Many fail, as they would
static int change(void)
{
	char p[256], q[256], l[700], from[40], onto[40];
	const char *pn, *qn;
	struct stat to, top;
	int fd, r = -1, base = here;
	if (outside)
	{
		if (any(8) == 0) { r = change_at_exit(); return r; }
		if (any(2)) base = beside;
	}
	some(p, 3, false); some(q, 3, false);
	const int what = any(mounts ? 12 : 10);
	const int pd = inside(base, p + 1, &pn, what >= 10), qd = inside(base, q + 1, &qn, what >= 10);
	switch (what)
	{
		case 0: case 1: case 2: r = mkdirat(pd, pn, 0755); break;
		case 3: r = renameat(pd, pn, qd, qn); break;
		case 4: if ((r = unlinkat(pd, pn, AT_REMOVEDIR)) != 0) r = unlinkat(pd, pn, 0); break;
		case 5: snprintf(l, sizeof(l), "%s%s", outside && any(4) == 0 ? places[any(2)] : any(2) ? "" : any(2) ? ".." : ".", any(2) ? q : ""); r = symlinkat(*l ? l : "/", pd, pn); break;
		case 6: case 7: if ((fd = openat(pd, pn, O_CREAT | O_EXCL | O_WRONLY, 0600)) >= 0) r = close(fd); break;
		case 8: r = renameat2(pd, pn, qd, qn, RENAME_EXCHANGE); break;
		case 9: r = unlinkat(pd, pn, 0); break;
		case 10: // not over the root itself: a folder below a covered root has no path any more, and neither way can know that
			if (pd < 0 || qd < 0 || fstat(pd, &to) || stat(".", &top) || (to.st_dev == top.st_dev && to.st_ino == top.st_ino)) break;
			sprintf(from, "/proc/self/fd/%d", qd); sprintf(onto, "/proc/self/fd/%d", pd);
			r = mount(from, onto, NULL, MS_BIND, NULL); break;
		case 11: if (pd >= 0) { sprintf(onto, "/proc/self/fd/%d", pd); close(qd); r = umount2(onto, MNT_DETACH); } break;
	}
	if (pd >= 0) close(pd);
	if (qd >= 0 && what != 11) close(qd);
	return r == 0;
}

static int expand(const char* path, int dfd, int follow, bool walk, char* out)
{
	struct vchroot_expand_args x = { .dfd = dfd, .flags = follow };
	strcpy(x.path, path);
	vchroot_test_fast_disabled = vchroot_test_kept_disabled = walk;
	int rc = vchroot_expand(&x);
	vchroot_test_fast_disabled = vchroot_test_kept_disabled = false;
	strcpy(out, x.path);
	return rc;
}

// D452. n0 to n999: some are there, some are not, some in capitals
enum { LARGE = 1000 };
static void large_name(char* out, const char* folder, int n, bool capital) { sprintf(out, "%s/%s%d", folder, capital ? "NAME-OF-A-FILE-" : "name-of-a-file-", n); }

static int make(const char* folder, int first, int step)
{
	char p[128];
	int fd, r = mkdir(folder, 0755);
	for (int n = first; n < LARGE; n += step) { large_name(p, folder, n, n % 7 == 0); if ((fd = open(p, O_CREAT | O_WRONLY, 0600)) >= 0) close(fd); }
	return r;
}

static int large_change(void)
{
	char p[128], q[128];
	int fd, r = -1, n = any(LARGE);
	const char* f = any(8) ? "big" : "other";
	large_name(p, f, n, any(2)); large_name(q, any(4) ? f : "other", any(4) ? n : any(LARGE), any(2));
	switch (any(12))
	{
		case 0: case 1: case 2: case 3: if ((fd = open(p, O_CREAT | O_EXCL | O_WRONLY, 0600)) >= 0) r = close(fd); break;
		case 4: case 5: case 6: r = unlink(p); break;
		case 7: case 8: r = rename(p, q); break;
		case 9: r = renameat2(AT_FDCWD, "big", AT_FDCWD, "other", RENAME_EXCHANGE); break;
		case 10: r = rename("big", "away") || symlink("other", "big"); break;
		case 11: if ((r = unlink("big")) == 0) r = rename("away", "big"); break;
	}
	return r == 0;
}

static int late;
static void names_come(void) { char p[64]; for (int n = 0; late == 0 && n < 40; n++) { sprintf(p, "big/Late-%d", n); close(open(p, O_CREAT | O_WRONLY, 0600)); } late = 1; }

static int large(int to, int back, int changes)
{
	int done = 0, asked = 0, differ = 0, there = 0;
	char path[300], ours[4200], walk[4200], c;
	struct stat st;
	struct timespec second = { 1, 200000000 };
	// a folder that was changed within the last second is not kept, an older one is
	for (int n = 0; n < 50; n++) { sprintf(path, "/big/no-such-%d", n); expand(path, AT_FDCWD, 1, false, ours); }
	int young = vchroot_test_kept_made;
	nanosleep(&second, NULL);
	int lists = vchroot_test_casefold_scans;
	for (int n = 0; n < 50; n++) { sprintf(path, "/big/no-such-%d", n); expand(path, AT_FDCWD, 1, false, ours); }
	bool first = young == 0 && vchroot_test_kept_made == 1 && vchroot_test_casefold_scans - lists < 5;
	printf("%s a large folder is kept a second after its last change, not before: %d, then %d listings for 50 names that are not there\n", first ? "ok  " : "FAIL", young, vchroot_test_casefold_scans - lists);
	// names that come while it is being listed: the listing may have them or not, so it is not kept
	int seen = 0;
	unlink("big/name-of-a-file-0"), unlink("big/NAME-OF-A-FILE-0");
	nanosleep(&second, NULL);
	vchroot_test_in_listing = names_come;
	expand("/big/no-such", AT_FDCWD, 1, false, ours);
	vchroot_test_in_listing = NULL;
	for (int n = 0; n < 40; n++) { sprintf(path, "/big/late-%d", n); expand(path, AT_FDCWD, 1, false, ours); seen += strstr(ours, "/Late-") != NULL; }
	first &= late == 1 && seen == 40;
	printf("%s names that came while the folder was being listed: %d of 40 are found\n", late == 1 && seen == 40 ? "ok  " : "FAIL", seen);
	// another thread has the kept folders: the folder is listed, as before
	nanosleep(&second, NULL);
	for (int n = 0; n < 2; n++) expand("/big/no-such-1", AT_FDCWD, 1, false, ours);
	int hits = vchroot_test_kept_hits;
	expand("/big/no-such-1", AT_FDCWD, 1, false, ours);
	bool alone = vchroot_test_kept_hits > hits;
	hits = vchroot_test_kept_hits;
	kept_folders.busy = 1;
	expand("/big/no-such-1", AT_FDCWD, 1, false, ours);
	alone &= vchroot_test_kept_hits == hits && !strcmp(strrchr(ours, '/'), "/no-such-1") && kept_folders.busy == 1;
	kept_folders.busy = 0;
	first &= alone;
	printf("%s a folder that is known is listed while another thread looks at what is kept\n", alone ? "ok  " : "FAIL");
	vchroot_test_kept_age = 0; // a change behind the listing has a later time already when the clock has gone on by one step
	for (int i = 0; i < changes; i++)
	{
		if (write(to, "x", 1) != 1 || read(back, &c, 1) != 1) return 2;
		done += c;
		if (i % 4 == 0) nanosleep(&(struct timespec) { 0, 5000000 }, NULL);
		for (int k = 0; k < 10; k++)
		{
			large_name(path, any(9) ? "/big" : "/other", any(LARGE), any(2));
			int follow = any(2), a = expand(path, AT_FDCWD, follow, false, ours), b = expand(path, AT_FDCWD, follow, true, walk);
			asked++;
			there += b == 0 && lstat(walk, &st) == 0;
			if ((a != b || strcmp(ours, walk)) && differ++ < 10) printf("DIFFER after change %d: %s (follow %d)\n  asked: %d %s\n  walk:  %d %s\n", i, path, follow, a, ours, b, walk);
		}
	}
	printf("%s %d changes of large folders by another process (%d took place), %d names asked both ways, %d of them there, %d answered without a listing, %d differ\n",
		differ ? "FAIL" : "PASS", changes, done, asked, there, vchroot_test_kept_hits, differ);
	return !first || differ != 0 || done < changes / 4 || there < asked / 4 || vchroot_test_kept_hits < asked / 10;
}

// a path that is as long as there is room for, or a little shorter or longer: names that are not there, in the root and behind a link
static int long_ones(void)
{
	char path[4200], ours[4200], walk[4200];
	int differ = 0, asked = 0, answered = 0;
	assert(mkdir("long", 0755) == 0 && symlink("long", "short") == 0);
	for (int whole = 4096 - (int)strlen(prefix_path) - 24; whole < 4095; whole++)
		for (int link = 0; link < 2; link++)
		{
			strcpy(path, link ? "/short" : "/long");
			for (int n = strlen(path); n < whole; n++) path[n] = n % 200 == 199 && n + 1 < whole ? '/' : 'n';
			path[whole] = 0;
			memcpy(path + (link ? 6 : 5), "/", 1);
			const int before = vchroot_test_plain_hits + vchroot_test_linked_hits;
			memset(ours, 0, sizeof(ours)), memset(walk, 0, sizeof(walk));
			int a = expand(path, AT_FDCWD, 1, false, ours), hit = vchroot_test_plain_hits + vchroot_test_linked_hits - before, b = expand(path, AT_FDCWD, 1, true, walk);
			asked++, answered += hit;
			if ((a != b || strcmp(ours, walk)) && differ++ < 10) printf("DIFFER: a path of %d%s\n  asked: %d, %zu long\n  walk:  %d, %zu long\n", whole, link ? " behind a link" : "", a, strlen(ours), b, strlen(walk));
		}
	assert(unlink("short") == 0 && rmdir("long") == 0);
	const bool good = differ == 0 && answered > 10 && answered < asked;
	printf("%s %d paths about as long as there is room for, %d answered at once, %d differ\n", good ? "ok  " : "FAIL", asked, answered, differ);
	return !good;
}

int main(int argc, char** argv)
{
	int to[2], back[2], done = 0, asked = 0, differ = 0, there = 0, changes = atoi(argv[2]);
	const bool big = argc > 3 && !strcmp(argv[3], "large");
	outside = argc > 3 && !strcmp(argv[3], "outside");
	mounts = argc > 3 && !big && !outside;
	int root = open(argv[1], O_RDONLY | O_DIRECTORY);
	assert(root >= 0 && __darling_vchroot(root) == 0 && fchdir(root) == 0 && pipe(to) == 0 && pipe(back) == 0);
	here = root;
	if (outside)
	{
		snprintf(places[0], sizeof(places[0]), "/Volumes/SystemRoot%s", argv[1]);
		snprintf(places[1], sizeof(places[1]), "/Volumes/SystemRoot%s.beside", argv[1]);
		assert(mkdir(places[1] + strlen("/Volumes/SystemRoot"), 0755) == 0 && (beside = open(places[1] + strlen("/Volumes/SystemRoot"), O_RDONLY | O_DIRECTORY)) >= 0);
	}
	assert(!big || (make("big", 0, 2) == 0 && make("other", 1, 3) == 0));
	if (!big && long_ones()) return 1;
	pid_t other = fork();
	if (other == 0)
	{
		char c;
		seed = 99;
		close(to[1]);
		while (read(to[0], &c, 1) == 1) { c = big ? large_change() : change(); if (write(back[1], &c, 1) != 1) break; }
		_exit(0);
	}
	close(to[0]);
	if (big) return large(to[1], back[0], changes);
	for (int i = 0; i < changes; i++)
	{
		char c = 1;
		if (write(to[1], &c, 1) != 1 || read(back[0], &c, 1) != 1) return 2;
		done += c;
		for (int k = 0; k < 12; k++)
		{
			char path[800], ours[4200], walk[4200]; struct stat st;
			int dfd = AT_FDCWD, follow = any(2);
			some(path, 4, true);
			if (outside && any(8)) { char d[300]; strcpy(d, path); snprintf(path, sizeof(path), "%s%s", places[any(2)], d); }
			else if (any(5) == 0 || outside) { char d[256]; some(d, 2, false); dfd = openat(outside && any(4) ? beside : AT_FDCWD, d + 1, O_RDONLY | O_DIRECTORY); if (dfd < 0) dfd = AT_FDCWD; else memmove(path, path + strspn(path, "/"), strlen(path)); }
			int a = expand(path, dfd, follow, false, ours), b = expand(path, dfd, follow, true, walk);
			if (dfd >= 0) close(dfd);
			asked++;
			there += b == 0 && lstat(walk, &st) == 0;
			if ((a != b || strcmp(ours, walk)) && differ++ < 10) printf("DIFFER after change %d: %s (follow %d, %s)\n  asked: %d %s\n  walk:  %d %s\n", i, path, follow, dfd >= 0 ? "from a folder" : "from the root", a, ours, b, walk);
		}
	}
	close(to[1]);
	waitpid(other, NULL, 0);
	printf("%s %d changes by another process (%d took place%s), %d paths asked both ways, %d of them there, %d answered at once, %d of them through links, %d differ\n", differ ? "FAIL" : "PASS", changes, done,
		mounts ? ", mounts among them" : outside ? ", asked by way of the machine's root" : "", asked, there, vchroot_test_plain_hits + vchroot_test_linked_hits, vchroot_test_linked_hits, differ);
	return differ != 0 || done < changes / 20 || (outside && vchroot_test_left_hits < asked / 4) || there < asked / 20 || vchroot_test_plain_hits < asked / 4 || vchroot_test_linked_hits < asked / 100;
}
