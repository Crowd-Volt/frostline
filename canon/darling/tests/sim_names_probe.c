// D412, D434, D435: the tree's own mldr elfcalls/sim_names.c, asked for what Apple's function answers, and led into images that this program writes itself. Prints one line per case; exit 1 with a red one.
#define _GNU_SOURCE
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include "sim_names.h"
#include "tpidrro.h"

int mldr_diag_fd = -1; // mldr.c's
unsigned long long mldr_diag_dev, mldr_diag_ino;
extern uint64_t sim_names_apple_rest, sim_names_overridden_rest, sim_names_counts_rest;
bool sim_names_matches(const uint8_t* loader, const void* state, const char* path);
void sim_names_counts(uint8_t* state);
bool sim_names_overridden(const uint8_t* apis);
size_t sim_names_first(const uint8_t* vector, const uint8_t* state, const char* path);
static int red;
static void say(const char* name, bool good) { printf("%s %s\n", good ? "ok  " : "FAIL", name); red |= !good; }

// Apple's function from its fifth word on, as this program plays it: it keeps what it was asked with and takes the frame down
uint64_t asked[3];
bool apple_rest(void);
int last_call_ran;
void last_call_rest(void);
__asm__(".text\n.p2align 3\napple_rest:\n adrp x9, asked\n add x9, x9, :lo12:asked\n stp x0, x1, [x9]\n str x2, [x9, #16]\n mov w0, #1\n"
	" ldp x29, x30, [sp, #0x60]\n add sp, sp, #0x70\n ret\n");

// Apple's other two from their fifth word on: the count of a state is raised, and a count that is not 0 is a yes
uint32_t overridden_asked;
void counts_rest(void);
void overridden_rest(void);
__asm__(".text\n.globl counts_rest, overridden_rest\n.p2align 3\ncounts_rest:\n ldr w8, [x0, #0x418]\n add w8, w8, #1\n str w8, [x0, #0x418]\n"
	" ldp x29, x30, [sp, #0x20]\n ldp x20, x19, [sp, #0x10]\n ldp x28, x27, [sp], #0x30\n ret\n"
	"overridden_rest:\n adrp x9, overridden_asked\n add x9, x9, :lo12:overridden_asked\n ldr w8, [x9]\n add w8, w8, #1\n str w8, [x9]\n ldr w8, [x0, #0x418]\n cmp w8, #0\n cset w0, ne\n"
	" ldp x29, x30, [sp, #0x20]\n ldp x20, x19, [sp, #0x10]\n add sp, sp, #0x30\n ret\n");

#define MATCHES 0x1f334
#define OVERRIDDEN 0x9058
#define COUNTS 0x1916c
enum { TEXT = 0x2c000 };
static const uint8_t uuid[16] = { 0xd7, 0x53, 0xcb, 0xa8, 0xf4, 0xed, 0x38, 0x13, 0xb9, 0x1c, 0xc6, 0xf0, 0x49, 0x18, 0xfc, 0xf4 };
static const uint32_t words[][2] = { { 0x1f334, 0xd101c3ff }, { 0x1f338, 0xa90457f6 }, { 0x1f33c, 0xa9054ff4 }, { 0x1f340, 0xa9067bfd }, { 0x1f354, 0xf9401416 }, { 0x1f368, 0x36a00256 }, { 0x1f3b0, 0xf9403660 },
	{ 0x9058, 0xd100c3ff }, { 0x905c, 0xa9014ff4 }, { 0x9060, 0xa9027bfd }, { 0x9064, 0x910083fd }, { 0x9068, 0xb9441813 },
	{ 0x1916c, 0xa9bd6ffc }, { 0x19170, 0xa9014ff4 }, { 0x19174, 0xa9027bfd }, { 0x19178, 0x910083fd }, { 0x19188, 0xb9041809 },
	{ 0x17380, 0xa942a688 }, { 0x1738c, 0xf8297913 }, { 0x20864, 0x36b000c8 }, { 0x2184c, 0x97ffd6c0 }, { 0x2186c, 0x97ffde40 },
	{ 0x2327c, 0x528f2c88 }, { 0x23280, 0x72ad8688 }, { 0x1736c, 0xb9004008 }, { 0x17388, 0xf9001a8a },
	{ 0x20480, 0xf9401e79 }, { 0x20484, 0xf9401b28 }, { 0x20488, 0xb40004c8 }, { 0x2048c, 0xf940173a }, { 0x20490, 0xb940433b }, { 0x20494, 0xd37df11c }, { 0x20498, 0xb9404328 },
	{ 0x204b0, 0xaa1503e2 }, { 0x204b4, 0x94000b72 }, { 0x204c0, 0x54000300 }, { 0x20520, 0xf9402268 },
	{ 0x24828, 0xf9400b48 }, { 0x2482c, 0xb40003e8 }, { 0x24830, 0xf940075b }, { 0x24834, 0xb940235c }, { 0x24838, 0xd37df116 }, { 0x2483c, 0xb9402348 }, { 0x2484c, 0xf9401e81 },
	{ 0x24854, 0xaa1303e2 }, { 0x24858, 0x97fffa89 }, { 0x24894, 0xf10022d6 }, { 0x248a8, 0x91002318 } };
enum { WORDS = sizeof(words) / sizeof(words[0]) };

static void put(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }

// an image's load commands: some others, then LC_ID_DYLIB with NAME (or none), then another
static size_t image(uint8_t* mh, const char* name, int before)
{
	uint8_t* p = mh + 32;
	uint32_t n = 0;

	put(mh, 0xfeedfacf);
	for (int i = 0; i < before; i++, n++) { uint32_t size = 72 + 80 * (i % 3); put(p, 0x19); put(p + 4, size); p += size; }
	if (name)
	{
		uint32_t size = (24 + strlen(name) + 1 + 7) & ~7u;
		put(p, 0xd); put(p + 4, size); put(p + 8, 24); strcpy((char*) p + 24, name); p += size; n++;
	}
	put(p, 0xc); put(p + 4, 64); put(p + 8, 24); strcpy((char*) p + 24, "/usr/lib/libOther.dylib"); p += 64; n++;
	put(mh + 16, n); put(mh + 20, p - mh - 32);
	return p - mh;
}

static void names(void)
{
	static const char* const all[] = { "/usr/lib/libA.dylib", "/usr/lib/libA.dylib2", "/usr/lib/libB.dylib", "/root/usr/lib/libA.dylib", "/usr/lib/libOther.dylib", "", "/" };
	const int n = sizeof(all) / sizeof(all[0]);
	uint8_t mh[4096], loader[512];
	int wrong = 0, asks = 0, yes = 0;

	for (int path = 0; path < n; path++) for (int name = -1; name < n; name++) for (int bit = 0; bit < 2; bit++) for (int before = 0; before < 9; before += 4) for (int ask = 0; ask < n; ask++)
	{
		uint64_t bits = 0x90 | (uint64_t) bit << 20 | 0xffffffff00000000u | 0x40000u, at = (uint64_t) mh;
		bool want = !strcmp(all[ask], all[path]) || (bit && name >= 0 && !strcmp(all[ask], all[name]));

		memset(mh, 0, sizeof(mh)); memset(loader, 0, sizeof(loader));
		image(mh, name < 0 ? NULL : all[name], before);
		memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8); strcpy((char*) loader + 0x90, all[path]);
		wrong += sim_names_matches(loader, NULL, all[ask]) != want; asks++; yes += want;
	}
	say("a library matches by its path or by its other name, and by nothing else", wrong == 0 && asks == 2352 && yes > 100);

	// a pseudo library: Apple's own code answers, with the same three words, unless the path has said yes already
	void* pseudo = loader;
	uint64_t bits = 0x90;
	memset(loader, 0, sizeof(loader)); memcpy(loader + 0x68, &pseudo, 8); memcpy(loader + 0x28, &bits, 8); strcpy((char*) loader + 0x90, "/p");
	sim_names_apple_rest = (uint64_t) apple_rest; memset(asked, 0, sizeof(asked));
	bool first = sim_names_matches(loader, "state", "/p") && asked[0] == 0;
	const char* q = "/q";
	say("a pseudo library is asked in Apple's own way", first && sim_names_matches(loader, (void*) 0x5151, q) && asked[0] == (uint64_t) loader && asked[1] == 0x5151 && asked[2] == (uint64_t) q);

	// a header whose commands are cut short names nothing
	uint64_t at = (uint64_t) mh; bits = 0x90 | 1u << 20; pseudo = NULL;
	memset(mh, 0, sizeof(mh)); image(mh, "/n", 0); put(mh + 36, 4);
	memcpy(loader + 0x68, &pseudo, 8); memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8);
	say("a header that is cut short names no library", !sim_names_matches(loader, NULL, "/n"));
	image(mh, "/n", 0); put(mh + 36, 24);
	say("a name that lies behind its command is none", !sim_names_matches(loader, NULL, "/n"));
	memset(mh, 0, sizeof(mh)); put(mh + 16, 4); put(mh + 32, 0x19); put(mh + 36, 4); put(mh + 40, 56);   // behind a command of 4 bytes nothing is read
	put(mh + 92, 0xd); put(mh + 96, 32); put(mh + 100, 24); strcpy((char*) mh + 116, "/n");             // where one that went on would find a name
	say("a command that is too short to be one ends the search", !sim_names_matches(loader, NULL, "/n"));
}

// D435: a list of loaders as dyld keeps it: how many, and a count of its changes that goes up by one for each
#define NAMES 40
static struct { uint8_t* loader[5000]; uint64_t size; uint32_t changes; uint8_t state[0x500]; } list;
static uint8_t* lib_headers;

// a loader whose path is path WHICH and whose library calls itself name OTHER (or nothing), written over what lay there
static void library(uint8_t* loader, int which, int other, bool pseudo)
{
	static uint8_t some[8]; void* p = pseudo ? some : NULL;
	uint8_t* mh = lib_headers + 4096 * (other + 1);
	uint64_t at = (uint64_t) mh, bits = 0x90 | (uint64_t) (other >= 0) << 20 | 0xffffffff00000000u;

	memset(loader, 0, 256); put(loader, 0x6c347964);
	memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8); memcpy(loader + 0x68, &p, 8); sprintf((char*) loader + 0x90, "/r/usr/lib/lib%d.dylib", which);
}

static void tell_list(void)
{
	uint64_t data = (uint64_t) list.loader;
	memcpy(list.state + 0x28, &data, 8); memcpy(list.state + 0x30, &list.size, 8); memcpy(list.state + 0x40, &list.changes, 4);
}

static size_t first_asked_one_by_one(const char* path)
{
	for (size_t i = 0; i < list.size; i++) if (sim_names_matches(list.loader[i], list.state, path)) return i;
	return list.size;
}

static bool listed(const uint8_t* loader)
{
	for (size_t i = 0; i < list.size; i++) if (list.loader[i] == loader) return true;
	return false;
}

static void index_of_names(void)
{
	static uint8_t room[5000][256];
	int wrong = 0, before = 0, asks = 0, found = 0, longer = 0;
	unsigned seed = 1226, next = 0;

	lib_headers = calloc(NAMES + 1, 4096);
	for (int i = 0; i < NAMES; i++) { char name[64]; sprintf(name, "/usr/lib/lib%d.dylib", i); image(lib_headers + 4096 * (i + 1), name, i % 9); }
	for (int step = 0; step < 60000; step++)
	{
		int what = rand_r(&seed) % 100;   // a library is added; one goes, wherever it lies, and its loader's memory is another one's at once; two of them at one change; the memory of the list moves
		if (what < 40 && list.size < 200) { do next = (next + 1) % 300; while (listed(room[next])); library(list.loader[list.size] = room[next], rand_r(&seed) % NAMES, rand_r(&seed) % (NAMES + 1) - 1, false); list.size++; list.changes++; }
		else if (what < 44 && list.size > 0) { size_t at = rand_r(&seed) % list.size; uint8_t* gone = list.loader[at]; memmove(&list.loader[at], &list.loader[at + 1], (list.size - at) * 8); list.size--; list.changes++;
			if (what < 43) { library(gone, rand_r(&seed) % NAMES, rand_r(&seed) % (NAMES + 1) - 1, false); list.loader[list.size++] = gone; list.changes++; } }
		else if (what < 45 && list.size > 2) { list.size -= 2; list.changes++; }
		else if (what < 47) list.changes++;
		if (step % 5000 == 4999) { list.size = 0; list.changes = 0; }
		tell_list();
		char path[64]; sprintf(path, "%s/usr/lib/lib%d.dylib%s", rand_r(&seed) % 2 ? "/r" : "", rand_r(&seed) % NAMES, rand_r(&seed) % 9 ? "" : "x");
		size_t want = first_asked_one_by_one(path);
		wrong += sim_names_first(list.state + 0x20, list.state, path) != want; asks++; found += want < list.size;
	}
	say("the walk begins at the first library that matches, or is over, after every change of the list", wrong == 0 && asks == 60000 && found > 10000 && asks - found > 5000);

	// a library that Apple's code must be asked about, and more libraries than the index has places for: the walk begins before them
	list.size = 0; list.changes += 7;
	for (int i = 0; i < 10; i++) { library(list.loader[i] = room[i], i, -1, i == 6); list.size++; list.changes++; }
	tell_list();
	before += sim_names_first(list.state + 0x20, list.state, "/r/usr/lib/lib3.dylib") != 3; before += sim_names_first(list.state + 0x20, list.state, "/r/usr/lib/lib8.dylib") != 6;
	before += sim_names_first(list.state + 0x20, list.state, "/none") != 6;
	put(room[2], 1); list.changes++; tell_list();   // what is no loader of the kind that is known is not read
	before += sim_names_first(list.state + 0x20, list.state, "/r/usr/lib/lib3.dylib") != 2;
	say("the walk begins no later than at a library that Apple's code tells of", before == 0);
	list.size = 0; list.changes++;
	for (int i = 0; i < 5000; i++) { library(list.loader[i] = room[i], i, i % NAMES, false); list.size++; list.changes++; }
	tell_list();
	size_t known = sim_names_first(list.state + 0x20, list.state, "/none");
	for (int i = 0; i < 5000; i += 7) { char path[64]; sprintf(path, "/r/usr/lib/lib%d.dylib", i); size_t first = sim_names_first(list.state + 0x20, list.state, path); longer += first != (i < (int) known ? (size_t) i : known); }
	say("a list that is longer than the index is known at its head", known > 1500 && known < 5000 && longer == 0);
	int hits = 0;
	for (int i = 0; i < 3000000; i++) { char path[32] = "/n"; for (int k = 2, n = i; k < 9; k++, n /= 10) path[k] = '0' + n % 10; hits += sim_names_first(list.state + 0x20, list.state, path) != known; }
	say("three million names that no library has are found nowhere", hits == 0);
	say("another list is walked from its first library on", sim_names_first(list.state + 0x48, list.state, "/r/usr/lib/lib3.dylib") == 0);
	list.size = 0; list.changes = 0; tell_list();
}

// D434: libraries are added to a state as dyld does it, in every order of up to four of them, and after each one the question is asked
static void overridden(void)
{
	enum { KERNEL, PLATFORM, PTHREAD, OTHER, UNNAMED, KINDS };
	static const char* const names[KINDS] = { "/usr/lib/system/libsystem_kernel.dylib", "/usr/lib/system/libsystem_platform.dylib", "/usr/lib/system/libsystem_pthread.dylib", "/usr/lib/system/libsystem_c.dylib", NULL };
	static uint8_t mh[KINDS][4096], loader[KINDS][512], plain[512], state[0x500];
	const uint8_t* list[8];
	int asks = 0, wrong = 0, early = 0;

	for (int k = 0; k < KINDS; k++)
	{
		uint64_t at = (uint64_t) mh[k], bits = 0x90 | 1u << 20 | 1u << 22;
		image(mh[k], names[k], 3); memcpy(loader[k] + 0x20, &at, 8); memcpy(loader[k] + 0x28, &bits, 8); strcpy((char*) loader[k] + 0x90, "/r/usr/lib/system/libsystem_kernel.dylib");
	}
	uint64_t bits = 0x90, at = (uint64_t) mh[KERNEL];   // the same name on a loader that overrides nothing: dyld would not count it, and we do not either
	memcpy(plain, loader[KERNEL], 512); memcpy(plain + 0x20, &at, 8); memcpy(plain + 0x28, &bits, 8);
	sim_names_counts_rest = (uint64_t) counts_rest; sim_names_overridden_rest = (uint64_t) overridden_rest;
	for (int order = 0; order < 6 * 6 * 6 * 6; order++)
	{
		int result[2]; pid_t child;
		if (pipe(result) != 0) exit(2);
		if ((child = fork()) == 0)   // the count of the system layer is the process's
		{
			uint64_t n = 2, data = (uint64_t) list; bool others = false; int bad = sim_names_overridden(state), apples = 0;   // nothing counted yet: no
			for (int i = 0, o = order; i < 4; i++, o /= 6)
			{
				int kind = o % 6;
				list[0] = loader[KERNEL]; list[1] = loader[OTHER]; list[n++] = kind < KINDS ? loader[kind] : plain;   // what lies before the last one was counted before
				memcpy(state + 0x28, &data, 8); memcpy(state + 0x30, &n, 8);
				overridden_asked = 0; sim_names_counts(state); others |= kind >= OTHER;
				bad += sim_names_overridden(state) != others; apples += overridden_asked != others;
				uint32_t count; memcpy(&count, state + 0x418, 4); bad += count != (uint32_t) i + 1;
			}
			bad = bad << 8 | apples; if (write(result[1], &bad, 4) != 4) _exit(1);
			_exit(0);
		}
		int bad = -1, status;
		close(result[1]);   // so that a child that dies is read as such
		if (read(result[0], &bad, 4) != 4) bad = -1;
		waitpid(child, &status, 0); close(result[0]); if (status) bad = -1;
		wrong += bad >> 8 != 0; early += (bad & 255) != 0; asks++;
	}
	say("a library in the place of one in the cache is a yes, unless it is one of the system layer's three; dyld's own count goes on", asks == 1296 && wrong == 0);
	say("a yes is Apple's to say", early == 0);
	uint64_t none = 0; memcpy(state + 0x30, &none, 8); sim_names_counts(state);
	say("a count without a list is a yes", sim_names_overridden(state));
}

static uint8_t* map_sim(const char* root, bool our_build, int other_word)
{
	char path[PATH_MAX];
	uint8_t* text = calloc(1, TEXT);

	image(text, NULL, 2);
	uint32_t n, off = 32, size;
	memcpy(&n, text + 16, 4);
	for (uint32_t i = 0; i < n; i++, off += size) memcpy(&size, text + off + 4, 4);
	put(text + off, 0x1b); put(text + off + 4, 24); memcpy(text + off + 8, uuid, 16); text[off + 8] ^= !our_build; put(text + 16, n + 1);
	for (size_t i = 0; i < WORDS; i++) put(text + words[i][0], words[i][1] ^ (other_word == (int) i));
	snprintf(path, sizeof(path), "%s/usr", root); mkdir(path, 0755); strcat(path, "/lib"); mkdir(path, 0755); strcat(path, "/dyld_sim"); unlink(path);
	int fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0644);
	if (write(fd, text, TEXT) != TEXT) exit(2);
	free(text);
	return mmap(NULL, TEXT, PROT_READ | PROT_EXEC, MAP_PRIVATE, fd, 0);
}

// host dyld's last call: its four words, then what this program plays for the rest of it
static uint8_t* last_call(uint32_t first)
{
	uint8_t* page = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	uint64_t flag = (uint64_t) &last_call_ran;
	uint32_t w[] = { first, 0xa9017bfd, 0x910043fd, 0xf90007ff, 0x580000c9 /* ldr x9, flag */, 0x5280002a /* mov w10, #1 */, 0xb900012a /* str w10, [x9] */, 0xa9417bfd, 0x910083ff, 0xd65f03c0 };

	memcpy(page + 0x80, w, sizeof(w)); memcpy(page + 0x80 + 4 * 10, &flag, 8);
	mprotect(page, 4096, PROT_READ | PROT_EXEC); __builtin___clear_cache((char*) page, (char*) page + 4096);
	return page + 0x80;
}

static int mappings(const uint8_t* at)
{
	char line[600]; int n = 0; unsigned long s, e; char perms[5];
	FILE* f = fopen("/proc/self/maps", "r");
	while (fgets(line, sizeof(line), f)) if (sscanf(line, "%lx-%lx %4s", &s, &e, perms) == 3 && s < (unsigned long) at + TEXT && e > (unsigned long) at) n += strcmp(perms, "r-xp") ? 100 : 1;
	fclose(f);
	return n;
}

// D435: the two places in dyld's functions, entered with the registers as they hold them there and left at the loop or behind it. `came` gets
// where (1 the loop, 2 behind it) and the registers that the loop goes on with.
uint64_t came[5];
void came_loop1(void); void came_none1(void); void came_loop2(void); void came_none2(void);
void enter1(const void* site, uint64_t size, const uint8_t* state, const char* path);
void enter2(const void* site, uint64_t size, const uint8_t* state, const char* path, const uint8_t* vector);
#define KEEP " stp x29, x30, [sp, #-0x60]!\n stp x19, x20, [sp, #0x10]\n stp x21, x22, [sp, #0x20]\n stp x23, x24, [sp, #0x30]\n stp x25, x26, [sp, #0x40]\n stp x27, x28, [sp, #0x50]\n"
#define BACK " ldp x19, x20, [sp, #0x10]\n ldp x21, x22, [sp, #0x20]\n ldp x23, x24, [sp, #0x30]\n ldp x25, x26, [sp, #0x40]\n ldp x27, x28, [sp, #0x50]\n ldp x29, x30, [sp], #0x60\n ret\n"
#define CAME(n, a, b, c) " adrp x9, came\n add x9, x9, :lo12:came\n mov x10, #" #n "\n stp x10, " a ", [x9]\n stp " b ", " c ", [x9, #16]\n" BACK
__asm__(".text\n.globl came_loop1, came_none1, came_loop2, came_none2, enter1, enter2\n.p2align 3\n"
	"enter1:\n" KEEP " mov x16, x0\n mov x8, x1\n mov x25, x2\n mov x21, x3\n mov x26, #0\n mov x27, #0\n mov x28, #0\n br x16\n"
	"enter2:\n" KEEP " mov x16, x0\n mov x8, x1\n mov x19, x3\n mov x26, x4\n sub sp, sp, #0x50\n mov x20, sp\n str x2, [x20, #0x38]\n mov x27, #0\n mov x28, #0\n mov x22, #0\n br x16\n"
	"came_loop1:\n" CAME(1, "x26", "x27", "x28")
	"came_none1:\n" CAME(2, "x26", "x27", "x28")
	"came_loop2:\n add sp, sp, #0x50\n" CAME(1, "x27", "x28", "x22")
	"came_none2:\n add sp, sp, #0x50\n" CAME(2, "x27", "x28", "x22"));

static void jump_at(uint8_t* at, void (*to)(void))
{
	uint32_t w[2] = { 0x58000050, 0xd61f0200 }; memcpy(at, w, 8); memcpy(at + 8, &to, 8);
}

static void loops(uint8_t* sim)
{
	static uint8_t room[6][256];
	int wrong = 0;

	mprotect(sim, TEXT, PROT_READ | PROT_WRITE);
	jump_at(sim + 0x20498, came_loop1); jump_at(sim + 0x20520, came_none1); jump_at(sim + 0x2483c, came_loop2); jump_at(sim + 0x248a8, came_none2);
	__builtin___clear_cache((char*) sim, (char*) sim + TEXT); mprotect(sim, TEXT, PROT_READ | PROT_EXEC);
	list.size = 0; list.changes = 41;
	for (int i = 0; i < 6; i++) { library(list.loader[i] = room[i], i, -1, false); list.size++; list.changes++; }
	for (int size = 0; size <= 6; size += 6) for (int which = 0; which < 8; which++) for (int loop = 1; loop <= 2; loop++) for (int other = 0; other < loop; other++)
	{
		char path[64]; sprintf(path, "/r/usr/lib/lib%d.dylib", which);
		uint8_t* state = list.state; list.size = size; tell_list(); memcpy(state + 0x48, state + 0x20, 0x28);   // getLoader walks a second list, too, which has no index
		uint64_t begin = other || which >= size ? 0 : which, there = size > 0 && (other || which < size);
		memset(came, 0, sizeof(came));
		if (loop == 1) enter1(sim + 0x20488, size, state, path); else enter2(sim + 0x2482c, size, state, path, state + (other ? 0x48 : 0x20));
		wrong += came[0] != (there ? 1 : 2);
		if (there) wrong += came[1] != (uint64_t) &list.loader[begin] || (uint32_t) came[2] != list.changes || came[3] != (size - begin) * 8;
	}
	say("both loops go on at the first library that matches with what is left of the list, or are over", wrong == 0);
	list.size = 0; tell_list();
}

static void whole(const char* root)
{
	static uint8_t mh[4096], loader[512];
	uint64_t at = (uint64_t) mh, bits = 0x90 | 1u << 20;

	image(mh, "/usr/lib/libA.dylib", 6); memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8); strcpy((char*) loader + 0x90, "/r/usr/lib/libA.dylib");
	for (int other = -1; other < WORDS; other++)
	{
		char name[100];
		uint8_t* sim = map_sim(root, true, other); uint8_t* call = last_call(0xd10083ff);
		uint32_t was, is, call_is; memcpy(&was, sim + MATCHES, 4);
		uint8_t before[32]; memcpy(before, sim + OVERRIDDEN, 16); memcpy(before + 16, sim + COUNTS, 16);

		sim_names_arm(root, (unsigned long) call); memcpy(&call_is, call, 4);
		last_call_ran = 0; ((void (*)(void)) call)();
		memcpy(&is, sim + MATCHES, 4);
		if (other < 0)
		{
			bool (*f)(const void*, const void*, const char*) = (void*) (sim + MATCHES);
			say("the known build: the loader's own function answers through ours, and what the call did is done", last_call_ran == 1 && is == 0x58000050 && call_is == 0x58000050
				&& f(loader, NULL, "/usr/lib/libA.dylib") && f(loader, NULL, "/r/usr/lib/libA.dylib") && !f(loader, NULL, "/usr/lib/libB.dylib"));
			say("its image stays one mapping that is read and run, not written", mappings(sim) == 1);
			say("the way back of a pseudo library goes to the fifth word", sim_names_apple_rest == (uint64_t) sim + MATCHES + 16);
			say("so do the ways back of the count and of the question", sim_names_counts_rest == (uint64_t) sim + COUNTS + 16 && sim_names_overridden_rest == (uint64_t) sim + OVERRIDDEN + 16);
			static uint8_t state[0x500], lib[4096], kernel[512]; const uint8_t* list[1] = { kernel }; uint64_t data[2] = { (uint64_t) list, 1 }, lib_at = (uint64_t) lib, lib_bits = 0x90 | 1u << 22;
			image(lib, "/usr/lib/system/libsystem_kernel.dylib", 0); memcpy(kernel + 0x20, &lib_at, 8); memcpy(kernel + 0x28, &lib_bits, 8); memcpy(state + 0x28, data, 16);
			sim_names_counts_rest = (uint64_t) counts_rest; ((void (*)(uint8_t*)) (sim + COUNTS))(state); uint32_t count; memcpy(&count, state + 0x418, 4);
			loops(sim);
			say("the known build: its count goes through ours, and with the kernel's library alone its question says no", count == 1 && !((bool (*)(const uint8_t*)) (sim + OVERRIDDEN))(state));
		}
		else
		{
			snprintf(name, sizeof(name), "word %d is another one: nothing is changed", other);
			say(name, last_call_ran == 1 && is == was && mappings(sim) == 1 && memcmp(sim + OVERRIDDEN, before, 16) == 0 && memcmp(sim + COUNTS, before + 16, 16) == 0);
		}
		munmap(sim, TEXT);
	}
	uint8_t* sim = map_sim(root, false, -1); uint8_t* call = last_call(0xd10083ff); uint32_t is, call_is;
	sim_names_arm(root, (unsigned long) call); memcpy(&call_is, call, 4); last_call_ran = 0; ((void (*)(void)) call)(); memcpy(&is, sim + MATCHES, 4);
	say("a build that is not known: host dyld and the image are as they were", call_is == 0xd10083ff && is == 0xd101c3ff && last_call_ran == 1);
	munmap(sim, TEXT); sim = map_sim(root, true, -1); call = last_call(0xd100c3ff);
	sim_names_arm(root, (unsigned long) call); memcpy(&call_is, call, 4); memcpy(&is, sim + MATCHES, 4);
	say("a host dyld with another entry there is left alone", call_is == 0xd100c3ff && is == 0xd101c3ff);
	sim_names_arm(root, 0); sim_names_arm(NULL, (unsigned long) call); sim_names_arm("/nowhere", (unsigned long) call); memcpy(&call_is, call, 4);
	say("no such call, no runtime, no loader in it: nothing happens", call_is == 0xd100c3ff);
	munmap(sim, TEXT);
}

int main(int argc, char** argv)
{
	names();
	index_of_names();
	overridden();
	whole(argv[argc - 1]);
	return red;
}
