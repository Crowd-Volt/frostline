// D446: the tree's own mldr elfcalls/sim_names.c on the runtime build that it knows (23F77). The image that it is led
// into is written here: the words it relies on, and stand-ins for what lies behind them. Prints one line per case; exit 1 with a red one.
#define _GNU_SOURCE
#include "sim_names.c"
#include <pthread.h>
#include <stdlib.h>
#include <sys/wait.h>

int mldr_diag_fd = -1; // mldr.c's
unsigned long long mldr_diag_dev, mldr_diag_ino;
static int red;
static void say(const char* name, bool good) { printf("%s %s\n", good ? "ok  " : "FAIL", name); red |= !good; }
static void put(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }

enum { TEXT = 0x50000, NAMED = 60, ROOM = 5000 };
static struct { const uint8_t* loader[ROOM]; uint64_t size; } list, later;   // the loaded libraries and the ones whose load is put off
static uint8_t state[0x500], headers[NAMED + 1][256], (*room)[256];

// a loader whose path is path WHICH and whose library calls itself name OTHER (or nothing), written over what lay there
static void library(uint8_t* loader, int which, int other, bool pseudo)
{
	static uint8_t some[8]; void* p = pseudo ? some : NULL;
	uint64_t at = (uint64_t) headers[other + 1], bits = 0x90 | (uint64_t) (other >= 0) << 20 | 0xffffffff00000000u;

	memset(loader, 0, 256); put(loader, SIM_LOADER_MAGIC);
	memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8); memcpy(loader + 0x68, &p, 8); sprintf((char*) loader + 0x90, "/r/usr/lib/lib%d.dylib", which);
}

static void tell(void)
{
	const void* data = list.loader; memcpy(state + 0x28, &data, 8); memcpy(state + 0x30, &list.size, 8);
	data = later.loader; memcpy(state + 0x48, &data, 8); memcpy(state + 0x50, &later.size, 8);
}

// what RuntimeState::add does from its fifth word on, as this program plays it: the loader goes to the end of the list
__attribute__((used)) static void plays_add(uint8_t* s, const uint8_t* loader) { if (s == state) { list.loader[list.size++] = loader; tell(); } }
void add_rest(void);
void add(const void* entry, uint8_t* s, const uint8_t* loader);
__asm__(".text\n.globl add_rest, add\n.p2align 3\nadd_rest:\n bl plays_add\n ldp x29, x30, [sp, #0x20]\n ldp x20, x19, [sp, #0x10]\n ldp x22, x21, [sp], #0x30\n ret\n"
	"add:\n mov x16, x0\n mov x0, x1\n mov x1, x2\n br x16\n");
static uint8_t* sim;
static void added_to_list(uint8_t* loader) { add(sim + 0x116b4, state, loader); }

static size_t one_by_one(const char* path)
{
	for (size_t i = 0; i < list.size; i++) if (sim_names_matches(list.loader[i], path)) return i;
	return list.size;
}
static bool lies_in(const uint8_t* loader)
{
	for (size_t i = 0; i < list.size; i++) if (list.loader[i] == loader) return true;
	for (size_t i = 0; i < later.size; i++) if (later.loader[i] == loader) return true;
	return false;
}
static const uint8_t* take(size_t at, int count)
{
	const uint8_t* gone = list.loader[at]; memmove(&list.loader[at], &list.loader[at + count], (list.size - at - count) * 8); list.size -= count; return gone;
}
static unsigned seed = 446;
static int any(int n) { return rand_r(&seed) % n; }
static void some_path(char* path) { sprintf(path, "%s/usr/lib/lib%d.dylib%s", any(2) ? "/r" : "", any(NAMED), any(9) ? "" : "x"); }

// an image's load commands: some others, then LC_ID_DYLIB with NAME (or none), then another
static void image(uint8_t* mh, const char* name, int before)
{
	uint8_t* p = mh + 32;
	uint32_t n = 0;

	put(mh, 0xfeedfacf);
	for (int i = 0; i < before; i++, n++) { uint32_t size = 72 + 80 * (i % 3); put(p, 0x19); put(p + 4, size); p += size; }
	if (name) { uint32_t size = (24 + strlen(name) + 1 + 7) & ~7u; put(p, 0xd); put(p + 4, size); put(p + 8, 24); strcpy((char*) p + 24, name); p += size; n++; }
	put(p, 0xc); put(p + 4, 64); put(p + 8, 24); strcpy((char*) p + 24, "/usr/lib/libOther.dylib"); n++;
	put(mh + 16, n);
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

		memset(mh, 0, sizeof(mh)); memset(loader, 0, sizeof(loader)); image(mh, name < 0 ? NULL : all[name], before);
		memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8); strcpy((char*) loader + 0x90, all[path]);
		wrong += sim_names_matches(loader, all[ask]) != want; asks++; yes += want;
	}
	say("a library matches by its path or by its other name, and by nothing else", wrong == 0 && asks == 2352 && yes > 100);
	uint64_t at = (uint64_t) mh, bits = 0x90 | 1u << 20;   // a header whose commands are cut short names nothing
	memset(mh, 0, sizeof(mh)); memset(loader, 0, sizeof(loader)); image(mh, "/n", 0); put(mh + 36, 4);
	memcpy(loader + 0x20, &at, 8); memcpy(loader + 0x28, &bits, 8);
	say("a header that is cut short names no library", !sim_names_matches(loader, "/n"));
	image(mh, "/n", 0); put(mh + 36, 24);
	say("a name that lies behind its command is none", !sim_names_matches(loader, "/n"));
	memset(mh, 0, sizeof(mh)); put(mh + 16, 4); put(mh + 32, 0x19); put(mh + 36, 4); put(mh + 40, 56);   // behind a command of 4 bytes nothing is read
	put(mh + 92, 0xd); put(mh + 96, 32); put(mh + 100, 24); strcpy((char*) mh + 116, "/n");             // where one that went on would find a name
	say("a command that is too short to be one ends the search", !sim_names_matches(loader, "/n"));
	void* pseudo = loader; memcpy(loader + 0x68, &pseudo, 8);
	say("a library whose name Apple's code must tell is one to ask", sim_names_matches(loader, "/other"));
}

static void index_follows(void)
{
	int wrong = 0, asks = 0, found = 0, again = 0, next = 0;

	for (int step = 0; step < 200000; step++)
	{
		int what = any(100);
		if (what < 35 && list.size < 150) { do next = (next + 1) % 300; while (lies_in(room[next])); library(room[next], any(NAMED), any(NAMED + 1) - 1, false); added_to_list(room[next]); }
		else if (what < 42 && list.size > 0)   // one goes, the last as often as any other, and the next one has its memory: at the end of the list again
		{
			uint8_t* gone = (uint8_t*) take(any(2) ? list.size - 1 : (size_t) any(list.size), 1);
			if (any(4)) { library(gone, any(NAMED), any(NAMED + 1) - 1, false); added_to_list(gone); again++; }
			if (any(2) && later.size > 0) list.loader[list.size++] = later.loader[--later.size];   // and one whose load was put off comes back, which is not told
		}
		else if (what < 46 && list.size > 0 && later.size < 100) later.loader[later.size++] = take(any(list.size), 1);
		else if (what < 50 && later.size > 0) { size_t at = any(list.size + 1); memmove(&list.loader[at + 1], &list.loader[at], (list.size - at) * 8); list.loader[at] = later.loader[--later.size]; list.size++; }
		else if (what < 51 && list.size > 3) take(any(list.size - 2), 2);
		else if (what < 52 && list.size > 3) { size_t a = any(list.size), b = any(list.size); const uint8_t* x = list.loader[a]; list.loader[a] = list.loader[b]; list.loader[b] = x; }
		else if (what < 53) for (int i = 0; i < 70 && list.size < 230; i++) { do next = (next + 1) % 300; while (lies_in(room[next])); library(room[next], any(NAMED), -1, false); added_to_list(room[next]); }
		if (step % 5000 == 4999) list.size = later.size = 0;
		tell();
		if (any(3) != 0) continue;   // several changes between two questions, too
		char path[64]; some_path(path);
		size_t want = one_by_one(path);
		wrong += sim_names_first(state + 0x20, state, path) != want; asks++; found += want < list.size;
	}
	say("the walk begins at the first library that matches, or is over, after every change of the list", wrong == 0 && asks > 60000 && found > 20000 && asks - found > 10000 && again > 5000);

	// the last loader goes, a new one takes its memory and its place, and one that was put off comes in behind it: as long as before, plus one that nobody told of
	list.size = later.size = 0;
	for (int i = 0; i < 10; i++) { library(room[i], i, -1, false); added_to_list(room[i]); }
	sim_names_first(state + 0x20, state, "/none"); library(room[20], 20, -1, false);
	take(9, 1); library(room[9], 33, -1, false); added_to_list(room[9]); list.loader[list.size++] = room[20]; tell();
	say("a new loader at the place and the address of an old one is a new one",
		sim_names_first(state + 0x20, state, "/r/usr/lib/lib33.dylib") == 9 && sim_names_first(state + 0x20, state, "/r/usr/lib/lib9.dylib") == 11 && sim_names_first(state + 0x20, state, "/r/usr/lib/lib20.dylib") == 10);

	int before = 0;
	list.size = 0;
	for (int i = 0; i < 10; i++) { library(room[i], i, -1, i == 6); added_to_list(room[i]); }
	before += sim_names_first(state + 0x20, state, "/r/usr/lib/lib3.dylib") != 3; before += sim_names_first(state + 0x20, state, "/r/usr/lib/lib8.dylib") != 6;
	before += sim_names_first(state + 0x20, state, "/none") != 6;
	put(room[2], 1); added_to_list(room[10]); list.size--; tell();   // what is no loader of the kind that is known is not read
	before += sim_names_first(state + 0x20, state, "/r/usr/lib/lib3.dylib") != 2;
	say("the walk begins no later than at a library that Apple's code tells of", before == 0);
	list.size = 0;
	int longer = 0;
	for (int i = 0; i < ROOM; i++) { library(room[i], i, i % NAMED, false); added_to_list(room[i]); if (i % 50 == 49) sim_names_first(state + 0x20, state, "/none"); }
	size_t known = sim_names_first(state + 0x20, state, "/none");
	for (int i = 0; i < ROOM; i += 7) { char path[64]; sprintf(path, "/r/usr/lib/lib%d.dylib", i); longer += sim_names_first(state + 0x20, state, path) != (i < (int) known ? (size_t) i : known); }
	say("a list that is longer than the index is known at its head", known > 1500 && known < ROOM && longer == 0);
	say("another list is walked from its first library on", sim_names_first(state + 0x40, state, "/r/usr/lib/lib3.dylib") == 0);

	// a fork while another thread asks: the child's questions are answered, by walking the list
	atomic_flag_test_and_set(&list_index.busy);
	bool walks = sim_names_first(state + 0x20, state, "/r/usr/lib/lib3.dylib") == 0;
	atomic_flag_clear(&list_index.busy);
	say("a question in the middle of another one walks the list", walks && sim_names_first(state + 0x20, state, "/r/usr/lib/lib3.dylib") == 3);
	list.size = 0; tell();
}

// The five places in dyld's functions, entered with the registers as they are there and left at the loop or behind it: `came` gets where, the
// list and its bytes as the loop has them, and a sum over the registers that must be as they were
uint64_t came[4], regs[12];   // regs: x19 to x28, x8, sp's own
void enter(const void* site);
#define AT(name, list, bytes) void name##_loop(void); void name##_none(void); __asm__(".text\n.globl " #name "_loop, " #name "_none\n.p2align 3\n" \
	#name "_loop:\n mov x10, #1\n b 1f\n" #name "_none:\n mov x10, #2\n1: adrp x9, came\n add x9, x9, :lo12:came\n stp x10, " #list ", [x9]\n str " #bytes ", [x9, #16]\n b leave\n")
__asm__(".text\n.globl enter\n.p2align 3\nenter:\n stp x29, x30, [sp, #-0x60]!\n stp x19, x20, [sp, #0x10]\n stp x21, x22, [sp, #0x20]\n stp x23, x24, [sp, #0x30]\n"
	" stp x25, x26, [sp, #0x40]\n stp x27, x28, [sp, #0x50]\n mov x29, sp\n mov x16, x0\n adrp x9, regs\n add x9, x9, :lo12:regs\n ldp x19, x20, [x9]\n ldp x21, x22, [x9, #0x10]\n"
	" ldp x23, x24, [x9, #0x20]\n ldp x25, x26, [x9, #0x30]\n ldp x27, x28, [x9, #0x40]\n ldr x8, [x9, #0x50]\n br x16\n"
	"leave:\n stp x19, x20, [sp, #-0x50]!\n stp x21, x22, [sp, #0x10]\n stp x23, x24, [sp, #0x20]\n stp x25, x26, [sp, #0x30]\n stp x27, x28, [sp, #0x40]\n mov x0, sp\n mov x1, x29\n bl kept\n mov sp, x29\n"
	" ldp x19, x20, [sp, #0x10]\n ldp x21, x22, [sp, #0x20]\n ldp x23, x24, [sp, #0x30]\n ldp x25, x26, [sp, #0x40]\n ldp x27, x28, [sp, #0x50]\n ldp x29, x30, [sp], #0x60\n ret\n");
AT(dependents, x25, x26); AT(tried, x27, x21); AT(itself, x27, x21); AT(cached, x26, x21); AT(variants, x26, x27);
static int changed;   // bit n: x19 + n is not what it was
__attribute__((used)) static void kept(const uint64_t* now, const uint64_t* frame)
{
	changed = 0;
	for (int i = 0; i < 10; i++) changed |= (now[i] != regs[i]) << i;
	if ((const uint64_t*) now + 10 != frame) changed |= 1 << 30;   // the stack
}

static void jump_at(uint8_t* at, void (*to)(void)) { uint32_t w[2] = { 0x58000050, 0xd61f0200 }; memcpy(at, w, 8); memcpy(at + 8, &to, 8); }

static void loops(void)
{
	static struct { uint8_t bytes[0x200]; } frame;
	static const struct { uint32_t at, loop, none; int list, bytes; void (*on)(void); void (*over)(void); } where[SIM_LOOPS] = {
		{ 0x19db0, 0x19dc4, 0x19e38, 6, 7, dependents_loop, dependents_none }, { 0x1d8c0, 0x1d8d8, 0x1d8f8, 8, 2, tried_loop, tried_none }, { 0x1d938, 0x1d94c, 0x1d96c, 8, 2, itself_loop, itself_none },
		{ 0x1daac, 0x1dac0, 0x1db28, 7, 2, cached_loop, cached_none }, { 0x1dedc, 0x1deec, 0x1df40, 7, 8, variants_loop, variants_none } };
	int wrong = 0, runs = 0, lost = 0;

	mprotect(sim, TEXT, PROT_READ | PROT_WRITE);
	for (int i = 0; i < SIM_LOOPS; i++) { jump_at(sim + where[i].loop, where[i].on); jump_at(sim + where[i].none, where[i].over); }
	__builtin___clear_cache((char*) sim, (char*) sim + TEXT); mprotect(sim, TEXT, PROT_READ | PROT_EXEC);
	list.size = later.size = 0;
	for (int i = 0; i < 6; i++) { library(room[i], i, -1, false); added_to_list(room[i]); library(room[i + 10], i + 1, -1, false); later.loader[i] = room[i + 10]; }
	for (int size = 0; size <= 6; size += 3) for (int which = 0; which < 8; which++) for (int l = 0; l < SIM_LOOPS; l++) for (int second = 0; second <= (l > 0); second++)
	{
		char path[64]; sprintf(path, "/r/usr/lib/lib%d.dylib", which);
		uint64_t both[2] = { (uint64_t) state + 0x20, (uint64_t) state + 0x40 }, s = (uint64_t) state, p = (uint64_t) path, f = (uint64_t) &frame;
		list.size = later.size = size; tell();
		for (int i = 0; i < 12; i++) regs[i] = 0xabcd0000 + i;
		switch (l)
		{
			case 0: regs[0] = f; memcpy(frame.bytes + 0x30, &s, 8); regs[2] = p; break;                                                        // x19, x21
			case 1: regs[0] = f; memcpy(frame.bytes + 0xe0, both, 16); regs[9] = 8 * second; regs[1] = s; regs[6] = p; break;                    // x19, x28, x20, x25
			case 2: regs[9] = f + 0xe0; memcpy(frame.bytes + 0xe0, both, 16); regs[6] = 8 * second; regs[1] = s; regs[4] = p; break;             // x28, x25, x20, x23
			case 3: regs[9] = f + 0xe0; memcpy(frame.bytes + 0xe0, both, 16); regs[8] = 8 * second; regs[1] = s; regs[4] = p; break;             // x28, x27, x20, x23
			case 4: regs[10] = both[second]; regs[1] = f; memcpy(frame.bytes + 0x38, &s, 8); regs[0] = p; break;                                 // x8, x20, x19
		}
		uint64_t begin = second || which >= size ? 0 : which; bool there = size > 0 && (second || which < size);
		memset(came, 0, sizeof(came)); enter(sim + where[l].at); runs++;
		wrong += came[0] != (there ? 1 : 2);
		if (there) wrong += came[1] != (uint64_t) &(second ? &later : &list)->loader[begin] || came[2] != (size - begin) * 8;
		lost += (changed & ~(1 << where[l].list) & ~(1 << where[l].bytes)) != 0;
	}
	say("each loop goes on at the first library that matches with what is left of the list, or is over", wrong == 0 && runs == 216);
	say("nothing else that the loops keep is changed", lost == 0);
	list.size = later.size = 0; tell();
}

static uint8_t* map_sim(const char* root, bool our_build, int other_run, int other_word)
{
	char path[PATH_MAX];
	uint8_t* text = calloc(1, TEXT);

	put(text, 0xfeedfacf); put(text + 16, 2); put(text + 32, 0x19); put(text + 36, 72);
	put(text + 104, 0x1b); put(text + 108, 24); memcpy(text + 112, sim_builds[0].uuid, 16); text[112] ^= !our_build;
	for (uint32_t r = 0; r < sim_builds[0].run_count; r++) memcpy(text + sim_builds[0].runs[r].at, sim_builds[0].runs[r].words, 4 * sim_builds[0].runs[r].count);
	if (other_run >= 0) text[sim_builds[0].runs[other_run].at + 4 * other_word] ^= 1;
	jump_at(text + 0x116b4 + 16, add_rest);
	snprintf(path, sizeof(path), "%s/usr", root); mkdir(path, 0755); strcat(path, "/lib"); mkdir(path, 0755); strcat(path, "/dyld_sim"); unlink(path);
	int fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0644);
	if (write(fd, text, TEXT) != TEXT) exit(2);
	free(text);
	return mmap(NULL, TEXT, PROT_READ | PROT_EXEC, MAP_PRIVATE, fd, 0);
}

// host dyld's last call: its four words, then what this program plays for the rest of it
static int last_call_ran;
static uint8_t* last_call(uint32_t first)
{
	uint8_t* page = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	uint64_t flag = (uint64_t) &last_call_ran;
	uint32_t w[] = { first, 0xa9017bfd, 0x910043fd, 0xf90007ff, 0x580000c9 /* ldr x9, flag */, 0x5280002a /* mov w10, #1 */, 0xb900012a /* str w10, [x9] */, 0xa9417bfd, 0x910083ff, 0xd65f03c0 };
	memcpy(page + 0x80, w, sizeof(w)); memcpy(page + 0x80 + 4 * 10, &flag, 8); mprotect(page, 4096, PROT_READ | PROT_EXEC); __builtin___clear_cache((char*) page, (char*) page + 4096);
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

int main(int argc, char** argv)
{
	const char* root = argc > 1 ? argv[1] : "/tmp";
	int all = 0, left_alone = 0;

	room = calloc(ROOM, 256);
	for (int i = -1; i < NAMED; i++)
	{
		uint8_t* mh = headers[i + 1]; put(mh, 0xfeedfacf); put(mh + 16, i >= 0); if (i < 0) continue;
		put(mh + 32, 0xd); put(mh + 36, 88); put(mh + 40, 24); sprintf((char*) mh + 56, "/usr/lib/lib%d.dylib", i);
	}
	for (uint32_t r = 0; r < sim_builds[0].run_count; r++) for (uint32_t w = 0; w < sim_builds[0].runs[r].count; w++)
	{
		pid_t child = fork(); int status;   // each in a process of its own: the image is changed for good
		if (child == 0)
		{
			uint8_t* image = map_sim(root, true, r, w), *was = malloc(TEXT), *call = last_call(0xd10083ff); memcpy(was, image, TEXT);
			sim_names_arm(root, (unsigned long) call); ((void (*)(void)) call)();
			_exit(memcmp(was, image, TEXT) == 0 && last_call_ran == 1 && mappings(image) == 1 ? 0 : 1);
		}
		waitpid(child, &status, 0); all++; left_alone += status == 0;
	}
	say("a word that is another one: nothing is changed", all == left_alone && all > 90);
	pid_t child = fork(); int status;
	if (child == 0) { uint8_t* image = map_sim(root, false, -1, 0), *was = malloc(TEXT), *call = last_call(0xd10083ff); memcpy(was, image, TEXT); sim_names_arm(root, (unsigned long) call); uint32_t is; memcpy(&is, call, 4); ((void (*)(void)) call)(); _exit(memcmp(was, image, TEXT) != 0 || is != 0xd10083ff || last_call_ran != 1); }
	waitpid(child, &status, 0);
	say("a build that is not known: host dyld and the image are as they were", status == 0);
	sim = map_sim(root, true, -1, 0);
	uint8_t* call = last_call(0xd100c3ff); uint32_t is; memcpy(&is, call, 4);
	sim_names_arm(root, (unsigned long) call);
	say("a host dyld with another entry there is left alone", memcmp(&is, call, 4) == 0);
	call = last_call(0xd10083ff); memcpy(&is, call, 4);
	sim_names_arm(root, 0); sim_names_arm(NULL, (unsigned long) call); sim_names_arm("/nowhere", (unsigned long) call);
	say("no such call, no runtime, no loader in it: nothing happens", memcmp(&is, call, 4) == 0);
	sim_names_arm(root, (unsigned long) call); ((void (*)(void)) call)();
	int led = 0; memcpy(&is, sim + sim_builds[0].adds, 4); led += is == 0x58000050;
	for (int i = 0; i < SIM_LOOPS; i++) { memcpy(&is, sim + sim_loops_23F77[i].at, 4); led += is == 0x58000050; }
	say("the build that is known has its five loops and add led here, and what the call did is done", led == 6 && last_call_ran == 1);
	if (led != 6) return 1;
	say("its image stays one mapping that is read and run, not written", mappings(sim) == 1);
	names();
	index_follows();
	loops();
	return red;
}
