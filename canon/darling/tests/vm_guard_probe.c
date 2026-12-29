// D464: the reserved ranges of mldr (elfcalls.c, vm_guard_*: memory that Darwin gave no permission for ever, max_protection NONE) and the
// mprotect that has to respect them (0BSD). cut.inc is that part of the tree's own elfcalls.c. ROW name PASS|FAIL detail; exit 0 = all PASS.
#define _GNU_SOURCE
#include <errno.h>
#include <limits.h>
#include <linux/futex.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>
static __thread long asked;
#define syscall(...) (asked++, syscall(__VA_ARGS__))
#include "cut.inc"
#undef syscall

enum { PAGE = 4096 };
static int failed;
static void row(const char* name, int ok, long a, long b) { printf("ROW %s %s %ld %ld\n", name, ok ? "PASS" : "FAIL", a, b); fflush(stdout); failed |= !ok; }
// as a guest's memory lies: below 47 bits, where Linux itself maps from the top of 48
static void* low(size_t n, int protection)
{
	static atomic_ullong next = 0x200000000000;
	return mmap((void*) (uintptr_t) atomic_fetch_add(&next, (n + 0xffff) & ~0xffffull), n, protection, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
}
static void* fresh(size_t n) { return low(n, PROT_NONE); }
static char* plain(size_t n) { return low(n, PROT_READ | PROT_WRITE); }
static char* reserve(size_t n) { void* at = NULL; return vm_guard_reserve_none(n, fresh, &at) < 0 ? NULL : at; }

static char* wanted;
static void* there(size_t n) { return mmap(wanted, n, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0); }

// the only reservation there is, with ordinary memory on both sides: what touches it is refused from either side, what ends where it begins is not looked up
static int at_the_edges(void)
{
	char* edge = plain(5 * PAGE);
	void* got = NULL;
	wanted = edge + 2 * PAGE;
	munmap(wanted, PAGE);
	if (vm_guard_reserve_none(PAGE, there, &got) < 0 || got != wanted) return 1;
	int bad = vm_guard_mprotect(edge, 3 * PAGE, PROT_READ) != -EACCES;
	bad |= (vm_guard_mprotect(edge + 2 * PAGE, 3 * PAGE, PROT_READ) != -EACCES) << 1;
	bad |= (vm_guard_mprotect(edge, 5 * PAGE, PROT_READ) != -EACCES) << 2;
	edge[0] = edge[4 * PAGE] = 1; // still writable
	asked = 0;
	bad |= (vm_guard_mprotect(edge, 2 * PAGE, PROT_READ) != 0 || vm_guard_mprotect(edge + 3 * PAGE, 2 * PAGE, PROT_READ) != 0 || asked != 2) << 3;
	return bad;
}

static atomic_int stop;
static atomic_long wrong, done;
static void* protects(void* x) // its own pages, all the time: never refused, and what it wrote stays
{
	char* at = plain(8 * PAGE);
	for (long i = 0; !stop; i++)
	{
		at[0] = (char) i;
		if (vm_guard_mprotect(at, 8 * PAGE, PROT_READ) || at[0] != (char) i || vm_guard_mprotect(at + PAGE, PAGE, PROT_NONE) || vm_guard_mprotect(at, 8 * PAGE, PROT_READ | PROT_WRITE)) wrong++;
		done++;
	}
	return x;
}

int main(void)
{
	char* mine = plain(16 * PAGE);
	asked = 0;
	int r = vm_guard_mprotect(mine, PAGE, PROT_READ);
	row("one_call_without_a_reservation", r == 0 && asked == 1, r, asked);
	r = vm_guard_mprotect(mine + 1, PAGE, PROT_READ);
	row("a_crooked_address_is_refused", r == -EINVAL, r, 0);
	r = vm_guard_mprotect((void*) (uintptr_t) 0x700000000000, PAGE, PROT_READ);
	row("no_mapping_is_an_error", r == -ENOMEM, r, 0);

	int status;
	pid_t child = fork();
	if (child == 0) _exit(at_the_edges());
	waitpid(child, &status, 0);
	row("a_range_that_begins_below_all_or_ends_above_all", status == 0, status, 0);

	char* first = reserve(4 * PAGE);
	row("a_reservation_is_made", first != NULL, 0, 0);
	int refused = 0;
	for (int p = 1; p < 8; p++) refused += vm_guard_mprotect(first, 4 * PAGE, p) == -EACCES;
	for (int k = 0; k < 4; k++) refused += vm_guard_mprotect(first + k * PAGE, PAGE, PROT_READ) == -EACCES;
	row("no_permission_for_any_part_of_it", refused == 11, refused, 11);
	row("none_stays_allowed", vm_guard_mprotect(first, 4 * PAGE, PROT_NONE) == 0, 0, 0);

	// a range that begins in ordinary memory and reaches into a reserved one changes nothing
	char* span = plain(6 * PAGE);
	munmap(span + 2 * PAGE, 2 * PAGE);
	void* at = mmap(span + 2 * PAGE, 2 * PAGE, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
	munmap(at, 2 * PAGE);
	wanted = span + 2 * PAGE;
	void* got = NULL;
	r = vm_guard_reserve_none(2 * PAGE, there, &got);
	int over = vm_guard_mprotect(span, 6 * PAGE, PROT_READ);
	span[0] = 1; span[5 * PAGE] = 1; // still writable
	row("a_range_that_reaches_into_it_changes_nothing", r == 0 && got == wanted && over == -EACCES, r, over);
	row("beside_it_as_ever", vm_guard_mprotect(span, 2 * PAGE, PROT_READ) == 0 && vm_guard_mprotect(span + 4 * PAGE, 2 * PAGE, PROT_READ) == 0, 0, 0);

	// what takes the place of a reservation is ordinary memory
	munmap(wanted, PAGE);
	mmap(wanted, PAGE, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
	row("a_new_mapping_in_its_place", vm_guard_mprotect(wanted, PAGE, PROT_READ | PROT_WRITE) == 0 && vm_guard_mprotect(wanted + PAGE, PAGE, PROT_READ) == -EACCES, 0, 0);

	child = fork();
	if (child == 0) _exit(vm_guard_mprotect(first, PAGE, PROT_READ) == -EACCES && vm_guard_mprotect(mine, PAGE, PROT_READ | PROT_WRITE) == 0 ? 0 : 1);
	waitpid(child, &status, 0);
	row("a_child_knows_them", status == 0, status, 0);

	pthread_t t[6];
	for (int i = 0; i < 6; i++) pthread_create(&t[i], NULL, protects, NULL);
	long opened = 0;
	for (int i = 0; i < 2000; i++)
	{
		char* one = reserve((1 + i % 5) * PAGE);
		opened += !one || vm_guard_mprotect(one, PAGE, PROT_READ | PROT_WRITE) != -EACCES;
		if (one && i % 3) munmap(one, (1 + i % 5) * PAGE);
	}
	stop = 1;
	for (int i = 0; i < 6; i++) pthread_join(t[i], NULL);
	row("while_six_threads_protect_their_own", opened == 0 && wrong == 0 && done > 1000, opened, wrong);
	return failed;
}
