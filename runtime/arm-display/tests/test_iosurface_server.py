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
lookup after the gate) must each fail an expectation."""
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
enum { T_DICT = 1, T_STR, T_BOOL, T_XDICT, T_SHMEM };
struct fo { int type; int rc; };
typedef const void *CFTypeRef; typedef long CFIndex; typedef unsigned long CFTypeID;
typedef struct fdict *CFMutableDictionaryRef; typedef const struct fdict *CFDictionaryRef; typedef const struct fstr *CFStringRef;
struct fstr { struct fo h; const char *s; };
struct fdict { struct fo h; int n; const void *k[32]; const void *v[32]; };
static struct fo bool_true = {T_BOOL, 1 << 30}, bool_false = {T_BOOL, 1 << 30};
#define kCFBooleanTrue ((CFTypeRef)&bool_true)
#define kCFStringEncodingUTF8 0
static CFTypeID CFGetTypeID(CFTypeRef o) { return o ? (CFTypeID)((const struct fo *)o)->type : 0; }
static CFTypeID CFDictionaryGetTypeID(void) { return T_DICT; }
static CFTypeID CFStringGetTypeID(void) { return T_STR; }
static struct fstr strs[16]; static int nstrs;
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

typedef unsigned mach_port_t;
#define MACH_PORT_NULL 0u
#define MACH_PORT_VALID(p) ((p) != 0u && (p) != ~0u)
#define MACH_PORT_RIGHT_RECEIVE 1
#define MACH_MSG_TYPE_MAKE_SEND 20
static unsigned next_port = 0x1103;
static mach_port_t mach_task_self(void) { return 1; }
/* DisplayHost's port names: a receive right and send urefs per name. A name whose receive right went but that still has
 * send urefs is a dead name: it stays in the space until those urefs are deallocated. */
static struct pname { mach_port_t name; int recv, send; } pnames[512]; static int npnames;
static struct pname *pname(mach_port_t p) { for (int i = 0; i < npnames; i++) if (pnames[i].name == p) return &pnames[i]; return NULL; }
static int bad_releases;   /* a release of a right the name no longer holds: it would take another holder's uref */
static int port_names_live(void) { int n = 0; for (int i = 0; i < npnames; i++) n += pnames[i].recv || pnames[i].send; return n; }
static int mach_port_allocate(mach_port_t t, int r, mach_port_t *p) {
    (void)t; (void)r; if (npnames == 512) abort(); *p = next_port += 4; pnames[npnames++] = (struct pname){*p, 1, 0}; return 0;
}
static int mach_port_insert_right(mach_port_t t, mach_port_t a, mach_port_t b, int r) {
    (void)t; (void)r; struct pname *n = pname(a); if (a != b || !n || !n->recv) return 17; n->send++; return 0;
}
static int mach_port_mod_refs(mach_port_t t, mach_port_t p, int r, int d) {
    (void)t; struct pname *n = pname(p); if (r != MACH_PORT_RIGHT_RECEIVE || d != -1 || !n || !n->recv) return 17; n->recv = 0; return 0;
}
static int mach_port_deallocate(mach_port_t t, mach_port_t p) { (void)t; struct pname *n = pname(p); if (!n || !n->send) { bad_releases += n != NULL; return 17; } n->send--; return 0; }

typedef void *xpc_object_t; typedef struct fconn *xpc_connection_t; typedef void *dispatch_queue_t;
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
static CFTypeRef fake_de_props(xpc_object_t m, const char *k) {
    struct xent *e = xget(m, k); if (!e || e->kind != V_OBJ) return NULL; ((struct fo *)e->obj)->rc++; return e->obj;
}
static void fake_se_props(xpc_object_t r, const char *k, CFTypeRef v) { (void)r; (void)k; (void)v; }
static int lc_drops;
static void lc_drop_if_unshared(uint32_t id) { (void)id; lc_drops++; }
'''

MAIN = r'''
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
    if (props) xpc_dictionary_set_value(m, K_PropertiesDictionary, (xpc_object_t)props);
    handle(c, m);
    xpc_release(m);
    if (mem) *mem = xget(last_reply, K_MemoryObject) != NULL;
    if (state) *state = xget(last_reply, K_SurfaceState) != NULL;
    return xpc_dictionary_get_uint64(last_reply, K_ErrorCode);
}
static uint32_t create(struct fconn *c, int global) {
    struct fdict *p = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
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

int main(void) {
    K_Method = "Method"; K_SurfaceID = "SurfaceID"; K_LookupID = "LookupID"; K_MachPort = "MachPort"; K_MemoryObject = "MemoryObject";
    K_ErrorCode = "ErrorCode"; K_SurfaceState = "SurfaceState"; K_PropertiesDictionary = "PropertiesDictionary"; K_Limits = "Limits";
    K_Options = "Options"; K_PlaneIndex = "PlaneIndex"; K_PlaneState = "PlaneState"; K_NeedsBindAccelerator = "NeedsBindAccelerator";
    K_PropertyKey = "PropertyKey"; K_OldState = "OldState"; K_IsInUse = "IsInUse"; K_Category = "Category"; K_YCbCrMatrixIndex = "YCbCr";
    em_create = fake_create; em_release = fake_release; em_lock = em_unlock = fake_lock; em_set_value = fake_set_value;
    em_copy_all = fake_copy_all; em_remove_value = fake_remove_value; em_use_inc = em_use_dec = fake_use; em_in_use = fake_in_use;
    em_cat_inc = em_cat_dec = fake_cat; em_cat_in_use = em_cat_other = fake_cat_in_use; de_props = fake_de_props; se_props = fake_se_props;

    struct fconn *dh = peer(1, 1), *a = peer(100, 1), *b = peer(200, 1);
    int mem, state;
    uint32_t x = create(a, -1);
    EXPECT(x != 0, 1);
    EXPECT(req(a, 4, x, 0, 0, NULL, NULL, NULL), 0);                       /* the creator holds it from create */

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
        cut(r'\n(static struct surf \*surf_new\(.*?\nstatic void handle\(.*?\n\}\n)', src, 'surf_new and handle'),
    ])


def cc():
    for name in ('cc', 'clang', 'gcc'):
        if shutil.which(name):
            return name
    return None


def build_run(server_src, header_text):
    compiler = cc()
    if not compiler:
        raise unittest.SkipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / 'iosurface_ledger.h').write_text(header_text)
        (d / 't.c').write_text(PRELUDE + server_parts(server_src) + MAIN)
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


if __name__ == '__main__':
    unittest.main()
