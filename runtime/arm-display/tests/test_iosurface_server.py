"""Behavioural host test (ASan/UBSan, with mutation checks) of who may reach a surface on com.apple.IOSurface.Remote
(iosurface_remote.c, DisplayHost; metal-16, DESIGN-iosurface-boundary.md).

The server's own code runs here: conn_pid, conn_ref, conn_holds_ref, surf_unref, conn_gone, surf_new and handle() are cut
verbatim from iosurface_remote.c and compiled against small host fakes of the XPC dictionary, CF dictionary and mach port
calls they use (PRELUDE). Three peers talk to it: app A (pid 100), app B (pid 200) and DisplayHost itself (pid 1, the
server's own pid). The scenario:
- B cannot look up A's surface by id, and every method that names it (4 and up) answers unknown-id with no state;
- a message carrying both an id and a port is the id lookup (gated);
- DisplayHost can look it up by id (the compositor);
- B can once A gave it a port (method 14 + lookup by port), and by id while it holds it; not after its release;
- a surface made with IOSurfaceIsGlobal is found by id by anyone, one made with it false is not;
- when A's connection goes, its rows go: a new process that reuses A's pid holds nothing;
- a connection's pid is read once (a later peer pid does not change who it is);
- a connection without its context gets no reference;
- a release from a non-holder frees nothing, and every surface is freed exactly once (ASan);
- no mach port name outlives its surface, and no right is released twice.
Mutations of the server source (the guards, the row drop, the pid cache, the creator's row, the global flag, a second
lookup after the gate) must each fail an expectation.

LookupCacheTest compiles DisplayHost's lookup cache (lc_init_with_id, lc_init_with_port, lc_drop_if_unshared) into the
same server and drives it through fake IOSurface objects whose dealloc releases on DisplayHost's connection.

OwnRequestTest compiles own_send, which answers DisplayHost's own requests without the message, and counts what is left open
after 1,000 pictures handed to an app. OwnInstallTest runs own_install, which leads the framework's three calls there, on
made-up memory."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / 'iosurface_ledger.h'
SERVER = HERE.parent / 'iosurface_remote.c'

PRELUDE = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <stdbool.h>
#include <sys/mman.h>
#include "iosurface_ledger.h"

/* ---- host fakes: one tagged object type for CF and XPC values ---- */
enum { T_DICT = 1, T_STR, T_BOOL, T_XDICT, T_SHMEM, T_NUM, T_ARR };
struct fo { int type; int rc; };
typedef const void *CFTypeRef; typedef long CFIndex; typedef unsigned long CFTypeID;
typedef struct fdict *CFMutableDictionaryRef; typedef const struct fdict *CFDictionaryRef; typedef const struct fstr *CFStringRef;
typedef const void *CFAllocatorRef; typedef unsigned long CFOptionFlags;   /* IOCFUnserializeBinary signature */
struct fstr { struct fo h; const char *s; };
struct fdict { struct fo h; int n; const void *k[256]; const void *v[256]; };
static struct fo bool_true = {T_BOOL, 1 << 30}, bool_false = {T_BOOL, 1 << 30};
#define kCFBooleanTrue ((CFTypeRef)&bool_true)
#define kCFStringEncodingUTF8 0
static CFTypeID CFGetTypeID(CFTypeRef o) { return o ? (CFTypeID)((const struct fo *)o)->type : 0; }
static CFTypeID CFDictionaryGetTypeID(void) { return T_DICT; }
static CFTypeID CFStringGetTypeID(void) { return T_STR; }
static struct fstr strs[128]; static int nstrs;
static CFStringRef CFSTR_(const char *s) {
    for (int i = 0; i < nstrs; i++) if (!strcmp(strs[i].s, s)) return &strs[i];
    strs[nstrs] = (struct fstr){{T_STR, 1 << 30}, s}; return &strs[nstrs++];
}
#define CFSTR(s) CFSTR_(s)
static CFStringRef CFStringCreateWithCString(void *a, const char *s, int e) { (void)a; (void)e; return CFSTR_(s); }
static CFMutableDictionaryRef CFDictionaryCreateMutable(void *a, CFIndex c, const void *kc, const void *vc) {
    (void)a; (void)c; (void)kc; (void)vc; struct fdict *d = calloc(1, sizeof *d); d->h = (struct fo){T_DICT, 1}; return d;
}
static int dict_at(CFDictionaryRef d, const void *k) { for (int i = 0; i < d->n; i++) if (d->k[i] == k) return i; return -1; }
static const void *CFDictionaryGetValue(CFDictionaryRef d, const void *k) { int i = dict_at(d, k); return i < 0 ? NULL : d->v[i]; }
static void CFDictionarySetValue(CFMutableDictionaryRef d, const void *k, const void *v) {
    int i = dict_at(d, k); if (i < 0) { i = d->n++; d->k[i] = k; } d->v[i] = v;
}
static void CFDictionaryRemoveValue(CFMutableDictionaryRef d, const void *k) {
    int i = dict_at(d, k); if (i >= 0) { d->k[i] = d->k[d->n - 1]; d->v[i] = d->v[d->n - 1]; d->n--; }
}
static CFIndex CFDictionaryGetCount(CFDictionaryRef d) { return d->n; }
static void CFDictionaryGetKeysAndValues(CFDictionaryRef d, const void **ks, const void **vs) {
    for (int i = 0; i < d->n; i++) { if (ks) ks[i] = d->k[i]; if (vs) vs[i] = d->v[i]; }
}
static void CFRelease(CFTypeRef o) {
    struct fo *f = (struct fo *)o; if (f && f->rc < (1 << 30) && --f->rc == 0) free(f);
}
/* CFNumber / CFArray values a create dictionary carries, for guest_create_check */
typedef const struct fnum *CFNumberRef; typedef const struct farr *CFArrayRef;
struct fnum { struct fo h; long long v; };
struct farr { struct fo h; int n; const void *v[32]; };   /* more than the 21 planes the test passes */
static struct fnum numpool[1024]; static int nnum;
static struct farr arrpool[128]; static int narr;
static CFTypeRef mknum(long long v) { numpool[nnum] = (struct fnum){{T_NUM, 1 << 30}, v}; return &numpool[nnum++]; }
static CFTypeRef mkarr(const void **vs, int n) { struct farr *a = &arrpool[narr++]; a->h = (struct fo){T_ARR, 1 << 30}; a->n = n; for (int i = 0; i < n; i++) a->v[i] = vs[i]; return a; }
static CFTypeID CFNumberGetTypeID(void) { return T_NUM; }
static CFTypeID CFBooleanGetTypeID(void) { return T_BOOL; }
static CFTypeID CFArrayGetTypeID(void) { return T_ARR; }
#define kCFNumberSInt64Type 4
static int CFNumberGetValue(CFNumberRef x, int t, void *out) { (void)t; *(long long *)out = ((const struct fnum *)x)->v; return 1; }
static CFIndex CFArrayGetCount(CFArrayRef a) { return ((const struct farr *)a)->n; }
static const void *CFArrayGetValueAtIndex(CFArrayRef a, CFIndex i) { return ((const struct farr *)a)->v[i]; }

typedef unsigned mach_port_t;
#define MACH_PORT_NULL 0u
#define MACH_PORT_VALID(p) ((p) != 0u && (p) != ~0u)
#define MACH_PORT_RIGHT_RECEIVE 1
#define MACH_MSG_TYPE_MAKE_SEND 20
static unsigned next_port = 0x1103;
static mach_port_t mach_task_self(void) { return 1; }
/* DisplayHost's port names: a receive right and send urefs per name. A name whose receive right went but that still has
 * send urefs is a dead name: it stays in the space until those urefs are deallocated. */
static struct pname { mach_port_t name; int recv, send; } pnames[2048]; static int npnames;
static struct pname *pname(mach_port_t p) { for (int i = 0; i < npnames; i++) if (pnames[i].name == p) return &pnames[i]; return NULL; }
static int bad_releases;   /* a release of a right the name no longer holds: it would take another holder's uref */
static int port_names_live(void) { int n = 0; for (int i = 0; i < npnames; i++) n += pnames[i].recv || pnames[i].send; return n; }
static int mach_port_allocate(mach_port_t t, int r, mach_port_t *p) {
    (void)t; (void)r; if (npnames == 2048) abort(); *p = next_port += 4; pnames[npnames++] = (struct pname){*p, 1, 0}; return 0;
}
static int mach_port_insert_right(mach_port_t t, mach_port_t a, mach_port_t b, int r) {
    (void)t; (void)r; struct pname *n = pname(a); if (a != b || !n || !n->recv) return 17; n->send++; return 0;
}
static int mach_port_mod_refs(mach_port_t t, mach_port_t p, int r, int d) {
    (void)t; struct pname *n = pname(p); if (r != MACH_PORT_RIGHT_RECEIVE || d != -1 || !n || !n->recv) return 17; n->recv = 0; return 0;
}
static int mach_port_deallocate(mach_port_t t, mach_port_t p) { (void)t; struct pname *n = pname(p); if (!n || !n->send) { bad_releases += n != NULL; return 17; } n->send--; return 0; }

typedef void *xpc_object_t; typedef struct fconn *xpc_connection_t; typedef void *dispatch_queue_t;
static int on_q;   /* the test is the queue; work sent to it from a request it runs would hang on a phone */
static void dispatch_sync_f(dispatch_queue_t dq, void *c, void (*f)(void *)) {
    (void)dq; if (on_q) { printf("line 0: dispatch_sync on the queue it runs on\\n"); fflush(stdout); _Exit(1); }
    on_q = 1; f(c); on_q = 0;
}
static void nothing(void *c) { (void)c; }   /* for a mutation: work sent to the queue */
struct fconn { int pid; void *ctx; };
enum { V_U64 = 1, V_I64, V_DATA, V_BOOL, V_OBJ, V_PORT, V_STR };
struct xent { const char *k; int kind; uint64_t u; const void *obj; size_t len; };
struct xdict { struct fo h; int reply; int n; struct xent e[16]; };
static struct xdict *xnew(int reply) { struct xdict *d = calloc(1, sizeof *d); d->h = (struct fo){T_XDICT, 1}; d->reply = reply; return d; }
static struct xent *xget(xpc_object_t o, const char *k) {
    struct xdict *d = o; for (int i = 0; i < d->n; i++) if (!strcmp(d->e[i].k, k)) return &d->e[i]; return NULL;
}
static struct xent *xput(xpc_object_t o, const char *k, int kind) {
    struct xdict *d = o; struct xent *e = xget(o, k); if (!e) e = &d->e[d->n++]; *e = (struct xent){k, kind, 0, NULL, 0}; return e;
}
static void xpc_release(xpc_object_t o) {
    struct fo *f = o; if (!f || --f->rc) return;
    if (f->type == T_XDICT) { struct xdict *d = o; for (int i = 0; i < d->n; i++) if (d->e[i].kind == V_OBJ) xpc_release((void *)d->e[i].obj);
                              else if (d->e[i].kind == V_DATA) free((void *)d->e[i].obj); }
    free(f);
}
static xpc_object_t xpc_retain(xpc_object_t o) { ((struct fo *)o)->rc++; return o; }
static xpc_object_t xpc_dictionary_create_reply(xpc_object_t m) { return ((struct xdict *)m)->reply ? NULL : xnew(1); }
static uint64_t xpc_dictionary_get_uint64(xpc_object_t o, const char *k) { struct xent *e = xget(o, k); return e && e->kind == V_U64 ? e->u : 0; }
static int64_t xpc_dictionary_get_int64(xpc_object_t o, const char *k) { struct xent *e = xget(o, k); return e && e->kind == V_I64 ? (int64_t)e->u : 0; }
static const char *xpc_dictionary_get_string(xpc_object_t o, const char *k) { struct xent *e = xget(o, k); return e && e->kind == V_STR ? e->obj : NULL; }
static mach_port_t xpc_dictionary_copy_mach_send(xpc_object_t o, const char *k) {   /* a new send uref under the same name */
    struct xent *e = xget(o, k); if (!e || e->kind != V_PORT) return 0; struct pname *n = pname((mach_port_t)e->u); if (n) n->send++; return (mach_port_t)e->u;
}
static void xpc_dictionary_set_uint64(xpc_object_t o, const char *k, uint64_t v) { xput(o, k, V_U64)->u = v; }
static void xpc_dictionary_set_bool(xpc_object_t o, const char *k, bool v) { xput(o, k, V_BOOL)->u = v; }
static void xpc_dictionary_set_mach_send(xpc_object_t o, const char *k, mach_port_t p) { xput(o, k, V_PORT)->u = p; }
static void xpc_dictionary_set_data(xpc_object_t o, const char *k, const void *p, size_t n) {
    struct xent *e = xput(o, k, V_DATA); void *c = malloc(n); memcpy(c, p, n); e->obj = c; e->len = n;
}
static const void *xpc_dictionary_get_data(xpc_object_t o, const char *k, size_t *n) {
    struct xent *e = xget(o, k); if (!e || e->kind != V_DATA) { if (n) *n = 0; return NULL; } if (n) *n = e->len; return e->obj;
}
static void xpc_dictionary_set_value(xpc_object_t o, const char *k, xpc_object_t v) { xput(o, k, V_OBJ)->obj = xpc_retain(v); }
static xpc_object_t xpc_shmem_create(void *base, size_t size) { (void)base; (void)size; struct fo *s = calloc(1, sizeof *s); *s = (struct fo){T_SHMEM, 1}; return s; }
static char *xpc_copy_description(xpc_object_t o) { (void)o; return strdup("msg"); }
static void *xpc_connection_get_context(xpc_connection_t c) { return c->ctx; }
static void xpc_connection_set_context(xpc_connection_t c, void *x) { c->ctx = x; }
static xpc_object_t last_reply;
static void xpc_connection_send_message(xpc_connection_t c, xpc_object_t r) { (void)c; if (last_reply) xpc_release(last_reply); last_reply = xpc_retain(r); }
static int fake_get_pid(xpc_connection_t c) { return c->pid; }
#define RTLD_DEFAULT ((void *)0)
static void *dlsym(void *h, const char *n) { (void)h; return strcmp(n, "xpc_connection_get_pid") ? NULL : (void *)fake_get_pid; }
#define getpid() 1
static unsigned long vm_page_size = 4096;   /* the use-count page (metal-batch-15: page_for, page_retire) */
#define CLOCK_MONOTONIC 1
static uint64_t clock_gettime_nsec_np(int c) { (void)c; static uint64_t t; return t += 1000000000ull; }
int sysctlbyname(const char *n, void *o, size_t *ol, void *nw, size_t nl) { (void)n; (void)o; (void)ol; (void)nw; (void)nl; return -1; }

/* the emulated client: a 0x200-byte struct with the offsets the server reads (+0x18 size, +0x20 base, +0x34 id) */
typedef void *IOSClient;
static uint32_t client_ids = 1; static int clients_live;
static IOSClient fake_create(CFDictionaryRef p) {
    (void)p; char *c = calloc(1, 0x200); *(size_t *)(c + 0x18) = 4096; *(void **)(c + 0x20) = calloc(1, 4096);
    *(uint32_t *)(c + 0x34) = client_ids++; clients_live++; return c;
}
static void fake_release(IOSClient c) { free(*(void **)((char *)c + 0x20)); free(c); clients_live--; }
static int fake_lock(IOSClient c, uint32_t o, uint32_t *s) { (void)c; (void)o; *s = 1; return 0; }
static int fake_set_value(IOSClient c, CFStringRef k, CFTypeRef v) { (void)c; (void)k; (void)v; return 0; }
static CFDictionaryRef fake_copy_all(IOSClient c) { (void)c; return CFDictionaryCreateMutable(NULL, 0, NULL, NULL); }
static int fake_remove_value(IOSClient c, CFStringRef k) { (void)c; (void)k; return 0; }
static void fake_use(IOSClient c) { (void)c; }
static int fake_in_use(IOSClient c) { (void)c; return 0; }
static void fake_cat(IOSClient c, uint32_t k) { (void)c; (void)k; }
static int fake_cat_in_use(IOSClient c, uint32_t k) { (void)c; (void)k; return 0; }
/* the server takes the serialized blob itself (xpc_dictionary_get_data), checks its words (gc_blob_ok) and
 * unserializes it with IOCFUnserializeBinary. The test carries the CF dictionary as a pointer inside a well-formed blob (one
 * 8-byte data object); this fake reads it back, and returns NULL for anything else. */
struct __attribute__((packed)) blob { uint32_t sig, word; const void *p; };
static CFTypeRef fake_ucb_unserialize(const void *buf, size_t len, CFAllocatorRef alloc, CFOptionFlags opts, CFStringRef *err) {
    (void)alloc; (void)opts; (void)err;
    const struct blob *b = buf; if (!buf || len != sizeof *b || b->word != 0x8a000008) return NULL;
    struct fo *o = (struct fo *)b->p; if (!o) return NULL; o->rc++; return o;
}
static void fake_se_props(xpc_object_t r, const char *k, CFTypeRef v) { (void)r; (void)k; (void)v; }
static int lc_drops;
static void lc_drop_if_unshared(uint32_t id) { (void)id; lc_drops++; }
'''

HELPERS = r'''
/* SEC-3280: the scene tap asks with the server started (q set) */
int cv_iosurface_guest_held(uint32_t id);
static int guest_held(uint32_t id) { dispatch_queue_t keep = q; q = (dispatch_queue_t)1; int r = cv_iosurface_guest_held(id); q = keep; return r; }
static int failed;
#define EXPECT(got, want) do { long g_ = (long)(got); if (g_ != (long)(want)) { printf("line %d: %s = %ld, want %ld\n", __LINE__, #got, g_, (long)(want)); failed = 1; } } while (0)
#define NOT_FOUND 0xe00002f0ULL

static struct fconn *peer(int pid, int with_context) {
    struct fconn *c = calloc(1, sizeof *c); c->pid = pid;
    if (with_context) { struct conn *cx = calloc(1, sizeof *cx); cx->refs = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); c->ctx = cx; }
    if (pid == getpid() && !self_conn) self_conn = c;
    return c;
}
/* one request; returns the reply's ErrorCode; *mem / *state: whether the reply carried a memory object / surface state */
static uint64_t req(struct fconn *c, uint64_t method, uint32_t id, uint64_t lookup, mach_port_t port, CFTypeRef props, int *mem, int *state) {
    struct xdict *m = xnew(0);
    xpc_dictionary_set_uint64(m, K_Method, method);
    if (id) xpc_dictionary_set_uint64(m, K_SurfaceID, id);
    if (lookup) xpc_dictionary_set_uint64(m, K_LookupID, lookup);
    if (port) xpc_dictionary_set_mach_send(m, K_MachPort, port);
    if (props) { struct blob b = {0xd3, 0x8a000008, props}; xpc_dictionary_set_data(m, K_PropertiesDictionary, &b, sizeof b); }   /* carried as a serialized blob */
    handle(c, m);
    xpc_release(m);
    if (mem) *mem = xget(last_reply, K_MemoryObject) != NULL;
    if (state) *state = xget(last_reply, K_SurfaceState) != NULL;
    return xpc_dictionary_get_uint64(last_reply, K_ErrorCode);
}
static uint32_t create(struct fconn *c, int global) {
    struct fdict *p = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
    CFDictionarySetValue(p, CFSTR("IOSurfaceWidth"), mknum(64));         /* a real create names its geometry */
    CFDictionarySetValue(p, CFSTR("IOSurfaceHeight"), mknum(64));
    CFDictionarySetValue(p, CFSTR("IOSurfaceBytesPerElement"), mknum(4));
    if (global >= 0) CFDictionarySetValue(p, CFSTR("IOSurfaceIsGlobal"), global ? kCFBooleanTrue : (CFTypeRef)&bool_false);
    int mem = 0; uint64_t err = req(c, 2, 0, 0, 0, p, &mem, NULL);
    CFRelease(p);
    if (err || !mem) return 0;
    struct xent *e = xget(last_reply, K_SurfaceState);
    return e ? *(const uint32_t *)((const char *)e->obj + 4) : 0;
}
static long refs_of(uint32_t id) { struct surf *s = by_id(id); return s ? (long)s->refs : -1; }
static long reply_id(void) { struct xent *e = last_reply ? xget(last_reply, K_SurfaceState) : NULL; return e ? (long)*(const uint32_t *)((const char *)e->obj + 4) : -1; }
static int found(struct fconn *c, uint32_t id) { int mem = 0; return req(c, 2, 0, id, 0, NULL, &mem, NULL) == 0 && mem; }
static int found_port(struct fconn *c, mach_port_t p) { int mem = 0; return req(c, 2, 0, 0, p, NULL, &mem, NULL) == 0 && mem; }
/* build a create dictionary, send it as method 2, and report the error (0 = created) */
static struct fdict *props_good(void) {
    struct fdict *d = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
    CFDictionarySetValue(d, CFSTR("IOSurfaceWidth"), mknum(64));
    CFDictionarySetValue(d, CFSTR("IOSurfaceHeight"), mknum(64));
    CFDictionarySetValue(d, CFSTR("IOSurfaceBytesPerElement"), mknum(4));
    return d;   /* row 256, BytesPerRow 256, requiredSize 16384, auto AllocSize 16384 */
}
static void setn(struct fdict *d, const char *k, long long v) { CFDictionarySetValue(d, CFSTR(k), mknum(v)); }
static void setv(struct fdict *d, const char *k, CFTypeRef v) { CFDictionarySetValue(d, CFSTR(k), v); }
static uint64_t cerr(struct fconn *c, struct fdict *d) { int mem = 0; uint64_t e = req(c, 2, 0, 0, 0, d, &mem, NULL); CFRelease(d); return e; }
static int cok(struct fconn *c, struct fdict *d) { int mem = 0; uint64_t e = req(c, 2, 0, 0, 0, d, &mem, NULL); CFRelease(d); return e == 0 && mem; }
#define BAD 0xe00002c2ULL
static void setup(void) {
    setvbuf(stdout, NULL, _IONBF, 0);   /* a sanitizer stop exits without flushing: keep every expectation line */
    K_Method = "Method"; K_SurfaceID = "SurfaceID"; K_LookupID = "LookupID"; K_MachPort = "MachPort"; K_MemoryObject = "MemoryObject";
    K_ErrorCode = "ErrorCode"; K_SurfaceState = "SurfaceState"; K_PropertiesDictionary = "PropertiesDictionary"; K_Limits = "Limits";
    K_Options = "Options"; K_PlaneIndex = "PlaneIndex"; K_PlaneState = "PlaneState"; K_NeedsBindAccelerator = "NeedsBindAccelerator";
    K_PropertyKey = "PropertyKey"; K_OldState = "OldState"; K_IsInUse = "IsInUse"; K_Category = "Category"; K_YCbCrMatrixIndex = "YCbCr";
    em_create = fake_create; em_release = fake_release; em_lock = em_unlock = fake_lock; em_set_value = fake_set_value;
    em_copy_all = fake_copy_all; em_remove_value = fake_remove_value; em_use_inc = em_use_dec = fake_use; em_in_use = fake_in_use;
    em_cat_inc = em_cat_dec = fake_cat; em_cat_in_use = em_cat_other = fake_cat_in_use; ucb_unserialize = fake_ucb_unserialize; se_props = fake_se_props;
}
'''

MAIN = r'''
int main(void) {
    setup();
    struct fconn *dh = peer(1, 1), *a = peer(100, 1), *b = peer(200, 1);
    int mem, state;
    uint32_t x = create(a, -1);
    EXPECT(x != 0, 1);
    EXPECT(req(a, 4, x, 0, 0, NULL, NULL, NULL), 0);                       /* the creator holds it from create */
    EXPECT(guest_held(x), 1);                                              /* SEC-3280: a guest process holds it */
    EXPECT(cv_iosurface_guest_held(x), 0);                                 /* no server queue yet: never read */
    EXPECT(guest_held(0), 0); EXPECT(guest_held(0x7fffffff), 0);           /* no surface by that id */

    /* B by id: the unknown-id answer, no memory, no state; every method that names it likewise */
    EXPECT(req(b, 2, 0, x, 0, NULL, &mem, &state), NOT_FOUND); EXPECT(mem, 0); EXPECT(state, 0);
    for (uint64_t m = 4; m <= 30; m++) { EXPECT(req(b, m, x, 0, 0, NULL, &mem, &state), NOT_FOUND); EXPECT(state, 0); }
    EXPECT(req(b, 100, x, 0, 0, NULL, NULL, &state), NOT_FOUND); EXPECT(state, 0);
    EXPECT(req(b, 3, x, 0, 0, NULL, NULL, NULL), 0);                       /* a release from a non-holder frees nothing */
    EXPECT(refs_of(x), 1);
    EXPECT(refused_lookups, 1);

    /* DisplayHost by id (the compositor) */
    EXPECT(found(dh, x), 1); EXPECT(refs_of(x), 2);

    /* A hands B a port: B holds it, by id too, until it lets go */
    EXPECT(req(a, 14, x, 0, 0, NULL, NULL, NULL), 0);
    mach_port_t p = xget(last_reply, K_MachPort) ? (mach_port_t)xget(last_reply, K_MachPort)->u : 0;
    EXPECT(MACH_PORT_VALID(p), 1);
    EXPECT(req(b, 2, 0, x, p, NULL, &mem, NULL), NOT_FOUND);              /* an id with a port: the id lookup, gated */
    EXPECT(found_port(b, p), 1);
    EXPECT(found(b, x), 1); EXPECT(req(b, 4, x, 0, 0, NULL, NULL, NULL), 0);
    EXPECT(req(b, 3, x, 0, 0, NULL, NULL, NULL), 0); EXPECT(req(b, 3, x, 0, 0, NULL, NULL, NULL), 0);
    EXPECT(found(b, x), 0);

    /* a port finds its own surface only: B's port gives B's surface, never A's; a made-up port, nothing */
    uint32_t y = create(b, -1);
    EXPECT(req(b, 14, y, 0, 0, NULL, NULL, NULL), 0);
    mach_port_t q = xget(last_reply, K_MachPort) ? (mach_port_t)xget(last_reply, K_MachPort)->u : 0;
    EXPECT(q != p, 1);
    EXPECT(found_port(b, q), 1); EXPECT(reply_id(), y);
    EXPECT(found_port(a, p), 1); EXPECT(reply_id(), x);
    EXPECT(req(a, 3, x, 0, 0, NULL, NULL, NULL), 0);                       /* A gives back the reference that lookup took */
    EXPECT(found_port(b, 0x7777), 0);
    EXPECT(req(b, 3, y, 0, 0, NULL, NULL, NULL), 0); EXPECT(req(b, 3, y, 0, 0, NULL, NULL, NULL), 0);
    EXPECT(by_id(y), NULL);

    /* global only when asked */
    uint32_t g = create(a, 1), ng = create(a, 0);
    EXPECT(found(b, g), 1); EXPECT(found(b, ng), 0);
    EXPECT(req(b, 3, g, 0, 0, NULL, NULL, NULL), 0);

    /* a connection's pid is read once */
    struct fconn *b2 = peer(300, 1);
    EXPECT(found(b2, x), 0);
    b2->pid = 100;                                                         /* a later peer pid does not make it A */
    EXPECT(found(b2, x), 0);

    /* no context: no reference */
    struct fconn *nc = peer(100, 0);
    long before = refs_of(x);
    EXPECT(found(nc, x), 0); EXPECT(found_port(nc, p), 0); EXPECT(refs_of(x), before);   /* by port too (no gate there) */

    /* A goes: its rows go, so a process that reuses its pid holds nothing; DisplayHost's reference keeps x alive */
    conn_gone(a);
    struct fconn *a2 = peer(100, 1);
    EXPECT(by_id(x) != NULL, 1);
    EXPECT(guest_held(x), 0);                                              /* only DisplayHost holds x now: the tap tiles it */
    EXPECT(found(a2, x), 0);
    EXPECT(req(a2, 4, x, 0, 0, NULL, NULL, NULL), NOT_FOUND);
    EXPECT(by_id(g), NULL); EXPECT(by_id(ng), NULL);                       /* A's own surfaces went with it */

    /* the last holders go: every surface freed exactly once (ASan reports a double free) */
    conn_gone(dh); conn_gone(b); conn_gone(b2); conn_gone(a2);
    EXPECT(by_id(x), NULL);
    EXPECT(clients_live, 0);
    EXPECT(port_names_live(), 0);                                          /* no dead names left in DisplayHost */
    EXPECT(bad_releases, 0);
    if (last_reply) xpc_release(last_reply);
    free(dh); free(a); free(b); free(b2); free(a2); free(nc->ctx); free(nc);
    if (!failed) printf("server ok\n");
    return failed;
}
'''

CACHE_MAIN = r'''
/* ---- DisplayHost's own IOSurface objects. The framework's -initWithSurfaceID: and -initWithMachPort: look the surface up
 * on DisplayHost's connection, and its dealloc releases it there (method 3). ---- */
struct obj { int rc; uint32_t sid; int init; };
static struct fconn *DH, *A, *B;
static int objs_live, inits_by_id, inits_by_port;
static void (*before_insert)(void);   /* a message the server runs after it answered a lookup, before the cache insert */
static void *f_retain(void *o) { ((struct obj *)o)->rc++; return o; }
static void f_release(void *o) {
    struct obj *b = o; if (--b->rc) return;
    if (b->init) req(DH, 3, b->sid, 0, 0, NULL, NULL, NULL);
    free(b); objs_live--;
}
static void deferred_add(void *o) { if (ndeferred == 256) abort(); deferred[ndeferred++] = o; }
static void drain(void) { while (ndeferred) f_release(deferred[--ndeferred]); }   /* lc_q runs */
static void *alloc_obj(void) { struct obj *b = calloc(1, sizeof *b); b->rc = 1; objs_live++; return b; }
static void *f_init_id(void *self, void *cmd, uint32_t sid) {
    (void)cmd; inits_by_id++; f_release(self);
    int mem = 0; if (req(DH, 2, 0, sid, 0, NULL, &mem, NULL) || !mem) return NULL;
    struct obj *b = alloc_obj(); b->sid = (uint32_t)reply_id(); b->init = 1;
    if (before_insert) { void (*h)(void) = before_insert; before_insert = NULL; h(); }
    return b;
}
static void *f_init_port(void *self, void *cmd, mach_port_t p) {
    (void)cmd; inits_by_port++; f_release(self);
    int mem = 0; if (req(DH, 2, 0, 0, p, NULL, &mem, NULL) || !mem) return NULL;
    struct obj *b = alloc_obj(); b->sid = (uint32_t)reply_id(); b->init = 1; return b;
}
static struct obj *lookup_port(mach_port_t p) { return lc_init_with_port(alloc_obj(), (void *)"initWithMachPort:", p); }
static uint32_t sid_of(struct obj *o) { return o ? o->sid : 0; }
static void put(struct obj *o) { if (o) f_release(o); }
static int cache_n(void) { int n = 0; for (int i = 0; i < LC_MAX; i++) n += lc[i].obj != NULL; return n; }
static int cached(uint32_t id) { for (int i = 0; i < LC_MAX; i++) if (lc[i].obj && lc[i].id == id) return 1; return 0; }
static int live_surfaces(void) { int n = 0; for (struct surf *s = surfs; s; s = s->next) n++; return n; }
static mach_port_t port_of(struct fconn *c, uint32_t id) {
    req(c, 14, id, 0, 0, NULL, NULL, NULL); struct xent *e = xget(last_reply, K_MachPort); return e ? (mach_port_t)e->u : 0;
}
static uint32_t race_id;
static void app_releases(void) { EXPECT(req(A, 3, race_id, 0, 0, NULL, NULL, NULL), 0); }

int main(void) {
    setup();
    oc_retain = f_retain; oc_release = f_release; orig_init_with_id = f_init_id; orig_init_with_port = f_init_port;
    sel_init_with_id = (void *)"initWithSurfaceID:";
    q = (dispatch_queue_t)1;   /* the server queue: work sent to it runs inline here */
    DH = peer(1, 1); A = peer(100, 1); B = peer(200, 1);

    /* A's port names A's surface in DisplayHost: the first lookup goes by id (one server call), the second is a cache hit */
    uint32_t x = create(A, -1); mach_port_t px = port_of(A, x);
    unsigned long long s0 = served;
    struct obj *r1 = lookup_port(px);
    EXPECT(sid_of(r1), x); EXPECT(served - s0, 1); EXPECT(inits_by_id, 1); EXPECT(inits_by_port, 0);
    s0 = served;
    struct obj *r2 = lookup_port(px);
    EXPECT(r2 == r1, 1); EXPECT(served - s0, 0); EXPECT(cached(x), 1); EXPECT(refs_of(x), 2);
    put(r1); put(r2);
    EXPECT(refs_of(x), 2); EXPECT(cached(x), 1);                           /* A and the cache's object */

    /* a port that names no surface takes the old path and finds nothing; B's port gives B's surface, A's port still A's */
    EXPECT(lookup_port(0x7777) == NULL, 1); EXPECT(inits_by_port, 1);
    uint32_t y = create(B, -1); mach_port_t py = port_of(B, y);
    struct obj *ry = lookup_port(py); EXPECT(sid_of(ry), y); put(ry);
    struct obj *rx = lookup_port(px); EXPECT(sid_of(rx), x); put(rx);      /* y is first in the server's list now */
    EXPECT(inits_by_port, 1);

    /* A lets go: the entry goes at once, the surface once lc_q released the cache's object */
    EXPECT(req(A, 3, x, 0, 0, NULL, NULL, NULL), 0);
    EXPECT(cached(x), 0); EXPECT(ndeferred, 1);
    drain();
    EXPECT(by_id(x), NULL);

    /* SEC-2319 F1: A's release reaches the server after it answered DisplayHost's lookup and before the cache insert.
     * Once the render server lets go too, nothing may keep the surface. */
    uint32_t z = create(A, -1); mach_port_t pz = port_of(A, z);
    race_id = z; before_insert = app_releases;
    struct obj *rz = lookup_port(pz); EXPECT(sid_of(rz), z); put(rz); drain();
    EXPECT(cached(z), 0); EXPECT(by_id(z), NULL);

    /* the bound: 70 surfaces looked up while A holds them leave LC_MAX entries; A going frees every one */
    struct fconn *a1 = A; A = peer(101, 1);
    uint32_t ids[70];
    for (int i = 0; i < 70; i++) { ids[i] = create(A, -1); put(lookup_port(port_of(A, ids[i]))); }
    EXPECT(cache_n(), LC_MAX);
    conn_gone(A); drain();
    int alive = 0; for (int i = 0; i < 70; i++) alive += by_id(ids[i]) != NULL;
    EXPECT(alive, 0); EXPECT(cache_n(), 0);

    /* the race at an app's pace: 80 raced presents, then the app goes. Only B's y is left. */
    struct fconn *a2 = A; A = peer(102, 1);
    for (int i = 0; i < 80; i++) {
        uint32_t w = create(A, -1); mach_port_t pw = port_of(A, w);
        race_id = w; before_insert = app_releases; put(lookup_port(pw)); drain();
    }
    conn_gone(A); drain();
    EXPECT(live_surfaces(), 1);

    /* B goes: nothing is left, every object and surface freed exactly once (ASan reports a double free) */
    conn_gone(B); drain();
    EXPECT(live_surfaces(), 0); EXPECT(cache_n(), 0); EXPECT(objs_live, 0); EXPECT(clients_live, 0);
    EXPECT(port_names_live(), 0); EXPECT(bad_releases, 0);
    conn_gone(DH); conn_gone(a1);
    if (last_reply) xpc_release(last_reply);
    free(DH); free(a1); free(a2); free(A); free(B);
    if (!failed) printf("cache ok\n");
    return failed;
}
'''


CREATE_MAIN = r"""
int main(void) {
    setup();
    struct fconn *g = peer(100, 1), *dh = peer(1, 1);   /* a guest and DisplayHost itself (pid == getpid()) */

    EXPECT(cok(g, props_good()), 1);                                   /* a well-formed guest surface is created */

    { struct fdict *d = props_good(); setn(d, "IOSurfaceAllocSize", 16384); EXPECT(cok(g, d), 1); }     /* the exact size */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceAllocSize", 16383); EXPECT(cerr(g, d), BAD); }  /* one byte short: refused, not aborted */

    { struct fdict *d = props_good(); setn(d, "IOSurfaceWidth", 0);  EXPECT(cerr(g, d), BAD); }   /* zero geometry -> a zero allocation, which aborts */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceHeight", 0); EXPECT(cerr(g, d), BAD); }

    { struct fdict *d = props_good(); setv(d, "IOSurfacePixelFormat", CFSTR("nope")); EXPECT(cerr(g, d), BAD); }  /* a non-number where the framework calls unsignedIntValue */

    /* IOSurfaceAddress: a guest cannot name the buffer base (that would hand it DisplayHost memory); DisplayHost itself can */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceAddress", 0x4000); EXPECT(cerr(g, d), BAD); }
    { struct fdict *d = props_good(); setn(d, "IOSurfaceAddressRanges", 1); EXPECT(cerr(g, d), BAD); }
    { struct fdict *d = props_good(); setn(d, "IOSurfaceAddress", 0x4000); EXPECT(cok(dh, d), 1); }

    /* component arrays: at most four, equal lengths, numbers only */
    { const void *v4[] = { mknum(8), mknum(8), mknum(8), mknum(8) };
      struct fdict *d = props_good(); setv(d, "IOSurfacePlaneComponentBitDepths", mkarr(v4, 4)); EXPECT(cok(g, d), 1); }
    { const void *v5[] = { mknum(8), mknum(8), mknum(8), mknum(8), mknum(8) };
      struct fdict *d = props_good(); setv(d, "IOSurfacePlaneComponentBitDepths", mkarr(v5, 5)); EXPECT(cerr(g, d), BAD); }
    { const void *a2[] = { mknum(8), mknum(8) }, *a3[] = { mknum(8), mknum(8), mknum(8) };
      struct fdict *d = props_good(); setv(d, "IOSurfacePlaneComponentBitDepths", mkarr(a2, 2)); setv(d, "IOSurfacePlaneComponentNames", mkarr(a3, 3)); EXPECT(cerr(g, d), BAD); }
    { const void *bad[] = { CFSTR("x") };
      struct fdict *d = props_good(); setv(d, "IOSurfacePlaneComponentBitDepths", mkarr(bad, 1)); EXPECT(cerr(g, d), BAD); }

    /* PlaneInfo: an array of 1..PL_MAX dictionaries */
    { struct fdict *pd = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
      setn(pd, "IOSurfacePlaneWidth", 64); setn(pd, "IOSurfacePlaneHeight", 64); setn(pd, "IOSurfacePlaneBytesPerRow", 256); setn(pd, "IOSurfacePlaneSize", 16384);
      const void *one[] = { pd }; struct fdict *d = props_good(); setn(d, "IOSurfaceAllocSize", 16384); setv(d, "IOSurfacePlaneInfo", mkarr(one, 1)); EXPECT(cok(g, d), 1); CFRelease(pd); }
    { struct fdict *d = props_good(); setn(d, "IOSurfacePlaneInfo", 7); EXPECT(cerr(g, d), BAD); }         /* not an array */
    { const void *num = mknum(1); struct fdict *d = props_good(); setv(d, "IOSurfacePlaneInfo", mkarr(&num, 1)); EXPECT(cerr(g, d), BAD); }   /* an entry that is not a dict */
    { const void *many[21]; struct fdict *pds[21]; for (int i = 0; i < 21; i++) { pds[i] = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(pds[i], "IOSurfacePlaneWidth", 1); setn(pds[i], "IOSurfacePlaneHeight", 1); many[i] = pds[i]; }
      struct fdict *d = props_good(); setn(d, "IOSurfaceAllocSize", 1 << 20); setv(d, "IOSurfacePlaneInfo", mkarr(many, 21)); EXPECT(cerr(g, d), BAD); for (int i = 0; i < 21; i++) CFRelease(pds[i]); }   /* more than the client struct holds */

    /* what the framework still asserted on, or what its accessors would place outside the allocation */
#define PLANES(...) { struct fdict *d = props_good(), *p0 = CFDictionaryCreateMutable(NULL, 0, NULL, NULL), *p1 = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); const void *pa[2] = { p0, p1 }; \
      setn(p0, "IOSurfacePlaneWidth", 64); setn(p0, "IOSurfacePlaneHeight", 64); setn(p0, "IOSurfacePlaneBytesPerRow", 64); \
      setn(p1, "IOSurfacePlaneWidth", 32); setn(p1, "IOSurfacePlaneHeight", 32); setn(p1, "IOSurfacePlaneBytesPerElement", 2); setn(p1, "IOSurfacePlaneBytesPerRow", 64); \
      setn(d, "IOSurfaceBytesPerElement", 1); setn(d, "IOSurfacePixelFormat", 0x34323076); setv(d, "IOSurfacePlaneInfo", mkarr(pa, 2)); __VA_ARGS__; CFRelease(p0); CFRelease(p1); }
    { struct fdict *d = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(d, "IOSurfaceAllocSize", 4096); EXPECT(cok(g, d), 1); }   /* an allocation with no geometry */
    PLANES(EXPECT(cok(g, d), 1))                                                                        /* a plain 420v surface */
    PLANES(setn(d, "IOSurfaceAllocSize", 64 * 96); EXPECT(cok(g, d), 1))                               /* its exact size */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceBytesPerRow", 64); EXPECT(cerr(g, d), BAD); }   /* rows overlap, no AllocSize: the framework's own size is short of its requiredSize */
    { struct fdict *d = props_good(); setv(d, "IOSurfacePlaneWidth", CFSTR("x")); EXPECT(cerr(g, d), BAD); }   /* plane keys are parsed with no plane list too */
    PLANES(setn(p0, "IOSurfacePlaneElementWidth", 257); EXPECT(cerr(g, d), BAD))                       /* cut to 8 bits */
    PLANES(setn(p0, "IOSurfacePlaneElementWidth", 200); EXPECT(cerr(g, d), BAD))                       /* 128..255 a float clamps to 127: refused so the check and the framework read the same */
    PLANES(setn(p0, "IOSurfacePlaneBytesPerElement", 65537); EXPECT(cerr(g, d), BAD))                  /* cut to 16 bits */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceHeight", 65537); setn(d, "IOSurfaceBytesPerRow", 65536); setn(d, "IOSurfaceAllocSize", 16384); EXPECT(cerr(g, d), BAD); }   /* 2^32 bytes of rows */
    PLANES(setn(p1, "IOSurfacePlaneSize", 1); EXPECT(cerr(g, d), BAD))                                 /* a plane size short of its rows */
    PLANES(setn(p0, "IOSurfacePlaneOffset", 0x100000); setn(p1, "IOSurfacePlaneOffset", 4096); EXPECT(cerr(g, d), BAD))   /* a plane before the last one */
    PLANES(setn(p1, "IOSurfacePlaneOffset", 0x100000); setn(p1, "IOSurfacePlaneBase", 4096); EXPECT(cerr(g, d), BAD))     /* the base sizes it, the offset places it */
    PLANES(setn(d, "IOSurfacePixelFormat", 0x78343230); setn(p0, "IOSurfacePlaneOffset", 0x100000); setn(p1, "IOSurfacePlaneOffset", 4096); EXPECT(cerr(g, d), BAD))   /* the same, not a format the render server reads by plane */
    PLANES(setn(d, "IOSurfaceHeight", 20000); EXPECT(cerr(g, d), BAD))                                  /* the surface's own height over its planes */
    PLANES(setn(d, "IOSurfaceOffset", 0x100000); EXPECT(cerr(g, d), BAD))
    { struct fdict *d = props_good(); setn(d, "IOSurfacePixelFormat", 0x42475241); setn(d, "IOSurfaceBytesPerElement", 1); setn(d, "IOSurfaceHeight", 1); setn(d, "IOSurfaceBytesPerRow", 64); setn(d, "IOSurfaceAllocSize", 64); EXPECT(cerr(g, d), BAD); }   /* BGRA said to be one byte */

    /* three factors (height x width x element bytes) pass 2^64: BGRA, stride 4096 in the framework, 277 MB allocated, 284 GB of rows */
    { struct fdict *d = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(d, "IOSurfaceWidth", 256); setn(d, "IOSurfaceHeight", 69273665); setn(d, "IOSurfaceBytesPerElement", 1040187408); setn(d, "IOSurfacePixelFormat", 0x42475241); EXPECT(cerr(g, d), BAD); }

    /* width + extended pixels + element width pass 2^32: the framework makes a 4096-byte surface of 1024 rows of 4096 bytes */
    { struct fdict *d = CFDictionaryCreateMutable(NULL, 0, NULL, NULL), *p = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
      setn(d, "IOSurfaceWidth", 1024); setn(d, "IOSurfaceHeight", 1024); setn(d, "IOSurfaceBytesPerElement", 4);
      setn(p, "IOSurfacePlaneWidth", 0x7fffffff); setn(p, "IOSurfacePlaneExtendedPixelsOnRight", 0x7fffffff); setn(p, "IOSurfacePlaneElementWidth", 255); setn(p, "IOSurfacePlaneHeight", 1); setn(p, "IOSurfacePlaneOffset", 4096);
      const void *v[1] = {p}; CFDictionarySetValue(d, CFSTR("IOSurfacePlaneInfo"), mkarr(v, 1)); EXPECT(cerr(g, d), BAD); }

    /* refuse a dimension over GC_DIM_MAX (2^28), and a guest size/offset over GC_ALLOC_MAX (1 GiB), before any sum.
       group 1, dimensions: before this, a width of 2^29 with an equal element width made a tiny row and was accepted, then the
       framework used the raw width. */
    { struct fdict *d = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(d, "IOSurfaceWidth", 0x10000001); setn(d, "IOSurfaceElementWidth", 0x10000001); setn(d, "IOSurfaceHeight", 1); setn(d, "IOSurfaceBytesPerElement", 4); EXPECT(cerr(g, d), BAD); }   /* top-level width > 2^28 */
    { struct fdict *pd = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(pd, "IOSurfacePlaneWidth", 0x10000001); setn(pd, "IOSurfacePlaneElementWidth", 127); setn(pd, "IOSurfacePlaneBytesPerElement", 1); setn(pd, "IOSurfacePlaneHeight", 1);
      const void *v[1] = {pd}; struct fdict *d = props_good(); setn(d, "IOSurfaceHeight", 0); setv(d, "IOSurfacePlaneInfo", mkarr(v, 1)); EXPECT(cerr(g, d), BAD); CFRelease(pd); }   /* plane width > 2^28 */
    /* group 2, guest sizes/offsets: a plane list with a zero top-level height makes gc_fits ignore the surface offset, so only the
       offset cap refuses it. */
    { struct fdict *pd = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(pd, "IOSurfacePlaneWidth", 64); setn(pd, "IOSurfacePlaneHeight", 64); setn(pd, "IOSurfacePlaneBytesPerRow", 256); setn(pd, "IOSurfacePlaneSize", 16384);
      const void *v[1] = {pd}; struct fdict *d = props_good(); setn(d, "IOSurfaceHeight", 0); setn(d, "IOSurfaceAllocSize", 16384); setv(d, "IOSurfacePlaneInfo", mkarr(v, 1)); setn(d, "IOSurfaceOffset", 0x40000001); EXPECT(cerr(g, d), BAD); CFRelease(pd); }   /* surface offset > 1 GiB */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceAllocSize", 0x40000001); EXPECT(cerr(g, d), BAD); }   /* guest alloc size > 1 GiB */
    { struct fdict *pd = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(pd, "IOSurfacePlaneWidth", 64); setn(pd, "IOSurfacePlaneHeight", 64); setn(pd, "IOSurfacePlaneBytesPerRow", 256); setn(pd, "IOSurfacePlaneSize", 16384);
      const void *v[1] = {pd}; struct fdict *d = props_good(); setn(d, "IOSurfaceHeight", 0); setn(d, "IOSurfaceAllocSize", 16384); setv(d, "IOSurfacePlaneInfo", mkarr(v, 1)); setn(d, "IOSurfaceBytesPerRow", 0x40000001); EXPECT(cerr(g, d), BAD); CFRelease(pd); }   /* bytes per row > 1 GiB: with a plane list and a zero surface height the row cap is the only check that sees it */

    /* the render server samples a surface without a plane list, or with one plane, in the texel format its client names: up to 16 bytes, as long as the stride (the plane's, for
       one plane) holds a row of them. Only the last row can then leave the allocation, so it needs a whole stride too. */
    for (int long_last_row = 0; long_last_row < 2; long_last_row++) {
      struct fdict *d = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); setn(d, "IOSurfaceWidth", 16384); setn(d, "IOSurfaceHeight", 2); setn(d, "IOSurfaceBytesPerElement", 1); setn(d, "IOSurfacePixelFormat", 0x52476641);
      setn(d, "IOSurfaceBytesPerRow", 262144); setn(d, "IOSurfaceAllocSize", 262144 + (long_last_row ? 262144 : 16384)); if (long_last_row) EXPECT(cok(g, d), 1); else EXPECT(cerr(g, d), BAD); }
#define ONE_PLANE(...) { struct fdict *d = props_good(), *p = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); const void *v[1] = { p }; setn(d, "IOSurfaceAllocSize", 16384); \
      setn(p, "IOSurfacePlaneWidth", 64); setn(p, "IOSurfacePlaneHeight", 64); setn(p, "IOSurfacePlaneBytesPerRow", 256); setv(d, "IOSurfacePlaneInfo", mkarr(v, 1)); __VA_ARGS__; CFRelease(p); }
    ONE_PLANE(EXPECT(cok(g, d), 1))
    ONE_PLANE(setn(p, "IOSurfacePlaneWidth", 63); EXPECT(cerr(g, d), BAD))                               /* a plane narrower than the surface */
    ONE_PLANE(setn(d, "IOSurfaceHeight", 1); setn(d, "IOSurfaceOffset", 15360); setn(p, "IOSurfacePlaneHeight", 1); setn(p, "IOSurfacePlaneBytesPerRow", 2048); EXPECT(cerr(g, d), BAD))   /* a plane stride the surface's last row does not hold */
    ONE_PLANE(setn(p, "IOSurfacePlaneHeight", 1); setn(p, "IOSurfacePlaneOffset", 4096); EXPECT(cerr(g, d), BAD))   /* the surface's rows from the plane's own offset */

    /* 'b3a8': the alpha of a pixel is read from the second plane by the surface's own width and height */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceBytesPerElement", 8); setn(d, "IOSurfacePixelFormat", 0x62336138); EXPECT(cerr(g, d), BAD); }   /* no second plane */
    /* with two or more planes a client can name that format for a surface of any other: both planes are then read by the surface's own size, if the strides allow it */
#define COLOR_ALPHA(...) { struct fdict *d = props_good(), *p0 = CFDictionaryCreateMutable(NULL, 0, NULL, NULL), *p1 = CFDictionaryCreateMutable(NULL, 0, NULL, NULL); const void *pa[2] = { p0, p1 }; \
      setn(d, "IOSurfaceWidth", 16); setn(d, "IOSurfaceBytesPerRow", 64); setn(d, "IOSurfaceAllocSize", 8192); setn(p0, "IOSurfacePlaneWidth", 16); setn(p0, "IOSurfacePlaneHeight", 64); setn(p0, "IOSurfacePlaneBytesPerElement", 4); \
      setn(p1, "IOSurfacePlaneWidth", 16); setn(p1, "IOSurfacePlaneHeight", 64); setn(p1, "IOSurfacePlaneBytesPerRow", 16); setv(d, "IOSurfacePlaneInfo", mkarr(pa, 2)); __VA_ARGS__; CFRelease(p0); CFRelease(p1); }
    static const uint32_t named[] = { 0x62336138, 0x42475241, 0x78343230, 0x52476641, 0 };   /* b3a8, BGRA, x420, RGfA, none */
    for (unsigned i = 0; i < 5; i++) {
      COLOR_ALPHA(setn(d, "IOSurfacePixelFormat", named[i]); EXPECT(cok(g, d), 1))
      COLOR_ALPHA(setn(d, "IOSurfacePixelFormat", named[i]); setn(p1, "IOSurfacePlaneHeight", 1); setn(p1, "IOSurfacePlaneBytesPerRow", 1024); EXPECT(cerr(g, d), BAD))    /* an alpha plane of one row */
      COLOR_ALPHA(setn(d, "IOSurfacePixelFormat", named[i]); setn(p0, "IOSurfacePlaneHeight", 1); setn(p0, "IOSurfacePlaneBytesPerRow", 1024); EXPECT(cerr(g, d), BAD)) }  /* a color plane of one row */
    COLOR_ALPHA(setn(d, "IOSurfaceWidth", 1024); setn(d, "IOSurfaceHeight", 1); setn(d, "IOSurfaceBytesPerRow", 4096); setn(d, "IOSurfaceAllocSize", 4096); setn(p0, "IOSurfacePlaneWidth", 1024); setn(p0, "IOSurfacePlaneHeight", 1);
      setn(p1, "IOSurfacePlaneHeight", 1); setn(p1, "IOSurfacePlaneOffset", 0); EXPECT(cerr(g, d), BAD))   /* five bytes a pixel, not four */
    PLANES(setn(d, "IOSurfaceHeight", 256); setn(p0, "IOSurfacePlaneHeight", 256); setn(p1, "IOSurfacePlaneHeight", 128); EXPECT(cok(g, d), 1))   /* 420v strides are too short for it: not read so */
    PLANES(setn(d, "IOSurfaceWidth", 2); setn(d, "IOSurfaceHeight", 2); setn(p0, "IOSurfacePlaneWidth", 2); setn(p0, "IOSurfacePlaneHeight", 2); setn(p1, "IOSurfacePlaneWidth", 1); setn(p1, "IOSurfacePlaneHeight", 1); EXPECT(cok(g, d), 1))   /* 2x2: past its planes, inside its page */

    /* a surface drawn into: the formats it takes have their own sizes too */
    { static const struct { uint32_t f; int bpe, w; } t[] = { { 0x4c353535, 1, 64 }, { 0x4c353635, 1, 64 }, { 0x4c303038, 0, 128 } };   /* L555, L565, L008 */
      for (unsigned i = 0; i < 3; i++) { struct fdict *d = props_good(); setn(d, "IOSurfacePixelFormat", t[i].f); setn(d, "IOSurfaceBytesPerElement", t[i].bpe); setn(d, "IOSurfaceWidth", t[i].w); setn(d, "IOSurfaceHeight", 1);
        setn(d, "IOSurfaceBytesPerRow", 64); setn(d, "IOSurfaceAllocSize", 64); EXPECT(cerr(g, d), BAD); } }

    /* what a serialized blob may hold (0x80000000 = end of a collection, 0c = a reference to an earlier object) */
    { static uint32_t w[4096];
#define BLOB(want, ...) { uint32_t b[] = { 0xd3, __VA_ARGS__ }; EXPECT(gc_blob_ok(b, sizeof b / 4), want); }
      BLOB(1, 0x81000001, 0x08000002, 'k', 0x8b000001)                                                     /* {k: true} */
      BLOB(1, 0x81000002, 0x08000002, 'k', 0x02000001, 0x8b000001, 0x08000002, 'l', 0x8c000002)            /* {k: [true], l: the same array} */
      BLOB(0, 0x01000001, 0x08000002, 'k', 0x8b000001, 0x8b000001)                                                     /* the top collection has no end bit */
      BLOB(0, 0x81000001, 0x08000002, 'k', 0x82000001, 0x8c000002)                                         /* an array that holds itself */
      BLOB(0, 0x81000001, 0x08000002, 'k', 0x83000001, 0x8b000001)                                         /* a set */
      BLOB(0, 0x81000001, 0x08000002, 'k', 0x8a000008, 0)                                                  /* data past the end */
      BLOB(0, 0x81000001, 0x08000002, 'k', 0x8c000007)                                                     /* a reference to nothing */
      for (int n = 30; n <= 4000; n = n == 30 ? 31 : n == 31 ? 32 : 4000) {   /* {k: [[...true]]}, n arrays */
          size_t l = 0; w[l++] = 0xd3; w[l++] = 0x81000001; w[l++] = 0x08000002; w[l++] = 'k'; for (int i = 0; i < n; i++) w[l++] = 0x82000001; w[l++] = 0x8b000001;
          EXPECT(gc_blob_ok(w, l), n < 32); if (n == 4000) break; }
      { size_t l = 0; w[l++] = 0xd3; w[l++] = 0x82000028; w[l++] = 0x02000001; w[l++] = 0x0b000001 | 0x80000000;   /* [[true], [ref 1], [ref 3] ...]: each holds the one before */
        for (int i = 1; i < 40; i++) { w[l++] = 0x02000001 | (i == 39 ? 0x80000000 : 0); w[l++] = 0x8c000000 | (i == 1 ? 1 : i + 1); } EXPECT(gc_blob_ok(w, l), 0); } }

    { static uint32_t w[256];   /* {k: [[true], [ref, ref] ...]}: n doublings */
      for (int n = 12; n <= 29; n += 17) { size_t l = 0; w[l++] = 0xd3; w[l++] = 0x81000001; w[l++] = 0x08000002; w[l++] = 'k'; w[l++] = 0x82000000 | (n + 1); w[l++] = 0x02000001; w[l++] = 0x8b000001;
          for (int i = 0; i < n; i++) { uint32_t to = i ? 4 + i : 3; w[l++] = 0x02000002 | (i == n - 1 ? 0x80000000 : 0); w[l++] = 0x0c000000 | to; w[l++] = 0x8c000000 | to; }
          EXPECT(gc_blob_ok(w, l), n == 12); } }
    { BLOB(0, 0x81000001, 0x08000002, 'k', 0x82ffffff, 0x8b000001)                                         /* an array of 16M entries with one */
      BLOB(0, 0x81000001, 0x08000002, 'k', 0x0b000001, 0x08000002, 'l', 0x8b000001)                        /* two entries in a dictionary of one */
      BLOB(0, 0x81000002, 0x08000002, 'k', 0x8b000001) }                                                   /* one in a dictionary of two */

    /* resource ceiling: one surface over 1 GiB is refused */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceWidth", 0x4000); setn(d, "IOSurfaceHeight", 0x4000); EXPECT(cok(g, d), 1); }   /* exactly 1 GiB */
    { struct fdict *d = props_good(); setn(d, "IOSurfaceWidth", 0x4000); setn(d, "IOSurfaceHeight", 0x8000); EXPECT(cerr(g, d), BAD); } /* 2 GiB */

    /* a malformed serialized properties blob is refused cleanly (de_props_safe returns NULL), never handed to
     * the framework wrapper that aborts DisplayHost. Over the length cap, and a short/garbage blob, both answer unknown-id. */
    { struct xdict *m = xnew(0); xpc_dictionary_set_uint64(m, K_Method, 2);
      static char big[300 * 1024]; xpc_dictionary_set_data(m, K_PropertiesDictionary, big, sizeof big);   /* over GC_PROPS_MAX */
      handle(g, m); EXPECT(xpc_dictionary_get_uint64(last_reply, K_ErrorCode), NOT_FOUND); xpc_release(m); }
    { struct xdict *m = xnew(0); xpc_dictionary_set_uint64(m, K_Method, 2);
      char junk[3] = {1, 2, 3}; xpc_dictionary_set_data(m, K_PropertiesDictionary, junk, sizeof junk);   /* not a valid serialization */
      handle(g, m); EXPECT(xpc_dictionary_get_uint64(last_reply, K_ErrorCode), NOT_FOUND); xpc_release(m); }

    conn_gone(g); conn_gone(dh);
    if (last_reply) xpc_release(last_reply);
    free(g->ctx); free(g); free(dh->ctx); free(dh);
    if (clients_live != 0) { printf("line %d: clients_live = %d, want 0\n", __LINE__, clients_live); failed = 1; }
    if (!failed) printf("create ok\n");
    return failed;
}
"""


OWN_MAIN = r"""
/* ---- the road by message: what the framework's call does today, and own_send's way out ---- */
static int by_message, pools;
xpc_object_t xpc_dictionary_create(const void *k, const void *v, size_t n) { (void)k; (void)v; (void)n; EXPECT(on_q, 1); return xnew(1); }   /* own_on_q's */
void *objc_autoreleasePoolPush(void) { pools++; return &pools; }
void objc_autoreleasePoolPop(void *p) { EXPECT(p == &pools, 1); pools--; }
static struct fconn *client;   /* DisplayHost's end of its connection: another object than the server's end (self_conn) */
static xpc_object_t xpc_connection_send_message_with_reply_sync(xpc_connection_t c, xpc_object_t m) {
    EXPECT(c == client, 1); by_message++;
    if (!self_conn) return NULL;
    handle(self_conn, m); return xpc_retain(last_reply);
}
OWN_SEND

static struct xdict *ask(uint64_t method, uint32_t id, uint64_t lookup, mach_port_t port, CFTypeRef props) {
    struct xdict *m = xnew(0);
    xpc_dictionary_set_uint64(m, K_Method, method);
    if (id) xpc_dictionary_set_uint64(m, K_SurfaceID, id);
    if (lookup) xpc_dictionary_set_uint64(m, K_LookupID, lookup);
    if (port) xpc_dictionary_set_mach_send(m, K_MachPort, port);
    if (props) { struct blob b = {0xd3, 0x8a000008, props}; xpc_dictionary_set_data(m, K_PropertiesDictionary, &b, sizeof b); }
    return m;
}
/* one request of DisplayHost's by the new road; the reply is the caller's to release, as the framework does */
static struct xdict *own(uint64_t method, uint32_t id, uint64_t lookup, mach_port_t port, CFTypeRef props) {
    struct xdict *m = ask(method, id, lookup, port, props), *r = own_send(client, m); xpc_release(m); return r;
}
static long own_err(uint64_t method, uint32_t id) { struct xdict *r = own(method, id, 0, 0, NULL); long e = r ? (long)xpc_dictionary_get_uint64(r, K_ErrorCode) : -1; xpc_release(r); return e; }
static struct fdict *pic;   /* one set of properties for every picture */
static uint32_t own_create(void) {
    struct xdict *r = own(2, 0, 0, 0, pic);
    struct xent *e = xget(r, K_SurfaceState); uint32_t id = e && xget(r, K_MemoryObject) ? *(const uint32_t *)((const char *)e->obj + 4) : 0;
    xpc_release(r); return id;
}
/* DisplayHost lets a surface go: the framework sends that without waiting, so it is a message that arrives later, in order */
enum { LATE = 256 };
static uint32_t lateq[LATE]; static unsigned late_in, late_out;
static void let_go(uint32_t id) { EXPECT(late_in - late_out < LATE, 1); lateq[late_in++ % LATE] = id; }
static void deliver(void) {
    struct xdict *m = ask(3, lateq[late_out++ % LATE], 0, 0, NULL); handle(self_conn, m); xpc_release(m);
    EXPECT(xpc_dictionary_get_uint64(last_reply, K_ErrorCode), 0);
}
static int live(void) { int n = 0; for (struct surf *s = surfs; s; s = s->next) n++; return n; }
/* the two replies carry the same keys and the same values; a state (512 bytes of the surface) differs only in the id, bytes 4 to 7 */
static int same_reply(struct xdict *a, struct xdict *b) {
    if (a->n != b->n) return 0;
    for (int i = 0; i < a->n; i++) {
        struct xent *x = &a->e[i], *y = xget(b, x->k);
        if (!y || x->kind != y->kind || x->len != y->len) return 0;
        if (x->kind != V_PORT && x->u != y->u) return 0;
        if (x->kind == V_DATA) for (size_t k = 0; k < x->len; k++)
            if (!(x->k == K_SurfaceState && k >= 4 && k < 8) && ((const char *)x->obj)[k] != ((const char *)y->obj)[k]) return 0;
    }
    return 1;
}

int main(void) {
    setup(); q = (dispatch_queue_t)1; pic = props_good();
    struct fconn *a = peer(100, 1), *b = peer(200, 1), *dh = NULL; client = peer(400, 0);

    /* before DisplayHost's connection is there, the message goes out as it does today */
    { struct xdict *m = ask(2, 0, 0, 0x7777, NULL); EXPECT(own_send(client, m) == NULL, 1); xpc_release(m); }
    EXPECT(by_message, 1); EXPECT(own_answered, 0); EXPECT(live(), 0);
    dh = peer(1, 1); EXPECT(self_conn == dh, 1); by_message = 0;

    /* every method but the release, right or refused, answers the same by both roads and leaves the same counts */
    for (uint64_t m = 4; m <= 31; m++) {
        uint32_t x = create(dh, -1), y = own_create();
        EXPECT(x != 0 && y != 0, 1); EXPECT(refs_of(x), 1); EXPECT(refs_of(y), 1);
        req(dh, m, x, 0, 0, NULL, NULL, NULL);
        struct xdict *r = own(m, y, 0, 0, NULL);
        if (!same_reply(last_reply, r)) { EXPECT(m, -1); }
        EXPECT(refs_of(y), refs_of(x)); EXPECT((long)CFDictionaryGetCount(((struct conn *)dh->ctx)->refs), 2);
        EXPECT(iosl_holds(&by_id(y)->holders, 1), iosl_holds(&by_id(x)->holders, 1));
        EXPECT(by_id(y)->port != 0, by_id(x)->port != 0);
        if (m == 15) req(dh, 16, x, 0, 0, NULL, NULL, NULL), own_err(16, y);
        let_go(x); let_go(y); deliver(); deliver();
        xpc_release(r);
        EXPECT(by_id(x), NULL); EXPECT(by_id(y), NULL);
    }
    EXPECT(own_err(4, 0x7fffffff), NOT_FOUND);                             /* an id that names nothing */
    EXPECT(by_message, 0); EXPECT(live(), 0); EXPECT(clients_live, 0); EXPECT(port_names_live(), 0); EXPECT(pools, 0);

    /* a surface of an app is DisplayHost's to look up, and stays one app's from another */
    uint32_t w = create(a, -1);
    { struct xdict *r = own(2, 0, w, 0, NULL); EXPECT(xget(r, K_MemoryObject) != NULL, 1); xpc_release(r); }
    EXPECT(refs_of(w), 2); EXPECT(found(b, w), 0); let_go(w); EXPECT(refs_of(w), 2); deliver(); EXPECT(refs_of(w), 1);
    EXPECT(req(a, 3, w, 0, 0, NULL, NULL, NULL), 0); EXPECT(live(), 0);

    /* 1,000 pictures an app takes of a view: DisplayHost makes the memory, draws, hands it over and lets go; the app shows it. DisplayHost's
     * release arrives up to 7 pictures later, so the next requests come before it and the app may have let go already. */
    unsigned long long before = own_answered, asked = 0;
    for (int i = 0; i < 1000; i++) {
        uint32_t id = own_create(); asked++;
        EXPECT(id != 0, 1); EXPECT(live(), late_in - late_out + 1);        /* the new one, and those whose release is on its way */
        EXPECT(own_err(15, id), 0); EXPECT(own_err(4, id), 0); EXPECT(own_err(5, id), 0); EXPECT(own_err(16, id), 0); asked += 4;
        struct xdict *r = own(14, id, 0, 0, NULL); asked++;
        mach_port_t p = xget(r, K_MachPort) ? (mach_port_t)xget(r, K_MachPort)->u : 0; xpc_release(r);
        unsigned long long s0 = served;
        EXPECT(found_port(a, p), 1); EXPECT(served - s0, 1);               /* the app goes the full road: one request served */
        let_go(id); EXPECT(refs_of(id), 2);
        for (int n = i % 3 ? 0 : i % 8 + 1; n > 0 && late_in != late_out; n--) deliver();
        while (late_in - late_out > 7) deliver();
        int on_way = 0; for (unsigned k = late_out; k != late_in; k++) on_way |= lateq[k % LATE] == id;
        EXPECT(refs_of(id), 1 + on_way);                                   /* the memory lives as long as the app holds it */
        EXPECT(req(a, 4, id, 0, 0, NULL, NULL, NULL), 0);
        if (i % 2) { EXPECT(found_port(b, p), 1); }                        /* another process has it from the app too */
        EXPECT(req(a, 3, id, 0, 0, NULL, NULL, NULL), 0);
        if (i % 2) { EXPECT(req(b, 4, id, 0, 0, NULL, NULL, NULL), 0); EXPECT(req(b, 3, id, 0, 0, NULL, NULL, NULL), 0); }
        EXPECT(by_id(id) != NULL, on_way); EXPECT(live(), late_in - late_out);   /* everybody let go: alive only until the release arrives */
        if (failed) return 1;   /* one bad round says it */
    }
    while (late_in != late_out) deliver();
    EXPECT(own_answered - before, asked); EXPECT(by_message, 0); EXPECT((long)CFDictionaryGetCount(((struct conn *)dh->ctx)->refs), 0);   /* nor on its connection */
    EXPECT(live(), 0); EXPECT(clients_live, 0); EXPECT(port_names_live(), 0); EXPECT(bad_releases, 0); EXPECT(pools, 0);
    EXPECT((long)CFDictionaryGetCount(((struct conn *)a->ctx)->refs), 0);

    /* a lookup that comes before a release sent earlier: the surface is not gone in between */
    { uint32_t v = own_create(); let_go(v); struct xdict *r = own(2, 0, v, 0, NULL); EXPECT(xget(r, K_MemoryObject) != NULL, 1); xpc_release(r);
      deliver(); EXPECT(refs_of(v), 1); let_go(v); deliver(); EXPECT(by_id(v), NULL); }

    /* an app that dies with a picture in its hands: the memory goes with it */
    uint32_t z = own_create(); struct xdict *r = own(14, z, 0, 0, NULL); mach_port_t pz = (mach_port_t)xget(r, K_MachPort)->u; xpc_release(r);
    EXPECT(found_port(a, pz), 1); let_go(z); conn_gone(a); EXPECT(clients_live, 1); deliver(); EXPECT(clients_live, 0);

    /* DisplayHost's connection gone: by message again */
    conn_gone(dh); before = own_answered; by_message = 0;
    EXPECT(own_err(4, 0x7fffffff), NOT_FOUND); EXPECT(by_message, 1); EXPECT(own_answered, before);
    conn_gone(b); CFRelease(pic);
    if (last_reply) xpc_release(last_reply);
    free(dh); free(a); free(b); free(client);
    if (!failed) printf("own ok\n");
    return failed;
}
"""


def cut(pattern, text, what):
    m = re.search(pattern, text, re.S)
    if not m:
        raise AssertionError('%s not found in iosurface_remote.c' % what)
    return m.group(1)


def server_parts(src):
    """The server's declarations and the functions under test, verbatim."""
    return '\n'.join([
        cut(r'\n(static IOSClient \(\*em_create\).*?static const char \*K_YCbCrMatrixIndex;\n)', src, 'declarations'),
        cut(r'\n(enum \{ ST_OFF = .*?\n#define LOG_REFUSAL\(.*?\n)', src, 'surface structs and globals'),
        cut(r'\n(static int peer_pid\(.*?\nstatic void conn_gone\(.*?\n\}\n)', src, 'connection functions'),
        cut(r'\n(static struct surf \*surf_new\(.*?\nstatic void handle\(.*?\n\}\n)', src, 'surf_new, answer and handle'),
        cut(r'\n(struct guest_ask \{.*?\nint cv_iosurface_guest_held\(uint32_t id\) \{.*?\n\}\n)', src.replace(
            '__attribute__((visibility("default"))) int cv_iosurface_guest_held', 'int cv_iosurface_guest_held'), 'cv_iosurface_guest_held'),
    ])


def lookup_cache(src):
    """DisplayHost's lookup cache (the C83 id cache and #2319's port path), verbatim but for its queue hand-offs: work sent
    to the server queue q runs inline (the test is that queue), and lc_q's releases wait in a list until drain()."""
    lc = cut(r'\n(typedef void \*ocid;.*?\nstatic void lc_drop_if_unshared\(uint32_t id\) \{.*?\n\}\n)', src, 'lookup cache')

    def inline(m):
        queue, body = m.group(1), m.group(2)
        if queue == 'q':
            return '{ %s }' % body
        if queue == 'lc_q':
            return '{ %s }' % body.replace('oc_release(', 'deferred_add(')
        raise AssertionError('lookup cache: work sent to an unknown queue: ' + queue)
    lc, n = re.subn(r'dispatch_(?:a?sync)\((\w+), \^\{ (.*?) \}\);', inline, lc)
    if n < 2 or re.search(r'dispatch_a?sync\(|\^\{', lc):
        raise AssertionError('lookup cache: a queue hand-off the test does not model')
    return ('#include <pthread.h>\n#define __block\nstatic void *deferred[256]; static int ndeferred;\n'
            'static void deferred_add(void *o);\n' + lc)


def cc():
    for name in ('cc', 'clang', 'gcc'):
        if shutil.which(name):
            return name
    return None


def build_run(server_src, header_text, cache=False, main_src=None):
    compiler = cc()
    if not compiler:
        raise unittest.SkipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / 'iosurface_ledger.h').write_text(header_text)
        prelude, main = PRELUDE, HELPERS + (main_src or MAIN)
        if cache:   # the real lc_drop_if_unshared instead of the stub
            stub = 'static int lc_drops;\nstatic void lc_drop_if_unshared(uint32_t id) { (void)id; lc_drops++; }\n'
            prelude, main = PRELUDE.replace(stub, ''), lookup_cache(server_src) + HELPERS + CACHE_MAIN
            if prelude == PRELUDE:
                raise AssertionError('the lc_drop_if_unshared stub moved')
        (d / 't.c').write_text(prelude + server_parts(server_src) + main)
        b = subprocess.run([compiler, '-std=gnu11', '-w', '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                            '-I', str(d), str(d / 't.c'), '-o', str(d / 't')], capture_output=True, text=True, timeout=120)
        if b.returncode:
            return 'build', b.stderr[-3000:]
        env = dict(os.environ, ASAN_OPTIONS='exitcode=99', UBSAN_OPTIONS='exitcode=98:halt_on_error=1')
        r = subprocess.run([str(d / 't')], capture_output=True, text=True, timeout=60, env=env)
        return r.returncode, r.stdout + r.stderr


class ServerTest(unittest.TestCase):
    def test_two_apps(self):
        rc, out = build_run(SERVER.read_text(), HEADER.read_text())
        self.assertEqual(rc, 0, out)
        self.assertIn('server ok', out)

    def test_mutations_fail(self):
        src, header = SERVER.read_text(), HEADER.read_text()
        gate = 'if (s && !iosl_may_lookup_id(&s->holders, conn_pid(conn), s->global, conn_pid(conn) == getpid())) {'
        mutations = {
            'no lookup gate': (src.replace(gate, 'if (0) {'), header),
            'lookup again after the gate': (src.replace('        else if (MACH_PORT_VALID(mp)) s = by_port(mp);',
                                                        '        if (!s && lid) s = by_id((uint32_t)lid);\n        else if (MACH_PORT_VALID(mp)) s = by_port(mp);'), header),
            'port wins over the id': (src.replace('        if (lid) { s = by_id((uint32_t)lid);', '        if (lid && !MACH_PORT_VALID(mp)) { s = by_id((uint32_t)lid);'), header),
            'no holder guard': (src.replace('if (s && iosl_holder_method(method) && !iosl_holds(&s->holders, conn_pid(conn))) {', 'if (0) {'), header),
            'holder guard for use counts only': (src, header.replace('return m >= 4;', 'return m >= 15 && m <= 25;')),
            'rows kept when a connection goes': (src.replace('if (s) { struct iosl_holder gone; iosl_ref(&s->holders, pid, -(long)(intptr_t)vs[i], &gone);', 'if (0) { struct iosl_holder gone; iosl_ref(&s->holders, pid, -(long)(intptr_t)vs[i], &gone);'), header),
            'pid read every time': (src.replace('if (cx && cx->pid <= 0) cx->pid = peer_pid(c);', 'if (cx) cx->pid = peer_pid(c);'), header),
            'creator gets no row': (src.replace('        s->refs++; conn_ref(conn, s, 1);', '        s->refs++; if (lid || MACH_PORT_VALID(mp)) conn_ref(conn, s, 1);'), header),
            'every surface global': (src.replace('== kCFBooleanTrue) { s->global = 1; globals++; }', ') { s->global = 1; globals++; }'), header),
            'compositor is anyone': (src.replace('conn_pid(conn) == getpid()))', '1))'), header),
            'tap: DisplayHost is a guest': (src, header.replace('h->row[i].pid > 0 && h->row[i].pid != self && h->row[i].refs > 0', 'h->row[i].pid > 0 && h->row[i].refs > 0')),
            'tap: the server answers for any id': (src.replace('g->held = s && iosl_guest_held(&s->holders, getpid());', 'g->held = s != NULL;'), header),
            'tap: asked with no server': (src.replace('    if (!q || !id) return 0;\n    struct guest_ask', '    if (!id) return 0;\n    struct guest_ask'), header),
            'any port finds the first surface with a port': (src.replace('if (s->port && s->port == p) return s;', 'if (s->port) return s;'), header),
            'no context check': (src.replace('if (!xpc_connection_get_context(conn)) { err = IOS_NOT_FOUND; break; }', ''), header),
            'release by anyone': (src.replace('if (s && !conn_holds_ref(conn, s->id)) {', 'if (0) {'), header),
            'send right kept when the surface goes': (src.replace('mach_port_deallocate(mach_task_self(), s->port); ', ''), header),
            'send right dropped twice': (src.replace('mach_port_deallocate(mach_task_self(), s->port); ', 'mach_port_deallocate(mach_task_self(), s->port); ' * 2), header),
        }
        for name, (s, h) in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual((s, h), (src, header), 'mutation did not apply: ' + name)
                rc, out = build_run(s, h)
                # caught = an expectation failed (a sanitizer stop alone does not count; one may follow a failure)
                self.assertNotEqual(rc, 'build', 'mutation did not build: %s\n%s' % (name, out))
                self.assertRegex(out, r'(?m)^line \d+: ', 'mutation not caught by an expectation: %s\n%s' % (name, out))



class CreateCheckTest(unittest.TestCase):
    """guest_create_check validates the create properties a guest controls before IOSurfaceClientCreate_Emulated
    sees them, so a malformed dictionary is refused with kIOReturnBadArgument instead of overrunning the client struct,
    handing back DisplayHost memory, or aborting DisplayHost."""

    def test_create_checks(self):
        rc, out = build_run(SERVER.read_text(), HEADER.read_text(), main_src=CREATE_MAIN)
        self.assertEqual(rc, 0, out)
        self.assertIn('create ok', out)

    def test_fuzz_against_model(self):
        """run guest_create_check against a reference model of the framework's create/plane parse over a short,
        fixed-seed stream of dictionaries. The model (iosurface_fuzz_model.c) returns non-zero if the checker ever accepts a
        dictionary the framework would abort on, overrun the client struct with, or whose rows/planes fall outside the
        allocation; ASan/UBSan (99/98) catch a fault in the checker itself. 0/0/0 on all 'ACCEPTED but ...' lines."""
        model = (HERE / 'iosurface_fuzz_model.c').read_text()
        rc, out = build_run(SERVER.read_text(), HEADER.read_text(), main_src=model)
        self.assertNotEqual(rc, 'build', out)
        self.assertEqual(rc, 0, 'checker accepted a dictionary the framework aborts on or reads out of bounds:\n' + out)
        for bad in ('ACCEPTED but framework aborts', 'ACCEPTED but struct overrun', 'ACCEPTED, created, OOB'):
            for line in out.splitlines():
                if line.strip().endswith(bad) or (bad in line and line.strip()[0].isdigit()):
                    self.assertEqual(line.split()[0], '0', line)

    def test_create_mutations_fail(self):
        src, header = SERVER.read_text(), HEADER.read_text()
        mutations = {
            'no address guard': src.replace('    if (!from_self) {   /* a guest-set', '    if (0) {   /* a guest-set'),
            'no short-alloc check': src.replace(' || have < required ||', ' || 0 ||').replace('if (!gc_fits(off, H, BPR,', 'if (0 && !gc_fits(off, H, BPR,'),
            'no zero-alloc check': src.replace('if (!have || have < required', 'if (have < required'),
            'no component cap': src.replace('if (n > GC_COMP_MAX) return 0;', 'if (0) return 0;'),
            'no equal-count check': src.replace('        if (count < 0) count = n; else if (n != count) return 0;', '        if (count < 0) count = n;'),
            'no component type check': src.replace('if (gc_num(CFArrayGetValueAtIndex((CFArrayRef)v, j), &x) <= 0) return 0;', 'if (gc_num(CFArrayGetValueAtIndex((CFArrayRef)v, j), &x) <= -9) return 0;'),
            'no plane-count cap': src.replace('        if (n < 1 || n > PL_MAX) return IOS_BAD_ARG;', '        if (n < 1) return IOS_BAD_ARG;').replace('struct gc_pl pl[PL_MAX];', 'struct gc_pl pl[64];'),
            'no numeric type check': src.replace('for (unsigned i = 0; i < sizeof nums / sizeof *nums; i++) { int p; uint32_t t = 0; if (gc_u32(props, nums[i].k, &t, &p) < 0) return IOS_BAD_ARG;',
                                                 'for (unsigned i = 0; i < sizeof nums / sizeof *nums; i++) { int p; uint32_t t = 0; if (gc_u32(props, nums[i].k, &t, &p) < -9) return IOS_BAD_ARG;'),
            'no resource cap': src.replace(' || have > GC_ALLOC_MAX) return', ') return'),
            'no plane keys check without a plane list': src.replace('} else if (gc_plane(props, NULL, &pl[0])) return IOS_BAD_ARG;', '} else if (!gc_components_ok(props)) return IOS_BAD_ARG;'),
            'no narrow element sizes': src.replace('    if (ew < 1 || ew > 127 || eh < 1 || eh > 127 || bpe > 0xffff || bits > 0xffff) return -1;', '    if (ew < 1) return -1;'),
            'element width over 127': src.replace('ew < 1 || ew > 127', 'ew < 1 || ew > 0xff'),
            'no row bounds': src.replace('    if (!gc_fits(off, H, BPR,', '    if (0 && !gc_fits(off, H, BPR,'),
            'no plane bounds': src.replace('for (long i = 0; i < n; i++) if (pl[i].base + pl[i].size > have ||', 'for (long i = 0; i < 0; i++) if (pl[i].base + pl[i].size > have ||'),
            'no row cap before the height': src.replace('    if (row > GC_ALLOC_MAX || BPR > GC_ALLOC_MAX) return IOS_BAD_ARG;\n', ''),
            'no top dimension cap': src.replace('W > GC_DIM_MAX || H > GC_DIM_MAX || EW > GC_DIM_MAX || EH > GC_DIM_MAX || BPE > GC_DIM_MAX', '0'),
            'no plane dimension cap': src.replace('w > GC_DIM_MAX || h > GC_DIM_MAX || eR > GC_DIM_MAX || eB > GC_DIM_MAX || eL > GC_DIM_MAX || eT > GC_DIM_MAX', '0'),
            'no guest offset cap': src.replace('off > GC_ALLOC_MAX || (hasAlloc && alloc > GC_ALLOC_MAX)', '0'),
            'no whole last row': src.replace('if (n < 2 && H && (', 'if (0 && ('),
            'one plane narrower than the surface': src.replace('W > pl[0].w || ', ''),
            'one plane with a longer stride': src.replace('n ? pl[0].bpr : BPR, have)', 'BPR, have)'),
            'one plane at its own offset': src.replace('W > pl[0].w || !gc_fits(pl[0].off, H, pl[0].bpr, pl[0].bpr, have)', 'W > pl[0].w'),
            'b3a8 with no second plane': src.replace("if (fmt == 'b3a8' && H && n < 2) return IOS_BAD_ARG;", ''),
            'color plane not checked': src.replace('!gc_fits(pl[0].off, H, pl[0].bpr, 5 * (uint64_t)W, mapped) || ', ''),
            'color plane at four bytes a pixel': src.replace('5 * (uint64_t)W, mapped', '4 * (uint64_t)W, mapped'),
            'alpha plane not checked': src.replace(' || !gc_fits(pl[1].off, H, pl[1].bpr, W, mapped)', ''),
            'every plane list read as b3a8': src.replace('n >= 2 && H && pl[0].bpr >= 4 * pl[0].w && pl[1].bpr >= pl[1].w &&', 'n >= 2 && H &&'),
            'no page rounding': src.replace('(have + 4095) & ~4095ull', 'have'),
            'L555 and L565 unsized': src.replace("fmt == 'L555' || fmt == 'L565' ? 2 : ", ''),
            'L008 unsized': src.replace("2 : fmt == 'L008'", '2 : 0'),
            'blob: open top allowed': src.replace('if (!end) { if (!cur) return 0; stack', 'if (!end) { stack'),
            'blob: cycles allowed': src.replace('GC_OPEN = 0xff }', 'GC_OPEN = 0 }'),
            'blob: sets allowed': src.replace('case 1: case 2: coll = 1;', 'case 1: case 2: case 3: coll = 1;'),
            'blob: no depth cap': src.replace('if (i > n || cur + (int)h > GC_PROPS_DEPTH) return 0;', 'if (i > n) return 0;').replace('GC_PROPS_DEPTH = 32', 'GC_PROPS_DEPTH = 8000'),
            'blob: sharing has no cap': src.replace('if (seen > GC_PROPS_MAX / 4) return 0;', ''),
            'blob: more entries than declared': src.replace('if (cur && !left[cur]--) return 0;', 'if (cur && left[cur]) left[cur]--;'),
            'blob: fewer entries than declared': src.replace('if (left[cur]) return 0;', ''),
            'no format row bytes': src.replace('row > px * W ? row : px * W', 'row'),
        }
        for name, m in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(m, src, 'mutation did not apply: ' + name)
                rc, out = build_run(m, header, main_src=CREATE_MAIN)
                self.assertNotEqual(rc, 'build', 'mutation did not build: %s\n%s' % (name, out))
                self.assertRegex(out, r'(?m)^line \d+: ', 'mutation not caught: %s\n%s' % (name, out))


class LookupCacheTest(unittest.TestCase):
    """DisplayHost's lookup cache and the port path into it (#2319; SEC-2319 F1 and F2). The scenario: A's port resolves
    to A's surface with one server call and then from the cache; a made-up port takes the old path; B's port gives B's
    surface; a release drops the entry and frees the surface; a release that the server runs between its answer and the
    cache insert does not pin the surface (F1); the cache holds at most LC_MAX entries; nothing outlives its holders."""

    def test_cache(self):
        rc, out = build_run(SERVER.read_text(), HEADER.read_text(), cache=True)
        self.assertEqual(rc, 0, out)
        self.assertIn('cache ok', out)

    def test_cache_mutations_fail(self):
        src, header = SERVER.read_text(), HEADER.read_text()
        mutations = {
            'no re-check after the insert': src.replace('    if (slot != -2 && q) dispatch_async(q, ^{ lc_drop_if_unshared(sid); });\n', ''),
            'no drop on a release': src.replace('if (conn != self_conn) lc_drop_if_unshared(rid); }', '}'),
            'no drop when a connection goes': src.replace('if (c != self_conn) for (CFIndex i = 0; i < n; i++) lc_drop_if_unshared(', 'if (0) for (CFIndex i = 0; i < n; i++) lc_drop_if_unshared('),
            'drop ignores other holders': src.replace('if (s && (intptr_t)s->refs > mine) return;', 'if (0) return;'),
            'evicted entry kept alive': src.replace('if (slot < 0) { slot = lru; evict = lc[slot].obj; }', 'if (slot < 0) slot = lru;'),
            'port path skips the cache': src.replace('return sid ? lc_init_with_id(self, sel_init_with_id, sid) : orig_init_with_port(self, cmd, port);', 'return orig_init_with_port(self, cmd, port);'),
            'any port finds the first surface with a port': src.replace('if (s->port && s->port == p) return s;', 'if (s->port) return s;'),
        }
        for name, s in mutations.items():
            with self.subTest(mutation=name):
                self.assertTrue(s != src, 'mutation did not apply: ' + name)
                rc, out = build_run(s, header, cache=True)
                self.assertNotEqual(rc, 'build', 'mutation did not build: %s\n%s' % (name, out))
                self.assertRegex(out, r'(?m)^line \d+: ', 'mutation not caught by an expectation: %s\n%s' % (name, out))


class OwnRequestTest(unittest.TestCase):
    """DisplayHost's own requests, answered in place (own_send): the same replies, holders and counts as by message, nothing
    left open after 1,000 pictures handed to an app, the memory alive while another process holds it or DisplayHost's release
    (a message, which arrives late) is on its way, other processes on the full road, and the message when DisplayHost's
    connection is not there."""

    def run_own(self, src):
        own = cut(r'\n(struct own_ask \{.*?)/\* own-send-end \*/', src, 'own_send')
        return build_run(src, HEADER.read_text(), main_src=OWN_MAIN.replace('OWN_SEND\n', own))

    def test_own_requests(self):
        rc, out = self.run_own(SERVER.read_text())
        self.assertEqual(rc, 0, out)
        self.assertIn('own ok', out)

    def test_own_mutations_fail(self):
        src = SERVER.read_text()
        gate = '    if (!self_conn || !xpc_connection_get_context(self_conn)) return;\n'
        mutations = {
            'answered on a connection that is gone': src.replace(gate, '    if (!self_conn) return;\n'),
            'always by message': src.replace(gate, '    return;\n'),
            'answered and sent': src.replace('return a.r ? a.r : xpc_connection_send_message_with_reply_sync(c, m);',
                                             'xpc_object_t s = xpc_connection_send_message_with_reply_sync(c, m); if (a.r) { xpc_release(s); return a.r; } return s;'),
            'beside the queue, not on it': src.replace('dispatch_sync_f(q, &a, own_on_q);', 'own_on_q(&a);'),
            'a request inside a request': src.replace('    uint64_t err = 0;\n    struct surf *s = method > 2', '    uint64_t err = 0; dispatch_sync_f(q, NULL, nothing);\n    struct surf *s = method > 2'),
            'pool left open': src.replace('    objc_autoreleasePoolPop(pool);\n', ''),
            'a reference too many on the connection': src.replace('answer(self_conn, a->m, a->r);', 'answer(self_conn, a->m, a->r); if (surfs && method_of(a->m) == 2) conn_ref(self_conn, surfs, 1);'),
            'a surface that goes while a release is on its way': src.replace('answer(self_conn, a->m, a->r);', 'answer(self_conn, a->m, a->r); if (surfs && surfs->next && surfs->next->refs == 1) surf_unref(surfs->next);'),
            'a reference too many on the surface': src.replace('answer(self_conn, a->m, a->r);', 'answer(self_conn, a->m, a->r); if (surfs && method_of(a->m) == 2) surfs->refs++;'),
        }
        for name, s in mutations.items():
            with self.subTest(mutation=name):
                self.assertTrue(s != src, 'mutation did not apply: ' + name)
                rc, out = self.run_own(s)
                self.assertNotEqual(rc, 'build', 'mutation did not build: %s\n%s' % (name, out))
                self.assertRegex(out, r'(?m)^line \d+: ', 'mutation not caught by an expectation: %s\n%s' % (name, out))


INSTALL_MAIN = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define LOG(...) printf(__VA_ARGS__)
#define DH_CACHE_TEXT(id, install, expr, off, len) _Static_assert((expr) == (off), "pin")
#define DH_CACHE_ISLAND(id, install, expr, size, site, ...) _Static_assert((expr) == (site), "island")
typedef struct { void *dli_fbase; } Dl_info;
static char base[0x14000]; static void *em_create = base + 0x100; static int no_image, no_room, writes, fail_at;
static int dladdr(const void *p, Dl_info *d) { (void)p; d->dli_fbase = base; return !no_image; }
static void *dh_island(const void *b, uintptr_t lo, uintptr_t hi, uintptr_t far, unsigned align, const void *code, size_t n, char *why, size_t len) {
    (void)b; (void)far; (void)align; if (no_room) { snprintf(why, len, "no room"); return NULL; }
    if (lo != (uintptr_t)base + 0x91ac || hi != (uintptr_t)base + 0x97f0) return NULL;   /* the island must reach the first call and the last */
    return memcpy(base + 0x12000, code, n);
}
static int dh_code_write(uintptr_t at, const void *code, size_t n) { if (++writes == fail_at) return 1; memcpy((void *)at, code, n); return 0; }
static void own_send(void) {}
OWN_INSTALL
static const uint32_t off[2] = {0x91ac, 0x97f0}, word[2] = {0x940016c1, 0x94001530};
static void fresh(void) { for (int i = 0; i < 2; i++) memcpy(base + off[i], &word[i], 4); }
static int asked(int i) { uint32_t w; memcpy(&w, base + off[i], 4); return w == word[i]; }   /* the framework's own call: by message */
static int own(int i) {   /* a bl to the island, and in the island: ldr x16, #8; br x16; own_send's address */
    uint32_t w, code[4]; memcpy(&w, base + off[i], 4); int64_t to = ((int64_t)(int32_t)(w << 6) >> 6) * 4; void *fn = (void *)own_send;
    memcpy(code, base + 0x12000, 16); return w >> 26 == 0x25 && off[i] + to == 0x12000 && code[0] == 0x58000050 && code[1] == 0xd61f0200 && !memcmp(code + 2, &fn, 8);
}
static int bad;
#define EXPECT(x) do { if (!(x)) { printf("line %d: %s\n", __LINE__, #x); bad = 1; } } while (0)
int main(void) {
    fresh(); own_install(); EXPECT(own(0) && own(1)); EXPECT(writes == 2);
    for (int k = 0; k < 2; k++) { fresh(); base[off[k]] ^= 1; writes = 0; own_install(); EXPECT(writes == 0); }   /* one strange word: nothing is patched */
    fresh(); no_room = 1; writes = 0; own_install(); EXPECT(writes == 0); no_room = 0;
    no_image = 1; own_install(); EXPECT(writes == 0); no_image = 0; EXPECT(asked(0) && asked(1));
    fail_at = 2; own_install(); EXPECT(own(0) && asked(1));                     /* a call that cannot be written stays a message */
    if (!bad) printf("install ok\n");
    return bad;
}
"""


class OwnInstallTest(unittest.TestCase):
    """own_install on made-up memory: the two pinned calls go to own_send, or, when anything looks strange, none does."""

    def run_install(self, src):
        compiler = cc()
        if not compiler:
            raise unittest.SkipTest('no host C compiler')
        body = cut(r'\n(#define OWN_CREATE .*?\nstatic void own_install\(void\) \{.*?\n\}\n)', src, 'own_install')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 't.c').write_text(INSTALL_MAIN.replace('OWN_INSTALL\n', body))
            b = subprocess.run([compiler, '-std=gnu11', '-w', d + '/t.c', '-o', d + '/t'], capture_output=True, text=True, timeout=60)
            self.assertEqual(b.returncode, 0, b.stderr[-2000:])
            r = subprocess.run([d + '/t'], capture_output=True, text=True, timeout=20)
            return r.returncode, r.stdout + r.stderr

    def test_install(self):
        rc, out = self.run_install(SERVER.read_text())
        self.assertEqual(rc, 0, out)
        self.assertIn('install ok', out)

    def test_install_mutations_fail(self):
        src = SERVER.read_text()
        mutations = {
            'the branch lands beside the island': src.replace('(base + site[i].off)) >> 2)', '(base + site[i].off) + 4) >> 2)'),
            'the island calls instead of jumping': src.replace('0xd61f0200u', '0xd63f0200u'),
            'the address at the wrong place': src.replace('memcpy(code + 2, &fn, 8);', 'memcpy(code + 1, &fn, 8);'),
            'the words are not compared': src.replace('if (w != site[i].word)', 'if (0)'),
            'only the first call': src.replace('    for (int i = 0; i < 2; i++) {   /* each call', '    for (int i = 0; i < 1; i++) {   /* each call'),
        }
        for name, s in mutations.items():
            with self.subTest(mutation=name):
                self.assertTrue(s != src, 'mutation did not apply: ' + name)
                rc, out = self.run_install(s)
                self.assertRegex(out, r'(?m)^line \d+: ', 'mutation not caught by an expectation: %s\n%s' % (name, out))


if __name__ == '__main__':
    unittest.main()
