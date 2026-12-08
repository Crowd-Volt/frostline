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
 * frame, DisplayHost's render server reads it. A surface's identity across processes is its server id (Lookup) or a
 * server-owned receive right (CreateMachPort / LookupFromMachPort). References are counted per connection and dropped
 * when the connection goes away.
 *
 * Protocol facts (MEASURED from the 23F77 framework's client, not copied code): request = dictionary with Method (uint64)
 * and usually SurfaceID; reply = ErrorCode (0 = ok) + SurfaceState (0x48 bytes) + method keys. Methods: 1 connect (reply
 * Limits, 40 bytes), 2 create / lookup by LookupID / by MachPort (reply MemoryObject shmem), 3 release, 4 lock, 5 unlock,
 * 6 plane state (PlaneIndex -> PlaneState), 7 bind accel, 8 needs bind accel, 9 set values (PropertiesDictionary),
 * 10 copy all values, 11/12 remove value / all, 13 set purgeable, 14 create mach port, 15/16 use count +/-, 17 is in use,
 * 18 copy data value bytes, 19 signal event, 20/21 set/get bulk attachments, 22/23 category use count +/-, 24/25 in use for
 * category / any other, 26 YCbCr matrix. Client struct offsets (both clients share them): +0x18 size, +0x20 base,
 * +0x30 surface state (0x48), +0x78 plane states (0x48 each), +0x54 plane count. Pinned to the framework's sha256 below. */
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <xpc/xpc.h>
#include <mach/mach.h>
#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "iosurface_ledger.h"   /* metal-batch-15: holders of each surface */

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
static CFTypeRef (*de_props)(xpc_object_t, const char *);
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
              struct iosl_holders holders; };   /* metal-batch-15: per pid, its references (iosurface_ledger.h) */
/* a peer connection's context: its references (id -> count) and its peer pid, read once */
struct conn { CFMutableDictionaryRef refs; int pid; };
static struct surf *surfs;           /* server queue only */
static uint32_t next_id = 0x51000;   /* server ids: never 0 */
static dispatch_queue_t q;
static xpc_connection_t listener;
static unsigned long long served, created;
static void lc_drop_if_unshared(uint32_t id);   /* lab 2 C83 */
static xpc_connection_t self_conn;

#define LOG(...) do { static unsigned n_; if (n_++ < 64) fprintf(stderr, "linux-display iosurface-remote " __VA_ARGS__); } while (0)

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

static void put_state(xpc_object_t r, struct surf *s) {
    xpc_dictionary_set_data(r, K_SurfaceState, (char *)s->c + ST_OFF, ST_LEN);
}

/* per-connection references (struct conn: id -> count), and the same change in the surface's row for the peer's pid */
static void conn_ref(xpc_connection_t c, struct surf *s, int delta) {
    struct conn *cx = xpc_connection_get_context(c);
    if (!cx) return;
    CFMutableDictionaryRef refs = cx->refs;
    iosl_ref(&s->holders, conn_pid(c), delta);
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
    if (s->port) mach_port_mod_refs(mach_task_self(), s->port, MACH_PORT_RIGHT_RECEIVE, -1);
    if (s->shmem) xpc_release(s->shmem);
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
        for (CFIndex i = 0; i < n; i++) { struct surf *s = by_id((uint32_t)(uintptr_t)ks[i]); if (s) iosl_ref(&s->holders, pid, -(long)(intptr_t)vs[i]);
            for (intptr_t k = (intptr_t)vs[i]; s && k > 0; k--) surf_unref(s); }
        if (c != self_conn) for (CFIndex i = 0; i < n; i++) lc_drop_if_unshared((uint32_t)(uintptr_t)ks[i]);   /* lab 2 C83 */
    }
    free(ks); free(vs); CFRelease(refs);
}

/* lab 2 C83: DisplayHost's own lookups, cached. The render server is in this process: every composite of an image-queue frame
 * (CAShmemImageQueueCopyImageInfo -> -[IOSurface initWithSurfaceID:]) did a synchronous XPC round trip to this server, mapped
 * the shmem, and released the surface again (a send, another map and unmap per queued image per render; about a third of the
 * render-path samples while video played, MEASURED lab 2 t33 perf). The first lookup of an id in DisplayHost goes the normal way;
 * its IOSurface object is then kept here and later lookups of the same id return it. The kept object holds a server reference,
 * so the id stays bound to the same surface (surf_new never reuses a live id). An entry is dropped as soon as no other process
 * holds the surface (a release or a connection going away below), and the release is done off the server queue. */
#include <pthread.h>
#include <unistd.h>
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
    return r;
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
    LOG("lookup-cache on (-[IOSurface initWithSurfaceID:] in this process)\n");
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

static void handle(xpc_connection_t conn, xpc_object_t m) {
    xpc_object_t r = xpc_dictionary_create_reply(m);
    if (!r) return;
    uint64_t method = xpc_dictionary_get_uint64(m, K_Method);
    if (!method) method = (uint64_t)xpc_dictionary_get_int64(m, K_Method);   /* the common request builder stores it as int64 */
    uint64_t err = 0;
    struct surf *s = method > 2 ? by_id((uint32_t)xpc_dictionary_get_uint64(m, K_SurfaceID)) : NULL;
    served++;
    if (method > 2 && !s && method != 3) { err = IOS_NOT_FOUND; goto out; }
    /* metal-batch-15: use counts only for a process that holds the surface; anyone else gets the unknown-id answer */
    if (s && iosl_holder_method(method) && !iosl_holds(&s->holders, conn_pid(conn))) {
        LOG("use-count refused method=%llu id=%#x pid=%d (not a holder)\n", (unsigned long long)method, s->id, conn_pid(conn));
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
        uint64_t lid = xpc_dictionary_get_uint64(m, K_LookupID);
        if (!lid) lid = (uint64_t)xpc_dictionary_get_int64(m, K_LookupID);
        mach_port_t mp = xpc_dictionary_copy_mach_send(m, K_MachPort);
        if (lid) { s = by_id((uint32_t)lid);   /* lab 2 C83 (diagnostic): lookup counts by own/other process, every 5 s */
            static uint64_t own, other, last; uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
            if (peer_pid(conn) == getpid()) own++; else other++;
            if (now - last > 5000000000ull) { last = now; fprintf(stderr, "linux-display iosurface-remote lookups own=%llu other=%llu\n", (unsigned long long)own, (unsigned long long)other); } }
        else if (MACH_PORT_VALID(mp)) s = by_port(mp);
        else {
            CFTypeRef props = de_props(m, K_PropertiesDictionary);
            if (props && CFGetTypeID(props) == CFDictionaryGetTypeID()) s = surf_new(props);
            else {
                err = IOS_NOT_FOUND;   /* LookupFromMachPort with a null port: the client sends Method alone */
                { static unsigned bd; if (bd++ < 4) { char *d = xpc_copy_description(m); fprintf(stderr, "linux-display iosurface-remote create-refused %.600s\n", d ? d : "?"); free(d); } }
            }
            if (props) CFRelease(props);
            if (s) LOG("create id=%#x size=%zu planes=%u pid=%d\n", s->id, *(size_t *)((char *)s->c + 0x18),
                       *(uint32_t *)((char *)s->c + 0x54), peer_pid(conn));
        }
        if (MACH_PORT_VALID(mp)) mach_port_deallocate(mach_task_self(), mp);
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
        CFTypeRef d = de_props(m, K_PropertiesDictionary);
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
    case 15: em_use_inc(s->c); break;
    case 16: em_use_dec(s->c); break;
    case 17: xpc_dictionary_set_bool(r, K_IsInUse, em_in_use(s->c) != 0); break;
    case 22: em_cat_inc(s->c, (uint32_t)xpc_dictionary_get_uint64(m, K_Category)); break;
    case 23: em_cat_dec(s->c, (uint32_t)xpc_dictionary_get_uint64(m, K_Category)); break;
    case 24: xpc_dictionary_set_bool(r, K_IsInUse, em_cat_in_use(s->c, (uint32_t)xpc_dictionary_get_uint64(m, K_Category)) != 0); break;
    case 25: xpc_dictionary_set_bool(r, K_IsInUse, em_cat_other(s->c, (uint32_t)xpc_dictionary_get_uint64(m, K_Category)) != 0); break;
    case 26: xpc_dictionary_set_uint64(r, K_YCbCrMatrixIndex, 0); break;
    default:   /* 18 data bytes, 19 shared events, 20/21 bulk attachments: not served (the client keeps its own copy) */
        err = IOS_UNSUPPORTED;
        { static unsigned un; if (un++ < 16) LOG("unsupported method=%llu pid=%d\n", (unsigned long long)method, peer_pid(conn)); }
    }
out:
    { static unsigned rq; if (rq++ < 48) fprintf(stderr, "linux-display iosurface-remote req method=%llu id=%#x err=%#llx pid=%d\n",
        (unsigned long long)method, s ? s->id : 0, (unsigned long long)err, peer_pid(conn)); }
    xpc_dictionary_set_uint64(r, K_ErrorCode, err);
    if (s && method != 1) put_state(r, s);
    xpc_connection_send_message(conn, r);
    xpc_release(r);
}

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
    R(de_props, "_ioSurfaceDeserializedFromXPCDictionaryWithKey") R(se_props, "_ioSurfaceSerializeToXPCDictionaryWithKey")
#undef R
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

/* Starts the listener; *port = the send right DisplayHost registers as com.apple.IOSurface.Remote. */
__attribute__((visibility("default"))) int cv_iosurface_remote_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    int rr = resolve();
    if (rr) return 100 - rr;
    em_connect();   /* the in-process client's limits (alignment) for the surfaces made here */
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
                conn_gone(c);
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
    return 0;
}
