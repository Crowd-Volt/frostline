/*
 * arm-hello native probe of the experimental TPIDRRO emulation's decisions; hello.py compiles and
 * runs it when the emulation is on. It is not part of Darling and executes no Apple code. It
 * includes build L's patched libsystem_kernel tpidrro_emulation.c (EMULATION_SOURCE, for its
 * static emulate() and pin tables) and links build L's mldr elfcalls/tpidrro.c, both compiled for
 * Linux. It maps the genuine dyld_sim and libdyld __TEXT private read-execute from file offset 0,
 * as the loader does, and calls emulate() with the fault contexts the SIGSEGV handler would get.
 * Darwin thread identity comes from this file (established(), sys_thread_lookup_tsd_base()), which
 * hands emulate() what mldr's darwin_thread_established and darwin_tsd_get would.
 *
 *     tpidrro-probe <runtime root, a Linux path> <empty working directory>
 *
 * Each check prints one line:
 *     probe-check name=<name> want=<expected> got=<observed> ok=<0|1> [detail]
 * and the last line is "probe-summary checks=<n> failures=<n>"; the exit status is 0 only when
 * every check holds. Positive checks run before the refusals they guard. tpidrro_prebind binds once
 * per process, so each prebind case runs in its own forked child, before the parent maps anything.
 * The probe writes only in its working directory: byte-identical copies of both files, copies of
 * both with their last byte changed, and symlinks to both. The words_changed check writes into
 * this process's own private copy-on-write page of its dyld_sim mapping through /proc/self/mem; the
 * files are never opened for writing.
 */
// first: its struct k_siginfo has a member named si_addr, which glibc's <signal.h> defines as a macro
#include EMULATION_SOURCE
#include "tpidrro.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#undef si_addr

#define SYSTEM_ROOT "/Volumes/SystemRoot"
#define TSD_SLOTS 512
#define TLV_KEY 0x102u

struct elf_calls probe_calls;
struct elf_calls* _elfcalls = &probe_calls;

// ---- Darwin thread identity, as mldr would hand it to emulate() ----------------------------------
struct darwin_thread
{
	uint64_t head[0xe0 / 8];  // offsetof(struct _pthread, tsd) in Darling's libpthread
	uint64_t tsd[TSD_SLOTS];
} __attribute__((aligned(4096)));

static struct darwin_thread thread_a, thread_b;
static uint64_t bogus[TSD_SLOTS] __attribute__((aligned(4096)));
static uint64_t zeroed[TSD_SLOTS] __attribute__((aligned(4096)));
static uint64_t forged[TSD_SLOTS] __attribute__((aligned(4096)));

static __thread void* cur_base;    // what this native thread last set as its TSD base
static __thread void* est_thread;  // the Darwin thread established for this native thread
static __thread void* est_tsd;

void* sys_thread_lookup_tsd_base(void)
{
	return cur_base;
}

static int established(void** pthread, void** tsd)
{
	if (est_thread == NULL)
		return 0;
	*pthread = est_thread;
	*tsd = est_tsd;
	return 1;
}

static void establish(struct darwin_thread* t)
{
	t->tsd[0] = (uint64_t) (uintptr_t) t;
	est_thread = t;
	est_tsd = &t->tsd[0];
	cur_base = &t->tsd[0];
}

// ---- files and mappings ---------------------------------------------------------------------------
static long page;
static char darwin_root[8192], dyld_sim_path[4200], libdyld_path[4200], work[4096];
static uint64_t dyld_size, libdyld_size;

static void die(const char* what)
{
	fprintf(stderr, "tpidrro-probe: %s: %s\n", what, strerror(errno));
	exit(2);
}

static uint64_t text_size(const char* path)
{
	uint32_t h[8], ncmds, sizeofcmds;
	uint64_t size = 0;
	uint8_t* cmds;
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd < 0 || pread(fd, h, sizeof(h), 0) != (ssize_t) sizeof(h) || h[0] != 0xfeedfacfu)
		die(path);
	ncmds = h[4];
	sizeofcmds = h[5];
	cmds = malloc(sizeofcmds);
	if (cmds == NULL || pread(fd, cmds, sizeofcmds, 32) != (ssize_t) sizeofcmds)
		die(path);
	for (uint32_t i = 0, off = 0; i < ncmds && off + 56 <= sizeofcmds; i++)
	{
		uint32_t cmd, cmdsize;
		memcpy(&cmd, cmds + off, 4);
		memcpy(&cmdsize, cmds + off + 4, 4);
		if (cmd == 0x19 /* LC_SEGMENT_64 */ && strncmp((const char*) cmds + off + 8, "__TEXT", 16) == 0)
			memcpy(&size, cmds + off + 48, 8);  // filesize
		if (cmdsize == 0)
			break;
		off += cmdsize;
	}
	free(cmds);
	close(fd);
	if (size == 0)
		die("no __TEXT");
	return (size + (uint64_t) page - 1) & ~(uint64_t) (page - 1);
}

static uint8_t* map_file(void* at, const char* path, uint64_t size, int prot, int shared, uint64_t offset)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	void* m;

	if (fd < 0)
		die(path);
	m = mmap(at, size, prot, (shared ? MAP_SHARED : MAP_PRIVATE) | (at != NULL ? MAP_FIXED : 0), fd, (off_t) offset);
	close(fd);
	if (m == MAP_FAILED)
		die("mmap");
	return m;
}

static void read_bytes(const char* path, uint8_t* to, uint64_t size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	for (uint64_t done = 0; fd >= 0 && done < size;)
	{
		ssize_t n = pread(fd, to + done, size - done, (off_t) done);
		if (n <= 0)
			die(path);
		done += (uint64_t) n;
	}
	if (fd < 0)
		die(path);
	close(fd);
}

static uint8_t* anonymous_copy(const char* path, uint64_t size, int prot)
{
	uint8_t* m = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (m == MAP_FAILED)
		die("mmap");
	read_bytes(path, m, size);
	if (prot != (PROT_READ | PROT_WRITE))
	{
		if (mprotect(m, size, prot) != 0)
			die("mprotect");
		__builtin___clear_cache((char*) m, (char*) m + size);
	}
	return m;
}

static void copy_file(const char* from, const char* to, int change_last_byte)
{
	struct stat st;
	uint8_t* bytes;
	int out;

	if (stat(from, &st) != 0 || (bytes = malloc((size_t) st.st_size)) == NULL)
		die(from);
	read_bytes(from, bytes, (uint64_t) st.st_size);
	if (change_last_byte)
		bytes[st.st_size - 1] ^= 0xff;
	out = open(to, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
	if (out < 0 || write(out, bytes, (size_t) st.st_size) != (ssize_t) st.st_size)
		die(to);
	close(out);
	free(bytes);
}

static void path_in(char* out, size_t n, const char* dir, const char* rel)
{
	if (snprintf(out, n, "%s/%s", dir, rel) >= (int) n)
		die("path too long");
}

// ---- checks -----------------------------------------------------------------------------------------
static int nchecks, nfailures;

static void report(const char* name, const char* want, const char* got, int ok, const char* fmt, ...)
{
	va_list ap;

	nchecks++;
	if (!ok)
		nfailures++;
	printf("probe-check name=%s want=%s got=%s ok=%d", name, want, got, ok);
	if (fmt != NULL)
	{
		printf(" ");
		va_start(ap, fmt);
		vprintf(fmt, ap);
		va_end(ap);
	}
	printf("\n");
	fflush(stdout);
}

// A check a forked child reported: its exit status is 0 when it held and 3 when it did not.
static void child_check(pid_t pid, const char* name, const char* want)
{
	int status;

	if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status)
			|| (WEXITSTATUS(status) != 0 && WEXITSTATUS(status) != 3))
	{
		report(name, want, "child_failed", 0, NULL);
		return;
	}
	nchecks++;
	if (WEXITSTATUS(status) == 3)
		nfailures++;
}

struct ctx
{
	struct k_siginfo si;
	struct k_ucontext uc;
};

static uint64_t load_offset(int s)
{
	return sites[s].first + 4 * (uint64_t) (sites[s].nwords - 1);
}

static void dyld_fault(struct ctx* c, uint64_t pc)
{
	memset(c, 0, sizeof(*c));
	c->si.si_signo = K_SIGSEGV;
	c->si.si_code = K_SEGV_MAPERR;
	c->si.si_addr = (void*) 0x18;
	c->uc.uc_mcontext.fault_address = 0x18;
	c->uc.uc_mcontext.pc = pc;
}

static uint32_t descriptor[4] = { 0, 0, TLV_KEY, 0 };  // a TLV descriptor's key is at +8

static void tlv_fault(struct ctx* c, uint64_t pc)
{
	memset(c, 0, sizeof(*c));
	c->si.si_signo = K_SIGSEGV;
	c->si.si_code = K_SEGV_MAPERR;
	c->si.si_addr = (void*) (uintptr_t) (TLV_KEY << 3);
	c->uc.uc_mcontext.fault_address = TLV_KEY << 3;
	c->uc.uc_mcontext.pc = pc;
	c->uc.uc_mcontext.regs[0] = (uint64_t) (uintptr_t) descriptor;
	c->uc.uc_mcontext.regs[16] = TLV_KEY;
}

// One emulate() call. Emulated: only the site's base register changed, to this thread's
// established base as the code masks it, and the image is want_image. Refused: nothing changed.
static void expect_signal(const char* name, int signum, struct ctx* c, const char* want, uint64_t want_image)
{
	struct ctx before = *c, after;
	int site = -1, r;
	uint64_t tsd = 0, image = 0, thread = 0;
	const char* got;

	r = emulate(signum, &c->si, &c->uc, &site, &tsd, &image, &thread);
	got = r < 0 ? "emulated" : decline_names[r];
	after = *c;
	if (r < 0)
	{
		const struct pinned_site* s = &sites[site];
		struct ctx expected = before;
		expected.uc.uc_mcontext.regs[s->base_reg] = (uint64_t) (uintptr_t) est_tsd & s->mask;
		int same = memcmp(&expected, &after, sizeof(after)) == 0;
		report(name, want, got, strcmp(got, want) == 0 && same && image == want_image
				&& tsd == (uint64_t) (uintptr_t) est_tsd && thread == (uint64_t) (uintptr_t) est_thread,
			"site=%s x%d=0x%llx image=0x%llx thread=0x%llx only_base_register_changed=%d", s->name, s->base_reg,
			(unsigned long long) after.uc.uc_mcontext.regs[s->base_reg], (unsigned long long) image,
			(unsigned long long) thread, same);
	}
	else
	{
		int same = memcmp(&before, &after, sizeof(after)) == 0;
		report(name, want, got, strcmp(got, want) == 0 && same, "context_unchanged=%d", same);
	}
}

static void expect(const char* name, struct ctx* c, const char* want, uint64_t want_image)
{
	expect_signal(name, K_SIGSEGV, c, want, want_image);
}

// The /proc/self/maps line covering pc, spaces as '_', or "none"
static void maps_line(uint64_t pc, char* out, size_t n)
{
	FILE* f = fopen("/proc/self/maps", "re");
	char line[4096];

	snprintf(out, n, "none");
	while (f != NULL && fgets(line, sizeof(line), f) != NULL)
	{
		unsigned long long s, e;
		if (sscanf(line, "%llx-%llx", &s, &e) == 2 && s <= pc && pc < e)
		{
			size_t i = 0;
			for (char* q = line; *q != '\0' && *q != '\n' && i + 1 < n; q++)
				out[i++] = *q == ' ' ? '_' : *q;
			while (i > 0 && out[i - 1] == '_')
				i--;
			out[i] = '\0';
			break;
		}
	}
	if (f != NULL)
		fclose(f);
}

static void expect_site_at(const char* name, uint64_t pc, int want)
{
	struct tpidrro_bound_site b;
	char w[16], g[16], maps[512];
	int got = tpidrro_site_at(pc, &b);

	snprintf(w, sizeof(w), "%d", want);
	snprintf(g, sizeof(g), "%d", got);
	maps_line(pc, maps, sizeof(maps));
	report(name, w, g, got == want, "pc=0x%llx maps=%s", (unsigned long long) pc, maps);
}

// ---- prebind cases, each in a child ----------------------------------------------------------------
// The reasons tpidrro_prebind wrote, comma-joined: "reason=<r>" per image, or the problem after
// "not prebound: " with spaces as '_'.
static void reasons(const char* text, char* out, size_t n)
{
	size_t used = 0;
	out[0] = '\0';
	for (const char* line = text; *line != '\0';)
	{
		const char* end = strchr(line, '\n');
		size_t len = end ? (size_t) (end - line) : strlen(line);
		const char* r = memmem(line, len, " reason=", 8);
		const char* p = memmem(line, len, "not prebound: ", 14);
		const char* from = r ? r + 8 : p ? p + 14 : NULL;
		if (from != NULL)
		{
			if (used > 0 && used + 1 < n)
				out[used++] = ',';
			for (const char* q = from; q < line + len && used + 1 < n; q++)
				out[used++] = *q == ' ' ? '_' : *q;
			out[used] = '\0';
		}
		if (end == NULL)
			break;
		line = end + 1;
	}
}

typedef void (*setup_fn)(void);

static void prebind_case(const char* name, const char* root, setup_fn setup, const char* want)
{
	pid_t pid;

	fflush(stdout);
	pid = fork();
	if (pid == 0)
	{
		char text[8192], why[2048], got[2100];
		int saved = dup(2), mem = memfd_create("prebind-stderr", 0), bound;
		ssize_t n;

		if (saved < 0 || mem < 0 || dup2(mem, 2) < 0)
			die("stderr");
		tpidrro_set_runtime_root(root);
		if (setup != NULL)
			setup();
		bound = tpidrro_prebind(images, 2, pins, 3);
		fflush(stderr);
		dup2(saved, 2);
		n = pread(mem, text, sizeof(text) - 1, 0);
		text[n > 0 ? n : 0] = '\0';
		reasons(text, why, sizeof(why));
		snprintf(got, sizeof(got), "%d:%s", bound, why);
		report(name, want, got, strcmp(got, want) == 0, NULL);
		_exit(strcmp(got, want) == 0 ? 0 : 3);
	}
	child_check(pid, name, want);
}

static void map_genuine(void)
{
	map_file(NULL, dyld_sim_path, dyld_size, PROT_READ | PROT_EXEC, 0, 0);
	map_file(NULL, libdyld_path, libdyld_size, PROT_READ | PROT_EXEC, 0, 0);
}

static void map_genuine_twice(void)
{
	map_genuine();
	map_genuine();
}

static void map_genuine_writable(void)
{
	map_file(NULL, dyld_sim_path, dyld_size, PROT_READ | PROT_WRITE | PROT_EXEC, 0, 0);
	map_file(NULL, libdyld_path, libdyld_size, PROT_READ | PROT_WRITE | PROT_EXEC, 0, 0);
}

static void map_genuine_shared(void)
{
	map_file(NULL, dyld_sim_path, dyld_size, PROT_READ | PROT_EXEC, 1, 0);
	map_file(NULL, libdyld_path, libdyld_size, PROT_READ | PROT_EXEC, 1, 0);
}

static void map_anonymous_copies(void)
{
	anonymous_copy(dyld_sim_path, dyld_size, PROT_READ | PROT_EXEC);
	anonymous_copy(libdyld_path, libdyld_size, PROT_READ | PROT_EXEC);
}

static char fake_hash_dyld[4200], fake_hash_libdyld[4200];

static void map_changed_copies(void)
{
	map_file(NULL, fake_hash_dyld, dyld_size, PROT_READ | PROT_EXEC, 0, 0);
	map_file(NULL, fake_hash_libdyld, libdyld_size, PROT_READ | PROT_EXEC, 0, 0);
}

// ---- a second live thread --------------------------------------------------------------------------
static _Atomic int b_stage;
static uint64_t libdyld_base;

static void* second_thread(void* unused)
{
	struct ctx c;
	(void) unused;
	establish(&thread_b);
	tlv_fault(&c, libdyld_base + load_offset(2));
	expect("emulated_tlv_second_thread", &c, "emulated", libdyld_base);
	atomic_store(&b_stage, 1);
	while (atomic_load(&b_stage) != 2)
		usleep(1000);
	return NULL;
}

// never called: its words are this executable's own copy of the pinned dyld_sim sequence
__attribute__((noinline, used)) static void own_words(void)
{
	__asm__ volatile(".inst 0xd53bd068\n\t.inst 0x927db108\n\t.globl probe_own_load\nprobe_own_load:\n\t.inst 0xb9401908"
		: : : "x8", "memory");
}
extern char probe_own_load[];

int main(int argc, char** argv)
{
	char fake_hash[4200], fake_link[4200], link_dir[4200], copy_path[4200], tmp[16500];
	uint8_t *dyld, *libdyld, *saved_page, *m;
	struct ctx c;
	pthread_t b;

	if (argc != 3 || realpath(argv[2], work) == NULL)
	{
		fprintf(stderr, "usage: tpidrro-probe <runtime root> <empty working directory>\n");
		return 2;
	}
	page = sysconf(_SC_PAGESIZE);
	if (snprintf(darwin_root, sizeof(darwin_root), "%s%s", SYSTEM_ROOT, argv[1]) >= (int) sizeof(darwin_root))
		die("root");
	path_in(dyld_sim_path, sizeof(dyld_sim_path), argv[1], "usr/lib/dyld_sim");
	path_in(libdyld_path, sizeof(libdyld_path), argv[1], "usr/lib/system/libdyld.dylib");
	dyld_size = text_size(dyld_sim_path);
	libdyld_size = text_size(libdyld_path);
	probe_calls.tpidrro_prebind = tpidrro_prebind;
	probe_calls.tpidrro_site_at = tpidrro_site_at;
	probe_calls.darwin_thread_established = established;
	for (int s = 0; s < 3; s++)  // as tpidrro_emulation_from_applep builds them
	{
		pins[s].image = sites[s].image;
		pins[s].first = sites[s].first;
		pins[s].nwords = sites[s].nwords;
		for (int i = 0; i < 4; i++)
			pins[s].words[i] = sites[s].words[i];
	}
	printf("probe-input runtime_root=%s dyld_sim_text=0x%llx libdyld_text=0x%llx page=%ld\n", argv[1],
		(unsigned long long) dyld_size, (unsigned long long) libdyld_size, page);

	// the probe's own files: a byte-identical copy, changed copies and symlinks
	path_in(copy_path, sizeof(copy_path), work, "dyld_sim-copy");
	copy_file(dyld_sim_path, copy_path, 0);
	path_in(fake_hash, sizeof(fake_hash), work, "changed-root");
	path_in(fake_link, sizeof(fake_link), work, "symlink-root");
	for (int i = 0; i < 2; i++)
	{
		const char* r = i ? fake_link : fake_hash;
		if (mkdir(r, 0700) != 0)
			die(r);
		path_in(tmp, sizeof(tmp), r, "usr");
		if (mkdir(tmp, 0700) != 0)
			die(tmp);
		path_in(tmp, sizeof(tmp), r, "usr/lib");
		if (mkdir(tmp, 0700) != 0)
			die(tmp);
		path_in(tmp, sizeof(tmp), r, "usr/lib/system");
		if (mkdir(tmp, 0700) != 0)
			die(tmp);
	}
	path_in(fake_hash_dyld, sizeof(fake_hash_dyld), fake_hash, "usr/lib/dyld_sim");
	path_in(fake_hash_libdyld, sizeof(fake_hash_libdyld), fake_hash, "usr/lib/system/libdyld.dylib");
	copy_file(dyld_sim_path, fake_hash_dyld, 1);
	copy_file(libdyld_path, fake_hash_libdyld, 1);
	path_in(link_dir, sizeof(link_dir), fake_link, "usr/lib/dyld_sim");
	if (symlink(dyld_sim_path, link_dir) != 0)
		die(link_dir);
	path_in(link_dir, sizeof(link_dir), fake_link, "usr/lib/system/libdyld.dylib");
	if (symlink(libdyld_path, link_dir) != 0)
		die(link_dir);

	// prebinding: the genuine case first, then each refusal
	prebind_case("prebind_genuine_mapped_once", darwin_root, map_genuine, "3:");
	prebind_case("prebind_nothing_mapped", darwin_root, NULL, "0:not_mapped,not_mapped");
	prebind_case("prebind_root_unset", NULL, map_genuine, "0:DYLD_ROOT_PATH_is_not_set");
	prebind_case("prebind_root_not_under_system_root", argv[1], map_genuine,
		"0:DYLD_ROOT_PATH_is_not_under_/Volumes/SystemRoot");
	snprintf(tmp, sizeof(tmp), "%s:%s", darwin_root, darwin_root);
	prebind_case("prebind_root_two_paths", tmp, map_genuine, "0:DYLD_ROOT_PATH_names_more_than_one_path");
	snprintf(tmp, sizeof(tmp), "%s%s", SYSTEM_ROOT, fake_hash);
	prebind_case("prebind_last_byte_changed_copies", tmp, map_changed_copies, "0:sha256,sha256");
	snprintf(tmp, sizeof(tmp), "%s%s", SYSTEM_ROOT, fake_link);
	prebind_case("prebind_symlinks_out_of_root", tmp, map_genuine, "0:outside_runtime_root,outside_runtime_root");
	prebind_case("prebind_mapped_twice", darwin_root, map_genuine_twice, "0:mapped_more_than_once,mapped_more_than_once");
	prebind_case("prebind_writable_mapping_only", darwin_root, map_genuine_writable, "0:not_mapped,not_mapped");
	prebind_case("prebind_shared_mapping_only", darwin_root, map_genuine_shared, "0:not_mapped,not_mapped");
	prebind_case("prebind_anonymous_copies_only", darwin_root, map_anonymous_copies, "0:not_mapped,not_mapped");

	// this process: the genuine mappings, refused before they are bound
	tpidrro_set_runtime_root(darwin_root);
	dyld = map_file(NULL, dyld_sim_path, dyld_size, PROT_READ | PROT_EXEC, 0, 0);
	libdyld = map_file(NULL, libdyld_path, libdyld_size, PROT_READ | PROT_EXEC, 0, 0);
	libdyld_base = (uint64_t) (uintptr_t) libdyld;
	printf("probe-map image=dyld_sim base=0x%llx size=0x%llx\nprobe-map image=libdyld base=0x%llx size=0x%llx\n",
		(unsigned long long) (uintptr_t) dyld, (unsigned long long) dyld_size, (unsigned long long) libdyld_base,
		(unsigned long long) libdyld_size);
	establish(&thread_a);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("refused_before_prebind", &c, "image_not_prebound", 0);
	{
		int bound = tpidrro_prebind(images, 2, pins, 3);
		char got[16];
		snprintf(got, sizeof(got), "%d", bound);
		report("prebind_genuine", "3", got, bound == 3, NULL);
	}
	for (int s = 0; s < 3; s++)
	{
		struct tpidrro_bound_site bs;
		uint64_t base = s < 2 ? (uint64_t) (uintptr_t) dyld : libdyld_base;
		uint64_t size = s < 2 ? dyld_size : libdyld_size;
		int r = tpidrro_site_at(base + load_offset(s), &bs);
		char name[64], got[16];
		snprintf(name, sizeof(name), "bound_site_%d", s);
		snprintf(got, sizeof(got), "%d", r);
		report(name, "1", got, r == 1 && bs.site == s && bs.image_base == base && bs.vma_start == base
				&& bs.vma_end == base + size && bs.vma_offset == 0,
			"pc=0x%llx vma=0x%llx-0x%llx", (unsigned long long) (base + load_offset(s)),
			(unsigned long long) bs.vma_start, (unsigned long long) bs.vma_end);
	}

	// positive: every pinned site, the main thread's established base, then a second live thread
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("emulated_dyld_sim_site_0", &c, "emulated", (uint64_t) (uintptr_t) dyld);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(1));
	expect("emulated_dyld_sim_site_1", &c, "emulated", (uint64_t) (uintptr_t) dyld);
	tlv_fault(&c, libdyld_base + load_offset(2));
	expect("emulated_tlv", &c, "emulated", libdyld_base);
	if (pthread_create(&b, NULL, second_thread, NULL) != 0)
		die("pthread_create");
	while (atomic_load(&b_stage) != 1)
		usleep(1000);

	// the reviewer's counterexamples at eb8ac475 (anonymous image copy, nonzero unrelated base,
	// si_code, address), then the other refusals
	m = anonymous_copy(dyld_sim_path, dyld_size, PROT_READ | PROT_WRITE);
	dyld_fault(&c, (uint64_t) (uintptr_t) m + load_offset(0));
	expect("anonymous_rw_image_copy", &c, "image_not_prebound", 0);
	bogus[0] = 1;
	for (int i = 1; i < TSD_SLOTS; i++)
		bogus[i] = 0x4152484d00000000ull | (uint64_t) i;
	cur_base = bogus;
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("unrelated_base_nonzero_self_slot", &c, "tsd_not_established", 0);
	cur_base = zeroed;
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("unrelated_base_zero_self_slot", &c, "tsd_not_established", 0);
	cur_base = &thread_a.tsd[0];
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	c.si.si_code = 2;  // SEGV_ACCERR
	expect("si_code_accerr", &c, "si_code", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	c.si.si_addr = (void*) 0x20;
	c.uc.uc_mcontext.fault_address = 0x20;
	expect("fault_address_not_computed", &c, "address", 0);

	m = anonymous_copy(dyld_sim_path, dyld_size, PROT_READ | PROT_EXEC);
	dyld_fault(&c, (uint64_t) (uintptr_t) m + load_offset(0));
	expect("anonymous_rx_image_copy", &c, "image_not_prebound", 0);
	m = map_file(NULL, copy_path, dyld_size, PROT_READ | PROT_EXEC, 0, 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) m + load_offset(0));
	expect("identical_file_copy_mapped_rx", &c, "image_not_prebound", 0);
	m = map_file(NULL, dyld_sim_path, dyld_size, PROT_READ | PROT_EXEC, 0, 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) m + load_offset(0));
	expect("genuine_file_mapped_again_rx", &c, "image_not_prebound", 0);
	m = map_file(NULL, dyld_sim_path, dyld_size, PROT_READ | PROT_WRITE | PROT_EXEC, 0, 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) m + load_offset(0));
	expect("genuine_file_mapped_rwx", &c, "image_not_prebound", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) probe_own_load);
	expect("own_executable_words", &c, "image_not_prebound", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) main);
	expect("no_pinned_words", &c, "no_pinned_site", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0) + 4);
	expect("one_word_past_the_load", &c, "no_pinned_site", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	c.si.si_signo = 7;
	expect_signal("sigbus", 7, &c, "signal", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	c.uc.uc_mcontext.fault_address = 0x20;
	expect("context_fault_address_differs", &c, "context", 0);
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	c.uc.uc_mcontext.regs[8] = 0x1000;
	expect("base_register_not_masked_tpidrro", &c, "base_register", 0);
	tlv_fault(&c, libdyld_base + load_offset(2));
	c.uc.uc_mcontext.regs[16] = TLV_KEY + 1;
	expect("tlv_index_not_the_key", &c, "index", 0);

	memcpy(forged, &thread_a.tsd[0], sizeof(forged));
	cur_base = forged;
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("forged_copy_of_own_tsd", &c, "tsd_not_established", 0);
	cur_base = &thread_b.tsd[0];
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("other_live_thread_base", &c, "tsd_not_established", 0);
	tlv_fault(&c, libdyld_base + load_offset(2));
	expect("other_live_thread_base_tlv", &c, "tsd_not_established", 0);
	cur_base = NULL;
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("no_tsd_base", &c, "no_tsd_base", 0);
	est_thread = NULL;
	cur_base = &thread_a.tsd[0];
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("no_established_thread", &c, "no_established_thread", 0);
	establish(&thread_a);
	thread_a.tsd[0] = (uint64_t) (uintptr_t) &thread_b;
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("self_slot_names_another_thread", &c, "bad_tsd_base", 0);
	establish(&thread_a);
	est_tsd = cur_base = (uint8_t*) &thread_a.tsd[0] + 4;
	dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
	expect("established_base_misaligned", &c, "bad_tsd_base", 0);
	establish(&thread_a);
	atomic_store(&b_stage, 2);
	pthread_join(b, NULL);

	fflush(stdout);
	{
		pid_t pid = fork();
		if (pid == 0)
		{
			int failures = nfailures;
			dyld_fault(&c, (uint64_t) (uintptr_t) dyld + load_offset(0));
			expect("forked_child", &c, "other_process", 0);
			_exit(nfailures == failures ? 0 : 3);
		}
		child_check(pid, "forked_child", "other_process");
	}

	// lifecycle of the bound libdyld page: removed, reused, then the genuine file's page mapped
	// back; then dyld_sim's bound page with changed words, then made writable
	{
		uint64_t pc = libdyld_base + load_offset(2);
		uint8_t* pg = (uint8_t*) (uintptr_t) (pc & ~(uint64_t) (page - 1));
		uint64_t pg_off = (uint64_t) (pg - libdyld);

		saved_page = malloc((size_t) page);
		if (saved_page == NULL)
			die("malloc");
		memcpy(saved_page, pg, (size_t) page);
		if (munmap(pg, (size_t) page) != 0)
			die("munmap");
		expect_site_at("unmapped_site_at", pc, TPIDRRO_SITE_UNMAPPED);
		tlv_fault(&c, pc);
		expect("unmapped", &c, "no_pinned_site", 0);
		if (mmap(pg, (size_t) page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0) != pg)
			die("mmap");
		memcpy(pg, saved_page, (size_t) page);
		if (mprotect(pg, (size_t) page, PROT_READ | PROT_EXEC) != 0)
			die("mprotect");
		__builtin___clear_cache((char*) pg, (char*) pg + page);
		expect_site_at("anonymous_reuse_site_at", pc, TPIDRRO_SITE_MAPPING_CHANGED);
		tlv_fault(&c, pc);
		expect("anonymous_reuse", &c, "mapping_changed", 0);
		path_in(tmp, sizeof(tmp), work, "libdyld-copy");
		copy_file(libdyld_path, tmp, 0);
		map_file(pg, tmp, (uint64_t) page, PROT_READ | PROT_EXEC, 0, pg_off);
		expect_site_at("identical_file_copy_reuse_site_at", pc, TPIDRRO_SITE_MAPPING_CHANGED);
		tlv_fault(&c, pc);
		expect("identical_file_copy_reuse", &c, "mapping_changed", 0);
		// the same file, offset and protection again, but the kernel reports a one-page mapping
		// there (dev/20261029T171306Z-probe2), not the bound one: refused
		map_file(pg, libdyld_path, (uint64_t) page, PROT_READ | PROT_EXEC, 0, pg_off);
		expect_site_at("genuine_page_mapped_back_site_at", pc, TPIDRRO_SITE_MAPPING_CHANGED);
		tlv_fault(&c, pc);
		expect("genuine_page_mapped_back", &c, "mapping_changed", 0);
	}
	{
		uint64_t pc = (uint64_t) (uintptr_t) dyld + load_offset(0);
		uint8_t* pg = (uint8_t*) (uintptr_t) (pc & ~(uint64_t) (page - 1));
		uint32_t words[4];
		int mem;

		// libdyld's four pinned words written to end at dyld_sim's bound load, in this process's
		// private copy of the page: the mapping is unchanged, so only the words refuse it
		dyld_fault(&c, pc);
		expect("emulated_before_words_changed", &c, "emulated", (uint64_t) (uintptr_t) dyld);
		for (int i = 0; i < 4; i++)
			words[i] = sites[2].words[i];
		mem = open("/proc/self/mem", O_RDWR | O_CLOEXEC);
		if (mem < 0 || pwrite(mem, words, sizeof(words), (off_t) (pc - 12)) != (ssize_t) sizeof(words))
			report("words_changed_at_bound_site", "bound_site_words", "proc_self_mem_write_failed", 0, "errno=%d", errno);
		else
		{
			expect_site_at("words_changed_site_at", pc, 1);
			dyld_fault(&c, pc);
			expect("words_changed_at_bound_site", &c, "bound_site_words", 0);
		}
		if (mem >= 0)
			close(mem);
		if (mprotect(pg, (size_t) page, PROT_READ | PROT_WRITE | PROT_EXEC) != 0)
			die("mprotect");
		expect_site_at("dyld_sim_page_made_writable_site_at", pc, TPIDRRO_SITE_MAPPING_CHANGED);
		dyld_fault(&c, pc);
		expect("dyld_sim_page_made_writable", &c, "mapping_changed", 0);
	}

	printf("probe-summary checks=%d failures=%d\n", nchecks, nfailures);
	return nfailures == 0 ? 0 : 1;
}
