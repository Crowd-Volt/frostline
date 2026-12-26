"""Scene tap core (runtime/arm-genuine-ca/scene_tap.h, DESIGN-scene-stream phase A) compiled on the host with cc.

A C driver describes synthetic layer trees to the core, commit by commit, and writes the FLS1 frames to the ring file
exactly as DisplayHost does. This test reads the ring the way the host reader does and decodes every message with its own
small FLS1 decoder (docs/scene/FLS1.md: minimal varints, the groups the driver uses), then checks what the viewer would
see: a SNAPSHOT first, per-frame diffs that carry only the changed groups, a group back at its default resent as its
default, reparenting without a DROP, orphans dropped with their subtrees and masks, UNANIM with the key text, a forced
SNAPSHOT that resets everything, ring wrap and overrun, and the demand page's lease (no page: idle). No Apple frameworks."""
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HDR = HERE.parents[3] / 'runtime/arm-genuine-ca/scene_tap.h'
CC = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')

DRIVER = r'''
#include <stdio.h>
/* what the ring says of its reach when a byte of a record is written: later is too late for a reader */
#include <stdint.h>
#include <unistd.h>
static uint64_t reach_due; static int reach_late;
static ssize_t spied_pwrite(int fd, const void *b, size_t n, off_t at) {
    uint64_t w = 0; if (reach_due && at >= 4096 && (pread(fd, &w, 8, 40) != 8 || w << 16 >> 16 != reach_due)) reach_late++;
    return (pwrite)(fd, b, n, at);
}
#define pwrite(...) spied_pwrite(__VA_ARGS__)
#include "scene_tap.h"
static st_tap T; static st_ring R; static st_buf M;
static void put(void) { if (M.n) { if (st_ring_put(&R, M.p, M.n)) { fprintf(stderr, "ring put failed\n"); exit(3); } } }
/* one layer: geometry from (x, y, w, h), opacity, a name, kids by ident */
typedef struct { uint64_t ident; double x, y, w, h, op; const char *name; unsigned nk; uint64_t kids[8]; uint64_t mask; int anim; } L;
static uint32_t ids[64]; static uint64_t idents[64]; static unsigned nid; static int raise_mid;
static uint32_t idof(uint64_t ident) { for (unsigned i = 0; i < nid; i++) if (idents[i] == ident) return ids[i]; return 0; }
static void walk(L *ls, unsigned n, unsigned i, uint32_t ctx);
static L *find(L *ls, unsigned n, uint64_t ident) { for (unsigned i = 0; i < n; i++) if (ls[i].ident == ident) return &ls[i]; return NULL; }
static uint32_t visit(L *ls, unsigned n, L *l, uint32_t ctx) {
    uint32_t kid[8];
    for (unsigned k = 0; k < l->nk; k++) kid[k] = visit(ls, n, find(ls, n, l->kids[k]), ctx);
    uint32_t mask = l->mask ? visit(ls, n, find(ls, n, l->mask), ctx) : 0;
    uint64_t sig = st_fnv(ST_FNV0, &l->x, 5 * sizeof(double)) ^ (l->name ? st_fnv(ST_FNV0, l->name, strlen(l->name)) : 0) ^ l->mask ^ (uint64_t)l->anim;
    uint32_t id;
    if (raise_mid) T.snapshot = 1;                    /* what a ring write that fails during the walk does */
    if (st_node_begin(&T, ctx, l->ident, ST_K_LAYER, sig | 1, &id)) {
        st_buf *b = st_group(&T, ST_G_BOUNDS); st_rect(b, 0, 0, l->w, l->h);
        b = st_group(&T, ST_G_POSITION); st_f32(b, l->x); st_f32(b, l->y);
        if (l->op != 1) { b = st_group(&T, ST_G_OPACITY); st_f32(b, l->op); }
        if (l->name) { b = st_group(&T, ST_G_NAME); st_str(b, l->name, strlen(l->name)); }
        if (mask) { b = st_group(&T, ST_G_MASK); st_vu(b, mask); }
    }
    st_mask(&T, mask);
    st_kids(&T, kid, l->nk);
    if (l->anim) {   /* a basic opacity fade: kind 0, begin, duration .25, ... keyPath "opacity", from 0 to 1, linear */
        st_buf *a = st_anim(&T, l->anim == 1 ? "fade" : "fade2", l->anim == 1 ? 4 : 5);
        st_u8(a, 0); st_f64(a, 10.0); st_f32(a, 0.25); st_f32(a, 1); st_f64(a, 0); st_f32(a, 0); st_f32(a, 0); st_u8(a, 8); st_u8(a, 0);
        st_str(a, "opacity", 7); st_u8(a, 3); st_u8(a, 0); st_f32(a, 0); st_u8(a, 0); st_f32(a, 1); st_u8(a, 0);
        st_anim_done(&T);
    }
    st_node_end(&T, 1);
    if (nid < 64) { idents[nid] = l->ident; ids[nid++] = id; }
    return id;
}
static void commit(L *ls, unsigned n, double media) {
    st_commit_begin(&T, media);
    uint32_t root = visit(ls, n, &ls[0], 7);
    st_ctx_root(&T, 7, root);
    int r = st_commit_end(&T, 7, &M);
    if (r > 0) put();
    printf("commit %d ops=%u\n", r, T.nops);
}
#define POOL 14
static unsigned rn(unsigned *r, unsigned n) { *r = *r * 1103515245u + 12345u; return (*r >> 16) % n; }
typedef struct { int kind, up, mask; } C;   /* up: the parent's index (-1: not in the tree) */
static uint32_t churn_visit(const C *c, const int *order, int self) {
    uint32_t kid[POOL], id, mask = 0; unsigned nk = 0;
    for (int k = 0; k < POOL; k++) if (c[order[k]].up == self && !c[order[k]].mask) kid[nk++] = churn_visit(c, order, order[k]);
    for (int k = 0; k < POOL; k++) if (c[order[k]].up == self && c[order[k]].mask) mask = churn_visit(c, order, order[k]);
    if (st_node_begin(&T, 7, (uint64_t)self + 1, (unsigned)c[self].kind, st_mix(c[self].kind, mask) | 1, &id) && mask) { st_buf *b = st_group(&T, ST_G_MASK); st_vu(b, mask); }
    st_mask(&T, mask); st_kids(&T, kid, nk); st_node_end(&T, 1);
    return id;
}
static void churn_commit(unsigned *r, int deep, double media) {
    C c[POOL]; int order[POOL];
    for (int i = 0; i < POOL; i++) { int j = (int)rn(r, (unsigned)i + 1); order[i] = order[j]; order[j] = i; }
    for (int i = 0; i < POOL; i++) c[i] = (C){(int)rn(r, 3), -1, 0};
    int in = 2 + (int)rn(r, POOL - 1);
    for (int i = 1; i < in; i++) {
        int up = order[deep && rn(r, 4) ? i - 1 : (int)rn(r, (unsigned)i)], taken = 0;
        for (int k = 0; k < i; k++) taken |= c[order[k]].up == up && c[order[k]].mask;
        c[order[i]].up = up; c[order[i]].mask = !taken && !rn(r, 4);
    }
    c[order[0]].up = -2;
    st_commit_begin(&T, media);
    st_ctx_root(&T, 7, churn_visit(c, order, order[0]));
    if (st_commit_end(&T, 7, &M) <= 0) return;   /* the same tree again */
    put();
    /* what the tree is, for the test to compare: own address, parent's, kind, whether it is its parent's mask */
    printf("tree"); for (int i = 0; i < in; i++) printf(" %d:%d:%d:%d", order[i], c[order[i]].up, c[order[i]].kind, c[order[i]].mask); printf("\n");
}
int main(int argc, char **argv) {
    if (argc < 5) return 2;
    if (st_tap_init(&T)) return 2;
    if (st_ring_open(&R, argv[1], argv[2], (uint64_t)strtoull(argv[3], 0, 10), 42)) return 2;
    const char *scenario = argv[4];
    st_msg_hello(&M, 402, 874, 3, 1.5, 123456789ull, 1, "dev"); put();
    if (!strcmp(scenario, "basic")) {
        L a[] = {{1, 0, 0, 402, 874, 1, "root", 2, {2, 3}}, {2, 10, 20, 50, 60, 1, NULL, 0}, {3, 5, 5, 10, 10, 0.5, "x", 1, {4}}, {4, 1, 1, 2, 2, 1, NULL, 0}};
        commit(a, 4, 10.0);
        commit(a, 4, 10.016);                         /* nothing changed: no message */
        a[1].x = 11;                                  /* one position */
        commit(a, 4, 10.033);
        a[2].op = 1;                                  /* opacity back to its default: sent as 1 */
        commit(a, 4, 10.05);
        a[0].kids[1] = 4; a[2].nk = 0;                /* reparent 4 under the root, 3 loses its child but stays */
        a[0].nk = 3; a[0].kids[2] = 3;
        commit(a, 4, 10.066);
        a[0].nk = 1;                                  /* drop 4 and 3 (3 has no kids now) */
        commit(a, 4, 10.083);
    } else if (!strcmp(scenario, "subtree")) {
        L a[] = {{1, 0, 0, 402, 874, 1, NULL, 1, {2}}, {2, 0, 0, 10, 10, 1, NULL, 1, {3}, 5}, {3, 0, 0, 1, 1, 1, NULL, 1, {4}}, {4, 0, 0, 1, 1, 1, NULL, 0}, {5, 0, 0, 1, 1, 1, NULL, 0}};
        commit(a, 5, 1.0);
        a[0].nk = 0;                                  /* the whole subtree goes, mask included */
        commit(a, 5, 1.1);
    } else if (!strcmp(scenario, "anim")) {
        L a[] = {{1, 0, 0, 402, 874, 1, NULL, 0, {0}, 0, 1}};
        commit(a, 1, 1.0);
        a[0].anim = 2; commit(a, 1, 1.1);             /* key fade removed (UNANIM fade), fade2 added */
        a[0].anim = 0; commit(a, 1, 1.2);             /* UNANIM fade2 */
    } else if (!strcmp(scenario, "resnap")) {
        L a[] = {{1, 0, 0, 402, 874, 1, NULL, 1, {2}}, {2, 1, 2, 3, 4, 1, NULL, 0}};
        commit(a, 2, 1.0);
        T.snapshot = 1;                               /* a viewer asked: everything again */
        commit(a, 2, 1.1);
    } else if (!strcmp(scenario, "latch")) {
        L a[] = {{1, 0, 0, 402, 874, 1, NULL, 1, {2}}, {2, 1, 2, 3, 4, 1, NULL, 0}};
        commit(a, 2, 1.0);
        a[1].x = 5; raise_mid = 1; commit(a, 2, 1.1);  /* a write failed mid-walk: this one stays a COMMIT ... */
        raise_mid = 0; commit(a, 2, 1.2);             /* ... and the next is the SNAPSHOT */
    } else if (!strcmp(scenario, "tickend")) {
        uint64_t now = 1000000000ull;
        int a = st_tick_end(&T, 1, 0, now), b = st_tick_end(&T, 0, 1, now);
        printf("tick %d %d held=%d\n", a, b, st_held(&T, now + 1));
        int c = st_tick_end(&T, 0, 1, now);           /* strike 2 */
        int d = st_tick_end(&T, 1, 0, now + 11 * (uint64_t)ST_BACKOFF_NS);   /* clean long enough: strikes fade */
        printf("strike2 %d decay %d strikes=%u\n", c, d, T.strikes);
        int e = st_tick_end(&T, -1, 0, now), f = st_tick_end(&T, 0, 1, now), g = st_tick_end(&T, 0, 1, now);
        printf("off %d %d %d\n", e, f, g);
    } else if (!strcmp(scenario, "wrap")) {
        L a[] = {{1, 0, 0, 402, 874, 1, NULL, 0}};
        for (int i = 0; i < 2000; i++) { a[0].x = i; commit(a, 1, 1.0 + i / 60.0); }
    } else if (!strcmp(scenario, "reach")) {
        uint8_t m[3000] = {1}; uint64_t w = 0, h = 0; unsigned rnd = 7; int wraps = 0, wrong = 0;
        for (int i = 0; i < 4000; i++) {
            size_t n = 16 + rn(&rnd, 2900); reach_due = R.head + st_ring_cost(&R, n); wraps += st_ring_cost(&R, n) > 4 + n;
            if (st_ring_put(&R, m, n) || R.head != reach_due) wrong++;
        }
        if (pread(R.fd, &w, 8, 40) != 8 || pread(R.fd, &h, 8, 16) != 8) return 5;
        printf("late %d wrong %d wraps %d mark %llx reach-head %lld\n", reach_late, wrong, wraps >= 4, (unsigned long long)(w >> 48), (long long)((w << 16 >> 16) - h));
    } else if (!strcmp(scenario, "churn")) {
        /* an app that rebuilds its tree: every commit is another random tree over a few addresses, so a freed layer's address
         * comes back as another layer, of any kind, anywhere, as a child or a mask (walk order as stq_layer's) */
        unsigned rnd = (unsigned)strtoul(argv[5], 0, 10); int deep = atoi(argv[6]);
        for (int i = 0; i < 400; i++) churn_commit(&rnd, deep, 1.0 + i / 60.0);
    } else if (!strcmp(scenario, "image")) {
        uint8_t px[2 * 3 * 4]; for (int i = 0; i < 24; i++) px[i] = (uint8_t)(i * 7);
        uint8_t h[16]; st_image_hash(0, 2, 3, px, sizeof px, h);
        if (st_msg_rawimage(&M, h, 0, 2, 3, px)) return 4;
        put();
        for (int i = 0; i < 16; i++) { printf("%02x", h[i]); }
        printf("\n");
    } else if (!strcmp(scenario, "limits")) {
        /* back-off: two refusals rest, the third turns the tap off */
        uint64_t now = 5000000000ull;
        printf("held %d\n", st_held(&T, now));
        int off1 = st_refused(&T, now); printf("refused1 off=%d held=%d later=%d snap=%d\n", off1, st_held(&T, now + 1), st_held(&T, now + ST_BACKOFF_NS), T.snapshot);
        int off2 = st_refused(&T, now); int off3 = st_refused(&T, now); printf("off %d %d\n", off2, off3);
        /* ids restart at every SNAPSHOT: 300 snapshots of 100 layers keep the id table at its first size */
        L big[100]; for (unsigned i = 0; i < 100; i++) big[i] = (L){i + 1, i, 0, 1, 1, 1, NULL, 0};
        big[0].nk = 8; for (unsigned k = 0; k < 8; k++) big[0].kids[k] = k + 2;
        for (int i = 0; i < 300; i++) { T.snapshot = 1; nid = 0; commit(big, 100, 2.0 + i); }
        printf("ids next=%u cap=%u\n", T.next_id, T.byid_cap);
        /* the ring refuses a hard link and a FIFO, and a refused open leaves no fd behind */
        char lnk[600], fifo[600]; snprintf(lnk, sizeof lnk, "%s.lnk", argv[1]); snprintf(fifo, sizeof fifo, "%s.fifo", argv[1]);
        if (link(argv[1], lnk) || mkfifo(fifo, 0600)) return 5;
        int before = open("/dev/null", O_RDONLY); close(before);
        st_ring r2; int a1 = st_ring_open(&r2, lnk, NULL, 4096, 1), a2 = st_ring_open(&r2, fifo, NULL, 4096, 1);
        int after = open("/dev/null", O_RDONLY); close(after);
        printf("ring link=%d fifo=%d fds_leaked=%d\n", a1, a2, after != before);
        unlink(lnk); unlink(fifo);
    } else if (!strcmp(scenario, "demand")) {
        st_demand d = {.fd = -1}; uint64_t now = 1000000000ull;
        char line[64];
        while (fgets(line, sizeof line, stdin)) {   /* "tick <ns>" polls the page */
            unsigned long long ns; if (sscanf(line, "tick %llu", &ns) != 1) continue;
            d.next_check = 0; int r = st_demand_poll(&d, argv[5], now + ns);
            printf("%d why=%d\n", r, st_demand_refusal(&d)); fflush(stdout);   /* why: a refusal not told yet */
        }
    } else if (!strcmp(scenario, "places")) {   /* "tick <ns> <epoch> <head>": polls the page, then the slowest reader's position */
        st_demand d = {.fd = -1}; char line[96];
        while (fgets(line, sizeof line, stdin)) {
            unsigned long long ns, epoch, head; if (sscanf(line, "tick %llu %llu %llu", &ns, &epoch, &head) != 3) continue;
            d.next_check = 0; int r = st_demand_poll(&d, argv[5], ns); st_ring ring = {.fd = -1, .tick = -1, .epoch = epoch, .head = head, .cap = 32u << 20};
            st_demand_slowest(&d, &ring, ns);
            if (argc > 6) printf("%d form %d\n", r, st_demand_form(&d, ns));
            else if (d.behind) printf("%d %llu\n", r, (unsigned long long)d.slowest); else printf("%d none\n", r);
            fflush(stdout);
        }
    } else if (!strcmp(scenario, "room")) {   /* "<cap> <head> <unread> <n> <keep>": what a record costs, and whether a picture may go */
        char line[128];
        while (fgets(line, sizeof line, stdin)) {
            unsigned long long cap, head, unread, n, keep; if (sscanf(line, "%llu %llu %llu %llu %llu", &cap, &head, &unread, &n, &keep) != 5) continue;
            st_ring ring = {.fd = -1, .tick = -1, .epoch = 1, .head = head, .cap = cap}; st_demand d = {.fd = -1};
            int none = st_demand_room(&d, &ring, n, keep); d.behind = 1; d.slowest = head - unread;
            uint64_t off = head % cap; printf("%llu %d %d\n", (off + 4 + n > cap ? cap - off : 0) + 4 + n, st_demand_room(&d, &ring, n, keep), none);
        }
    }
    st_msg_bye(&M, "device"); put();
    st_ring_close(&R);
    return 0;
}
'''


class Reader:
    """FLS1 decoder for what the driver sends (docs/scene/FLS1.md)."""

    def __init__(self, b):
        self.b, self.i = b, 0

    def u8(self):
        self.i += 1
        return self.b[self.i - 1]

    def take(self, n):
        self.i += n
        return self.b[self.i - n:self.i]

    def u32(self):
        return struct.unpack('<I', self.take(4))[0]

    def f32(self):
        return struct.unpack('<f', self.take(4))[0]

    def f64(self):
        return struct.unpack('<d', self.take(8))[0]

    def vu(self):
        v = s = 0
        start = self.i
        while True:
            c = self.u8()
            v |= (c & 0x7f) << s
            s += 7
            if not c & 0x80:
                break
        assert self.i - start == 1 or self.b[self.i - 1] != 0, 'non-minimal varint'
        return v

    def str(self):
        return self.take(self.vu()).decode('utf-8')

    def color(self):
        return (self.u8(),) + tuple(round(self.f32(), 4) for _ in range(4))


def group(r, bit):
    if bit == 0:
        return tuple(r.f32() for _ in range(4))
    if bit in (1, 2):
        return (r.f32(), r.f32())
    if bit in (3, 6):
        return round(r.f32(), 4)
    if bit in (4, 5):
        return tuple(r.f32() for _ in range(r.u8()))
    if bit in (7, 12, 22):
        return r.vu()
    if bit == 8:
        mode = r.u8()
        rad = r.f32() if mode == 0 else [(r.f32(), r.f32()) for _ in range(4)]
        return (mode, rad, r.u8(), r.u8())
    if bit == 9:
        return r.color()
    if bit == 21:
        return r.str()
    if bit in (13, 29):   # 29, form 2: the picture that is waited for, or one that stands in
        kind = r.u8()
        if kind == 0:
            return 0
        assert kind == 1, 'image contents only'
        return {'hash': r.take(16).hex(), 'w': r.vu(), 'h': r.vu(), 'fmt': r.u8(), 'scale': r.f32(),
                'rect': tuple(r.f32() for _ in range(4)), 'center': tuple(r.f32() for _ in range(4)),
                'gravity': r.u8(), 'filters': (r.u8(), r.u8()), 'flags': r.u8()}
    if bit == 18:
        return {'path': r.take(16).hex(), 'fill': r.color(), 'stroke': r.color(), 'lineWidth': r.f32(), 'strokeStart': r.f32(),
                'strokeEnd': r.f32(), 'rule_cap_join': (r.u8(), r.u8(), r.u8()), 'miterLimit': r.f32(),
                'dashes': tuple(r.f32() for _ in range(r.u8())), 'dashPhase': r.f32()}
    if bit == 14:
        return tuple((r.u8(), r.color()) for _ in range(r.u8()))
    if bit == 24:
        return tuple(r.str() for _ in range(r.u8()))
    if bit == 10:
        return (r.f32(), r.color())
    if bit == 11:
        return {'color': r.color(), 'opacity': r.f32(), 'radius': r.f32(), 'offset': (r.f32(), r.f32()), 'path': r.take(16).hex()}
    if bit in (15, 16, 17, 31):   # 31, form 2: every filter, in full
        return filters(r)
    if bit == 30:   # form 2: a mesh that moves the lines of a grid: (from, to) of each across, then of each down
        nx = r.u8()
        ny = r.u8() if nx else 0
        return tuple(tuple((r.f32(), r.f32()) for _ in range(n)) for n in (nx, ny)) if nx else 0
    if bit == 20:   # a layer's own clock
        return (r.f64(), r.f32(), r.f64())
    if bit == 28:   # form 2: the effect of an SDF layer; or what the phone drew of a glass (scene_glass.h)
        return (r.str(), {r.str(): fvalue(r) for _ in range(r.u8())})
    if bit == 32:   # form 2: contentsTransform
        return tuple(r.f32() for _ in range(6))
    if bit == 26:
        return {'group': r.str(), 'scale': r.f32(), 'flags': r.u8()}
    if bit == 27:
        return {'source': r.vu(), 'flags': r.u8()}
    if bit == 19:
        kind, n = r.u8(), r.u8()
        return {'type': kind, 'stops': tuple((r.color(), r.f32()) for _ in range(n)), 'points': tuple(r.f32() for _ in range(4))}
    raise AssertionError('group %d not used by the driver' % bit)


def fvalue(r):
    """FLS1 5.3 `value`"""
    t = r.u8()
    if t == 0:
        return r.f32()
    if t == 1:
        return tuple(r.f32() for _ in range(r.u8()))
    if t == 2:
        return r.color()
    if t == 3:
        return r.take(16).hex()
    if t == 4:
        return r.str()
    if t == 5:
        return tuple(r.f32() for _ in range(r.u8()))
    if t == 6:
        return r.vu()
    raise AssertionError('filter value type %d' % t)


def filters(r):
    """FLS1 5.3 `filters`: ((type, {param: value}), ...)"""
    out = []
    for _ in range(r.u8()):
        ty = r.str()
        out.append((ty, {r.str(): fvalue(r) for _ in range(r.u8())}))
    return tuple(out)


def aval(r):
    t = r.u8()
    if t == 0:
        return r.f32()
    if t == 1:
        return tuple(r.f32() for _ in range(r.u8()))
    if t == 2:
        return ('color', r.u8(), r.f32(), r.f32(), r.f32(), r.f32())
    if t == 3:
        return ('mat',) + tuple(r.f32() for _ in range(r.u8()))
    raise AssertionError('aval type %d not used' % t)


def timing(r):
    return 'linear' if r.u8() == 0 else tuple(r.f32() for _ in range(4))


def anim(r):
    """FLS1 5.4 `anim` as a dict (kinds 0 basic, 1 keyframe, 2 spring, 4 transition, 5 match-property, 6 match-move)."""
    d = dict(kind=r.u8(), begin=r.f64(), dur=r.f32(), speed=r.f32(), off=r.f64(), repeat=r.f32(), repeat_dur=r.f32(),
             flags=r.u8(), fill=r.u8(), kp=r.str())
    if d['kind'] in (0, 2):
        present = r.u8()
        d['vals'] = tuple(aval(r) for bit in (1, 2, 4) if present & bit)
        d['present'] = present
        d['timing'] = timing(r)
        if d['kind'] == 2:
            d.update(mass=r.f32(), stiffness=r.f32(), damping=r.f32(), v0=r.f32(), overdamp=r.u8(), settle=r.f32())
    elif d['kind'] == 1:
        d['calc'] = r.u8()
        d['vals'] = tuple(aval(r) for _ in range(r.vu()))
        d['times'] = tuple(r.f32() for _ in range(r.vu()))
        d['timings'] = tuple(timing(r) for _ in range(r.vu()))
        d['path'] = r.take(16).hex()
        d['rotation'] = r.u8()
    elif d['kind'] == 4:
        d.update(type=r.str(), subtype=r.str(), start=r.f32(), end=r.f32(), filters=r.u8())
    elif d['kind'] == 5:
        d.update(source=r.vu(), source_ctx=r.vu())
        d['keys'] = tuple(r.str() for _ in range(r.u8()))
        d['match_flags'] = r.u8()
    elif d['kind'] == 6:
        d.update(source=r.vu(), source_ctx=r.vu())
        d['points'] = tuple((r.f32(), r.f32()) for _ in range(r.vu()))
        d['move_flags'] = r.u8()
    else:
        raise AssertionError('anim kind %d not used' % d['kind'])
    return d


def ops(r, n):
    out = []
    for _ in range(n):
        op = r.u8()
        if op == 1:
            out.append(('CTX', r.vu(), r.vu()))
        elif op == 2:
            out.append(('CTXDROP', r.vu()))
        elif op == 3:
            out.append(('NODE', r.vu(), r.u8(), r.vu()))
        elif op == 4:
            out.append(('DROP', r.vu()))
        elif op == 5:
            nid, k = r.vu(), r.vu()
            out.append(('KIDS', nid, tuple(r.vu() for _ in range(k))))
        elif op == 6:
            nid, mask = r.vu(), r.vu()
            out.append(('PROPS', nid, {b: group(r, b) for b in range(33) if mask >> b & 1}))
        elif op == 7:
            h = r.take(16).hex()
            verbs = bytes(r.take(r.vu()))
            out.append(('PATH', h, verbs, tuple(round(r.f32(), 4) for _ in range(r.vu()))))
        elif op == 8:
            nid, key = r.vu(), r.str()
            out.append(('ANIM', nid, key, anim(r)))
        elif op == 9:
            out.append(('UNANIM', r.vu(), r.str()))
        else:
            raise AssertionError('op %d' % op)
    return out


def messages(frames):
    out = []
    for f in frames:
        n = struct.unpack('>I', f[:4])[0]
        assert n == len(f) - 4
        tag, r = f[4], Reader(f[5:])
        if tag == 0x10:
            out.append(('HELLO', struct.unpack('<HH', r.take(4)), r.f32(), r.f32(), r.f32(), r.f64(), struct.unpack('<Q', r.take(8))[0], r.vu(), r.str()))
        elif tag in (0x11, 0x12):
            seq, media = r.u32(), r.f64()
            disp = r.vu() if tag == 0x11 else None
            out.append(('SNAPSHOT' if tag == 0x11 else 'COMMIT', seq, round(media, 3), disp, ops(r, r.vu())))
        elif tag == 0x16:
            out.append(('BYE', r.str()))
        elif tag == 0x1f:
            h, fmt, w, hh = r.take(16), r.u8(), r.vu(), r.vu()
            out.append(('RAWIMAGE', h.hex(), fmt, w, hh, bytes(r.take(w * hh * (1 if fmt == 1 else 4)))))
        else:
            raise AssertionError('tag %x' % tag)
        assert r.i == len(r.b), 'trailing bytes in tag %x' % tag
    return out


def read_ring(path, start=0):
    """the host reader: header, then records from `start`; returns (frames, head, lost)"""
    b = Path(path).read_bytes()
    magic, ver, epoch, head, cap, _check = struct.unpack('<IIQQQQ', b[:40])
    assert (magic, ver, epoch) == (0x52534C46, 1, 42)
    frames, pos = [], start
    lost = head - pos > cap
    if lost:
        return [], head, True
    while pos < head:
        off = pos % cap
        if off + 4 > cap:
            pos += cap - off
            continue
        n = struct.unpack('<I', b[4096 + off:4100 + off])[0]
        if n == 0:
            pos += cap - off
            continue
        frames.append(b[4100 + off:4100 + off + n])
        pos += 4 + n
    assert pos == head
    return frames, head, False


@unittest.skipUnless(CC, 'no C compiler')
class SceneTap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='scene-tap-')
        src = os.path.join(cls.tmp, 'driver.c')
        Path(src).write_text(DRIVER)
        cls.exe = os.path.join(cls.tmp, 'driver')
        subprocess.run([CC, '-std=c11', '-D_GNU_SOURCE', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-missing-field-initializers',
                        '-fsanitize=address,undefined', '-I', str(HDR.parent), src, '-o', cls.exe], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_scenario(self, name, cap=1 << 20, stdin=None, extra=()):
        ring, tick = os.path.join(self.tmp, name + '.fls1'), os.path.join(self.tmp, name + '.tick')
        p = subprocess.run([self.exe, ring, tick, str(cap), name, *extra], input=stdin, capture_output=True, text=True, check=True)
        return ring, tick, p.stdout

    def scenario(self, name, cap=1 << 20):
        ring, tick, out = self.run_scenario(name, cap)
        frames, head, lost = read_ring(ring)
        self.assertFalse(lost)
        self.assertEqual(struct.unpack('<Q', Path(tick).read_bytes())[0], head)
        return messages(frames), out

    def test_basic_diffs(self):
        m, _ = self.scenario('basic')
        self.assertEqual(m[0][0], 'HELLO')
        self.assertEqual(m[0][1:5], ((1, 1), 402.0, 874.0, 3.0))
        snap = m[1]
        self.assertEqual((snap[0], snap[1], snap[3]), ('SNAPSHOT', 1, 7))
        kinds = [o[0] for o in snap[4]]
        self.assertEqual(kinds.count('NODE'), 4)
        self.assertIn(('CTX', 7, 4), snap[4])  # the root is created last (children first)
        props = {o[1]: o[2] for o in snap[4] if o[0] == 'PROPS'}
        self.assertEqual(props[4][21], 'root')
        self.assertEqual(props[3][6], 0.5)
        self.assertNotIn(6, props[1])  # opacity 1 is the default: not sent
        # ids follow the walk (children first): ident 2 -> 1, 4 -> 2, 3 -> 3, the root 1 -> 4
        # the unchanged commit sent nothing; the next one is seq 2 with one PROPS: position only
        c = m[2]
        self.assertEqual((c[0], c[1], c[2]), ('COMMIT', 2, 10.033))
        self.assertEqual(c[4], [('PROPS', 1, {1: (11.0, 20.0)})])  # only the group that changed
        # opacity back to 1: resent as the default
        self.assertEqual(m[3][4], [('PROPS', 3, {6: 1.0})])
        # reparenting: KIDS only, no DROP, no NODE
        c = m[4][4]
        self.assertNotIn('DROP', [o[0] for o in c])
        self.assertNotIn('NODE', [o[0] for o in c])
        self.assertIn(('KIDS', 4, (1, 2, 3)), c)
        self.assertIn(('KIDS', 3, ()), c)
        # the root lists only 2: 1 and 3 are dropped
        c = m[5][4]
        self.assertEqual(sorted(o for o in c if o[0] == 'DROP'), [('DROP', 2), ('DROP', 3)])
        self.assertIn(('KIDS', 4, (1,)), c)
        self.assertEqual(m[-1], ('BYE', 'device'))
        self.assertEqual([x[1] for x in m if x[0] in ('SNAPSHOT', 'COMMIT')], [1, 2, 3, 4, 5])

    def test_subtree_and_mask_drop(self):
        m, _ = self.scenario('subtree')
        snap = m[1][4]
        props = {o[1]: o[2] for o in snap if o[0] == 'PROPS'}
        mask_node = [n for n, p in props.items() if 12 in p]
        self.assertEqual(len(mask_node), 1)
        drops = sorted(o[1] for o in m[2][4] if o[0] == 'DROP')
        self.assertEqual(len(drops), 4)  # node 2, its child 3, grandchild 4 and its mask 5; the root stays
        root = [o for o in snap if o[0] == 'CTX'][0][2]
        self.assertNotIn(root, drops)

    def test_a_tree_rebuilt_over_the_same_addresses(self):
        """After every commit the viewer holds the app's tree and nothing else: no node left over, none under two parents.
        (Wikipedia, lab 8: a layer freed and its address taken by one of another kind left its children behind, and the host
        refused the scene 15 times in one scroll.)"""
        for deep in (0, 1):
            for seed in range(12):
                ring, _, out = self.run_scenario('churn', 1 << 22, extra=(str(seed), str(deep)))
                trees = [[tuple(map(int, n.split(':'))) for n in line.split()[1:]] for line in out.splitlines() if line.startswith('tree')]
                nodes, root, seen = {}, 0, 0
                for msg in messages(read_ring(ring)[0]):
                    if msg[0] not in ('SNAPSHOT', 'COMMIT'):
                        continue
                    for op in msg[4]:
                        if op[0] == 'NODE':
                            nodes[op[1]] = {'kind': op[2], 'kids': (), 'mask': 0}
                        elif op[0] == 'DROP':
                            del nodes[op[1]]
                        elif op[0] == 'KIDS':
                            nodes[op[1]]['kids'] = op[2]
                        elif op[0] == 'PROPS':
                            nodes[op[1]]['mask'] = op[2].get(12, nodes[op[1]]['mask'])
                        elif op[0] == 'CTX':
                            root = op[2]

                    def shape(i):
                        n = nodes[i]
                        return (n['kind'], tuple(shape(k) for k in n['kids']), shape(n['mask']) if n['mask'] else None)

                    tree = trees[msg[1] - 1]

                    def want(at, kind):
                        under = [(n[3], want(n[0], n[2])) for n in tree if n[1] == at]
                        return (kind, tuple(w for mask, w in under if not mask), next((w for mask, w in under if mask), None))
                    where = 'seed %d deep %d commit %d' % (seed, deep, msg[1])
                    self.assertEqual(len(nodes), len(tree), where)
                    self.assertEqual(shape(root), want(tree[0][0], tree[0][2]), where)
                    seen += 1
                self.assertGreater(seen, 300)

    def test_animations(self):
        m, _ = self.scenario('anim')
        short = [(o[0], o[1], o[2], (o[3]['dur'], o[3]['kp'], o[3]['vals'])) if o[0] == 'ANIM' else o for o in m[1][4]]
        self.assertIn(('ANIM', 1, 'fade', (0.25, 'opacity', (0.0, 1.0))), short)
        c = m[2][4]
        self.assertIn(('UNANIM', 1, 'fade'), c)
        c = [(o[0], o[1], o[2], (o[3]['dur'], o[3]['kp'], o[3]['vals'])) if o[0] == 'ANIM' else o for o in c]
        self.assertIn(('ANIM', 1, 'fade2', (0.25, 'opacity', (0.0, 1.0))), c)
        self.assertEqual(m[3][4], [('UNANIM', 1, 'fade2')])

    def test_forced_snapshot_resets(self):
        m, _ = self.scenario('resnap')
        self.assertEqual([x[0] for x in m[1:3]], ['SNAPSHOT', 'SNAPSHOT'])
        a, b = m[1][4], m[2][4]
        self.assertEqual(len([o for o in b if o[0] == 'NODE']), 2)
        self.assertEqual(len(a), len(b))
        self.assertEqual({o[1] for o in b if o[0] == 'NODE'}, {1, 2},
                         'a SNAPSHOT re-declares every id: ids restart at 1 (the id table never grows past a stream)')

    def test_snapshot_latched_at_commit_start(self):
        m, _ = self.scenario('latch')
        tags = [(x[0], len(x[4])) for x in m if x[0] in ('SNAPSHOT', 'COMMIT')]
        self.assertEqual([t for t, _ in tags], ['SNAPSHOT', 'COMMIT', 'SNAPSHOT'],
                         'a flag raised during the walk asks for the next commit and never relabels the current delta')
        self.assertEqual(tags[1][1], 1)
        self.assertEqual(tags[2][1], tags[0][1])

    def test_failed_ring_write_is_a_strike(self):
        _r, _t, out = self.run_scenario('tickend')
        lines = [x for x in out.splitlines() if not x.startswith('commit')]
        self.assertEqual(lines, ['tick 0 1 held=1', 'strike2 1 decay 0 strikes=0', 'off 1 1 -1'])

    def test_limits_backoff_ids_and_ring_open(self):
        _ring, _tick, out = self.run_scenario('limits')
        lines = [x for x in out.splitlines() if not x.startswith('commit')]
        self.assertEqual(lines, ['held 0', 'refused1 off=0 held=1 later=0 snap=1', 'off 0 1',
                                 'ids next=10 cap=8192', 'ring link=-1 fifo=-1 fds_leaked=0'])

    def test_ring_wrap_and_overrun(self):
        ring, _tick, _ = self.run_scenario('wrap', cap=4096)
        b = Path(ring).read_bytes()
        head, cap = struct.unpack('<QQ', b[16:32])
        self.assertGreater(head, 4 * cap)
        _, _, lost = read_ring(ring, 0)
        self.assertTrue(lost)  # a reader at 0 fell behind
        small_ring = ring + '.small'
        shutil.copyfile(ring, small_ring)
        ring = small_ring
        # a reader near the head sees whole frames across the wrap: walk back from the newest record is not possible, so
        # replay the writer's record boundaries from a fresh run with a big ring and compare the tail
        ring2, _t2, _ = self.run_scenario('wrap', cap=1 << 20)
        all_frames, head2, _ = read_ring(ring2)
        self.assertEqual(head2 > 0, True)
        msgs = messages(all_frames)
        self.assertEqual([x[1] for x in msgs if x[0] == 'COMMIT'][-1], 2000)
        # every record start position of the big ring maps into the small one: check the last few decode identically
        # recompute the small ring's positions with the same wrap rule
        p, small = 0, []
        for f in all_frames:
            off = p % cap
            if off + 4 + len(f) > cap:
                p += cap - off
            small.append((p, f))
            p += 4 + len(f)
        self.assertEqual(p, head)
        for p0, f in small[-5:]:
            frames, _, lost = read_ring(ring, p0)
            self.assertFalse(lost)
            self.assertEqual(frames[0], f)

    def test_rawimage_hash(self):
        ring, _t, out = self.run_scenario('image')
        frames, _, _ = read_ring(ring)
        m = messages(frames)
        img = [x for x in m if x[0] == 'RAWIMAGE'][0]
        px = bytes((i * 7) & 0xff for i in range(24))
        import hashlib
        want = hashlib.sha256(b'FLI1' + bytes([0]) + struct.pack('<II', 2, 3) + px).digest()[:16].hex()
        self.assertEqual((img[1], img[2], img[3], img[4], img[5]), (want, 0, 2, 3, px))
        self.assertEqual(out.strip(), want)

    def places_page(self, *places, beat=1):
        """a demand page with these (reader, epoch, position) in its places; None leaves one free, 'torn' breaks its check"""
        def check(*words):
            h = 0xcbf29ce484222325
            for w in words:
                h = ((h ^ w) * 0x9e3779b97f4a7c15) & (2**64 - 1)
                h ^= h >> 29
            return h
        w0 = 0x44534C46 | (1 << 32)
        b = bytearray(4096)
        struct.pack_into('<QQQQ', b, 0, w0, 0, beat, check(w0, 0, beat))
        for i, p in enumerate(places):
            if p:
                words = (*p[:3], 1)
                struct.pack_into('<QQQQQ', b, 64 + 64 * i, *words, check(*words) ^ ('torn' in p))
        return bytes(b)

    def test_the_slowest_reader_that_still_reads(self):
        """which reader's place the pictures wait for: the furthest back of this ring's that is not late, else the furthest ahead"""
        page, s, e = os.path.join(self.tmp, 'places.demand'), 1_000_000_000, 42
        cmd = [self.exe, os.path.join(self.tmp, 'p.fls1'), os.path.join(self.tmp, 'p.tick'), str(1 << 20), 'places', page]

        def run(*steps):   # (page or None to leave it, seconds, head[, the ring's epoch]); 'sleep': no tick until the next step
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            out, last, asleep = [], None, False

            def tick(at, head, ring=e):
                p.stdin.write('tick %d %d %d\n' % (s + round(at * s), ring, head))
                p.stdin.flush()
                return p.stdout.readline().split()[1]
            for step in steps:
                if step == 'sleep':
                    asleep = True
                    continue
                b, at, head, *ring = step
                while last and not asleep and at - last[0] > .02:   # a phone ticks sixty times a second
                    last = (last[0] + .0166, *last[1:])
                    tick(*last)
                if b is not None:
                    Path(page).write_bytes(b)
                    os.chmod(page, 0o644)
                last, asleep = (at, head, *ring), False
                out.append(tick(*last))
            p.stdin.close()
            p.wait(timeout=30)
            p.stdout.close()
            return out
        P = self.places_page
        self.assertEqual(run((P(), 0, 9000)), ['none'])                                     # a host that writes no places
        self.assertEqual(run((P()[:32], 0, 9000)), ['none'])                                # and one whose page is only its 32 bytes
        self.assertEqual(run((P((7, e, 5000)), 0, 9000)), ['5000'])
        self.assertEqual(run((P(None, (7, e, 5000), (8, e, 4000)), 0, 9000)), ['4000'])
        self.assertEqual(run((P((7, e + 1, 5000)), 0, 9000)), ['none'])                     # another ring's
        self.assertEqual(run((P((7, e, 9001)), 0, 9000)), ['none'])                         # read what is not written yet
        self.assertEqual(run((P((7, e, 5000)), 0, 5001 + (32 << 20))), ['none'])            # behind the ring already
        self.assertEqual(run((P((7, e, 5000, 'torn')), 0, 9000)), ['none'])
        self.assertEqual(run((P((7, e, 5000)), 0, 9000), (P((7, e, 6000, 'torn')), .1, 9000), (P((7, e, 6000)), .2, 9000), (P(), .3, 9000)),
                         ['5000', '5000', '6000', 'none'])                                  # half written: as before; given back: gone
        # one that has not read what was there a quarter of a second ago is late: the quick one is waited for, until it has caught up
        self.assertEqual(run((P((7, e, 5000), (8, e, 8000)), 0, 9000), (P((7, e, 5000), (8, e, 9000), beat=2), .2, 9500),
                             (P((7, e, 8900), (8, e, 9500), beat=3), .3, 9900), (P((7, e, 9100), (8, e, 9500), beat=4), .32, 9900)),
                         ['5000', '5000', '9500', '9100'])
        # a lot to read at once is not late, for whoever reads on
        self.assertEqual(run((P((7, e, 9000)), 0, 9000), (P((7, e, 9000)), .02, 20 << 20), (P((7, e, 5 << 20)), .2, 30 << 20), (P((7, e, 18 << 20)), .3, 31 << 20)),
                         ['9000', '9000', str(5 << 20), str(18 << 20)])
        # a phone that slept for a minute: what was written before it is old, and who has read it all is not late
        self.assertEqual(run((P((7, e, 9000), (8, e, 9000)), 0, 9000), (None, .1, 9500), 'sleep', (P((7, e, 9500), (8, e, 9500), beat=2), 60, 9500),
                             (None, 60.02, 9 << 20), (P((7, e, 5 << 20), (8, e, 9 << 20), beat=3), 60.2, 9 << 20), (None, 60.3, 9 << 20)),
                         ['9000', '9000', '9500', '9500', str(5 << 20), str(5 << 20)])
        # a machine that stood still for five seconds, in the middle of a lot to read: nobody is late for it
        self.assertEqual(run((P((7, e, 9000), (8, e, 9000)), 0, 9000), (None, .1, 9000), (P((7, e, 1 << 20), (8, e, 4 << 20), beat=2), .2, 4 << 20), (None, .3, 4 << 20), 'sleep',
                             (None, 5.3, 4 << 20), (None, 5.35, 4 << 20), (None, 5.8, 4 << 20)), ['9000', '9000'] + [str(1 << 20)] * 4 + [str(4 << 20)])
        # only slow ones: the one furthest ahead, at its own pace, for as long as it reads
        slow = [(P((7, e, 1000 * k), (8, e, 400 * k), beat=k + 1), k, 9000 + 2000 * k) for k in range(1, 30)]
        self.assertEqual(run(*slow)[2:], [str(1000 * k) for k in range(3, 30)])
        # one that hangs is waited for when it is alone, for longer than a slow line needs for a large picture, then no more; as soon as it reads on, again
        self.assertEqual(run(*[(P((7, e, 5000), beat=k + 1), 5 * k, 9000) for k in range(6)], (None, 30, 9000), (None, 33, 9000), (P((7, e, 5001), beat=9), 33.1, 9000)),
                         ['5000'] * 7 + ['none', '5001'])
        # beside one that reads on it is not waited for as soon as it is late
        self.assertEqual(run((P((7, e, 5000), (8, e, 9000)), 0, 9000), (P((7, e, 5000), (8, e, 9500), beat=2), .6, 9500)), ['5000', '9500'])
        # a minute with nothing to read is not a minute of hanging
        self.assertEqual(run((P((7, e, 9000)), 0, 9000), (None, 60, 9000), (None, 60.1, 5 << 20), (None, 60.9, 5 << 20)), ['9000'] * 4)
        # a new ring forgets the old one's marks
        self.assertEqual(run((P((7, e, 9000)), 0, 9000), (P((7, e, 9000)), 3, 9000), (P((7, e + 1, 10), (8, e + 1, 50)), 3.1, 50, e + 1)), ['9000', '9000', '10'])

    def test_the_ring_says_how_far_it_writes_before_it_does(self):
        """a reader copies a record and then looks whether the tap may have written there meanwhile: the head says so only after the
        bytes (canon/go/adapters/scenetap copyOut; TestTheMarkOfARing there pins the same mark)"""
        _, _, out = self.run_scenario('reach')
        self.assertEqual(out.split(), 'late 0 wrong 0 wraps 1 mark 5ff7 reach-head 0'.split())

    def test_the_hosts_page_is_read_as_it_wrote_it(self):
        """the bytes the Go reader writes (canon/go/adapters/scenetap, TestThePageTheTapReads pins them)"""
        page = os.path.join(self.tmp, 'golden.demand')
        golden = HERE.parents[2] / 'go/adapters/scenetap/testdata/places.hex'
        Path(page).write_bytes(bytes.fromhex(golden.read_text()).ljust(4096, b'\0'))
        os.chmod(page, 0o644)
        _, _, out = self.run_scenario('places', stdin='tick 1000000000 42 9000000\ntick 1100000000 43 9000000\n', extra=(page,))
        self.assertEqual(out.split(), ['2', '7654321', '1', '1234567'])

    def test_form_2_only_while_every_reader_knows_it(self):
        """the Go reader's page: its first reader knows form 1, its second form 2. Each step writes the page and ticks at its second"""
        host = bytes.fromhex((HERE.parents[2] / 'go/adapters/scenetap/testdata/places.hex').read_text()).ljust(4096, b'\0')
        first, second = host[64:128], host[128:192]
        def page(*places, beat=1):
            b = bytearray(self.places_page(beat=beat))
            for i, p in enumerate(places):
                b[64 + 64 * i:128 + 64 * i] = p
            return bytes(b)
        older = bytearray(second)                                      # an older host takes the place and writes only its five words
        older[:40] = first[:40]
        names = os.path.join(self.tmp, 'form.demand')
        cmd = [self.exe, os.path.join(self.tmp, 'f.fls1'), os.path.join(self.tmp, 'f.tick'), str(1 << 20), 'places', names, 'form']
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
            def ask(ms, body):
                with open(names, 'r+b' if os.path.exists(names) else 'wb') as f:
                    f.write(body)
                os.chmod(names, 0o644)
                p.stdin.write('tick %d 42 9000000\n' % (1_000_000_000 + ms * 1_000_000))
                p.stdin.flush()
                return p.stdout.readline().split()[-1]
            got = [ask(0, page(b'', second)), ask(100, page(first, second)), ask(200, page()), ask(300, page(bytes(older))),
                   ask(400, page(b'', second))]
            p.stdin.close()
        self.assertEqual(got, ['2', '1', '1', '1', '2'])

    def test_a_reader_that_was_killed_does_not_hold_form_1(self):
        """its place stays on the page with a beat that stands still"""
        host = bytes.fromhex((HERE.parents[2] / 'go/adapters/scenetap/testdata/places.hex').read_text()).ljust(4096, b'\0')
        mask = 2**64 - 1
        def check(*words):
            h = 0xcbf29ce484222325
            for w in words:
                h = ((h ^ w) * 0x9e3779b97f4a7c15) & mask
                h ^= h >> 29
            return h
        names = os.path.join(self.tmp, 'killed.demand')
        cmd = [self.exe, os.path.join(self.tmp, 'k.fls1'), os.path.join(self.tmp, 'k.tick'), str(1 << 20), 'places', names, 'form']
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
            got = []
            for i in range(26):
                b = bytearray(self.places_page(beat=i + 1))
                b[64:192] = host[64:192]
                me = struct.unpack_from('<QQQQQQ', host, 128)
                struct.pack_into('<QQQQQQ', b, 128, *me[:3], 1 + i, check(*me[:3], 1 + i), me[5])
                Path(names).write_bytes(bytes(b))
                os.chmod(names, 0o644)
                p.stdin.write('tick %d 42 9000000\n' % (1_000_000_000 + i * 100_000_000))
                p.stdin.flush()
                got.append(p.stdout.readline().split()[-1])
            p.stdin.close()
        self.assertEqual(got, ['1'] * 20 + ['2'] * 6)

    def test_room_for_a_picture(self):
        M = 1 << 20
        rows = [
            # cap, head, unread, n, keep -> cost, may it go
            ((32 * M, 0, 0, M, 0), M + 4, 1),
            ((32 * M, 32 * M - 100, 0, M, 0), 100 + M + 4, 1),              # over the end: the 100 bytes there are left out
            ((32 * M, 8 * M, 3 * M, M, 0), M + 4, 1),                       # up to an eighth of the ring is unread
            ((32 * M, 8 * M, 3 * M + 1, M, 0), M + 4, 0),
            ((32 * M, 8 * M, 2 * M, M, M), M + 4, 1),                       # an older one still waits: its room is kept
            ((32 * M, 8 * M, 2 * M, M, M + 1), M + 4, 0),
            ((32 * M, 18 * M, M, 15 * M, 0), 29 * M + 4, 1),                # a large one over the end: once nearly all is read
            ((32 * M, 18 * M, M + 1, 15 * M, 0), 29 * M + 4, 0),
            ((32 * M, 18 * M, 0, 15 * M, 1), 29 * M + 4, 0),
        ]
        text = ''.join('%d %d %d %d %d\n' % ((r[0][0], r[0][1] + 64 * M) + r[0][2:]) for r in rows)
        _, _, out = self.run_scenario('room', stdin=text)
        self.assertEqual([tuple(map(int, x.split())) for x in out.splitlines()], [(cost, go, 1) for _, cost, go in rows])

    def test_demand_lease(self):
        page = os.path.join(self.tmp, 'scene.demand')

        def write(want, beat):
            w0 = 0x44534C46 | (1 << 32)
            h = 0xcbf29ce484222325
            for w in (w0, want, beat):
                h ^= w
                h = (h * 0x9e3779b97f4a7c15) & (2**64 - 1)
                h ^= h >> 29
            Path(page).write_bytes(struct.pack('<QQQQ', w0, want, beat, h))
            os.chmod(page, 0o644)  # as the host makes it
        s = 1_000_000_000
        # no page: idle
        _, _, out = self.run_scenario('demand', stdin='tick 0\n', extra=(page,))
        self.assertEqual(out.split(), ['0', 'why=0'])  # a missing page is no refusal
        write(0, 1)
        lines = 'tick 0\ntick %d\ntick %d\n' % (s, 3 * s)
        _, _, out = self.run_scenario('demand', stdin=lines, extra=(page,))
        self.assertEqual(out.split(), ['2', 'why=0', '1', 'why=0', '0', 'why=0'])  # a SNAPSHOT first, runs, the beat went stale
        # a page others can write is never read (the host makes it 0644), and the refusal is told once per reason:
        # group write, then fixed (the tap runs again), then group write again
        os.chmod(page, 0o664)
        cmd = [self.exe, os.path.join(self.tmp, 'd.fls1'), os.path.join(self.tmp, 'd.tick'), str(1 << 20), 'demand', page]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        out = []
        for step in ('tick 0', 'tick 1', 'chmod 644', 'tick 2', 'chmod 664', 'tick 3'):
            if step.startswith('chmod'):
                os.chmod(page, int(step.split()[1], 8))
                continue
            p.stdin.write(step + '\n'); p.stdin.flush(); out.append(p.stdout.readline().strip())
        p.stdin.close(); p.wait(timeout=30); p.stdout.close()
        self.assertEqual(out, ['0 why=16', '0 why=0', '2 why=0', '0 why=16'])
        write(0, 1)
        os.chmod(page, 0o664)
        # a torn or foreign page is ignored
        Path(page).write_bytes(b'\0' * 32)
        os.chmod(page, 0o644)
        _, _, out = self.run_scenario('demand', stdin='tick 0\n', extra=(page,))
        self.assertEqual(out.split(), ['0', 'why=0'])
        # a FIFO or a link in its place is never opened
        os.unlink(page)
        os.mkfifo(page, 0o644)
        _, _, out = self.run_scenario('demand', stdin='tick 0\n', extra=(page,))
        self.assertEqual(out.split(), ['0', 'why=3'])  # not a regular file, under 32 bytes
        os.unlink(page)


if __name__ == '__main__':
    unittest.main()
