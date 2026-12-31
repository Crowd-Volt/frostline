// D391: which files mldr's tpidrro_prebind accepts, and how much of them it reads. run_tpidrro_file_uuid_test.sh compiles the
// tree's real mldr elfcalls/tpidrro.c into this file. Each case writes a small arm64 Mach-O file below a scratch runtime root,
// maps it private r-x as the loader does, and calls tpidrro_prebind with rows of up to three builds for that one path. read and
// pread are counted, so a case can require that the file was read whole once, and not at all for a row of another build. D439: nor
// for the row of a build whose file has this UUID and other bytes, once the digest is known.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <time.h>
#include <unistd.h>

int mldr_diag_fd = -1; /* mldr.c's */
unsigned long long mldr_diag_dev, mldr_diag_ino;

static ino_t counted_ino;    // the case's file
static size_t bytes_read;    // what tpidrro.c read of it
static void count(int fd, ssize_t n)
{
	struct stat st;
	if (n > 0 && fstat(fd, &st) == 0 && st.st_ino == counted_ino)
		bytes_read += (size_t) n;
}
static ssize_t counted_read(int fd, void* p, size_t n)
{
	ssize_t r = read(fd, p, n);
	count(fd, r);
	return r;
}
static ssize_t counted_pread(int fd, void* p, size_t n, off_t at)
{
	ssize_t r = pread(fd, p, n, at);
	count(fd, r);
	return r;
}
#define read(fd, p, n) counted_read(fd, p, n)
#define pread(fd, p, n, at) counted_pread(fd, p, n, at)
#include "tpidrro.c"
#undef read
#undef pread

enum { SIZE = 1 << 18, SITE = 0x20000, WINDOW = 1 << 14 };
static const uint32_t words[2] = { 0xd53bd068, 0xf9400108 }; // mrs x8, tpidrro_el0; ldr x8, [x8]
static const uint8_t A[16] = "build-A-uuid-aa", B[16] = "build-B-uuid-bb", C[16] = "build-C-uuid-cc";
static uint8_t file[SIZE];
static const char* dir;
static int failures;

static uint32_t put_uuid(uint32_t off, const uint8_t uuid[16])
{
	uint32_t c[2] = { 0x1b, 24 };
	memcpy(file + off, c, 8);
	memcpy(file + off + 8, uuid, 16);
	return off + 24;
}

// an arm64 dylib: a filler command of pad bytes (0: none), __TEXT over the whole file, then the UUIDs given
static void image(uint32_t pad, const uint8_t* first, const uint8_t* second)
{
	uint32_t off = 32, n = 1 + (pad != 0) + (first != NULL) + (second != NULL);
	uint64_t filesize = SIZE;

	memset(file, 0x5a, sizeof(file));
	if (pad)
	{
		uint32_t c[2] = { 0x2a, pad };
		memcpy(file + off, c, 8);
		off += pad;
	}
	uint32_t seg[2] = { 0x19, 72 };
	memset(file + off, 0, 72);
	memcpy(file + off, seg, 8);
	memcpy(file + off + 8, "__TEXT", 6);
	memcpy(file + off + 48, &filesize, 8);
	off += 72;
	if (first)
		off = put_uuid(off, first);
	if (second)
		off = put_uuid(off, second);
	uint32_t head[8] = { 0xfeedfacf, 0x0100000c, 0, 6, n, off - 32, 0, 0 };
	memcpy(file, head, 32);
	memcpy(file + SITE, words, sizeof(words));
}

struct result { int bound; size_t bytes; char said[4096]; };
static int right_row = -1; // the row that carries the file's digest: the last one, unless a case says another

// writes file[] below the runtime root, maps it as the loader does, and binds rows (names, UUIDs, one digest) to it
static struct result prebind(int nrows, const char* const* names, const uint8_t* const* uuids, const uint8_t digest[32], uint32_t word)
{
	struct result r = { 0 };
	struct tpidrro_pin_image rows[3] = { 0 };
	struct tpidrro_pin_site sites[3] = { 0 };
	char path[PATH_MAX], root[PATH_MAX + 32];
	struct stat st;
	FILE* err = tmpfile();
	int fd, saved = dup(2);

	snprintf(path, sizeof(path), "%s/image", dir);
	unlink(path);
	fd = open(path, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
	if (fd < 0 || err == NULL || saved < 0 || write(fd, file, SIZE) != SIZE || fstat(fd, &st) != 0)
	{
		perror("scratch file");
		exit(2);
	}
	void* map = mmap(NULL, SIZE, PROT_READ | PROT_EXEC, MAP_PRIVATE, fd, 0);
	if (map == MAP_FAILED)
	{
		perror("mmap");
		exit(2);
	}
	for (int i = 0; i < nrows; i++)
	{
		rows[i].name = names[i];
		rows[i].root_path = "image";
		memcpy(rows[i].sha256, digest, 32);
		if (i != (right_row < 0 ? nrows - 1 : right_row))
			rows[i].sha256[0] ^= 0xff; // another build's row carries another digest
		memcpy(rows[i].uuid, uuids[i], 16);
		rows[i].filetype = 6;
		sites[i].image = i;
		sites[i].first = SITE;
		sites[i].words[0] = words[0];
		sites[i].words[1] = word;
		sites[i].nwords = 2;
	}
	snprintf(root, sizeof(root), "/Volumes/SystemRoot%s", dir);
	tpidrro_set_runtime_root(root, NULL);
	prebind_done = prebind_result = bound_count = 0;
	memset(revoked, 0, sizeof(revoked));
	if (maps_fd >= 0)
		close(maps_fd);
	maps_fd = -1;
	counted_ino = st.st_ino;
	bytes_read = 0;
	fflush(stderr);
	dup2(fileno(err), 2);
	r.bound = tpidrro_prebind(rows, nrows, sites, nrows);
	fflush(stderr);
	dup2(saved, 2);
	close(saved);
	r.bytes = bytes_read;
	rewind(err);
	r.said[fread(r.said, 1, sizeof(r.said) - 1, err)] = '\0';
	fclose(err);
	munmap(map, SIZE);
	close(fd);
	return r;
}

static void check(const char* name, struct result r, int bound, size_t least, size_t most, const char* says)
{
	int ok = r.bound == bound && r.bytes >= least && r.bytes <= most && strstr(r.said, says) != NULL;
	printf("%-28s %s bound=%d read=%zu of %d\n", name, ok ? "ok" : "FAIL", r.bound, r.bytes, SIZE);
	if (!ok)
	{
		printf("  wanted bound=%d, %zu to %zu bytes, and: %s\n  got: %s\n", bound, least, most, says, r.said);
		failures++;
	}
}

// names_another_build may refuse only what macho_matches refuses: headers with random damage
static void never_stricter(void)
{
#ifndef WITHOUT_D391
	struct tpidrro_pin_image pin = { .filetype = 6 };
	int fd = memfd_create("header", MFD_CLOEXEC), refused = 0, wrong = 0;
	enum { ROUNDS = 40000, HEAD = 4096 };

	memcpy(pin.uuid, B, 16);
	srand(391);
	for (int i = 0; i < ROUNDS; i++)
	{
		uint64_t text;
		image(i % 3 == 0 ? 64 : 0, i % 2 ? A : B, i % 5 == 0 ? B : i % 5 == 1 ? A : NULL);
		for (int k = rand() % 3; k > 0; k--)
			file[rand() % 200] = (uint8_t) (rand() % 2 ? rand() : rand() % 32);
		if (ftruncate(fd, 0) != 0 || pwrite(fd, file, HEAD, 0) != HEAD)
		{
			perror("memfd");
			exit(2);
		}
		if (names_another_build(fd, &pin))
		{
			refused++;
			wrong += macho_matches(file, HEAD, &pin, &text);
		}
	}
	close(fd);
	printf("%-28s %s refused=%d of %d, wrongly=%d\n", "never-stricter", refused > 1000 && !wrong ? "ok" : "FAIL", refused, ROUNDS, wrong);
	failures += refused <= 1000 || wrong;
#endif
}

int main(int argc, char** argv)
{
	uint8_t digest[32];
	char real[PATH_MAX];
	struct procmap_query q;

	if (argc != 2 || realpath(argv[1], real) == NULL)
		return 2;
	dir = real;
	maps_fd = open("/proc/self/maps", O_RDONLY | O_CLOEXEC);
	if (query((uint64_t) (uintptr_t) main, &q) != 0)
	{
		printf("SKIP: PROCMAP_QUERY unavailable (errno %d): the emulation needs Linux 6.11+\n", errno);
		return 0;
	}
	const size_t looks = 3 * WINDOW; // a look at the header for each row

	// three builds in the table, the runtime is the last one's: bound, and the file read whole once
	image(0, B, NULL);
	sha256(file, SIZE, digest);
	check("one-build-of-three", prebind(3, (const char*[]){ "image@A", "image@C", "image@B" }, (const uint8_t*[]){ A, C, B }, digest, words[1]),
		1, SIZE, SIZE + looks, "pins of other runtime builds skipped=2");

	// none of the table's builds: nothing bound, and the file never read whole
	check("no-build-of-two", prebind(2, (const char*[]){ "image@A", "image@C" }, (const uint8_t*[]){ A, C }, digest, words[1]),
		0, 1, looks, "pins of other runtime builds skipped=2");

	// two builds whose files have one UUID: the header cannot tell them apart, the digest does. The row that comes second in the table
	// reads the file for itself when it is its own, and not when the first row's digest already refuses it
	check("two-builds-one-uuid", prebind(2, (const char*[]){ "image@B1", "image@B2" }, (const uint8_t*[]){ B, B }, digest, words[1]),
		1, 2 * SIZE, 2 * SIZE + looks, "prebound image=image@B2");
	right_row = 0;
	check("two-builds-one-uuid-first", prebind(2, (const char*[]){ "image@B1", "image@B2" }, (const uint8_t*[]){ B, B }, digest, words[1]),
		1, SIZE, SIZE + looks, "prebound image=image@B1");
	right_row = -1;

	// a row without a build says why it did not bind
	check("other-uuid", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ A }, digest, words[1]),
		0, 1, WINDOW, "not prebound image=image reason=file_uuid");

	// the pinned UUID with one other byte, the file's last: still refused by its SHA-256
	file[SIZE - 1] ^= 1;
	check("right-uuid-other-byte", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ B }, digest, words[1]),
		0, SIZE, SIZE + WINDOW, "not prebound image=image reason=sha256");
	check("right-uuid-other-byte-build", prebind(1, (const char*[]){ "image@B" }, (const uint8_t*[]){ B }, digest, words[1]),
		0, SIZE, SIZE + WINDOW, "pins of other runtime builds skipped=1");

	// the pinned file, but a row whose words are not in it: refused as before
	file[SIZE - 1] ^= 1;
	check("other-words", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ B }, digest, words[1] + 1),
		0, SIZE, SIZE + WINDOW, "not prebound image=image reason=file_header_or_words");

	// a header that does not say which build it is, is judged on the whole file as before
	image(0, NULL, NULL);
	sha256(file, SIZE, digest);
	check("no-uuid", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ B }, digest, words[1]),
		0, SIZE, SIZE + WINDOW, "not prebound image=image reason=file_header_or_words");
	image(0, B, NULL);
	file[0] ^= 1;
	check("not-a-mach-o", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ B }, digest, words[1]),
		0, SIZE, SIZE + WINDOW, "not prebound image=image reason=sha256");
	image(WINDOW, B, NULL);
	sha256(file, SIZE, digest);
	check("header-past-the-window", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ B }, digest, words[1]),
		1, SIZE, SIZE + WINDOW, "prebound image=image");
	image(0, A, B);
	sha256(file, SIZE, digest);
	check("two-uuids-pinned-last", prebind(1, (const char*[]){ "image" }, (const uint8_t*[]){ B }, digest, words[1]),
		1, SIZE, SIZE + WINDOW, "prebound image=image");

	never_stricter();
	printf("%s: %d failure(s)\n", failures ? "FAIL" : "PASS", failures);
	return failures ? 1 : 0;
}
