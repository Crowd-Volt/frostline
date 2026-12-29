#!/usr/bin/env bash
# What mldr reads whole before a program's first instruction (the loader and two libraries it authenticates, the list of mappings, the
# loader's symbol table) goes back to Linux: malloc's heap is as large afterwards as before, and no mapping is left. The tree's own
# elfcalls/tpidrro.c and dylinker_symbols of mldr.c are compiled into the probe; the answers of dylinker_symbols are asked too.
set -euo pipefail
darling=$(realpath "${1:?usage: run_mldr_heap_test.sh DARLING_TREE}")
mldr=$darling/src/startup/mldr
[[ -f $mldr/elfcalls/tpidrro.c && -f $mldr/mldr.c ]] || { echo "FAIL: no $mldr/mldr.c"; exit 2; }
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
awk '/^static (void|unsigned long) dylinker_symbols?\(/ { seen++ } seen == 2 { print } seen == 2 && /^}/ { exit }' "$mldr/mldr.c" > "$tmp/symbol.h"
[[ -s $tmp/symbol.h ]] || { echo "FAIL: no dylinker_symbols in $mldr/mldr.c"; exit 2; }
cat > "$tmp/probe.c" <<'C'
#define _GNU_SOURCE
#include "tpidrro.c"
#include <malloc.h>
#include <sys/mman.h>
int mldr_diag_fd = -1; /* mldr.c's */
unsigned long long mldr_diag_dev, mldr_diag_ino;
struct symtab_command { uint32_t cmd, cmdsize, symoff, nsyms, stroff, strsize; };
#include "symbol.h"

struct entry { uint32_t strx; uint8_t type, sect; uint16_t desc; uint64_t value; };
static int bad;
#define CHECK(x) do { if (!(x)) { printf("line %d: not true: %s\n", __LINE__, #x); bad++; } } while (0)
static size_t heap(void) { struct mallinfo2 m = mallinfo2(); return m.arena + m.hblkhd; }
static size_t mapped(void)
{
	size_t pages = 0;
	FILE* f = fopen("/proc/self/statm", "r");
	if (f == NULL || fscanf(f, "%zu", &pages) != 1) exit(2);
	fclose(f);
	return pages * (size_t) sysconf(_SC_PAGESIZE);
}
static int file_of(const void* p, size_t n)
{
	int fd = memfd_create("file", MFD_CLOEXEC);
	if (fd < 0 || pwrite(fd, p, n, 0) != (ssize_t) n) exit(2);
	return fd;
}

int main(void)
{
	static const size_t sizes[] = { 0, 1, 4095, 4096, 65535, 65536, 65537, 412368, 638976, 1 << 20 };
	static uint8_t bytes[1 << 20];
	for (size_t i = 0; i < sizeof(bytes); i++) bytes[i] = (uint8_t) (i * 31 >> 3);
	free(malloc(1)); /* the heap exists */
	setvbuf(stdout, NULL, _IONBF, 0);
	(void) mapped();
	const size_t heap0 = heap(), mapped0 = mapped();

	/* files of each size as mldr reads them, the large before the smaller as at a start; what comes back is the file */
	for (int round = 0; round < 3; round++)
		for (int i = (int) (sizeof(sizes) / sizeof(*sizes)) - 1; i >= 0; i--)
		{
			int fd = file_of(bytes, sizes[i]);
			size_t size = 99;
			uint8_t* data;
			lseek(fd, 0, SEEK_SET);
			data = read_all(fd, &size);
			CHECK(data != NULL && size == sizes[i] && memcmp(data, bytes, size) == 0);
			GIVE_BACK(data, size);
			close(fd);
		}
	CHECK(read_all(-1, &(size_t){ 0 }) == NULL);
	uint64_t s, e;
	struct stat st = { .st_dev = makedev(4095, 1048575), .st_ino = 1 }; /* nobody's file */
	CHECK(tpidrro_find_image(&st, &s, &e) != NULL && strcmp(tpidrro_find_image(&st, &s, &e), "not_mapped") == 0);
	const size_t files = heap() - heap0, files_mapped = mapped() - mapped0;

	/* a symbol table of 9,000 names: one is found, one that is there twice is not, a debugging row and an undefined one do not count */
	enum { N = 9000, STR = N * 40, AT = 0x1230, FAT = 0x4000 };
	uint8_t* image = calloc(1, FAT + AT + N * 16 + STR);
	struct entry* rows = (struct entry*) (image + FAT + AT);
	char* names = (char*) (rows + N);
	for (int i = 0; i < N; i++)
	{
		rows[i] = (struct entry){ (uint32_t) i * 40, 0x0e, 1, 0, 0x1000 + (uint64_t) i };
		snprintf(names + i * 40, 40, "_name%d", i);
	}
	strcpy(names + 17 * 40, "_twice"); strcpy(names + 4444 * 40, "_twice");
	strcpy(names + 20 * 40, "_debug"); rows[20].type = 0x24;
	strcpy(names + 21 * 40, "_undefined"); rows[21].type = 0x01;
	rows[22].strx = STR + 5; /* outside the table: passed over */
	int fd = file_of(image, FAT + AT + N * 16 + STR);
	struct symtab_command t = { 2, 24, AT, N, AT + N * 16, STR };
	free(image);
	malloc_trim(0);
	const size_t heap1 = heap(), mapped1 = mapped();
#ifdef SEPARATE /* before it took all names at once */
#define ASK(t, name, slide) dylinker_symbol(fd, FAT, t, name, slide)
#else
	const char* all[] = { "_twice", "_name8999", "_nobody", "_name0" };
	unsigned long at[5] = { 1, 1, 1, 1, 1 }, one;
#define ASK(t, name, slide) (dylinker_symbols(fd, FAT, t, slide, 1, (const char* const[]){ name }, &one), one)
	dylinker_symbols(fd, FAT, &t, 0x500000, 4, all, at);
	CHECK(at[0] == 0 && at[1] == 0x500000 + 0x1000 + 8999 && at[2] == 0 && at[3] == 0x501000 && at[4] == 1);
#endif
	for (int round = 0; round < 3; round++)
	{
		CHECK(ASK(&t, "_name8999", 0x500000) == 0x500000 + 0x1000 + 8999);
		CHECK(ASK(&t, "_name0", 0) == 0x1000);
		CHECK(ASK(&t, "_name", 0) == 0);
		CHECK(ASK(&t, "_twice", 0) == 0);
		CHECK(ASK(&t, "_debug", 0) == 0);
		CHECK(ASK(&t, "_undefined", 0) == 0);
	}
	struct symtab_command none = { 2, 24, AT, 0, AT, 0 }, beyond = { 2, 24, AT, N, AT + N * 16, STR + 1 };
	CHECK(ASK(&none, "_name0", 0) == 0);
	CHECK(ASK(&beyond, "_name0", 0) == 0);

	const size_t heap2 = heap(), mapped2 = mapped();
	printf("KiB more in the heap: %zd after the files, %zd after the symbols; mapped: %zd and %zd\n", (ssize_t) files / 1024,
		(ssize_t) (heap2 - heap1) / 1024, (ssize_t) files_mapped / 1024, (ssize_t) (mapped2 - mapped1) / 1024);
	CHECK((ssize_t) files < 65536 && (ssize_t) files_mapped < 65536);
	CHECK((ssize_t) (heap2 - heap1) < 65536 && (ssize_t) (mapped2 - mapped1) < 65536);
	printf("%s: %d failure(s)\n", bad ? "FAIL" : "PASS", bad);
	return bad != 0;
}
C
grep -q '^static void give_back(' "$mldr/elfcalls/tpidrro.c" && release='give_back(p,n)' || release='free(p)'
grep -q '^static void dylinker_symbols(' "$mldr/mldr.c" && separate= || separate=-DSEPARATE
"${CC:-cc}" -std=gnu11 -O1 -g -w -pthread "-DGIVE_BACK(p,n)=$release" $separate -I"$mldr/elfcalls" -I"$tmp" -o "$tmp/probe" "$tmp/probe.c"
timeout 60 "$tmp/probe"
