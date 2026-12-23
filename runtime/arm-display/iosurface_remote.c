/* lab 2 C75 (EXPERIMENT, token iosurfremote): com.apple.IOSurface.Remote, the simulator host's IOSurface server.
 *
 * The 23F77 simulator IOSurface.framework is a client: every IOSurfaceCreate / Lookup / LookupFromMachPort / CreateMachPort
 * goes to com.apple.IOSurface.Remote over XPC (xpc_connection_create_mach_service + enable_sim2host). On a Mac,
 * CoreSimulator serves it with real surfaces. Frostline served nothing, so every IOSurface-backed CVPixelBuffer failed
 * (lab 2 t23: CVPixelBufferCreate -6662, "IOSurface not available"). C66 (iosurfemu) switched the app to the framework's own
 * in-process client, whose surfaces cannot cross processes (CreateMachPort_Emulated returns 0, LookupFromMachPort_Emulated
 * NULL), so a frame the app decodes can never reach DisplayHost's render server.
 *
 * This server answers the remote protocol in DisplayHost. The surfaces themselves are made by the same framework's
 * exported in-process ("emulated") functions, so their layout (bytes per row, planes, alignment, the 0x48-byte surface
 * state and plane states the client copies) is exactly what the framework computes. Their memory (page-aligned
 * mach_vm_allocate) goes to each client as an xpc_shmem, so every process maps the same pages: the app's decoder writes a
 * frame, DisplayHost's render server reads it. A surface's identity across processes is a server-owned receive right
 * (CreateMachPort / LookupFromMachPort, and the XPC objects made from it); its server id finds it only for a process that
 * already holds it, for a global one (kIOSurfaceIsGlobal), or for DisplayHost itself (metal-16, iosurface_ledger.h).
 * References are counted per connection and dropped when the connection goes away.
 *
 * Protocol facts (MEASURED from the 23F77 framework's client, not copied code): request = dictionary with Method (uint64)
 * and usually SurfaceID; reply = ErrorCode (0 = ok) + SurfaceState (0x48 bytes) + method keys. Methods: 1 connect (reply
 * Limits, 40 bytes), 2 create / lookup by LookupID / by MachPort (reply MemoryObject shmem), 3 release, 4 lock, 5 unlock,
 * 6 plane state (PlaneIndex -> PlaneState), 7 bind accel, 8 needs bind accel, 9 set values (PropertiesDictionary),
 * 10 copy all values, 11/12 remove value / all, 13 set purgeable, 14 create mach port, 15/16 use count +/-, 17 is in use,
 * 18 copy data value bytes, 19 signal event, 20/21 set/get bulk attachments, 22/23 category use count +/-, 24/25 in use for
 * category / any other, 26 YCbCr matrix. Client struct offsets (both clients share them): +0x18 size, +0x20 base,
 * +0x30 surface state (0x48), +0x78 plane states (0x48 each), +0x54 plane count; +0x10 the use-count word (iosurface_ledger.h).
 * Pinned to the framework's sha256 below.
 *
 * metal-batch-15: use counts are kept per holding process (iosurface_ledger.h): only a holder may change or read them, a
 * process's counts leave the surface with its last reference, and the surface's creator may map a read-only page that says
 * whether anything else uses the surface, then send 15/16 without a reply (runtime/linux-ui-observer/iosurface_oneway.m,
 * on by default in the app; FROSTLINE_IOSURFACE_ONEWAY=0 there turns it off). LINUX_DISPLAY_IOSURFACE_ONEWAY=0 turns all
 * of it off: no pages, no one-way messages, and the counts change as before this change (no per-process floor, nothing
 * taken off at the last reference). */
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <xpc/xpc.h>
#include <mach/mach.h>
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "iosurface_ledger.h"   /* metal-batch-15: holders of each surface, their use counts, the page */
#include "../arm-genuine-ca/dh_image.h"   /* pinned call sites and islands in a cached image (own_install) */

typedef void *IOSClient;
static IOSClient (*em_create)(CFDictionaryRef);
static void (*em_retain)(IOSClient), (*em_release)(IOSClient);
static int (*em_lock)(IOSClient, uint32_t, uint32_t *), (*em_unlock)(IOSClient, uint32_t, uint32_t *);
static int (*em_set_value)(IOSClient, CFStringRef, CFTypeRef);
static CFDictionaryRef (*em_copy_all)(IOSClient);
static int (*em_remove_value)(IOSClient, CFStringRef);
static void (*em_use_inc)(IOSClient), (*em_use_dec)(IOSClient);
static int (*em_in_use)(IOSClient);
static void (*em_cat_inc)(IOSClient, uint32_t), (*em_cat_dec)(IOSClient, uint32_t);
static int (*em_cat_in_use)(IOSClient, uint32_t), (*em_cat_other)(IOSClient, uint32_t);
static void (*em_connect)(void);
static CFTypeRef (*ucb_unserialize)(const void *buf, size_t len, CFAllocatorRef alloc, CFOptionFlags opts, CFStringRef *errstr);   /* IOCFUnserializeBinary */
static void (*se_props)(xpc_object_t, const char *, CFTypeRef);

/* the framework's own key strings (exported IOSurfaceRemoteKey* globals), resolved at start */
static const char *K_Category;
static const char *K_ErrorCode;
static const char *K_IsInUse;
static const char *K_Limits;
static const char *K_LookupID;
static const char *K_MachPort;
static const char *K_MemoryObject;
static const char *K_Method;
static const char *K_NeedsBindAccelerator;
static const char *K_OldState;
static const char *K_Options;
static const char *K_PlaneIndex;
static const char *K_PlaneState;
static const char *K_PropertiesDictionary;
static const char *K_PropertyKey;
static const char *K_SurfaceID;
static const char *K_SurfaceState;
static const char *K_YCbCrMatrixIndex;
enum { ST_OFF = 0x30, ST_LEN = 0x48, PL_OFF = 0x78, PL_LEN = 0x48, PL_MAX = 20 };
#define IOS_UNSUPPORTED 0xe00002c7ULL
#define IOS_BAD_ARG 0xe00002c2ULL
#define IOS_NOT_FOUND 0xe00002f0ULL

struct surf { uint32_t id; IOSClient c; xpc_object_t shmem; mach_port_t port; unsigned refs; struct surf *next;
              struct iosl_holders holders;   /* metal-batch-15: per pid, its references (iosurface_ledger.h) */
              int creator;                   /* metal-batch-15: the pid whose method 2 made it (the page's owner) */
              int global; };                 /* metal-16: made with kIOSurfaceIsGlobal, so any process may look it up by id */
/* a peer connection's context: its references (id -> count) and its peer pid, read once */
struct conn { CFMutableDictionaryRef refs; int pid; struct iosl_flood flood; };
static struct surf *surfs;           /* server queue only */
static uint32_t next_id = 0x51000;   /* server ids: never 0 */
static dispatch_queue_t q;
static xpc_connection_t listener;
static unsigned long long served, created, refused_lookups, refused_calls, globals;   /* metal-16: access refusals */
static void lc_drop_if_unshared(uint32_t id);   /* lab 2 C83 */
static xpc_connection_t self_conn;
static int oneway_on = 1;   /* LINUX_DISPLAY_IOSURFACE_ONEWAY=0: no pages, no one-way messages (read at start) */
/* metal-batch-15 counters, one stderr line every 5 s while they move (iosurface_ledger.h; lab A/B and correctness) */
static struct { unsigned long long sync_use, sync_floor, cat_floor, sync_in_use, ow_applied, ow_floor, ow_refused, ow_flood, ow_dropped, pages, page_refused,
                others_on, self_on_paged, released_held, mismatch; } st;

#define LOG(...) do { static unsigned n_; if (n_++ < 64) fprintf(stderr, "linux-display iosurface-remote " __VA_ARGS__); } while (0)
/* refusals (metal-16): the first 16, each power of two of the count, and the first from a pid other than the last one
 * named, so one process's flood cannot hide another's; at most 64 lines a second and 4096 in all, then powers of two only */
static int refusal_log_ok(unsigned long long n, int pid) {
    static int last_pid; static uint64_t sec, lines, total;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC) / 1000000000ull;
    int pow2 = n <= 16 || !(n & (n - 1));
    if (now != sec) { sec = now; lines = 0; }
    if (!(pow2 || (pid != last_pid && total < 4096)) || lines >= 64) return 0;
    last_pid = pid; lines++; total++;
    return 1;
}
#define LOG_REFUSAL(n, pid, ...) do { if (refusal_log_ok((n), (pid))) fprintf(stderr, "linux-display iosurface-remote " __VA_ARGS__); } while (0)

static int peer_pid(xpc_connection_t c) {   /* marked unavailable in the iOS SDK headers; present in libxpc */
    static int (*f)(xpc_connection_t); if (!f) *(void **)&f = dlsym(RTLD_DEFAULT, "xpc_connection_get_pid");
    return f ? f(c) : -1;
}
static int conn_pid(xpc_connection_t c) {
    struct conn *cx = xpc_connection_get_context(c);
    if (cx && cx->pid <= 0) cx->pid = peer_pid(c);
    return cx ? cx->pid : -1;
}
static struct surf *by_id(uint32_t id) { for (struct surf *s = surfs; s; s = s->next) if (s->id == id) return s; return NULL; }
static struct surf *by_port(mach_port_t p) { for (struct surf *s = surfs; s; s = s->next) if (s->port && s->port == p) return s; return NULL; }
static uint32_t client_id(IOSClient c) { return *(uint32_t *)((char *)c + ST_OFF + 4); }

/* metal-batch-15: the use-count word, the holders' pages, and the one way a plain count changes */
enum { USE_OFF = 0x10 };
static uint64_t use_word(struct surf *s) { uint64_t w; memcpy(&w, (char *)s->c + USE_OFF, sizeof w); return w; }
static void pages_sync(struct surf *s) {
    if (!iosl_pages(&s->holders)) return;
    uint64_t w = use_word(s);
    if ((em_in_use(s->c) != 0) != (w != 0)) { st.mismatch++; LOG("page mismatch id=%#x word=%#llx\n", s->id, (unsigned long long)w); }
    iosl_pages_update(&s->holders, w);
    for (unsigned i = 0; i < s->holders.n; i++) if (s->holders.row[i].page && iosl_others(w, s->holders.row[i].applied)) st.others_on++;
}
static void page_retire(struct iosl_page *p, void *sh) {   /* readers see the row gone before its memory goes */
    iosl_page_dead(p);
    if (sh) xpc_release((xpc_object_t)sh);
    if (p) munmap(p, vm_page_size);
}
/* a pid's row went (its last reference): its counts leave the surface, its page dies */
static void row_gone(struct surf *s, const struct iosl_holder *g) {
    if (!g->pid) return;
    if (g->applied || g->cat0 || g->cat) st.released_held++;
    if (g->pid == s->creator) s->creator = 0;   /* its pid may be reused: no page for anyone from now on */
    for (uint32_t k = g->applied; k && (uint32_t)use_word(s); k--) em_use_dec(s->c);
    for (uint32_t k = g->cat0; k && (uint32_t)use_word(s); k--) em_cat_dec(s->c, 0);
    for (uint32_t k = g->cat; k && (use_word(s) >> 32); k--) em_cat_dec(s->c, 1);   /* any category != 0: the high half */
    page_retire(g->page, g->shmem);
    pages_sync(s);
}
/* +1/-1 on pid's category count (22/23): the ledger first, then the surface's own count the same way */
static int cat_change(struct surf *s, int pid, uint32_t category, int delta) {
    if (oneway_on && !iosl_cat_apply(&s->holders, pid, category, delta)) return 0;
    if (delta > 0) em_cat_inc(s->c, category); else em_cat_dec(s->c, category);
    pages_sync(s);
    return 1;
}
/* +1/-1 on pid's plain count, synchronous or one-way: the ledger first, then the surface's own count the same way */
static int use_change(struct surf *s, int pid, int delta) {
    if (!oneway_on) { if (delta > 0) em_use_inc(s->c); else em_use_dec(s->c); return 1; }   /* switched off: as before */
    if (!iosl_apply(&s->holders, pid, delta)) return 0;
    if (delta > 0) em_use_inc(s->c); else if ((uint32_t)use_word(s)) em_use_dec(s->c);
    if (pid == getpid() && iosl_pages(&s->holders)) st.self_on_paged++;
    pages_sync(s);
    return 1;
}
static void stats_tick(int now_too) {   /* now_too: print even within 5 s of the last line (a connection went) */
    static uint64_t last; static unsigned long long prev;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    unsigned long long sum = st.sync_use + st.sync_floor + st.cat_floor + st.sync_in_use + st.ow_applied + st.ow_floor + st.ow_refused + st.ow_flood + st.pages + st.page_refused + st.released_held + st.mismatch;
    if ((!now_too && now - last < 5000000000ull) || sum == prev) return;
    last = now; prev = sum;
    fprintf(stderr, "linux-display iosurface-remote use-counts oneway=%d sync_use=%llu sync_floor=%llu cat_floor=%llu sync_in_use=%llu ow_applied=%llu ow_floor=%llu "
            "ow_refused=%llu ow_flood=%llu ow_dropped=%llu pages=%llu page_refused=%llu others_on=%llu self_on_paged=%llu "
            "released_held=%llu mismatch=%llu\n", oneway_on, st.sync_use, st.sync_floor, st.cat_floor, st.sync_in_use, st.ow_applied, st.ow_floor, st.ow_refused,
            st.ow_flood, st.ow_dropped, st.pages, st.page_refused, st.others_on, st.self_on_paged, st.released_held, st.mismatch);
}

static void put_state(xpc_object_t r, struct surf *s) {
    xpc_dictionary_set_data(r, K_SurfaceState, (char *)s->c + ST_OFF, ST_LEN);
}

/* per-connection references (struct conn: id -> count), and the same change in the surface's row for the peer's pid */
static void conn_ref(xpc_connection_t c, struct surf *s, int delta) {
    struct conn *cx = xpc_connection_get_context(c);
    if (!cx) return;
    CFMutableDictionaryRef refs = cx->refs;
    struct iosl_holder gone;
    iosl_ref(&s->holders, conn_pid(c), delta, &gone);
    row_gone(s, &gone);
    const void *k = (const void *)(uintptr_t)s->id;
    intptr_t n = (intptr_t)CFDictionaryGetValue(refs, k) + delta;
    if (n > 0) CFDictionarySetValue(refs, k, (const void *)n); else CFDictionaryRemoveValue(refs, k);
}
static int conn_holds_ref(xpc_connection_t c, uint32_t id) {
    struct conn *cx = xpc_connection_get_context(c);
    return cx && (intptr_t)CFDictionaryGetValue(cx->refs, (const void *)(uintptr_t)id) > 0;
}
static void surf_unref(struct surf *s) {
    if (!s || !s->refs || --s->refs) return;
    for (struct surf **pp = &surfs; *pp; pp = &(*pp)->next) if (*pp == s) { *pp = s->next; break; }
    /* the server's own send right (method 14's MAKE_SEND) goes first, then the receive right: no dead name stays behind */
    if (s->port) { mach_port_deallocate(mach_task_self(), s->port); mach_port_mod_refs(mach_task_self(), s->port, MACH_PORT_RIGHT_RECEIVE, -1); }
    if (s->shmem) xpc_release(s->shmem);
    for (unsigned i = 0; i < s->holders.n; i++) page_retire(s->holders.row[i].page, s->holders.row[i].shmem);
    iosl_free(&s->holders);
    em_release(s->c);
    free(s);
}
static void conn_gone(xpc_connection_t c) {
    struct conn *cx = xpc_connection_get_context(c);
    if (!cx) return;
    int pid = conn_pid(c);
    CFMutableDictionaryRef refs = cx->refs;
    xpc_connection_set_context(c, NULL);
    free(cx);
    CFIndex n = CFDictionaryGetCount(refs);
    const void **ks = calloc((size_t)n + 1, sizeof(void *)), **vs = calloc((size_t)n + 1, sizeof(void *));
    if (ks && vs) {
        CFDictionaryGetKeysAndValues(refs, ks, vs);
        for (CFIndex i = 0; i < n; i++) { struct surf *s = by_id((uint32_t)(uintptr_t)ks[i]); if (s) { struct iosl_holder gone; iosl_ref(&s->holders, pid, -(long)(intptr_t)vs[i], &gone); row_gone(s, &gone); }
            for (intptr_t k = (intptr_t)vs[i]; s && k > 0; k--) surf_unref(s); }
        if (c != self_conn) for (CFIndex i = 0; i < n; i++) lc_drop_if_unshared((uint32_t)(uintptr_t)ks[i]);   /* lab 2 C83 */
    }
    free(ks); free(vs); CFRelease(refs);
    stats_tick(1);   /* metal-batch-15: a process that died with counts shows in released_held at once */
}

/* lab 2 C83: DisplayHost's own lookups, cached. The render server is in this process: every composite of an image-queue frame
 * (CAShmemImageQueueCopyImageInfo -> -[IOSurface initWithSurfaceID:]) did a synchronous XPC round trip to this server, mapped
 * the shmem, and released the surface again (a send, another map and unmap per queued image per render; about a third of the
 * render-path samples while video played, MEASURED lab 2 t33 perf). The first lookup of an id in DisplayHost goes the normal way;
 * its IOSurface object is then kept here and later lookups of the same id return it. The kept object holds a server reference,
 * so the id stays bound to the same surface (surf_new never reuses a live id). An entry is dropped as soon as no other process
 * holds the surface (a release or a connection going away below), and the release is done off the server queue. */
#include <pthread.h>
typedef void *ocid;
static ocid (*oc_retain)(ocid); static void (*oc_release)(ocid);
static ocid (*orig_init_with_id)(ocid, void *, uint32_t);
enum { LC_MAX = 64 };
static struct { uint32_t id; ocid obj; uint64_t used; } lc[LC_MAX];
static pthread_mutex_t lc_mu = PTHREAD_MUTEX_INITIALIZER;
static uint64_t lc_tick, lc_hits, lc_misses, lc_dropped;
static dispatch_queue_t lc_q;          /* releases of dropped entries (never the server queue) */

static ocid lc_init_with_id(ocid self, void *cmd, uint32_t sid) {
    ocid hit = NULL;
    pthread_mutex_lock(&lc_mu);
    for (int i = 0; i < LC_MAX; i++) if (lc[i].obj && lc[i].id == sid) { hit = oc_retain(lc[i].obj); lc[i].used = ++lc_tick; lc_hits++; break; }
    if (!hit) lc_misses++;
    uint64_t total = lc_hits + lc_misses;
    pthread_mutex_unlock(&lc_mu);
    static uint64_t last_ns; uint64_t now_ns = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    if (total == 1 || now_ns - last_ns > 5000000000ull) { last_ns = now_ns; fprintf(stderr, "linux-display iosurface-remote lookup-cache hits=%llu misses=%llu dropped=%llu\n",
        (unsigned long long)lc_hits, (unsigned long long)lc_misses, (unsigned long long)lc_dropped); }
    if (hit) { oc_release(self); return hit; }   /* the framework releases an unused instance the same way when a lookup fails */
    ocid r = orig_init_with_id(self, cmd, sid);
    if (!r || !sid) return r;
    ocid evict = NULL;
    pthread_mutex_lock(&lc_mu);
    int slot = -1, lru = 0;
    for (int i = 0; i < LC_MAX; i++) { if (lc[i].obj && lc[i].id == sid) { slot = -2; break; } if (!lc[i].obj && slot < 0) slot = i; if (lc[i].used < lc[lru].used) lru = i; }
    if (slot != -2) {
        if (slot < 0) { slot = lru; evict = lc[slot].obj; }
        lc[slot].id = sid; lc[slot].obj = oc_retain(r); lc[slot].used = ++lc_tick;
    }
    pthread_mutex_unlock(&lc_mu);
    if (evict) oc_release(evict);
    /* SEC-2319 F1: a release that the server ran after it answered this lookup and before the insert above found no entry
     * to drop, and nothing names the surface again. Check once more on the server queue, behind that release. A surface that
     * only this process holds is not kept. */
    if (slot != -2 && q) dispatch_async(q, ^{ lc_drop_if_unshared(sid); });
    return r;
}

/* metal-batch-5: layer contents. CoreAnimation sends an IOSurface set as layer contents as a mach port, and the render server
 * looks it up with IOSurfaceLookupFromMachPort (-[IOSurface initWithMachPort:]) on every commit, then releases it: a lookup
 * XPC plus a map and an unmap of the whole surface per frame (MEASURED, Indium presenting through IOSurfaces at 3x: 786
 * mmaps and 788 munmaps over 1 MB in DisplayHost in 10 s). In this process the send right has the server's receive-right
 * name, so the port names its surface here; the lookup then goes through the id cache above. */
static ocid (*orig_init_with_port)(ocid, void *, mach_port_t);
static void *sel_init_with_id;
static uint64_t pc_hits, pc_misses;
static ocid lc_init_with_port(ocid self, void *cmd, mach_port_t port) {
    __block uint32_t sid = 0;
    if (MACH_PORT_VALID(port) && q) dispatch_sync(q, ^{ struct surf *s = by_port(port); if (s) sid = s->id; });
    pthread_mutex_lock(&lc_mu); if (sid) pc_hits++; else pc_misses++; uint64_t h = pc_hits, mi = pc_misses; pthread_mutex_unlock(&lc_mu);
    static uint64_t last_ns; uint64_t now_ns = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    if (h + mi == 1 || now_ns - last_ns > 5000000000ull) { last_ns = now_ns; fprintf(stderr, "linux-display iosurface-remote port-lookups by-id=%llu other=%llu\n", (unsigned long long)h, (unsigned long long)mi); }
    return sid ? lc_init_with_id(self, sel_init_with_id, sid) : orig_init_with_port(self, cmd, port);
}

/* server queue: drop the cache entry of a surface no other process holds any more */
static void lc_drop_if_unshared(uint32_t id) {
    struct surf *s = by_id(id);
    intptr_t mine = 0;
    if (self_conn) { struct conn *cx = xpc_connection_get_context(self_conn); CFMutableDictionaryRef refs = cx ? cx->refs : NULL; if (refs) mine = (intptr_t)CFDictionaryGetValue(refs, (const void *)(uintptr_t)id); }
    if (s && (intptr_t)s->refs > mine) return;
    ocid drop = NULL;
    pthread_mutex_lock(&lc_mu);
    for (int i = 0; i < LC_MAX; i++) if (lc[i].obj && lc[i].id == id) { drop = lc[i].obj; lc[i].obj = NULL; lc_dropped++; break; }
    pthread_mutex_unlock(&lc_mu);
    if (drop) dispatch_async(lc_q, ^{ oc_release(drop); });
}

static void lc_install(void) {
    if (getenv("FROSTLINE_IOSURFACE_LOOKUP_CACHE") && !strcmp(getenv("FROSTLINE_IOSURFACE_LOOKUP_CACHE"), "0")) { LOG("lookup-cache off\n"); return; }
    void *(*get_class)(const char *) = dlsym(RTLD_DEFAULT, "objc_getClass");
    void *(*reg)(const char *) = dlsym(RTLD_DEFAULT, "sel_registerName");
    void *(*inst)(void *, void *) = dlsym(RTLD_DEFAULT, "class_getInstanceMethod");
    void *(*set_imp)(void *, void *) = dlsym(RTLD_DEFAULT, "method_setImplementation");
    *(void **)&oc_retain = dlsym(RTLD_DEFAULT, "objc_retain"); *(void **)&oc_release = dlsym(RTLD_DEFAULT, "objc_release");
    void *cls = get_class ? get_class("IOSurface") : NULL;
    void *m = cls && reg && inst ? inst(cls, reg("initWithSurfaceID:")) : NULL;
    if (!m || !set_imp || !oc_retain || !oc_release) { LOG("lookup-cache unavailable class=%d method=%d\n", cls != NULL, m != NULL); return; }
    lc_q = dispatch_queue_create("frostline.iosurface-lookup-cache", DISPATCH_QUEUE_SERIAL);
    *(void **)&orig_init_with_id = set_imp(m, (void *)lc_init_with_id);
    sel_init_with_id = reg("initWithSurfaceID:");
    void *mp = inst(cls, reg("initWithMachPort:"));
    if (mp) *(void **)&orig_init_with_port = set_imp(mp, (void *)lc_init_with_port);
    LOG("lookup-cache on (-[IOSurface initWithSurfaceID:]%s in this process)\n", mp ? " and initWithMachPort:" : "");
}

static struct surf *surf_new(CFDictionaryRef props) {
    IOSClient c = em_create(props);
    if (!c) return NULL;
    struct surf *s = calloc(1, sizeof(*s));
    if (!s) { em_release(c); return NULL; }
    s->c = c; s->id = client_id(c);
    if (!s->id || by_id(s->id)) { s->id = next_id++; *(uint32_t *)((char *)c + ST_OFF + 4) = s->id; }
    size_t size = *(size_t *)((char *)c + 0x18); void *base = *(void **)((char *)c + 0x20);
    s->shmem = base && size ? xpc_shmem_create(base, size) : NULL;
    s->next = surfs; surfs = s; created++;
    return s;
}

/* The emulated IOSurface create trusts the properties a guest sends and will abort DisplayHost, overrun its
 * client struct, or place a surface's rows/planes outside the allocation (which the render server then reads in this
 * process). One DisplayHost serves one device, so we validate the dictionary before em_create and refuse a bad one with
 * IOS_BAD_ARG. Sizes are summed in 64 bits and bounded by the allocation; the unit cases and a reference-model fuzz are in
 * tests/test_iosurface_server.py, and a lab probe pins the result against the real framework. */
enum { GC_COMP_MAX = 4, GC_ALLOC_MAX = 1u << 30, GC_DIM_MAX = 1u << 28 };   /* 4 components an array; 1 GiB a surface; 2^28 a single dimension. a product of guest inputs can wrap the framework's 32-bit arithmetic, and the cause is always a huge input: every dimension is refused over GC_DIM_MAX (a one-row buffer surface can still be many-million wide) before the framework sums or multiplies it, so no 32-bit sum of dimensions reaches 2^32. The products the framework then forms -- a stride, a plane size, an offset -- can still reach about 2^56 under these caps, and each is recomputed and refused over GC_ALLOC_MAX in 64 bits after it is formed, so none wraps. A guest-given size or offset is refused over GC_ALLOC_MAX as read. The pixel format is a four-character code and stays exempt. */

static int gc_num(CFTypeRef v, long long *out) {   /* a value the way the framework reads it (uns*Value on an NSNumber/boolean): 1 ok, 0 absent, -1 not a number */
    if (!v) return 0;
    CFTypeID t = CFGetTypeID(v);
    if (t == CFBooleanGetTypeID()) { *out = (v == kCFBooleanTrue); return 1; }
    if (t == CFNumberGetTypeID()) { long long n = 0; if (!CFNumberGetValue((CFNumberRef)v, kCFNumberSInt64Type, &n)) return -1; *out = n; return 1; }
    return -1;
}
/* a uint32 property: 0 absent, 1 present (*out set, in 0..INT32_MAX, the framework's advertised per-field maximum), -1 present but not a number in range */
static int gc_u32(CFDictionaryRef d, const char *key, uint32_t *out, int *present) {
    CFStringRef k = CFStringCreateWithCString(NULL, key, kCFStringEncodingUTF8);
    CFTypeRef v = k ? CFDictionaryGetValue(d, k) : NULL; if (k) CFRelease(k);
    if (present) *present = v != NULL;
    long long n = 0; int r = gc_num(v, &n);
    if (r <= 0) return r;
    if (n < 0 || n > 0x7fffffff) return -1;
    if (out) *out = (uint32_t)n;
    return 1;
}
/* sizes in 64 bits: every input is at most INT32_MAX, so a product of two cannot wrap; a row is already one (width by element bytes),
 * so a row or a stride over GC_ALLOC_MAX is refused before it is multiplied by the height. The framework computes in 32 bits; a
 * dictionary whose true size does not fit there is far over GC_ALLOC_MAX and refused, so the two never disagree on a created one. */
static uint64_t gc_round64(uint64_t x) { return (x + 63u) & ~63ull; }
static uint64_t gc_cdiv(uint64_t a, uint64_t b) { return (a + b - 1) / b; }   /* b >= 1: an element size of 0 is refused before */

/* the five per-component arrays of a dict: each, if present, a CFArray of at most GC_COMP_MAX numbers, all the same length
 * (the framework writes one byte per element into a 4-byte field and asserts the counts are equal) */
static int gc_components_ok(CFDictionaryRef d) {
    static const char *keys[] = { "IOSurfacePlaneComponentBitDepths", "IOSurfacePlaneComponentBitOffsets",
        "IOSurfacePlaneComponentNames", "IOSurfacePlaneComponentTypes", "IOSurfacePlaneComponentRanges" };
    long count = -1;
    for (unsigned i = 0; i < 5; i++) {
        CFStringRef k = CFStringCreateWithCString(NULL, keys[i], kCFStringEncodingUTF8);
        CFTypeRef v = k ? CFDictionaryGetValue(d, k) : NULL; if (k) CFRelease(k);
        if (!v) continue;
        if (CFGetTypeID(v) != CFArrayGetTypeID()) return 0;
        long n = CFArrayGetCount((CFArrayRef)v);
        if (n > GC_COMP_MAX) return 0;
        if (count < 0) count = n; else if (n != count) return 0;
        for (long j = 0; j < n; j++) { long long x; if (gc_num(CFArrayGetValueAtIndex((CFArrayRef)v, j), &x) <= 0) return 0; }
    }
    return 1;
}

/* one plane as the framework will hold it, and its state's address offset (off) apart from the base its size sum uses */
struct gc_pl { uint64_t w, h, bpe, ew, bpr, size, off, base; };
static int gc_fits(uint64_t off, uint64_t rows, uint64_t bpr, uint64_t row, uint64_t alloc) {   /* rows*bpr from off, the last row `row` bytes */
    return !rows || off + (rows - 1) * bpr + row <= alloc;
}
/* one plane dictionary (or, with no plane list, the surface's own dictionary: the framework reads the same keys from it).
 * prev: the plane before it, NULL for the first. 0 ok, -1 refuse. */
static int gc_plane(CFDictionaryRef d, const struct gc_pl *prev, struct gc_pl *o) {
    if (!gc_components_ok(d)) return -1;
    uint32_t w = 0, h = 0, eR = 0, eB = 0, eL = 0, eT = 0, ew = 1, eh = 1, bpr = 0, size = 0, off = 0, base = 0, bpe = 1, bits = 0;
    int hasBPR = 0, hasSize = 0, hasOff = 0, hasBase = 0, hasBPE = 0, hasBits = 0;
    struct { const char *k; uint32_t *v; int *p; } f[] = {
        {"IOSurfacePlaneWidth", &w, 0}, {"IOSurfacePlaneHeight", &h, 0},
        {"IOSurfacePlaneExtendedPixelsOnRight", &eR, 0}, {"IOSurfacePlaneExtendedPixelsOnBottom", &eB, 0},
        {"IOSurfacePlaneExtendedPixelsOnLeft", &eL, 0}, {"IOSurfacePlaneExtendedPixelsOnTop", &eT, 0},
        {"IOSurfacePlaneElementWidth", &ew, 0}, {"IOSurfacePlaneElementHeight", &eh, 0},
        {"IOSurfacePlaneBytesPerRow", &bpr, &hasBPR}, {"IOSurfacePlaneSize", &size, &hasSize},
        {"IOSurfacePlaneOffset", &off, &hasOff}, {"IOSurfacePlaneBase", &base, &hasBase},
        {"IOSurfacePlaneBytesPerElement", &bpe, &hasBPE}, {"IOSurfacePlaneBitsPerElement", &bits, &hasBits} };
    for (unsigned i = 0; i < sizeof f / sizeof *f; i++) { int p; if (gc_u32(d, f[i].k, f[i].v, &p) < 0) return -1; if (f[i].p) *f[i].p = p; }
    /* the framework keeps element sizes in 8 bits and bytes (or bits) an element in 16: a value that would be cut is refused.
     * An element size of 128 to 255 sent as a floating-point number is clamped to 127 when CoreFoundation narrows it to 8 bits,
     * so the framework would read 127 where this check read the raw value; capping ew and eh at 127 keeps the two in step. */
    if (ew < 1 || ew > 127 || eh < 1 || eh > 127 || bpe > 0xffff || bits > 0xffff) return -1;
    if (w > GC_DIM_MAX || h > GC_DIM_MAX || eR > GC_DIM_MAX || eB > GC_DIM_MAX || eL > GC_DIM_MAX || eT > GC_DIM_MAX) return -1;   /* refuse a huge dimension before any sum */
    if (!hasBPE && hasBits) bpe = bits >> 3;
    *o = (struct gc_pl){ .w = w, .h = h, .bpe = bpe, .ew = ew };
    o->bpr = hasBPR ? bpr : gc_round64((gc_cdiv((uint64_t)w + eR, ew) + gc_cdiv(eL, ew)) * bpe);
    o->size = hasSize ? size : o->bpr * ((uint64_t)h + eB);
    o->off = hasOff ? off : prev ? gc_round64(prev->base + prev->size) : 0;
    o->base = hasBase ? base : o->off;
    return o->bpr > GC_ALLOC_MAX || o->size > GC_ALLOC_MAX || o->off > GC_ALLOC_MAX || o->base > GC_ALLOC_MAX ? -1 : 0;
}

static uint64_t guest_create_check(CFDictionaryRef props, int from_self) {
    if (!from_self) {   /* a guest-set base / address range makes the framework share DisplayHost memory it names, not a fresh allocation */
        static const char *addr[] = { "IOSurfaceAddress", "IOSurfaceAddressRanges", "IOSurfaceAddressOffset", "IOSurfaceDirection" };
        for (unsigned i = 0; i < 4; i++) { CFStringRef k = CFStringCreateWithCString(NULL, addr[i], kCFStringEncodingUTF8);
            int has = k && CFDictionaryGetValue(props, k); if (k) CFRelease(k); if (has) return IOS_BAD_ARG; }
    }
    uint32_t W = 0, H = 0, BPE = 1, EW = 1, EH = 1, off = 0, fmt = 0, givenBPR = 0, alloc = 0;
    struct { const char *k; uint32_t *v; } nums[] = {
        {"IOSurfaceWidth", &W}, {"IOSurfaceHeight", &H}, {"IOSurfaceBytesPerElement", &BPE}, {"IOSurfaceElementWidth", &EW},
        {"IOSurfaceElementHeight", &EH}, {"IOSurfaceOffset", &off}, {"IOSurfacePixelFormat", &fmt}, {"IOSurfaceCacheMode", 0},
        {"IOSurfaceSubsampling", 0}, {"IOSurfaceYCbCrMatrix", 0}, {"IOSurfacePixelSizeCastingAllowed", 0},
        {"IsDisplayable", 0}, {"IOSurfaceIsGlobal", 0} };
    for (unsigned i = 0; i < sizeof nums / sizeof *nums; i++) { int p; uint32_t t = 0; if (gc_u32(props, nums[i].k, &t, &p) < 0) return IOS_BAD_ARG; if (p && nums[i].v) *nums[i].v = t; }
    int hasBPR = 0, hasAlloc = 0;
    if (gc_u32(props, "IOSurfaceBytesPerRow", &givenBPR, &hasBPR) < 0) return IOS_BAD_ARG;
    if (gc_u32(props, "IOSurfaceAllocSize", &alloc, &hasAlloc) < 0) return IOS_BAD_ARG;
    if (EW < 1) return IOS_BAD_ARG;
    if (W > GC_DIM_MAX || H > GC_DIM_MAX || EW > GC_DIM_MAX || EH > GC_DIM_MAX || BPE > GC_DIM_MAX) return IOS_BAD_ARG;   /* dimensions before any sum */
    if (off > GC_ALLOC_MAX || (hasAlloc && alloc > GC_ALLOC_MAX)) return IOS_BAD_ARG;                                     /* guest offset / alloc size */
    uint64_t row = BPE * gc_cdiv(W, EW), BPR = hasBPR ? givenBPR : gc_round64(row);
    if (row > GC_ALLOC_MAX || BPR > GC_ALLOC_MAX) return IOS_BAD_ARG;

    struct gc_pl pl[PL_MAX]; long n = 0;
    CFStringRef pik = CFStringCreateWithCString(NULL, "IOSurfacePlaneInfo", kCFStringEncodingUTF8);
    CFTypeRef pi = pik ? CFDictionaryGetValue(props, pik) : NULL; if (pik) CFRelease(pik);
    if (pi) {
        if (CFGetTypeID(pi) != CFArrayGetTypeID()) return IOS_BAD_ARG;
        n = CFArrayGetCount((CFArrayRef)pi);
        if (n < 1 || n > PL_MAX) return IOS_BAD_ARG;   /* 32 or more aborts; more than the struct holds (PL_MAX) overruns it */
        for (long i = 0; i < n; i++) {
            CFTypeRef pd = CFArrayGetValueAtIndex((CFArrayRef)pi, i);
            if (!pd || CFGetTypeID(pd) != CFDictionaryGetTypeID()) return IOS_BAD_ARG;
            if (gc_plane((CFDictionaryRef)pd, i ? &pl[i - 1] : NULL, &pl[i])) return IOS_BAD_ARG;
        }
    } else if (gc_plane(props, NULL, &pl[0])) return IOS_BAD_ARG;   /* the framework parses the plane keys here too */

    /* what the framework asserts: an allocation, and one that holds requiredSize, whether the guest gave the size or not */
    uint64_t required = n ? pl[n - 1].base + pl[n - 1].size : H ? (H - 1) * BPR + off + row : off + row;
    uint64_t have = hasAlloc ? alloc : gc_round64(n ? required : H * BPR + off);
    if (!n && !H && BPR) return IOS_BAD_ARG;   /* the framework's (H - 1) * BPR wraps */
    if (!have || have < required || have > GC_ALLOC_MAX) return IOS_BAD_ARG;
    /* what it does not check: that the rows its accessors name lie inside the allocation. The render server reads them in this
     * process by top-level width/height and by plane offset/bytes per row, without looking at the allocation size. */
    uint64_t px = fmt == 'BGRA' || fmt == 'RGBA' || fmt == 'l10r' || fmt == 'w30r' ? 4 : fmt == 'RGhA' ? 8 : fmt == 'L555' || fmt == 'L565' ? 2 : fmt == 'L008';   /* it reads or draws these by the format, whatever BytesPerElement says */
    if (!gc_fits(off, H, BPR, row > px * W ? row : px * W, have)) return IOS_BAD_ARG;
    /* with no plane list, or one plane, it samples a row in the texel format its client names (up to 16 bytes), checked only against
     * the stride (the plane's, for one plane): so the last row must hold a whole stride too, and one plane must be as wide as the surface. */
    if (n < 2 && H && (!gc_fits(off, H, BPR, n ? pl[0].bpr : BPR, have) || (n && (W > pl[0].w || !gc_fits(pl[0].off, H, pl[0].bpr, pl[0].bpr, have))))) return IOS_BAD_ARG;
    for (long i = 0; i < n; i++) if (pl[i].base + pl[i].size > have || !gc_fits(pl[i].off, pl[i].h, pl[i].bpr, pl[i].bpe * gc_cdiv(pl[i].w, pl[i].ew), have)) return IOS_BAD_ARG;
    if ((fmt | 0x10) == 0x34323076 && n >= 2 &&   /* 420v / 420f: both planes are read by the surface's own width and height */
        (!gc_fits(pl[0].off, H, pl[0].bpr, W, have) || !gc_fits(pl[1].off, gc_cdiv(H, 2), pl[1].bpr, 2 * gc_cdiv(W, 2), have))) return IOS_BAD_ARG;
    /* with two or more it takes one format a client can name for any surface: 'b3a8', color then alpha, if the strides hold 4 and 1 bytes a
     * pixel. A hit test reads 5 bytes a pixel of the first plane and 1 of the second, by the surface's own size. The memory is whole pages. */
    uint64_t mapped = (have + 4095) & ~4095ull;
    if (n >= 2 && H && pl[0].bpr >= 4 * pl[0].w && pl[1].bpr >= pl[1].w &&
        (!gc_fits(pl[0].off, H, pl[0].bpr, 5 * (uint64_t)W, mapped) || !gc_fits(pl[1].off, H, pl[1].bpr, W, mapped))) return IOS_BAD_ARG;
    if (fmt == 'b3a8' && H && n < 2) return IOS_BAD_ARG;   /* its alpha plane is missing */
    return 0;
}

/* metal-batch-15: the holder's read-only page of s, made on the first ask; NULL (and why) when it cannot have one */
static xpc_object_t page_for(xpc_connection_t conn, struct surf *s, const char **why) {
    struct iosl_holder *row = iosl_find(&s->holders, conn_pid(conn));
    if ((*why = iosl_page_refusal(oneway_on, row, conn_pid(conn), s->creator, iosl_pages(&s->holders)))) return NULL;
    if (row->page) return (xpc_object_t)row->shmem;
    static xpc_object_t (*ro)(void *, size_t);   /* libxpc's read-only shmem: the receiver maps it without write */
    if (!ro) *(void **)&ro = dlsym(RTLD_DEFAULT, "xpc_shmem_create_readonly");
    if (!ro) { *why = "no read-only shmem"; return NULL; }
    /* a shared mapping of its own: darlingserver exports a read-only entry as live pages only for a whole mapping or shared
     * memory (Darling D105); a one-page private allocation can merge with its neighbours and would reach the app as a copy */
    struct iosl_page *p = mmap(NULL, vm_page_size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANON, -1, 0);
    if (p == MAP_FAILED) { *why = "allocate"; return NULL; }
    iosl_page_init(p, s->id, iosl_others(use_word(s), row->applied));
    xpc_object_t sh = ro(p, vm_page_size);
    if (!sh) { munmap(p, vm_page_size); *why = "shmem"; return NULL; }
    row->page = p; row->shmem = sh;
    return sh;
}

/* A guest's serialized properties. The framework's own wrapper aborts on a blob that does not parse, so the bytes go to
 * IOCFUnserializeBinary here, with no error slot. That parser, and CFRelease, CFEqual and the serializer after it, recurse by the
 * nesting the guest chose and follow its back references, on a 512 KiB stack: gc_blob_ok walks the words first and refuses a
 * top collection with no end bit (the parser would use a NULL parent), a set (filling one compares its members), a reference to a
 * collection that is still open (a cycle: endless to compare, never freed), more than GC_PROPS_DEPTH levels, references included,
 * a collection whose entries are not as many as it says (the parser takes that number as a capacity), and shared entries that
 * written out in full are more than a message can hold (30 arrays, each the one before twice, are 2^30 entries to compare or print). */
enum { GC_PROPS_MAX = 256u * 1024, GC_PROPS_DEPTH = 32, GC_OPEN = 0xff };   /* a real create dictionary is a few hundred bytes, three levels */
static int gc_blob_ok(const uint32_t *w, size_t n) {
    static uint8_t height[GC_PROPS_MAX / 4];   /* per object, levels below and with it; server queue only */
    static uint32_t size[GC_PROPS_MAX / 4];    /* per object, its entries with every reference written out; while it is open, `seen` at its start */
    uint32_t open[GC_PROPS_DEPTH + 1], left[GC_PROPS_DEPTH + 1] = {0}; int below[GC_PROPS_DEPTH + 1] = {0}, stack[GC_PROPS_DEPTH + 1], cur = 0, sp = 0;
    uint32_t objs = 0, seen = 0;
    if (n < 2 || n > GC_PROPS_MAX / 4 || w[0] != 0xd3) return 0;   /* the plain binary signature, the only one this framework writes */
    for (size_t i = 1; i < n; ) {
        uint32_t k = w[i++], len = k & 0xffffff, coll = 0, h = 0; int end = k >> 31;
        switch ((k >> 24) & 0x7f) {
        case 1: case 2: coll = 1; h = 1; break;                  /* dictionary, array */
        case 4: i += 2; break;                                   /* number */
        case 8: case 9: case 10: i += (len + 3) / 4; break;      /* symbol, string, data */
        case 11: break;                                          /* boolean */
        case 12: if (len >= objs) return 0; h = height[len]; break;   /* reference; an open collection (GC_OPEN) fails the cap below */
        default: return 0;                                       /* a set, or unknown */
        }
        if (i > n || cur + (int)h > GC_PROPS_DEPTH) return 0;
        if (cur && !left[cur]--) return 0;                       /* more entries than the collection declares */
        if (((k >> 24) & 0x7f) == 12) seen += size[len];
        else { size[objs] = coll && len ? seen : 1; seen++; height[objs++] = coll && len ? GC_OPEN : (uint8_t)h; }
        if (seen > GC_PROPS_MAX / 4) return 0;                   /* shared entries that double at each level */
        if ((int)h > below[cur]) below[cur] = (int)h;
        if (coll && len) {
            if (!end) { if (!cur) return 0; stack[sp++] = cur; }
            open[++cur] = objs - 1; below[cur] = 0; left[cur] = ((k >> 24) & 0x7f) == 1 ? 2 * len : len;
        } else if (end) {
            for (int to = sp ? stack[--sp] : 0; cur > to; cur--) {
                if (left[cur]) return 0;                         /* fewer entries than declared */
                int up = below[cur] + 1; height[open[cur]] = (uint8_t)up; size[open[cur]] = seen - size[open[cur]];
                if (up > below[cur - 1]) below[cur - 1] = up;
            }
            if (!cur) return 1;   /* the parser stops here too */
        } else if (!cur) return 0;
    }
    return 0;
}
static CFTypeRef de_props_safe(xpc_object_t m, const char *key) {
    size_t len = 0;
    const void *data = xpc_dictionary_get_data(m, key, &len);
    if (!data || len == 0) return NULL;   /* absent or empty: a method-alone lookup (null port), not a create; the caller answers it, as it did before this check */
    if (len > GC_PROPS_MAX || !ucb_unserialize) {   /* present but over the cap, or no validator: one rate-limited line */
        LOG("properties blob refused len=%zu cap=%u\n", len, (unsigned)GC_PROPS_MAX);
        return NULL;
    }
    uint32_t *own = malloc(len + 3);   /* aligned, and the bytes checked are the bytes parsed */
    if (!own) return NULL;
    memcpy(own, data, len);
    CFTypeRef o = gc_blob_ok(own, len / 4) ? ucb_unserialize(own, len, NULL, 0, NULL) : NULL;
    free(own);
    if (!o) { LOG("properties blob unparsed len=%zu\n", len); return NULL; }
    return o;
}

static uint64_t method_of(xpc_object_t m) {
    uint64_t method = xpc_dictionary_get_uint64(m, K_Method);
    return method ? method : (uint64_t)xpc_dictionary_get_int64(m, K_Method);   /* the common request builder stores it as int64 */
}

/* metal-batch-15: a message without a reply. Only 15/16 from a holder are applied; anything else is dropped, as before. */
static void handle_oneway(xpc_connection_t conn, xpc_object_t m) {
    uint64_t method = method_of(m);
    struct conn *cx = xpc_connection_get_context(conn);
    if (!oneway_on || !iosl_oneway_method(method) || !cx) { st.ow_dropped++; return; }
    if (!iosl_flood_ok(&cx->flood, clock_gettime_nsec_np(CLOCK_MONOTONIC))) {
        if (!st.ow_flood++ || !(st.ow_flood & (st.ow_flood - 1))) LOG("one-way flood dropped=%llu pid=%d\n", st.ow_flood, conn_pid(conn));
        return;
    }
    struct surf *s = by_id((uint32_t)xpc_dictionary_get_uint64(m, K_SurfaceID));
    int pid = conn_pid(conn);
    if (!s || !iosl_holds(&s->holders, pid)) { st.ow_refused++; return; }
    if (use_change(s, pid, method == 15 ? 1 : -1)) st.ow_applied++; else st.ow_floor++;
}

static void answer(xpc_connection_t conn, xpc_object_t m, xpc_object_t r) {   /* server queue: conn's request m into its reply r */
    uint64_t method = method_of(m);
    uint64_t err = 0;
    struct surf *s = method > 2 ? by_id((uint32_t)xpc_dictionary_get_uint64(m, K_SurfaceID)) : NULL;
    served++;
    if (method > 2 && !s && method != 3) { err = IOS_NOT_FOUND; goto out; }
    /* metal-16: every method that names a surface (4 and up) only for a process that holds it; anyone else gets the
     * unknown-id answer and no state (metal-batch-15 did this for the use counts only) */
    if (s && iosl_holder_method(method) && !iosl_holds(&s->holders, conn_pid(conn))) {
        refused_calls++; LOG_REFUSAL(refused_calls, conn_pid(conn), "call refused method=%llu id=%#x pid=%d n=%llu (not a holder)\n", (unsigned long long)method, s->id, conn_pid(conn), refused_calls);
        err = IOS_NOT_FOUND; s = NULL; goto out;
    }
    switch (method) {
    case 0: case 1: {   /* connect (its request arrives without a Method this server reads: MEASURED t27): the in-process client's own limits (cache-line alignment masks, 0x7fffffff maxima, no client memory) */
        uint32_t lim[10] = {0};
        int line = 0; size_t sz = sizeof(line);
        extern int sysctlbyname(const char *, void *, size_t *, void *, size_t);
        uint32_t mask = !sysctlbyname("hw.cachelinesize", &line, &sz, NULL, 0) && line > 0 ? (uint32_t)line - 1 : 0x1f;
        lim[1] = lim[2] = mask; lim[3] = lim[4] = lim[5] = 0x7fffffff;
        xpc_dictionary_set_data(r, K_Limits, lim, sizeof(lim));
        break; }
    case 2: {   /* create, or look up by id / mach port */
        /* a connection without its context (accept ran out of memory) could never give a reference back: it gets none
         * */
        if (!xpc_connection_get_context(conn)) { err = IOS_NOT_FOUND; break; }
        uint64_t lid = xpc_dictionary_get_uint64(m, K_LookupID);
        if (!lid) lid = (uint64_t)xpc_dictionary_get_int64(m, K_LookupID);
        mach_port_t mp = xpc_dictionary_copy_mach_send(m, K_MachPort);
        if (lid) { s = by_id((uint32_t)lid);   /* lab 2 C83 (diagnostic): lookup counts by own/other process, every 5 s */
            static uint64_t own, other, last; uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
            if (peer_pid(conn) == getpid()) own++; else other++;   /* refused lookups included */
            /* metal-16: by id only for a holder, a global surface, or DisplayHost itself (iosurface_ledger.h); anyone else
             * gets the unknown-id answer, so ids are no longer a way into another process's surfaces */
            if (s && !iosl_may_lookup_id(&s->holders, conn_pid(conn), s->global, conn_pid(conn) == getpid())) {
                refused_lookups++; LOG_REFUSAL(refused_lookups, conn_pid(conn), "lookup refused id=%#x pid=%d n=%llu (not a holder, not global)\n", s->id, conn_pid(conn), refused_lookups); s = NULL; }
            if (now - last > 5000000000ull) { last = now; fprintf(stderr, "linux-display iosurface-remote lookups own=%llu other=%llu refused=%llu calls-refused=%llu global=%llu\n",
                (unsigned long long)own, (unsigned long long)other, (unsigned long long)refused_lookups, (unsigned long long)refused_calls, (unsigned long long)globals); } }
        else if (MACH_PORT_VALID(mp)) s = by_port(mp);
        else {
            CFTypeRef props = de_props_safe(m, K_PropertiesDictionary);
            if (props && CFGetTypeID(props) == CFDictionaryGetTypeID()) {
                uint64_t cerr = guest_create_check((CFDictionaryRef)props, peer_pid(conn) == getpid());
                if (cerr) { err = cerr; refused_calls++; LOG_REFUSAL(refused_calls, conn_pid(conn), "create refused pid=%d n=%llu (bad properties)\n", conn_pid(conn), refused_calls); }
                else {
                    s = surf_new(props);
                    if (s) s->creator = conn_pid(conn);
                    if (s && CFDictionaryGetValue(props, CFSTR("IOSurfaceIsGlobal")) == kCFBooleanTrue) { s->global = 1; globals++; }
                }
            }
            else {
                err = IOS_NOT_FOUND;   /* LookupFromMachPort with a null port: the client sends Method alone */
                { static unsigned bd; if (bd++ < 4) { char *d = xpc_copy_description(m); fprintf(stderr, "linux-display iosurface-remote create-refused %.600s\n", d ? d : "?"); free(d); } }
            }
            if (props) CFRelease(props);
            if (s) LOG("create id=%#x size=%zu planes=%u pid=%d\n", s->id, *(size_t *)((char *)s->c + 0x18),
                       *(uint32_t *)((char *)s->c + 0x54), peer_pid(conn));
        }
        if (MACH_PORT_VALID(mp)) mach_port_deallocate(mach_task_self(), mp);
        if (s && s->refs == UINT_MAX) s = NULL;   /* the count would wrap */
        if (!s || !s->shmem) { if (!err) err = IOS_NOT_FOUND; s = NULL; break; }
        s->refs++; conn_ref(conn, s, 1);
        xpc_dictionary_set_value(r, K_MemoryObject, s->shmem);
        break; }
    case 3:   /* release: the client's last reference in this process; only a reference this connection holds (metal-batch-15:
               * before, any connection could drop any surface's reference, and a later cleanup then freed it twice) */
        if (s && !conn_holds_ref(conn, s->id)) { LOG("release refused id=%#x pid=%d (no reference on this connection)\n", s->id, conn_pid(conn));
                 s = NULL; break; }   /* answered as a release of an unknown id (0): nothing about ids leaks */
        if (s) { uint32_t rid = s->id; conn_ref(conn, s, -1); struct surf *t = s; s = NULL; surf_unref(t);
                 if (conn != self_conn) lc_drop_if_unshared(rid); }   /* lab 2 C83 */
        break;
    case 4: case 5: {
        uint32_t seed = 0; uint32_t opt = (uint32_t)xpc_dictionary_get_uint64(m, K_Options);
        err = (uint32_t)(method == 4 ? em_lock : em_unlock)(s->c, opt, &seed);
        break; }
    case 6: {
        uint64_t i = xpc_dictionary_get_uint64(m, K_PlaneIndex);
        if (i >= PL_MAX) { err = IOS_BAD_ARG; break; }
        xpc_dictionary_set_data(r, K_PlaneState, (char *)s->c + PL_OFF + i * PL_LEN, PL_LEN);
        break; }
    case 7: err = IOS_UNSUPPORTED; break;
    case 8: xpc_dictionary_set_bool(r, K_NeedsBindAccelerator, false); break;
    case 9: {
        CFTypeRef d = de_props_safe(m, K_PropertiesDictionary);
        if (d && CFGetTypeID(d) == CFDictionaryGetTypeID()) {
            CFIndex n = CFDictionaryGetCount(d); const void **ks = calloc((size_t)n + 1, sizeof(void *)), **vs = calloc((size_t)n + 1, sizeof(void *));
            if (ks && vs) { CFDictionaryGetKeysAndValues(d, ks, vs); for (CFIndex i = 0; i < n; i++) if (CFGetTypeID(ks[i]) == CFStringGetTypeID()) em_set_value(s->c, ks[i], vs[i]); }
            free(ks); free(vs);
        } else err = IOS_BAD_ARG;
        if (d) CFRelease(d);
        break; }
    case 10: { CFDictionaryRef d = em_copy_all(s->c); if (d) { se_props(r, K_PropertiesDictionary, d); CFRelease(d); } break; }
    case 11: case 12: {
        const char *k = xpc_dictionary_get_string(m, K_PropertyKey);
        if (k) { CFStringRef ks = CFStringCreateWithCString(NULL, k, kCFStringEncodingUTF8); if (ks) { em_remove_value(s->c, ks); CFRelease(ks); } }
        else { CFDictionaryRef d = em_copy_all(s->c); if (d) { CFIndex n = CFDictionaryGetCount(d); const void **ks = calloc((size_t)n + 1, sizeof(void *));
            if (ks) { CFDictionaryGetKeysAndValues(d, ks, NULL); for (CFIndex i = 0; i < n; i++) em_remove_value(s->c, ks[i]); } free(ks); CFRelease(d); } }
        break; }
    case 13: xpc_dictionary_set_uint64(r, K_OldState, 0); break;   /* kIOSurfacePurgeableNonVolatile, never purged */
    case 14:
        if (!s->port) {
            if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &s->port)) { s->port = MACH_PORT_NULL; err = IOS_UNSUPPORTED; break; }
            mach_port_insert_right(mach_task_self(), s->port, s->port, MACH_MSG_TYPE_MAKE_SEND);
        }
        xpc_dictionary_set_mach_send(r, K_MachPort, s->port);
        break;
    case 15: case 16: st.sync_use++; if (!use_change(s, conn_pid(conn), method == 15 ? 1 : -1)) st.sync_floor++; break;   /* metal-batch-15: the ledger */
    case 17: st.sync_in_use++; xpc_dictionary_set_bool(r, K_IsInUse, em_in_use(s->c) != 0); break;
    case 22: case 23:   /* metal-batch-15: the ledger (category 0 is the plain half, any other the high half) */
        if (!cat_change(s, conn_pid(conn), (uint32_t)xpc_dictionary_get_uint64(m, K_Category), method == 22 ? 1 : -1)) st.cat_floor++;
        break;
    case 24: xpc_dictionary_set_bool(r, K_IsInUse, em_cat_in_use(s->c, (uint32_t)xpc_dictionary_get_uint64(m, K_Category)) != 0); break;
    case 25: xpc_dictionary_set_bool(r, K_IsInUse, em_cat_other(s->c, (uint32_t)xpc_dictionary_get_uint64(m, K_Category)) != 0); break;
    case 26: xpc_dictionary_set_uint64(r, K_YCbCrMatrixIndex, 0); break;
    case IOSL_PAGE_METHOD: {   /* metal-batch-15: the holder's read-only page */
        const char *why = NULL; xpc_object_t page = page_for(conn, s, &why);
        if (page) { st.pages++; xpc_dictionary_set_value(r, IOSL_PAGE_KEY, page); }
        else { st.page_refused++; err = !oneway_on ? IOS_UNSUPPORTED : !strcmp(why, "not the creator") ? IOSL_ERR_NOT_CREATOR : IOS_NOT_FOUND; LOG("page refused id=%#x pid=%d (%s)\n", s->id, conn_pid(conn), why); }
        break; }
    default:   /* 18 data bytes, 19 shared events, 20/21 bulk attachments: not served (the client keeps its own copy) */
        err = IOS_UNSUPPORTED;
        { static unsigned un; if (un++ < 16) LOG("unsupported method=%llu pid=%d\n", (unsigned long long)method, peer_pid(conn)); }
    }
out:
    { static unsigned rq; if (rq++ < 48) fprintf(stderr, "linux-display iosurface-remote req method=%llu id=%#x err=%#llx pid=%d\n",
        (unsigned long long)method, s ? s->id : 0, (unsigned long long)err, peer_pid(conn)); }
    xpc_dictionary_set_uint64(r, K_ErrorCode, err);
    if (s && method != 1) put_state(r, s);
}

static void handle(xpc_connection_t conn, xpc_object_t m) {
    xpc_object_t r = xpc_dictionary_create_reply(m);
    if (!r) { handle_oneway(conn, m); stats_tick(0); return; }
    answer(conn, m, r);
    xpc_connection_send_message(conn, r);
    xpc_release(r);
    stats_tick(0);
}

/* DisplayHost's own requests, answered in place. The render server is in this process and asks this server for the memory of every
 * picture an app takes of a view: create, attributes, lock, unlock, about a dozen synchronous messages, each through the kernel layer to
 * a thread of the same process and back. MEASURED (26.5): about 8 of the 12 ms the app waits for the picture a navigation bar takes of
 * itself at each push and pop; drawing it takes 0.2 ms. The framework's two calls that wait for an answer (the create or lookup, and
 * every other method) come here instead. The request runs on the server queue, in turn with every other process's, on the framework's own
 * connection to this server, so its references, holders, use counts and refusals are the ones the message would have made; only the trip
 * is left out. The release stays a message: the framework does not wait for it (IOSurface.framework +0x958c), so a request answered here
 * can come before a release sent earlier, and the surface lives until that release arrives. Without the connection (not made yet, or
 * gone) the message is sent as before. Other processes are not touched: the pages patched are this process's copy. */
struct own_ask { xpc_object_t m, r; };
static unsigned long long own_answered;
extern void *objc_autoreleasePoolPush(void);
extern void objc_autoreleasePoolPop(void *);
static void own_on_q(void *p) {
    struct own_ask *a = p;
    if (!self_conn || !xpc_connection_get_context(self_conn)) return;
    void *pool = objc_autoreleasePoolPush();   /* the caller's thread runs this: what the request autoreleases goes with it */
    if ((a->r = xpc_dictionary_create(NULL, NULL, 0))) { answer(self_conn, a->m, a->r); own_answered++; stats_tick(0); }
    objc_autoreleasePoolPop(pool);
}
static xpc_object_t own_send(xpc_connection_t c, xpc_object_t m) {   /* as xpc_connection_send_message_with_reply_sync: a retained reply */
    struct own_ask a = {m, NULL};
    dispatch_sync_f(q, &a, own_on_q);
    return a.r ? a.r : xpc_connection_send_message_with_reply_sync(c, m);
}
/* own-send-end */

static int resolve(void) {
    void *h = dlopen("/System/Library/Frameworks/IOSurface.framework/IOSurface", RTLD_LAZY);
    if (!h) return -1;
#define R(v, n) if (!(*(void **)&v = dlsym(h, n))) { fprintf(stderr, "linux-display iosurface-remote missing %s\n", n); return -2; }
    R(em_create, "IOSurfaceClientCreate_Emulated") R(em_retain, "IOSurfaceClientRetain_Emulated") R(em_release, "IOSurfaceClientRelease_Emulated")
    R(em_lock, "IOSurfaceClientLock_Emulated") R(em_unlock, "IOSurfaceClientUnlock_Emulated") R(em_set_value, "IOSurfaceClientSetValue_Emulated")
    R(em_copy_all, "IOSurfaceClientCopyAllValues_Emulated") R(em_remove_value, "IOSurfaceClientRemoveValue_Emulated")
    R(em_use_inc, "IOSurfaceClientIncrementUseCount_Emulated") R(em_use_dec, "IOSurfaceClientDecrementUseCount_Emulated")
    R(em_in_use, "IOSurfaceClientIsInUse_Emulated") R(em_cat_inc, "IOSurfaceClientIncrementUseCountForCategory_Emulated")
    R(em_cat_dec, "IOSurfaceClientDecrementUseCountForCategory_Emulated") R(em_cat_in_use, "IOSurfaceClientIsInUseForCategory_Emulated")
    R(em_cat_other, "IOSurfaceClientIsInUseForAnyOtherCategory_Emulated") R(em_connect, "_IOSurfaceConnect_Emulated")
    R(se_props, "_ioSurfaceSerializeToXPCDictionaryWithKey")
#undef R
    /* IOCFUnserializeBinary is an IOKit symbol (IOSurface already depends on it for the framework's own
     * deserialize); resolve it from the global scope so de_props_safe can unserialize hostile bytes without the aborting
     * framework wrapper. */
    if (!(*(void **)&ucb_unserialize = dlsym(RTLD_DEFAULT, "IOCFUnserializeBinary"))) { fprintf(stderr, "linux-display iosurface-remote missing IOCFUnserializeBinary\n"); return -2; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyCategory"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key Category\n"); return -3; } K_Category = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyErrorCode"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key ErrorCode\n"); return -3; } K_ErrorCode = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyIsInUse"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key IsInUse\n"); return -3; } K_IsInUse = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyLimits"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key Limits\n"); return -3; } K_Limits = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyLookupID"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key LookupID\n"); return -3; } K_LookupID = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyMachPort"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key MachPort\n"); return -3; } K_MachPort = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyMemoryObject"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key MemoryObject\n"); return -3; } K_MemoryObject = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyMethod"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key Method\n"); return -3; } K_Method = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyNeedsBindAccelerator"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key NeedsBindAccelerator\n"); return -3; } K_NeedsBindAccelerator = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyOldState"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key OldState\n"); return -3; } K_OldState = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyOptions"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key Options\n"); return -3; } K_Options = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyPlaneIndex"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key PlaneIndex\n"); return -3; } K_PlaneIndex = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyPlaneState"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key PlaneState\n"); return -3; } K_PlaneState = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyPropertiesDictionary"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key PropertiesDictionary\n"); return -3; } K_PropertiesDictionary = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyPropertyKey"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key PropertyKey\n"); return -3; } K_PropertyKey = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeySurfaceID"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key SurfaceID\n"); return -3; } K_SurfaceID = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeySurfaceState"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key SurfaceState\n"); return -3; } K_SurfaceState = *v; }
    { const char **v = dlsym(h, "IOSurfaceRemoteKeyYCbCrMatrixIndex"); if (!v || !*v) { fprintf(stderr, "linux-display iosurface-remote missing key YCbCrMatrixIndex\n"); return -3; } K_YCbCrMatrixIndex = *v; }
    return 0;
}

/* The framework's calls of xpc_connection_send_message_with_reply_sync: in the create, and in the one function every other method but the
 * release goes through. (Its connect sends the first message itself, and must: that message makes the connection. The one in the release
 * runs only in the framework's test mode.) */
#define OWN_CREATE 0x91ac
#define OWN_METHOD 0x97f0
DH_CACHE_TEXT("own-surface.create-call", "/System/Library/Frameworks/IOSurface.framework/IOSurface", OWN_CREATE, 0x91ac, 4);
DH_CACHE_TEXT("own-surface.method-call", "/System/Library/Frameworks/IOSurface.framework/IOSurface", OWN_METHOD, 0x97f0, 4);
DH_CACHE_ISLAND("own-surface.send", "/System/Library/Frameworks/IOSurface.framework/IOSurface", OWN_CREATE, 16, 0x91ac, 0x97f0);
static void own_install(void) {
    static const struct { uint32_t off, word; } site[2] = {{OWN_CREATE, 0x940016c1u}, {OWN_METHOD, 0x94001530u}};
    Dl_info di; memset(&di, 0, sizeof di);
    if (!dladdr((const void *)em_create, &di) || !di.dli_fbase) { LOG("own requests by message: no framework\n"); return; }
    uintptr_t base = (uintptr_t)di.dli_fbase;
    for (int i = 0; i < 2; i++) {
        uint32_t w; memcpy(&w, (const void *)(base + site[i].off), 4);
        if (w != site[i].word) { LOG("own requests by message: +%#x holds %08x, not %08x\n", site[i].off, w, site[i].word); return; }
    }
    uint32_t code[4] = {0x58000050u, 0xd61f0200u, 0, 0}; void *fn = (void *)own_send;   /* ldr x16,#8; br x16; .quad fn */
    memcpy(code + 2, &fn, 8);
    char why[200];
    void *island = dh_island(di.dli_fbase, base + OWN_CREATE, base + OWN_METHOD, 0x3fb0000u, 16, code, sizeof code, why, sizeof why);
    if (!island) { LOG("own requests by message: %s\n", why); return; }
    int done = 0;
    for (int i = 0; i < 2; i++) {   /* each call stands alone: one that stays a message is answered as before */
        uint32_t bl = 0x94000000u | ((uint32_t)(((intptr_t)island - (intptr_t)(base + site[i].off)) >> 2) & 0x3ffffffu);
        done += !dh_code_write(base + site[i].off, &bl, 4);
    }
    LOG("own requests answered in place at %d of 2 calls\n", done);
}

/* SEC-3280: the scene tap (genuine_ca_output.m, same process, by dlsym) reads a surface's pixels only when a guest process
 * holds it (iosl_guest_held). Asked on the server queue, as the tap's own IOSurfaceLock is (a round trip to this queue).
 * 1 = held by a guest process, 0 = not (unknown id, only DisplayHost, or the server not started). */
struct guest_ask { uint32_t id; int held; };
static void guest_held_on_q(void *p) {
    struct guest_ask *g = p; struct surf *s = by_id(g->id);
    g->held = s && iosl_guest_held(&s->holders, getpid());
}
__attribute__((visibility("default"))) int cv_iosurface_guest_held(uint32_t id) {
    if (!q || !id) return 0;
    struct guest_ask g = {id, 0};
    dispatch_sync_f(q, &g, guest_held_on_q);
    return g.held;
}

/* Starts the listener; *port = the send right DisplayHost registers as com.apple.IOSurface.Remote. */
volatile uint64_t diag_ports, diag_ports_high;   /* lab only: port names of this process, counted every 50 ms */
static void *diag_count(void *x) {
    for (;; usleep(50000)) {
        mach_port_name_array_t n = NULL; mach_port_type_array_t t = NULL; mach_msg_type_number_t nn = 0, tn = 0;
        if (mach_port_names(mach_task_self(), &n, &nn, &t, &tn)) continue;
        diag_ports = nn; if (nn > diag_ports_high) diag_ports_high = nn;
        vm_deallocate(mach_task_self(), (vm_address_t)n, nn * sizeof *n); vm_deallocate(mach_task_self(), (vm_address_t)t, tn * sizeof *t);
    }
    return x;
}
__attribute__((visibility("default"))) int cv_iosurface_remote_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    int rr = resolve();
    if (rr) return 100 - rr;
    em_connect();   /* the in-process client's limits (alignment) for the surfaces made here */
    { const char *ow = getenv("LINUX_DISPLAY_IOSURFACE_ONEWAY"); oneway_on = !(ow && !strcmp(ow, "0")); LOG("one-way use counts %s\n", oneway_on ? "on" : "off"); }
    lc_install();   /* lab 2 C83 */
    q = dispatch_queue_create("frostline.iosurface-remote", DISPATCH_QUEUE_SERIAL);
    listener = xpc_connection_create(NULL, q);
    if (!listener) return EIO;
    xpc_connection_set_event_handler(listener, ^(xpc_object_t peer) {
        if (xpc_get_type(peer) != XPC_TYPE_CONNECTION) return;
        xpc_connection_t c = (xpc_connection_t)peer;
        /* the client connection is sim2host (xpc_connection_enable_sim2host_4sim: messages packed for platform 2, the host's);
         * the peer must speak the same, or this libxpc refuses its first message and the connection goes invalid (MEASURED t27) */
        { static void (*s2h)(xpc_connection_t); if (!s2h) *(void **)&s2h = dlsym(RTLD_DEFAULT, "xpc_connection_enable_sim2host_4sim"); if (s2h) s2h(c); }
        struct conn *cx = calloc(1, sizeof *cx);
        if (cx) cx->refs = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
        if (cx && !cx->refs) { free(cx); cx = NULL; }
        xpc_connection_set_context(c, cx);
        if (peer_pid(c) == getpid() && !self_conn) self_conn = c;   /* lab 2 C83: this process's own client (retained below, never released) */
        xpc_connection_set_target_queue(c, q);
        xpc_connection_set_event_handler(c, ^(xpc_object_t ev) {
            if (xpc_get_type(ev) == XPC_TYPE_DICTIONARY) handle(c, ev);
            else if (xpc_get_type(ev) == XPC_TYPE_ERROR) {
                { static unsigned ce; if (ce++ < 16) fprintf(stderr, "linux-display iosurface-remote peer-error %s\n", xpc_dictionary_get_string(ev, XPC_ERROR_KEY_DESCRIPTION) ?: "?"); }
                if (ev == XPC_ERROR_CONNECTION_INVALID) conn_gone(c);   /* only a connection that is really gone */
            }
        });
        xpc_retain(c);
        xpc_connection_activate(c);
        LOG("peer pid=%d\n", peer_pid(c));
    });
    xpc_connection_activate(listener);
    xpc_endpoint_t ep = xpc_endpoint_create(listener);
    mach_port_t right = ep ? copy_listener_port(ep) : MACH_PORT_NULL;
    if (!MACH_PORT_VALID(right)) return EIO;
    *port = right;
    LOG("listening port=%u service=com.apple.IOSurface.Remote\n", right);
    own_install();
    { pthread_t d; pthread_create(&d, NULL, diag_count, NULL); }
    return 0;
}
