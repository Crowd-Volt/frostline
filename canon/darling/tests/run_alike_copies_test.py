#!/usr/bin/env python3
"""D451: the server hands out one sealed copy for equal large regions: the shipped functions, cut out of the source, on this machine's memfds"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit('usage: run_alike_copies_test.py DARLING_TREE')
text = (Path(sys.argv[1]) / 'src/external/darlingserver/duct-tape/src/memory.c').read_text()


def cut(start, end='\n}'):
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)] + '\n'


parts = [cut('static void dtape_map_shared_descriptor_retain('),
         text[text.index('/* The live sealed copies of DTAPE_ALIKE_MIN'):text.index('static dtape_map_shared_entry_t* dtape_map_shared_entry_create(')],
         cut('static bool dtape_descriptor_seal('),
         text[text.index('#define DTAPE_ALIKE_MIN'):text.index('/* Remember a private mapping of a sealed memfd')]]
C = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#define DT_F_ADD_SEALS F_ADD_SEALS
#define DT_F_SEAL_SHRINK F_SEAL_SHRINK
#define DT_F_SEAL_GROW F_SEAL_GROW
#define DT_F_SEAL_WRITE F_SEAL_WRITE
typedef int os_refcnt_t;
static void os_ref_retain(int *r) { int was = __atomic_fetch_add(r, 1, __ATOMIC_RELAXED); if (was <= 0) { puts("a reference taken of a dead one"); abort(); } }
static int os_ref_release(int *r) { return __atomic_sub_fetch(r, 1, __ATOMIC_ACQ_REL); }
typedef struct dtape_map_shared_descriptor {
	os_refcnt_t refcount; int memfd; uint64_t size; bool sealed; int owner_pid; bool listed; struct dtape_map_shared_descriptor *next_listed;
} dtape_map_shared_descriptor_t;
static struct { uint64_t alike, bytes_alike; } dtape_zc_stats;
static int live;
static void dtape_fd_uncharge(int pid) { __atomic_fetch_sub(&live, 1, __ATOMIC_RELAXED); }
""" + '\n'.join(parts) + r"""
static dtape_map_shared_descriptor_t *copy(size_t size, unsigned char fill, long odd, bool seal) {
	int fd = memfd_create("t", MFD_CLOEXEC | MFD_ALLOW_SEALING); assert(fd >= 0 && !ftruncate(fd, size));
	unsigned char *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0); assert(p != MAP_FAILED);
	memset(p, fill, size); if (odd >= 0) p[odd]++; munmap(p, size);
	dtape_map_shared_descriptor_t *d = calloc(1, sizeof *d); d->refcount = 1; d->memfd = fd; d->size = size;
	__atomic_fetch_add(&live, 1, __ATOMIC_RELAXED);
	if (seal) assert(dtape_descriptor_seal(d));
	return d;
}
static void *hammer(void *arg) {   /* equal and unequal copies come and go on several threads at once */
	unsigned s = (unsigned)(uintptr_t)arg;
	for (int i = 0; i < 1500; i++) {
		unsigned char f = rand_r(&s) % 3;
		dtape_map_shared_descriptor_t *d = dtape_descriptor_alike(copy(1 << 20, f, -1, true));
		unsigned char *p = mmap(NULL, 1 << 20, PROT_READ | PROT_WRITE, MAP_PRIVATE, d->memfd, 0); assert(p != MAP_FAILED);
		if (p[0] != f || p[(1 << 20) - 1] != f) { puts("somebody else's bytes"); abort(); }
		p[0] = 99; munmap(p, 1 << 20);   /* a receiver writes: its own page */
		dtape_map_shared_descriptor_release(d);
	}
	return NULL;
}
int main(void) {
	const size_t M = 1 << 20;
	dtape_map_shared_descriptor_t *a = dtape_descriptor_alike(copy(4 * M, 7, -1, true)), *b = dtape_descriptor_alike(copy(4 * M, 7, -1, true));
	printf("equal: %s, live %d, refs %d\n", a == b ? "one" : "two", live, a->refcount);
	dtape_map_shared_descriptor_t *c = dtape_descriptor_alike(copy(4 * M, 7, 4 * M - 1, true));
	printf("last byte differs: %s\n", c == a ? "one" : "two");
	dtape_map_shared_descriptor_t *d = dtape_descriptor_alike(copy(4 * M, 7, -1, true));
	printf("equal behind another: %s\n", d == a ? "one" : "two");
	dtape_map_shared_descriptor_t *e = dtape_descriptor_alike(copy(3 * M, 7, -1, true));
	printf("another size: %s\n", e == a ? "one" : "two");
	dtape_map_shared_descriptor_t *f = dtape_descriptor_alike(copy(4 * M, 7, -1, false));
	printf("not sealed: %s\n", f == a ? "one" : "two");
	dtape_map_shared_descriptor_t *s1 = dtape_descriptor_alike(copy(M / 2, 7, -1, true)), *s2 = dtape_descriptor_alike(copy(M / 2, 7, -1, true));
	printf("small: %s\n", s1 == s2 ? "one" : "two");
	dtape_map_shared_descriptor_release(a); dtape_map_shared_descriptor_release(b); dtape_map_shared_descriptor_release(d);
	dtape_map_shared_descriptor_t *g = dtape_descriptor_alike(copy(4 * M, 7, -1, true));
	printf("after the last one went: live %d, refs %d\n", live, g->refcount);
	dtape_map_shared_descriptor_release(c); dtape_map_shared_descriptor_release(e); dtape_map_shared_descriptor_release(f);
	dtape_map_shared_descriptor_release(g); dtape_map_shared_descriptor_release(s1); dtape_map_shared_descriptor_release(s2);
	printf("all gone: live %d, listed %s\n", live, dtape_listed ? "some" : "none");
	pthread_t t[4]; for (long i = 0; i < 4; i++) pthread_create(&t[i], NULL, hammer, (void *)(i + 1));
	for (int i = 0; i < 4; i++) pthread_join(t[i], NULL);
	printf("hammer: live %d, listed %s, alike %s\n", live, dtape_listed ? "some" : "none", dtape_zc_stats.alike > 100 ? "many" : "few");
	return 0;
}
"""
WANT = """equal: one, live 1, refs 2
last byte differs: two
equal behind another: one
another size: two
not sealed: two
small: two
after the last one went: live 6, refs 1
all gone: live 0, listed none
hammer: live 0, listed none, alike many
"""
bad = 0
with tempfile.TemporaryDirectory() as t:
    (Path(t) / 't.c').write_text(C)
    for flags in (['-O2'], ['-O1', '-g', '-fsanitize=address,undefined'], ['-O1', '-g', '-fsanitize=thread']):
        subprocess.run(['gcc', '-std=gnu11', '-Wall', '-Wno-unused-function', '-pthread', *flags, '-o', t + '/t', t + '/t.c'], check=True)
        r = subprocess.run(['setarch', '-R', t + '/t'], capture_output=True, text=True, timeout=300)
        ok = r.returncode == 0 and r.stdout == WANT
        bad += not ok
        print('equal sealed copies,', flags[-1], 'ok' if ok else 'NOT OK rc %d\n%s%s' % (r.returncode, r.stdout, r.stderr[-1500:]))
sys.exit(bad != 0)
