"""Scene tap reader (runtime/arm-genuine-ca/scene_tap_qc.h) compiled on the host with cc, against synthetic layer memory.

The reader walks QuartzCore's decoded render tree by pinned offsets. A C driver lays out fake CA::Render objects at those
offsets (layers, extensions, a cornerRadii object, images, a layer-host subclass, a second context) and runs the reader's
self-check and commits through the tap core. The frames are decoded with test_scene_tap's FLS1 decoder and checked:
the pins refuse a root that is not the display, every pinned field lands in its FLS1 group, a mask layer becomes a mask
node outside KIDS, uniform and circular per-corner cornerRadii ship as corners and others tile, an image is converted, hashed and sent once
before the commit that names it, a host link pulls in the hosted context, and an unchanged context is skipped."""
import hashlib
import re
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_scene_tap import CC, HDR, messages

DRIVER = r'''
#include <stdio.h>
#include <math.h>
#include <stdarg.h>
#include <stddef.h>
#include <sys/mman.h>
#include "scene_tap_qc.h"
#define LVT 0x3000
static uint8_t *vts;                       /* fake vtables: the layer's and the pinned deltas from it */
static uintptr_t vt(int64_t d) { return (uintptr_t)(vts + LVT + d); }
/* arena: objects at known addresses, for C19's scan of the stream (no ASan bounds there: every other scenario uses the heap) */
static uint8_t *arena; static size_t arena_n;
static uint8_t *obj(size_t n) {
    if (arena) { uint8_t *p = arena + arena_n; arena_n += (n + 15) & ~(size_t)15; memset(p, 0, n); return p; }
    uint8_t *p = (uint8_t *)aligned_alloc(16, (n + 15) & ~(size_t)15); memset(p, 0, n); return p;
}
static void P(uint8_t *o, size_t off, uintptr_t v) { memcpy(o + off, &v, 8); }
static void D(uint8_t *o, size_t off, double v) { memcpy(o + off, &v, 8); }
static void F(uint8_t *o, size_t off, float v) { memcpy(o + off, &v, 4); }
static void U(uint8_t *o, size_t off, uint32_t v) { memcpy(o + off, &v, 4); }
static uint8_t *layer(double x, double y, double w, double h) {
    uint8_t *l = obj(0xa0); P(l, 0, vt(0)); D(l, 0x38, x); D(l, 0x40, y); D(l, 0x58, w); D(l, 0x60, h); l[0x24] = 255; return l;
}
static uint8_t *ext(uint8_t *l) {   /* contentsMultiplyColor white, as Core Animation makes it */
    uint8_t *e = obj(0x180); D(e, 0xa8, 0.5); D(e, 0xb0, 0.5); for (int k = 0; k < 4; k++) F(e, 0x11c + 4 * k, 1);
    P(l, 0x88, (uintptr_t)e); return e;
}
static uintptr_t held[160];   /* churn: objects a layer let go of */
static uintptr_t kept[4096]; static unsigned nkept;   /* arrays a scenario replaced: still referenced, as CA's would be freed */
static void kids(uint8_t *l, uint8_t **k, unsigned n) {
    uintptr_t old; memcpy(&old, l + 0x70, 8); if (old && nkept < 4096) kept[nkept++] = old;
    uint8_t *a = obj(0x18 + 8 * n); U(a, 0x10, n); for (unsigned i = 0; i < n; i++) P(a, 0x18 + 8 * i, (uintptr_t)k[i]);
    P(l, 0x70, (uintptr_t)a);
}
static uint8_t *radii(double *r8) { uint8_t *o = obj(0x60); P(o, 0, vt(0x13858)); U(o, 0x10, 8); for (int i = 0; i < 8; i++) D(o, 0x18 + 8 * i, r8[i]); return o; }
static uint8_t *image(unsigned fmt, uint32_t w, uint32_t h, uint32_t rb, const uint8_t *px) {
    uint8_t *o = obj(0xc0); P(o, 0, vt(-0x1018)); U(o, 0x10, w); U(o, 0x14, h); o[0xa8] = (uint8_t)fmt; P(o, 0xb0, rb);
    uint8_t *p = obj((size_t)rb * h); memcpy(p, px, (size_t)rb * h); P(o, 0x70, (uintptr_t)p); return o;
}
/* animations, laid out as QuartzCore 23F77 keeps them (scene_tap_qc.h's layout notes) */
static uint8_t *vec(unsigned n, const double *v) { uint8_t *o = obj(0x18 + 8 * n); P(o, 0, vt(0x13858)); U(o, 0x10, n); for (unsigned i = 0; i < n; i++) D(o, 0x18 + 8 * i, v[i]); return o; }
static uint8_t *v1(double x) { return vec(1, &x); }
static uint8_t *arr(int64_t d, unsigned n, uint8_t **items) { uint8_t *o = obj(0x18 + 8 * n); P(o, 0, vt(d)); U(o, 0x10, n); for (unsigned i = 0; i < n; i++) P(o, 0x18 + 8 * i, (uintptr_t)items[i]); return o; }
static uint8_t *timing(double begin, double dur, double rep, uint32_t bits) {
    uint8_t *o = obj(0x40); P(o, 0, vt(0x10f20)); U(o, 0xc, 0x3a | bits << 8); F(o, 0x10, 1); D(o, 0x18, rep); D(o, 0x20, dur); D(o, 0x28, begin); return o;
}
static uintptr_t kp2(uint32_t a, uint32_t b) { return ((uintptr_t)a << 1 | 1) | (uintptr_t)b << 32; }
static uintptr_t kp3(uint32_t a, uint32_t b, uint32_t c) { uint8_t *o = obj(16); U(o, 0, 3); U(o, 4, a); U(o, 8, b); U(o, 12, c); return (uintptr_t)o; }
static uint8_t *anim(int64_t d, unsigned type, uint32_t flags, uint8_t *tm, uintptr_t kp, uint64_t keyhash) {
    uint8_t *o = obj(0xc0); P(o, 0, vt(d)); U(o, 0xc, type | flags << 8); P(o, 0x28, (uintptr_t)tm); P(o, 0x40, keyhash); P(o, 0x60, kp); return o;
}
/* a Filter (+0xc 0x11 | enabled << 8 | flags << 16, +0x18 type atom, +0x28 a KeyValueArray) and a KeyValue (+0x10 key, +0x18 value) */
static uint8_t *kv(uint32_t key, uint8_t *v) { uint8_t *o = obj(0x20); P(o, 0, vt(0x141b0)); U(o, 0x10, key); P(o, 0x18, (uintptr_t)v); return o; }
static uint8_t *filt(uint32_t type, unsigned on, unsigned flags, unsigned np, ...) {
    uint8_t *f = obj(0x30), *items[48]; P(f, 0, vt(0x3c8)); U(f, 0xc, 0x11 | on << 8 | flags << 16); U(f, 0x18, type);
    va_list ap; va_start(ap, np); for (unsigned i = 0; i < np; i++) items[i] = va_arg(ap, uint8_t *); va_end(ap);
    if (np) P(f, 0x28, (uintptr_t)arr(0x14220, np, items));
    return f;
}
/* cs: the commit seed. From +0x88, CA's ResourceTable header (glass B): buckets, count, mask, log2 */
typedef struct { uint32_t id, seed; uint8_t *root; uint32_t cs; uint8_t pad_[0x88 - 0x14]; uintptr_t bk; uint32_t cnt, mask, lg, pad2_; } ctx;
_Static_assert(offsetof(ctx, bk) == 0x88 && offsetof(ctx, lg) == 0x98, "the table header where CA keeps it");
static ctx C[2];
static void *by_id(uint32_t id) { for (int i = 0; i < 2; i++) if (C[i].id == id) return &C[i]; return NULL; }
static void nop(void *c) { (void)c; }
/* presentation modifiers (scene_tap_qc.h's layout notes): a Shmem with its bytes behind it, places of up to 16 numbers, and the app's and the
 * renderer's side of it */
#define SHM 16384
static uint8_t *shm(unsigned places) {
    uint8_t *o = obj(0x40 + SHM), *d = o + 0x40; P(o, 0, vt(-0x370)); P(o, 0x10, SHM); P(o, 0x18, (uintptr_t)d); U(d, 0xc, places);
    return o;
}
static uint32_t shm_at[16];   /* a place's numbers */
static void val(uint8_t *o, unsigned at, unsigned n, int on, const double *v) {   /* the app writes the half that is not read */
    uint8_t *d = o + 0x40; uint32_t off = at * 800, w; memcpy(&w, d, 4); size_t each = 8 + 16 * n, to = 0x28 + off + (w & 1 ? 0 : each);
    U(d, SHM - 8 * at - 8, n); U(d, SHM - 8 * at - 4, off); shm_at[at] = n; d[to] = (uint8_t)on; for (unsigned i = 0; i < n; i++) D(d, to + 8 + 8 * i, v[i]);
}
static void flip(uint8_t *o) {   /* the app's flush: the half just written is the one to read, and the other starts as its copy */
    uint8_t *d = o + 0x40; uint32_t w; memcpy(&w, d, 4); U(d, 0, w ^ 1);
    for (unsigned i = 0; i < 16; i++) if (shm_at[i]) { size_t each = 8 + 16 * shm_at[i], a = 0x28 + i * 800; memcpy(d + a + (w & 1 ? each : 0), d + a + (w & 1 ? 0 : each), each); }
}
static void render(uint8_t *o, uint32_t seq) {   /* prepare_layer0: the half to read becomes the copy that is drawn */
    uint8_t *d = o + 0x40; uint32_t w; memcpy(&w, d, 4); U(d, 8, seq);
    for (unsigned i = 0; i < 16; i++) if (shm_at[i]) { size_t each = 8 + 16 * shm_at[i], a = 0x28 + i * 800; memcpy(d + a + 2 * each, d + a + (w & 1) * each, each); }
}
static uintptr_t atom(uint32_t a) { return (uintptr_t)a << 1 | 1; }
static uint8_t *modi(uint8_t *sm, uint64_t at, uintptr_t kp, int add) { uint8_t *o = obj(0x30); P(o, 0, vt(0x14020)); o[0xd] = (uint8_t)add; P(o, 0x10, (uintptr_t)sm); P(o, 0x18, at); P(o, 0x20, kp); return o; }
static uintptr_t held_mods[8]; static unsigned nheld_mods;   /* arrays a scenario replaces */
static void mods(uint8_t *l, unsigned n, uint8_t **m) { uintptr_t a = (uintptr_t)arr(0, n, m); held_mods[nheld_mods++ & 7] = a; P(ext(l), 0x88, a); }
static void *root_of(void *c) { return ((ctx *)c)->root; }
static uint32_t seed_of(void *c) { return ((ctx *)c)->seed; }
static uint32_t cseed_of(void *c) { return ((ctx *)c)->cs; }
static int refs;
static st_tap T; static stq Q; static FILE *out; static size_t emit_cap = (size_t)-1; static int fail_snaps;
static int emit(void *c, const uint8_t *m, size_t n) {
    (void)c;
    if (n > emit_cap) { if (fail_snaps) T.snapshot = 1; return -1; }   /* fail_snaps: as cvst_put does */
    fwrite(m, 1, n, out); return 0;
}
/* the ring without its file, and one reader of it that says how far it is: overrun counts what was written over bytes it had not
 * read. st_ring_cost is st_ring_put's arithmetic: what a record of n bytes takes from the ring now */
static st_ring ring; static st_demand dem; static uint64_t reader, overrun, shipped;
static void ring_put(size_t n) { ring.head += st_ring_cost(&ring, n); if (ring.head - reader > ring.cap) { overrun++; reader = ring.head; } }
static size_t asked; static int more;   /* more: a picture was larger than what room was asked for */
static int ring_emit(void *c, const uint8_t *m, size_t n) { (void)c; (void)m; ring_put(n); shipped++; more |= n > asked; return 0; }
static int ring_room(void *c, size_t n, size_t keep) { (void)c; asked = n; return st_demand_room(&dem, &ring, n, keep); }
/* one tick: the reader has read `reads` more bytes and said so, then the walk */
static void ring_tick(uint32_t *ids, double media, uint64_t reads) {
    reader = ring.head - reader > reads ? reader + reads : ring.head;
    uint64_t now = (uint64_t)(media * 1e9);
    dem.place[0] = (st_place){7, ring.epoch, reader, 0, 1}; st_demand_slowest(&dem, &ring, now);
    st_buf m = {0}; int r = stq_commit(&Q, &T, ids, 1, ids[0], media, &m);
    if (r > 0) ring_put(m.n);
    free(m.p);
}
static void drawn(uint32_t display, double media) {   /* after a render: what it drew of the modifiers */
    st_buf m = {0}; int r = stq_mods_commit(&Q, &T, media, display, &m);
    if (r > 0) fwrite(m.p, 1, m.n, out);
    printf("drawn %d refs %d\n", r, refs); free(m.p);
}
static int firsts;   /* 1: surfaces may be read at first sight, as on a phone; the other scenarios ask for the rule without it */
static void commit(uint32_t *ids, unsigned n, double media) {
    st_buf m = {0}; if (!firsts) Q.first_most = 0;
    int r = stq_commit(&Q, &T, ids, n, ids[0], media, &m);
    if (r > 0) fwrite(m.p, 1, m.n, out);
    printf("commit %d skipped=%llu\n", r, (unsigned long long)Q.skipped_ctx);
    free(m.p);
}
/* the walk stq_settle makes: a commit of walk_ids; walk_bump: a context whose commit seed moves on every walk */
static uint32_t walk_ids[2]; static unsigned walk_n, walk_bump, walks; static double walk_media = 2.0;
static void settle_walk(void *a) { (void)a; walks++; commit(walk_ids, walk_n, walk_media += 0.001); if (walk_bump) C[0].cs++; }
/* the walk after the render, as DisplayHost's tick stamps it: its own moment walk_media, or the render's while after_at is set */
static double after_at;
static void after_walk(void *a) {
    (void)a; walks++; commit(walk_ids, walk_n, stq_commit_media(after_at, walk_media += 0.001, T.media)); if (walk_bump) C[0].cs++;
}
/* a fake IOSurface: the host's surf_* callbacks over it count locks and unlocks; a call on a ref that is not one counts in bad_ref */
/* seen: the seed as DisplayHost's IOSurface client knows it, brought up to date by a lock only (MEASURED: lab 11, 23F77) */
typedef struct { uint32_t seed, seen, fourcc, w, h, planes; size_t rb, alloc; uint8_t *px; int fail, locks, unlocks; const uint8_t *uv; uint32_t ph, cw; } fsurf;   /* ph, cw: what a video says of its first plane's height and its second's width; 0: the truth */
static int bad_ref;
static fsurf *fs_of(uintptr_t r) { if (r < 0x100000000ull) { bad_ref++; return NULL; } return (fsurf *)r; }
static int fs_stale;   /* 1: fs_seed answers DisplayHost's copy (seen), as on 23F77; 0: the surface's own seed */
static uint32_t fs_seed(uintptr_t r) { fsurf *f = fs_of(r); return f ? (fs_stale ? f->seen : f->seed) : 0; }
static int fs_lock(uintptr_t r, stq_surf_px *px, int own) {   /* fail 2: no guest holds it, only `own` may */
    fsurf *f = fs_of(r); if (!f || (f->fail && !(f->fail == 2 && own))) return -1;
    f->locks++; f->seen = f->seed; *px = (stq_surf_px){f->px, f->rb, f->alloc, f->w, f->h, f->fourcc, f->planes, {{f->px, f->rb, f->w, f->ph ? f->ph : f->h}, {f->uv, f->rb, f->cw ? f->cw : f->w / 2, f->h / 2}}}; return 0;
}
static void fs_unlock(uintptr_t r) { fsurf *f = fs_of(r); if (f) f->unlocks++; }
static fsurf *fsurface(uint32_t fourcc, uint32_t w, uint32_t h, uint8_t fill) {
    fsurf *f = (fsurf *)obj(sizeof(fsurf)); f->seed = 1; f->fourcc = fourcc; f->w = w; f->h = h; f->rb = (size_t)w * (fourcc == 0x4c413038u ? 2 : 4);
    f->seen = 1; f->alloc = f->rb * h; f->px = obj(f->alloc); memset(f->px, fill, f->alloc); return f;
}
static uint8_t *surface(fsurf *f, uint32_t w, uint32_t h) {   /* a CA::Render::Surface: +0x10/+0x14 size, +0x80 its IOSurface */
    uint8_t *o = obj(0x90); P(o, 0, vt(0x10dd8)); U(o, 0x10, w); U(o, 0x14, h); P(o, 0x80, (uintptr_t)f); return o;
}
/* contents that point at another texture at +0x10 (stq_texture): a Subtexture names a part x y w h of it, a DeferredImageSlot
 * holds one that came later; its vtable delta d */
static uint8_t *part(int64_t d, uintptr_t in, int x, int y, int w, int h) {
    uint8_t *o = obj(0x30); P(o, 0, vt(d)); P(o, 0x10, in); U(o, 0x18, (uint32_t)x); U(o, 0x1c, (uint32_t)y); U(o, 0x20, (uint32_t)w); U(o, 0x24, (uint32_t)h); return o;
}
static uint8_t *sbox(int64_t d, uintptr_t in) { return part(d, in, 0, 0, 8, 8); }
/* CAAtomGetString for the form scenarios */
static size_t fake_atom(uint32_t a, char *out, size_t cap) {
    static const char *const n[] = {"filters", "glassBackground", "inputBlurDistance0", "effect", "a name", "inputColorMatrix", "luminanceCurveMap", "inputValues", "inputSourceSublayerName"};
    const char *s = a == 0x118 ? "gaussianBlur" : a == 0x190 ? "inputRadius" : a >= 0x700 && a < 0x700 + sizeof n / sizeof *n ? n[a - 0x700] : NULL;
    if (!s || strlen(s) >= cap) return 0;
    strcpy(out, s); return strlen(s);
}
/* a CA::Render::MeshTransform of 4 x 4 vertices whose lines, across and down, go from `from` to `to` */
static uint8_t *mesh(const float *from, const float *to) {
    uint8_t *o = obj(0x80); float *v = (float *)obj(16 * 32); uint32_t *f = (uint32_t *)obj(9 * 16);
    for (int i = 0; i < 16; i++) { float *p = v + 8 * i; p[0] = from[i % 4]; p[1] = from[i / 4]; p[4] = to[i % 4]; p[5] = to[i / 4]; p[7] = 1; }
    for (uint32_t i = 0; i < 9; i++) { uint32_t a = i / 3 * 4 + i % 3, *q4 = f + 4 * i; q4[0] = a; q4[1] = a + 1; q4[2] = a + 5; q4[3] = a + 4; }
    P(o, 0, vt(0x10ca8)); P(o, 0x18, (uintptr_t)v); P(o, 0x20, (uintptr_t)(v + 128)); P(o, 0x30, (uintptr_t)f); P(o, 0x38, (uintptr_t)(f + 36)); return o;
}
static int roomy; static int no_room(void *c, size_t n, size_t keep) { (void)c; (void)n; (void)keep; return roomy; }
static int bump_on_lock;   /* SEC-3376: refs taken by byId and not released; a commit landing as the walk takes the lock */
static void *by_id_n(uint32_t id) { void *c = by_id(id); if (c) refs++; return c; }
static void rel_n(void *c) { if (c) refs--; }
static void lock_bump(void *c) { if (bump_on_lock) { bump_on_lock = 0; ((ctx *)c)->cs++; } }
/* glass B: locks held at once (C14), byId calls by context id (C15) */
static int held_locks, max_locks; static unsigned byid_calls[16];
static void lk_n(void *c) { (void)c; if (++held_locks > max_locks) max_locks = held_locks; }
static void ulk_n(void *c) { (void)c; held_locks--; }
/* C9, C12 (SEC-3381 F1): outside its lock a context's table is poisoned, so a read after the unlock is an ASan error */
#include <sanitizer/asan_interface.h>
static uint8_t *pobj[8]; static int npobj;   /* SEC-3386: portal objects poisoned with the table (their flags, opacity scale) */
static void tbl_poison(ctx *c, int on) {
    void *h = (uint8_t *)c + 0x88;
    for (int i = 0; i < npobj; i++) { if (on) ASAN_POISON_MEMORY_REGION(pobj[i], 0x40); else ASAN_UNPOISON_MEMORY_REGION(pobj[i], 0x40); }
    if (!on) ASAN_UNPOISON_MEMORY_REGION(h, 0x18);
    uint8_t *b = (uint8_t *)c->bk; size_t n = 8 * (size_t)c->cnt;
    if (on) { if (b) ASAN_POISON_MEMORY_REGION(b, n); ASAN_POISON_MEMORY_REGION(h, 0x18); }
    else if (b) ASAN_UNPOISON_MEMORY_REGION(b, n);
}
static void lk_p(void *c) { lk_n(c); tbl_poison((ctx *)c, 0); }
static void ulk_p(void *c) { tbl_poison((ctx *)c, 1); ulk_n(c); }
static void *by_id_c(uint32_t id) { if (id < 16) byid_calls[id]++; return by_id(id); }
/* a context's table, a Handle (its +0x10: the current layer), a node of exactly 0x18 bytes (+0x18 is never read: C6) */
static void table(ctx *c, uint32_t cnt) { if (c->bk && nkept < 4096) kept[nkept++] = c->bk; c->bk = (uintptr_t)obj(8 * (size_t)cnt); c->cnt = cnt; c->mask = cnt - 1; c->lg = 0; while ((1u << c->lg) < cnt) c->lg++; }
static uint8_t *handle(uint8_t *l) { uint8_t *h = obj(0x20); P(h, 0, vt(0x98f0)); U(h, 8, 1); h[0xc] = 0x16; P(h, 0x10, (uintptr_t)l); return h; }
static uint8_t *tput(ctx *c, uint64_t rid, uint8_t *o) {
    uint8_t *n = obj(0x18); uintptr_t *slot = (uintptr_t *)c->bk + (stq_res_hash(rid) & c->mask);
    P(n, 0, *slot); P(n, 8, rid ^ (1ull << 63)); P(n, 0x10, (uintptr_t)o); *slot = (uintptr_t)n; return n;
}
/* a portal subclass (0x40 bytes) on layer l: source (rid, sctx), flags << 8, sourceLayerOpacityScale 255 */
static uint8_t *portal(uint8_t *l, uint64_t rid, uint32_t sctx, uint32_t flags) {
    uint8_t *e = ext(l), *p = obj(0x40); P(p, 0, vt(0x15058)); U(p, 0xc, 0x2a | flags << 8); P(p, 0x20, rid); U(p, 0x28, sctx); p[0x2c] = 255;
    P(e, 0, (uintptr_t)p); return p;
}
/* match animations as 23F77 allocates them: a move 0x90 bytes (+0x88 its points), a property 0x88 (+0x78 its key path) */
static uint8_t *match_move(uint64_t rid, uint32_t sctx, uint32_t bits, unsigned n, const double *pts, uint64_t keyhash) {
    uint8_t *o = obj(0x90); P(o, 0, vt(0x10590)); U(o, 0xc, 0x20 | bits); P(o, 0x28, (uintptr_t)timing(0, 0.5, 0, 0)); P(o, 0x40, keyhash);
    P(o, 0x68, rid); U(o, 0x70, sctx); if (n) P(o, 0x88, (uintptr_t)vec(n, pts)); return o;
}
static uint8_t *match_prop(uint64_t rid, uint32_t sctx, uintptr_t kp, uint64_t keyhash) {
    uint8_t *o = obj(0x88); P(o, 0, vt(0x10648)); U(o, 0xc, 0x21); P(o, 0x28, (uintptr_t)timing(0, 0.5, 0, 0)); P(o, 0x40, keyhash);
    P(o, 0x68, rid); U(o, 0x70, sctx); P(o, 0x78, kp); return o;
}
static void res_stats(void) {
    printf("res %d hit %llu miss %llu xctx %llu cap %llu cycle %llu moved %llu bad %llu flags %llu locks %d byid9 %u", Q.res,
           (unsigned long long)Q.res_hit, (unsigned long long)Q.res_miss, (unsigned long long)Q.res_xctx, (unsigned long long)Q.res_cap,
           (unsigned long long)Q.res_cycle, (unsigned long long)Q.res_moved, (unsigned long long)Q.res_bad, (unsigned long long)Q.res_flags,
           max_locks, byid_calls[9]);
    for (int i = 0; i < STQ_FWHY; i++) printf(" fw%d %llu fs%d %llu", i, (unsigned long long)Q.res_fwhy[i], i, (unsigned long long)Q.res_fsole[i]);
    printf(" off %d\n", Q.res_off);
}
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    setvbuf(stdout, NULL, _IONBF, 0);
    vts = obj(0x20000); out = fopen(argv[1], "wb");
    if (!out || st_tap_init(&T) || stq_init(&Q, &stq_pins_23F77, by_id, nop, nop, nop, root_of)) return 2;
    Q.changed = seed_of; Q.emit = emit;
    if (!strcmp(argv[2], "refuse")) {   /* a root that is not the display: the reader turns itself off */
        C[0] = (ctx){5, 1, layer(100, 100, 402, 874)};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; st_buf m = {0}; printf("commit %d\n", stq_commit(&Q, &T, ids, 1, 5, 1.0, &m));
        return 0;
    }
    if (!strcmp(argv[2], "cseed2")) {   /* SEC-3376: a commit lands while the walk waits for the lock; a reached context goes; refs balance */
        Q.commit = cseed_of; Q.byId = by_id_n; Q.release = rel_n; Q.lock = lock_bump;
        uint8_t *root = layer(201, 437, 402, 874);
        C[0] = (ctx){5, 1, root, 1}; C[1] = (ctx){0, 0, NULL, 0};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        commit(ids, 1, 1.0);
        D(root, 0x38, 300); C[0].seed = 2; bump_on_lock = 1;   /* a commit, and another landing as the walk takes the lock */
        commit(ids, 1, 1.016);
        printf("moved %u\n", stq_moved(&Q));                /* the walk read the tree under the commit seed it stored */
        C[0].cs = 9; C[0].id = 0;                            /* the reached context is gone before the check */
        printf("moved %u\n", stq_moved(&Q));
        printf("refs %d\n", refs);
        return 0;
    }
    if (!strcmp(argv[2], "reached")) {   /* SEC-3376 F4: a context the commit lists but cannot look up keeps its entry, not reached */
        Q.commit = cseed_of;
        C[0] = (ctx){5, 1, layer(201, 437, 402, 874), 1}; C[1] = (ctx){9, 1, layer(1, 1, 2, 2), 1};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5, 9};
        commit(ids, 2, 1.0);
        C[1].id = 0; commit(ids, 2, 1.016);                 /* listed, not found: kept in the scene, not reached */
        C[1].id = 9; C[1].cs = 7;                            /* back, and moved */
        printf("moved %u\n", stq_moved(&Q));
        return 0;
    }
    if (!strncmp(argv[2], "gb", 2)) {   /* glass B (SEC-glassB-prenote) */
        if ((!strcmp(argv[2], "gbportal") || !strcmp(argv[2], "gbmatch") || !strcmp(argv[2], "gbflags")) && argc > 3 && !strcmp(argv[3], "arena")) {   /* C19: the same scene at known addresses */
            arena = (uint8_t *)mmap((void *)0x5a3c00000000ull, 1u << 26, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
            if (arena == MAP_FAILED) return 3;
            arena += 0x13579b0;   /* every address's low 32 bits distinctive (a base's are 0, found anywhere) */
        }
        Q.commit = cseed_of; Q.lock = lk_n; Q.unlock = ulk_n; Q.byId = by_id_c;
        uint64_t R = 0x00007f3a5c91e2b0ull;
        uint8_t *root = layer(201, 437, 402, 874), *pl = layer(0, 0, 402, 100), *src = layer(0, 0, 402, 874), *two[2] = {pl, src};
        kids(root, two, 2);
        C[0] = (ctx){5, 1, root, 1}; table(&C[0], 16);
        uint32_t ids[] = {5, 9};
        if (!strcmp(argv[2], "gbportal") || !strcmp(argv[2], "gbflip") || !strcmp(argv[2], "gbflags") || !strcmp(argv[2], "gboff") || !strcmp(argv[2], "gbgone") || !strcmp(argv[2], "gbalso")) {
            /* a portal whose source comes later in the walk (C9) */
            uint8_t *h = handle(src), *nd = tput(&C[0], R, h);
            for (int i = 1; i <= 40 && strcmp(argv[2], "gbgone"); i++) tput(&C[0], R + 0x30 * (uint64_t)i, handle(layer(1, 1, 2, 2)));
            uint8_t *pp = portal(pl, R, 5, !strcmp(argv[2], "gbflags") ? 4 : 1 | 2 | 8);   /* gbflags: matchesPosition, which travels */
            uint8_t *px[14] = {0}; if (!strcmp(argv[2], "gbflags")) pobj[npobj++] = pp;
            if (!strcmp(argv[2], "gbflags")) {   /* and portals at sourceLayerOpacityScale 128, with bit 4 (travels), with bit 5 alone
                                                    (crossDisplay, SEC-3393 FU1), with bits 6, 7 and 8, and with bit 9 */
                uint8_t *p2 = layer(0, 0, 9, 9), *p3 = layer(0, 0, 9, 9), *p4 = layer(0, 0, 9, 9), *p5 = layer(0, 0, 9, 9), *p6 = layer(0, 0, 9, 9),
                        *p7 = layer(0, 0, 9, 9), *p8 = layer(0, 0, 9, 9), *nine[9] = {pl, p2, p3, p4, p5, p6, p7, p8, src};
                px[3] = portal(p2, R, 5, 0); px[3][0x2c] = 128; px[4] = portal(p3, R, 5, 1 << 4); px[5] = portal(p4, R, 5, 1 << 5);
                px[9] = portal(p5, R, 5, 1 << 6); px[10] = portal(p6, R, 5, 1 << 7); px[11] = portal(p7, R, 5, 1 << 8);
                px[13] = portal(p8, R, 5, 1 << 9); kids(root, nine, 9);
                px[0] = p2; px[1] = p3; px[2] = p4; px[6] = p5; px[7] = p6; px[8] = p7; px[12] = p8;
                for (int i = 3; i < 14; i++) if (i < 6 || (i > 8 && i != 12)) pobj[npobj++] = px[i]; }
            if (!strcmp(argv[2], "gboff")) {   /* off: a match animation is cut 'anim-kind' as before */
                Q.res = 0; double pt[2] = {0, 0}; uint8_t *an[1] = {match_move(R, 5, 0, 2, pt, 0x1111)};
                P(src, 0x90, (uintptr_t)arr(0x14220, 1, an)); }
            if (!strcmp(argv[2], "gbalso")) {   /* the portal carries an animation that cannot travel (three numbers are no points) */
                double odd[3] = {1, 2, 3}; uint8_t *an[1] = {match_move(R, 5, 0, 3, odd, 0x1111)};
                P(pl, 0x90, (uintptr_t)arr(0x14220, 1, an)); }
            if (argc > 3 && !strcmp(argv[3], "poison")) { Q.lock = lk_p; Q.unlock = ulk_p; tbl_poison(&C[0], 1); }
            if (argc > 3 && !strcmp(argv[3], "poisonall")) { tbl_poison(&C[0], 1); }   /* sanity: poisoned under the lock too: must fail */
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0); commit(ids, 1, 1.016); commit(ids, 1, 1.032);
            if (!strcmp(argv[2], "gbportal") || !strcmp(argv[2], "gbflip")) {   /* the portal's flags change and nothing else: its node is
                described again. gbflip: to crossDisplay with the flags it had, so a resolved portal turns refused (SEC-3393 FU2) */
                U(pp, 0xc, 0x2a | (!strcmp(argv[2], "gbflip") ? 1 | 2 | 8 | 1 << 5 : 1 | 1 << 8) << 8); C[0].seed++; commit(ids, 1, 1.048); }
            if (!strcmp(argv[2], "gbgone")) {   /* C12: the table's nodes and Handle freed (as CA unlinks and frees them), then walked again */
                memset((void *)C[0].bk, 0, 16 * 8); free(nd); free(h);
                C[0].seed++; commit(ids, 1, 1.048); C[0].seed++; commit(ids, 1, 1.064);
            }
            res_stats();
            if (Q.unlock == ulk_p) tbl_poison(&C[0], 0);   /* LSan scans the table again */
            uintptr_t addrs[] = {(uintptr_t)root, (uintptr_t)pl, (uintptr_t)src, (uintptr_t)h, (uintptr_t)nd, C[0].bk, (uintptr_t)&C[0],
                                 (uintptr_t)pp, (uintptr_t)R, (uintptr_t)(R ^ (1ull << 63))};
            for (unsigned i = 0; i < sizeof addrs / sizeof addrs[0]; i++) printf("addr %llx\n", (unsigned long long)addrs[i]);
            for (unsigned i = 0; i < 12; i++) if (px[i]) printf("addr %llx\n", (unsigned long long)(uintptr_t)px[i]);
            return 0;
        }
        if (!strcmp(argv[2], "gbbad")) {   /* C5, C23: each bad header turns the resolver off for the lease; the tap goes on */
            for (int k = 0; k < 7; k++) {
                stq_free(&Q); st_tap_free(&T);
                if (st_tap_init(&T) || stq_init(&Q, &stq_pins_23F77, by_id, nop, nop, nop, root_of)) return 2;
                Q.changed = seed_of; Q.emit = emit; Q.commit = cseed_of;
                uint8_t *r2 = layer(201, 437, 402, 874), *p2 = layer(0, 0, 9, 9), *s2 = layer(0, 0, 50, 50), *k2[2] = {p2, s2};
                kids(r2, k2, 2);
                kept[nkept++] = (uintptr_t)C[0].root; kept[nkept++] = C[0].bk;
                C[0] = (ctx){5, 1, r2, 1}; table(&C[0], 4); tput(&C[0], R, handle(s2)); portal(p2, R, 5, 0);
                kept[nkept++] = C[0].bk;
                switch (k) {
                case 0: C[0].cnt = 0; break;
                case 1: C[0].cnt = 3; C[0].mask = 2; break;
                case 2: C[0].cnt = 1u << 21; C[0].mask = (1u << 21) - 1; C[0].lg = 21; break;
                case 3: C[0].mask = 1; break;
                case 4: C[0].lg = 3; break;
                case 5: C[0].bk = 0x10; break;
                default: C[0].bk += 4; break;
                }
                stq_check(&Q, 5, 402, 874);
                uint32_t one[] = {5};
                commit(one, 1, 1.0);
                C[0].seed++;
                commit(one, 1, 1.016);   /* walked again: the portal is a plain layer, cut 'portal', and the commit goes out */
                printf("bad %d res %d lookups %u bad %llu hit %llu off %d\n", k, Q.res, Q.res_lookups, (unsigned long long)Q.res_bad, (unsigned long long)Q.res_hit, Q.res_off);
            }
            stq_free(&Q);   /* a build missing a pin: off from the start, for that reason */
            stq_pins np = stq_pins_23F77; np.handle_vt = 0;
            if (stq_init(&Q, &np, by_id, nop, nop, nop, root_of)) return 2;
            printf("nopin res %d off %d\n", Q.res, Q.res_off);
            return 0;
        }
        if (!strcmp(argv[2], "gbidcap")) {   /* SEC-3381 F3: a source visited but refused a node (the node cap) in a visited-map slot
                                                 * whose last commit held another layer's node: a miss, never that stale node */
            arena = (uint8_t *)mmap(NULL, 1u << 24, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
            if (arena == MAP_FAILED) return 3;
            uint8_t *r3 = layer(201, 437, 402, 874), *pq = layer(0, 0, 9, 9);
            arena_n = (size_t)1 << 22; uint8_t *s1 = layer(0, 0, 9, 9);
            arena_n = (size_t)2 << 22; uint8_t *s2 = layer(0, 0, 9, 9);   /* l >> 4 differs by 2^18: s1's slot */
            uint8_t *k1[2] = {pq, s1}; kids(r3, k1, 2);
            kept[nkept++] = (uintptr_t)C[0].root; C[0].root = r3;
            uint8_t *h = handle(s1); tput(&C[0], R, h); portal(pq, R, 5, 0);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0); commit(ids, 1, 1.016);   /* the portal's source: s1's node */
            res_stats();
            uint8_t *k2[2] = {pq, s2}; kids(r3, k2, 2); P(h, 0x10, (uintptr_t)s2);   /* s1 gone; the Handle now names s2 */
            uint32_t had = T.count; T.count = ST_MAX_NODES; C[0].seed++;
            commit(ids, 1, 1.032);   /* s2 is visited in s1's slot and refused a node */
            T.count = had;
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbpoints")) {   /* C8, C20: match-move points that are odd in count, too many, not finite, or not a Vector */
            /* and F5.3: finite points past STQ_POINT_MAX (2e6, -1e7, and the next double past 1e6: SEC-3386 FU3) are refused as
             * f64s; +-1e6 itself travels (1e300 never reached the cast: stq_fin refuses 1e30 and up) */
            double odd[3] = {1, 2, 3}, nan2[2] = {NAN, 1}, many[130], huge[2] = {2e6, 0}, far[2] = {0, -1e7}, edge[2] = {1e6, -1e6},
                   past[2] = {0, nextafter(1e6, INFINITY)};
            for (int i = 0; i < 130; i++) many[i] = i;
            uint8_t *notv = match_move(R, 5, 0, 0, NULL, 0x4444); P(notv, 0x88, (uintptr_t)arr(0x14220, 0, NULL));
            uint8_t *bad[8] = {match_move(R, 5, 0, 3, odd, 0x1111), match_move(R, 5, 0, 130, many, 0x2222), match_move(R, 5, 0, 2, nan2, 0x3333), notv,
                               match_move(R, 5, 0, 2, huge, 0x5555), match_move(R, 5, 0, 2, far, 0x6666), match_move(R, 5, 0, 2, edge, 0x7777),
                               match_move(R, 5, 0, 2, past, 0x8888)};
            uint8_t *ls[9];
            for (int i = 0; i < 8; i++) { ls[i] = layer(0, 0, 9, 9); P(ls[i], 0x90, (uintptr_t)arr(0x14220, 1, &bad[i])); }
            ls[8] = src; kids(root, ls, 9);
            tput(&C[0], R, handle(src));
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0);
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbprobe")) {   /* C10: 70 layers whose visited-map slots collide; the source is the last: past 64 probes */
            arena = (uint8_t *)mmap(NULL, 1u << 29, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
            if (arena == MAP_FAILED) return 3;
            static uint8_t *col[71];
            for (int i = 0; i < 70; i++) { arena_n = (size_t)i << 22; col[i] = layer(0, 0, 9, 9); }   /* l >> 4 differs by 2^18: one slot */
            arena_n = (size_t)100 << 22;
            uint8_t *r3 = layer(201, 437, 402, 874), *pq = layer(0, 0, 9, 9);
            col[70] = pq; kids(r3, col, 71);
            kept[nkept++] = (uintptr_t)C[0].root; C[0].root = r3;
            tput(&C[0], R, handle(col[69])); tput(&C[0], R + 0x40, handle(col[0]));
            portal(pq, R, 5, 0);
            uint8_t *pz = layer(0, 0, 9, 9), *four[72]; memcpy(four, col, sizeof col); four[71] = pz; portal(pz, R + 0x40, 5, 0); kids(r3, four, 72);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0);
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbchain")) {   /* C6: a node that links to itself, a 65-node chain, a `next` of 0x10 */
            table(&C[0], 1024);
            uint64_t ra = R, rb = R + 0x40, rc = R + 0x80;
            uintptr_t *bk = (uintptr_t *)C[0].bk;
            uint8_t *self = obj(0x18); P(self, 0, (uintptr_t)self); P(self, 8, 1); bk[stq_res_hash(ra) & 1023] = (uintptr_t)self;
            uint8_t *prev = NULL;
            for (int i = 0; i < 65; i++) { uint8_t *n = obj(0x18); P(n, 8, i == 64 ? rb ^ (1ull << 63) : 2); P(n, 0x10, (uintptr_t)handle(src));
                                           if (prev) P(prev, 0, (uintptr_t)n); else bk[stq_res_hash(rb) & 1023] = (uintptr_t)n; prev = n; }
            uint8_t *bad = obj(0x18); P(bad, 0, 0x10); P(bad, 8, 3); bk[stq_res_hash(rc) & 1023] = (uintptr_t)bad;
            printf("buckets %d\n", (stq_res_hash(ra) & 1023) != (stq_res_hash(rb) & 1023) && (stq_res_hash(rb) & 1023) != (stq_res_hash(rc) & 1023) &&
                   (stq_res_hash(ra) & 1023) != (stq_res_hash(rc) & 1023));
            uint8_t *p3[4] = {layer(0, 0, 9, 9), layer(0, 0, 9, 9), layer(0, 0, 9, 9), src};
            portal(p3[0], ra, 5, 0); portal(p3[1], rb, 5, 0); portal(p3[2], rc, 5, 0); kids(root, p3, 4);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0);
            printf("nodes %u\n", Q.res_nodes);
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbhandle")) {   /* C7: another class (0x18 bytes, type byte 0x16, refcount 1, the source at +0x10), refcount 0, type byte not 0x16, a Handle */
            uint8_t *other = obj(0x18); P(other, 0, vt(0x13858)); U(other, 8, 1); other[0xc] = 0x16; P(other, 0x10, (uintptr_t)src);
            uint8_t *rc0 = handle(src); U(rc0, 8, 0);
            uint8_t *ty = handle(src); ty[0xc] = 0x15;
            tput(&C[0], R, other); tput(&C[0], R + 0x40, rc0); tput(&C[0], R + 0x80, ty); tput(&C[0], R + 0xc0, handle(src));
            uint8_t *p5[5] = {layer(0, 0, 9, 9), layer(0, 0, 9, 9), layer(0, 0, 9, 9), layer(0, 0, 9, 9), src};
            for (int i = 0; i < 4; i++) portal(p5[i], R + 0x40 * (uint64_t)i, 5, 0);
            kids(root, p5, 5);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0);
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbctx") || !strcmp(argv[2], "gbctxpos")) {   /* C10, C14, C15: two contexts walked one at a time;
                                                                             gbctxpos: every portal with matchesPosition and allowsBackdropGroups */
            unsigned pf = !strcmp(argv[2], "gbctxpos") ? 1 << 2 | 1 << 4 : 0;
            uint8_t *root9 = layer(0, 0, 100, 100), *in9 = layer(0, 0, 50, 50), *p9 = layer(0, 0, 10, 10), *k9[2] = {p9, in9};
            kids(root9, k9, 2);
            C[1] = (ctx){9, 1, root9, 1}; table(&C[1], 16);
            uint8_t *pa = layer(0, 0, 9, 9), *pb = layer(0, 0, 9, 9), *pc = layer(0, 0, 9, 9), *k5[4] = {pa, pb, pc, src};
            kids(root, k5, 4);
            tput(&C[0], R, handle(in9));               /* ctx 5's table names a layer walked in ctx 9: not ctx 5's (C10) */
            tput(&C[1], R + 0x40, handle(in9));        /* ctx 9's own source: resolved under ctx 9's lock */
            portal(pa, R, 5, pf); portal(pb, R + 0x40, 9, pf); portal(pc, R, 11, pf); portal(p9, R + 0x40, 9, pf);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            uint32_t ids95[] = {9, 5};   /* ctx 9 first: its layers are visited when ctx 5's sources are resolved */
            commit(ids95, 2, 1.0); commit(ids95, 2, 1.016);
            printf("byid11 %u\n", byid_calls[11]);
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbcycle")) {   /* C13: a portal sourcing itself, and one sourcing its own parent */
            uint8_t *par = layer(0, 0, 50, 50), *inner = layer(0, 0, 9, 9), *self = layer(0, 0, 9, 9), *k1[1] = {inner}, *k2[3] = {par, self, src};
            kids(par, k1, 1); kids(root, k2, 3);
            tput(&C[0], R, handle(self)); tput(&C[0], R + 0x40, handle(par));
            portal(self, R, 5, 0); portal(inner, R + 0x40, 5, 0);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0); commit(ids, 1, 1.016);
            res_stats();
            return 0;
        }
        if (!strcmp(argv[2], "gbcaps")) {   /* C21: 600 sources in ctx 5 and 300 in ctx 9 in one commit; then chains of 64 */
            static uint8_t *many[601], *more[301];
            table(&C[0], 1024);
            for (int i = 0; i < 600; i++) { many[i] = layer(0, 0, 9, 9); portal(many[i], R + 0x40 * (uint64_t)i, 5, 0); tput(&C[0], R + 0x40 * (uint64_t)i, handle(src)); }
            many[600] = src; kids(root, many, 601);
            uint8_t *root9 = layer(0, 0, 100, 100), *src9 = layer(0, 0, 50, 50);   /* each context queues under 512; the commit's lookups stop at 512 */
            C[1] = (ctx){9, 1, root9, 1}; table(&C[1], 1024);
            for (int i = 0; i < 300; i++) { more[i] = layer(0, 0, 9, 9); portal(more[i], R + 0x40 * (uint64_t)i, 9, 0); tput(&C[1], R + 0x40 * (uint64_t)i, handle(src9)); }
            more[300] = src9; kids(root9, more, 301);
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 2, 1.0);
            printf("lookups %u nodes %u\n", Q.res_lookups, Q.res_nodes);
            table(&C[0], 1);   /* one bucket: a node that links to itself, so every lookup reads 64 nodes */
            uint8_t *self = obj(0x18); P(self, 0, (uintptr_t)self); P(self, 8, 1); *(uintptr_t *)C[0].bk = (uintptr_t)self;
            C[0].seed++; commit(ids, 1, 1.016);
            printf("lookups %u nodes %u\n", Q.res_lookups, Q.res_nodes);
            res_stats();
            return 0;
        }
        if (!strncmp(argv[2], "gbmatch", 7)) {   /* C8: match animations name their source by (render id, context); resolved like a portal.
                                                  * gbmatchcc, gbmatchmt: the property is cornerCurve (0xa2) or meshTransform (0x203),
                                                  * as glass's SDF elements match them */
            double pts[2] = {0.5, 0.25};
            uint8_t *m = layer(0, 0, 20, 20), *k2[2] = {m, src};
            kids(root, k2, 2);
            uint8_t *mh = handle(src), *mnd = tput(&C[0], R, mh);
            uint8_t *basic = anim(0x13e68, 5, 0, timing(0, 1, 0, 0), kp2(0x21b, 0) & 0xffffffffu, 0x3333);   /* opacity 0 -> 1 */
            P(basic, 0x70, (uintptr_t)v1(0)); P(basic, 0x78, (uintptr_t)v1(1));   /* +0x68 0, +0x70 a pointer: never taken for a source */
            uint8_t *an[3] = {match_move(R, 5, 1u << 25 | 1u << 26 | 1u << 30, 2, pts, 0x1111), match_prop(R, 5, kp2(argv[2][7] == 'c' ? 0xa2 : argv[2][7] == 'm' ? 0x203 : 0x239, 0) & 0xffffffffu, 0x2222), basic};
            P(m, 0x90, (uintptr_t)arr(0x14220, 3, an));
            printf("check %d\n", stq_check(&Q, 5, 402, 874));
            commit(ids, 1, 1.0); commit(ids, 1, 1.016);
            res_stats();
            uintptr_t addrs[] = {(uintptr_t)root, (uintptr_t)m, (uintptr_t)src, (uintptr_t)mh, (uintptr_t)mnd, C[0].bk, (uintptr_t)&C[0],
                                 (uintptr_t)an[0], (uintptr_t)R, (uintptr_t)(R ^ (1ull << 63))};
            for (unsigned i = 0; i < sizeof addrs / sizeof addrs[0]; i++) printf("addr %llx\n", (unsigned long long)addrs[i]);
            return 0;
        }
        return 4;
    }
    if (!strcmp(argv[2], "rdigest")) {   /* SEC-3376 F3: a render's walks share one digest budget too */
        Q.commit = cseed_of;
        uint8_t *pa = obj((size_t)4096 * 1280), *pb = obj((size_t)6144 * 2048);
        uint8_t *a = layer(10, 10, 100, 100), *b = layer(10, 200, 100, 100);
        P(a, 0x68, (uintptr_t)image(1, 1024, 1280, 4096, pa));   /* 5 MiB of pixels */
        P(b, 0x68, (uintptr_t)image(1, 1536, 2048, 6144, pb));   /* 12 MiB: with the 5 the render spent, past 16 MiB */
        free(pa); free(pb);                                      /* image() keeps its own copy */
        uint8_t *root = layer(201, 437, 402, 874), *one[1] = {a}, *two[2] = {a, b};
        kids(root, one, 1);
        C[0] = (ctx){5, 1, root, 1};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        walk_ids[0] = 5; walk_n = 1; walk_bump = 0;
        stq_render_begin(&Q); commit(walk_ids, 1, walk_media);   /* the settle walk follows a moment later: a is not due again */
        memcpy(&held[0], root + 0x70, 8);
        kids(root, two, 2); C[0].cs++;                         /* a commit lands: the second picture appears */
        uint64_t before = Q.dig_bytes;
        unsigned k = stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS);
        printf("settle %u digested %llu\n", k, (unsigned long long)(Q.dig_bytes - before));   /* without the carry: b, 12 MiB */
        stq_render_end(&Q);
        return 0;
    }
    if (!strcmp(argv[2], "after")) {   /* item I part 2: the walk after the render, within what is left of its budget */
        Q.commit = cseed_of;
        uint8_t *root = layer(201, 437, 402, 874);
        C[0] = (ctx){5, 1, root, 1};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        walk_ids[0] = 5; walk_n = 1; walk_bump = 0;
        stq_render_begin(&Q); commit(walk_ids, 1, 1.0); stq_render_end(&Q);   /* the walk next to the render, at 1.0 */
        printf("after %u\n", stq_after_render(&Q, &after_at, 1.017, T.media, after_walk, NULL));   /* nothing moved: none */
        D(root, 0x38, 320); C[0].cs++;                                         /* a commit lands while the render draws */
        unsigned k = stq_after_render(&Q, &after_at, 1.017, T.media, after_walk, NULL);   /* stamped 1.017, the render's */
        printf("after %u rnd %d moved %u at %g\n", k, Q.rnd, stq_moved(&Q), after_at);   /* no render left open, stamp cleared */
        D(root, 0x38, 330); C[0].cs++;
        k = stq_after_render(&Q, &after_at, 1.010, T.media, after_walk, NULL);  /* a render before the last commit: 1.017 */
        printf("after %u\n", k);
        D(root, 0x38, 340); C[0].cs++;
        k = stq_after_render(&Q, &after_at, 1e299, T.media, after_walk, NULL);  /* out of bounds: the walk's own moment */
        printf("after %u\n", k);
        walk_bump = 1; C[0].cs++; walks = 0;
        k = stq_after_render(&Q, &after_at, 1.05, T.media, after_walk, NULL);
        printf("after %u walks %u\n", k, walks);                               /* moving on every walk: still one */
        printf("media %g %g %g %g %g %g %g\n", stq_after_media(2.5, 2.4), stq_after_media(2.3, 2.4), stq_after_media(0, 2.4),
               stq_after_media(NAN, 2.4), stq_after_media(INFINITY, 2.4), stq_after_media(1e299, 2.4), stq_after_media(STQ_MEDIA_MOST, 2.4));
        printf("commit-media %g %g %g\n", stq_commit_media(0, 5.0, 4.0), stq_commit_media(4.5, 5.0, 4.0), stq_commit_media(0, 3.0, 4.0));
        printf("time %d %d %d %d %d\n", stq_after_time(100, 100 + 2000000, 0, 0), stq_after_time(100, 100 + 1999999, 0, 0),
               stq_after_time(100, 100 + 8000000, 9000000, 3), stq_after_time(100, 100 + 7999999, 9000000, 3), stq_after_time(200, 100, 0, 0));
        Q.ok = 0; printf("after %u\n", stq_after_render(&Q, &after_at, 2.0, T.media, after_walk, NULL));   /* reader off: no walk */
        return 0;
    }
    if (!strcmp(argv[2], "afterbudget")) {   /* the walk after the render shares the render's visit budget */
        Q.commit = cseed_of;
        uint8_t *leaf = layer(1, 1, 2, 2), *p[8], *lots[12500];
        for (int i = 0; i < 12500; i++) lots[i] = leaf;
        for (int i = 0; i < 8; i++) { p[i] = layer(10, 10, 4, 4); kids(p[i], lots, 12500); }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, p, 4);   /* ~50k visits */
        C[0] = (ctx){5, 1, root, 1};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        walk_ids[0] = 5; walk_n = 1; walk_bump = 1;
        stq_render_begin(&Q); commit(walk_ids, 1, 1.0); stq_render_end(&Q); C[0].cs++;
        printf("after %u spent %u\n", stq_after_render(&Q, &after_at, 1.0, T.media, after_walk, NULL), Q.rnd_vis);   /* one more fits in 120k */
        kids(root, p, 8); C[0].cs++;                                                        /* ~100k: none fits after it */
        stq_render_begin(&Q); commit(walk_ids, 1, 3.0); stq_render_end(&Q); C[0].cs++;
        printf("after %u spent %u\n", stq_after_render(&Q, &after_at, 3.0, T.media, after_walk, NULL), Q.rnd_vis);
        return 0;
    }
    if (!strcmp(argv[2], "rbudget")) {   /* SEC-3376 F3: a render's walks share one visit budget */
        Q.commit = cseed_of;
        uint8_t *leaf = layer(1, 1, 2, 2), *p[4], *lots[12500];
        for (int i = 0; i < 12500; i++) lots[i] = leaf;      /* one layer listed 12,500 times: 12,500 visits, one node */
        for (int i = 0; i < 4; i++) { p[i] = layer(10, 10, 4, 4); kids(p[i], lots, 12500); }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, p, 4);
        C[0] = (ctx){5, 1, root, 1};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        walk_ids[0] = 5; walk_n = 1; walk_bump = 1;
        stq_render_begin(&Q); commit(walk_ids, 1, 1.0); C[0].cs++;   /* the walk next to the render: ~50k visits */
        unsigned k = stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS);   /* one more fits in 120k, a second does not */
        printf("settle %u spent %u moved %u\n", k, Q.rnd_vis, stq_moved(&Q));
        stq_render_end(&Q);
        stq_render_end(&Q);
        uint8_t *root2 = layer(201, 437, 402, 874), *pp[8];
        for (int i = 0; i < 8; i++) { pp[i] = layer(10, 10, 4, 4); kids(pp[i], lots, 12500); }
        kids(root2, pp, 8); C[0].root = root2; C[0].cs++;    /* a tree of ~100k visits: no settle walk fits after it */
        stq_render_begin(&Q); commit(walk_ids, 1, 3.0); C[0].cs++;
        k = stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS);
        printf("settle %u spent %u\n", k, Q.rnd_vis);
        stq_render_end(&Q); Q.rnd_vis = 0;
        k = stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS);   /* outside a render: the per-walk caps only, as before */
        printf("settle %u\n", k);
        return 0;
    }
    if (!strcmp(argv[2], "cseed")) {   /* #3372: a commit's layers are in, and its commit seed moved, before its changed seed */
        Q.commit = cseed_of;
        uint8_t *root = layer(201, 437, 402, 874);
        C[0] = (ctx){5, 1, root, 1}; C[1] = (ctx){9, 1, layer(1, 1, 2, 2), 1};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5, 9};
        commit(ids, 2, 1.0);
        printf("moved %u\n", stq_moved(&Q));
        commit(ids, 1, 1.016);                                  /* nothing moved: skipped (context 9 leaves the stream) */
        D(root, 0x38, 300); C[0].cs = 2;                        /* a commit in, the changed seed not moved yet */
        printf("moved %u\n", stq_moved(&Q));
        commit(ids, 1, 1.032);                                  /* walked: the new position is sent */
        C[0].seed = 2;                                          /* mark_changed, after the walk */
        printf("moved %u\n", stq_moved(&Q));
        commit(ids, 1, 1.048);                                  /* walked again: nothing new */
        C[1].cs = 5;                                            /* not reached by the last commit: not counted */
        printf("moved %u\n", stq_moved(&Q));
        walk_ids[0] = 5; walk_n = 1;
        printf("settle %u\n", stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS));   /* nothing moved: no walk */
        C[0].cs = 3; D(root, 0x38, 310);
        printf("settle %u\n", stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS));   /* one commit late: one walk */
        walk_bump = 1; C[0].cs++; walks = 0;
        unsigned k = stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS);   /* moves on every walk: STQ_SETTLE_WALKS, no more */
        printf("settle %u walks %u moved %u\n", k, walks, stq_moved(&Q));
        Q.ok = 0; printf("settle %u\n", stq_settle(&Q, settle_walk, NULL, STQ_SETTLE_WALKS));   /* reader off: no walk */
        return 0;
    }
    if (!strcmp(argv[2], "limits")) {
        uint8_t *root = layer(201, 437, 402, 874);
        /* a DAG: 30 levels, each listing the next layer twice (2^30 paths): walked once per layer */
        uint8_t *chain[31]; chain[30] = layer(1, 1, 1, 1);
        for (int i = 29; i >= 0; i--) { chain[i] = layer(1, 1, 1, 1); uint8_t *two[2] = {chain[i + 1], chain[i + 1]}; kids(chain[i], two, 2); }
        /* an image past one message (2048 x 2048 x 4 = 16 MiB): tiled before any work */
        size_t bign = (size_t)2048 * 2048 * 4; uint8_t *bigpx = obj(bign);
        uint8_t *bigo = obj(0xc0); P(bigo, 0, vt(-0x1018)); U(bigo, 0x10, 2048); U(bigo, 0x14, 2048); bigo[0xa8] = 1; P(bigo, 0xb0, 2048 * 4); P(bigo, 0x70, (uintptr_t)bigpx);
        uint8_t *big = layer(10, 10, 4, 4); P(big, 0x68, (uintptr_t)bigo);
        /* an image the ring cannot take now (emit refuses): tiled now, retried and named next commit */
        uint8_t px[16]; memset(px, 200, sizeof px);
        uint8_t *later = layer(20, 20, 2, 2); P(later, 0x68, (uintptr_t)image(1, 2, 2, 8, px));
        /* invisible layers: no pixels shipped, no hosted context followed */
        uint8_t *hid = layer(30, 30, 2, 2); hid[0x2d] = 4; P(hid, 0x68, (uintptr_t)image(1, 2, 2, 8, px));
        uint8_t *hl = layer(40, 40, 2, 2); hl[0x24] = 0; uint8_t *sub = obj(0x40); P(sub, 0, vt(0x2ce0)); U(sub, 0x1c, 9); P(ext(hl), 0, (uintptr_t)sub);
        /* a path past the per-path budget: the shape is tiled */
        uint32_t np = 40000; uint8_t *pth = obj(0x40); P(pth, 0, vt(0x9960)); U(pth, 0x14, np); U(pth, 0x18, np);
        uint8_t *pp = obj((size_t)16 * np), *pc = obj(np); memset(pc, 2, np); pc[0] = 1; P(pth, 0x20, (uintptr_t)pp); P(pth, 0x28, (uintptr_t)pc);
        uint8_t *sh = layer(50, 50, 2, 2), *shs = obj(0xc0); P(shs, 0, vt(0x1940)); P(shs, 0x10, (uintptr_t)pth); P(ext(sh), 0, (uintptr_t)shs);
        uint8_t *ks[] = {chain[0], big, later, hid, hl, sh}; kids(root, ks, 6);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){9, 1, layer(1, 1, 1, 1)};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        emit_cap = 0; T.snapshot = 1; commit(ids, 1, 1.0);
        printf("visits %u scratch %zu\n", Q.vis_n, Q.scratch_cap);
        emit_cap = (size_t)-1; commit(ids, 1, 1.1);   /* the context did not move: walked again for the left-over image */
        return 0;
    }
    if (!strcmp(argv[2], "latch")) {   /* a RAWIMAGE write fails mid-walk: the delta stays a COMMIT, the next is a SNAPSHOT */
        uint8_t px[16]; memset(px, 7, sizeof px);
        uint8_t *root = layer(201, 437, 402, 874), *a = layer(10, 10, 2, 2), *b = layer(20, 20, 2, 2);
        P(a, 0x68, (uintptr_t)image(1, 2, 2, 8, px));
        uint8_t *ks[] = {a, b}; kids(root, ks, 2);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; fail_snaps = 1;
        T.snapshot = 1; commit(ids, 1, 1.0);
        memset(px, 9, sizeof px); P(b, 0x68, (uintptr_t)image(1, 2, 2, 8, px)); C[0].seed = 2;
        emit_cap = 0; commit(ids, 1, 1.1);
        emit_cap = (size_t)-1; commit(ids, 1, 1.2);
        return 0;
    }
    if (!strcmp(argv[2], "halfcap")) {   /* the SNAPSHOT forced when ids pass half the cap carries its PATH ops */
        uint8_t *root = layer(201, 437, 402, 874), *ks[3];
        for (int i = 0; i < 3; i++) {
            uint8_t *pth = obj(0x40); P(pth, 0, vt(0x9960)); U(pth, 0x14, 3); U(pth, 0x18, 3);
            double pp[6] = {0, 0, 10.0 + i, 0, 0, 5}; uint8_t *ppm = obj(48); memcpy(ppm, pp, 48); P(pth, 0x20, (uintptr_t)ppm);
            uint8_t *pc = obj(8); pc[0] = 1; pc[1] = 2; pc[2] = 2; P(pth, 0x28, (uintptr_t)pc);
            ks[i] = layer(10.0 * i, 10, 10, 5); uint8_t *ss = obj(0xc0); P(ss, 0, vt(0x1940)); P(ss, 0x10, (uintptr_t)pth); P(ext(ks[i]), 0, (uintptr_t)ss);
        }
        kids(root, ks, 3);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        T.next_id = ST_MAX_ID / 2 + 1; C[0].seed = 2; commit(ids, 1, 1.1);
        printf("next %u\n", T.next_id);
        return 0;
    }
    if (!strcmp(argv[2], "starve")) {   /* 7 images of 5.5 MiB, all changing every commit: none waits for good */
        enum { N = 7, W = 1200, H = 1200 };
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], *io[N];
        for (int i = 0; i < N; i++) {
            uint8_t *px = obj((size_t)W * H * 4); memset(px, i, (size_t)W * H * 4);
            io[i] = image(1, W, H, W * 4, px); free(px); ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)io[i]);
        }
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 9; c++) {
            for (int i = 0; i < N; i++) { U(io[i], 0x28, (uint32_t)c + 1); ((uint8_t *)stq_ptr(io[i], 0x70))[0] = (uint8_t)(c * 16 + i); }
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.016);
        }
        return 0;
    }
    if (!strncmp(argv[2], "slow", 4)) {   /* slowlist, slowlist-off: 60 rows of 32 KB, a ring of 1 MB, a reader of 128 KB a tick */
        enum { N = 60, W = 90, H = 91 };
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], *px = obj((size_t)W * H * 4);
        for (int i = 0; i < N; i++) { memset(px, i + 1, 64); ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)image(11, W, H, W * 4, px)); }
        kids(root, ks, N); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; int off = !strcmp(argv[2], "slowlist-off"), all = 0;
        ring = (st_ring){.fd = -1, .tick = -1, .epoch = 42, .cap = 1u << 20}; Q.emit = ring_emit; Q.room = off ? NULL : ring_room;
        T.snapshot = 1;
        for (int c = 0; c < 40; c++) {
            uint64_t was = overrun, told = T.commits;
            D(root, 0x38, 201 + c); C[0].seed = (uint32_t)c + 2; ring_tick(ids, 1.0 + c * 0.016, 128u << 10);
            if (T.commits != told + 1) printf("tick %d said nothing\n", c);
            if (!off && stq_waits(&Q) != (shipped < N)) printf("tick %d: whether images wait is not said\n", c);
            if (overrun != was) T.snapshot = 1;   /* the reader asks for everything again */
            if (!all && shipped >= N) all = c;
        }
        printf("overrun %d shipped %llu all by %d waits %d\n", overrun > 0, (unsigned long long)shipped, all, Q.ring_waits > 0);
        free(px);
        return 0;
    }
    if (!strncmp(argv[2], "pair", 4)) {   /* pairA-B: the same rows, and two readers of A and B KB a tick (B 0: only one) for 20 s */
        enum { N = 60, W = 90, H = 91 };
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], *px = obj((size_t)W * H * 4);
        for (int i = 0; i < N; i++) { memset(px, i + 1, 64); ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)image(11, W, H, W * 4, px)); }
        kids(root, ks, N); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; unsigned kb[2] = {0}; sscanf(argv[2] + 4, "%u-%u", &kb[0], &kb[1]);
        uint64_t at[2] = {0}, over[2] = {0}, upto = 0, ask = 0, pause = 0; int starts = 1, first = -1, whole = 0, waits = 0;
        ring = (st_ring){.fd = -1, .tick = -1, .epoch = 42, .cap = 1u << 20}; Q.emit = ring_emit; Q.room = ring_room; T.snapshot = 1;
        for (int c = 0; c < 1250; c++) {
            uint64_t now = 1000000000ull + (uint64_t)c * 16000000;
            for (int i = 0; i < 2; i++) {
                if (!kb[i]) continue;
                if (ring.head - at[i] > ring.cap) {   /* it asks for everything, later each time (scenetap's slowness) */
                    over[i]++; pause = pause ? pause * 2 : 2000000000ull; ask = now + pause; waits = i; }
                /* while it waits it drops what comes, which is quick */
                at[i] = (ask && waits == i) || ring.head - at[i] <= kb[i] << 10 ? ring.head : at[i] + (kb[i] << 10);
                if (dem.place[i].pos != at[i] || !dem.place[i].reader) dem.place[i] = (st_place){7u + (unsigned)i, 42, at[i], 0, 1};
            }
            if (ask && now >= ask) { ask = 0; T.snapshot = 1; starts++; shipped = 0; upto = 0; }
            st_demand_slowest(&dem, &ring, now); reader = ring.head;   /* ring_put's own reader is not used here */
            D(root, 0x38, 201 + c); C[0].seed = (uint32_t)c + 2;
            st_buf m = {0}; if (stq_commit(&Q, &T, ids, 1, 5, 1.0 + c * 0.016, &m) > 0) ring_put(m.n);
            free(m.p);
            if (shipped >= N && !upto) upto = ring.head;
            if (upto && at[0] >= upto) { whole++; if (first < 0) first = c; }
        }
        printf("overrun %llu %llu starts %d first %d whole %d\n", (unsigned long long)over[0], (unsigned long long)over[1], starts, first, whole);
        free(px);
        return 0;
    }
    if (!strncmp(argv[2], "drain", 5) || !strncmp(argv[2], "early", 5)) {   /* drainN: 7 images of 176 KB and one of 476 KB, all changing every tick, a ring of 1 MB, a reader of N KB a tick */
        enum { N = 8, BIG = 345 }; int early = *argv[2] == 'e', W = early ? 88 : 212, big = early ? 0 : N - 1;   /* earlyN: 7 of 30 KB, and the large one is the first of the walk */
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], *io[N]; int last[N], worst[N] = {0}; uint64_t kb = (uint64_t)atoi(argv[2] + 5);
        for (int i = 0; i < N; i++) {
            int s = i == big ? BIG : W; uint8_t *px = obj((size_t)s * s * 4); io[i] = image(1, (uint32_t)s, (uint32_t)s, (uint32_t)s * 4, px); free(px);
            ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)io[i]); last[i] = -1;
        }
        kids(root, ks, N); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; ring = (st_ring){.fd = -1, .tick = -1, .epoch = 42, .cap = 1u << 20}; Q.emit = ring_emit; Q.room = ring_room;
        T.snapshot = 1;
        for (int c = 0; c < (kb < 8 ? 2400 : 160); c++) {
            uintptr_t had[N]; for (int i = 0; i < N; i++) {
                U(io[i], 0x28, (uint32_t)c + 1); memcpy((void *)stq_ptr(io[i], 0x70), &(uint32_t){(uint32_t)c * 16 + (uint32_t)i}, 4); stq_img *s = stq_img_slot(&Q, (uintptr_t)io[i]); had[i] = s->key; }
            C[0].seed = (uint32_t)c + 2; ring_tick(ids, 1.0 + c * 0.016, kb << 10);
            for (int i = 0; i < N; i++) {   /* the ticks between two times this image went out */
                if (stq_img_slot(&Q, (uintptr_t)io[i])->key != had[i]) last[i] = c;
                if (c - last[i] > worst[i]) worst[i] = c - last[i]; }
        }
        printf("overrun %d worst", overrun > 0 || more); for (int i = 0; i < N; i++) printf(" %d", worst[i]);
        printf("\n");
        return 0;
    }
    if (!strcmp(argv[2], "reused")) {   /* a label counting to 50 in one buffer, then in three by turns; a big image beside it */
        enum { W = 60, H = 20, BW = 1024, BH = 512 };
        uint8_t *root = layer(201, 437, 402, 874), *l = layer(60, 60, 60, 20), *g = layer(60, 200, 100, 50), *px = obj(W * H * 4), *io[3];
        uint8_t *big = obj((size_t)BW * BH * 4), *still = layer(60, 400, 60, 20);
        for (int k = 0; k < 3; k++) io[k] = image(11, W, H, W * 4, px);   /* every word of the three alike but the pixel address */
        uint8_t *bo = image(11, BW, BH, BW * 4, big), *bp = (uint8_t *)stq_ptr(bo, 0x70), *ks[] = {l, g, still};
        P(g, 0x68, (uintptr_t)bo); P(still, 0x68, (uintptr_t)image(11, W, H, W * 4, px));
        kids(root, ks, 3);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 100; c++) {
            uint8_t *o = io[c < 50 ? 0 : c % 3], *p = (uint8_t *)stq_ptr(o, 0x70);
            memset(p, 0, W * H * 4); p[4 * (c % W)] = 1; p[4 * W * H - 1 - c] = (uint8_t)(c + 1);   /* the value drawn: one pixel, near an edge */
            P(l, 0x68, (uintptr_t)o);
            if (c == 30) U((uint8_t *)stq_ptr(still, 0x68), 0x28, 9);   /* other words, the same pixels: named again, not sent again */
            if (c == 60) bp[(size_t)BW * BH * 4 - 1] = 7;   /* and the big one once */
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.016);
        }
        uint64_t late = Q.dig_late, walked = Q.layers;
        for (int c = 0; c < 20; c++) commit(ids, 1, 2.6 + c * 0.016);   /* a still screen: looked at once more for the big one, then never */
        uint64_t after = Q.layers;
        for (int c = 0; c < 20; c++) commit(ids, 1, 3.0 + c * 0.016);
        printf("late %d walked %d still %d\n", late > 0, after > walked && after - walked <= 4 * 8, (int)(Q.layers - after));
        free(px); free(big);
        return 0;
    }
    if (!strcmp(argv[2], "turns")) {   /* 40 images of 1 MB, more than a commit looks at: the last one's change is sent too */
        enum { N = 40, W = 512, H = 512 };
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], *px = obj((size_t)W * H * 4), *last = NULL;
        for (int i = 0; i < N; i++) { memset(px, i, 64); uint8_t *o = image(11, W, H, W * 4, px); last = (uint8_t *)stq_ptr(o, 0x70); ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)o); }
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 80; c++) {
            if (c >= 40) last[(size_t)W * H * 4 - 1] = (uint8_t)(c < 60 ? 99 : 100);
            D(root, 0x38, 201 + c); C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.016);
        }
        free(px);
        return 0;
    }
    if (!strncmp(argv[2], "churn", 5)) {   /* N images of 5.5 MiB, each layer gets a new image object every commit (N5) */
        enum { W = 1200, H = 1200, M = 12 };
        int N = atoi(argv[2] + 5); if (N < 1 || N > M) return 2;
        uint8_t *root = layer(201, 437, 402, 874), *ks[M], *px[M];
        for (int i = 0; i < N; i++) { px[i] = obj((size_t)W * H * 4); memset(px[i], i + 1, (size_t)W * H * 4); ks[i] = layer(10.0 * i, 10, 4, 4); }
        kids(root, ks, (unsigned)N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1;
        unsigned nh = 0;   /* replaced objects stay reachable in held (no leak report) */
        for (int c = 0; c < 12; c++) {
            if (c == 6) { held[nh++] = stq_ptr(root, 0x70); kids(root, ks, (unsigned)N - 1); }   /* the last layer leaves the tree, maybe while it waits */
            for (int i = 0; i < N; i++) {   /* a fresh object (the old one stays reachable) over the layer's pixels */
                uint8_t *o = obj(0xc0); P(o, 0, vt(-0x1018)); U(o, 0x10, W); U(o, 0x14, H); o[0xa8] = 1; P(o, 0xb0, W * 4);
                px[i][0] = (uint8_t)(c * 16 + i); P(o, 0x70, (uintptr_t)px[i]); if (c) held[nh++] = stq_ptr(ks[i], 0x68); P(ks[i], 0x68, (uintptr_t)o);
            }
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.016);
        }
        return 0;
    }
    if (!strcmp(argv[2], "first")) {   /* a surface that has just come is read at once, within a bound for one and for a second */
        firsts = 1;
        fsurf *a = fsurface(0x42475241u, 8, 8, 40), *b = fsurface(0x42475241u, 8, 8, 50), *c3 = fsurface(0x42475241u, 700, 600, 60);   /* 700 x 600: 1.6 MB, past the bound for one */
        uint8_t *root = layer(201, 437, 402, 874), *ks[4];
        fsurf *each[3] = {a, b, c3}; for (int i = 0; i < 3; i++) { ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)surface(each[i], each[i]->w, each[i]->h)); }
        ks[3] = layer(40, 10, 4, 4);   /* a video that brings every frame as a new surface of 600 KB */
        kids(root, ks, 4); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5}; T.snapshot = 1;
        for (int c = 0; c < 24; c++) {
            fsurf *v = fsurface(0x42475241u, 500, 300, 100 + c); P(ks[3], 0x68, (uintptr_t)surface(v, 500, 300));
            if (c == 2) b->seed++;   /* drawn into again: waits as any that moves */
            for (int i = 0; i < 3; i++) D(ks[i], 0x38, 10.0 * i + c);
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.05);
            printf("first %d locks %d %d %d video %d reads=%llu\n", c, a->locks, b->locks, c3->locks, v->locks, (unsigned long long)Q.surf_reads);
        }
        return 0;
    }
    if (!strcmp(argv[2], "firststale")) {   /* DisplayHost learns a surface's seed only by a lock: the first one is no change, a later one is */
        firsts = 1; fs_stale = 1;
        fsurf *a = fsurface(0x42475241u, 8, 8, 40); a->seed = 7;   /* DisplayHost thinks 1 */
        uint8_t *root = layer(201, 437, 402, 874), *ks[1] = {layer(10, 10, 4, 4)}; P(ks[0], 0x68, (uintptr_t)surface(a, 8, 8));
        kids(root, ks, 1); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5}; T.snapshot = 1;
        for (int c = 0; c < 14; c++) {   /* 50 ms apart; drawn into in place, without a word, at commit 1 */
            if (c == 1) { a->seed++; memset(a->px, 200, a->alloc); }
            D(ks[0], 0x38, 10.0 + c); C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.05);
            printf("stale %d locks %d new %llu wait %llu\n", c, a->locks, (unsigned long long)Q.img_new, (unsigned long long)Q.surf_wait);
        }
        return 0;
    }
    if (!strcmp(argv[2], "quiet")) {   /* a list of rows that moves: pictures that stay the same are not looked at in every frame */
        Q.commit = cseed_of; uint8_t px[64 * 64]; memset(px, 7, sizeof px);
        uint8_t *root = layer(201, 437, 402, 874), *ks[2], *im[2];
        for (int i = 0; i < 2; i++) { ks[i] = layer(10.0 * i, 10, 64, 64); im[i] = image(1, 16, 64, 64, px); P(ks[i], 0x68, (uintptr_t)im[i]); }
        kids(root, ks, 2); C[0] = (ctx){5, 1, root, 1}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; double m = 1.0; uint64_t was = 0;
        for (int c = 0; c < 40; c++, m += 0.016) {
            if (c == 30) ((uint8_t *)stq_ptr(im[1], 0x70))[5] = 9;   /* drawn into in place, every word of its object as before */
            D(root, 0x38, 201.0 + c); C[0].seed++; C[0].cs++; commit(ids, 1, m);
            printf("quiet %d looked %llu new %llu\n", c, (unsigned long long)(Q.dig_bytes - was) / 4096, (unsigned long long)Q.img_new); was = Q.dig_bytes;
        }
        for (int c = 0; c < 12; c++, m += 0.016) { uint64_t skip = Q.skipped_ctx; commit(ids, 1, m);   /* nothing moves any more: what was put off is looked at, then nothing */
            printf("rest %d looked %llu walked %d\n", c, (unsigned long long)(Q.dig_bytes - was) / 4096, Q.skipped_ctx == skip); was = Q.dig_bytes; }
        return 0;
    }
    if (!strcmp(argv[2], "surf")) {   /* IOSurface contents: read once held still, never while moving, refusals not locked again */
        enum { N = 10, BIG = 1500 };   /* two 1500 x 1500 BGRA surfaces (9 MB each) do not fit one commit's 16 MiB of reads */
        fsurf *fs[N] = {fsurface(0x42475241u, 8, 8, 40),      /* 0 still BGRA: read once settled, hits after */
                        fsurface(0x52474241u, 8, 8, 50),      /* 1 RGBA, its seed moves every commit (video): never read */
                        fsurface(0x34323076u, 8, 8, 60),      /* 2 '420v': refused once, not locked again */
                        fsurface(0x42475241u, 9, 8, 70),      /* 3 its lock reports another size than the object: refused */
                        fsurface(0x42475241u, 8, 8, 80),      /* 4 the lock fails: never unlocked */
                        fsurface(0x42475241u, BIG, BIG, 90),  /* 5, 6 together past the read budget: one a commit */
                        fsurface(0x42475241u, BIG, BIG, 100),
                        fsurface(0x42475241u, 8, 8, 110),     /* 7 its memory one byte short of its rows (SEC-3280 F1) */
                        fsurface(0x42475241u, 8, 8, 120),     /* 8 two planes (F1) */
                        fsurface(0x42475241u, 8, 8, 130)};    /* 9 named by a ref that fails the pointer check (F5) */
        fs[4]->fail = 2; fs[7]->alloc--; fs[8]->planes = 2;
        uint8_t *root = layer(201, 437, 402, 874), *ks[N];
        for (int i = 0; i < N; i++) {
            uint32_t w = i == 3 ? 8 : fs[i]->w, h = fs[i]->h;
            ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)surface(fs[i], w, h));
        }
        P((uint8_t *)stq_ptr(ks[9], 0x68), 0x80, 0x1000); held[148] = (uintptr_t)fs[9];   /* reachable at exit */
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 8; c++) {   /* a commit every 100 ms: settled (250 ms still) at the fourth */
            fs[1]->seed = (uint32_t)c + 2; ((uint32_t *)fs[1]->px)[0] = (uint32_t)c;
            if (c >= 5) for (int i = 0; i < N; i++) D(ks[i], 0x38, 10.0 * i + c);   /* every layer moves: described again */
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.1);
            printf("surf reads=%llu hits=%llu wait=%llu other=%llu spent=%llu out=%zu\n", (unsigned long long)Q.surf_reads,
                   (unsigned long long)Q.surf_hits, (unsigned long long)Q.surf_wait, (unsigned long long)Q.surf_other,
                   (unsigned long long)Q.surf_spent, Q.surf_out);
        }
        for (int i = 0; i < N; i++) printf("locks %d %d %d\n", i, fs[i]->locks, fs[i]->unlocks);
        printf("bad_ref %d\n", bad_ref);
        return 0;
    }
    if (!strcmp(argv[2], "surfbox") || !strcmp(argv[2], "surfboxnopin")) {
        /* contents that are a Subtexture (pins->subtexture_vt): its Surface read like any other, through the same checks;
         * nothing in it read unless its vtable is that class's, and nothing it holds used unless it is a Surface or an Image.
         * surfboxnopin: a build without the pins reads none of them */
        static stq_pins np; if (argv[2][7]) { stq_free(&Q); np = stq_pins_23F77; np.subtexture_vt = np.slot_vt = 0; if (stq_init(&Q, &np, by_id, nop, nop, nop, root_of)) return 2; }
        enum { N = 7 };
        fsurf *fs[N] = {fsurface(0x42475241u, 8, 8, 40),      /* 0 a box's still BGRA Surface: read once settled */
                        fsurface(0x4c413038u, 8, 8, 50),      /* 1 a box's 'LA08' Surface: read as grey and alpha */
                        fsurface(0x42475241u, 8, 8, 60),      /* 2 a box that names 8 x 8 of a 1 x 1 Image: not inside, not read */
                        fsurface(0x42475241u, 8, 8, 70),      /* 3 a box whose +0x10 fails the pointer check: not followed */
                        fsurface(0x42475241u, 8, 8, 80),      /* 4 another class holding a Surface at +0x10: not a box, not read */
                        fsurface(0x42475241u, 8, 8, 90),      /* 5 a box's Surface whose ref fails the pointer check (F5) */
                        fsurface(0x42475241u, 8, 8, 100)};    /* 6 contents whose vtable is the layer's (delta 0), a Surface at
                                                               * +0x10: never a box, with the pin or without (SEC-3397 FU1) */
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], px[4] = {1, 2, 3, 4};
        for (int i = 0; i < N; i++) ks[i] = layer(10.0 * i, 10, 4, 4);
        P(ks[0], 0x68, (uintptr_t)sbox(0x14408, (uintptr_t)surface(fs[0], 8, 8)));
        P(ks[1], 0x68, (uintptr_t)sbox(0x14408, (uintptr_t)surface(fs[1], 8, 8)));
        P(ks[2], 0x68, (uintptr_t)sbox(0x14408, (uintptr_t)image(1, 1, 1, 4, px)));
        P(ks[3], 0x68, (uintptr_t)sbox(0x14408, 0x1000));
        P(ks[4], 0x68, (uintptr_t)sbox(0x14410, (uintptr_t)surface(fs[4], 8, 8)));
        uint8_t *s5 = surface(fs[5], 8, 8); P(s5, 0x80, 0x1000); held[148] = (uintptr_t)fs[5];
        P(ks[5], 0x68, (uintptr_t)sbox(0x14408, (uintptr_t)s5));
        P(ks[6], 0x68, (uintptr_t)sbox(0, (uintptr_t)surface(fs[6], 8, 8)));
        held[147] = (uintptr_t)fs[2]; held[146] = (uintptr_t)fs[3];
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 6; c++) {   /* a commit every 100 ms: settled (250 ms still) at the fourth */
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.1);
            printf("surf reads=%llu hits=%llu wait=%llu other=%llu\n", (unsigned long long)Q.surf_reads,
                   (unsigned long long)Q.surf_hits, (unsigned long long)Q.surf_wait, (unsigned long long)Q.surf_other);
        }
        for (int i = 0; i < N; i++) printf("locks %d %d %d\n", i, fs[i]->locks, fs[i]->unlocks);
        printf("bad_ref %d\n", bad_ref);
        return 0;
    }
    if (!strcmp(argv[2], "queue1") || !strcmp(argv[2], "queue2")) {   /* moving pictures: ImageQueues, whose frame at +0x18 changes with no commit */
        enum { N = 8 };
        Q.form = argv[2][5] - '0'; Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint8_t *root = layer(201, 437, 402, 874), *ks[N], *qu[N]; fsurf *f[4];
        for (int i = 0; i < 4; i++) { f[i] = fsurface(0x42475241u, 6, 4, 10 * (i + 1)); held[100 + i] = (uintptr_t)surface(f[i], 6, 4); }
        for (int i = 0; i < N; i++) { ks[i] = layer(10.0 * i, 10, 2, 2); qu[i] = obj(0x80); P(qu[i], 0, vt(-0xde0)); U(qu[i], 0xc, 0x19); P(ks[i], 0x68, (uintptr_t)qu[i]); }
        /* 0 a map, still empty; 1 a video: 4 x 4 of grey 126 in the video's range, its last two columns red; 2 one whose second plane lies past
         * its memory; 3 one that no guest holds; 4 one the layer shows larger than it is */
        P(qu[1], 0x18, (uintptr_t)surface(f[2] = fsurface(0x34323076u, 4, 4, 126), 4, 4)); f[2]->rb = 4; f[2]->planes = 2; f[2]->alloc = 24; f[2]->uv = f[2]->px + 16;
        memset(f[2]->px + 16, 128, 8); for (int y = 0; y < 2; y++) f[2]->px[16 + 4 * y + 3] = 240;
        fsurf *bad = fsurface(0x34323076u, 4, 4, 126); bad->rb = 4; bad->planes = 2; bad->alloc = 23; bad->uv = bad->px + 16; P(qu[2], 0x18, (uintptr_t)surface(bad, 4, 4));
        fsurf *own = fsurface(0x42475241u, 4, 4, 9); own->fail = 2; P(qu[3], 0x18, (uintptr_t)surface(own, 4, 4));
        P(qu[4], 0x18, (uintptr_t)surface(fsurface(0x42475241u, 1, 1, 77), 1, 1));
        /* 5 an empty one: nothing in its two places; 6 one whose memory is said to be too small for them; 7 one with a frame in it that nobody has taken yet */
        uint32_t *mem[3]; for (int i = 0; i < 3; i++) { mem[i] = (uint32_t *)obj(0x318); uint8_t *sh = obj(0x20); P(sh, 0x10, i == 1 ? 0x317 : 0x318); P(sh, 0x18, (uintptr_t)mem[i]); P(qu[5 + i], 0x10, (uintptr_t)sh); U(qu[5 + i], 0x40, 2); }
        mem[2][(0x21c + 0xa0) / 4] = 1;
        kids(root, ks, N); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0); mem[0][0x21c / 4] = 1;   /* a frame goes into the empty one with no commit */
        P(qu[0], 0x18, held[100]); commit(ids, 1, 1.05); commit(ids, 1, 1.11);   /* the first frame, seen when the empty queue is looked at again */
        P(qu[0], 0x18, held[101]); commit(ids, 1, 1.3); commit(ids, 1, 1.62);    /* the second: half a second after the first */
        P(qu[0], 0x18, held[103]); commit(ids, 1, 2.2); commit(ids, 1, 2.25);    /* the third: after as long again as it has been there */
        P(qu[0], 0x18, held[101]); C[0].seed++; commit(ids, 1, 3.0);             /* the app does something: no reason to look sooner */
        printf("locks %d %d %d %d\n", f[2]->locks, f[2]->unlocks, bad->locks, own->locks);
        return 0;
    }
    if (!strcmp(argv[2], "liars")) {   /* form 2: surfaces that lie about their memory, in a slot, in a map's queue and in a video's: one lie each */
        enum { SLOTS = 9, MAPS = 4, VIDEOS = 6, N = SLOTS + MAPS + VIDEOS + 1 };
        Q.form = 2; Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint8_t *root = layer(201, 437, 402, 874), *ks[N + 2]; fsurf *f[N - 1];
        for (int i = 0; i < N; i++) ks[i] = layer(10.0 * i, 10, 8, 8);
        for (int i = 0; i < N - 1; i++) {   /* the memory that is there is larger than any of them says: a bound that is gone reads it, and the picture goes out */
            const int video = i >= SLOTS + MAPS; const uint32_t w = 8, h = video ? 8 : 8 + (uint32_t)i;   /* a size of its own: one of a size each half second */
            f[i] = fsurface(0x42475241u, 32, 64, 40); f[i]->w = w; f[i]->h = h; f[i]->rb = video ? w : 4 * w; f[i]->alloc = f[i]->rb * h;
            if (video) { f[i]->fourcc = 0x34323076u; f[i]->planes = 2; f[i]->uv = f[i]->px + 64; f[i]->alloc = 96; }
            uint8_t *sf = surface(f[i], w, h);
            if (i < SLOTS) P(ks[i], 0x68, (uintptr_t)part(0x1c88, (uintptr_t)sf, (int)w, (int)h, 1, 0));
            else { uint8_t *qu = obj(0x80); P(qu, 0, vt(-0xde0)); U(qu, 0xc, 0x19); P(qu, 0x18, (uintptr_t)sf); P(ks[i], 0x68, (uintptr_t)qu); }
        }
        /* slots: 0 the truth; 1 rows shorter than the picture; 2 rows far longer; 3 a byte less than its rows need; 4 wider, 5 lower than the object says; 6 two planes; 7 two bytes a pixel; 8 a format nobody knows */
        f[1]->rb = 28; f[1]->alloc = 28 * 8 + 32; f[2]->rb = 32 + 260; f[2]->alloc = (32 + 260) * 10; f[3]->alloc--; f[4]->w = 9; f[5]->h--; f[6]->planes = 2; f[7]->fourcc = 0x4c413038u; f[8]->fourcc = 0x31323334u;
        /* maps: 9 the truth; 10 a byte less; 11 rows too short; 12 wider than the object says */
        f[10]->alloc--; f[11]->rb = 28; f[12]->w = 9;
        /* videos: 13 the truth; 14 the first plane goes a byte past its memory; 15 the second lies before it; 16 one plane; 17 a first plane lower than the video; 18 a second one narrower than its half */
        f[14]->uv = f[14]->px; f[14]->alloc = 63; f[15]->px += 64; f[15]->uv = f[15]->px - 32; f[16]->planes = 1; f[17]->ph = 7; f[18]->cw = 3;
        /* 19 a queue of 65 places, all empty: more than there can be, so what it shows is not known */
        uint8_t *qu = obj(0x80), *sh = obj(0x20); P(qu, 0, vt(-0xde0)); U(qu, 0xc, 0x19); P(sh, 0x10, 0x1d8 + 0xa0 * 65); P(sh, 0x18, (uintptr_t)obj(0x1d8 + 0xa0 * 65)); P(qu, 0x10, (uintptr_t)sh); U(qu, 0x40, 65); P(ks[N - 1], 0x68, (uintptr_t)qu);
        /* 20 and 21 two slots of one size: the second after half a second */
        for (int i = N; i < N + 2; i++) P(ks[i] = layer(10.0 * i, 10, 8, 8), 0x68, (uintptr_t)part(0x1c88, (uintptr_t)surface(fsurface(0x42475241u, 9, 9, (uint8_t)(50 + i)), 9, 9), 9, 9, 1, 0));
        kids(root, ks, N + 2); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1;
        for (int c = 0; c < 6; c++) { C[0].seed++; commit(ids, 1, 1.0 + 0.1 * c); }
        for (int i = 0; i < N - 1; i++) printf("locks %d %d %d\n", i, f[i]->locks, f[i]->unlocks);
        return 0;
    }
    if (!strcmp(argv[2], "letgo")) {   /* form 2: a surface and a slot that were read; then no guest holds them any more */
        Q.form = 2; Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        fsurf *f[2] = {fsurface(0x42475241u, 8, 8, 40), fsurface(0x42475241u, 9, 9, 50)};
        uint8_t *root = layer(201, 437, 402, 874), *ks[2] = {layer(10, 10, 8, 8), layer(30, 10, 9, 9)};
        P(ks[0], 0x68, (uintptr_t)surface(f[0], 8, 8)); P(ks[1], 0x68, (uintptr_t)part(0x1c88, (uintptr_t)surface(f[1], 9, 9), 9, 9, 1, 0));
        kids(root, ks, 2); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1;
        for (int c = 0; c < 10; c++) { C[0].seed++; commit(ids, 1, 1 + 0.1 * c); }
        const int was[2] = {f[0]->locks, f[1]->locks}; f[0]->fail = f[1]->fail = 2;
        for (int c = 0; c < 6; c++) { C[0].seed++; commit(ids, 1, 4 + 2 * c); }
        printf("locked %d %d then %d %d\n", was[0] > 0, was[1] > 0, f[0]->locks - was[0], f[1]->locks - was[1]);
        return 0;
    }
    if (!strcmp(argv[2], "slotcaps")) {   /* form 2: what a commit reads for slots at most: their locks, their room, and no picture that a message cannot hold */
        enum { N = 300 };
        Q.form = 2; Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock; Q.room = no_room;
        fsurf **fs = (fsurf **)obj((N + 1) * sizeof *fs); uint8_t **ks = (uint8_t **)obj((N + 1) * sizeof *ks), *root = layer(201, 437, 402, 874);
        for (int i = 0; i <= N; i++) {   /* a size of its own each; the last is 100 MB large and has the memory of one pixel */
            const uint32_t w = i < N ? 1 + (uint32_t)i % 20 : 5000, h = i < N ? 1 + (uint32_t)i / 20 : 5000;
            fs[i] = i < N ? fsurface(0x42475241u, w, h, (uint8_t)i) : fsurface(0x42475241u, 1, 1, 9); if (i == N) { fs[i]->w = w; fs[i]->h = h; fs[i]->rb = 4 * w; }
            ks[i] = layer(i, 10, 1, 1); P(ks[i], 0x68, (uintptr_t)part(0x1c88, (uintptr_t)surface(fs[i], w, h), (int)w, (int)h, 1, 0));
        }
        kids(root, ks, N + 1); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1;
        for (int c = 0; c < 4; c++) {
            roomy = c > 0; C[0].seed++; commit(ids, 1, 1.0 + 0.02 * c);   /* before any is looked at again */
            int n = 0; for (int i = 0; i < N; i++) n += fs[i]->locks;
            printf("locked %d %d\n", n, fs[N]->locks);
        }
        held[159] = (uintptr_t)fs; held[158] = (uintptr_t)ks;
        return 0;
    }
    if (!strcmp(argv[2], "shape1") || !strcmp(argv[2], "shape2")) {   /* an SDF element whose shape is a picture of distances (stq_shape_far) */
        Q.form = argv[2][5] - '0';
        uint8_t px[8 * 9 * 3]; memset(px, 0, sizeof px); static const uint16_t v[3] = {0x0000, 0x3800, 0x3c00};   /* 0, 0.5 and 1 in half floats */
        for (int y = 0; y < 3; y++) for (int x = 0; x < 9; x++) { uint16_t h = x % 3 == 1 && y == 1 ? v[x / 3] : 0x7e00; memcpy(px + 72 * y + 8 * x, &h, 2); }   /* NaN but in the middle of each 3 x 3 */
        uint8_t *root = layer(201, 437, 402, 874), *box = layer(50, 50, 20, 20), *ks[5], *sub = obj(0x90); static uint8_t wide[(ST_MAX_IMAGE_SIDE + 1) * 8]; P(sub, 0, vt(0xc920)); P(ext(box), 0, (uintptr_t)sub);
        for (int i = 0; i < 5; i++) {   /* 0 the shape; 1 its mode says that the picture is not one; 2 whose distances are no numbers; 3 rows too short; 4 a side too long */
            uint8_t *e = obj(0x28); P(e, 0, vt(0xca28)); e[0x10] = i != 1; F(e, 0x14, i == 2 ? NAN : 40); F(e, 0x18, -20); ks[i] = layer(10, 10 * i, 3, 1);
            P(ext(ks[i]), 0, (uintptr_t)e); F((uint8_t *)stq_ptr(ks[i], 0x88), 0x130, 3); P(ks[i], 0x68, (uintptr_t)(i == 4 ? image(17, ST_MAX_IMAGE_SIDE + 1, 1, sizeof wide, wide) : image(17, 9, 3, i == 3 ? 64 : 72, px))); }
        kids(box, ks, 5); kids(root, &box, 1); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0); C[0].seed++; commit(ids, 1, 1.1);
        F((uint8_t *)stq_ptr((void *)stq_ptr(ks[0], 0x88), 0), 0x18, -40); C[0].seed++; commit(ids, 1, 1.2);   /* the same picture means other distances */
        return 0;
    }
    if (!strcmp(argv[2], "shown1") || !strcmp(argv[2], "shown2")) {   /* a surface that is drawn into: what the layer had last stands in */
        Q.form = argv[2][5] - '0'; Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        fsurf *a = fsurface(0x42475241u, 128, 128, 10), *b = fsurface(0x42475241u, 128, 128, 20), *c = fsurface(0x42475241u, 128, 130, 30);
        uint8_t *sa = surface(a, 128, 128), *sb = surface(b, 128, 128), *sc = surface(c, 128, 130);
        uint8_t *root = layer(201, 437, 402, 874), *ks[4] = {layer(10, 10, 4, 4)}, *in[2] = {layer(20, 20, 4, 4)};
        fsurf *big = fsurface(0x42475241u, 1024, 512, 40), *none = fsurface(0x42475241u, 1024, 520, 50); none->fail = 2;   /* 2 MB: too large to be read at first sight; one that no guest holds, which only the server's own word would open, and of another size: one of a size each half second */
        ks[1] = layer(50, 10, 512, 256); ks[2] = layer(50, 300, 512, 260); P(ks[1], 0x68, (uintptr_t)surface(big, 1024, 512)); P(ks[2], 0x68, (uintptr_t)surface(none, 1024, 520));
        for (int i = 1; i < 3; i++) F(ext(ks[i]), 0x130, 2);   /* contentsScale */
        P(ks[0], 0x68, (uintptr_t)sa); ks[3] = layer(200, 10, 50, 50); P(in[0], 0x68, (uintptr_t)surface(fsurface(0x42475241u, 128, 128, 60), 128, 128)); kids(ks[3], in, 1);
        kids(root, ks, 4); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874)); firsts = 1; Q.first_most = 2 * 65536;   /* two pictures: the next is not read at first sight */
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0);
        for (int i = 1; i <= 25; i++) { b->seed++; P(ks[0], 0x68, (uintptr_t)sb); C[0].seed++; Q.first_at = 1 + 0.1 * i; Q.first_out = 2 * 65536;
            if (i == 3) {   /* the box and the layer in it come back as other objects, with one more beside it */
                for (int j = 0; j < 2; j++) { in[j] = layer(20 + 10 * j, 20, 4, 4); P(in[j], 0x68, (uintptr_t)surface(fsurface(0x42475241u, 128, 128, 70), 128, 128)); } ks[3] = layer(200, 10, 50, 50); kids(ks[3], in, 2); kids(root, ks, 4); }
            commit(ids, 1, 1 + 0.1 * i); }   /* drawn into for 2.5 s */
        for (int i = 26; i <= 30; i++) { Q.first_at = 1 + 0.1 * i; commit(ids, 1, 1 + 0.1 * i); }   /* and still */
        c->seed++; P(ks[0], 0x68, (uintptr_t)sc); C[0].seed++; commit(ids, 1, 4.1);   /* another size: nothing stands in */
        return 0;
    }
    if (!strcmp(argv[2], "texpart")) {   /* a texture's part, and textures that come later (stq_texture, stq_part) */
        enum { N = 8 };
        fsurf *f = fsurface(0x4c413038u, 8, 4, 0); f->w = 6;   /* rows of 16 bytes for 6 x 2 */
        for (int i = 0; i < 32; i++) { f->px[2 * i] = (uint8_t)i; f->px[2 * i + 1] = (uint8_t)(100 + i); }
        uint8_t px[4 * 12]; for (int i = 0; i < 12; i++) { px[4 * i] = 3; px[4 * i + 1] = 2; px[4 * i + 2] = (uint8_t)i; px[4 * i + 3] = 255; }
        uint8_t *im = image(1, 4, 3, 16, px), *sf = surface(f, 6, 4), *slot;
        uint8_t *root = layer(201, 437, 402, 874), *ks[N];
        for (int i = 0; i < N; i++) ks[i] = layer(10.0 * i, 10, 4, 4);
        P(ks[0], 0x68, (uintptr_t)part(0x14408, (uintptr_t)sf, 2, 1, 3, 2));                    /* 0 a part of a grey surface */
        P(ks[1], 0x68, (uintptr_t)part(0x14408, (uintptr_t)im, 1, 1, 2, 2));                    /* 1 a part of an image */
        P(ks[2], 0x68, (uintptr_t)(slot = part(0x1c88, 0, 4, 3, 1, 0)));                        /* 2 a slot: empty, filled at commit 2 */
        P(ks[3], 0x68, (uintptr_t)part(0x1c88, (uintptr_t)part(0x14408, (uintptr_t)im, 0, 0, 4, 1), 4, 1, 1, 0));   /* 3 a slot's part */
        P(ks[4], 0x68, (uintptr_t)part(0x14408, (uintptr_t)im, 3, 0, 2, 1));                    /* 4 a part that ends outside */
        P(ks[5], 0x68, (uintptr_t)part(0x14408, (uintptr_t)im, -1, 0, 2, 1));                   /* 5 one that begins outside */
        P(ks[6], 0x68, (uintptr_t)part(0x14408, (uintptr_t)part(0x14408, (uintptr_t)im, 0, 0, 1, 1), 0, 0, 1, 1));  /* 6 a part of a part: not followed */
        P(ks[7], 0x68, (uintptr_t)part(0x14408, (uintptr_t)im, 0, 0x7fffffff, 1, 0x7fffffff));  /* 7 numbers that would run over */
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 6; c++) {
            if (c == 2) P(slot, 0x10, (uintptr_t)im);   /* the slot's words stay, and the context's seed: only what it points at */
            commit(ids, 1, 1.0 + c * 0.1);
        }
        return 0;
    }
    if (!strcmp(argv[2], "form1") || !strcmp(argv[2], "form2")) {   /* what only a reader of form 2 is told (stq.form); in form 1 the old words */
        enum { N = 14 };
        Q.form = argv[2][4] - '0'; Q.atom = fake_atom;
        uint8_t *root = layer(201, 437, 402, 874), *ks[N];
        for (int i = 0; i < N; i++) ks[i] = layer(10.0 * i, 10, 4, 4);
        #define AN(i, a_) do { uint8_t *l_[1] = {a_}; P(ks[i], 0x90, (uintptr_t)arr(0x14220, 1, l_)); } while (0)
        /* 0 a glass's input, three atoms the table has not; 1 an effect's, by an atom that has no plain name; 2 an index for an atom */
        uint8_t *k3 = obj(16), *a0, *a1, *a2, *a3, *a4, *a5; U(k3, 0, 3); U(k3, 4, 0x700); U(k3, 8, 0x701); U(k3, 12, 0x702);
        a0 = anim(0x13e68, 5, 0x18, timing(1, 0.5, 0, 0), (uintptr_t)k3, 1); P(a0, 0x70, (uintptr_t)v1(-201)); AN(0, a0);
        a1 = anim(0x13e68, 5, 0x18, timing(1, 0.5, 0, 0), kp2(0x703, 0x704), 1); P(a1, 0x70, (uintptr_t)v1(1)); AN(1, a1);
        a2 = anim(0x13e68, 5, 0x18, timing(1, 0.5, 0, 0), kp2(0x703, 0x40000001u), 1); P(a2, 0x70, (uintptr_t)v1(1)); AN(2, a2);
        /* 3 a colour matrix, 20 numbers; 4 one of 21 */
        double m[21]; for (int i = 0; i < 21; i++) m[i] = i;
        a3 = anim(0x13e68, 5, 0x18, timing(1, 0.5, 0, 0), kp2(0x700, 0x705), 1); P(a3, 0x70, (uintptr_t)vec(20, m)); AN(3, a3);
        a4 = anim(0x13e68, 5, 0x18, timing(1, 0.5, 0, 0), kp2(0x700, 0x705), 1); P(a4, 0x70, (uintptr_t)vec(21, m)); AN(4, a4);
        /* 5 a tab change: a mesh that eases out, over the layer's own; 6 to 9 meshes that are not a flat grid */
        const float from[4] = {0, 0.0025f, 0.9975f, 1}, to[4] = {0, 0.003f, 0.997f, 1};
        a5 = anim(0x13bc0, 0x35, 0x18, timing(1, 0.5, 0, 0), kp2(0x203, 0), 1); P(a5, 0x70, (uintptr_t)mesh(from, to)); D(a5, 0x98, 1); D(a5, 0xa0, 246.74); D(a5, 0xa8, 31.4); AN(5, a5);
        P(ext(ks[5]), 0x70, (uintptr_t)mesh(from, from));
        for (int i = 6; i < 10; i++) { uint8_t *me = mesh(from, to); float *v = (float *)stq_ptr(me, 0x18); uint32_t *fc = (uint32_t *)stq_ptr(me, 0x30);
            if (i == 6) v[8 * 5 + 6] = 0.1f;               /* depth */
            if (i == 7) v[8 * 5 + 4] = 0.5f;               /* one vertex off its line */
            if (i == 8) { fc[1] = 5; fc[3] = 1; }          /* a face turned round */
            if (i == 9) P(me, 0x20, stq_ptr(me, 0x18) + 16 * 32 - 8);   /* not whole vertices */
            P(ext(ks[i]), 0x70, (uintptr_t)me); }
        /* 10 a filter the table has not beside one it has, and an identity; 11 a filter whose parameter has no plain name */
        uint8_t *name = obj(0x20); P(name, 0, vt(0xbe90)); name[0xc] = 0x36; U(name, 0x18, 3);
        uint8_t *fs[3] = {filt(0x118, 1, 0, 1, kv(0x190, v1(2))), filt(0x706, 1, 8, 2, kv(0x707, vec(5, m)), kv(0x708, name)), filt(0x706, 1, 4, 0)};
        P(ext(ks[10]), 0x60, (uintptr_t)arr(0x14220, 3, fs));
        uint8_t *fo[1] = {filt(0x706, 1, 0, 1, kv(0x704, v1(1)))}; P(ext(ks[11]), 0x60, (uintptr_t)arr(0x14220, 1, fo));
        /* 12 a backdrop that may filter in place */
        uint8_t *bd = obj(0x90); P(bd, 0, vt(0x5608)); U(bd, 0xc, 0x303); F(bd, 0x20, 1); P(ext(ks[12]), 0, (uintptr_t)bd);
        /* 13 a slot the display server filled with a picture of its own: 7 x 4 pixels at 3x */
        fsurf *f = fsurface(0x42475241u, 7, 4, 0); f->fail = 2; for (int i = 0; i < 28; i++) { f->px[4 * i] = 9; f->px[4 * i + 1] = 6; f->px[4 * i + 2] = (uint8_t)(i % 7 * 10); f->px[4 * i + 3] = 255; }
        P(ks[13], 0x68, (uintptr_t)part(0x1c88, (uintptr_t)surface(f, 7, 4), 7, 4, 1, 0)); F(ext(ks[13]), 0x130, 3);
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0); commit(ids, 1, 1.1);
        printf("slot %d %d\n", f->locks, f->unlocks);
        return 0;
    }
    if (!strcmp(argv[2], "clock1") || !strcmp(argv[2], "clock2")) {   /* an animation's begin moved in place; a backdrop that is off; contentsTransform */
        Q.form = argv[2][5] == '2' ? 2 : 1;
        uint8_t px[16]; memset(px, 77, sizeof px);
        uint8_t *root = layer(201, 437, 402, 874), *ks[13];
        for (int i = 0; i < 13; i++) ks[i] = layer(10 + 10 * i, 10, 4, 4);
        {   /* 11: a layer that scales what it holds, 12: one whose numbers cannot be read */
            double m[16] = {1.25, 0, 0, 0, 0, 1.25, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
            P(ext(ks[11]), 0x18, (uintptr_t)vec(16, m)); P(ext(ks[12]), 0x18, (uintptr_t)vec(6, m)); }
        for (int i = 9; i < 11; i++) {   /* portals (to nothing here) that lay a transform over their source's, 10: and something that is no number */
            double m[16] = {1.5, 0, 0, 0, 0, 1.5, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1}; uint8_t *o[2] = {obj(0x20), obj(0x20)};
            P(o[0], 0x10, kp2(0x2cc, 0) & 0xffffffffu); P(o[0], 0x18, (uintptr_t)vec(16, m)); P(o[1], 0x10, kp2(0x2cc, 0x2d0)); P(o[1], 0x18, i == 9 ? (uintptr_t)v1(0.5) : (uintptr_t)obj(0x20));
            uint8_t *a = obj(0x28); U(a, 0x10, 2); P(a, 0x18, (uintptr_t)o[0]); P(a, 0x20, (uintptr_t)o[1]); P(portal(ks[i], 0x1230, 5, 0), 0x30, (uintptr_t)a); }
        for (int i = 6; i < 9; i++) P(ext(ks[i]), 0x8, (uintptr_t)timing(0, i == 7 ? 3 : INFINITY, 0, 0));   /* 6 and 8: a layer's own clock; 7: one that ends */
        D((uint8_t *)stq_ptr((void *)stq_ptr(ks[6], 0x88), 0x8), 0x30, -0.25);
        for (int i = 4; i < 6; i++) { uint8_t *o = obj(Q.form == 2 ? 0xa8 : 0x10); P(o, 0, vt(0xc920)); if (Q.form == 2) o[0x88] = i == 4 ? 1 : 9; P(ext(ks[i]), 0, (uintptr_t)o); }
        uint8_t *tm = timing(1, 0.5, 0, 6), *an = anim(0x13e68, 5, 0, tm, kp2(0x21b, 0), 77);
        P(an, 0x70, (uintptr_t)v1(0)); P(an, 0x78, (uintptr_t)v1(1)); P(ks[0], 0x90, (uintptr_t)arr(0x14220, 1, &an));
        uint8_t *bd = obj(0x90); P(bd, 0, vt(0x5608)); U(bd, 0xc, 0x40003); F(bd, 0x20, 1); P(ext(ks[1]), 0, (uintptr_t)bd);
        const double same[6] = {1.000000001, 0, 0, 1, 0, 2.8e-14}, moved[6] = {0.5, 0, 0, 0.75, 1, 12};
        P(ks[2], 0x68, (uintptr_t)image(1, 2, 2, 8, px)); P(ext(ks[2]), 0x20, (uintptr_t)vec(6, same));
        P(ks[3], 0x68, (uintptr_t)image(1, 2, 2, 8, px)); P(ext(ks[3]), 0x20, (uintptr_t)vec(6, moved));
        kids(root, ks, 13);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        C[0].seed++; commit(ids, 1, 1.1);                       /* the context moved, nothing of these layers did */
        D(tm, 0x28, 1.28); C[0].seed++; commit(ids, 1, 1.2);    /* the same object, begun later */
        return 0;
    }
    if (!strcmp(argv[2], "waits")) {   /* form 2: a stream that starts over when the ring takes no picture says which it waits for */
        Q.form = 2; Q.room = no_room;
        uint8_t px[16]; memset(px, 77, sizeof px); uint8_t a8[4] = {255, 128, 64, 0};
        uint8_t *root = layer(201, 437, 402, 874), *ks[3] = {layer(10, 10, 4, 4), layer(20, 10, 4, 4), layer(30, 10, 4, 4)};
        P(ks[0], 0x68, (uintptr_t)image(1, 2, 2, 8, px));
        uint8_t *g = image(9, 4, 1, 4, a8); F(g, 0x48, 1); F(g, 0x4c, 0); F(g, 0x50, 0); F(g, 0x54, 1); P(ks[1], 0x68, (uintptr_t)g);
        kids(root, ks, 2);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        roomy = 1; T.snapshot = 1; commit(ids, 1, 1.0);
        roomy = 0; px[0] = 1; P(ks[2], 0x68, (uintptr_t)image(1, 2, 2, 8, px)); kids(root, ks, 3);   /* 2 is new: nobody knows its name yet */
        C[0].seed++; T.snapshot = 1; commit(ids, 1, 1.1);
        roomy = 1; commit(ids, 1, 1.2);
        return 0;
    }
    if (!strcmp(argv[2], "surfinplace") || !strcmp(argv[2], "surfinplacebox")) {   /* SEC-3280 F3: pixels rewritten in place;
                                                                                    * neither the layer nor the context moves */
        fsurf *f = fsurface(0x42475241u, 8, 8, 40); fs_stale = 1;
        uint8_t *root = layer(201, 437, 402, 874), *ks[2] = {layer(10, 10, 4, 4), layer(50, 10, 4, 4)};
        uint8_t *sf = surface(f, 8, 8);
        P(ks[0], 0x68, argv[2][11] ? (uintptr_t)sbox(0x14408, (uintptr_t)sf) : (uintptr_t)sf);   /* surfinplacebox: in a box */
        kids(root, ks, 2);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 20; c++) {   /* 100 ms apart; the pixels change in place at commit 5 */
            if (c == 5) { f->seed++; memset(f->px, 200, f->alloc); }
            commit(ids, 1, 1.0 + c * 0.1);   /* the context's seed stays: QuartzCore's, for contents set again to the same surface */
            printf("surf locks=%d reads=%llu wait=%llu\n", f->locks, (unsigned long long)Q.surf_reads, (unsigned long long)Q.surf_wait);
        }
        return 0;
    }
    if (!strcmp(argv[2], "surfbig")) {   /* still surfaces past one message or one commit's reads: never locked, never walked again */
        fsurf *fs[2] = {fsurface(0x42475241u, 1990, 1990, 10),    /* 15.8 MB: under the read budget, over one message */
                        fsurface(0x42475241u, 2100, 2100, 20)};   /* 17.6 MB: over the read budget */
        uint8_t *root = layer(201, 437, 402, 874), *ks[2];
        for (int i = 0; i < 2; i++) { ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)surface(fs[i], fs[i]->w, fs[i]->h)); }
        kids(root, ks, 2);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 8; c++) commit(ids, 1, 1.0 + c * 0.1);   /* nothing changes after the first commit */
        printf("locks %d %d other=%llu\n", fs[0]->locks, fs[1]->locks, (unsigned long long)Q.surf_other);
        return 0;
    }
    if (!strcmp(argv[2], "surfmany")) {   /* 300 still 1x1 surfaces: at most ST_SURFACE_LOCKS locks a commit (SEC-3280 F4) */
        enum { N = 300 };
        fsurf **fs = (fsurf **)obj(N * sizeof *fs); uint8_t **ks = (uint8_t **)obj(N * sizeof *ks), *root = layer(201, 437, 402, 874);
        for (int i = 0; i < N; i++) { fs[i] = fsurface(0x42475241u, 1, 1, (uint8_t)i); ks[i] = layer(i, 10, 1, 1); P(ks[i], 0x68, (uintptr_t)surface(fs[i], 1, 1)); }
        kids(root, ks, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 6; c++) {
            commit(ids, 1, 1.0 + c * 0.1);
            int n = 0; for (int i = 0; i < N; i++) n += fs[i]->locks;
            printf("locked %d spent=%llu\n", n, (unsigned long long)Q.surf_spent);
        }
        held[159] = (uintptr_t)fs; held[158] = (uintptr_t)ks;
        return 0;
    }
    if (!strcmp(argv[2], "surfroom")) {   /* images fill the commit's image budget ahead of a still surface: it is not locked
                                           * until its pixels can be sent (SEC-3280 F6) */
        enum { N = 4, W = 1200, H = 1200 };
        uint8_t *root = layer(201, 437, 402, 874), *ks[N + 1], *io[N];
        for (int i = 0; i < N; i++) {
            uint8_t *px = obj((size_t)W * H * 4); memset(px, i, (size_t)W * H * 4);
            io[i] = image(1, W, H, W * 4, px); free(px); ks[i] = layer(10.0 * i, 10, 4, 4); P(ks[i], 0x68, (uintptr_t)io[i]);
        }
        fsurf *f = fsurface(0x42475241u, 1500, 1500, 77);   /* 9 MB: never beside three 5.5 MiB images in 20 MiB */
        ks[N] = layer(100, 10, 4, 4); P(ks[N], 0x68, (uintptr_t)surface(f, 1500, 1500));
        kids(root, ks, N + 1);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        Q.surf_seed = fs_seed; Q.surf_lock = fs_lock; Q.surf_unlock = fs_unlock;
        uint32_t ids[] = {5};
        T.snapshot = 1;
        for (int c = 0; c < 12; c++) {   /* the images change every commit */
            for (int i = 0; i < N; i++) { U(io[i], 0x28, (uint32_t)c + 1); ((uint8_t *)stq_ptr(io[i], 0x70))[0] = (uint8_t)(c * 16 + i); }
            C[0].seed = (uint32_t)c + 2; commit(ids, 1, 1.0 + c * 0.1);
            printf("surf locks=%d unlocks=%d reads=%llu\n", f->locks, f->unlocks, (unsigned long long)Q.surf_reads);
        }
        return 0;
    }
    if (!strcmp(argv[2], "padded")) {   /* backing stores rounded up (image +0xc bit 0x4000, +0x1c columns | rows << 16) */
        static uint8_t pa[32], pb[32], pc[32], pd[32];
        for (int i = 0; i < 32; i++) { pa[i] = (uint8_t)(i + 1); pb[i] = (uint8_t)(i + 65); pc[i] = (uint8_t)(i + 129); pd[i] = (uint8_t)(i + 193); }
        uint8_t *root = layer(201, 437, 402, 874), *a = layer(10, 10, 5, 3), *b = layer(30, 30, 8, 4), *c = layer(50, 50, 8, 4), *d = layer(70, 70, 8, 4);
        uint8_t *ia = image(9, 8, 4, 8, pa); U(ia, 0xc, 0x4000); U(ia, 0x1c, 3 | 1u << 16);   /* 5 x 3 valid */
        uint8_t *ib = image(9, 8, 4, 8, pb); U(ib, 0xc, 0x4000); U(ib, 0x1c, 8 | 1u << 16);   /* padding as wide as the image */
        uint8_t *ic = image(9, 8, 4, 8, pc); U(ic, 0x1c, 3 | 1u << 16);                       /* no flag */
        uint8_t *id = image(9, 8, 4, 8, pd); U(id, 0xc, 0x4000); U(id, 0x1c, 3 | 5u << 16);   /* rows taller than the image (SEC-3360 F1) */
        P(a, 0x68, (uintptr_t)ia); P(b, 0x68, (uintptr_t)ib); P(c, 0x68, (uintptr_t)ic); P(d, 0x68, (uintptr_t)id);
        uint8_t *ks[] = {d, a, b, c}; kids(root, ks, 4);   /* the bogus one first: its digest is not put off by the budget */
        C[0] = (ctx){5, 1, root};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "prune")) {   /* a hidden parent: nothing below it is walked, no pixels, no hosted context */
        uint8_t px[16]; memset(px, 3, sizeof px);
        uint8_t *root = layer(201, 437, 402, 874), *par = layer(50, 50, 10, 10), *im = layer(1, 1, 2, 2), *hl = layer(2, 2, 2, 2);
        P(im, 0x68, (uintptr_t)image(1, 2, 2, 8, px));
        uint8_t *sub = obj(0x40); P(sub, 0, vt(0x2ce0)); U(sub, 0x1c, 9); P(ext(hl), 0, (uintptr_t)sub);
        uint8_t *pk[] = {im, hl}; kids(par, pk, 2);
        uint8_t *op0 = layer(60, 60, 10, 10); op0[0x24] = 0; uint8_t *ok2[] = {layer(1, 1, 2, 2)}; P(ok2[0], 0x68, (uintptr_t)image(1, 2, 2, 8, px)); kids(op0, ok2, 1);
        par[0x2d] = 4;
        uint8_t *ks[] = {par, op0}; kids(root, ks, 2);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){9, 1, layer(1, 1, 1, 1)};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        par[0x2d] = 0; C[0].seed = 2; commit(ids, 1, 1.1);   /* shown again: its subtree comes back */
        return 0;
    }
    if (!strcmp(argv[2], "soft")) {   /* edges drawn soft: allowed on all four sides; not allowed; allowed on two sides only; and a change */
        uint8_t *ks[3]; for (int i = 0; i < 3; i++) { ks[i] = layer(10 + 50 * i, 10, 40, 20); ks[i][0x29] = i == 2 ? 3 : 0x4f; if (i != 1) ks[i][0x2f] |= 32; }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, 3);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0);
        ks[1][0x2f] |= 32; C[0].seed++; commit(ids, 1, 2.0);
        return 0;
    }
    if (!strcmp(argv[2], "mods") || !strcmp(argv[2], "modsbad")) {   /* presentation modifiers: how UIKit moves a push's pages, with no commit */
        Q.commit = cseed_of;
        uint8_t *sm = shm(8), *ks[4], *root = layer(201, 437, 402, 874); for (int i = 0; i < 4; i++) ks[i] = layer(201, 437, 402, 700);
        uint8_t *m0[] = {modi(sm, 0, atom(0x239), 0), modi(sm, 1, atom(0x21b), 0)}, *m1[] = {modi(sm, 2, kp2(0x239, 0x2f4), 1)}, *m2[] = {modi(sm, 3, atom(0x7777), 0)}, *m3[] = {modi(sm, 4, atom(0x2cc), 0)};
        mods(ks[0], 2, m0); mods(ks[1], 1, m1); mods(ks[2], 1, m2); mods(ks[3], 1, m3); ks[0][0x24] = 0;   /* its own opacity is 0, its modifier's not */
        double at[2] = {402 + 201, 437}, half[1] = {0.5}, dx[1] = {-30}, one[1] = {1}, mat[16] = {2,0,0,0, 0,2,0,0, 0,0,1,0, 7,9,0,1};
        val(sm, 0, 2, 1, at); val(sm, 1, 1, 1, half); val(sm, 2, 1, 1, dx); val(sm, 3, 1, 0, one); val(sm, 4, 16, 1, mat); flip(sm);
        kids(root, ks, 4); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1;
        if (!strcmp(argv[2], "modsbad")) {   /* what an app may write there: nothing of it is followed, and the layer says so */
            int k = atoi(argv[3]); uint8_t *d = (uint8_t *)sm + 0x40; double nan[2] = {NAN, 1};
            if (k == 0) U(d, SHM - 8, 17); else if (k == 1) U(d, SHM - 4, SHM); else if (k == 2) U(d, SHM - 4, 4); else if (k == 3) { val(sm, 0, 2, 1, nan); flip(sm); }
            else if (k == 4) P(m0[0], 0x18, SHM); else if (k == 5) P(m0[0], 0x10, (uintptr_t)root); else if (k == 6) P(sm, 0x18, 0x31); else if (k == 7) P(sm, 0x10, 16);
            else if (k == 8) P(m0[0], 0, vt(0)); else if (k == 9) U(d, SHM - 8, 0); else if (k == 10) { uint8_t *a = obj(0x18 + 8 * 70), *it = m0[1]; U(a, 0x10, 70); for (int i = 0; i < 70; i++) P(a, 0x18 + 8 * i, (uintptr_t)it); P((uint8_t *)*(uintptr_t *)(void *)(ks[0] + 0x88), 0x88, (uintptr_t)a); }
            commit(ids, 1, 1.0); render(sm, 1); drawn(5, 1.1); return 0;
        }
        commit(ids, 1, 1.0);                                             /* the walk: what the app wrote, which the render takes */
        render(sm, 1); drawn(5, 1.0);                                    /* the render took just that: nothing to say */
        at[0] = 500; val(sm, 0, 2, 1, at); flip(sm); render(sm, 2);
        at[0] = 450; val(sm, 0, 2, 1, at); flip(sm); drawn(5, 1.1);      /* the app is ahead of the picture: what was drawn counts */
        commit(ids, 1, 1.15);                                            /* the context did not move: nothing is walked */
        render(sm, 3); C[0].cs++; P(ks[0], 0, 0x31); drawn(5, 1.2);      /* a commit came: a layer the walk met may be gone, none is read */
        P(ks[0], 0, vt(0)); commit(ids, 1, 1.25); drawn(5, 1.25);        /* walked again, as DisplayHost does before it asks */
        val(sm, 0, 2, 0, at); val(sm, 3, 1, 1, one); flip(sm); render(sm, 4); drawn(5, 1.3);   /* switched off: its own place again. The strange one is on */
        commit(ids, 1, 1.35);                                            /* and now says so, though its context did not move */
        P((uint8_t *)*(uintptr_t *)(void *)(ks[2] + 0x88), 0x88, 0); C[0].cs++; commit(ids, 1, 1.4); printf("left %u\n", Q.nmods);
        return 0;
    }
    if (!strcmp(argv[2], "modslook")) {   /* the rest of what UIKit moves so: a size, a turn, a depth, a colour, a shadow, and the inputs of a filter */
        Q.commit = cseed_of;
        uint8_t *sm = shm(12), *ks[5], *root = layer(201, 437, 402, 874); for (int i = 0; i < 5; i++) ks[i] = layer(201, 437, 402, 700);
        const double own[16] = {1,0,0,0, 0,1,0,0, 0,0,1,0, 10,20,0,1}, more[16] = {0.5,0,0,0, 0,0.5,0,0, 0,0,1,0, 0,3,0,1};
        uint8_t *m4[20] = {modi(sm, 10, atom(0x2cc), 1), modi(sm, 11, atom(0x1f6), 0)}; for (int i = 2; i < 20; i++) m4[i] = m4[1]; mods(ks[4], 20, m4); P((uint8_t *)stq_ptr(ks[4], 0x88), 0x10, (uintptr_t)vec(16, own));   /* a transform that adds comes after the layer's own */
        val(sm, 10, 16, 1, more); val(sm, 11, 1, 1, own);
        uint8_t *m0[] = {modi(sm, 0, kp3(0x2cc, 0x26d, 0x2f4), 0), modi(sm, 1, kp3(0x2cc, 0x26d, 0x2f8), 0), modi(sm, 2, atom(0x2fc), 0), modi(sm, 3, atom(0x3e), 0)};
        uint8_t *m1[] = {modi(sm, 4, atom(0x284), 0), modi(sm, 5, atom(0x287), 0), modi(sm, 6, atom(0x283), 0)};
        uint8_t *m2[] = {modi(sm, 7, kp3(0x100, 0x118, 0x190), 0)}, *m3[] = {modi(sm, 8, kp3(0x2cc, 0x268, 0x2fa), 0), modi(sm, 9, kp3(0x2cc, 0x26d, 0x2f4), 0)};
        mods(ks[0], 4, m0); mods(ks[1], 3, m1); mods(ks[2], 1, m2); mods(ks[3], 2, m3);
        double half[1] = {0.5}, two[1] = {2}, col[5] = {0.25, 0, 0, 0.5, 0}, r[1] = {8}, off[2] = {1, 2}, turn[1] = {M_PI / 2};
        val(sm, 0, 1, 1, half); val(sm, 1, 1, 1, two); val(sm, 2, 1, 1, two); val(sm, 3, 5, 1, col); val(sm, 4, 1, 1, half); val(sm, 5, 1, 1, r); val(sm, 6, 2, 1, off);
        val(sm, 7, 1, 1, r); val(sm, 8, 1, 1, turn); val(sm, 9, 1, 0, half); flip(sm);
        kids(root, ks, 5); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0); render(sm, 1); drawn(5, 1.0);
        r[0] = 4; col[3] = 1; two[0] = 3; val(sm, 5, 1, 1, r); val(sm, 3, 5, 1, col); val(sm, 1, 1, 1, two); flip(sm); render(sm, 2); drawn(5, 1.1);
        r[0] = NAN; val(sm, 5, 1, 1, r); flip(sm); render(sm, 3); drawn(5, 1.2);
        val(sm, 9, 1, 1, half); val(sm, 5, 1, 0, half); flip(sm); render(sm, 4); drawn(5, 1.3); commit(ids, 1, 1.35);   /* a size after a turn: not taken apart here */
        return 0;
    }
    if (!strcmp(argv[2], "modsfilt1") || !strcmp(argv[2], "modsfilt2")) {   /* the inputs of filters that a modifier moves, as a page's blur in a zoom */
        Q.commit = cseed_of; Q.form = argv[2][8] - '0'; Q.atom = fake_atom;
        uint8_t *sm = shm(8), *ks[5], *root = layer(201, 437, 402, 874); for (int i = 0; i < 5; i++) ks[i] = layer(201, 437, 402, 700);
        #define NAMED(f_, t_) do { uint8_t *s_ = obj(0x40); P(s_, 0, vt(0xbe90)); s_[0xc] = 0x36; U(s_, 0x18, sizeof t_ - 1); memcpy(s_ + 0x1c, t_, sizeof t_); P(f_, 0x20, (uintptr_t)s_); } while (0)
        #define LIST(i_, f_) do { uint8_t *l_[1] = {f_}; P((uint8_t *)stq_ptr(ks[i_], 0x88), 0x60, (uintptr_t)arr(0x14220, 1, l_)); } while (0)
        const double v3[5] = {1, 2, 3, 4, 5}, add[5] = {0.5, 0.5, 0.5, 0.5, 0.5}; double six[1] = {6}; const double off[1] = {0}, on[1] = {1};
        uint8_t *blur = filt(0x118, 1, 4, 1, kv(0x190, v1(0))), *curve = filt(0x706, 1, 0, 1, kv(0x707, vec(5, v3))), *glass = filt(0x11b, 1, 0, 0), *off2 = filt(0x118, 1, 0, 1, kv(0x190, v1(3))), *gone = filt(0x118, 1, 0, 1, kv(0x190, v1(3)));
        NAMED(blur, "gaussianBlur"); NAMED(curve, "luminanceCurveMap"); NAMED(glass, "glassBackground"); NAMED(off2, "gaussianBlur"); NAMED(gone, "another");
        uint8_t *m0[] = {modi(sm, 0, kp3(0x100, 0x118, 0x190), 0)}, *m1[] = {modi(sm, 1, kp3(0x100, 0x706, 0x707), 1), modi(sm, 2, kp3(0x100, 0x706, 0x190), 0)},
                *m2[] = {modi(sm, 3, kp3(0x100, 0x701, 0x190), 0)}, *m3[] = {modi(sm, 4, kp3(0x100, 0x118, 0xea), 0)}, *m4[] = {modi(sm, 5, kp3(0x100, 0x118, 0x190), 0)};
        mods(ks[0], 1, m0); mods(ks[1], 2, m1); mods(ks[2], 1, m2); mods(ks[3], 1, m3); mods(ks[4], 1, m4);
        LIST(0, blur); LIST(1, curve); LIST(2, glass); LIST(3, off2); LIST(4, gone);
        val(sm, 0, 1, 1, six); val(sm, 1, 5, 1, add); val(sm, 2, 1, 1, six); val(sm, 3, 1, 1, six); val(sm, 4, 1, 1, off); val(sm, 5, 1, 1, six); flip(sm);
        kids(root, ks, 5); C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0); render(sm, 1); drawn(5, 1.0);
        six[0] = 4; val(sm, 0, 1, 1, six); val(sm, 4, 1, 1, on); flip(sm); render(sm, 2); drawn(5, 1.1);            /* less of the blur, and one that is on again */
        val(sm, 0, 1, 0, six); flip(sm); render(sm, 3); drawn(5, 1.2); commit(ids, 1, 1.25);                          /* let go: the app's own list, which has no effect */
        return 0;
    }
    if (!strcmp(argv[2], "gradheavy")) {   /* 1000 64-stop gradients: more than one commit's gradient budget */
        enum { NG = 1000 };
        uint8_t **ks = (uint8_t **)obj(sizeof(uint8_t *) * NG);
        held[149] = (uintptr_t)ks;   /* reachable at exit */
        for (int i = 0; i < NG; i++) {
            ks[i] = layer(1, 1, 4, 4);
            uint8_t *g = obj(0x90); P(g, 0, vt(0x15698));
            float *vals = (float *)obj(20 * 64);
            for (int s = 0; s < 64; s++) { vals[5 * s] = (float)i / NG; vals[5 * s + 3] = 1; }
            g[0x1d] = 0; P(g, 0x20, 64); U(g, 0x28, 5); P(g, 0x30, (uintptr_t)vals);
            D(g, 0x58, 1); D(g, 0x60, 1); U(g, 0x68, 0x3a); F(g, 0x6c, 1);
            P(ext(ks[i]), 0, (uintptr_t)g);
        }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, NG);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0); commit(ids, 1, 1.016);
        return 0;
    }
    if (!strcmp(argv[2], "fills")) {   /* compositing filters, contentsRect/Center, borders, gradients, named subclasses */
        enum { NL = 36 };
        uint8_t *ks[NL]; uint8_t px[16]; memset(px, 128, sizeof px);
        for (int i = 0; i < NL; i++) ks[i] = layer(10 + i, 10, 40, 20);
        /* 0-6: compositing filters (Filter: +0xc 0x11 | flags << 8, +0x18 type atom, +0x28 parameters) */
        uint32_t cf_kind[7] = {0x10111, 0x10111, 0x111, 0x111, 0x10111, 0x10511, 0x10111};
        uint32_t cf_atom[7] = {0xbc, 0x215, 0x298, 0x298, 0x133, 0xbc, 0x20d};
        for (int i = 0; i < 7; i++) {
            uint8_t *f = obj(0x30); P(f, 0, vt(0x3c8)); U(f, 0xc, cf_kind[i]); U(f, 0x18, cf_atom[i]);
            if (i == 3) P(f, 0x28, (uintptr_t)obj(0x20));   /* a named filter with parameters */
            P(ext(ks[i]), 0x58, (uintptr_t)f);
        }
        /* 7-12: contents with contentsRect / contentsCenter (Vectors of corners x0 y0 x1 y1) */
        double rc[6][4] = {{0.5, 0, 1, 0.5}, {0.35, 0.35, 0.65, 0.65}, {0.2, 0.2, 1.2, 0.8}, {0.6, 0.2, 0.4, 0.8}, {NAN, 0, 1, 1}, {-2, -1, 3, 2}};
        for (int i = 0; i < 6; i++) {
            uint8_t *l = ks[7 + i], *e = ext(l); F(e, 0x130, 1);
            P(l, 0x68, (uintptr_t)image(11, 2, 2, 8, px));
            P(e, i == 0 || i == 5 ? 0x28 : 0x30, (uintptr_t)vec(4, rc[i]));
        }
        { uint8_t *e = ext(ks[13]); F(e, 0x130, 1); P(ks[13], 0x68, (uintptr_t)image(11, 2, 2, 8, px)); P(e, 0x30, (uintptr_t)vec(3, rc[1])); }   /* 3 values */
        /* 14-16: borders: width f32 +0xf0, colour premultiplied +0xf4 */
        { uint8_t *e = ext(ks[14]); F(e, 0xf0, 4); F(e, 0xf4, 0.05f); F(e, 0xf8, 0.25f); F(e, 0xfc, 0.45f); F(e, 0x100, 0.5f); }
        { uint8_t *e = ext(ks[15]); F(e, 0xf0, NAN); F(e, 0x100, 1); }
        { uint8_t *e = ext(ks[16]); F(e, 0xf0, 0); F(e, 0xf4, 1); F(e, 0x100, 1); }   /* colour without width: no border */
        /* 17-24: gradient layers (subclass object, Gradient embedded at +0x10) */
        for (int i = 0; i < 8; i++) {
            uint8_t *g = obj(0x90); P(g, 0, vt(0x15698));
            unsigned n = i == 3 ? 65 : 2;
            float *vals = (float *)obj(20 * n), *locs = (float *)obj(4 * n);
            for (unsigned k = 0; k < n; k++) { float c[5] = {k ? 0.f : 1.f, 0, k ? 1.f : 0.f, k ? 0.5f : 1.f, 0}; memcpy(vals + 5 * k, c, 20); locs[k] = 0.2f + 0.6f * (float)k / (float)(n - 1); }
            if (i == 4) locs[1] = 0.1f;                       /* locations going back */
            g[0x1d] = 2 | (i == 5 ? 4 : 0);                    /* locations; 5: interpolation functions */
            if (i == 6) g[0xd] = 8;                            /* 6: a colour map the app gave */
            P(g, 0x20, n); U(g, 0x28, 5); P(g, 0x30, (uintptr_t)vals); P(g, 0x38, (uintptr_t)locs);
            D(g, 0x48, 0); D(g, 0x50, 0); D(g, 0x58, i == 7 ? INFINITY : 1); D(g, 0x60, 1);
            U(g, 0x68, i == 1 ? 0x24b : i == 2 ? 0x80 : 0x3a); F(g, 0x6c, 1);
            P(g, 0x78, (uintptr_t)obj(0x20));                  /* a cached colour map: not an input */
            P(ext(ks[17 + i]), 0, (uintptr_t)g);
        }
        /* 25-27: subclasses not shipped, one unknown; 28: IOSurface contents */
        int64_t sv[3] = {0x5608, 0xeb78, 0x777};
        for (int i = 0; i < 3; i++) { uint8_t *o = obj(0x90); P(o, 0, vt(sv[i])); P(ext(ks[25 + i]), 0, (uintptr_t)o); }   /* BackdropLayer reaches +0x88 */
        { uint8_t *o = obj(0x90); P(o, 0, vt(0x10dd8)); U(o, 0x10, 30); U(o, 0x14, 30); P(ks[28], 0x68, (uintptr_t)o); }
        /* 29: a layer whose mask holds a destOut hole: the mask ships, the hole is drawn natively */
        { uint8_t *m = layer(20, 10, 40, 20), *hole = layer(5, 5, 4, 4), *f = obj(0x30); P(f, 0, vt(0x3c8)); U(f, 0xc, 0x10111); U(f, 0x18, 0xbc);
          P(ext(hole), 0x58, (uintptr_t)f); uint8_t *hk[] = {hole}; kids(m, hk, 1); P(ks[29], 0x78, (uintptr_t)m); }
        { uint8_t *e = ext(ks[30]); P(e, 0x68, (uintptr_t)arr(0x14220, 0, NULL)); }   /* 30: backgroundFilters (extension +0x68) */
        /* 31, 32: stop arrays allocated at their exact size (ASan sees a 1-byte over-read, SEC-3264 N1): 64 stops of
         * 1 component in 256 bytes; 64 stops of 5 with the locations flag clear and a 4-byte stale locations array */
        for (int i = 0; i < 2; i++) {
            uint8_t *g = obj(0x90); P(g, 0, vt(0x15698));
            uint8_t *vals = (uint8_t *)malloc(i ? 1280 : 256), *locs = (uint8_t *)malloc(4);
            memset(vals, 0, i ? 1280 : 256); memset(locs, 0, 4); held[150 + i] = (uintptr_t)vals; held[152 + i] = (uintptr_t)locs;
            g[0x1d] = 0; P(g, 0x20, 64); U(g, 0x28, i ? 5 : 1); P(g, 0x30, (uintptr_t)vals); P(g, 0x38, (uintptr_t)locs);
            D(g, 0x58, 1); D(g, 0x60, 1); U(g, 0x68, 0x3a); F(g, 0x6c, 1);
            P(ext(ks[31 + i]), 0, (uintptr_t)g);
        }
        /* 33, 34: zero-size contentsRect and contentsCenter; 35: a denormal border width (SEC-3264 N2) */
        { double z[2][4] = {{0.5, 0.5, 0.5, 0.5}, {0.5, 0.2, 0.5, 0.8}};
          for (int i = 0; i < 2; i++) { uint8_t *e = ext(ks[33 + i]); F(e, 0x130, 1); P(ks[33 + i], 0x68, (uintptr_t)image(11, 2, 2, 8, px)); P(e, i ? 0x30 : 0x28, (uintptr_t)vec(4, z[i])); } }
        { uint8_t *e = ext(ks[35]); F(e, 0xf0, 1e-45f); F(e, 0x100, 1); }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, NL);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "filters")) {   /* filter lists (extension +0x60) and backdrop layers */
        enum { NL = 48 };
        uint8_t *ks[NL];
        for (int i = 0; i < NL; i++) ks[i] = layer(10 + i, 10, 40, 20);
        double m20[20], m19[20], big[20];
        for (int i = 0; i < 20; i++) { m20[i] = i % 6 == 0 ? 1 : 0.125; m19[i] = 1; big[i] = 0; }
        big[3] = 2e4;
        #define FL(i, n, ...) do { uint8_t *fs_[] = {__VA_ARGS__}; uint8_t *e_ = (uint8_t *)stq_ptr(ks[i], 0x88); \
                                 P(e_ ? e_ : ext(ks[i]), 0x60, (uintptr_t)arr(0x14220, n, fs_)); } while (0)
        /* 0: a blur that normalises its edges, then a saturation (Ice Cubes' header backdrop's list, as a content filter) */
        FL(0, 2, filt(0x118, 1, 0, 2, kv(0x190, v1(18)), kv(0x188, v1(1))), filt(0x75, 1, 0, 1, kv(0x145, v1(1.8))));
        /* 1: vibrantColorMatrix with its 20-value matrix and a clamp */
        FL(1, 1, filt(0x2e5, 1, 0, 2, kv(0x16c, vec(20, m20)), kv(0x166, v1(1))));
        /* 2: a disabled filter is left out, the brightness ships; 3: an identity alone: an empty list */
        FL(2, 2, filt(0x75, 0, 0, 1, kv(0x145, v1(0.5))), filt(0x68, 1, 0, 1, kv(0x145, v1(0.1))));
        FL(3, 1, filt(0x75, 1, 4, 1, kv(0x145, v1(1))));
        /* 4: a source sublayer; 5: a type not shipped (an atom in no row); 6: a parameter the type does not take;
         * 7: 19 values for a matrix; 8: a NaN radius; 9: a radius past 500; 10: a matrix value past 1e4 */
        FL(4, 1, filt(0x118, 1, 8, 1, kv(0x190, v1(4))));
        FL(5, 1, filt(0x119, 1, 0, 0));
        FL(6, 1, filt(0x118, 1, 0, 1, kv(0x145, v1(4))));
        FL(7, 1, filt(0x71, 1, 0, 1, kv(0x16c, vec(19, m19))));
        FL(8, 1, filt(0x118, 1, 0, 1, kv(0x190, v1(NAN))));
        FL(9, 1, filt(0x118, 1, 0, 1, kv(0x190, v1(600))));
        FL(10, 1, filt(0x71, 1, 0, 1, kv(0x16c, vec(20, big))));
        /* 11: a parameter item that is not a KeyValue; 12: nine filters; 13: an item that is not a Filter */
        { uint8_t *f = filt(0x118, 1, 0, 1, kv(0x190, v1(4))); uint8_t *it = (uint8_t *)stq_ptr(f, 0x28); P((uint8_t *)stq_ptr(it, 0x18), 0, vt(0x13858)); FL(11, 1, f); }
        { uint8_t *f = filt(0x68, 1, 0, 1, kv(0x145, v1(0.1))); FL(12, 9, f, f, f, f, f, f, f, f, f); }
        FL(13, 1, image(1, 1, 1, 4, (const uint8_t *)"abcd"));
        /* 14: a shared filter: its type alone, its parameter slot never read (a Filter, not an Array, sits there) */
        { uint8_t *f = filt(0x118, 1, 1, 0); P(f, 0x28, (uintptr_t)filt(0x118, 1, 0, 0)); FL(14, 1, f); }
        /* 15: a filter list that is not an Array */
        P(ext(ks[15]), 0x60, (uintptr_t)filt(0x118, 1, 0, 0));
        /* 16-29: backdrop layers (subclass, BackdropLayer::show's layout): flags +0xc, groupName +0x18 (a String: +0xc 0x36,
         * +0x18 length, +0x1c bytes), scale +0x20, margin +0x24, zoom +0x28, backdropRect +0x60 */
        uint32_t bfl[14] = {0x1103, 0xc0503, 0x3, 0x103, 0x103, 0x103, 0x103, 0x103, 0x103, 0x2103, 0x104, 0x1103, 0x103, 0x103};
        float bsc[14] = {1, 0.0625f, 1, 1, 0, NAN, 1, 1, 1, 1, 1, 0.5f, 1, 1};
        uint8_t *gname = obj(0x30); P(gname, 0, vt(0xbe90)); U(gname, 0xc, 0x36); U(gname, 0x18, 9); memcpy(gname + 0x1c, "toolbar-1", 10);
        uint8_t *glong = obj(0x20); P(glong, 0, vt(0xbe90)); U(glong, 0xc, 0x36); U(glong, 0x18, 300);   /* its bytes never read */
        for (int i = 0; i < 14; i++) {
            uint8_t *o = obj(0x90); P(o, 0, vt(0x5608)); U(o, 0xc, bfl[i]); F(o, 0x20, bsc[i]);
            if (i == 3 || i == 11) P(o, 0x18, (uintptr_t)gname);   /* one named group, two members */
            if (i == 12) P(o, 0x18, (uintptr_t)glong);              /* a name past 256 bytes */
            if (i == 13) P(o, 0x18, (uintptr_t)v1(1));              /* a name that is not a String */
            if (i == 6) F(o, 0x24, 1025);                   /* a margin past 1024 pt */
            if (i == 7) F(o, 0x28, 1);                      /* a zoom */
            if (i == 8) D(o, 0x70, 10);                     /* a backdrop rect */
            P(ext(ks[16 + i]), 0, (uintptr_t)o);
        }
        FL(17, 1, filt(0x118, 1, 0, 1, kv(0x190, v1(2))));   /* the backdrop's own filters: the capture goes through them */
        /* 30: a parameter key twice (SEC-3271 F5); 31, 32: backdrop scales 1/512 and denormal (F6) */
        FL(30, 1, filt(0x118, 1, 0, 2, kv(0x190, v1(4)), kv(0x190, v1(8))));
        for (int i = 0; i < 2; i++) { uint8_t *o = obj(0x90); P(o, 0, vt(0x5608)); U(o, 0xc, 0x103); F(o, 0x20, i ? 1e-45f : 1.0f / 512); P(ext(ks[31 + i]), 0, (uintptr_t)o); }
        /* 33-36: glassBackground (0x11b): saturation, refraction height and clamp ship, the bleed is checked and left out;
         * an input in no row; the bleed alone (the type ships with no inputs); the bleed twice (a left-out input once, too) */
        FL(33, 1, filt(0x11b, 1, 0, 4, kv(376, v1(1.1)), kv(333, v1(15.4)), kv(387, v1(11)), kv(0x166, v1(1.07))));
        FL(34, 1, filt(0x11b, 1, 0, 2, kv(376, v1(1)), kv(0x2fe, v1(1))));
        FL(35, 1, filt(0x11b, 1, 0, 1, kv(333, v1(12.25))));
        FL(36, 1, filt(0x11b, 1, 0, 2, kv(333, v1(1)), kv(333, v1(2))));
        FL(37, 1, filt(0x11b, 1, 0, 1, kv(0, v1(1))));   /* key 0: never a row's (a row the probe has not filled holds 0) */
        { uint8_t *f = filt(0x11b, 1, 0, 1, kv(376, v1(1))); U((uint8_t *)stq_ptr(f, 0x28), 0x10, 4096); FL(38, 1, f); }   /* a lying count over 1 item */
        /* 39: a glass backdrop's margin (9.6 pt, MEASURED): checked, not shipped; 40: glass naming its SDF layer "@0" (flag bit 3,
         * a String); 41: that name past 256 bytes; 42: the name a Vector, not a String */
        { uint8_t *o = obj(0x90); P(o, 0, vt(0x5608)); U(o, 0xc, 0x103); F(o, 0x20, 1); F(o, 0x24, 9.6f); P(ext(ks[39]), 0, (uintptr_t)o); }
        { uint8_t *nm = obj(0x30); P(nm, 0, vt(0xbe90)); U(nm, 0xc, 0x36); U(nm, 0x18, 2); memcpy(nm + 0x1c, "@0", 3);
          uint8_t *nl = obj(0x20); P(nl, 0, vt(0xbe90)); U(nl, 0xc, 0x36); U(nl, 0x18, 300);   /* its bytes never read */
          FL(40, 1, filt(0x11b, 1, 8, 2, kv(0x1af, nm), kv(376, v1(0.8))));
          FL(41, 1, filt(0x11b, 1, 8, 2, kv(0x1af, nl), kv(376, v1(0.8))));
          FL(42, 1, filt(0x11b, 1, 8, 2, kv(0x1af, v1(1)), kv(376, v1(0.8))));
          /* 45: the name a String object whose kind byte is not a String's */
          uint8_t *nk = obj(0x30); P(nk, 0, vt(0xbe90)); U(nk, 0xc, 0x35); U(nk, 0x18, 2); memcpy(nk + 0x1c, "@0", 3);
          FL(45, 1, filt(0x11b, 1, 8, 2, kv(0x1af, nk), kv(376, v1(0.8))));
          /* 47: the name an object laid out as a String (kind byte 0x36, length 2) under another class's vtable */
          uint8_t *nv = obj(0x30); P(nv, 0, vt(0x13858)); U(nv, 0xc, 0x36); U(nv, 0x18, 2); memcpy(nv + 0x1c, "@0", 3);
          FL(47, 1, filt(0x11b, 1, 8, 2, kv(0x1af, nv), kv(376, v1(0.8)))); }
        /* 43, 44: flag bits never seen (2 and 16) */
        FL(43, 1, filt(0x118, 1, 2, 1, kv(0x190, v1(4))));
        FL(44, 1, filt(0x118, 1, 16, 1, kv(0x190, v1(4))));
        /* 46: a negative backdrop margin */
        { uint8_t *o = obj(0x90); P(o, 0, vt(0x5608)); U(o, 0xc, 0x103); F(o, 0x20, 1); F(o, 0x24, -1); P(ext(ks[46]), 0, (uintptr_t)o); }
        #undef FL
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, NL);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0);
        T.snapshot = 1; commit(ids, 1, 1.1);   /* a second stream: group ids keyed afresh */
        return 0;
    }
    if (!strncmp(argv[2], "sdfkinds", 8)) {   /* SDF layers and elements: kinds 8 and 9 by their subclass vtable alone; with no pin, 'sdf' */
        static stq_pins np; np = stq_pins_23F77;
        if (argv[2][8] == 'n') { np.sdf_vt = 0; np.sdf_element_vt = 0; stq_free(&Q); if (stq_init(&Q, &np, by_id, nop, nop, nop, root_of)) return 2; }
        uint8_t *ks[4];   /* 3: a subclass object whose vtable is the base itself (delta 0: what an unset pin would name) */
        int64_t sv[4] = {0xc920, 0xca28, 0xc920, 0};
        for (int i = 0; i < 4; i++) { ks[i] = layer(10 + i, 10, 40, 20); uint8_t *o = obj(i == 2 ? 0x10 : 0xc0); P(o, 0, vt(sv[i])); P(ext(ks[i]), 0, (uintptr_t)o); }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, 4);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "fdefcaps")) {   /* a table past the reader's caps: 13 shipped rows (STQ_FSHIP 12), 65 rows (STQ_FPARAMS 64) */
        static stq_fparam many[65]; static const char *nm[65];
        for (int i = 0; i < 65; i++) { static char b[65][24]; snprintf(b[i], sizeof b[i], "input%d", i & 127); nm[i] = b[i]; many[i] = (stq_fparam){(uint16_t)(1 + i), 1, 1, nm[i]}; }
        static stq_fdef fds[4];
        fds[0] = (stq_fdef){0x500, "thirteen", 13, many}; fds[1] = (stq_fdef){0x501, "twelve", 12, many}; fds[2] = (stq_fdef){0x502, "wide", 65, many};
        fds[3] = (stq_fdef){0x503, "forty", 40, many};   /* a row past bit 31 of `seen`, given twice */
        static stq_pins np; np = stq_pins_23F77; np.fdefs = fds; np.nfdefs = 4;
        stq_free(&Q); if (stq_init(&Q, &np, by_id, nop, nop, nop, root_of)) return 2;
        uint8_t *ks[4], *kv13[13];
        for (int i = 0; i < 13; i++) kv13[i] = kv((uint32_t)(1 + i), v1(i));
        for (int i = 0; i < 4; i++) ks[i] = layer(10 + i, 10, 40, 20);
        #define FLA(i, t, n) do { uint8_t *f_ = filt(t, 1, 0, 0); P(f_, 0x28, (uintptr_t)arr(0x14220, n, kv13)); uint8_t *fs_[] = {f_}; \
                                  P(ext(ks[i]), 0x60, (uintptr_t)arr(0x14220, 1, fs_)); } while (0)
        FLA(0, 0x500, 13); FLA(1, 0x501, 12); FLA(2, 0x502, 1);
        kv13[0] = kv(34, v1(1)); kv13[1] = kv(34, v1(2)); FLA(3, 0x503, 2);
        #undef FLA
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, 4);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "filterheavy")) {   /* 1500 layers, eight 20-value matrices each: more than one commit's filter budget */
        enum { NF = 1500 };
        double m20[20]; for (int i = 0; i < 20; i++) m20[i] = 0.25;
        uint8_t *f = filt(0x71, 1, 0, 1, kv(0x16c, vec(20, m20))), *fs[8] = {f, f, f, f, f, f, f, f};
        uint8_t *fl = arr(0x14220, 8, fs);
        uint8_t **ks = (uint8_t **)obj(sizeof(uint8_t *) * NF);
        held[154] = (uintptr_t)ks;   /* reachable at exit */
        for (int i = 0; i < NF; i++) { ks[i] = layer(1, 1, 4, 4); P(ext(ks[i]), 0x60, (uintptr_t)fl); }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, NF);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1; commit(ids, 1, 1.0); printf("early %llu\n", (unsigned long long)Q.early);
        commit(ids, 1, 1.016);
        return 0;
    }
    if (!strcmp(argv[2], "filtermove") || !strcmp(argv[2], "gradmove")) {   /* every node moves every commit (SEC-3271 F1) */
        enum { NM = 1500 };
        int grad = !strcmp(argv[2], "gradmove");
        double m20[20]; for (int i = 0; i < 20; i++) m20[i] = 0.25;
        uint8_t *f = filt(0x71, 1, 0, 1, kv(0x16c, vec(20, m20))), *fs[8] = {f, f, f, f, f, f, f, f};
        uint8_t *fl = arr(0x14220, 8, fs);
        float *vals = (float *)obj(20 * 64); for (int s2 = 0; s2 < 64; s2++) { vals[5 * s2] = 0.5f; vals[5 * s2 + 3] = 1; }
        uint8_t **ks = (uint8_t **)obj(sizeof(uint8_t *) * NM);
        held[155] = (uintptr_t)ks; held[156] = (uintptr_t)vals; held[157] = (uintptr_t)fl;   /* reachable at exit */
        for (int i = 0; i < NM; i++) {
            ks[i] = layer(1, 1, 4, 4);
            if (!grad) { P(ext(ks[i]), 0x60, (uintptr_t)fl); continue; }
            uint8_t *g = obj(0x90); P(g, 0, vt(0x15698));
            g[0x1d] = 0; P(g, 0x20, 64); U(g, 0x28, 5); P(g, 0x30, (uintptr_t)vals);
            D(g, 0x58, 1); D(g, 0x60, 1); U(g, 0x68, 0x3a); F(g, 0x6c, 1);
            P(ext(ks[i]), 0, (uintptr_t)g);
        }
        uint8_t *root = layer(201, 437, 402, 874); kids(root, ks, NM);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; T.snapshot = 1;
        for (int c = 0; c < 4; c++) {
            for (int i = 0; i < NM; i++) D(ks[i], 0x38, 1 + c + 0.5 * i);   /* every position moves */
            C[0].seed++; commit(ids, 1, 1.0 + 0.016 * c);
        }
        return 0;
    }
    if (!strcmp(argv[2], "colors")) {   /* every colour path sends straight sRGB (values from the AnimProbe Colors panel) */
        uint8_t px4[16]; memset(px4, 0x80, sizeof px4); uint8_t a8[4] = {255, 128, 64, 0};
        uint8_t *root = layer(201, 437, 402, 874), *L[6];
        for (int i = 0; i < 6; i++) L[i] = layer(20, 20 + 30 * i, 2, 2);
        /* 0 a Display P3 background: extended, premultiplied */
        F(L[0], 0x10, 0.4884f); F(L[0], 0x14, 0.1149f); F(L[0], 0x18, -0.0506f); F(L[0], 0x1c, 0.5f);
        /* 1 an SF Symbol: RGBA contents swizzled AAAA, its tint in contentsMultiplyColor (1, 0.5, 0, 0.5) */
        uint8_t *e1 = ext(L[1]); e1[0x15c] = 1; F(e1, 0x11c, 0.5f); F(e1, 0x120, 0.25f); F(e1, 0x124, 0); F(e1, 0x128, 0.5f);
        P(L[1], 0x68, (uintptr_t)image(15, 2, 2, 8, px4));
        /* 2 a status bar glyph: A8, white image tint, black multiply colour */
        uint8_t *e2 = ext(L[2]); F(e2, 0x11c, 0); F(e2, 0x120, 0); F(e2, 0x124, 0); F(e2, 0x128, 1);
        uint8_t *g2 = image(9, 4, 1, 4, a8); F(g2, 0x48, 1); F(g2, 0x4c, 1); F(g2, 0x50, 1); F(g2, 0x54, 1); P(L[2], 0x68, (uintptr_t)g2);
        /* 3 A8 with both: image tint (0, 0.5333, 1, 1) x multiply (0.5, 0.5, 0.5, 0.5) */
        uint8_t *e3 = ext(L[3]); for (int k = 0; k < 4; k++) F(e3, 0x11c + 4 * k, 0.5f);
        uint8_t *g3 = image(9, 4, 1, 4, a8); F(g3, 0x48, 0); F(g3, 0x4c, 0.5333f); F(g3, 0x50, 1); F(g3, 0x54, 1); P(L[3], 0x68, (uintptr_t)g3);
        /* 4 RGBA contents with a multiply colour (0.5, 0.5, 0.5, 0.5): role 1 */
        uint8_t *e4 = ext(L[4]); for (int k = 0; k < 3; k++) F(e4, 0x11c + 4 * k, 0.25f); F(e4, 0x128, 0.5f);
        P(L[4], 0x68, (uintptr_t)image(1, 2, 2, 8, px4));
        /* 5 RGBA contents, white multiply colour: no tint at all */
        uint8_t *e5 = ext(L[5]); for (int k = 0; k < 4; k++) F(e5, 0x11c + 4 * k, 1); P(L[5], 0x68, (uintptr_t)image(1, 2, 2, 8, px4));
        kids(root, L, 6);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        F(g3, 0x4c, 0); C[0].seed = 2; commit(ids, 1, 1.1);   /* the tint changes on the same image object: sent again */
        return 0;
    }
    if (!strcmp(argv[2], "shadows")) {   /* layer +0x25 shadowOpacity; extension +0xc8 colour, +0xdc offset, +0xe4 radius, +0x78 path */
        uint8_t *root = layer(201, 437, 402, 874), *L[8];
        for (int i = 0; i < 8; i++) L[i] = layer(200, 40 + 100 * i, 370, 80);
        uint8_t *pth = obj(0x40); P(pth, 0, vt(0x9960)); U(pth, 0x14, 5); U(pth, 0x18, 4);
        double pp[8] = {0, 0, 370, 0, 370, 80, 0, 80}; uint8_t *ppm = obj(64); memcpy(ppm, pp, 64); P(pth, 0x20, (uintptr_t)ppm);
        uint8_t *pc = obj(8); pc[0] = 1; pc[1] = 2; pc[2] = 2; pc[3] = 2; pc[4] = 0; P(pth, 0x28, (uintptr_t)pc);
        #define SH(e, r, g, b_, a, dx, dy, rad) do { F(e, 0xc8, r); F(e, 0xcc, g); F(e, 0xd0, b_); F(e, 0xd4, a); \
                                                    F(e, 0xdc, dx); F(e, 0xe0, dy); F(e, 0xe4, rad); } while (0)
        /* 0: Wikipedia's card: opacity 0x21, #202122, (0, 2), radius 10, a path */
        uint8_t *e0 = ext(L[0]); L[0][0x25] = 0x21; SH(e0, 0.125f, 0.129f, 0.133f, 1, 0, 2, 10); P(e0, 0x78, (uintptr_t)pth);
        /* 1: opacity 1 and no extension: CALayer's defaults */
        L[1][0x25] = 255;
        /* 2: shadow values but opacity 0, with the +0x31.2 bit an older reader took for a shadow: nothing */
        uint8_t *e2 = ext(L[2]); SH(e2, 0, 0, 0, 0.2f, 0, 0, 2); L[2][0x31] = 0x1d;
        /* 3: a NaN radius; 4: an offset past 1e4; 5: a path pointer that is not a path object */
        uint8_t *e3 = ext(L[3]); L[3][0x25] = 128; SH(e3, 0, 0, 0, 1, 0, -3, NAN);
        uint8_t *e4 = ext(L[4]); L[4][0x25] = 128; SH(e4, 0, 0, 0, 1, 2e4f, -3, 3);
        uint8_t *e5 = ext(L[5]); L[5][0x25] = 128; SH(e5, 0, 0, 0, 1, 0, -3, 3); P(e5, 0x78, (uintptr_t)radii(pp));
        /* 6: a premultiplied colour (0.25, 0, 0, 0.5) goes out straight; 7: a radius past 1e4 */
        uint8_t *e6 = ext(L[6]); L[6][0x25] = 64; SH(e6, 0.25f, 0, 0, 0.5f, 1, 1, 0);
        uint8_t *e7 = ext(L[7]); L[7][0x25] = 64; SH(e7, 0, 0, 0, 1, 0, 0, 2e4f);
        #undef SH
        kids(root, L, 8);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        pp[5] = 90; pp[7] = 90; memcpy(ppm, pp, 64); C[0].seed = 2; commit(ids, 1, 1.1);   /* the path edited in place: sent again */
        return 0;
    }
    if (!strcmp(argv[2], "shadowbad")) {   /* SEC-3365: hostile shadowPath pointers and out-of-range values: all tiled, no read */
        uint8_t *root = layer(201, 437, 402, 874), *L[9];
        for (int i = 0; i < 9; i++) L[i] = layer(200, 40 + 90 * i, 370, 80);
        uint8_t *small = obj(0x18); P(small, 0, vt(0x13858));                           /* not a path, 0x20 bytes */
        uint8_t *lying = obj(0x30); P(lying, 0, vt(0x13858)); U(lying, 0x18, 4096);     /* not a path: np 4096, 16-byte points */
        P(lying, 0x20, (uintptr_t)obj(16));
        /* a path whose np (5000) is past the signature's cap and whose points are 16 bytes: hashing them would over-read (F2) */
        uint8_t *many = obj(0x40); P(many, 0, vt(0x9960)); U(many, 0x14, 0); U(many, 0x18, 5000); P(many, 0x20, (uintptr_t)obj(16));
        /* a path whose counts ask a 1.6 MB body from a 16-byte code array (every code valid, so only the bounds stop a read):
         * refused before the codes are read (F3) */
        uint8_t *huge = obj(0x40); P(huge, 0, vt(0x9960)); U(huge, 0x14, 65536); U(huge, 0x18, 3 * 65536);
        P(huge, 0x20, (uintptr_t)obj(16)); P(huge, 0x28, (uintptr_t)obj(16));
        uint8_t *e[9]; for (int i = 0; i < 9; i++) { e[i] = ext(L[i]); L[i][0x25] = 128; F(e[i], 0xd4, 1); F(e[i], 0xe4, 3); F(e[i], 0xe0, -3); }
        P(e[0], 0x78, (uintptr_t)0x10);           /* 0: a pointer no object lives at */
        P(e[1], 0x78, (uintptr_t)small);          /* 1: a small object of another type */
        P(e[2], 0x78, (uintptr_t)lying);          /* 2: another type whose words would ask 64 KB */
        F(e[3], 0xe4, -1);                        /* 3: a negative radius */
        F(e[4], 0xdc, -2e4f);                     /* 4: dx below -1e4 */
        F(e[5], 0xe0, -2e4f);                     /* 5: dy below -1e4 */
        F(e[6], 0xe0, 2e4f);                      /* 6: dy past 1e4 */
        P(e[7], 0x78, (uintptr_t)many);           /* 7: np past the signature's cap, short points */
        P(e[8], 0x78, (uintptr_t)huge);           /* 8: counts past the path budget, short codes */
        kids(root, L, 9);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "animbad")) {   /* SEC-3257 N1: values checked as the f32s the viewer gets */
        uint8_t *root = layer(201, 437, 402, 874), *L[6];
        for (int i = 0; i < 6; i++) L[i] = layer(60, 100 + 60 * i, 80, 44);
        uint8_t *as[6];
        /* 0, 1: springs whose f32 mass or stiffness is 0 or subnormal */
        for (int i = 0; i < 2; i++) {
            as[i] = anim(0x13bc0, 0x35, 0, timing(1, 1, 0, 0), kp2(0x21b, 0), 10 + i); P(as[i], 0x70, (uintptr_t)v1(0)); P(as[i], 0x78, (uintptr_t)v1(1));
            D(as[i], 0x98, i ? 1e29 : 1e-300); D(as[i], 0xa0, i ? 1e-40 : 1e-300); D(as[i], 0xa8, 0);
        }
        /* 2: a cubic whose x leaves [0, 1]: clamped */
        const double tfx[4] = {-0.5, 0.3, 1.5, 0.7};
        as[2] = anim(0x13e68, 5, 0, timing(1, 1, 0, 0), kp2(0x21b, 0), 12); P(as[2], 0x70, (uintptr_t)v1(0)); P(as[2], 0x78, (uintptr_t)v1(1)); P(as[2], 0x30, (uintptr_t)vec(4, tfx));
        /* 3, 4: key times going back, and past 1 */
        const double kb[3] = {0, 0.5, 0.3}, kp[2] = {0, 1.5};
        for (int i = 3; i < 5; i++) {
            uint8_t *vv[3] = {v1(0), v1(1), i == 3 ? v1(2) : NULL};
            as[i] = anim(0x13c88, 0x1b, 0, timing(1, 1, 0, 0), kp2(0x21b, 0), 10 + i);
            P(as[i], 0x70, (uintptr_t)arr(0x14220, i == 3 ? 3 : 2, vv)); P(as[i], 0x78, (uintptr_t)vec(i == 3 ? 3 : 2, i == 3 ? kb : kp)); as[i][0x90] = 1;
        }
        /* 5: a sane spring still ships */
        as[5] = anim(0x13bc0, 0x35, 0, timing(1, 1, 0, 0), kp2(0x21b, 0), 15); P(as[5], 0x70, (uintptr_t)v1(0)); P(as[5], 0x78, (uintptr_t)v1(1));
        D(as[5], 0x98, 1); D(as[5], 0xa0, 100); D(as[5], 0xa8, 10);
        for (int i = 0; i < 6; i++) P(L[i], 0x90, (uintptr_t)arr(0x14220, 1, &as[i]));
        kids(root, L, 6);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "animforever")) {   /* an infinite duration (HUGE_VAL) travels as forever (1e38); a spring's does not */
        enum { N = 8 };
        uint8_t *root = layer(201, 437, 402, 874), *L[N], *as[N];
        for (int i = 0; i < N; i++) L[i] = layer(60, 100 + 60 * i, 80, 44);
        /* 0 basic +inf; 1 keyframe +inf; 2 spring +inf; 3 basic NaN; 4 basic -inf; 5 basic 1e35; 6 basic 0.25; 7 basic -1 */
        const double durs[N] = {INFINITY, INFINITY, INFINITY, NAN, -INFINITY, 1e35, 0.25, -1};
        for (int i = 0; i < N; i++) {
            if (i == 1) {
                uint8_t *vv[2] = {v1(0), v1(1)};
                as[i] = anim(0x13c88, 0x1b, 0, timing(447.79, durs[i], 0, 0x16), kp2(0x21b, 0), 20 + i);
                P(as[i], 0x70, (uintptr_t)arr(0x14220, 2, vv)); as[i][0x90] = 1;
            } else if (i == 2) {
                as[i] = anim(0x13bc0, 0x35, 0, timing(447.79, durs[i], 0, 0x16), kp2(0x21b, 0), 20 + i);
                P(as[i], 0x70, (uintptr_t)v1(0)); P(as[i], 0x78, (uintptr_t)v1(1)); D(as[i], 0x98, 1); D(as[i], 0xa0, 100); D(as[i], 0xa8, 10);
            } else {
                as[i] = anim(0x13e68, 5, 0, timing(447.79, durs[i], 0, 0x16), kp2(0x21b, 0), 20 + i);
                P(as[i], 0x70, (uintptr_t)v1(0.5));
            }
            P(L[i], 0x90, (uintptr_t)arr(0x14220, 1, &as[i]));
        }
        kids(root, L, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 450.0);
        return 0;
    }
    if (!strcmp(argv[2], "animradii")) {   /* cornerRadii animations: 4 x (rx, ry) in CACornerRadii's order, sent in FLS1's */
        enum { N = 6 };
        uint8_t *root = layer(201, 437, 402, 874), *L[N];
        for (int i = 0; i < N; i++) L[i] = layer(60, 100 + 60 * i, 80, 44);
        /* 0 a grouped section's bottom corners opening (BL, BR from 0 to 10; TR, TL stay 10); 1 elliptical; 2 four values;
           3 a negative radius; 4 past 1e5; 5 sixteen equal values (only n != 8 refuses it: SEC-3491 F1) */
        double f0[8] = {0, 0, 0, 0, 10, 10, 10, 10}, t0[8] = {10, 10, 10, 10, 10, 10, 10, 10};
        double el[8] = {4, 5, 4, 4, 4, 4, 4, 4}, four[4] = {1, 2, 3, 4}, neg[8] = {-1, -1, 0, 0, 0, 0, 0, 0}, big[8] = {2e5, 2e5, 0, 0, 0, 0, 0, 0};
        double sixteen[16]; for (int i = 0; i < 16; i++) sixteen[i] = 5;
        uint8_t *from[N] = {vec(8, f0), vec(8, el), vec(4, four), vec(8, neg), vec(8, big), vec(16, sixteen)};
        for (int i = 0; i < N; i++) {
            uint8_t *a = anim(0x13e68, 5, 0, timing(1, 0.3, 0, 0), kp2(0xa3, 0), 40 + i);
            P(a, 0x70, (uintptr_t)from[i]); P(a, 0x78, (uintptr_t)vec(8, t0));
            P(L[i], 0x90, (uintptr_t)arr(0x14220, 1, &a));
        }
        kids(root, L, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "animheavy")) {   /* SEC-3257 N2: 50 worst-case nodes; the commit is sent, the nodes past the budget tile */
        enum { N = 50 };
        uint8_t *root = layer(201, 437, 402, 874), *L[N];
        double m16[16]; for (int i = 0; i < 16; i++) m16[i] = i % 5 == 0 ? 1 : 0.5;
        uint8_t *vv[64]; double kt[64], tf[256];
        for (int i = 0; i < 64; i++) { vv[i] = vec(16, m16); kt[i] = i / 63.0; tf[4 * i] = 0.25; tf[4 * i + 1] = 0.1; tf[4 * i + 2] = 0.25; tf[4 * i + 3] = 1; }
        uint8_t *va = arr(0x14220, 64, vv), *kv = vec(64, kt), *tv = vec(256, tf);
        uint8_t *as[64];
        for (int i = 0; i < 64; i++) {
            as[i] = anim(0x13c88, 0x1b, 0, timing(1, 1, 0, 0), kp2(0x2cc, 0), 1000 + i);
            P(as[i], 0x70, (uintptr_t)va); P(as[i], 0x78, (uintptr_t)kv); P(as[i], 0x80, (uintptr_t)tv); as[i][0x90] = 1;
        }
        uint8_t *list = arr(0x14220, 64, as);
        for (int i = 0; i < N; i++) { L[i] = layer(4, 4 + i, 2, 2); P(L[i], 0x90, (uintptr_t)list); }
        kids(root, L, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        printf("anim_out %zu\n", Q.anim_out);
        commit(ids, 1, 1.1);   /* the tiled ones are described again */
        return 0;
    }
    if (!strcmp(argv[2], "anims")) {
        const double lin[4] = {0, 0, 1, 1}, eio[4] = {0.42, 0, 0.58, 1};
        uint8_t *root = layer(201, 437, 402, 874), *L[9];
        for (int i = 0; i < 9; i++) L[i] = layer(60, 118 + 56 * i, 80, 44);
        /* 0 Linear: position.x 60 -> 340, 2 s, autoreverses, forever (timing bits: 1 autoreverses | 16) */
        uint8_t *a0 = anim(0x13e68, 5, 0x1819, timing(6320.25, 2, INFINITY, 0x11), kp2(0x239, 0x2f4), 0xd92d0f5a57cb382ull);
        P(a0, 0x30, (uintptr_t)vec(4, lin)); P(a0, 0x70, (uintptr_t)v1(60)); P(a0, 0x78, (uintptr_t)v1(340));
        /* 1 Spring: mass 1, stiffness 100, damping 10, no timing function */
        uint8_t *a1 = anim(0x13bc0, 0x35, 0x1819, timing(6320.25, 1.4727, INFINITY, 0x10), kp2(0x239, 0x2f4), 0xd9317e60cbd439aull);
        P(a1, 0x70, (uintptr_t)v1(60)); P(a1, 0x78, (uintptr_t)v1(340)); D(a1, 0x98, 1); D(a1, 0xa0, 100); D(a1, 0xa8, 10);
        /* 2 UIKit: additive position (-280, 0) -> (0, 0), easeInEaseOut, fill both */
        double f2[2] = {-280, 0}, t2[2] = {0, 0};
        uint8_t *a2 = anim(0x13e68, 5, 0x181b, timing(6338.0127, 0.8, 0, 0x16), kp2(0x239, 0), 0x4d803369c1c3ea7dull);
        P(a2, 0x30, (uintptr_t)vec(4, eio)); P(a2, 0x70, (uintptr_t)vec(2, f2)); P(a2, 0x78, (uintptr_t)vec(2, t2));
        /* 3 Color: backgroundColor (1, 0, 0, 0.5) -> (0, 0, 1, 0.5), held premultiplied, five values (r g b a and one more) */
        double c0[5] = {0.5, 0, 0, 0.5, 1}, c1[5] = {0, 0, 0.5, 0.5, 1};
        uint8_t *a3 = anim(0x13e68, 5, 0x29, timing(6320.25, 2, INFINITY, 0x11), kp2(0x3e, 0), 0x10361986d1c7b025ull);
        P(a3, 0x30, (uintptr_t)vec(4, lin)); P(a3, 0x70, (uintptr_t)vec(5, c0)); P(a3, 0x78, (uintptr_t)vec(5, c1));
        /* 4 Spin: transform.rotation.z (three atoms: a pointer) */
        uint8_t *k4 = obj(16); U(k4, 0, 3); U(k4, 4, 0x2cc); U(k4, 8, 0x268); U(k4, 12, 0x2fa);
        uint8_t *a4 = anim(0x13e68, 5, 0x1819, timing(6320.25, 2, INFINITY, 0x10), (uintptr_t)k4, 0x409ec116de00df3full);
        P(a4, 0x30, (uintptr_t)vec(4, lin)); P(a4, 0x70, (uintptr_t)v1(0)); P(a4, 0x78, (uintptr_t)v1(6.2832));
        /* 5 Keys: position keyframes, linear calc (QuartzCore 1), key times 0 0.3 1 */
        double p0[2] = {60, 454}, p1[2] = {340, 454}, p2[2] = {200, 434}, kt[3] = {0, 0.3, 1};
        uint8_t *pv[3] = {vec(2, p0), vec(2, p1), vec(2, p2)};
        uint8_t *a5 = anim(0x13c88, 0x1b, 0x81819, timing(6320.25, 2.4, INFINITY, 0x10), kp2(0x239, 0), 0x409ec112c44ec241ull);
        P(a5, 0x70, (uintptr_t)arr(0x14220, 3, pv)); P(a5, 0x78, (uintptr_t)vec(3, kt)); a5[0x90] = 1;
        /* 6 an animation kind this reader does not ship (a match animation): the node is tiled, no ANIM */
        uint8_t *a6 = anim(0x1000, 0x3d, 0, timing(1, 1, 0, 0), kp2(0x239, 0), 7);
        /* 7 a key path atom this build does not name */
        uint8_t *a7 = anim(0x13e68, 5, 0, timing(1, 1, 0, 0), kp2(0x7777, 0), 8); P(a7, 0x70, (uintptr_t)v1(1));
        /* 8 a NaN value: refused, tiled */
        uint8_t *a8 = anim(0x13e68, 5, 0, timing(1, 1, 0, 0), kp2(0x21b, 0), 9); P(a8, 0x70, (uintptr_t)v1(NAN));
        uint8_t *as[9] = {a0, a1, a2, a3, a4, a5, a6, a7, a8};
        for (int i = 0; i < 9; i++) P(L[i], 0x90, (uintptr_t)arr(0x14220, 1, &as[i]));
        kids(root, L, 9);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 6338.2);
        C[0].seed = 2; commit(ids, 1, 6338.3);                     /* nothing changed: no ANIM again */
        U((uint8_t *)stq_ptr(L[2], 0x90), 0x10, 0); C[0].seed = 3; commit(ids, 1, 6338.4);    /* UIKit's animation removed: UNANIM */
        return 0;
    }
    if (!strcmp(argv[2], "trans")) {   /* CA::Render::TransitionAnimation (FLS1 kind 4): DemoApp's root carries a fade */
        enum { N = 9 };
        uint8_t *root = layer(201, 437, 402, 874), *L[N], *a[N];
        for (int i = 0; i < N; i++) {
            L[i] = layer(60, 118 + 56 * i, 80, 44);
            /* 23F77 allocates 0x90 bytes; obj's 0xc0 keeps the reads past them inside (none go there) */
            a[i] = anim(0x13d50, 0x3d, 0x18, timing(6320.25, 0.25, 0, 0x6), 0, 0x1234 + i);
            U(a[i], 0x60, 0xf1); U(a[i], 0x64, 0); F(a[i], 0x68, 0); F(a[i], 0x6c, 1);
        }
        /* 0 DemoApp's: fade, no subtype, 0 -> 1 */
        /* 1 push from the left, part of the way */
        U(a[1], 0x60, 0x24a); U(a[1], 0x64, 0x110); F(a[1], 0x68, 0.25f); F(a[1], 0x6c, 0.75f);
        U(a[2], 0x60, 0x21b);                                   /* 2 a type this reader does not name (opacity's atom) */
        U(a[3], 0x64, 0x113);                                   /* 3 a subtype it does not name (fromValue) */
        P(a[4], 0x70, (uintptr_t)obj(0x30));                    /* 4 a filter */
        P(a[5], 0x78, (uintptr_t)arr(0x14220, 0, NULL));        /* 5 an array of filters, even an empty one */
        F(a[6], 0x6c, NAN);                                     /* 6 progress NaN */
        F(a[7], 0x68, -0.5f);                                   /* 7 progress below 0 */
        F(a[8], 0x6c, 1.5f);                                    /* 8 progress past 1 */
        for (int i = 0; i < N; i++) P(L[i], 0x90, (uintptr_t)arr(0x14220, 1, &a[i]));
        kids(root, L, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 6338.2);
        return 0;
    }
    if (!strcmp(argv[2], "mesh")) {   /* meshTransform animations UIKit leaves on a screen container (stq_anim_spent) */
        enum { N = 29 };
        uint8_t *root = layer(201, 437, 402, 874), *L[N], *a[N];
        for (int i = 0; i < N; i++) L[i] = layer(201, 437, 402, 874);
        uint8_t *mesh = obj(0x80); P(mesh, 0, vt(0x10ca8));
        const uintptr_t mt = kp2(0x203, 0);
        const uint32_t FIN = 0x200 | 0x18;   /* removed on completion (8) | 0x10, and Core Animation's finished bit */
        for (int i = 0; i < N; i++) {   /* a spring, `from` only, one 0.5 s pass, finished; each row changes one thing */
            if (i == 9 || i == 17 || i == 20) { a[i] = NULL; continue; }   /* rows with their own list entry */
            double begin = i == 1 ? 9.8 : i == 24 ? INFINITY : 1, dur = i == 13 ? 0 : 0.5,
                   rep = i == 5 ? INFINITY : i == 11 ? 1.5 : i == 12 ? 0.5 : i == 27 ? 1e38 : 0;
            uint32_t tb = 6 | (i == 10 ? 1 : 0) | (i == 12 ? 8 : 0);
            a[i] = anim(i == 18 ? 0x13e68 : 0x13bc0, i == 18 ? 5 : 0x35, FIN, timing(begin, dur, rep, tb), mt, 0xeff6dc522c817f76ull);
            P(a[i], 0x70, (uintptr_t)mesh); D(a[i], 0x98, 1); D(a[i], 0xa0, 246.74); D(a[i], 0xa8, 31.4); }
        /* 0 finished, `from` only, the layer has no meshTransform: left out, drawn */
        /* 1 still running at the first commit (described again), finished by the second */
        U(a[1], 0xc, 0x35 | 0x18 << 8);
        /* 2 a `to` */
        P(a[2], 0x78, (uintptr_t)mesh);
        /* 3 the layer has a meshTransform of its own (cleared before the second commit) */
        uint8_t *e3 = ext(L[3]); P(e3, 0x70, (uintptr_t)mesh);
        /* 4 additive */
        U(a[4], 0xc, 0x35 | (FIN | 2) << 8);
        /* 5 repeats forever; 10 autoreverses; 11 repeats 1.5 times; 12 repeats for 0.5 s; 13 lasts 0 s (all finished) */
        /* 6 a key path QuartzCore has whose filter this build does not name (filters.<0x7777>): never left out */
        uint8_t *k6 = obj(16); U(k6, 0, 2); U(k6, 4, 0x100); U(k6, 8, 0x7777); P(a[6], 0x60, (uintptr_t)k6);
        /* 7 finished meshTransform beside an opacity animation that ships */
        uint8_t *op = anim(0x13e68, 5, 0, timing(1, 1, 0, 0), kp2(0x21b, 0), 77); P(op, 0x70, (uintptr_t)v1(0)); P(op, 0x78, (uintptr_t)v1(1));
        /* 8 paused (speed 0) */
        F((uint8_t *)stq_ptr(a[8], 0x28), 0x10, 0);
        /* 14 kept on completion */
        U(a[14], 0xc, 0x35 | 0x210 << 8);
        /* 15 long past its end on the media clock but not finished: its layer's clock is elsewhere (a paused parent) */
        U(a[15], 0xc, 0x35 | 0x18 << 8);
        /* 16 an extension pointer the reader cannot read: tiled as such, never taken for "no meshTransform" */
        static uint8_t *e16; e16 = obj(0x180); P(L[16], 0x88, (uintptr_t)e16 + 1);
        /* 17 an animation object of a kind this reader does not know, ending right where the key path would sit: a read
         * of +0x60 before the type is known lands in ASan's redzone */
        uint8_t *a17 = obj(0x60); P(a17, 0, vt(0x1000)); U(a17, 0xc, 0x3d);
        /* 18 a basic animation, finished: left out too; 19 a longer path that starts with meshTransform */
        uint8_t *k19 = obj(12); U(k19, 0, 2); U(k19, 4, 0x203); U(k19, 8, 0x2f4); P(a[19], 0x60, (uintptr_t)k19);
        /* 20 a list holding a null entry */
        /* 21 a `by`; 22 cumulative; 23 NaN speed; 24 infinite begin; 25 a time offset; 26 no timing; 27 repeat 1e38 */
        P(a[21], 0x80, (uintptr_t)mesh);
        U(a[22], 0xc, 0x35 | (FIN | 4) << 8);
        F((uint8_t *)stq_ptr(a[23], 0x28), 0x10, NAN);
        D((uint8_t *)stq_ptr(a[25], 0x28), 0x30, 0.5);
        free((void *)stq_ptr(a[26], 0x28)); P(a[26], 0x28, 0);
        /* 28 a timing object of another type (not null): tiled */
        P((uint8_t *)stq_ptr(a[28], 0x28), 0, vt(0x1000));
        for (int i = 0; i < N; i++) {
            if (i == 9) continue;   /* 9 gets its own list below */
            uint8_t *two[2] = {i == 17 ? a17 : a[i], op};
            if (i == 20) two[0] = NULL;
            P(L[i], 0x90, (uintptr_t)arr(0x14220, i == 7 ? 2 : 1, two));
        }
        /* 9 UIKit's tab-icon bounce: transform.scale.xy (three atoms: a pointer), two values, ships */
        uint8_t *k9 = obj(16); U(k9, 0, 3); U(k9, 4, 0x2cc); U(k9, 8, 0x26d); U(k9, 12, 0x2f7);
        const double s0[2] = {0.9, 0.9}, s1[2] = {1, 1};
        uint8_t *xy = anim(0x13bc0, 0x35, 0x18, timing(9.9, 0.5, 0, 6), (uintptr_t)k9, 99);
        P(xy, 0x70, (uintptr_t)vec(2, s0)); P(xy, 0x78, (uintptr_t)vec(2, s1)); D(xy, 0x98, 1); D(xy, 0xa0, 246.74); D(xy, 0xa8, 31.4);
        P(L[9], 0x90, (uintptr_t)arr(0x14220, 1, &xy));
        kids(root, L, N);
        C[0] = (ctx){5, 1, root}; C[1] = (ctx){0, 0, NULL};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 10.0);
        U(a[1], 0xc, 0x35 | FIN << 8);   /* Core Animation finishes 1 */
        U(a[15], 0xc, 0x35 | FIN << 8);  /* and 15, which asked for no retry: only its flag word changed (the signature) */
        P(e3, 0x70, 0);                   /* 3's own meshTransform is cleared */
        commit(ids, 1, 10.5);   /* nothing moved, but 1 asked to be looked at again: both are now drawn */
        commit(ids, 1, 10.6);   /* and then the context is left alone (15 never asks again) */
        return 0;
    }
    if (!strcmp(argv[2], "gradtype")) {   /* SEC-3491 F3: a gradient type the tap does not know stays refused; an axial one ships */
        uint8_t *root = layer(201, 437, 402, 874), *k[2];
        for (int i = 0; i < 2; i++) {
            k[i] = layer(60 + 100 * i, 60, 80, 40);
            uint8_t *g = obj(0x90); P(g, 0, vt(0x15698));
            float *vals = (float *)obj(40), *locs = (float *)obj(8);
            for (unsigned j = 0; j < 2; j++) { float c[5] = {j ? 0.f : 1.f, 0, j ? 1.f : 0.f, 1, 0}; memcpy(vals + 5 * j, c, 20); locs[j] = (float)j; }
            g[0x1d] = 2; P(g, 0x20, 2); U(g, 0x28, 5); P(g, 0x30, (uintptr_t)vals); P(g, 0x38, (uintptr_t)locs);
            D(g, 0x48, 0); D(g, 0x50, 0); D(g, 0x58, 1); D(g, 0x60, 1);
            U(g, 0x68, i == 0 ? 0x123 : 0x3a); F(g, 0x6c, 1);   /* 0: not axial (0x3a), radial (0x24b) or conic (0x80) */
            P(ext(k[i]), 0, (uintptr_t)g);
        }
        kids(root, k, 2); C[0] = (ctx){5, 1, root};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        return 0;
    }
    if (!strcmp(argv[2], "radii")) {   /* cornerRadii Vectors: uniform, per corner, elliptical, short, out of range, not a Vector */
        double u[8] = {9, 9, 9, 9, 9, 9, 9, 9}, top[8] = {0, 0, 0, 0, 12, 12, 12, 12}, four[8] = {1, 1, 2, 2, 3, 3, 4, 4},
               el[8] = {0, 0, 0, 0, 12, 6, 12, 12}, bad[8] = {0, 0, 0, 0, 12, 12, 1e6, 1e6}, nan_[8] = {0, 0, 0, 0, NAN, NAN, 1, 1},
               neg[8] = {-1, -1, 0, 0, 0, 0, 0, 0};   /* SEC-3491 F2: the lower bound */
        double *all[7] = {u, top, four, el, bad, nan_, neg};
        uint8_t *root = layer(201, 437, 402, 874), *k[11];
        for (int i = 0; i < 7; i++) { k[i] = layer(20 + 40 * i, 40, 30, 30); P(ext(k[i]), 0x48, (uintptr_t)radii(all[i])); }
        k[7] = layer(20, 100, 30, 30); uint8_t *sh = radii(four); U(sh, 0x10, 4); P(ext(k[7]), 0x48, (uintptr_t)sh);   /* 4 values only */
        k[8] = layer(60, 100, 30, 30); uint8_t *nv = radii(four); P(nv, 0, vt(0x40)); P(ext(k[8]), 0x48, (uintptr_t)nv);   /* not a Vector */
        k[9] = layer(100, 100, 37, 24); U(ext(k[9]), 0xe8, 0x7fe00000u);   /* kCALayerCornerRadiusAutomaticPill */
        k[10] = layer(140, 100, 37, 24); U(ext(k[10]), 0xe8, 0x7fc00000u);   /* any other NaN */
        kids(root, k, 11); C[0] = (ctx){5, 1, root};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        printf("radii per=%llu ellip=%llu\n", (unsigned long long)Q.radii_per, (unsigned long long)Q.radii_ellip);
        return 0;
    }
    if (!strcmp(argv[2], "maskkind")) {   /* the mask's layer becomes a shape layer at the same address: the layer it masks must name the new node */
        uint8_t *root = layer(201, 437, 402, 874), *box = layer(50, 60, 40, 30), *m = layer(20, 15, 40, 30);
        F(m, 0x1c, 1); P(box, 0x78, (uintptr_t)m); uint8_t *one[] = {box}; kids(root, one, 1); C[0] = (ctx){5, 1, root};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5};
        T.snapshot = 1; commit(ids, 1, 1.0);
        uint8_t *sub = obj(0xc0); P(sub, 0, vt(0x1940)); P(ext(m), 0, (uintptr_t)sub);
        C[0].seed = 2; commit(ids, 1, 1.1);
        return 0;
    }
    /* display root; kids: a styled box, uniform radii, non-uniform radii, a masked box, a shadowed box, two images, a host link */
    uint8_t *root = layer(201, 437, 402, 874);
    uint8_t *box = layer(50, 60, 40, 30); D(box, 0x48, 2); D(box, 0x50, 3);
    F(box, 0x10, 0.5f); F(box, 0x14, 0.25f); F(box, 0x18, 0); F(box, 0x1c, 0.5f);   /* premultiplied: drawn straight */
    box[0x24] = 51; box[0x2d] = 1 | 4; box[0x30] = 4; box[0x2c] = 1;
    uint8_t *be = ext(box); F(be, 0xe8, 6); D(be, 0xa8, 0); D(be, 0xb0, 1); D(be, 0xc0, 3);
    uint8_t *tr = obj(0x98); P(tr, 0, vt(0x40)); for (int i = 0; i < 16; i++) D(tr, 0x18 + 8 * i, i % 5 == 0 ? 1 : 0);
    D(tr, 0x18 + 8 * 12, 7); P(be, 0x10, (uintptr_t)tr);
    double u[8] = {62, 62, 62, 62, 62, 62, 62, 62}, nu[8] = {62, 62, 62, 62, 0, 0, 62, 62};
    uint8_t *ur = layer(201, 437, 402, 874); P(ext(ur), 0x48, (uintptr_t)radii(u));
    uint8_t *nr = layer(10, 10, 20, 20); P(ext(nr), 0x48, (uintptr_t)radii(nu));
    uint8_t *mk = layer(100, 100, 50, 50), *mm = layer(25, 25, 50, 50); F(mm, 0x1c, 1); P(mk, 0x78, (uintptr_t)mm);
    uint8_t *sh = layer(300, 300, 10, 10); sh[0x25] = 255; sh[0x32] = 0x40;   /* a shadow and anchor (0, 0), no extension */
    uint8_t bgra[2 * 8 + 8] = {0};   /* 2x2 BGRA, rowbytes 12 (padding) */
    for (int i = 0; i < 24; i++) bgra[i] = (uint8_t)(i * 9 + 1);
    uint8_t *im1o = image(1, 2, 2, 12, bgra), *im1 = layer(30, 30, 2, 2); P(im1, 0x68, (uintptr_t)im1o); im1[0x26] = 2; im1[0x29] = 2 << 4;
    uint8_t a8[3] = {0, 128, 255};
    uint8_t *im2o = image(9, 3, 1, 3, a8); F(im2o, 0x48, 1); F(im2o, 0x4c, 0); F(im2o, 0x50, 0); F(im2o, 0x54, 1);
    uint8_t *im2 = layer(40, 40, 3, 1); P(im2, 0x68, (uintptr_t)im2o); P(im2, 0x68 + 0, (uintptr_t)im2o);
    uint8_t *hl = layer(201, 20, 402, 40); uint8_t *sub = obj(0x40); P(sub, 0, vt(0x2ce0)); U(sub, 0x1c, 9); P(ext(hl), 0, (uintptr_t)sub);
    /* shapes: a filled rectangle path (premultiplied fill), one with a rule, a start and dashes (and the reader's own cache of its stroke), one with no path and a round join, which no viewer draws */
    uint8_t *pth = obj(0x40); P(pth, 0, vt(0x9960)); U(pth, 0x14, 5); U(pth, 0x18, 4);
    double pp[8] = {0, 0, 10, 0, 10, 5, 0, 5}; uint8_t *ppm = obj(64); memcpy(ppm, pp, 64); P(pth, 0x20, (uintptr_t)ppm);
    uint8_t *pc = obj(8); pc[0] = 1; pc[1] = 2; pc[2] = 2; pc[3] = 2; pc[4] = 0; P(pth, 0x28, (uintptr_t)pc);
    uint8_t *s1 = layer(60, 700, 10, 5), *s1s = obj(0xc0); P(s1s, 0, vt(0x1940)); P(s1s, 0x10, (uintptr_t)pth);
    F(s1s, 0x18, 0.25f); F(s1s, 0x24, 0.5f); D(s1s, 0x60, 1); D(s1s, 0x68, 2); D(s1s, 0x70, 10); P(ext(s1), 0, (uintptr_t)s1s);
    uint8_t *s2 = layer(80, 700, 10, 5), *s2s = obj(0xc0); memcpy(s2s, s1s, 0xc0); P(s2s, 0x90, (uintptr_t)s1s); P(s2s, 0x98, (uintptr_t)pth); D(s2s, 0xa0, 2); s2s[0x88] = 1; D(s2s, 0x58, 0.25); D(s2s, 0x78, 3); { const double d2[] = {4, 1.5}; P(s2s, 0x80, (uintptr_t)vec(2, d2)); } P(ext(s2), 0, (uintptr_t)s2s);
    uint8_t *s3 = layer(100, 700, 10, 5), *s3s = obj(0xc0); memcpy(s3s, s1s, 0xc0); P(s3s, 0x10, 0); s3s[0x89] = 1; s3s[0x88] = 1; P(ext(s3), 0, (uintptr_t)s3s);
    /* the same RGBA image under contentsSwizzle AAAA: its alpha as A8 coverage */
    uint8_t *im3 = layer(30, 60, 2, 2); P(im3, 0x68, (uintptr_t)im1o); uint8_t *e3 = ext(im3); F(e3, 0x130, 2); e3[0x15c] = 1;
    uint8_t *ks[] = {box, ur, nr, mk, sh, im1, im2, hl, s1, s2, s3, im3}; kids(root, ks, 12);
    C[0] = (ctx){5, 1, root};
    C[1] = (ctx){9, 1, layer(201, 20, 402, 40)};
    printf("check %d\n", stq_check(&Q, 5, 402, 874));
    uint32_t ids[] = {5};
    T.snapshot = 1; commit(ids, 1, 1.0);
    commit(ids, 1, 1.016);                       /* both seeds unchanged: nothing walked, no message */
    C[0].seed = 2; box[0x24] = 255; commit(ids, 1, 1.033);   /* one opacity; the image is not sent again */
    return 0;
}
'''


@unittest.skipUnless(CC, 'no C compiler')
class SceneTapReader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='scene-tap-qc-')
        src = os.path.join(cls.tmp, 'driver.c')
        Path(src).write_text(DRIVER)
        cls.exe = os.path.join(cls.tmp, 'driver')
        subprocess.run([CC, '-std=c11', '-D_GNU_SOURCE', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                        '-Wno-missing-field-initializers', '-fsanitize=address,undefined', '-I', str(HDR.parent), src, '-o', cls.exe],
                       check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_driver(self, scenario, pixels=True, args=()):
        """(messages, the driver's output lines). pixels=False keeps a RAWIMAGE's byte count in place of its bytes: the churn and
        starve streams carry ~200 MB of images that those tests only count by name"""
        path = os.path.join(self.tmp, scenario + '.bin')
        p = subprocess.run([self.exe, path, scenario, *args], capture_output=True, text=True, check=True)
        # churn12 writes ~200 MB: one output at a time stays inside pr_check's 1 GB scratch, and it is read one frame at a time
        # (the whole file, its frames and their images at once held 640 MB of the check's 3 GB, #3274)
        m = []
        with open(path, 'rb') as f:
            os.unlink(path)
            while head := f.read(4):
                n = struct.unpack('>I', head)[0]
                body = f.read(n)
                self.assertEqual(len(body), n, 'a frame cut short')
                m += [x[:5] + (len(x[5]),) if x[0] == 'RAWIMAGE' and not pixels else x for x in messages([head + body])]
        return m, p.stdout.split('\n')

    def test_a_padded_backing_store_sends_only_its_valid_part(self):
        """a backing store rounded up past its layer sends the part Core Animation draws (the padding was drawn black on an opaque
        label); padding as wide as the image, or one without the flag, leaves the image whole"""
        m, out = self.run_driver('padded')
        self.assertEqual(out[0], 'check 1')
        imgs = {x[5][0]: (x[3], x[4], x[5]) for x in m if x[0] == 'RAWIMAGE'}
        self.assertEqual(imgs[1], (5, 3, bytes(r * 8 + k + 1 for r in range(3) for k in range(5))))
        self.assertEqual(imgs[65][:2], (8, 4))
        self.assertEqual(imgs[129][:2], (8, 4))
        self.assertEqual(imgs[193][:2], (8, 4))
        self.assertEqual(len(imgs), 4)

    def test_commit_seed_moves_before_the_changed_seed(self):
        """#3372: did_commit writes the commit seed under the context's lock and the changed seed moves after the unlock, so a
        context whose commit seed moved is walked though its changed seed did not; stq_moved counts only the contexts the last
        commit reached, and stq_settle walks at most STQ_SETTLE_WALKS times, even for a context that moves on every walk"""
        m, out = self.run_driver('cseed')
        self.assertEqual(out[:9], ['check 1', 'commit 1 skipped=0', 'moved 0', 'commit 1 skipped=1', 'moved 1',
                                   'commit 1 skipped=1', 'moved 1', 'commit 0 skipped=1', 'moved 0'])
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        props = [{op[1]: op[2] for op in c[4] if op[0] == 'PROPS'} for c in commits]
        self.assertIn((300, 437), [p[1] for p in props[2].values()])          # the position the commit seed brought
        self.assertEqual(out[9:], ['settle 0', 'commit 1 skipped=1', 'settle 1', 'commit 0 skipped=1', 'commit 0 skipped=1',
                                   'settle 2 walks 2 moved 1', 'settle 0', ''])

    def test_commit_seed_lock_window_gone_context_and_refs(self):
        """SEC-3376: the commit seed stored is the one read under the lock; a reached context that is gone is not read; every
        byId ref is released"""
        _m, out = self.run_driver('cseed2')
        self.assertEqual(out, ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0', 'moved 0', 'moved 0', 'refs 0', ''])

    def test_settle_counts_only_contexts_the_last_commit_reached(self):
        """SEC-3376 F4: a context the commit lists but cannot look up stays in the scene and is not reached; its seeds moving
        does not make the render walk again"""
        _m, out = self.run_driver('reached')
        self.assertEqual(out[0], 'check 1')
        self.assertEqual(out[-2:], ['moved 0', ''])

    def test_a_context_that_moved_while_the_render_drew_is_walked_once_after_it(self):
        """item I part 2: after the render, a context that moved since the walk next to it is walked once more (never twice,
        whatever moves), no render is left open, and the reader off walks nothing. Its commit says the render's media, never
        before the stream's last commit, and the walk's own moment when the render's is not known or past STQ_MEDIA_MOST
        no commit's media goes back (F1); it is made only with time left before the frame's deadline (F4)"""
        m, out = self.run_driver('after')
        self.assertEqual(out, ['check 1', 'commit 1 skipped=0', 'after 0', 'commit 1 skipped=0', 'after 1 rnd 0 moved 0 at 0',
                               'commit 1 skipped=0', 'after 1', 'commit 1 skipped=0', 'after 1',
                               'commit 0 skipped=0', 'after 1 walks 1',   # nothing new: no commit
                               'media 2.5 2.4 0 0 0 0 0', 'commit-media 5 4.5 4', 'time 1 0 1 0 0', 'after 0', ''])
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        self.assertEqual([c[2] for c in commits], [1.0, 1.017, 1.017, 2.003])   # the walk's, the render's, clamped, its own (the third walk)
        props = [{op[1]: op[2] for op in c[4] if op[0] == 'PROPS'} for c in commits]
        self.assertEqual([[p[1] for p in c.values()] for c in props[1:]], [[(320, 437)], [(330, 437)], [(340, 437)]])

    def test_displayhost_stamps_the_after_walk_through_the_header(self):
        """SEC-3469 F2: which media each message says is the header's choice; DisplayHost passes the render's media in and
        stamps its commits through stq_commit_media, HELLO and CLOCK with the moment read beside their mono_ns"""
        src = (HDR.parent / 'genuine_ca_output.m').read_text()
        for line in ('double now_media = CACurrentMediaTime(), media = stq_commit_media(cvst.media_at, now_media, cvst.t.media);',
                     'stq_after_render(&cvst.q,&cvst.media_at,cvclk.on?cvclk.media:0,cvst.t.media,cvst_settle_walk,',
                     'st_msg_hello(&m, w, h, scale, now_media, now, 0, NULL);', 'st_msg_clock(&m, now_media, now, rate, 0);',
                     'int rc = stq_commit(&cvst.q, &cvst.t, ids, n, owned, media, &cvst.out);',
                     'if(!stq_after_time(nowNS(),deadline,cvst.walkNS,cvst.walks))',
                     'memset(cvst.settle, 0, sizeof cvst.settle); memset(cvst.after, 0, sizeof cvst.after);'):
            with self.subTest(line=line):
                self.assertEqual(src.count(line), 1)
        self.assertEqual(len(re.findall(r'CACurrentMediaTime\(\)', src.split('static void cvst_tick', 1)[1].split('\n}\n', 1)[0])), 1)

    def test_the_walk_after_the_render_shares_the_render_s_budget(self):
        """the walk after the render is made only if what the render's walks spent fits once more: ~50k visits leave room
        for it in 120k, ~100k do not"""
        _m, out = self.run_driver('afterbudget')
        self.assertEqual(out[0], 'check 1')
        after = [x for x in out if x.startswith('after ')]
        self.assertEqual(len(after), 2)
        first, second = (x.split() for x in after)
        self.assertEqual(first[1], '1')
        self.assertEqual(second[1], '0')

    def test_a_render_s_walks_share_one_budget(self):
        """SEC-3376 F3: the walk next to the render and its settle walks share one visit budget: a context that moves on every
        walk gets a settle walk only while what the last walk spent still fits, so the render's walks stay within one walk's
        caps; outside a render the settle is as before"""
        _m, out = self.run_driver('rbudget')
        lines = [x for x in out if x.startswith('settle')]
        k, spent, moved = (int(x) for x in lines[0].split()[1::2])
        self.assertEqual((k, moved), (1, 1))                   # one settle walk, then the budget, not the seeds, stopped it
        self.assertLessEqual(spent, 120000)
        self.assertGreater(spent, 90000)
        k, spent = (int(x) for x in lines[1].split()[1::2])
        self.assertEqual(k, 0)                                  # ~100k spent by the render's first walk: no second fits
        self.assertLessEqual(spent, 120000)
        self.assertEqual(lines[2], 'settle 2')
        self.assertTrue(all(not x.startswith('commit -') for x in out))

    def test_a_render_s_walks_share_one_digest_budget(self):
        """SEC-3376 F3: a settle walk starts from the pixels the render's walks already digested: a picture that would take the
        render past STQ_DIGEST_BUDGET waits for a later walk"""
        _m, out = self.run_driver('rdigest', pixels=False)
        self.assertEqual([x for x in out if x.startswith('settle')], ['settle 1 digested 0'])

    # ---- glass B: portal and match-animation sources through Core Animation's resource table ----
    def gb(self, scenario):
        """(messages, output lines, the resolver's counters)"""
        m, out = self.run_driver(scenario, pixels=False)
        st = [x for x in out if x.startswith('res ')][-1].split()
        return m, out, dict(zip(st[0::2], map(int, st[1::2])))

    @staticmethod
    def gb_commits(m):
        return [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]

    def test_glassb_hash_is_core_animations(self):
        """C4: the tap's bucket index is ResourceTable's. The lab's triples are render ids, which C22 keeps out of this public
        repo, so this checks the tap's C against the probe's arithmetic (wang below), which matched Core Animation's own index on
        600 of 600 (id, mask, index) triples on lab 5 (Wikipedia and Ice Cubes, masks 15 to 127), on 65 pointer-shaped ids"""
        def wang(i, mask):
            M = (1 << 64) - 1
            x = (i ^ (1 << 63)) + (M ^ ((i << 32) & M)) & M
            x ^= x >> 22; x = (x + (M ^ ((x << 13) & M))) & M; x ^= x >> 8; x = (x + (x << 3)) & M
            x ^= x >> 15; x = (x + (M ^ ((x << 27) & M))) & M
            return ((x >> 31) ^ x) & 0xffffffff & mask
        src = HDR.parent / 'scene_tap_qc.h'
        drv = os.path.join(self.tmp, 'hash.c')
        ids = [0x7f3a5c91e2b0 + 0x1d0 * k for k in range(60)] + [0x100000000 * k + 0x40 for k in range(1, 6)]
        with open(drv, 'w') as f:
            f.write('#include <stdio.h>\n#include "scene_tap_qc.h"\nint main(void) {\n')
            for i in ids:
                f.write('printf("%%u\\n", stq_res_hash(%#xull));\n' % i)
            f.write('return 0; }\n')
        exe = os.path.join(self.tmp, 'hash')
        subprocess.run([CC, '-std=c11', '-D_GNU_SOURCE', '-O1', '-I', str(src.parent), drv, '-o', exe], check=True)
        got = [int(x) for x in subprocess.run([exe], capture_output=True, text=True, check=True).stdout.split()]
        for mask in (15, 31, 63, 127, 1023):
            self.assertEqual([g & mask for g in got], [wang(i, mask) for i in ids])

    @staticmethod
    def gb_words(commit, node):
        """what one commit says of a node's groups, in its order"""
        return [op[2] for op in commit[4] if op[0] == 'PROPS' and op[1] == node]

    def test_glassb_a_portals_source_later_in_the_walk_ships_in_the_same_commit(self):
        """C9, C10: the source is resolved after the context's walk, before its unlock, against the layers that walk visited in
        that context. The portal names it in the same commit, after the source's own node, and the cut 'portal' is taken back:
        no commit leaves a viewer with a portal that has no source"""
        m, out, st = self.gb('gbportal')
        c = self.gb_commits(m)
        ops = c[0][4]
        portal = [op[1] for op in ops if op[0] == 'NODE' and op[2] == 7][0]
        src = [op[2] for op in ops if op[0] == 'KIDS' and portal in op[2]][0][1]
        first, last = self.gb_words(c[0], portal)
        self.assertEqual((first[27], first[24]), ({'source': 0, 'flags': 7}, ('portal',)))
        self.assertEqual(last, {24: (), 27: {'source': src, 'flags': 7}})   # these two groups and no other
        at = {op[0:2]: i for i, op in enumerate(ops) if op[0] in ('NODE', 'PROPS')}   # the last place of each
        self.assertLess(at['NODE', src], at['PROPS', portal])
        self.assertEqual(len(c), 2)   # the second and third walk: nothing moved, nothing sent
        self.assertEqual(self.gb_words(c[1], portal), [{27: {'source': src, 'flags': 1 | 32}}])   # flags alone: with hidesSourceLayer the ninth bit travels
        self.assertEqual((st['hit'], st['miss'], st['moved'], st['locks']), (2, 0, 1, 1))

    def test_glassb_a_portal_cut_for_another_reason_too_names_its_source_at_once(self):
        """the other reason's text is not kept, so only the source goes into the same commit; the node is described again, which takes
        the reason 'portal' back and leaves the other one"""
        m, out, st = self.gb('gbalso')
        c = self.gb_commits(m)
        portal = [op[1] for op in c[0][4] if op[0] == 'NODE' and op[2] == 7][0]
        words = [self.gb_words(x, portal) for x in c]
        src = [op[2] for op in c[0][4] if op[0] == 'KIDS' and portal in op[2]][0][1]
        self.assertEqual((words[0][0][27]['source'], words[0][0][24]), (0, ('anim-value', 'portal')))
        self.assertEqual(words[0][1:], [{27: {'source': src, 'flags': words[0][0][27]['flags']}}])   # the source and nothing else
        self.assertEqual(words[1], [{24: ('anim-value',)}])   # the next commit: nothing about the source

    def test_glassb_no_address_or_render_id_leaves_in_the_stream(self):
        """C19: the scene laid out at known addresses: no layer, Handle, table, node, context or portal address, render id or
        key appears in the stream, whole, as its low 48 or its low 32 bits, in either byte order"""
        def leb(v):
            out = bytearray()
            while True:
                b, v = v & 0x7f, v >> 7
                out.append(b | (0x80 if v else 0))
                if not v:
                    return bytes(out)
        for scen in ('gbportal', 'gbmatch', 'gbflags'):   # SEC-3386: refused portals too; SEC-3381 F2: the match animation's fields too, and varints (FLS1's vu)
            path = os.path.join(self.tmp, 'gb19.bin')
            p = subprocess.run([self.exe, path, scen, 'arena'], capture_output=True, text=True, check=True)
            data = Path(path).read_bytes(); os.unlink(path)
            addrs = [int(x.split()[1], 16) for x in p.stdout.split('\n') if x.startswith('addr ')]
            self.assertEqual(len(addrs), 22 if scen == 'gbflags' else 10)
            self.assertGreater(len(data), 100)
            self.assertTrue(addrs[0] >> 32, 'the arena is above 4 GB')
            for a in addrs:
                for n in (8, 6, 4):
                    v = a & ((1 << 8 * n) - 1)
                    for order in ('little', 'big'):
                        self.assertNotIn(v.to_bytes(n, order), data, '%s %#x (%d bytes, %s)' % (scen, a, n, order))
                    self.assertNotIn(leb(v), data, '%s %#x (%d bytes, varint)' % (scen, a, n))

    def test_glassb_the_table_is_read_only_inside_the_walks_lock(self):
        """C9, C12: the driver poisons the context's table header and buckets whenever its lock is not held; the same portal
        scene still resolves (a read after the unlock, or after the release, is an ASan error)"""
        path = os.path.join(self.tmp, 'gblock.bin')
        p = subprocess.run([self.exe, path, 'gbportal', 'poison'], capture_output=True, text=True)
        os.unlink(path)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        st = [x for x in p.stdout.split('\n') if x.startswith('res ')][-1].split()
        st = dict(zip(st[0::2], map(int, st[1::2])))
        self.assertEqual((st['hit'], st['miss'], st['locks']), (2, 0, 1))

    def test_glassb_portal_flags_are_read_only_inside_the_walks_lock(self):
        """SEC-3386: the portal objects (flags word, opacity scale) are poisoned with the table outside the lock; the refused
        portals are still counted by reason. Poisoned under the lock too, the same run fails (the poison is real)"""
        path = os.path.join(self.tmp, 'gbflock.bin')
        p = subprocess.run([self.exe, path, 'gbflags', 'poison'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        st = [x for x in p.stdout.split('\n') if x.startswith('res ')][-1].split()
        st = dict(zip(st[0::2], map(int, st[1::2])))
        self.assertEqual((st['flags'], st['hit'], st['locks']), (6, 2, 1))
        self.assertEqual([st['fw%d' % i] for i in range(6)], [1, 1, 1, 1, 1, 1])
        q = subprocess.run([self.exe, path, 'gbflags', 'poisonall'], capture_output=True, text=True)
        os.unlink(path)
        self.assertNotEqual(q.returncode, 0)
        self.assertIn('use-after-poison', q.stderr)

    def test_glassb_flags_fls1_cannot_carry_are_cut(self):
        """C20: matchesPosition (bit 2) and allowsBackdropGroups (bit 4) travel as FLS1 flags 8 and 16, with their source;
        a portal with any other flag FLS1 does not name, or at an opacity scale under 255, is cut 'portal' with no source,
        and its table is not read"""
        m, out, st = self.gb('gbflags')
        c = self.gb_commits(m)
        portals = [op[1] for op in c[0][4] if op[0] == 'NODE' and op[2] == 7]
        self.assertEqual(len(portals), 8)   # bit 2; opacity 128; bit 4; bit 5; bit 6; bit 7; bit 8; bit 9
        self.assertEqual([self.gb_words(c[0], p)[0][27]['source'] for p in portals], [0] * 8)   # the source comes later in the walk (C9)
        self.assertEqual([len(self.gb_words(c[0], p)) for p in portals], [2, 1, 2, 1, 1, 1, 1, 1])   # the two that travel name it
        last = {}
        for commit in c:
            last.update({op[1]: op[2] for op in commit[4] if op[0] == 'PROPS'})
        src = last[portals[0]][27]['source']
        self.assertNotEqual(src, 0)
        self.assertEqual([last[p][27] for p in portals],
                         [{'source': src, 'flags': 8}, {'source': 0, 'flags': 0}, {'source': src, 'flags': 16}]
                         + [{'source': 0, 'flags': 0}] * 5)
        for p in (portals[0], portals[2]):
            self.assertNotIn('portal', last[p].get(24, ()))
        for p in portals[1:2] + portals[3:]:
            self.assertIn('portal', last[p][24])
        self.assertEqual((st['flags'], st['hit'], st['miss']), (6, 2, 0))   # the two that travel
        # each refusal counted by reason (bits 5, 6, 7, 8, 9 and up, opacity scale), each its portal's sole reason: crossDisplay
        # (bit 5) is refused on its own
        self.assertEqual([st['fw%d' % i] for i in range(6)], [1, 1, 1, 1, 1, 1])
        self.assertEqual([st['fs%d' % i] for i in range(6)], [1, 1, 1, 1, 1, 1])
        self.assertIn('portal', last[portals[3]][24])

    def test_glassb_a_resolved_portal_that_turns_refused_ships_no_source(self):
        """SEC-3393 FU2: the portal resolves at hidesSource | matchesOpacity | matchesTransform and ships its source; then the app
        adds crossDisplay (bit 5) and nothing else changes: the node is described again with source 0 and cut 'portal', though
        its node still holds the source it resolved"""
        m, out, st = self.gb('gbflip')
        c = self.gb_commits(m)
        portal = [op[1] for op in c[0][4] if op[0] == 'NODE' and op[2] == 7][0]
        props = [{op[1]: op[2] for op in x[4] if op[0] == 'PROPS'} for x in c]
        src = props[0][portal][27]['source']
        self.assertNotEqual(src, 0)
        self.assertEqual(len(c), 2)
        self.assertEqual(props[1][portal][27], {'source': 0, 'flags': 7})
        self.assertIn('portal', props[1][portal][24])
        self.assertEqual((st['flags'], st['fw0'], st['fs0']), (1, 1, 1))

    def test_glassb_off_cuts_portals_and_match_animations_as_before(self):
        """the resolver off (FROSTLINE_SCENE_RESOLVER=0): a portal is a plain layer cut 'portal'; nothing is looked up"""
        m, out, st = self.gb('gboff')
        c = self.gb_commits(m)
        self.assertNotIn(7, [op[2] for op in c[0][4] if op[0] == 'NODE'])
        cuts = [op[2][24] for op in c[0][4] if op[0] == 'PROPS' and 24 in op[2]]
        self.assertIn(('portal',), cuts)
        self.assertIn(('anim-kind',), cuts)
        self.assertNotIn('ANIM', [op[0] for op in c[0][4]])
        self.assertEqual((st['res'], st['hit'], st['miss']), (0, 0, 0))

    def test_glassb_nothing_from_the_table_is_read_after_it_is_freed(self):
        """C12: the table's node and Handle are freed (ASan poisons them) after the commits that used them; the next walks
        read the emptied table only, miss, and the portal goes back to 'portal' with no source"""
        m, out, st = self.gb('gbgone')
        c = self.gb_commits(m)
        portal = [op[1] for op in c[0][4] if op[0] == 'NODE' and op[2] == 7][0]
        last = {op[1]: op[2] for op in c[-1][4] if op[0] == 'PROPS'}
        self.assertEqual(last[portal][27]['source'], 0)
        self.assertIn('portal', last[portal][24])
        self.assertEqual((st['hit'], st['miss'], st['moved']), (1, 2, 2))

    def test_glassb_bad_headers_turn_the_resolver_off_not_the_tap(self):
        """C5, C23: count 0, count 3, count 1 << 21, mask not count - 1, log2 not the count's, buckets at 0x10, buckets 4-aligned:
        each is refused before any bucket is read (ASan), turns the resolver off for the lease, and the tap goes on committing"""
        m, out = self.run_driver('gbbad', pixels=False)
        self.assertEqual([x for x in out if x.startswith('bad ')], ['bad %d res -1 lookups 0 bad 1 hit 0 off 2' % k for k in range(7)])
        self.assertIn('nopin res -1 off 1', out)
        self.assertEqual([x for x in out if x.startswith('commit')], ['commit 1 skipped=0'] * 14)

    def test_glassb_chains_stop_at_64_nodes(self):
        """C6: a node that links to itself stops at 64; a 65-node chain with the key in the 65th is a miss; a `next` of 0x10 is a
        miss with no read; nodes are 0x18 bytes, so a read of +0x18 is an ASan error"""
        m, out, st = self.gb('gbchain')
        self.assertIn('buckets 1', out)
        self.assertIn('nodes 129', out)
        self.assertEqual((st['hit'], st['miss']), (0, 3))

    def test_glassb_only_a_live_handle_is_followed(self):
        """C7: another class (a 0x18-byte object whose +0xc is 0x16), a Handle with refcount 0 and a Handle whose type byte is
        not 0x16 are misses; a live Handle is the one hit"""
        m, out, st = self.gb('gbhandle')
        self.assertEqual((st['hit'], st['miss']), (1, 3))

    def test_glassb_other_contexts_are_never_looked_up_or_locked(self):
        """C10, C14, C15: a Handle naming a layer visited in another context is a miss; a source in another context (walked, or
        unknown) is a miss and byId is never called for it; each context's own sources resolve under its own lock, one at a time"""
        m, out, st = self.gb('gbctx')
        self.assertIn('byid11 0', out)
        self.assertEqual((st['byid9'], st['locks'], st['xctx'], st['hit'], st['miss']), (2, 1, 2, 1, 1))

    def test_glassb_a_matches_position_source_is_resolved_as_any_other(self):
        """bits 2 and 4 now travel: the same two contexts with every portal at matchesPosition | allowsBackdropGroups look up,
        lock, refuse and resolve exactly what the plain portals do (another context's source is still a miss, byId 11 is never
        called), and the stream differs only in the flags, 8 | 16"""
        streams = {}
        for scen in ('gbctx', 'gbctxpos'):
            m, out, st = self.gb(scen)
            self.assertIn('byid11 0', out)
            self.assertEqual((st['byid9'], st['locks'], st['xctx'], st['hit'], st['miss'], st['flags']), (2, 1, 2, 1, 1, 0))
            streams[scen] = [(i, op[1], op[2][27]) for i, commit in enumerate(self.gb_commits(m)) for op in commit[4]
                             if op[0] == 'PROPS' and 27 in op[2]]
        plain, pos = streams['gbctx'], streams['gbctxpos']
        self.assertEqual(len(plain), len(pos))
        self.assertTrue(any(g['source'] for _, _, g in pos))
        self.assertTrue(any(not g['source'] for _, _, g in pos))
        self.assertEqual([(i, n, g['source']) for i, n, g in plain], [(i, n, g['source']) for i, n, g in pos])
        self.assertEqual({g['flags'] for _, _, g in plain}, {0})
        self.assertEqual({g['flags'] for _, _, g in pos}, {8 | 16})

    def test_glassb_a_source_that_is_the_node_or_its_ancestor_is_refused(self):
        """C13: a portal sourcing itself and one sourcing its own parent"""
        m, out, st = self.gb('gbcycle')
        self.assertEqual((st['cycle'], st['hit']), (2, 0))

    def test_glassb_caps_per_commit(self):
        """C21: 600 sources in ctx 5 (512 queued) and 300 in ctx 9 in one commit: 512 lookups in all; chains of 64 nodes: 8,192
        nodes read; the rest are misses, counted"""
        m, out, st = self.gb('gbcaps')
        self.assertEqual([x for x in out if x.startswith('lookups')], ['lookups 512 nodes 688', 'lookups 512 nodes 8192'])
        self.assertEqual(st['cap'], 88 + 300 + 88 + 384)

    def test_glassb_match_animations_carry_their_resolved_source(self):
        """C8: a match-move (0x90 bytes) and a match-property (0x88) animation pass their class's vtable before +0x68 and +0x70
        are read; they ship as FLS1 kinds 6 and 5 with source 0 until resolved, then the source node; points and flags mapped"""
        m, out, st = self.gb('gbmatch')
        c = self.gb_commits(m)
        an = [[op[3] for op in x[4] if op[0] == 'ANIM'] for x in c]
        src = [op[2] for op in c[0][4] if op[0] == 'KIDS' and len(op[2]) == 2][0][1]
        mv = [a for a in an[0] if a['kind'] == 6][0]
        self.assertEqual((mv['source'], mv['source_ctx'], mv['points'], mv['move_flags'], mv['kp']), (0, 5, ((0.5, 0.25),), 1 | 2 | 16, ''))
        pr = [a for a in an[0] if a['kind'] == 5][0]
        self.assertEqual((pr['source'], pr['source_ctx'], pr['keys']), (0, 5, ('position',)))
        self.assertEqual(sorted(a['source'] for a in an[1] if a['kind'] in (5, 6)), [src, src])
        self.assertEqual([a['kind'] for a in an[0]].count(0), 1)   # the basic animation beside them ships, and is never a source
        self.assertEqual((st['hit'], st['moved'], st['xctx']), (4, 2, 0))

    def test_glassb_a_corner_curve_match_ships(self):
        """glass C: the SDF elements of Liquid Glass match their source's hidden, bounds, cornerCurve, cornerRadii, cornerRadius
        and meshTransform (MEASURED lab 7, all four apps); cornerCurve (0xa2) and meshTransform (0x203) now ship by name, so the
        element's match-move (its placement) ships beside them"""
        for variant, key in (('gbmatchcc', 'cornerCurve'), ('gbmatchmt', 'meshTransform')):
            m, out, st = self.gb(variant)
            an = [op[3] for op in self.gb_commits(m)[0][4] if op[0] == 'ANIM']
            self.assertEqual([a['keys'] for a in an if a['kind'] == 5], [(key,)], variant)
            self.assertEqual(sorted(a['kind'] for a in an), [0, 5, 6], variant)

    def test_glassb_match_move_points_are_checked(self):
        """C8, C20, SEC-3381 F5.3: points odd in count, past 64 pairs, not finite, not a Vector, or finite but past STQ_POINT_MAX
        (2e6, -1e7, the next double past 1e6: checked as the f64s before the f32 cast): the node is cut 'anim-value', nothing
        looked up. +-1e6 travels"""
        m, out, st = self.gb('gbpoints')
        c = self.gb_commits(m)
        self.assertEqual([op[2][24] for op in c[0][4] if op[0] == 'PROPS' and 24 in op[2]], [('anim-value',)] * 7)
        an = [op[3] for op in c[0][4] if op[0] == 'ANIM']
        self.assertEqual([a['points'] for a in an], [((1e6, -1e6),)])
        self.assertEqual((st['hit'], st['miss']), (1, 0))

    def test_glassb_a_source_refused_a_node_is_a_miss(self):
        """SEC-3381 F3: the source is visited in the slot another layer's node held last commit, but refused a node (the cap):
        a miss, and the portal's source goes back to 0, never the stale node"""
        m, out, st = self.gb('gbidcap')
        rs = [dict(zip(x.split()[0::2], map(int, x.split()[1::2]))) for x in out if x.startswith('res ')]
        self.assertEqual((rs[0]['hit'], rs[0]['moved']), (1, 1))
        self.assertEqual((rs[1]['hit'], rs[1]['miss'], rs[1]['moved']), (1, 1, 2))

    def test_glassb_says_why_the_resolver_is_off(self):
        """the resolver-off log line names its cause: 1 a pin is missing (stq_init), 2 a table header failed (C23)"""
        _m, _out, st = self.gb('gbportal')
        self.assertEqual((st['res'], st['off']), (1, 0))
        out = self.run_driver('gbbad', pixels=False)[1]
        self.assertTrue(all(x.endswith(' off 2') for x in out if x.startswith('bad ')))
        self.assertIn('nopin res -1 off 1', out)

    def test_glassb_the_visited_map_is_probed_64_times_at_most(self):
        """C10: 70 visited layers in one probe chain: a source 70th in it is a miss, one first in it is a hit"""
        m, out, st = self.gb('gbprobe')
        self.assertEqual((st['hit'], st['miss']), (1, 1))

    def test_an_iOS_without_numbers_of_its_own_has_no_feed(self):
        """iOS 27.2's root passes the check of the root, and was then read with 26.5's numbers: a page got the clock for the whole screen"""
        known, other = '8be360dff68a37c799eeddaf3da9a99f', '67ded336d4103abe88226985e6c5d9cd'
        words = ', '.join('{%s}' % ', '.join('0x' + u[i:i + 2] for i in range(0, 32, 2)) for u in (known, other))
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d, 't.c'), Path(d, 't')
            src.write_text('#include <stdio.h>\n#include "scene_tap_qc.h"\nint main(void) { static const uint8_t u[2][16] = {%s};\n'
                           'printf("%%d %%d %%d", stq_pins_for(u[0]) == &stq_pins_23F77, !stq_pins_for(u[1]), !stq_pins_for(NULL)); return 0; }\n' % words)
            subprocess.run([CC, '-std=gnu11', '-w', '-I', str(HDR.parent), str(src), '-lm', '-o', str(exe)], check=True)
            self.assertEqual(subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout, '1 1 1')
        host = (HDR.parent / 'genuine_ca_output.m').read_text()
        start = host[host.index('if (!cvst.init) {'):host.index('if (stq_check(&cvst.q, owned, w, h) != 1)')]
        self.assertIn('stq_pins_for(fl_anchor_image_uuid(', start)
        self.assertNotIn('stq_pins_23F77', start)

    def test_refuses_a_root_that_is_not_the_display(self):
        _m, out = self.run_driver('refuse')
        self.assertEqual(out[:2], ['check -1', 'commit -1'])

    def test_limits(self):
        m, out = self.run_driver('limits')
        self.assertEqual(out[:5], ['check 1', 'commit 1 skipped=0', 'visits 67 scratch 16', 'commit 1 skipped=0', ''])
        snap, nxt = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        self.assertEqual(set(ctx), {5})                                    # the invisible host link is not followed
        chain, big, later, hid, hl, sh = kids[ctx[5]]
        self.assertEqual(len(kids[chain]), 1)                              # a layer listed twice is one child, walked once
        self.assertEqual(props[big][24], ('contents',))
        self.assertEqual(props[later][24], ('contents',))
        self.assertEqual(props[sh][24], ('path',))
        self.assertNotIn(13, props[hid])
        self.assertNotIn(22, props[hl])
        # nothing reached the ring before the second commit, and no commit names a hash it did not send
        raws = [x for x in m if x[0] == 'RAWIMAGE']
        self.assertEqual(len(raws), 1)
        self.assertLess(m.index(raws[0]), m.index(nxt))
        named = {g[13]['hash'] for msg in (snap, nxt) for op in msg[4] if op[0] == 'PROPS' for g in [op[2]] if g.get(13)}
        self.assertEqual(named, {raws[0][1]})
        self.assertEqual([op for op in nxt[4] if op[0] == 'PROPS' and op[1] == later][0][2][13]['hash'], raws[0][1])

    def test_failed_image_write_keeps_the_commit_a_delta(self):
        m, out = self.run_driver('latch')
        self.assertEqual(out[:4], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0', 'commit 1 skipped=0'])
        tags = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        self.assertEqual([x[0] for x in tags], ['SNAPSHOT', 'COMMIT', 'SNAPSHOT'])
        self.assertNotIn(13, {g for op in tags[1][4] if op[0] == 'PROPS' for g in op[2]})   # the unsent image is not named
        raws = {x[1] for x in m if x[0] == 'RAWIMAGE'}
        named = {op[2][13]['hash'] for x in tags for op in x[4] if op[0] == 'PROPS' and op[2].get(13)}
        self.assertEqual(named, raws)
        self.assertEqual(len(raws), 2)

    def test_forced_snapshot_at_half_the_id_cap_has_its_paths(self):
        m, out = self.run_driver('halfcap')
        self.assertEqual(out[:4], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0', 'next 5'])
        a, b = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        self.assertEqual((a[0], b[0]), ('SNAPSHOT', 'SNAPSHOT'))
        pa = [op for op in a[4] if op[0] == 'PATH']
        self.assertEqual(len(pa), 3)
        self.assertEqual([op for op in b[4] if op[0] == 'PATH'], pa)

    def test_changing_images_never_starve(self):
        m, out = self.run_driver('starve', pixels=False)
        self.assertEqual(out[0], 'check 1')
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        named = [{op[1] for op in x[4] if op[0] == 'PROPS' and op[2].get(13)} for x in commits]
        self.assertEqual(len(commits), 9)
        self.assertTrue(all(len(n) <= 3 for n in named))   # the per-commit budget still holds (3 of 5.5 MiB in 20 MiB)
        ids = set().union(*named)
        self.assertEqual(len(ids), 7)
        for i in ids:   # every image goes out at least once in every 3 commits
            gaps = [k for k in range(len(named)) if i in named[k]]
            self.assertLessEqual(max(b - a for a, b in zip([-1] + gaps, gaps + [len(named)])), 3, (i, gaps))

    def test_images_wait_for_the_readers_place_in_the_ring(self):
        """rows with more images than the ring holds: two commits' images ran over what the reader had not read, it asked for
        everything, and the walk began again at the first row, for ever. With the reader's place no byte is written over
        unread ones, each image goes out once, and every tick has its commit (the list's own movement)"""
        _m, out = self.run_driver('slowlist-off', pixels=False)
        self.assertRegex(out[-2], r'^overrun 1 ')
        _m, out = self.run_driver('slowlist', pixels=False)
        self.assertEqual(out[0], 'check 1')
        got = re.fullmatch(r'overrun 0 shipped 60 all by (\d+) waits 1', out[-2])
        self.assertTrue(got, out)
        self.assertLessEqual(int(got[1]), 20)      # 1.9 MB: three rows a tick, as an eighth of the ring is unread at most
        self.assertEqual(len(out), 3, out)         # no tick without its commit, and it is known while images wait

    def test_display_host_asks_the_readers_and_stays_awake_for_them(self):
        """the three lines of DisplayHost that this hangs on: which reader is waited for is found on every tick before the walk, the
        walk asks for room, and the display clock does not go to sleep while pictures wait"""
        src = (HDR.parent / 'genuine_ca_output.m').read_text()
        tick = src[src.index('static void cvst_tick('):]
        tick = tick[:tick.index('\n}\n')]
        self.assertIn('cvst.q.emit = cvst_emit; cvst.q.room = cvst_room;', tick)
        self.assertLess(tick.index('st_demand_poll('), tick.index('st_demand_slowest(&cvst.d, &cvst.r, now);'))
        self.assertLess(tick.index('st_demand_slowest(&cvst.d, &cvst.r, now);'), tick.index('stq_commit('))
        self.assertIn('return st_demand_room(&cvst.d, &cvst.r, n, keep);', src)
        calm = src[src.index('cvPace.calm=cvQuietEnabled()'):]
        self.assertIn('!(cvst.active && stq_waits(&cvst.q))', calm[:calm.index(';')])

    def pair(self, quick, slow):
        """20 s of the slow list with one reader or two: how often each was overrun, how often it started over, the tick at which
        the first reader had every row, and for how many of the 1,250 ticks it had them all"""
        _m, out = self.run_driver('pair%d-%d' % (quick, slow), pixels=False)
        self.assertEqual(out[0], 'check 1')
        got = re.fullmatch(r'overrun (\d+) (\d+) starts (\d+) first (-?\d+) whole (\d+)', out[-2])
        self.assertTrue(got, out)
        return tuple(map(int, got.groups()))

    def test_a_slow_reader_alone_gets_everything_and_is_not_started_over(self):
        """whatever its pace: also at the one where it is a second behind, now and then"""
        for kb in (128, 8, 3):
            with self.subTest(kb=kb):
                over, _, starts, first, _ = self.pair(kb, 0)
                self.assertEqual((over, starts), (0, 1))
                self.assertLessEqual(first, 2200 // kb + 20)

    def test_a_slow_reader_never_sets_a_quick_one_s_pace(self):
        """the quick one has every row within a second, and again after each time the slow one is started over: that is later each
        time, never again and again. 8 KB a tick is just quick enough to be waited for"""
        for kb in (1, 4, 8):
            with self.subTest(kb=kb):
                over, _, starts, first, whole = self.pair(256, kb)
                self.assertEqual(over, 0)
                self.assertLessEqual(first, 65 if kb < 8 else 240)
                self.assertLessEqual(starts, 4)
                self.assertGreaterEqual(whole, 1000)

    def test_no_image_waits_for_good_behind_a_slow_reader(self):
        """seven changing images and a large one, 1.7 MB a tick, and readers that take 64, 192 and 640 KB of it; then smaller ones,
        with the large one first in the walk (0.7 MB a tick, readers of 1, 50 and 100 KB: with the first a wait is over 255 ticks):
        nothing is overrun, and each image goes out again within three times the ticks the reader needs for all of them"""
        for case, all_kb, kb in (('drain', 1700, 64), ('drain', 1700, 192), ('drain', 1700, 640), ('early', 690, 1), ('early', 690, 50), ('early', 690, 100)):
            with self.subTest(case=case, kb=kb):
                _m, out = self.run_driver('%s%d' % (case, kb), pixels=False)
                self.assertEqual(out[0], 'check 1')
                got = out[-2].split()
                self.assertEqual(got[:3], ['overrun', '0', 'worst'])
                self.assertLessEqual(max(map(int, got[3:])), 3 * all_kb // kb + 8, got)

    def test_a_label_redrawn_into_a_reused_buffer_is_never_stale(self):
        """a counter drawn into the same buffer, then into three by turns, with every word of its image object as before: each
        commit names the pixels of its own value (they were the last value's, or one three values old: wrong text on a viewer)"""
        m, out = self.run_driver('reused')
        self.assertEqual(out[0], 'check 1')
        sent, shown, big = {}, {}, []
        values = []
        for x in m:
            if x[0] == 'RAWIMAGE':
                sent[x[1]] = x[5]
            elif x[0] in ('SNAPSHOT', 'COMMIT'):
                for op in x[4]:
                    if op[0] == 'PROPS' and op[2].get(13):
                        shown[op[1]] = op[2][13]['hash']
                if x[0] == 'SNAPSHOT':
                    root = next(op[2] for op in x[4] if op[0] == 'CTX')
                    label, large, _still = next(op[2] for op in x[4] if op[0] == 'KIDS' and op[1] == root)
                px = sent[shown[label]]
                values.append(px[len(px) - 1 - len(values)] if len(values) < 100 else None)
                big.append(sent[shown[large]][-1])
        self.assertEqual(values[:100], [c + 1 for c in range(100)])
        at = big.index(7)
        self.assertTrue(60 <= at <= 67, at)                       # 1 MB and more: a tenth of a second late at most
        self.assertEqual(sum(1 for x in m if x[0] == 'RAWIMAGE'), 103)   # every value, the still one, the big one twice
        self.assertIn('late 1 walked 1 still 0', out)             # a still screen is not walked

    def test_more_images_than_a_commit_looks_at_take_turns(self):
        m, out = self.run_driver('turns')
        self.assertEqual(out[0], 'check 1')
        at, n = {}, 0
        for x in m:
            if x[0] in ('SNAPSHOT', 'COMMIT'):
                n += 1
            elif x[5][-1] in (99, 100):
                at.setdefault(x[5][-1], n)
        self.assertEqual(n, 80)
        self.assertTrue(40 <= at[99] <= 50 and 60 <= at[100] <= 70, at)

    def test_new_image_objects_never_starve(self):
        for n in (4, 7, 12):
            with self.subTest(n=n):
                m, out = self.run_driver('churn%d' % n, pixels=False)
                self.assertEqual(out[0], 'check 1')
                commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
                named = [{op[1] for op in x[4] if op[0] == 'PROPS' and op[2].get(13)} for x in commits]
                self.assertEqual(len(commits), 12)
                self.assertTrue(all(len(k) <= 3 for k in named))   # the per-commit budget still holds
                # the budget is used: 3 a commit, or every layer when fewer than 3 are left (no room held for nothing,
                # also after a waiting layer left the tree at commit 6)
                for k, sent in enumerate(named):
                    self.assertEqual(len(sent), min(3, n if k < 6 else n - 1), (k, named))
                ids = set().union(*named)
                self.assertEqual(len(ids), n)
                live = sorted(ids)[:n - 1]   # node ids follow the walk: the last one is the layer that left
                for i in live:   # every layer goes out at least once in every ceil(n / 3) + 1 commits
                    gaps = [k for k in range(len(named)) if i in named[k]]
                    self.assertLessEqual(max(b - a for a, b in zip([-1] + gaps, gaps + [len(named)])), -(-n // 3) + 1, (i, gaps))

    def fills(self):
        m, out = self.run_driver('fills')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        a = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')][0]
        props = {op[1]: op[2] for op in a[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in a[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in a[4] if op[0] == 'CTX'}
        return props, kids[ctx[5]]

    def test_compositing_filters_ship_when_plain(self):
        props, k = self.fills()
        self.assertEqual(props[k[0]][17], (('destOut', {}),))       # a shared filter: its type alone
        self.assertNotIn(17, props[k[1]]); self.assertNotIn(24, props[k[1]])   # normalBlendMode: source-over, the default
        self.assertEqual(props[k[2]][17], (('sourceIn', {}),))      # named, no parameters
        self.assertEqual(props[k[6]][17], (('multiplyBlendMode', {}),))
        for i in (3, 4, 5):   # parameters, a type the viewer is not sent (hue), flags never seen
            self.assertEqual(props[k[i]][24], ('compositingFilter',), i)
            self.assertNotIn(17, props[k[i]])
        mask = props[k[29]][12]                                      # the mask's hole is drawn, not tiled
        self.assertNotIn(24, props[mask])
        hole = [n for n, p in props.items() if p.get(17) == (('destOut', {}),) and n != k[0]]
        self.assertEqual(len(hole), 1)

    def test_contents_rect_and_center_read_as_corners(self):
        props, k = self.fills()
        c = {i: props[k[i]][13] for i in range(7, 14)}
        self.assertEqual(c[7]['rect'], (0.5, 0.0, 0.5, 0.5))         # corners 0.5 0 1 0.5 -> x y w h
        self.assertEqual(c[7]['center'], (0.0, 0.0, 1.0, 1.0))
        self.assertEqual([round(v, 4) for v in c[8]['center']], [0.35, 0.35, 0.3, 0.3])
        self.assertNotIn(24, props[k[7]]); self.assertNotIn(24, props[k[8]])
        self.assertEqual(c[12]['rect'], (-2.0, -1.0, 5.0, 3.0))      # contentsRect may leave the unit square
        self.assertNotIn(24, props[k[12]])
        for i in (9, 10, 11, 13):   # a centre outside [0, 1], inverted, NaN, three values: tiled
            self.assertEqual(props[k[i]][24], ('contentsCenter',), i)

    def test_borders_ship_straight(self):
        props, k = self.fills()
        w, col = props[k[14]][10]
        self.assertEqual(w, 4.0)
        self.assertEqual([round(v, 4) for v in col[1:]], [0.1, 0.5, 0.9, 0.5])   # un-premultiplied
        self.assertEqual(props[k[15]][24], ('border',))                         # a NaN width
        self.assertNotIn(10, props[k[16]]); self.assertNotIn(24, props[k[16]])   # a colour without width

    def test_axial_and_conic_gradients_ship(self):
        props, k = self.fills()
        g = props[k[17]][19]
        self.assertEqual(g['type'], 0)
        self.assertEqual([(tuple(round(v, 4) for v in c[1:]), round(loc, 4)) for c, loc in g['stops']],
                         [((1.0, 0.0, 0.0, 1.0), 0.2), ((0.0, 0.0, 1.0, 0.5), 0.8)])   # straight, as stored
        self.assertEqual(g['points'], (0.0, 0.0, 1.0, 1.0))
        self.assertNotIn(24, props[k[17]])
        self.assertEqual(props[k[18]][24], ('gradient-radial',))
        conic = props[k[19]][19]   # conic ships as axial does: centre (0, 0), its 0 toward (1, 1)
        self.assertEqual((conic['type'], conic['points'], len(conic['stops'])), (2, (0.0, 0.0, 1.0, 1.0), 2))
        self.assertNotIn(24, props[k[19]])
        for i in (20, 21, 22, 23, 24):   # 65 stops, locations going back, functions, an app colour map, an infinite point
            self.assertEqual(props[k[i]][24], ('gradient',), i)
            self.assertEqual(props[k[i]][19]['stops'], (), i)

    def test_gradient_arrays_are_checked_before_any_read(self):
        props, k = self.fills()   # the driver runs under ASan: an over-read in the signature fails every fills test
        self.assertEqual(props[k[31]][24], ('gradient',))                   # 1 component a stop
        g = props[k[32]][19]                                                 # locations flag clear: evenly spaced, stale array unread
        self.assertNotIn(24, props[k[32]])
        self.assertEqual(len(g['stops']), 64)
        self.assertEqual([round(loc, 4) for _c, loc in g['stops'][:2]], [0.0, round(1 / 63, 4)])

    def test_degenerate_rects_and_borders_are_tiled(self):
        props, k = self.fills()
        self.assertEqual(props[k[33]][24], ('contentsRect',))
        self.assertEqual(props[k[34]][24], ('contentsCenter',))
        self.assertEqual(props[k[35]][24], ('border',))

    def test_gradient_budget_tiles_only_the_extra_nodes(self):
        m, out = self.run_driver('gradheavy')
        self.assertEqual(out[:3], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0'])
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        props = [{op[1]: op[2] for op in c[4] if op[0] == 'PROPS'} for c in commits]
        shipped = [n for n, p in props[0].items() if p.get(19) and p[19]['stops']]
        tiled = [n for n, p in props[0].items() if p.get(24) == ('gradient',)]
        self.assertEqual(len(shipped) + len(tiled), 1000)
        self.assertGreater(len(tiled), 0)
        self.assertLessEqual(len(shipped) * 1362, 1 << 20)                  # 1,362 bytes a 64-stop gradient
        # next commit: the tiled ones ship, the shipped ones are not sent again
        self.assertEqual(sorted(n for n, p in props[1].items() if p.get(19) and p[19]['stops']), sorted(tiled))
        self.assertFalse(any(p.get(24) for p in props[1].values()))

    def test_unshipped_subclasses_are_named(self):
        props, k = self.fills()
        self.assertEqual([props[k[i]][24] for i in (25, 26, 27, 28, 30)],
                         [('backdrop',), ('cloningTerminator',), ('subclass',), ('contentsSurface',), ('backgroundFilters',)])

    def filt(self, which=0):
        m, out = self.run_driver('filters')
        self.assertEqual(out[:3], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0'])
        a = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')][which]
        props = {op[1]: op[2] for op in a[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in a[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in a[4] if op[0] == 'CTX'}
        return props, kids[ctx[5]]

    def test_filters_ship_with_their_parameters(self):
        props, k = self.filt()
        (b, bp), (s, sp) = props[k[0]][15]
        self.assertEqual((b, bp), ('gaussianBlur', {'inputRadius': 18.0, 'inputNormalizeEdges': 1.0}))
        self.assertEqual(s, 'colorSaturate'); self.assertAlmostEqual(sp['inputAmount'], 1.8, places=5)
        (v, vp), = props[k[1]][15]
        self.assertEqual(v, 'vibrantColorMatrix')
        self.assertEqual(vp['inputColorMatrix'], tuple(1.0 if i % 6 == 0 else 0.125 for i in range(20)))
        self.assertEqual(vp['inputClamp'], 1.0)
        for i in (0, 1):
            self.assertNotIn(24, props[k[i]], i)

    def test_filters_with_no_effect_are_left_out(self):
        props, k = self.filt()
        (b, bp), = props[k[2]][15]                                   # the disabled saturation is gone
        self.assertEqual(b, 'colorBrightness'); self.assertAlmostEqual(bp['inputAmount'], 0.1, places=6)
        self.assertEqual(props[k[3]].get(15, ()), ())                # an identity alone: nothing to do (the default)
        self.assertEqual(props[k[14]][15], (('gaussianBlur', {}),))   # shared: its type, defaults; its parameter slot unread
        for i in (2, 3, 14):
            self.assertNotIn(24, props[k[i]], i)

    def test_filters_not_shipped_are_tiled(self):
        props, k = self.filt()
        # a source sublayer, glassBackground, an unknown parameter, 19 matrix values, NaN and 600 radii, a value past 1e4,
        # a non-KeyValue item, nine filters, a non-Filter item, a list that is not an Array
        for i in [*range(4, 16), 43, 44]:                            # 43, 44: flag bits never seen
            if i == 14:
                continue
            self.assertEqual(props[k[i]][24], ('filters',), i)
            self.assertEqual(props[k[i]].get(15, ()), (), i)

    def test_glass_ships_what_the_viewer_reads(self):
        props, k = self.filt()
        (g, gp), = props[k[33]][15]
        self.assertEqual(g, 'glassBackground')
        self.assertEqual(sorted(gp), ['inputClamp', 'inputFaceColorMatrixSaturation', 'inputInnerRefractionHeight'])
        self.assertAlmostEqual(gp['inputFaceColorMatrixSaturation'], 1.1, places=5)
        self.assertAlmostEqual(gp['inputInnerRefractionHeight'], 11.0, places=5)
        self.assertEqual(props[k[35]][15], (('glassBackground', {}),))      # the bleed alone: checked, left out
        for i in (33, 35):
            self.assertNotIn(24, props[k[i]], i)
        (g, gp), = props[k[40]][15]                                          # its source sublayer's name: checked, not sent
        self.assertEqual((g, list(gp)), ('glassBackground', ['inputFaceColorMatrixSaturation']))
        for i in (34, 36, 37, 38, 41, 42, 45, 47):                           # no row; a left-out input twice; key 0; count 4096; name 300; not a String (x3)
            self.assertEqual(props[k[i]][24], ('filters',), i)
            self.assertEqual(props[k[i]].get(15, ()), (), i)

    def sdfkinds(self, variant=''):
        m, out = self.run_driver('sdfkinds' + variant)
        a = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')][0]
        props = {op[1]: op[2] for op in a[4] if op[0] == 'PROPS'}
        kinds = {op[1]: op[2] for op in a[4] if op[0] == 'NODE'}
        kids = {op[1]: op[2] for op in a[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in a[4] if op[0] == 'CTX'}
        return props, kinds, kids[ctx[5]]

    def test_sdf_layers_ship_as_their_kinds(self):
        props, kinds, k = self.sdfkinds()
        self.assertEqual([kinds[i] for i in k], [8, 9, 8, 0])  # by the vtable alone: no word past +0 is read (a 16-byte object too)
        for i in k[:3]:
            self.assertNotIn(24, props[i], i)
        props, kinds, k = self.sdfkinds('np')               # a build with no SDF pins: tiled under the subclass's name, as before
        self.assertEqual([kinds[i] for i in k], [0, 0, 0, 0])   # an unset pin (0) never names the base's vtable an SDF layer
        self.assertEqual([props[i][24] for i in k[:3]], [('sdf',), ('sdfElement',), ('sdf',)])

    def test_filter_tables_past_the_caps_tile(self):
        m, out = self.run_driver('fdefcaps')
        a = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')][0]
        props = {op[1]: op[2] for op in a[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in a[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in a[4] if op[0] == 'CTX'}
        k = kids[ctx[5]]
        self.assertEqual(props[k[0]][24], ('filters',))               # 13 to ship: past STQ_FSHIP
        (t, tp), = props[k[1]][15]
        self.assertEqual((t, len(tp)), ('twelve', 12))                # 12: at the cap
        self.assertEqual(props[k[2]][24], ('filters',))               # a type listing 65: past STQ_FPARAMS
        self.assertEqual(props[k[3]][24], ('filters',))               # row 33 twice: `seen` holds all 64 bits

    def test_glass_rows_hold_their_caps(self):
        src = (HDR.parent / 'scene_tap_qc.h').read_text()
        rows = re.findall(r'\{(0x[0-9a-f]+|\d+|0 /\*PROBE\*/), (\d+), ([01]), "(input\w+)"\}',
                          src[src.index('stq_fp_glass[] = {'):src.index('};', src.index('stq_fp_glass[] = {'))])
        self.assertLessEqual(len(rows), 64)
        names = [r[3] for r in rows]
        self.assertEqual(len(names), len(set(names)))
        shipped = [r[3] for r in rows if r[2] == '1']
        self.assertLessEqual(len(shipped), 12)
        keys = [r[0] for r in rows if 'PROBE' not in r[0]]
        self.assertEqual(len(keys), len(set(keys)))
        page = HDR.parents[2] / 'review/live/scene/compose.js'
        if not page.exists():
            raise unittest.SkipTest('the viewer page is not in this copy')
        js = page.read_text()
        for n in re.findall(r"'(input\w+)'", js[js.index('GLASS_PARAMS'):js.index('});', js.index('GLASS_PARAMS'))]):
            self.assertIn(n, shipped, n)                                     # every input the page reads travels

    def test_backdrops_ship_when_plain(self):
        props, k = self.filt()
        self.assertEqual(props[k[16]][26], {'group': '', 'scale': 1.0, 'flags': 1})        # captureOnly
        self.assertEqual(props[k[17]][26], {'group': '', 'scale': 0.0625, 'flags': 0})     # luma tracking draws the same
        self.assertEqual(props[k[17]][15], (('gaussianBlur', {'inputRadius': 2.0}),))      # its own filters
        for i in (16, 17, 19, 27):
            self.assertNotIn(24, props[k[i]], i)
        self.assertEqual(props[k[39]][26], {'group': '', 'scale': 1.0, 'flags': 0})        # a margin within 1024 pt: not sent
        self.assertNotIn(24, props[k[39]])
        # disabled, scale 0 and NaN, a margin, a zoom, a rect, reducesCaptureBitDepth, not a backdrop's kind byte,
        # a name past 256 bytes, a name that is not a String
        for i in (18, 20, 21, 22, 23, 24, 25, 26, 28, 29, 46):   # 46: a negative margin
            self.assertEqual(props[k[i]][24], ('backdrop',), i)
            self.assertEqual(props[k[i]][26], {'group': '', 'scale': 0.0, 'flags': 0}, i)

    def test_backdrop_group_names_go_out_keyed(self):
        h = 0xcbf29ce484222325
        for c in b'toolbar-1':
            h = (h ^ c) * 0x100000001b3 & (1 << 64) - 1
        ids = []
        for which in (0, 1):
            props, k = self.filt(which)
            a, b = props[k[19]][26], props[k[27]][26]
            self.assertEqual((a['scale'], a['flags'], b['scale'], b['flags']), (1.0, 0, 0.5, 1))
            self.assertRegex(a['group'], '^g[0-9a-f]{16}$')
            self.assertEqual(a['group'], b['group'])                  # one group, two members
            self.assertNotEqual(a['group'], 'g%016x' % h)             # keyed: not the bare hash of the app's text (SEC-3271 F7)
            ids.append(a['group'])
        self.assertNotEqual(ids[0], ids[1])                           # a new stream, a new key

    def test_repeated_keys_and_tiny_scales_are_refused(self):
        props, k = self.filt()
        self.assertEqual(props[k[30]][24], ('filters',))              # inputRadius twice (SEC-3271 F5)
        self.assertEqual(props[k[31]][24], ('backdrop',))             # scale 1/512 (F6)
        self.assertEqual(props[k[32]][24], ('backdrop',))             # a denormal scale

    def test_filter_budget_tiles_only_the_extra_nodes(self):
        m, out = self.run_driver('filterheavy')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        self.assertEqual(out[3], 'commit 1 skipped=0')
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        props = [{op[1]: op[2] for op in c[4] if op[0] == 'PROPS'} for c in commits]
        shipped = [n for n, p in props[0].items() if p.get(15)]
        tiled = [n for n, p in props[0].items() if p.get(24) == ('filters',)]
        self.assertEqual(len(shipped) + len(tiled), 1500)
        self.assertGreater(len(tiled), 0)
        self.assertLessEqual(len(shipped) * (1 + 8 * 112), 1 << 20)        # 112 bytes a 20-value colorMatrix, 1 the count
        self.assertEqual(sorted(n for n, p in props[1].items() if p.get(15)), sorted(tiled))
        self.assertFalse(any(p.get(24) for p in props[1].values()))
        # past the budget, a node waiting for its first filters is tiled without being built: all but the one that
        # found the budget full
        self.assertEqual(out[2], 'early %d' % (len(tiled) - 1))

    def moving(self, scenario, group, size):
        shipped = (lambda v: v and v['stops']) if group == 19 else bool   # a tiled gradient still sends its (empty) group
        m, out = self.run_driver(scenario)
        self.assertEqual(out[:5], ['check 1'] + ['commit 1 skipped=0'] * 4)
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        need = -(-1500 * size // (1 << 20))                         # commits the bytes need
        got_by = set()
        for c in commits[:need + 1]:
            got_by |= {op[1] for op in c[4] if op[0] == 'PROPS' and shipped(op[2].get(group))}
        self.assertEqual(len(got_by), 1500)                           # every node, though every node moves every commit
        last = {op[1]: op[2] for op in commits[-1][4] if op[0] == 'PROPS'}
        self.assertFalse(any(p.get(24) for p in last.values()))       # nothing left tiled

    def test_moving_nodes_never_starve_the_filter_budget(self):
        self.moving('filtermove', 15, 1 + 8 * 112)                    # SEC-3271 F1: unchanged filters are not charged again

    def test_moving_nodes_never_starve_the_gradient_budget(self):
        self.moving('gradmove', 19, 1362)

    def test_a_surface_is_read_at_first_sight_within_bounds(self):
        """a symbol or a photo that has just come leaves no hole for its first quarter of a second. One that is drawn into again
        waits as before, one past 1.5 MB too, and a video of new surfaces gets 6 MB of a second"""
        _m, out = self.run_driver('first', pixels=False)
        rows = [line.replace('reads=', '').split() for line in out if line.startswith('first ')]
        a, b, big, video = ([int(r[i]) for r in rows] for i in (3, 4, 5, 7))
        self.assertEqual(a[:20], [1, 1] + [2] * 18)                # at once, looked at again after 0.1 s, then once a second
        self.assertEqual((b[1], b[2], b[6], b[7]), (1, 2, 2, 3))   # drawn into at the third commit (0.1 s): read 0.25 s later
        self.assertEqual((big[4], big[5]), (0, 1))
        self.assertEqual(video[:12], [1] * 10 + [0] * 2)           # 10 frames of 600,000 bytes in a second
        self.assertEqual(sum(video[12:20]), 0)
        self.assertEqual(video[20:], [1] * 4)                      # the next second

    def test_the_first_lock_of_a_surface_is_no_change_of_it(self):
        """it only brings the seed. Read at commit 0 and shown until the second look, 0.1 s on, finds that it was drawn into; then
        it waits as one that moves, and is read again when it has held still for 0.25 s"""
        _m, out = self.run_driver('firststale', pixels=False)
        rows = [line.split() for line in out if line.startswith('stale ')]
        self.assertEqual([int(r[5]) for r in rows], [1] * 7 + [2] * 7)      # pictures sent: the second at 0.35 s
        self.assertEqual([int(r[7]) for r in rows], [0, 0, 1, 2, 3, 4, 5] + [5] * 7)
        self.assertEqual([int(r[3]) for r in rows][:8], [1, 1, 2, 2, 2, 2, 2, 3])

    def test_a_quiet_picture_is_looked_at_less_often(self):
        """two pictures in a scene that moves in every frame, 16 ms apart"""
        _m, out = self.run_driver('quiet', pixels=False)
        rows = [line.split() for line in out if line.startswith('quiet ')]
        looked, new = [int(r[3]) for r in rows], [int(r[5]) for r in rows]
        self.assertEqual(looked[:9], [2] * 9)                      # the first eight times it was the same
        self.assertEqual(looked[9:18], [0, 0, 2] * 3)              # then every 0.04 s
        at = new.index(3)
        self.assertTrue(30 <= at <= 32, new)                       # drawn into in place at 30: sent within 0.04 s
        rest = [line.split() for line in out if line.startswith('rest ')]
        self.assertEqual([int(r[5]) for r in rest][-8:], [0] * 8, rest)   # and a still screen is not walked for ever
        self.assertLessEqual(sum(int(r[3]) for r in rest), 2)

    def test_surfaces_read_once_still_and_never_while_moving(self):
        m, out = self.run_driver('surf')
        self.assertEqual(out[0], 'check 1')
        stats = [dict(kv.split('=') for kv in line.split()[1:]) for line in out if line.startswith('surf ')]
        locks = {int(line.split()[1]): tuple(map(int, line.split()[2:])) for line in out if line.startswith('locks ')}
        sent = iter(x for x in m if x[0] in ('SNAPSHOT', 'COMMIT'))
        commits = [next(sent) if line == 'commit 1 skipped=0' else None for line in out if line.startswith('commit ')]
        self.assertEqual(len(commits), 8)
        named, props = [], {}
        for x in commits:
            ops = x[4] if x else []
            named.append({op[1] for op in ops if op[0] == 'PROPS' and op[2].get(13)})
            for op in ops:
                if op[0] == 'PROPS':
                    props.setdefault(op[1], {}).update(op[2])
        ctx = {op[1]: op[2] for op in commits[0][4] if op[0] == 'CTX'}
        k = {op[1]: op[2] for op in commits[0][4] if op[0] == 'KIDS'}[ctx[5]]
        # nothing is locked before a surface has held still for 250 ms (commits 100 ms apart: the fourth); meanwhile tiled
        self.assertEqual([s['reads'] for s in stats[:3]], ['0', '0', '0'])
        self.assertEqual(named[:3], [set(), set(), set()])
        self.assertEqual(int(stats[0]['wait']), 9)   # all but the bad ref (9), which is never looked at
        # the still surface is read once, its pixels sent
        self.assertIn(k[0], named[3])
        self.assertFalse(props[k[0]].get(24))   # its unsupported reason cleared
        self.assertEqual(locks[0], (1, 1))
        raws = [x for x in m if x[0] == 'RAWIMAGE']
        self.assertTrue(any(r[3:5] == (8, 8) and r[5][:4] == bytes([40] * 4) for r in raws))
        # a surface that changes every frame gets zero reads: never locked, tiled throughout, looked at every commit
        self.assertEqual(locks[1], (0, 0))
        self.assertFalse(any(k[1] in n for n in named))
        self.assertEqual(props[k[1]][24], ('contentsSurface',))
        self.assertEqual([int(s['wait']) - int(p['wait']) for p, s in zip(stats[3:], stats[4:])], [1] * 4)
        # refused pixels (a format other than BGRA/RGBA, a size other than the object's, a failed lock, memory short of
        # the rows, more than one plane) are tried once, then left tiled; a failed lock is never unlocked
        self.assertEqual((locks[2], locks[3], locks[4], locks[7], locks[8]), ((1, 1), (1, 1), (0, 0), (1, 1), (1, 1)))
        self.assertEqual(int(stats[-1]['other']), 5)
        # a ref that fails the pointer check never reaches the host
        self.assertIn('bad_ref 0', out)
        for i in (2, 3, 4, 7, 8, 9):
            self.assertFalse(any(k[i] in n for n in named))
            self.assertEqual(props[k[i]][24], ('contentsSurface',))
        # the read budget: the two 9 MB surfaces go out in two commits, and a commit never reads past 16 MiB
        self.assertEqual((locks[5], locks[6]), ((1, 1), (1, 1)))
        self.assertIn(k[5], named[3]); self.assertNotIn(k[6], named[3]); self.assertIn(k[6], named[4])
        self.assertEqual(int(stats[3]['spent']), 3)   # 6, then 7 and 8 behind it: a spent budget stays spent that commit
        self.assertTrue(all(int(s['out']) <= 16 << 20 for s in stats))
        self.assertEqual(int(stats[-1]['reads']), 7)   # 0, 2, 3, 5, 6, 7 and 8 (4's failed lock is not a read)
        # described again (the last three commits move every layer): read surfaces are hits, refused ones are not locked
        self.assertEqual(int(stats[-1]['hits']) - int(stats[4]['hits']), 9)

    def test_a_surface_box_is_read_through_the_same_surface_checks(self):
        # a Subtexture (the contents Wikipedia's tap refused, MEASURED 12-18) is followed to its Surface, which then passes
        # stq_surface's checks unchanged: BGRA read once still, LA08 likewise as grey and alpha; a part that is not inside, a box pointer that fails the check, another class, and a Surface whose ref fails the check never
        # reach a lock (and the 0x1000s are never followed: the driver would fault)
        m, out = self.run_driver('surfbox')
        self.assertEqual(out[0], 'check 1')
        sent = iter(x for x in m if x[0] in ('SNAPSHOT', 'COMMIT'))
        commits = [next(sent) if line == 'commit 1 skipped=0' else None for line in out if line.startswith('commit ')]
        locks = {int(line.split()[1]): tuple(map(int, line.split()[2:])) for line in out if line.startswith('locks ')}
        stats = [dict(kv.split('=') for kv in line.split()[1:]) for line in out if line.startswith('surf ')]
        props = {}
        for x in commits:
            for op in (x[4] if x else []):
                if op[0] == 'PROPS':
                    props.setdefault(op[1], {}).update(op[2])
        ctx = {op[1]: op[2] for op in commits[0][4] if op[0] == 'CTX'}
        k = {op[1]: op[2] for op in commits[0][4] if op[0] == 'KIDS'}[ctx[5]]
        self.assertEqual(locks, {0: (1, 1), 1: (1, 1), 2: (0, 0), 3: (0, 0), 4: (0, 0), 5: (0, 0), 6: (0, 0)})
        self.assertIn('bad_ref 0', out)
        self.assertEqual([s['reads'] for s in stats], ['0', '0', '0', '2', '2', '2'])
        self.assertIn(13, props[k[0]])
        self.assertFalse(props[k[0]].get(24))
        raws = [x for x in m if x[0] == 'RAWIMAGE']
        self.assertTrue(any(r[3:5] == (8, 8) and r[5][:4] == bytes([40] * 4) for r in raws))
        self.assertTrue(any(r[3:5] == (8, 8) and r[5] == bytes([50] * 4 * 64) for r in raws))   # LA08: grey three times, and alpha
        self.assertFalse(any(r[3:5] == (8, 8) and r[5][:4] == bytes([80] * 4) for r in raws))
        self.assertFalse(props[k[1]].get(24))
        self.assertEqual(props[k[5]][24], ('contentsSurface',))
        for i in (2, 3, 4, 6):
            self.assertEqual(props[k[i]][24], ('contents',))
        # a build without the pin reads no box: every one is plain refused contents, nothing locked; not even contents whose
        # vtable is the delta 0 a missing pin would name
        _m, out = self.run_driver('surfboxnopin')
        locks = {int(line.split()[1]): tuple(map(int, line.split()[2:])) for line in out if line.startswith('locks ')}
        self.assertEqual(set(locks.values()), {(0, 0)})
        self.assertIn('bad_ref 0', out)

    def test_the_part_of_a_texture_that_is_shown_is_sent_alone(self):
        """CA::Render::Subtexture names a part of an image or a surface, and a DeferredImageSlot one that comes later (READ,
        23F77): the feed sends the part Core Animation draws, never the texture around it."""
        m, out = self.run_driver('texpart')
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        raws = {x[1]: x for x in m if x[0] == 'RAWIMAGE'}
        ctx = {op[1]: op[2] for op in commits[0][4] if op[0] == 'CTX'}
        k = {op[1]: op[2] for op in commits[0][4] if op[0] == 'KIDS'}[ctx[5]]
        at = [{op[1]: op[2] for op in x[4] if op[0] == 'PROPS'} for x in commits]
        last = {}
        for x in at:
            for n, p in x.items():
                last.setdefault(n, {}).update(p)

        def shown(n):
            r = raws[last[n][13]['hash']]
            return r[3], r[4], r[5]
        # rows 1 and 2, columns 2 to 4 of rows of 8 pixels: grey i, alpha 100 + i
        self.assertEqual(shown(k[0]), (3, 2, b''.join(bytes([i, i, i, 100 + i]) for i in (10, 11, 12, 18, 19, 20))))
        self.assertEqual(shown(k[1]), (2, 2, b''.join(bytes([i, 2, 3, 255]) for i in (5, 6, 9, 10))))
        self.assertEqual(shown(k[3]), (4, 1, b''.join(bytes([i, 2, 3, 255]) for i in range(4))))
        self.assertEqual(at[0][k[2]][24], ('contents',))
        self.assertEqual(shown(k[2])[:2], (4, 3))   # filled later: the whole image, and the word is gone
        self.assertFalse(last[k[2]][24])
        self.assertEqual([x for x in out if x][-1], 'commit 0 skipped=2')   # nothing waits any more: the context is quiet
        for i in (4, 5, 6, 7):
            self.assertEqual(last[k[i]][24], ('contents',), i)

    def _form(self, scenario):
        m, out = self.run_driver(scenario)
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        ctx = {op[1]: op[2] for op in commits[0][4] if op[0] == 'CTX'}
        k = {op[1]: op[2] for op in commits[0][4] if op[0] == 'KIDS'}[ctx[5]]
        props = {op[1]: op[2] for op in commits[0][4] if op[0] == 'PROPS'}
        anims = {op[1]: op[3] for op in commits[0][4] if op[0] == 'ANIM'}
        return m, out, commits, k, props, anims

    def test_form_1_is_what_it_was(self):
        """A reader that does not say it knows form 2 (an older host among them) gets the old words, no new group and none of
        those animations."""
        m, out, commits, k, props, anims = self._form('form1')
        words = [props[k[i]].get(24) for i in range(14)]
        K, M, F = ('anim-keypath',), ('meshTransform',), ('filters',)
        self.assertEqual(words, [K, K, K, K, K, ('anim-value', 'meshTransform'), M, M, M, M, F, F, ('backdrop',), ('contentsSurface',)])
        self.assertEqual(anims, {})
        self.assertFalse([b for x in commits for op in x[4] if op[0] == 'PROPS' for b in op[2] if b > 28])
        self.assertIn('slot 0 0', out)
        self.assertFalse([x for x in m if x[0] == 'RAWIMAGE'])

    def test_what_changes_or_is_off_without_a_word_of_its_own(self):
        """An animation whose begin moves under the same object is told again; a backdrop that is switched off takes nothing
        (form 2 says so, group 26 flag 2); a contentsTransform that moves the picture is named, and form 2 gives its numbers; form 2
        says what an SDF layer makes of its shapes. A layer's own clock is said, one that ends is named; so is what a layer lays over all it holds."""
        over = (('portalOverrides', {'transform': (1.5, 0, 0, 0, 0, 1.5, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1), 'transform_translation': 0.5}),)   # over the source's own
        for form in ('1', '2'):
            with self.subTest(form=form):
                m, out, commits, k, props, anims = self._form('clock' + form)
                self.assertEqual([props[k[i]].get(24) for i in range(4)],
                                 [None, ('backdrop',) if form == '1' else ('+backdrop',), None, ('contentsTransform',) if form == '1' else ('+contentsTransform',)])
                self.assertEqual([props[k[i]].get(32) for i in range(6)], [None] * 3 + [None if form == '1' else (0.5, 0.0, 0.0, 0.75, 1.0, 12.0)] + [None] * 2)
                self.assertEqual([props[k[i]].get(28) for i in (4, 5)], [None] * 2 if form == '1' else [('output', {}), ('effect', {})])
                self.assertEqual([(props[k[i]].get(20), props[k[i]].get(24)) for i in (6, 7, 8)], [((0.0, 1.0, -0.25), None), (None, ('timing',)), (None, None)])
                self.assertEqual(props[k[1]][26], {'group': '', 'scale': float(form == '2'), 'flags': 2 * (form == '2')})
                self.assertEqual([set(props[k[i]].get(24)) - {'portal'} for i in (9, 10)], [{'+overrides' if form == '2' else 'overrides'}, {'overrides'}])
                self.assertEqual([props[k[i]].get(31) for i in (9, 10)], [None] * 2 if form == '1' else [over, None])
                self.assertEqual([(props[k[i]].get(5), props[k[i]].get(24)) for i in (11, 12)],
                                 [((1.25, 0.0, 0.0, 1.25, 0.0, 0.0), None), (None, ('sublayerTransform',))])
                begins = [(op[1], op[3]['begin']) for x in commits for op in x[4] if op[0] == 'ANIM']
                self.assertEqual(begins, [(k[0], 1.0), (k[0], 1.28)])

    def test_form_2_says_what_moves_and_what_is_waited_for(self):
        m, out, commits, k, props, anims = self._form('form2')
        words = [props[k[i]].get(24) for i in range(14)]
        K, M = ('anim-keypath',), ('meshTransform',)
        self.assertEqual(words, [('+anim-keypath',), K, K, ('+anim-keypath',), ('anim-value',), ('+anim-value', '+meshTransform'), M, M, M, M,
                                 ('+filters',), ('filters',), ('+backdrop',), ('+contentsSmall',)])
        self.assertEqual({k.index(n) for n in anims}, {0, 3, 5})
        self.assertEqual((anims[k[0]]['kp'], anims[k[0]]['vals']), ('filters.glassBackground.inputBlurDistance0', (-201.0,)))
        self.assertEqual((anims[k[3]]['kp'], anims[k[3]]['vals']), ('filters.inputColorMatrix', (tuple(float(i) for i in range(20)),)))
        lines = [0, 0, 0.0025, 0.003, 0.9975, 0.997, 1, 1]
        self.assertEqual(anims[k[5]]['kp'], 'meshTransform')
        self.assertEqual([round(x, 6) for x in anims[k[5]]['vals'][0]], [4, 4, *lines, *lines])
        self.assertEqual([[round(x, 6) for line in axis for x in line] for axis in props[k[5]][30]], [[0, 0, 0.0025, 0.0025, 0.9975, 0.9975, 1, 1]] * 2)
        # the whole list, the one the table has among them; the identity left out; a source sublayer's name stays on the device
        self.assertEqual(props[k[10]][31], (('gaussianBlur', {'inputRadius': 2.0}),
                                            ('luminanceCurveMap', {'inputValues': (0.0, 1.0, 2.0, 3.0, 4.0), 'inputSourceSublayerName': ''})))
        self.assertFalse(props[k[11]].get(31))
        self.assertEqual(props[k[12]][26], {'group': '', 'scale': 1.0, 'flags': 0})
        # one pixel a point: columns 0 to 2, 3 to 5, 6 alone, rows 0 to 2, 3 alone; read once
        raw = [x for x in m if x[0] == 'RAWIMAGE']
        self.assertEqual([(x[3], x[4]) for x in raw], [(3, 2)])
        self.assertEqual(raw[0][5], b''.join(bytes([r, 6, 9, 255]) for r in (10, 40, 60)) * 2)
        w = props[k[13]][29]
        self.assertEqual((w['hash'], w['w'], w['h'], w['scale']), (raw[0][1], 3, 2, 1.0))
        self.assertFalse(props[k[13]].get(13))
        self.assertIn('slot 1 1', out)

    def test_a_moving_picture_has_one_that_stands_in(self):
        """A video or a map: its frames come with no commit. Form 2 gets one a point, soon and then more and more seldom; form 1 the word."""
        m, out, commits, k, props, _ = self._form('queue2')
        self.assertEqual([props[k[i]].get(24) for i in range(8)], [('contents',), ('+contentsSmall',), ('contents',), ('contents',), ('+contentsSmall',), None, ('contents',), ('contents',)])
        self.assertEqual([(c[2], op[2][24]) for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == k[5] and op[2].get(24)], [(1.11, ('contents',))])
        pics = {x[1]: (x[3], x[4], x[5]) for x in m if x[0] == 'RAWIMAGE'}
        grey, red = bytes([128, 128, 128, 255]), bytes([255, 37, 128, 255])   # BT.601: full red chroma at that grey
        video = props[k[1]][29]
        self.assertEqual((video['w'], video['h'], video['scale']), (2, 2, 0.5))
        self.assertEqual(pics[video['hash']], (2, 2, (grey + red) * 2))
        self.assertEqual(pics[props[k[4]][29]['hash']], (1, 1, bytes([77] * 4)))                 # no larger than it is
        maps = [(c[2], op[2][29]['hash']) for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == k[0] and op[2].get(29)]
        self.assertEqual([(t, pics[h]) for t, h in maps], [(1.11, (3, 2, bytes([10] * 24))), (1.62, (3, 2, bytes([20] * 24))), (2.25, (3, 2, bytes([40] * 24)))])   # 6 x 4 for 2 x 2 points: every 2 x 2
        self.assertIn('locks 1 1 1 0', out)
        m, out, commits, k, props, _ = self._form('queue1')
        self.assertEqual([props[k[i]].get(24) for i in range(8)], [('contents',)] * 5 + [None] + [('contents',)] * 2)   # an empty one is nothing, and that is all
        self.assertEqual(([c[2] for c in commits], [x for x in m if x[0] == 'RAWIMAGE']), ([1.0, 1.11], []))
        self.assertIn('locks 0 0 0 0', out)

    def test_a_surface_that_lies_about_its_memory_stands_in_for_nothing(self):
        """The picture that stands in is read out of a surface whose size, rows and memory an app may have chosen (a map, a video, a large
        surface at first sight) and out of the display server's own: each is locked, found out, let go of, and not sent."""
        m, out, commits, k, props, _ = self._form('liars')
        word = {}
        for c in commits:
            for op in c[4]:
                if op[0] == 'PROPS' and 24 in op[2]:
                    word[op[1]] = op[2][24]
        small, slot, moves = ('+contentsSmall',), ('contentsSurface',), ('contents',)
        self.assertEqual([word.get(k[i]) for i in range(20)], [small] + [slot] * 8 + [small] + [moves] * 3 + [small] + [moves] * 5 + [moves])
        locks = [tuple(map(int, line.split()[2:])) for line in out if line.startswith('locks ')]
        self.assertTrue(all(n and n == u for n, u in locks), locks)
        self.assertEqual(sum(x[0] == 'RAWIMAGE' for x in m), 5)
        when = [[round(c[2], 1) for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == k[i] and op[2].get(24) == small] for i in (20, 21)]
        self.assertEqual(when, [[1.0], [1.5]])

    def test_only_a_slot_is_looked_at_again_when_no_guest_holds_it(self):
        """A surface that was read is locked once a second for its seed. One that its app has let go of is not: the server's own
        word opens a slot's surface alone."""
        _m, out = self.run_driver('letgo')
        self.assertEqual([line for line in out if line.startswith('locked ')], ['locked 1 1 then 0 6'])

    def test_what_a_commit_reads_for_slots_is_bounded(self):
        """300 slots of a size each: none is locked while there is no room for its picture, then 256 a commit; one whose picture
        no message holds is never locked."""
        _m, out = self.run_driver('slotcaps')
        self.assertEqual([line for line in out if line.startswith('locked ')], ['locked 0 0', 'locked 256 0', 'locked 300 0', 'locked 300 0'])

    def test_a_shape_that_is_a_picture_of_distances(self):
        """Form 2 gets them one a point, 0 for 32 points outside and 255 as far inside; form 1 the word it always had."""
        for form in ('1', '2'):
            with self.subTest(form=form):
                m, out = self.run_driver('shape' + form)
                commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
                kids = {op[1]: op[2] for op in commits[0][4] if op[0] == 'KIDS'}
                k = kids[kids[{op[1]: op[2] for op in commits[0][4] if op[0] == 'CTX'}[5]][0]]
                pics = {x[1]: x[2:6] for x in m if x[0] == 'RAWIMAGE'}
                said = [[(op[2].get(24), op[2].get(28), pics.get((op[2].get(13) or {}).get('hash'))) for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == n] for n in k]
                hole = [(('contents',), None, None)]
                if form == '1':
                    self.assertEqual((said, pics), ([hole] * 5, {}))
                    continue
                far = lambda *d: bytes(round((32 - x) * 255 / 64) for x in d)
                self.assertEqual(said[1:], [hole] * 4)
                self.assertEqual([x[0] for x in said[0]], [('+shape',), None])   # once, and again with other distances
                self.assertEqual(said[0][0][1], ('contents', {'zero': 32.0, 'one': -32.0}))
                self.assertEqual([x[2][-1] for x in said[0]], [far(32, 10, -20), far(32, 0, -32)])   # 40, 10, -20 and 40, 0, -40 points
                self.assertEqual([x[2][1:3] for x in said[0]], [(3, 1)] * 2)

    def test_a_surface_that_is_drawn_into_leaves_what_was_there(self):
        """A map that is moved has a new surface each frame, and none is read until it holds still. Form 2 names the last picture
        its layer had, for two seconds; then, and always in form 1 or when the size is another, the layer is a hole."""
        for form in ('1', '2'):
            with self.subTest(form=form):
                m, out, commits, k, props, _ = self._form('shown' + form)
                pics = {x[1]: x[5][:1] for x in m if x[0] == 'RAWIMAGE'}
                said = [(c[2], op[2][24], pics.get((op[2].get(29) or {}).get('hash')), pics.get((op[2].get(13) or {}).get('hash')))
                        for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == k[0] and 24 in op[2]]
                hole = ('contentsSurface',)
                self.assertEqual([(round(t, 2), *rest) for t, *rest in said],
                                 ([(1.1, ('+contentsSmall',), bytes([10]), None), (3.2, hole, None, None)] if form == '2' else [(1.1, hole, None, None)]) +
                                 [(3.8, (), None, bytes([20])), (4.1, hole, None, None)])
                big = [(round(c[2], 2), op[2].get(24), [(g['w'], g['h'], g['scale'], pics[g['hash']]) for g in (op[2].get(29), op[2].get(13)) if g])
                       for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == k[1]]
                self.assertEqual(big, ([(1.0, ('+contentsSmall',), [(512, 256, 1.0, bytes([40]))])] if form == '2' else [(1.0, hole, [])]) + [(1.3, (), [(1024, 512, 2.0, bytes([40]))])])
                self.assertEqual([op[2][24] for c in commits for op in c[4] if op[0] == 'PROPS' and op[1] == k[2] and 24 in op[2]], [hole])
                again = [op[2] for c in commits if round(c[2], 2) == 1.3 for op in c[4] if op[0] == 'PROPS' and op[1] not in k and 24 in op[2]]   # the new objects in the box
                self.assertEqual([(p.get(24), pics.get((p.get(29) or {}).get('hash'))) for p in again],
                                 [(('+contentsSmall',), bytes([60])) if form == '2' else (hole, None), (hole, None)])

    def test_a_stream_that_starts_over_names_the_pictures_it_waits_for(self):
        m, _out = self.run_driver('waits')
        commits = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        raws = [x for x in m if x[0] == 'RAWIMAGE']
        ctx = {op[1]: op[2] for op in commits[1][4] if op[0] == 'CTX'}
        k = {op[1]: op[2] for op in commits[1][4] if op[0] == 'KIDS'}[ctx[5]]
        second = {op[1]: op[2] for op in commits[1][4] if op[0] == 'PROPS'}
        third = {op[1]: op[2] for op in commits[2][4] if op[0] == 'PROPS'}
        for i in (0, 1):   # sent before the start: known by hash, with the tint a mask is drawn in
            self.assertEqual(second[k[i]][24], ('+contents',))
            self.assertEqual(second[k[i]][29]['hash'], raws[i][1])
            self.assertFalse(second[k[i]].get(13))
            self.assertEqual(third[k[i]][13]['hash'], raws[i][1])   # and then it comes: the word and the group go
            self.assertEqual((third[k[i]][24], third[k[i]][29]), ((), 0))
        self.assertEqual(second[k[1]][14], ((0, (0, 1.0, 0.0, 0.0, 1.0)),))
        self.assertEqual(second[k[2]][24], ('contents',))
        self.assertNotIn(29, second[k[2]])

    def test_a_surface_changed_in_place_is_read_again(self):
        # SEC-3280 F3 (MEASURED in QuartzCore: contents set again to the same IOSurface moves neither the layer's words nor
        # the context's seed, and DisplayHost's copy of the surface's seed moves only with a lock): a context with a read
        # surface is walked again once a second, the surface locked once to bring its seed up to date, and the seed in the
        # node's signature sends the node back to tiled while the pixels move; it is read again once they are still
        for scenario in ('surfinplace', 'surfinplacebox'):   # the same through a surface box
            with self.subTest(scenario):
                self._surface_in_place(scenario)

    def _surface_in_place(self, scenario):
        m, out = self.run_driver(scenario)
        sent = iter(x for x in m if x[0] in ('SNAPSHOT', 'COMMIT'))
        commits = [next(sent) if line.startswith('commit 1 ') else None for line in out if line.startswith('commit ')]
        stats = [dict(kv.split('=') for kv in line.split()[1:]) for line in out if line.startswith('surf ')]
        ctx = {op[1]: op[2] for op in commits[0][4] if op[0] == 'CTX'}
        k = {op[1]: op[2] for op in commits[0][4] if op[0] == 'KIDS'}[ctx[5]][0]
        def props(c):
            return {g: v for op in (commits[c][4] if commits[c] else []) if op[0] == 'PROPS' and op[1] == k for g, v in op[2].items()}
        self.assertIn(13, props(3))                                  # read once still (commit 3, t = 1.3)
        self.assertEqual(commits[4:14], [None] * 10)                 # the context is quiet until the recheck is due (1 s)
        self.assertEqual(props(14).get(24), ('contentsSurface',))    # 2.4: one lock brings the seed up to date: tiled again
        self.assertEqual([s['locks'] for s in stats], ['0'] * 3 + ['1'] * 11 + ['2'] * 3 + ['3'] * 3)   # read again (2.7)
        self.assertIn(13, props(17))
        self.assertFalse(props(17).get(24))
        self.assertNotEqual(props(3)[13]['hash'], props(17)[13]['hash'])
        self.assertEqual(commits[18:], [None] * 2)                   # still again: quiet again

    def test_surfaces_past_a_message_or_the_budget_are_never_locked(self):
        # SEC-3280 F2: a still surface that can never be sent is refused at once, so its context goes quiet (skipped)
        m, out = self.run_driver('surfbig')
        self.assertEqual(out[0], 'check 1')
        commits = [line for line in out if line.startswith('commit ')]
        self.assertEqual(commits, ['commit 1 skipped=0'] + ['commit 0 skipped=%d' % k for k in range(1, 8)])
        self.assertIn('locks 0 0 other=2', out)
        snap = [x for x in m if x[0] == 'SNAPSHOT'][0]
        tiled = [op[2].get(24) for op in snap[4] if op[0] == 'PROPS' and op[2].get(24)]
        self.assertEqual(tiled, [('contentsSurface',)] * 2)

    def test_surface_locks_per_commit_are_capped(self):
        # SEC-3280 F4: 300 still 1x1 surfaces settle at once; 256 are locked in that commit, the rest in the next
        _m, out = self.run_driver('surfmany')
        locked = [int(line.split()[1]) for line in out if line.startswith('locked ')]
        self.assertEqual(locked, [0, 0, 0, 256, 300, 300])
        self.assertTrue(all(b - a <= 256 for a, b in zip([0] + locked, locked)))

    def test_a_surface_is_not_locked_while_the_image_budget_is_full(self):
        # SEC-3280 F6: images changing every commit fill the image budget ahead of a still surface; it is locked only in
        # the commit that sends it, once
        m, out = self.run_driver('surfroom')
        stats = [dict(kv.split('=') for kv in line.split()[1:]) for line in out if line.startswith('surf ')]
        self.assertEqual(stats[-1], {'locks': '1', 'unlocks': '1', 'reads': '1'})
        self.assertTrue(any(x[0] == 'RAWIMAGE' and x[3:5] == (1500, 1500) for x in m))

    def test_colours_are_sent_straight(self):
        m, out = self.run_driver('colors')
        self.assertEqual(out[:3], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0'])
        a, b = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        props = {op[1]: op[2] for op in a[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in a[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in a[4] if op[0] == 'CTX'}
        p3, sym, glyph, both, rgba, plain = kids[ctx[5]]
        bg = props[p3][9]
        self.assertEqual(bg[0], 0)
        self.assertEqual([round(v, 4) for v in bg[1:]], [0.9768, 0.2298, 0.0, 0.5])   # un-premultiplied, clamped to sRGB
        self.assertEqual(props[sym][13]['fmt'], 1)                                       # AAAA: A8 coverage
        self.assertEqual(props[sym][14], ((0, (0, 1.0, 0.5, 0.0, 0.5)),))             # multiply colour as the A8 tint
        self.assertEqual(props[glyph][14], ((0, (0, 0.0, 0.0, 0.0, 1.0)),))           # a black status bar glyph, not white
        t = props[both][14]
        self.assertEqual((t[0][0], [round(v, 4) for v in t[0][1][1:]]), (0, [0.0, 0.5333, 1.0, 0.5]))   # tint x multiply
        self.assertEqual(props[rgba][14], ((1, (0, 0.5, 0.5, 0.5, 0.5)),))            # RGBA: role 1 multiply colour
        self.assertNotIn(14, props[plain])
        changed = {op[1]: op[2] for op in b[4] if op[0] == 'PROPS'}
        self.assertEqual(changed[both][14], ((0, (0, 0.0, 0.0, 1.0, 0.5)),))          # tint edited in place: sent again

    def test_shadows_ship_with_their_path(self):
        """a shadow goes out when layer +0x25 is above 0, with its colour (straight), radius, offset and path; values that
        cannot be read tile the ring; the +0x31.2 bit alone is no shadow"""
        m, out = self.run_driver('shadows')
        self.assertEqual(out[0], 'check 1')
        snap = [x for x in m if x[0] == 'SNAPSHOT'][0]
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        k = kids[ctx[5]]
        paths = [op for op in snap[4] if op[0] == 'PATH']
        self.assertEqual(len(paths), 1)
        s0 = props[k[0]][11]
        self.assertEqual([round(v, 3) for v in s0['color'][1:]], [0.125, 0.129, 0.133, 1.0])
        self.assertEqual((round(s0['opacity'], 4), s0['radius'], s0['offset'], s0['path']), (round(0x21 / 255, 4), 10.0, (0.0, 2.0), paths[0][1]))
        self.assertNotIn(24, props[k[0]])
        s1 = props[k[1]][11]
        self.assertEqual((s1['color'][1:], s1['opacity'], s1['radius'], s1['offset'], s1['path']), ((0.0, 0.0, 0.0, 1.0), 1.0, 3.0, (0.0, -3.0), '0' * 32))
        self.assertNotIn(11, props[k[2]]); self.assertNotIn(24, props[k[2]])
        for i in (3, 4, 5, 7):
            self.assertNotIn(11, props[k[i]], i)
            self.assertEqual(props[k[i]][24], ('shadow',), i)
        self.assertEqual([round(v, 4) for v in props[k[6]][11]['color'][1:]], [0.5, 0.0, 0.0, 0.5])
        # the path edited in place: the node and a new PATH go out again
        nxt = [x for x in m if x[0] == 'COMMIT']
        self.assertEqual(len(nxt), 1)
        np_ = [op for op in nxt[0][4] if op[0] == 'PATH']
        self.assertEqual(len(np_), 1)
        self.assertEqual(np_[0][3], (0, 0, 370, 0, 370, 90, 0, 90))
        self.assertEqual({op[1]: op[2] for op in nxt[0][4] if op[0] == 'PROPS'}[k[0]][11]['path'], np_[0][1])

    def test_shadow_hostile_pointers_and_values_tiled(self):
        """SEC-3365 F1-F3: a shadowPath that is no object, an object of another type, a path whose points or codes are shorter
        than its counts, and radii and offsets out of range: every one is tiled as "shadow", and nothing reads past an object
        (ASan in the driver)"""
        m, out = self.run_driver('shadowbad')
        self.assertEqual(out[0], 'check 1')
        snap = [x for x in m if x[0] == 'SNAPSHOT'][0]
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        k = kids[ctx[5]]
        self.assertEqual(len(k), 9)
        for i in range(9):
            self.assertNotIn(11, props[k[i]], i)
            self.assertEqual(props[k[i]][24], ('shadow',), i)
        self.assertEqual([op for op in snap[4] if op[0] == 'PATH'], [])

    def test_animation_values_checked_as_sent(self):
        m, out = self.run_driver('animbad')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        snap, = [x for x in m if x[0] == 'SNAPSHOT']
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        anims = {op[1]: op[3] for op in snap[4] if op[0] == 'ANIM'}
        n = kids[ctx[5]]
        self.assertEqual(props[n[0]][24], ('anim-spring',))   # f32 mass and stiffness 0
        self.assertEqual(props[n[1]][24], ('anim-spring',))   # f32 stiffness subnormal
        self.assertEqual(anims[n[2]]['timing'], tuple(struct.unpack('<4f', struct.pack('<4f', 0, 0.3, 1, 0.7))))   # x clamped
        self.assertEqual(props[n[3]][24], ('anim-timing',))   # key times going back
        self.assertEqual(props[n[4]][24], ('anim-timing',))   # a key time past 1
        self.assertNotIn(24, props[n[5]])
        self.assertEqual(anims[n[5]]['mass'], 1.0)

    def test_an_infinite_duration_travels_as_forever(self):
        # every anim-timing refusal on Wikipedia and Ice Cubes was a duration of HUGE_VAL (MEASURED 12-18, lab 5): any duration
        # past 1e30 now goes out as FLS1's forever, 1e38, as an endless repeat does; a spring's (its settling), NaN, -inf and a
        # finite negative stay refused
        m, out = self.run_driver('animforever')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        snap, = [x for x in m if x[0] == 'SNAPSHOT']
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        anims = {op[1]: op[3] for op in snap[4] if op[0] == 'ANIM'}
        n = kids[ctx[5]]
        forever = struct.unpack('<f', struct.pack('<f', 1e38))[0]
        for i in (0, 1, 5):
            self.assertNotIn(24, props[n[i]])
            self.assertEqual(anims[n[i]]['dur'], forever)
        self.assertEqual(anims[n[6]]['dur'], 0.25)
        for i in (2, 3, 4, 7):
            self.assertEqual(props[n[i]][24], ('anim-timing',))
            self.assertNotIn(n[i], anims)

    def test_corner_radii_animations_travel_in_fls1_corner_order(self):
        # Settings' grouped sections animate cornerRadii (n=8) as rows come and go; the values reach the viewer as group 8 has
        # them (TL, TR, BR, BL, each rx = ry); elliptical, short and out-of-range values stay refused and tile the node
        m, out = self.run_driver('animradii')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        snap, = [x for x in m if x[0] == 'SNAPSHOT']
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        anims = {op[1]: op[3] for op in snap[4] if op[0] == 'ANIM'}
        n = kids[ctx[5]]
        self.assertNotIn(24, props[n[0]])
        self.assertEqual((anims[n[0]]['kp'], anims[n[0]]['vals']),
                         ('cornerRadii', ((10.0, 10.0, 10.0, 10.0, 0.0, 0.0, 0.0, 0.0), (10.0,) * 8)))
        for i in (1, 2, 3, 4, 5):   # 5: sixteen equal values, refused by the count alone
            self.assertEqual(props[n[i]][24], ('anim-value',), i)
            self.assertNotIn(n[i], anims)

    def test_animation_budget_tiles_only_the_heavy_nodes(self):
        m, out = self.run_driver('animheavy')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])   # sent, not refused
        self.assertLessEqual(int(out[2].split()[1]), 2 << 20)
        snap, nxt = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        nodes = kids[ctx[5]]
        shipped = {op[1] for op in snap[4] if op[0] == 'ANIM'}
        tiled = [i for i in nodes if props.get(i, {}).get(24) == ('animations',)]
        self.assertTrue(shipped and tiled)
        self.assertEqual(set(nodes), shipped | set(tiled))
        self.assertEqual(list(nodes[:len(shipped)]), sorted(shipped, key=nodes.index))   # in walk order, until the budget is spent
        self.assertEqual(out[3], 'commit 1 skipped=0')
        again = {op[1] for op in nxt[4] if op[0] == 'ANIM'}
        self.assertTrue(again and again <= set(tiled))   # the next commit carries the next ones

    def test_an_unknown_gradient_type_stays_refused(self):
        # SEC-3491 F3: only axial and conic ship; any other type would make both decoders refuse the whole message
        m, out = self.run_driver('gradtype')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        snap = next(x for x in m if x[0] == 'SNAPSHOT')
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        unknown, axial = kids[ctx[5]]
        self.assertEqual(props[unknown][24], ('gradient',))
        self.assertNotEqual(props[unknown].get(19, {'type': 0})['type'], 9)
        self.assertEqual(props[unknown].get(19, {'stops': ()})['stops'], ())
        self.assertEqual(props[axial][19]['type'], 0)
        self.assertNotIn(24, props[axial])

    def test_corner_radii_uniform_and_per_corner_ship_others_tile_their_corners(self):
        m, out = self.run_driver('radii')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        self.assertEqual(out[2], 'radii per=2 ellip=1')
        snap = next(x for x in m if x[0] == 'SNAPSHOT')
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        u, top, four, el, bad, nan, neg, short, notvec, pill, other = kids[ctx[5]]
        self.assertEqual((props[pill][8], props[other].get(8)), ((0, 12.0, 15, 0), None))   # half the shorter side, and none
        self.assertEqual(props[u][8], (0, 9.0, 15, 0))
        # the Vector holds bottom-left, bottom-right, top-right, top-left; FLS1 wants top-left, top-right, bottom-right, bottom-left
        self.assertEqual(props[top][8], (1, [(12.0, 12.0), (12.0, 12.0), (0.0, 0.0), (0.0, 0.0)], 15, 0))
        self.assertEqual(props[four][8], (1, [(4.0, 4.0), (3.0, 3.0), (2.0, 2.0), (1.0, 1.0)], 15, 0))
        for n in (u, top, four):
            self.assertNotIn(24, props[n])
        for n in (el, bad, nan, neg, short, notvec):   # not shipped: group 8 keeps the layer's own cornerRadius (0 here), and the viewer fills the corner squares from the frame
            self.assertEqual(props[n][24], ('cornerRadii',))
            self.assertEqual(props[n].get(8, (0, 0.0, 15, 0)), (0, 0.0, 15, 0))   # the default is not sent

    def test_a_mask_that_changes_kind_is_named_again(self):
        m, out = self.run_driver('maskkind')
        self.assertEqual(out[0], 'check 1')
        first, second = [x[4] for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        box, old = next((op[1], op[2][12]) for op in first if op[0] == 'PROPS' and 12 in op[2])
        new = next(op[1] for op in second if op[0] == 'NODE')
        self.assertIn(('DROP', old), second)
        self.assertEqual([op[2][12] for op in second if op[0] == 'PROPS' and op[1] == box], [new])

    def test_whether_an_edge_between_two_pixels_is_drawn_soft_ships(self):
        """flag 32 (FLS1's edge antialiasing): the renderer draws the edges of such a layer by their share of the pixel, and any other's whole or not"""
        m, out = self.run_driver('soft')
        self.assertEqual(out[0], 'check 1')
        a, b = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        root = next(op[2] for op in a[4] if op[0] == 'CTX')
        kids = next(op[2] for op in a[4] if op[0] == 'KIDS' and op[1] == root)
        flags = {op[1]: op[2].get(7, 20) for op in a[4] if op[0] == 'PROPS'}
        self.assertEqual([flags[k] & 32 for k in kids], [32, 0, 0])   # two of the four sides only: not said
        self.assertEqual([(op[1], op[2]) for op in b[4] if op[0] == 'PROPS'], [(kids[1], {7: flags[kids[1]] | 32})])

    MODS_AT = (201, 437)

    def test_what_a_modifier_moves_is_said_as_it_was_drawn(self):
        """UIKit slides the pages of a push with presentation modifiers: the app writes the place into shared memory, no commit says it. The walk
        says what the next render will take, and after the render the feed says what it took"""
        m, out = self.run_driver('mods')
        self.assertEqual(out[0], 'check 1')
        self.assertEqual([x for x in out[1:] if not x.startswith('commit')], ['drawn 0 refs 0', 'drawn 1 refs 0', 'drawn 0 refs 0', 'drawn 1 refs 0', 'drawn 1 refs 0', 'left 3', ''])
        said = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        root = next(op[2] for op in said[0][4] if op[0] == 'CTX')
        page, back, odd, zoom = next(op[2] for op in said[0][4] if op[0] == 'KIDS' and op[1] == root)
        props = [{op[1]: op[2] for op in c[4] if op[0] == 'PROPS'} for c in said]
        first = props[0]
        self.assertEqual((first[page][1], first[page][6]), ((603, 437), 0.5))                  # in the place of its own, and seen though its own opacity is 0
        self.assertEqual(first[back][1], (171, 437))                                           # added to its own
        self.assertEqual((first[odd][1], first[odd].get(24)), (self.MODS_AT, None))             # one that is off changes nothing and cuts nothing
        self.assertEqual(first[zoom][4], (2, 0, 0, 2, 7, 9))
        self.assertEqual((said[1][2], props[1]), (1.1, {page: {1: (500, 437)}}))               # what was drawn, not what the app wrote since
        self.assertEqual((said[2][2], props[2]), (1.25, {page: {1: (450, 437)}}))              # after a commit: once it is walked again
        self.assertEqual((said[3][2], props[3]), (1.3, {page: {1: self.MODS_AT}}))             # off: its own again
        self.assertEqual((said[4][2], props[4]), (1.35, {odd: {24: ('modifier',)}}))            # a key path nobody reads, once it is on: the layer is cut
        self.assertEqual((said[5][2], props[5]), (1.4, {odd: {24: ()}}))                        # and gone with its modifier

    def test_a_modifier_also_sizes_turns_colours_and_shades(self):
        m, out = self.run_driver('modslook')
        self.assertEqual(out[0], 'check 1')
        said = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        root = next(op[2] for op in said[0][4] if op[0] == 'CTX')
        page, shade, soft, turned, added = next(op[2] for op in said[0][4] if op[0] == 'KIDS' and op[1] == root)
        props = [{op[1]: op[2] for op in c[4] if op[0] == 'PROPS'} for c in said]
        near = lambda got, want: self.assertTrue(len(got) == len(want) and all(abs(a - b) < 1e-3 for a, b in zip(got, want)), (got, want))
        near(props[0][page][4], (0.5, 0, 0, 2, 0, 0))
        self.assertEqual(props[0][page][3], 2)
        near(props[0][page][9][1:], (0.5, 0, 0, 0.5))                                           # as Core Animation holds it, and sent straight
        shadow = lambda p: (p[11]['opacity'], p[11]['radius'], *p[11]['offset'])
        near(shadow(props[0][shade]), (0.5, 8, 1, 2))                                          # though its own shadow is off
        self.assertEqual(props[0][soft][24], ('filters',))                                      # what it blurs by is not what the feed says of it
        near(props[0][turned][4], (0, 1, -1, 0, 0, 0))
        near(props[0][added][4], (0.5, 0, 0, 0.5, 5, 13))                                       # CATransform3DConcat(its own, the modifier's), no sum
        self.assertFalse(props[0][added].get(24))                                               # a capture's margin moves: nothing of it is drawn
        self.assertEqual(set(props[1]), {page, shade})
        near(props[1][page][4], (0.5, 0, 0, 3, 0, 0)); near(props[1][page][9][1:], (0.25, 0, 0, 1))
        near(shadow(props[1][shade]), (0.5, 4, 1, 2))
        self.assertEqual(set(props[-1]), {turned}, out)
        self.assertEqual(props[-1][turned][24], ('modifier',))

    def test_a_filters_input_that_a_modifier_moves_is_said_in_form_2(self):
        """The pages of a zoom blur and fade by the inputs of their filters. Form 2 says the list with the numbers that were drawn; a glass says
        itself another way, so its inputs stay a word; and form 1 has the word for all"""
        m, out, commits, k, props, _ = self._form('modsfilt2')
        self.assertEqual([props[k[i]].get(24) for i in range(5)], [('+filters',), ('+filters',), ('filters',), ('+filters',), ('+filters',)])
        blur = lambda x: (('gaussianBlur', {'inputRadius': x}),)
        self.assertEqual(props[k[0]][31], blur(6.0))                                            # its own number is 0, and the filter then no filter at all
        self.assertEqual(props[k[1]][31], (('luminanceCurveMap', {'inputValues': (1.5, 2.5, 3.5, 4.5, 5.5), 'inputRadius': 6.0}),))   # added to its own; one it did not have
        self.assertEqual([props[k[i]].get(31) for i in (2, 3)], [None, None])                    # switched off: a list with nothing in it, the default
        self.assertEqual(props[k[4]][31], blur(3.0))                                            # the modifier names no filter of the list
        self.assertFalse([p for p in props.values() if p.get(15) and p is not props[k[2]]])
        later = [(c[2], {k.index(op[1]): op[2] for op in c[4] if op[0] == 'PROPS'}) for c in commits[1:]]
        self.assertEqual(later, [(1.1, {0: {31: blur(4.0)}, 3: {31: blur(3.0)}}), (1.25, {0: {24: (), 31: ()}})], out)
        m, out, commits, k, props, _ = self._form('modsfilt1')
        self.assertEqual([set(props[k[i]].get(24)) for i in range(5)], [{'filters'}] * 5)
        self.assertFalse([p for c in commits for op in c[4] if op[0] == 'PROPS' for p in op[2] if p > 28])

    def test_modifiers_that_cannot_be_read_are_told(self):
        """the values lie in memory the app writes: a count, a place, a number or an object that is not what it should be is never followed"""
        for k in range(11):
            with self.subTest(case=k):
                m, out = self.run_driver('modsbad', args=(str(k),))
                self.assertEqual(out[0], 'check 1')
                said = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
                self.assertEqual(len(said), 1)
                root = next(op[2] for op in said[0][4] if op[0] == 'CTX')
                page = next(op[2] for op in said[0][4] if op[0] == 'KIDS' and op[1] == root)[0]
                props = next(op[2] for op in said[0][4] if op[0] == 'PROPS' and op[1] == page)
                self.assertEqual((props[1], props[24]), (self.MODS_AT, ('modifier',)))

    def test_hidden_parent_prunes_its_subtree(self):
        m, out = self.run_driver('prune')
        self.assertEqual(out[:3], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0'])
        a, b = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        ctx = {op[1]: op[2] for op in a[4] if op[0] == 'CTX'}
        kids = {op[1]: op[2] for op in a[4] if op[0] == 'KIDS'}
        self.assertEqual(set(ctx), {5})                                    # no host link below a hidden layer
        par, op0 = kids[ctx[5]]
        self.assertEqual((kids.get(par, ()), kids.get(op0, ())), ((), ()))   # no children walked
        self.assertEqual(len([op for op in a[4] if op[0] == 'NODE']), 3)
        first = [x for x in m if x[0] == 'RAWIMAGE']
        self.assertLess(m.index(first[0]), m.index(b))                    # pixels only once the parent is shown
        self.assertNotIn(first[0], m[:m.index(a)])
        kb = {op[1]: op[2] for op in b[4] if op[0] == 'KIDS'}
        self.assertEqual(len(kb[par]), 2)
        self.assertIn(9, {op[1] for op in b[4] if op[0] == 'CTX'})

    def test_spent_mesh_animations_are_left_out(self):
        """UIKit leaves a meshTransform spring (its `from` only, removed on completion, one pass) on each screen container. Once
        Core Animation has finished it (bit 9), it holds the layer's own meshTransform, nil, changes no pixel and is left out.
        Anything else about it keeps the node tiled."""
        m, out = self.run_driver('mesh')
        self.assertEqual(out[:5], ['check 1', 'commit 1 skipped=0', 'commit 1 skipped=0', 'commit 0 skipped=1', ''])
        snap, again = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        anims = {}
        for op in snap[4]:
            if op[0] == 'ANIM':
                anims.setdefault(op[1], []).append(op[3]['kp'])
        L = kids[ctx[5]]
        # meshTransform is a named key path (glass C: SDF elements match it), so a mesh animation that is not spent is refused for
        # its value (no Vector) where it was refused for its key path: tiled either way; 6 is another key path
        K, V, M, T = ('anim-keypath',), ('anim-value',), ('meshTransform',), ('anim-timing',)
        self.assertEqual([props[L[i]].get(24) for i in range(29)],
                         [None, M, V, ('anim-value', 'meshTransform'), V, V, K, None, V, None,
                          V, V, V, V, V, M, ('extension',), ('anim-kind',), None, V, ('animations',),
                          V, V, T, T, V, T, V, T])
        self.assertEqual(anims, {L[7]: ['opacity'], L[9]: ['transform.scale.xy']})   # a left-out one never travels
        redone = {op[1]: op[2] for op in again[4] if op[0] == 'PROPS'}
        self.assertEqual(sorted(redone), sorted([L[1], L[3], L[15]]))   # 1 asked again; 3 changed (its extension's words); 15's flags
        self.assertEqual([redone[L[i]].get(24, ()) for i in (1, 3, 15)], [(), (), ()])   # all drawn now
        self.assertFalse([op for op in again[4] if op[0] == 'ANIM'])

    def test_transitions_travel_as_kind_4(self):
        """A TransitionAnimation (DemoApp's root: a fade) goes as FLS1 kind 4 with no key path; a type or subtype this reader
        does not name, a filter or a progress outside [0, 1] keeps the node tiled."""
        m, out = self.run_driver('trans')
        self.assertEqual(out[:2], ['check 1', 'commit 1 skipped=0'])
        snap, = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        anims = {}
        for op in snap[4]:
            if op[0] == 'ANIM':
                anims.setdefault(op[1], []).append(op[3])
        L = kids[ctx[5]]
        (a0,), (a1,) = anims[L[0]], anims[L[1]]
        self.assertEqual((a0['kind'], a0['kp'], a0['type'], a0['subtype'], a0['start'], a0['end'], a0['filters'], a0['dur'], a0['fill'], a0['flags']),
                         (4, '', 'fade', '', 0.0, 1.0, 0, 0.25, 3, 8))
        self.assertEqual((a1['type'], a1['subtype'], a1['start'], a1['end']), ('push', 'fromLeft', 0.25, 0.75))
        self.assertNotIn(24, props[L[0]])
        self.assertNotIn(24, props[L[1]])
        self.assertEqual([props[L[i]].get(24) for i in range(2, 9)],
                         [('anim-transition',)] * 2 + [('anim-filter',)] * 2 + [('anim-value',)] * 3)
        self.assertEqual(sorted(anims), sorted([L[0], L[1]]))   # a tiled node carries none

    def test_animations_from_the_fixture(self):
        m, out = self.run_driver('anims')
        self.assertEqual(out[:4], ['check 1', 'commit 1 skipped=0', 'commit 0 skipped=0', 'commit 1 skipped=0'])
        snap, nxt = [x for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        anims = {}
        for op in snap[4]:
            if op[0] == 'ANIM':
                anims.setdefault(op[1], []).append((op[2], op[3]))
        L = kids[ctx[5]]
        forever = struct.unpack('<f', struct.pack('<f', 1e38))[0]
        (k0, a0), = anims[L[0]]
        self.assertEqual(k0, 'k0d92d0f5a57cb382')
        self.assertEqual((a0['kind'], a0['kp'], a0['vals'], a0['dur'], a0['repeat'], a0['flags'], a0['fill'], a0['timing'], a0['begin']),
                         (0, 'position.x', (60.0, 340.0), 2.0, forever, 1 | 8, 0, 'linear', 6320.25))
        (_, a1), = anims[L[1]]
        self.assertEqual((a1['kind'], a1['kp'], a1['mass'], a1['stiffness'], a1['damping'], a1['v0'], a1['timing']),
                         (2, 'position.x', 1.0, 100.0, 10.0, 0.0, 'linear'))
        self.assertAlmostEqual(a1['settle'], 1.4727, places=4)
        (_, a2), = anims[L[2]]
        self.assertEqual((a2['kp'], a2['vals'], a2['flags'], a2['fill'], a2['repeat']), ('position', ((-280.0, 0.0), (0.0, 0.0)), 2 | 8, 3, 0.0))
        self.assertEqual(a2['timing'], tuple(struct.unpack('<4f', struct.pack('<4f', 0.42, 0, 0.58, 1))))
        (_, a3), = anims[L[3]]
        self.assertEqual((a3['kp'], a3['vals']), ('backgroundColor', (('color', 0, 1.0, 0.0, 0.0, 0.5), ('color', 0, 0.0, 0.0, 1.0, 0.5))))  # straight
        (_, a4), = anims[L[4]]
        self.assertEqual(a4['kp'], 'transform.rotation.z')
        (_, a5), = anims[L[5]]
        self.assertEqual((a5['kind'], a5['kp'], a5['calc'], a5['vals'], a5['timings'], a5['path'], a5['rotation']),
                         (1, 'position', 0, ((60.0, 454.0), (340.0, 454.0), (200.0, 434.0)), (), '0' * 32, 0))
        self.assertEqual(len(a5['times']), 3)
        for i in range(6):
            self.assertNotIn(24, props[L[i]], i)                       # drawn: their animations travel
        self.assertEqual([props[L[i]].get(24) for i in (6, 7, 8)], [('anim-kind',), ('anim-keypath',), ('anim-value',)])
        for i in (6, 7, 8):
            self.assertNotIn(L[i], anims)                               # all or nothing: a tiled node carries none
        self.assertEqual([op for op in nxt[4] if op[0] in ('ANIM', 'UNANIM')], [('UNANIM', L[2], 'k4d803369c1c3ea7d')])

    def test_fields_groups_and_commits(self):
        m, out = self.run_driver('walk')
        self.assertEqual(out[:4], ['check 1', 'commit 1 skipped=0', 'commit 0 skipped=2', 'commit 1 skipped=3'])
        kinds = [x[0] for x in m]
        self.assertEqual(kinds, ['RAWIMAGE'] * 3 + ['SNAPSHOT', 'COMMIT'])   # images first, once per stream
        snap = m[3]
        props = {op[1]: op[2] for op in snap[4] if op[0] == 'PROPS'}
        nodes = {op[1]: op[2] for op in snap[4] if op[0] == 'NODE'}
        kids = {op[1]: op[2] for op in snap[4] if op[0] == 'KIDS'}
        ctx = {op[1]: op[2] for op in snap[4] if op[0] == 'CTX'}
        self.assertEqual(set(ctx), {5, 9})
        self.assertEqual(snap[3], 5)
        root = ctx[5]
        self.assertEqual(props[root][0], (0, 0, 402, 874))
        box, ur, nr, mk, sh, im1, im2, hl, s1, s2, s3, im3 = kids[root]
        b = props[box]
        self.assertEqual(b[0], (2, 3, 40, 30))
        self.assertEqual(b[1], (50, 60))
        self.assertEqual(b[2], (0, 1))
        self.assertEqual(b[3], 3)
        self.assertEqual(b[6], 0.2)
        self.assertEqual(b[7], 1 | 2 | 4 | 16)
        self.assertEqual(b[8], (0, 6.0, 15, 1))
        self.assertEqual(b[9], (0, 1.0, 0.5, 0.0, 0.5))
        self.assertEqual(b[4], (1, 0, 0, 1, 7, 0))   # a 2D affine travels as 6 values
        self.assertNotIn(24, b)
        self.assertEqual(props[ur][8], (0, 62.0, 15, 0))                   # uniform cornerRadii ship as corners
        self.assertNotIn(24, props[ur])
        self.assertEqual(props[nr][8], (1, [(62.0, 62.0), (0.0, 0.0), (62.0, 62.0), (62.0, 62.0)], 15, 0))   # per corner too
        self.assertNotIn(24, props[nr])
        mask = props[mk][12]
        self.assertTrue(mask and mask in nodes and mask not in kids[root])   # a mask node, not a child
        self.assertNotIn(24, props[mk])
        self.assertEqual(props[mask][9][4], 1.0)
        self.assertEqual(props[sh][11]['radius'], 3.0)                    # CALayer's defaults without an extension
        self.assertNotIn(24, props[sh])
        self.assertEqual(props[sh][2], (0, 0))
        self.assertNotIn(2, props[nr])                                     # (0.5, 0.5) is the default: not sent
        # images: converted to canonical pixels, hashed, contents point at them
        raws = {x[1]: x for x in m if x[0] == 'RAWIMAGE'}
        c1, c2 = props[im1][13], props[im2][13]
        r1, r2 = raws[c1['hash']], raws[c2['hash']]
        bgra = bytes((i * 9 + 1) & 0xff for i in range(24))
        rgba = b''.join(bytes((bgra[r * 12 + x * 4 + 2], bgra[r * 12 + x * 4 + 1], bgra[r * 12 + x * 4], bgra[r * 12 + x * 4 + 3]))
                        for r in range(2) for x in range(2))
        self.assertEqual(r1[2:], (0, 2, 2, rgba))
        self.assertEqual(c1['hash'], hashlib.sha256(b'FLI1\0' + struct.pack('<II', 2, 2) + rgba).digest()[:16].hex())
        self.assertEqual((c1['fmt'], c1['scale'], c1['gravity']), (0, 2.0, 5))   # CA gravity 2 (bottom) -> FLS1 5
        self.assertEqual(r2[2:], (1, 3, 1, bytes([0, 128, 255])))
        self.assertEqual(props[im2][14], ((0, (0, 1.0, 0.0, 0.0, 1.0)),))   # A8 tint
        c3 = props[im3][13]
        self.assertEqual(raws[c3['hash']][2:], (1, 2, 2, bytes(bgra[r * 12 + x * 4 + 3] for r in range(2) for x in range(2))))
        self.assertEqual((c3['fmt'], c3['scale']), (1, 2.0))
        self.assertNotIn(14, props[im3])                                   # no tint: A8 coverage draws white
        self.assertEqual(nodes[hl], 1)
        self.assertEqual(props[hl][22], 9)
        self.assertIn(ctx[9], nodes)
        # shapes: the path defined once by PATH, before the PROPS that name it
        paths = [op for op in snap[4] if op[0] == 'PATH']
        self.assertEqual(len(paths), 1)
        _, ph, verbs, floats = paths[0]
        self.assertEqual((verbs, floats), (bytes([0, 1, 1, 1, 4]), (0, 0, 10, 0, 10, 5, 0, 5)))
        body = bytes([5]) + verbs + bytes([8]) + struct.pack('<8f', *floats)
        self.assertEqual(ph, hashlib.sha256(b'FLP1' + body).digest()[:16].hex())
        self.assertLess(snap[4].index(paths[0]), min(i for i, op in enumerate(snap[4]) if op[0] == 'PROPS'))
        self.assertEqual(nodes[s1], 2)
        sp = props[s1][18]
        self.assertEqual((sp['path'], sp['fill'], sp['stroke'][4], sp['lineWidth'], sp['strokeEnd'], sp['miterLimit']),
                         (ph, (0, 0.5, 0.0, 0.0, 0.5), 0.0, 2.0, 1.0, 10.0))   # fill stored premultiplied, sent straight
        self.assertNotIn(24, props[s1])
        s2p = props[s2][18]
        self.assertEqual((s2p['rule_cap_join'][0], s2p['strokeStart'], s2p['dashes'], s2p['dashPhase']), (1, 0.25, (4.0, 1.5), 3.0))
        self.assertEqual((sp['rule_cap_join'][0], sp['strokeStart'], sp['dashes'], sp['dashPhase']), (0, 0.0, (), 0.0))
        self.assertNotIn(24, props[s2])
        self.assertEqual((props[s3][24], props[s3][18]['rule_cap_join'][0]), (('shapeProps',), 1))
        self.assertEqual(props[s3][18]['path'], '0' * 32)                  # no path: nothing drawn
        # the next commit: one opacity, no image again
        self.assertEqual(m[4][4], [('PROPS', box, {6: 1.0})])


if __name__ == '__main__':
    unittest.main()
