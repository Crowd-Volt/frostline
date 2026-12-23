"""Host tests (ASan/UBSan, with mutation checks) for iosurface_ledger.h and its two users: the IOSurface server
(iosurface_remote.c, DisplayHost) and the app's one-way client (linux-ui-observer/iosurface_oneway.m), metal-batch-15, and who
may name a surface (metal-16: DESIGN-iosurface-boundary.md).

1. Holders: a create or lookup adds a reference for the caller's pid, a release or a closed connection takes them back; a
   pid with no reference is not a holder; pid <= 0 never is. Every method that names a surface, except create/lookup (2)
   and release (3), needs one (use counts and the page 100 included); only 15/16 are ever applied without a reply.
2. The guard cut verbatim from handle(): a non-holder gets the unknown-id error and no surface state. Two apps: the
   lookup-by-id gate cut verbatim from handle()'s method 2: app B cannot look up app A's surface by its id; B can once A
   gave it a port (B then holds it); anyone can for a global surface; DisplayHost (the compositor) can.
3. The ledger, cut verbatim from the server (use_change, row_gone, pages_sync, handle_oneway) over a fake client word with
   the emulated client's rules: per-pid floor and cap, a process's count leaves with its last reference, every page follows
   the word, a late one-way decrement after the release is refused, one-way only for 15/16, the flood cap, the switch.
4. The client table cut verbatim from iosurface_oneway.m over a fake server: one ask per surface, the mode fixed at first
   touch, own counts and their order, IsInUse = own > 0 || others, a retired page asks again, refusals and the full table.
5. Mutation: removing each guard (header, server cut or client cut) makes a test program fail.
6. Wiring: all four anchors or none, the aligned entry writer, the off switch (=0) and role, run.py's two compiles; the server
   marks global surfaces at create, refuses a lookup on a connection with no context or at the reference ceiling, and drops
   a connection's references only when it is gone.
On a lab only: the page is read-only in the app, answers equal the server's, sync calls per frame (DESIGN-iosurface-oneway-use.md);
a second app's IOSurfaceLookup of the first app's surface id returns NULL."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / 'iosurface_ledger.h'
SERVER = HERE.parent / 'iosurface_remote.c'
CLIENT = HERE.parents[1] / 'linux-ui-observer' / 'iosurface_oneway.m'
RUN_PY = HERE.parents[1] / 'app-runner' / 'run.py'
DESCRIPTOR = HERE.parents[2] / 'canon' / 'stack' / 'runtimes' / 'ios-26.5-23F77.json'

PRELUDE = r'''
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "iosurface_ledger.h"
static int failed;
#define EXPECT(got, want) do { long long g_ = (long long)(got); if (g_ != (long long)(want)) { printf("line %d: %lld, want %lld\n", __LINE__, g_, (long long)(want)); failed = 1; } } while (0)
'''

LEDGER = PRELUDE + r'''
/* the server's guards, cut from handle() (GUARD and LOOKUP) */
#define LOG(...) ((void)0)
#define LOG_REFUSAL(n, pid, ...) ((void)(n), (void)(pid))
#define IOS_NOT_FOUND 0xe00002f0ULL
struct surf { uint32_t id; struct iosl_holders holders; int global; };
static int fake_pid, server_pid = 1;
static unsigned long long refused_lookups, refused_calls;
static int conn_pid(void *c) { (void)c; return fake_pid; }
#define getpid() server_pid
static uint64_t guard(uint64_t method, struct surf *s, int *kept) {
    void *conn = NULL; uint64_t err = 0;
    (void)conn;
GUARD
    *kept = s != NULL; return err;
out:
    *kept = s != NULL; return err;
}
/* method 2 by id: the surface the caller gets back (NULL = the unknown-id answer) */
static struct surf *lookup(struct surf *found) {
    void *conn = NULL; struct surf *s = found;
    (void)conn;
LOOKUP
    return s;
}

int main(void) {
    struct iosl_holders h = {0};
    struct iosl_holder g;
    EXPECT(iosl_holds(&h, 100), 0);
    EXPECT(iosl_ref(&h, 100, 1, &g), 1); EXPECT(g.pid, 0);   /* a create */
    EXPECT(iosl_holds(&h, 100), 1);
    EXPECT(iosl_holds(&h, 200), 0);
    EXPECT(iosl_ref(&h, 100, 1, NULL), 2);            /* a lookup on a second connection of the same process */
    EXPECT(iosl_ref(&h, 200, 1, NULL), 1);
    EXPECT(iosl_ref(&h, 300, 1, NULL), 1);            /* grows past the first allocation */
    EXPECT(h.n, 3);
    EXPECT(iosl_apply(&h, 100, 1), 1); EXPECT(iosl_apply(&h, 100, 1), 1);
    EXPECT(iosl_ref(&h, 100, -1, &g), 1); EXPECT(g.pid, 0); EXPECT(iosl_holds(&h, 100), 1);
    EXPECT(iosl_ref(&h, 100, -1, &g), 0); EXPECT(iosl_holds(&h, 100), 0);   /* its last release: the row goes, with its count */
    EXPECT(g.pid, 100); EXPECT(g.applied, 2);
    EXPECT(h.n, 2);
    EXPECT(iosl_holds(&h, 200), 1); EXPECT(iosl_holds(&h, 300), 1);    /* the others keep their rows */
    EXPECT(iosl_ref(&h, 200, -5, &g), 0); EXPECT(g.pid, 200); EXPECT(iosl_holds(&h, 200), 0);   /* a closed connection */
    EXPECT(iosl_ref(&h, 400, -1, &g), 0); EXPECT(g.pid, 0); EXPECT(h.n, 1);   /* a release from a non-holder makes no row */
    EXPECT(iosl_ref(&h, 0, 1, NULL), -1); EXPECT(iosl_ref(&h, -1, 1, NULL), -1);
    EXPECT(iosl_holds(&h, 0), 0); EXPECT(iosl_holds(&h, -1), 0); EXPECT(h.n, 1);
    EXPECT(iosl_holds(NULL, 300), 0); EXPECT(iosl_ref(NULL, 300, 1, NULL), -1);
    iosl_free(&h); EXPECT(h.n, 0); EXPECT(iosl_holds(&h, 300), 0);
    /* rows the server never makes (a pid <= 0, a row at 0) still hold nothing and apply nothing */
    struct iosl_holder odd[3] = {{.pid = -1, .refs = 3}, {.pid = 0, .refs = 2}, {.pid = 500, .refs = 0}};
    struct iosl_holders oh = {odd, 3, 3};
    EXPECT(iosl_holds(&oh, -1), 0); EXPECT(iosl_holds(&oh, 0), 0); EXPECT(iosl_holds(&oh, 500), 0);
    EXPECT(iosl_apply(&oh, 500, 1), 0); EXPECT(iosl_apply(&oh, 0, 1), 0);
    /* the scene tap's rule (SEC-3280): held by a process other than DisplayHost (self, 1 here), by references, not rows */
    struct iosl_holders gh = {0};
    EXPECT(iosl_guest_held(&gh, 1), 0); EXPECT(iosl_guest_held(NULL, 1), 0);
    iosl_ref(&gh, 1, 1, NULL); EXPECT(iosl_guest_held(&gh, 1), 0);       /* DisplayHost alone: no */
    iosl_ref(&gh, 100, 1, NULL); EXPECT(iosl_guest_held(&gh, 1), 1);     /* and a guest process: yes */
    iosl_ref(&gh, 100, -1, NULL); EXPECT(iosl_guest_held(&gh, 1), 0);    /* the guest let go: no again */
    iosl_free(&gh);
    EXPECT(iosl_guest_held(&oh, 1), 0);   /* pid -1 or 0 with references, pid 500 at 0: none is a guest holder */

    /* the ledger: holders only, never below the pid's own 0, never above the cap, +1/-1 only */
    struct iosl_holders l = {0};
    EXPECT(iosl_apply(&l, 7, 1), 0);                  /* not a holder */
    iosl_ref(&l, 7, 1, NULL); iosl_ref(&l, 8, 1, NULL);
    EXPECT(iosl_apply(&l, 7, -1), 0);                 /* below its own 0 */
    EXPECT(iosl_apply(&l, 8, 1), 1);
    EXPECT(iosl_apply(&l, 7, -1), 0);                 /* cannot take 8's count */
    EXPECT(iosl_find(&l, 8)->applied, 1);
    EXPECT(iosl_apply(&l, 7, 2), 0); EXPECT(iosl_apply(&l, 7, 0), 0);
    for (unsigned i = 0; i < IOSL_APPLIED_MAX; i++) iosl_apply(&l, 7, 1);
    EXPECT(iosl_find(&l, 7)->applied, IOSL_APPLIED_MAX);
    EXPECT(iosl_apply(&l, 7, 1), 0); EXPECT(iosl_apply(&l, 7, -1), 1);
    iosl_free(&l);

    /* categories: holders only, own floor, cap */
    struct iosl_holders ch = {0};
    EXPECT(iosl_cat_apply(&ch, 7, 3, 1), 0);
    iosl_ref(&ch, 7, 1, NULL);
    EXPECT(iosl_cat_apply(&ch, 7, 3, -1), 0); EXPECT(iosl_cat_apply(&ch, 7, 0, -1), 0);
    EXPECT(iosl_cat_apply(&ch, 7, 3, 1), 1); EXPECT(iosl_cat_apply(&ch, 7, 0, 1), 1);
    EXPECT(iosl_find(&ch, 7)->cat, 1); EXPECT(iosl_find(&ch, 7)->cat0, 1); EXPECT(iosl_find(&ch, 7)->applied, 0);
    EXPECT(iosl_cat_apply(&ch, 7, 9, -1), 1); EXPECT(iosl_cat_apply(&ch, 7, 9, -1), 0);
    EXPECT(iosl_cat_apply(&ch, 7, 3, 2), 0);
    for (unsigned i = 0; i < IOSL_APPLIED_MAX; i++) iosl_cat_apply(&ch, 7, 0, 1);
    EXPECT(iosl_find(&ch, 7)->cat0, IOSL_APPLIED_MAX); EXPECT(iosl_cat_apply(&ch, 7, 0, 1), 0);
    iosl_free(&ch);
    /* who may have a page: the creator, while it holds the surface, while the switch is on, 8 per surface */
    struct iosl_holder me = {.pid = 7, .refs = 1};
    EXPECT(iosl_page_refusal(1, &me, 7, 7, 0) == NULL, 1);
    EXPECT(strcmp(iosl_page_refusal(0, &me, 7, 7, 0), "off"), 0);
    EXPECT(strcmp(iosl_page_refusal(1, NULL, 7, 7, 0), "not a holder"), 0);
    me.refs = 0; EXPECT(strcmp(iosl_page_refusal(1, &me, 7, 7, 0), "not a holder"), 0); me.refs = 1;
    EXPECT(strcmp(iosl_page_refusal(1, &me, 7, 8, 0), "not the creator"), 0);
    EXPECT(strcmp(iosl_page_refusal(1, &me, 7, 7, IOSL_PAGES_MAX), "pages full"), 0);
    me.page = (struct iosl_page *)&me; EXPECT(iosl_page_refusal(1, &me, 7, 7, IOSL_PAGES_MAX) == NULL, 1);   /* its own page again */

    /* others: the plain count except this holder's, or any category count */
    EXPECT(iosl_others(0, 0), 0); EXPECT(iosl_others(1, 1), 0); EXPECT(iosl_others(2, 1), 1); EXPECT(iosl_others(1, 0), 1);
    EXPECT(iosl_others(1ull << 32, 0), 1); EXPECT(iosl_others((1ull << 32) | 3, 3), 1); EXPECT(iosl_others(3, 5), 0);

    /* the page */
    static struct iosl_page pg[2];
    const unsigned long L = sizeof pg[0];
    EXPECT(iosl_page_others(&pg[0], L, 7), -1);       /* not a page yet */
    iosl_page_init(&pg[0], 7, 0);
    EXPECT(iosl_page_others(&pg[0], L, 7), 0);
    EXPECT(iosl_page_others(&pg[0], L, 8), -1); EXPECT(iosl_page_others(&pg[0], L, 0), -1);
    EXPECT(iosl_page_others(&pg[0], L - 1, 7), -1); EXPECT(iosl_page_others(NULL, L, 7), -1);
    pg[0].magic ^= 1; EXPECT(iosl_page_others(&pg[0], L, 7), -1); pg[0].magic ^= 1;
    EXPECT(iosl_in_use(0, &pg[0], L, 7), 0); EXPECT(iosl_in_use(1, &pg[0], L, 7), 1); EXPECT(iosl_in_use(-1, &pg[0], L, 7), 0);
    struct iosl_holder rows[2] = {{.pid = 1, .refs = 1, .applied = 2, .page = &pg[0]}, {.pid = 2, .refs = 1}};
    struct iosl_holders ph = {rows, 2, 2};
    EXPECT(iosl_pages(&ph), 1);
    EXPECT(atomic_load(&pg[0].seq), 0);
    iosl_pages_update(&ph, 2); EXPECT(iosl_page_others(&pg[0], L, 7), 0);   /* all of it is this holder's own */
    EXPECT(atomic_load(&pg[0].seq), 1);                                     /* every write moves seq */
    iosl_pages_update(&ph, 3); EXPECT(iosl_page_others(&pg[0], L, 7), 1);   /* one more from someone else */
    iosl_pages_update(&ph, 2 | (1ull << 32)); EXPECT(iosl_page_others(&pg[0], L, 7), 1);   /* a category */
    EXPECT(iosl_in_use(0, &pg[0], L, 7), 1);
    unsigned s0 = atomic_load(&pg[0].seq);
    iosl_page_dead(&pg[0]); EXPECT(iosl_page_others(&pg[0], L, 7), -1); EXPECT(iosl_in_use(5, &pg[0], L, 7), -1);
    EXPECT(atomic_load(&pg[0].seq), s0 + 1);
    iosl_page_dead(NULL);

    /* the app's own count: the server row's floor and cap */
    EXPECT(iosl_own_step(0, 1), 1); EXPECT(iosl_own_step(1, -1), 0); EXPECT(iosl_own_step(0, -1), 0);
    EXPECT(iosl_own_step(IOSL_APPLIED_MAX, 1), IOSL_APPLIED_MAX);

    /* flood: IOSL_ONEWAY_PER_SEC per one-second window */
    struct iosl_flood f = {0};
    unsigned ok = 0;
    for (unsigned i = 0; i < IOSL_ONEWAY_PER_SEC + 5; i++) ok += iosl_flood_ok(&f, 5000000000ull + i);
    EXPECT(ok, IOSL_ONEWAY_PER_SEC);
    EXPECT(iosl_flood_ok(&f, 5999999999ull), 0);
    EXPECT(iosl_flood_ok(&f, 6000000000ull), 1);      /* the next second */
    EXPECT(iosl_flood_ok(&f, 1000ull), 1);            /* a clock going back starts a window */
    EXPECT(iosl_flood_ok(NULL, 0), 0);

    /* methods */
    for (uint64_t m = 0; m < 130; m++) {
        EXPECT(iosl_holder_method(m), m >= 4);   /* connect (0/1), create/lookup (2) and release (3) have their own rules */
        EXPECT(iosl_oneway_method(m), m == 15 || m == 16);
    }
    EXPECT(iosl_holder_method(4 + (1ull << 32)), 1); EXPECT(iosl_oneway_method(15 + (1ull << 32)), 0);
    EXPECT(IOSL_BULK_UNSUPPORTED, 0xe00002c7u);
    EXPECT(iosl_bulk_answer(0), 0xe00002c7u); EXPECT(iosl_bulk_answer(0x84), 0xe00002c7u); EXPECT(iosl_bulk_answer(0x85), 0xe00002bcu);
    /* the client object's word, as the genuine Inc/Dec keep it */
    uint64_t w = 5ull << 32;
    EXPECT(iosl_local_step(&w, -1), 0); EXPECT(w, 5ull << 32);        /* a Dec at 0: nothing, nothing sent */
    EXPECT(iosl_local_step(&w, 1), 1); EXPECT(w, (5ull << 32) | 1);
    EXPECT(iosl_local_step(&w, -1), 1); EXPECT(w, 5ull << 32);        /* the categories never move */
    w = (5ull << 32) | 0xffffffffu;
    EXPECT(iosl_local_step(&w, 1), 1); EXPECT(w, (5ull << 32) | 0xffffffffu);   /* saturates, still sends */
    /* the emulated flag's address from adrp + ldrb */
    for (int k = 0; k < 4; k++) {
        uintptr_t pc = 0x10000b2f4u, flag = k == 0 ? 0x1000186a1u : k == 1 ? 0x100000005u : k == 2 ? 0xfff0123u : 0x10000bfffu;
        int64_t pages = ((int64_t)(flag & ~(uintptr_t)0xfff) - (int64_t)(pc & ~(uintptr_t)0xfff)) >> 12;
        uint32_t insn[2];
        insn[0] = 0x90000000u | ((uint32_t)pages & 3u) << 29 | (((uint32_t)(pages >> 2)) & 0x7ffffu) << 5 | 8u;
        insn[1] = 0x39400000u | (uint32_t)(flag & 0xfff) << 10 | 8u << 5 | 8u;
        EXPECT(iosl_adrp_ldrb(insn, pc), flag);
        insn[1] = 0x39400000u | (uint32_t)(flag & 0xfff) << 10 | 9u << 5 | 8u; EXPECT(iosl_adrp_ldrb(insn, pc), 0);   /* another base register */
        insn[1] = 0xb9400000u | 8u << 5 | 8u; EXPECT(iosl_adrp_ldrb(insn, pc), 0);                                    /* ldr, not ldrb */
        insn[0] = 0x10000008u; insn[1] = 0x39400000u | 8u << 5 | 8u; EXPECT(iosl_adrp_ldrb(insn, pc), 0);             /* adr, not adrp */
    }
    EXPECT(iosl_role_ok(0, NULL), 1); EXPECT(iosl_role_ok(1, NULL), 0); EXPECT(iosl_role_ok(1, ""), 0);
    EXPECT(iosl_role_ok(1, "com.apple.WebKit.WebContent"), 1);

    /* the guard from handle() */
    struct surf s = {0x51000, {0}, 0};
    iosl_ref(&s.holders, 100, 1, NULL);
    int kept;
    fake_pid = 200;
    for (uint64_t m = 4; m <= 100; m++) {   /* lock, plane state, values, purgeable, port, use counts, the page: no state either */
        EXPECT(guard(m, &s, &kept), IOS_NOT_FOUND); EXPECT(kept, 0);
    }
    EXPECT(refused_calls, 97);
    EXPECT(guard(2, &s, &kept), 0); EXPECT(kept, 1);   /* create/lookup and release: their own rules, below and in case 3 */
    EXPECT(guard(3, &s, &kept), 0); EXPECT(kept, 1);
    fake_pid = 100;
    for (uint64_t m = 4; m <= 100; m++) { EXPECT(guard(m, &s, &kept), 0); EXPECT(kept, 1); }
    EXPECT(guard(17, NULL, &kept), 0);                 /* no surface: handled before (unknown id) */
    iosl_free(&s.holders);

    /* two apps: A (pid 100) creates a surface; B (pid 200) names its id */
    struct surf a = {0x51000, {0}, 0};
    iosl_ref(&a.holders, 100, 1, NULL);                /* A's create */
    fake_pid = 200; EXPECT(lookup(&a) == NULL, 1);     /* B by id: the unknown-id answer, so no memory object to map */
    EXPECT(refused_lookups, 1);
    EXPECT(iosl_holds(&a.holders, 200), 0);            /* and B holds nothing, so every other method is refused too */
    EXPECT(guard(4, &a, &kept), IOS_NOT_FOUND); EXPECT(guard(10, &a, &kept), IOS_NOT_FOUND); EXPECT(guard(14, &a, &kept), IOS_NOT_FOUND);
    EXPECT(guard(15, &a, &kept), IOS_NOT_FOUND); EXPECT(guard(100, &a, &kept), IOS_NOT_FOUND);   /* use counts, the page */
    fake_pid = 100; EXPECT(lookup(&a) == &a, 1);       /* A by id (it holds the surface) */
    fake_pid = 1; EXPECT(lookup(&a) == &a, 1);         /* DisplayHost, the compositor (image queues hand it ids) */
    fake_pid = 0; EXPECT(lookup(&a) == NULL, 1);       /* no pid: never */
    fake_pid = -1; EXPECT(lookup(&a) == NULL, 1);
    iosl_ref(&a.holders, 200, 1, NULL);                /* B looked it up by a port A gave it: now B holds it */
    fake_pid = 200; EXPECT(lookup(&a) == &a, 1); EXPECT(guard(4, &a, &kept), 0);
    iosl_ref(&a.holders, 200, -1, NULL);               /* B released it: by id is closed again */
    EXPECT(lookup(&a) == NULL, 1);
    a.global = 1; EXPECT(lookup(&a) == &a, 1);         /* kIOSurfaceIsGlobal: anyone by id */
    fake_pid = 300; EXPECT(lookup(&a) == &a, 1);
    a.global = 0; EXPECT(lookup(&a) == NULL, 1);
    EXPECT(lookup(NULL) == NULL, 1);                   /* unknown id: unchanged */
    EXPECT(refused_lookups, 5);
    iosl_free(&a.holders);
    if (!failed) printf("ledger ok\n");
    return failed;
}
'''

SERVER_PROGRAM = PRELUDE + r'''
/* fakes for the cut server code: the emulated client's use-count word (low half plain, high half categories) */
typedef void *IOSClient; typedef void *xpc_object_t; typedef void *xpc_connection_t; typedef void *CFMutableDictionaryRef;
typedef unsigned long vm_address_t;
#define LOG(...) ((void)0)
static unsigned retired;
static void xpc_release(xpc_object_t o) { (void)o; }
static int mach_task_self(void) { return 0; }
static const unsigned long vm_page_size = 4096;
static int munmap(void *a, unsigned long n) { (void)a; (void)n; retired++; return 0; }
/* the emulated client's rules (MEASURED by disassembly, 23F77): each half saturates up and floors at 0 on its own */
static void lo_step(IOSClient c, int d) { uint64_t w = ((uint64_t *)c)[2]; uint32_t lo = (uint32_t)w;
    lo = d > 0 ? (lo == 0xffffffffu ? lo : lo + 1) : (lo ? lo - 1 : 0); ((uint64_t *)c)[2] = (w & 0xffffffff00000000ull) | lo; }
static void hi_step(IOSClient c, int d) { uint64_t w = ((uint64_t *)c)[2]; uint32_t hi = (uint32_t)(w >> 32);
    hi = d > 0 ? (hi == 0xffffffffu ? hi : hi + 1) : (hi ? hi - 1 : 0); ((uint64_t *)c)[2] = (uint64_t)hi << 32 | (uint32_t)w; }
static void em_use_inc(IOSClient c) { lo_step(c, 1); }
static void em_use_dec(IOSClient c) { lo_step(c, -1); }
static void em_cat_inc(IOSClient c, uint32_t cat) { if (cat) hi_step(c, 1); else lo_step(c, 1); }
static void em_cat_dec(IOSClient c, uint32_t cat) { if (cat) hi_step(c, -1); else lo_step(c, -1); }
static int em_in_use(IOSClient c) { return ((uint64_t *)c)[2] != 0; }
struct surf { uint32_t id; IOSClient c; struct iosl_holders holders; int creator; };
static uint64_t fake_now = 1000;
#define clock_gettime_nsec_np(x) (fake_now)
static const char *K_Method = "Method", *K_SurfaceID = "SurfaceID";
struct msg { uint64_t method, id; };
static uint64_t xpc_dictionary_get_uint64(xpc_object_t m, const char *k) { return !strcmp(k, K_Method) ? ((struct msg *)m)->method : ((struct msg *)m)->id; }
static int64_t xpc_dictionary_get_int64(xpc_object_t m, const char *k) { (void)m; (void)k; return 0; }
STATE
static struct surf *the_surf;
static struct surf *by_id(uint32_t id) { return the_surf && the_surf->id == id ? the_surf : NULL; }
static void *xpc_connection_get_context(xpc_connection_t c) { return c; }
static int conn_pid(xpc_connection_t c) { return ((struct conn *)c)->pid; }
CUT
static void ow(struct conn *c, uint64_t method, uint32_t id) { struct msg m = {method, id}; handle_oneway(c, &m); }
/* a release (method 3, the pid's last reference) as conn_ref does it */
static void release_all(struct surf *s, int pid) { struct iosl_holder g; iosl_ref(&s->holders, pid, -1000, &g); row_gone(s, &g); }

int main(void) {
    static uint64_t client[8];
    static struct iosl_page page_app, page_app2;
    const unsigned long L = sizeof page_app;
    struct surf s = {0x51000, client, {0}, 4242};
    the_surf = &s;
    int dh = getpid();                       /* DisplayHost's own row (its render server) */
    struct conn app = {0, 4242, {0}}, app2 = {0, 4343, {0}}, stranger = {0, 999, {0}}, host = {0, dh, {0}};
    iosl_ref(&s.holders, 4242, 1, NULL); iosl_ref(&s.holders, 4343, 1, NULL); iosl_ref(&s.holders, dh, 1, NULL);
    iosl_find(&s.holders, 4242)->page = &page_app; iosl_page_init(&page_app, s.id, 0);
    iosl_find(&s.holders, 4343)->page = &page_app2; iosl_page_init(&page_app2, s.id, 0);

    /* one-way +1 from the app: its own count, not "others" for itself; others for the second app */
    ow(&app, 15, s.id);
    EXPECT(client[2], 1); EXPECT(iosl_find(&s.holders, 4242)->applied, 1);
    EXPECT(iosl_page_others(&page_app, L, s.id), 0); EXPECT(iosl_page_others(&page_app2, L, s.id), 1);
    EXPECT(st.ow_applied, 1);
    /* DisplayHost shows it (synchronous 15 on its own row): now in use by others for the app too */
    EXPECT(use_change(&s, dh, 1), 1);
    EXPECT(client[2], 2); EXPECT(iosl_page_others(&page_app, L, s.id), 1); EXPECT(st.self_on_paged, 1);
    EXPECT(use_change(&s, dh, -1), 1); EXPECT(iosl_page_others(&page_app, L, s.id), 0);
    /* a category count (any process) is "others" for every holder */
    client[2] += 1ull << 32; pages_sync(&s); EXPECT(iosl_page_others(&page_app, L, s.id), 1); client[2] -= 1ull << 32; pages_sync(&s);
    EXPECT(st.mismatch, 0);

    /* only 15/16 one way; a non-holder, an unknown id and the switch are refused or dropped */
    for (uint64_t m = 0; m < 30; m++) if (m != 15 && m != 16) ow(&app, m, s.id);
    ow(&app, 100, s.id);
    EXPECT(client[2], 1); EXPECT(st.ow_dropped, 29);
    ow(&stranger, 15, s.id); ow(&stranger, 16, s.id); EXPECT(st.ow_refused, 2); EXPECT(client[2], 1);
    ow(&app, 15, s.id + 1); EXPECT(st.ow_refused, 3);
    ow(&app2, 16, s.id); EXPECT(st.ow_floor, 1); EXPECT(client[2], 1);   /* cannot take the app's count */
    oneway_on = 0; ow(&app, 15, s.id); EXPECT(client[2], 1); EXPECT(st.ow_dropped, 30); oneway_on = 1;

    /* release while the app still has a count: it leaves the surface; a late one-way -1 after it is refused (3 before 16) */
    release_all(&s, 4242);
    EXPECT(client[2], 0); EXPECT(st.released_held, 1); EXPECT(iosl_page_others(&page_app, L, s.id), -1); EXPECT(retired, 1);
    ow(&app, 16, s.id); EXPECT(st.ow_refused, 4); EXPECT(client[2], 0);
    /* 16 before 3: the same end */
    iosl_ref(&s.holders, 4242, 1, NULL); ow(&app, 15, s.id); ow(&app, 16, s.id); release_all(&s, 4242);
    EXPECT(client[2], 0); EXPECT(st.released_held, 1);
    /* a count never borrows from the categories: the word's plain half was lowered under the ledger */
    iosl_ref(&s.holders, 4242, 1, NULL); ow(&app, 15, s.id); client[2] = 1ull << 32;
    release_all(&s, 4242); EXPECT(client[2], 1ull << 32);
    iosl_ref(&s.holders, 4242, 1, NULL); ow(&app, 15, s.id); client[2] = 1ull << 32;
    ow(&app, 16, s.id); EXPECT(client[2], 1ull << 32); client[2] = 0; release_all(&s, 4242);

    /* categories: a holder's own only; category 0 is the plain half; a pin or a lowering does not outlive the holder */
    iosl_ref(&s.holders, 4242, 1, NULL); iosl_ref(&s.holders, 999, 1, NULL);
    uint64_t before = client[2];
    EXPECT(cat_change(&s, 999, 7, -1), 0); EXPECT(cat_change(&s, 999, 0, -1), 0);   /* nothing of its own to lower */
    EXPECT(client[2], before);
    for (int k = 0; k < 3; k++) EXPECT(cat_change(&s, 999, 7, 1), 1);
    EXPECT(cat_change(&s, 999, 0, 1), 1);
    EXPECT(client[2] >> 32, (before >> 32) + 3); EXPECT((uint32_t)client[2], (uint32_t)before + 1);
    EXPECT(cat_change(&s, 4242, 7, -1), 0);        /* cannot take 999's categories */
    EXPECT(cat_change(&s, 999, 7, -1), 1);
    release_all(&s, 999);                            /* the rest leaves with it */
    EXPECT(client[2], before);
    EXPECT(cat_change(&s, 999, 7, 1), 0);           /* not a holder any more */
    release_all(&s, 4242);
    /* switched off: the counts change as before this change (no per-process floor, nothing taken off at release) */
    iosl_ref(&s.holders, 4242, 1, NULL);
    oneway_on = 0;
    EXPECT(use_change(&s, 4343, 1), 1); EXPECT(use_change(&s, 4242, -1), 1); EXPECT(client[2], before);
    EXPECT(use_change(&s, 4242, 1), 1); EXPECT(cat_change(&s, 4242, 7, 1), 1);
    release_all(&s, 4242); EXPECT((uint32_t)client[2], (uint32_t)before + 1); EXPECT(client[2] >> 32, (before >> 32) + 1);
    client[2] = before; oneway_on = 1;

    /* the creator's last reference: no page for anyone after it (its pid may be reused) */
    iosl_ref(&s.holders, 4242, 1, NULL); s.creator = 4242; release_all(&s, 4242); EXPECT(s.creator, 0);
    iosl_ref(&s.holders, 4343, 1, NULL); s.creator = 4242; release_all(&s, 4343); EXPECT(s.creator, 4242);

    /* flood: the connection's window */
    iosl_ref(&s.holders, 4242, 1, NULL);
    fake_now = 50000000000ull;
    for (unsigned i = 0; i < IOSL_ONEWAY_PER_SEC + 10; i++) ow(&app, i & 1 ? 16 : 15, s.id);
    EXPECT(st.ow_flood, 10);
    fake_now += 1000000000ull; ow(&app, 15, s.id); EXPECT(st.ow_flood, 10); EXPECT(iosl_find(&s.holders, 4242)->applied, 1);
    release_all(&s, 4242); release_all(&s, 4343); release_all(&s, dh);
    EXPECT(client[2], 0); EXPECT(s.holders.n, 0);
    iosl_free(&s.holders);
    (void)host;
    if (!failed) printf("server ok\n");
    return failed;
}
'''

CLIENT_PROGRAM = PRELUDE + r'''
#include <pthread.h>
/* a fake server for the cut client table */
static struct iosl_page pages[2048];
static int mode = 0;   /* 0 page, 1 refused, 2 switched off, 3 another process created it */
static unsigned asks, unmaps, said;
static uint32_t sent_id[64]; static int sent_delta[64]; static unsigned nsent;
static void say(const char *s) { (void)s; said++; }
static const struct iosl_page *fetch_page(uint32_t id, size_t *len, int *off, int *other) {
    asks++;
    if (mode == 2) { *off = 1; return NULL; }
    if (mode == 3) { *other = 1; return NULL; }
    if (mode == 1) return NULL;
    struct iosl_page *p = &pages[id % 2048];
    iosl_page_init(p, id, 0);
    *len = sizeof *p;
    return p;
}
static void unmap_page(const struct iosl_page *p, size_t len) { (void)len; if (p) unmaps++; }
static void send_use(uint32_t id, int delta) { if (nsent < 64) { sent_id[nsent] = id; sent_delta[nsent] = delta; } nsent++; }
static atomic_int g_dead;
CUT
static uint64_t objs[30000][4];   /* one client object per id: its use-count word at +0x10 */
static void *obj(uint32_t id) { return objs[id]; }
static int ask(uint32_t id) { int a = -7; return use_local(obj(id), id, 0, &a) ? a : -1; }   /* -1 = round trip */
static int step(uint32_t id, int delta) { int a; return use_local(obj(id), id, delta, &a); }

int main(void) {
    /* one ask per surface; own count; order kept */
    EXPECT(ask(5), 0); EXPECT(asks, 1);
    EXPECT(first_touch(5), 1); EXPECT(asks, 1);      /* another thread's first touch found it: no second ask */
    EXPECT(step(5, 1), 1); EXPECT(ask(5), 1);
    EXPECT(step(5, 1), 1); EXPECT(step(5, -1), 1); EXPECT(ask(5), 1);
    EXPECT(step(5, -1), 1); EXPECT(ask(5), 0);
    EXPECT(step(5, -1), 1); EXPECT(ask(5), 0);   /* below 0: nothing changes and nothing is sent, as the genuine Dec */
    EXPECT(objs[5][2], 0);
    EXPECT(step(5, 1), 1); EXPECT(ask(5), 1); EXPECT(objs[5][2], 1); EXPECT(step(5, -1), 1); EXPECT(objs[5][2], 0);
    EXPECT(nsent, 6);
    int want[6] = {1, 1, -1, -1, 1, -1};
    for (int i = 0; i < 6; i++) { EXPECT(sent_id[i], 5); EXPECT(sent_delta[i], want[i]); }
    EXPECT(asks, 1);
    /* another process's count arrives through the page */
    atomic_store(&pages[5].others, 1); EXPECT(ask(5), 1); atomic_store(&pages[5].others, 0); EXPECT(ask(5), 0);
    /* id 0 is never handled here */
    EXPECT(step(0, 1), 0); EXPECT(asks, 1);
    /* a refusal: round trips for that surface for good, asked once */
    mode = 1;
    EXPECT(step(6, 1), 0); EXPECT(ask(6), -1); EXPECT(step(6, -1), 0); EXPECT(asks, 2);
    /* even after the server would give a page: the mode never changes */
    mode = 0; EXPECT(ask(6), -1); EXPECT(asks, 2); EXPECT(nsent, 6); EXPECT(objs[6][2], 0);   /* the original keeps that word */
    /* a retired page (this process's row went): forget it and ask again, own starts at 0 */
    EXPECT(step(7, 1), 1); EXPECT(ask(7), 1);
    iosl_page_dead(&pages[7]);
    EXPECT(ask(7), 0); EXPECT(asks, 4); EXPECT(unmaps, 1);
    /* the object's word still says 1 (its count left with the row): a Dec is sent, own stays at 0, not -1 */
    EXPECT(step(7, -1), 1); EXPECT(step(7, 1), 1); EXPECT(ask(7), 1); EXPECT(step(7, -1), 1); EXPECT(ask(7), 0);
    /* the server switched off: no new pages, existing ones keep working */
    mode = 2;
    EXPECT(ask(8), -1); EXPECT(g_closed, 1); EXPECT(asks, 5); EXPECT(ask(8), -1); EXPECT(ask(9), -1); EXPECT(asks, 5);
    EXPECT(ask(5), 0); EXPECT(step(5, 1), 1);
    /* a full table forgets retired pages first, then closes */
    g_closed = 0; mode = 0;
    for (uint32_t id = 100; g_n < SLOTS; id++) EXPECT(ask(id), 0);
    iosl_page_dead(&pages[100 % 2048]);
    EXPECT(ask(2000), 0); EXPECT(g_closed, 0);       /* took the retired page's slot */
    EXPECT(ask(2001), -1); EXPECT(g_closed, 1);      /* nothing to forget: closed */
    EXPECT(ask(5), 1);                               /* the earlier surfaces keep their mode */
    /* the connection failed: every surface takes the round trips */
    atomic_store(&g_dead, 1); EXPECT(ask(5), -1); EXPECT(step(5, 1), 0); atomic_store(&g_dead, 0);
    /* the page's seq at map time is kept (the stats line compares it) */
    atomic_store(&pages[5].seq, 0); { struct ent *e = find(5); EXPECT(e != NULL, 1); if (e) EXPECT(e->seq0 <= 1, 1); }
    /* refusals are bounded */
    g_closed = 0; g_n = 0; g_nrefused = 0; mode = 1;
    for (uint32_t id = 9000; id < 9000 + REFUSED_MAX; id++) EXPECT(ask(id), -1);
    EXPECT(g_closed, 0); EXPECT(ask(20000), -1); EXPECT(g_closed, 1);
    /* other processes' surfaces: round trips, never counted as refusals, replaced when the table is full */
    g_closed = 0; g_n = 0; g_nrefused = 0; mode = 3;
    for (uint32_t id = 10000; id < 10000 + SLOTS; id++) EXPECT(ask(id), -1);
    EXPECT(g_closed, 0); EXPECT(g_nrefused, 0); EXPECT(g_n, SLOTS);
    mode = 0; EXPECT(ask(25000), 0); EXPECT(g_closed, 0);   /* the full table made room */
    unsigned a0 = asks; EXPECT(ask(25000), 0); EXPECT(asks, a0);
    /* a page this process sent counts on is marked */
    EXPECT(step(25000, 1), 1); { struct ent *e = find(25000); EXPECT(e && e->sent, 1); }
    /* after many of those, a real refusal still does not close the table; at the refusal bound, another's still does not */
    g_n = 0; g_nrefused = 0; mode = 3;
    for (uint32_t id = 12000; id < 12000 + REFUSED_MAX + 5; id++) EXPECT(ask(id), -1);
    mode = 1; EXPECT(ask(13000), -1); EXPECT(g_closed, 0);
    g_n = 0; g_nrefused = REFUSED_MAX; mode = 3; EXPECT(ask(13001), -1); EXPECT(g_closed, 0);
    if (!failed) printf("client ok\n");
    return failed;
}
'''


def cut(pattern, text, what):
    m = re.search(pattern, text, re.S)
    if not m:
        raise AssertionError(what + ' not found')
    return m.group(1)


def guard_cut(src):
    return cut(r'\n(    /\* metal-16: every method that names a surface.*?\n    \}\n)', src, 'holder guard')


def lookup_cut(src):
    return cut(r'\n(            /\* metal-16: by id only for a holder.*? s = NULL; \}\n)', src, 'lookup-by-id gate in method 2')


def server_state(src):
    return (cut(r'\n(struct conn \{[^\n]*\};\n)', src, 'struct conn') + cut(r'\n(static int oneway_on = 1;[^\n]*\n)', src, 'oneway_on')
            + cut(r'\n(static struct \{ unsigned long long .*?\} st;\n)', src, 'counters'))


def server_cut(src):
    return (cut(r'\n(/\* metal-batch-15: the use-count word.*?\n)static void stats_tick', src, 'ledger functions')
            + cut(r'\n(static uint64_t method_of\(.*?\n)static void answer\(', src, 'one-way path'))


def client_cut(src):
    return cut(r'/\* BEGIN client table[^\n]*\n(.*?)/\* END client table \*/', src, 'client table')


def cc():
    for name in ('cc', 'clang', 'gcc'):
        if shutil.which(name):
            return name
    return None


def build_run(program, header_text):
    compiler = cc()
    if not compiler:
        raise unittest.SkipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / 'iosurface_ledger.h').write_text(header_text)
        (d / 't.c').write_text(program)
        b = subprocess.run([compiler, '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-label', '-Wno-unused-function', '-Wno-unused-variable',
                            '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', str(d), str(d / 't.c'), '-o', str(d / 't'),
                            '-lpthread'], capture_output=True, text=True, timeout=120)
        if b.returncode:
            return 'build', b.stderr[-2000:]
        r = subprocess.run([str(d / 't')], capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr


def programs(header, server, client):
    return {
        'ledger': (LEDGER.replace('GUARD\n', guard_cut(server)).replace('LOOKUP\n', lookup_cut(server)), header),
        'server': (SERVER_PROGRAM.replace('STATE\n', server_state(server)).replace('CUT\n', server_cut(server)), header),
        'client': (CLIENT_PROGRAM.replace('CUT\n', client_cut(client)), header),
    }


class LedgerTest(unittest.TestCase):
    def test_programs(self):
        for name, (prog, header) in programs(HEADER.read_text(), SERVER.read_text(), CLIENT.read_text()).items():
            with self.subTest(program=name):
                rc, out = build_run(prog, header)
                self.assertEqual(rc, 0, out)
                self.assertIn(name + ' ok', out)

    def test_mutations_fail(self):
        header, server, client = HEADER.read_text(), SERVER.read_text(), CLIENT.read_text()
        H = lambda a, b: (header.replace(a, b), server, client)
        S = lambda a, b: (header, server.replace(a, b), client)
        C = lambda a, b: (header, server, client.replace(a, b))
        mutations = {
            'pid > 0 in find': ('ledger', H('h && pid > 0 && i < h->n', 'h && i < h->n')),
            'pid <= 0 in ref': ('ledger', H('if (!h || pid <= 0) return -1;', 'if (!h) return -1;')),
            'refs > 0 in holds': ('ledger', H('return r && r->refs > 0;', 'return r != NULL;')),
            'row removed at 0': ('ledger', H('*r = h->row[--h->n];\n        return 0;', 'return 0;')),
            'gone handed back': ('server', H('if (gone) *gone = *r;', '')),
            'holder methods from 4': ('ledger', H('return m >= 4;', 'return m >= 15;')),
            'holder methods not 3': ('ledger', H('return m >= 4;', 'return m >= 3;')),
            'guest held: DisplayHost counts': ('ledger', H('h->row[i].pid > 0 && h->row[i].pid != self && h->row[i].refs > 0', 'h->row[i].pid > 0 && h->row[i].refs > 0')),
            'guest held: refs': ('ledger', H('h->row[i].pid > 0 && h->row[i].pid != self && h->row[i].refs > 0', 'h->row[i].pid > 0 && h->row[i].pid != self')),
            'guest held: pid > 0': ('ledger', H('h->row[i].pid > 0 && h->row[i].pid != self && h->row[i].refs > 0', 'h->row[i].pid != self && h->row[i].refs > 0')),
            'lookup: holder': ('ledger', H('return compositor || global || iosl_holds(h, pid);', 'return compositor || global || pid > 0;')),
            'lookup: global': ('ledger', H('return compositor || global || iosl_holds(h, pid);', 'return compositor || iosl_holds(h, pid);')),
            'lookup: compositor': ('ledger', H('return compositor || global || iosl_holds(h, pid);', 'return global || iosl_holds(h, pid);')),
            'lookup gate drops the surface': ('ledger', S('refused_lookups); s = NULL; }', 'refused_lookups); if (0) s = NULL; }')),
            'lookup gate pid': ('ledger', S('&s->holders, conn_pid(conn), s->global', '&s->holders, 100, s->global')),
            'lookup gate compositor': ('ledger', S('s->global, conn_pid(conn) == getpid())', 's->global, 1)')),
            'lookup gate global': ('ledger', S('s->global, conn_pid(conn) ==', '1, conn_pid(conn) ==')),
            'lookup gate counted': ('ledger', S('refused_lookups++; LOG_REFUSAL', 'LOG_REFUSAL')),
            'guard counted': ('ledger', S('refused_calls++; LOG_REFUSAL', 'LOG_REFUSAL')),
            'one-way 15/16 only': ('server', H('static inline int iosl_oneway_method(uint64_t m) { return m == 15 || m == 16; }',
                                               'static inline int iosl_oneway_method(uint64_t m) { return m >= 15 && m <= 17; }')),
            'apply holder': ('ledger', H('if (!r || !r->refs || (delta', 'if (!r || (delta')),
            'apply floor': ('server', H('if (!r->applied) return 0;\n', '')),
            'apply cap': ('ledger', H('if (r->applied >= IOSL_APPLIED_MAX) return 0; ', '')),
            'others excludes own': ('server', H('(uint32_t)word > applied', '(uint32_t)word > 0')),
            'others categories': ('server', H(' || (word >> 32) != 0; }', '; }')),
            'page live': ('client', H('if (!atomic_load(&p->live)) return -1;', '')),
            'page id': ('ledger', H('!id || p->id != id', '!id')),
            'in use own': ('client', H('return own > 0 || o;', 'return o;')),
            'own floor': ('client', H('return own > 0 ? own - 1 : 0;', 'return own - 1;')),
            'flood cap': ('ledger', H('if (f->n >= IOSL_ONEWAY_PER_SEC) return 0;', '')),
            'flood window': ('ledger', H('f->start_ns = now_ns; f->n = 0;', 'f->start_ns = now_ns;')),
            'role': ('ledger', H('return !helper_only || (wk_service && wk_service[0]);', 'return 1;')),
            'guard holds': ('ledger', S('!iosl_holds(&s->holders, conn_pid(conn))) {\n        refused_calls++;', '0) {\n        refused_calls++;')),
            'guard drops state': ('ledger', S('err = IOS_NOT_FOUND; s = NULL; goto out;', 'err = IOS_NOT_FOUND; goto out;')),
            'guard error': ('ledger', S('err = IOS_NOT_FOUND; s = NULL; goto out;', 's = NULL; goto out;')),
            'one-way holder': ('server', S('if (!s || !iosl_holds(&s->holders, pid)) { st.ow_refused++; return; }', 'if (!s) { st.ow_refused++; return; }')),
            'one-way switch': ('server', S('if (!oneway_on || !iosl_oneway_method(method) || !cx)', 'if (!iosl_oneway_method(method) || !cx)')),
            'one-way flood': ('server', S('if (!iosl_flood_ok(&cx->flood, clock_gettime_nsec_np(CLOCK_MONOTONIC))) {', 'if (0) {')),
            'release takes the count': ('server', S('for (uint32_t k = g->applied; k && (uint32_t)use_word(s); k--) em_use_dec(s->c);', '')),
            'release retires page': ('server', S('    page_retire(g->page, g->shmem);\n    pages_sync(s);', '    pages_sync(s);')),
            'pages follow': ('server', S('    iosl_pages_update(&s->holders, w);\n', '')),
            'ledger first': ('server', S('if (!iosl_apply(&s->holders, pid, delta)) return 0;', 'iosl_apply(&s->holders, pid, delta);')),
            'mode fixed': ('client', C('if (e && !e->page) { pthread_mutex_unlock(&g_mu); break; }', '')),
            'retired page forgotten': ('client', C('            forget(e); atomic_fetch_add(&g_retired, 1);', '            atomic_fetch_add(&g_retired, 1);')),
            'one ask': ('client', C('if (known || closed) { pthread_mutex_unlock(&g_fetch_mu); return known; }', '(void)known; if (closed) { pthread_mutex_unlock(&g_fetch_mu); return 0; }')),
            'switch closes': ('client', C('    if (off) g_closed = 1;\n', '')),
            'refusals bounded': ('client', C('(!p && !other && g_nrefused >= REFUSED_MAX)', '0')),
            'full table sweep': ('client', C('if (g_n == SLOTS)   // full', 'if (0)   // full')),
            'own counted': ('client', C('e->own = iosl_own_step(e->own, delta); e->sent = 1; send_use', 'e->sent = 1; send_use')),
            'category holder floor': ('server', H('    uint32_t *n = category ? &r->cat : &r->cat0;\n    if (delta > 0) { if (*n >= IOSL_APPLIED_MAX) return 0; (*n)++; return 1; }\n    if (!*n) return 0;',
                                                   '    uint32_t *n = category ? &r->cat : &r->cat0;\n    if (delta > 0) { if (*n >= IOSL_APPLIED_MAX) return 0; (*n)++; return 1; }\n    if (!*n) { return 1; }')),
            'category half': ('ledger', H('uint32_t *n = category ? &r->cat : &r->cat0;', 'uint32_t *n = &r->cat;')),
            'category ledger used': ('server', S('if (oneway_on && !iosl_cat_apply(&s->holders, pid, category, delta)) return 0;', '')),
            'release takes categories': ('server', S('    for (uint32_t k = g->cat; k && (use_word(s) >> 32); k--) em_cat_dec(s->c, 1);   /* any category != 0: the high half */\n', '')),
            'release takes category 0': ('server', S('    for (uint32_t k = g->cat0; k && (uint32_t)use_word(s); k--) em_cat_dec(s->c, 0);\n', '')),
            'switch off as before': ('server', S('    if (!oneway_on) { if (delta > 0) em_use_inc(s->c); else em_use_dec(s->c); return 1; }   /* switched off: as before */\n', '')),
            'page creator': ('ledger', H('    if (pid != creator) return "not the creator";\n', '')),
            'page switch': ('ledger', H('    if (!on) return "off";\n', '')),
            'page cap': ('ledger', H('    if (!row->page && pages >= IOSL_PAGES_MAX) return "pages full";\n', '')),
            'seq on write': ('ledger', H('            atomic_fetch_add(&h->row[i].page->seq, 1u);\n', '')),
            'seq on death': ('ledger', H('atomic_store(&p->live, 0u); atomic_fetch_add(&p->seq, 1u); }', 'atomic_store(&p->live, 0u); }')),
            'not creator not a refusal': ('client', C('(!p && !other && g_nrefused >= REFUSED_MAX)', '(!p && g_nrefused >= REFUSED_MAX)')),
            'not creator not counted': ('client', C('g_nrefused += !p && !other;', 'g_nrefused += !p;')),
            'not creator replaced': ('client', C('if (g_tab[i].other || (g_tab[i].page', 'if ((g_tab[i].page')),
            'sent marked': ('client', C('e->sent = 1; send_use', 'send_use')),
            'creator forgotten': ('server', S('    if (g->pid == s->creator) s->creator = 0;', '')),
            'dead connection': ('client', C('if (!id || atomic_load(&g_dead)) return 0;', 'if (!id) return 0;')),
            'sent': ('client', C('send_use(id, delta); atomic_fetch_add(&g_sent', 'atomic_fetch_add(&g_sent')),
            'local word kept': ('client', C('if (delta && iosl_local_step(local_word(client), delta)) {', 'if (delta) {')),
            'local floor': ('client', H('else if (!low) return 0;', 'else if (!low) low = 0;')),
            'local saturates': ('ledger', H('low = low == UINT32_MAX ? low : low + 1;', 'low = low + 1;')),
            'local categories': ('ledger', H('nw = (old & 0xffffffff00000000ull) | low;', 'nw = low;')),
            'bulk size': ('ledger', H('return size > IOSL_BULK_MAX_SIZE ? IOSL_BULK_BAD_ARG : IOSL_BULK_UNSUPPORTED;', 'return IOSL_BULK_UNSUPPORTED;')),
            'adrp sign': ('ledger', H('imm = (uint64_t)((int64_t)(imm << 31) >> 31);', '')),
            'adrp base register': ('ledger', H(' || ((l >> 5) & 31u) != (a & 31u)', '')),
            'adrp opcode': ('ledger', H('(a & 0x9f000000u) != 0x90000000u || ', '')),
        }
        base = programs(header, server, client)
        for name, (prog_name, (h, s, c)) in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual((h, s, c), (header, server, client), 'mutation did not apply: ' + name)
                prog, hdr = programs(h, s, c)[prog_name]
                self.assertNotEqual((prog, hdr), base[prog_name], 'mutation not in program %s: %s' % (prog_name, name))
                rc, out = build_run(prog, hdr)
                self.assertEqual(rc, 1, 'mutation not caught by an expectation: %s\n%s' % (name, out))

    def test_server_wiring(self):
        src = SERVER.read_text()
        conn_ref = cut(r'(static void conn_ref\(.*?\n\})', src, 'conn_ref')
        self.assertIn('iosl_ref(&s->holders, conn_pid(c), delta, &gone);', conn_ref)
        self.assertLess(conn_ref.index('iosl_ref('), conn_ref.index('row_gone(s, &gone);'))
        gone = cut(r'(static void conn_gone\(.*?\n\})', src, 'conn_gone')
        self.assertLess(gone.index('row_gone(s, &gone);'), gone.index('surf_unref(s)'))
        self.assertIn('stats_tick(1);', gone)   # a death shows in released_held at once, not after the 5 s throttle
        self.assertLess(gone.index('int pid = conn_pid(c);'), gone.index('xpc_connection_set_context(c, NULL);'))
        unref = cut(r'(static void surf_unref\(.*?\n\})', src, 'surf_unref')
        self.assertLess(unref.index('page_retire('), unref.index('iosl_free(&s->holders);'))
        self.assertIn('if (!r) { handle_oneway(conn, m); stats_tick(0); return; }', cut(r'(static void handle\(.*?\n\})', src, 'handle'))
        handle = cut(r'(static void answer\(.*?\nout:)', src, 'answer')
        self.assertLess(handle.index('if (method > 2 && !s && method != 3)'), handle.index('iosl_holder_method(method)'))
        self.assertLess(handle.index('iosl_holder_method(method)'), handle.index('switch (method)'))
        # every plain count change goes through the ledger; categories refresh the pages
        self.assertIn('case 15: case 16: st.sync_use++; if (!use_change(s, conn_pid(conn), method == 15 ? 1 : -1)) st.sync_floor++; break;', handle)
        self.assertIn("if (!cat_change(s, conn_pid(conn), (uint32_t)xpc_dictionary_get_uint64(m, K_Category), method == 22 ? 1 : -1)) st.cat_floor++;", handle)
        self.assertEqual(handle.count('em_cat_inc') + handle.count('em_cat_dec'), 0)
        self.assertEqual(handle.count('em_use_inc') + handle.count('em_use_dec'), 0)
        page_for = cut(r'(static xpc_object_t page_for\(.*?\n\})', src, 'page_for')
        self.assertIn('xpc_shmem_create_readonly', page_for)
        # its own shared mapping (Darling D105 exports a read-only entry live only for a whole mapping or shared memory)
        self.assertIn('MAP_SHARED | MAP_ANON', page_for)
        self.assertIn('iosl_page_refusal(oneway_on, row, conn_pid(conn), s->creator, iosl_pages(&s->holders))', page_for)
        # a guest's create properties are validated before em_create, then the creator is recorded
        self.assertIn('uint64_t cerr = guest_create_check((CFDictionaryRef)props, peer_pid(conn) == getpid());', handle)
        self.assertIn('s = surf_new(props);\n                    if (s) s->creator = conn_pid(conn);\n', handle)
        self.assertNotIn('xpc_shmem_create(', page_for)
        self.assertIn('err = !oneway_on ? IOS_UNSUPPORTED : !strcmp(why, "not the creator") ? IOSL_ERR_NOT_CREATOR : IOS_NOT_FOUND;', handle)
        self.assertIn('getenv("LINUX_DISPLAY_IOSURFACE_ONEWAY")', src)
        self.assertNotIn('CFMutableDictionaryRef refs = xpc_connection_get_context', src)
        self.assertNotIn('xpc_connection_set_context(c, (void *)CFDictionaryCreateMutable', src)
        # a release drops only a reference the releasing connection holds, and answers as an unknown id otherwise
        release = handle[handle.index('case 3:'):handle.index('case 4:')]
        self.assertLess(release.index('if (s && !conn_holds_ref(conn, s->id))'), release.index('conn_ref(conn, s, -1)'))
        self.assertIn('s = NULL; break; }   /* answered as a release of an unknown id', release)
        self.assertNotIn('IOS_NOT_FOUND', release)
        self.assertIn('> 0;', cut(r'(static int conn_holds_ref\(.*?\n\})', src, 'conn_holds_ref'))

    def test_client_wiring(self):
        src = CLIENT.read_text()
        install = cut(r'(static void install\(.*?\n\})', src, 'install')
        # all four anchors are checked before anything is written; the writer is the aligned one
        self.assertLess(install.index('"entry-sha256 site=%d"'), install.index('mmap('))
        self.assertLess(install.index('"body-sha256 site=%d"'), install.index('mmap('))
        self.assertLess(install.rindex('refuse("protect")'), install.index('fl_entry_write'))
        self.assertIn('for (int i = 0; i < 4; i++) fl_entry_write(site[i], to[i]);', install)
        for name in ('iosurface_oneway_inc', 'iosurface_oneway_dec', 'iosurface_oneway_in_use', 'iosurface_oneway_bulk',
                     'iosurface_oneway_inc_word', 'iosurface_oneway_dec_word', 'iosurface_oneway_bulk_size'):
            self.assertIn('FL_ANCHOR(%s, header)' % name, install)
            self.assertIn('fl_anchor_%s[]' % name, src, 'generated anchor table missing: ' + name)
        bulk = cut(r'(static uint32_t bulk_hook\(.*?\n\})', src, 'bulk_hook')
        self.assertLess(bulk.index('if (emulated()) return g_bulk_real('), bulk.index('return iosl_bulk_answer(size);'))
        for hook in ('inc_hook', 'dec_hook', 'in_use_hook'):
            self.assertIn('!emulated() && use_local(client', cut(r'(static \w+ (?:char )?%s\(.*?\n(?:\}|.*?\n\}))' % hook, src, hook))
        self.assertIn('if (!rows[i] || rows[i]->sha_bytes != 16)', install)
        self.assertIn('body[i]->offset != rows[body_of[i]]->offset + (uint32_t)body_at[i]', install)
        self.assertIn('static const int body_of[3] = {0, 1, 3}, body_at[3] = {0x18, 0x18, 0x24};', install)
        # the flag: the same byte from Inc, Dec and SetBulkAttachments
        self.assertIn('iosl_adrp_ldrb(site[1] + 4, (uintptr_t)(site[1] + 4)) != flag', install)
        self.assertIn('iosl_adrp_ldrb(site[3] + 7, (uintptr_t)(site[3] + 7)) != flag', install)
        self.assertLess(install.index('refuse("emulated-flag")'), install.index('mmap('))
        init = cut(r'(static void frostline_iosurface_oneway_init\(.*?\n\})', src, 'init')
        # on by default (root 12-11, with #2242): only FROSTLINE_IOSURFACE_ONEWAY=0 turns it off
        self.assertIn('if ((v && !strcmp(v, "0")) || !iosl_role_ok(FL_IOSOW_HELPER_ONLY, getenv("FROSTLINE_WK_SERVICE"))) return;', init)
        self.assertIn('send_use(id, delta)', client_cut(src))
        self.assertIn('xpc_connection_send_message(g_conn, m);', cut(r'(static void send_use\(.*?\n\})', src, 'send_use'))
        import json
        rows = {a['id']: a for a in json.loads(DESCRIPTOR.read_text())['patch_anchors']}
        for aid, sym, at, n, name in (('iosurface.client-increment-use-count.entry', 'IOSurfaceClientIncrementUseCount', None, 16, 'iosurface_oneway_inc'),
                                      ('iosurface.client-increment-use-count.word', 'IOSurfaceClientIncrementUseCount', 0x18, 60, 'iosurface_oneway_inc_word'),
                                      ('iosurface.client-decrement-use-count.entry', 'IOSurfaceClientDecrementUseCount', None, 16, 'iosurface_oneway_dec'),
                                      ('iosurface.client-decrement-use-count.word', 'IOSurfaceClientDecrementUseCount', 0x18, 60, 'iosurface_oneway_dec_word'),
                                      ('iosurface.client-is-in-use.entry', 'IOSurfaceClientIsInUse', None, 16, 'iosurface_oneway_in_use'),
                                      ('iosurface.client-set-bulk-attachments.entry', 'IOSurfaceClientSetBulkAttachments', None, 16, 'iosurface_oneway_bulk'),
                                      ('iosurface.client-set-bulk-attachments.size-check', 'IOSurfaceClientSetBulkAttachments', 0x24, 28, 'iosurface_oneway_bulk_size')):
            with self.subTest(anchor=aid):
                a = rows[aid]
                self.assertEqual((a['symbol'], a.get('symbol_offset'), a['pattern_bytes'], a['c']['name']), (sym, at, n, name))
                self.assertEqual(a['c']['file'], 'runtime/linux-ui-observer/iosurface_oneway.m')

    def test_run_py_builds_both_copies(self):
        run = RUN_PY.read_text()
        self.assertIn("observer_o2('iosurface-oneway-compile', 'iosurface_oneway.m')", run)
        self.assertIn("('webkit-iosurface-oneway-compile', SRC / 'linux-ui-observer/iosurface_oneway.m', run / 'webkit_iosurface_oneway.o', ['-O2', '-DFL_IOSOW_HELPER_ONLY=1'])", run)
        link = cut(r"(command\('webkit-bridge-link', .*?\]\))", run, 'bridge link')
        self.assertIn("run / 'webkit_iosurface_oneway.o'", link)


    def test_server_lookup_rules(self):
        src = SERVER.read_text()
        handle = re.search(r'static void answer\(.*?\nout:', src, re.S).group(0)
        case2 = handle[handle.index('case 2:'):handle.index('case 3:')]
        # no reference for a connection without its context: checked before anything is looked up or created
        self.assertLess(case2.index('if (!xpc_connection_get_context(conn)) { err = IOS_NOT_FOUND; break; }'), case2.index('by_id('))
        # the by-id gate sits right after the id lookup, and before the reference is taken
        self.assertLess(case2.index('s = by_id((uint32_t)lid);'), case2.index('iosl_may_lookup_id('))
        self.assertLess(case2.index('iosl_may_lookup_id('), case2.index('s->refs++; conn_ref(conn, s, 1);'))
        self.assertLess(case2.index('if (s && s->refs == UINT_MAX) s = NULL;'), case2.index('s->refs++; conn_ref(conn, s, 1);'))
        # one id lookup and one port lookup, and nothing hands s a surface again between the gate and the reference
        self.assertEqual(case2.count('by_id('), 1)
        self.assertEqual(case2.count('by_port('), 1)
        for a, b in (('iosl_may_lookup_id(', 'else if (MACH_PORT_VALID(mp)) s = by_port(mp);'),   # the rest of the id branch
                     ('if (MACH_PORT_VALID(mp)) mach_port_deallocate', 's->refs++; conn_ref(conn, s, 1);')):   # after every branch
            part = case2[case2.index(a):case2.index(b)]
            self.assertEqual(re.findall(r'\bs = (?!NULL\b)', part), [], 'only s = NULL may follow the gate: ' + a)
        # a port lookup has no gate: the send right is the capability, and only a holder can make one (method 14 >= 4)
        self.assertIn('else if (MACH_PORT_VALID(mp)) s = by_port(mp);', case2)
        # global only when the creator asked for it
        self.assertIn('if (s && CFDictionaryGetValue(props, CFSTR("IOSurfaceIsGlobal")) == kCFBooleanTrue) { s->global = 1; globals++; }', case2)
        self.assertEqual(src.count('s->global = 1'), 1)
        # a connection's references go only when it is gone
        self.assertIn('if (ev == XPC_ERROR_CONNECTION_INVALID) conn_gone(c);', src)
        self.assertEqual(src.count('conn_gone(c);'), 1)


if __name__ == '__main__':
    unittest.main()
