"""Scene tap reader (runtime/arm-genuine-ca/scene_tap_qc.h) compiled on the host with cc, against synthetic layer memory.

The reader walks QuartzCore's decoded render tree by pinned offsets. A C driver lays out fake CA::Render objects at those
offsets (layers, extensions, a cornerRadii object, images, a layer-host subclass, a second context) and runs the reader's
self-check and commits through the tap core. The frames are decoded with test_scene_tap's FLS1 decoder and checked:
the pins refuse a root that is not the display, every pinned field lands in its FLS1 group, a mask layer becomes a mask
node outside KIDS, uniform cornerRadii ship as corners and others tile, an image is converted, hashed and sent once
before the commit that names it, a host link pulls in the hosted context, and an unchanged context is skipped."""
import hashlib
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_scene_tap import CC, HDR, messages

DRIVER = r'''
#include <stdio.h>
#include "scene_tap_qc.h"
#define LVT 0x3000
static uint8_t *vts;                       /* fake vtables: the layer's and the pinned deltas from it */
static uintptr_t vt(int64_t d) { return (uintptr_t)(vts + LVT + d); }
static uint8_t *obj(size_t n) { uint8_t *p = (uint8_t *)aligned_alloc(16, (n + 15) & ~(size_t)15); memset(p, 0, n); return p; }
static void P(uint8_t *o, size_t off, uintptr_t v) { memcpy(o + off, &v, 8); }
static void D(uint8_t *o, size_t off, double v) { memcpy(o + off, &v, 8); }
static void F(uint8_t *o, size_t off, float v) { memcpy(o + off, &v, 4); }
static void U(uint8_t *o, size_t off, uint32_t v) { memcpy(o + off, &v, 4); }
static uint8_t *layer(double x, double y, double w, double h) {
    uint8_t *l = obj(0xa0); P(l, 0, vt(0)); D(l, 0x38, x); D(l, 0x40, y); D(l, 0x58, w); D(l, 0x60, h); l[0x24] = 255; return l;
}
static uint8_t *ext(uint8_t *l) { uint8_t *e = obj(0x180); D(e, 0xa8, 0.5); D(e, 0xb0, 0.5); P(l, 0x88, (uintptr_t)e); return e; }
static uintptr_t held[160];   /* churn: objects a layer let go of */
static void kids(uint8_t *l, uint8_t **k, unsigned n) {
    uint8_t *a = obj(0x18 + 8 * n); U(a, 0x10, n); for (unsigned i = 0; i < n; i++) P(a, 0x18 + 8 * i, (uintptr_t)k[i]);
    P(l, 0x70, (uintptr_t)a);
}
static uint8_t *radii(double *r8) { uint8_t *o = obj(0x60); P(o, 0, vt(0x13858)); for (int i = 0; i < 8; i++) D(o, 0x18 + 8 * i, r8[i]); return o; }
static uint8_t *image(unsigned fmt, uint32_t w, uint32_t h, uint32_t rb, const uint8_t *px) {
    uint8_t *o = obj(0xc0); P(o, 0, vt(-0x1018)); U(o, 0x10, w); U(o, 0x14, h); o[0xa8] = (uint8_t)fmt; P(o, 0xb0, rb);
    uint8_t *p = obj((size_t)rb * h); memcpy(p, px, (size_t)rb * h); P(o, 0x70, (uintptr_t)p); return o;
}
typedef struct { uint32_t id, seed; uint8_t *root; } ctx;
static ctx C[2];
static void *by_id(uint32_t id) { for (int i = 0; i < 2; i++) if (C[i].id == id) return &C[i]; return NULL; }
static void nop(void *c) { (void)c; }
static void *root_of(void *c) { return ((ctx *)c)->root; }
static uint32_t seed_of(void *c) { return ((ctx *)c)->seed; }
static st_tap T; static stq Q; static FILE *out; static size_t emit_cap = (size_t)-1; static int fail_snaps;
static int emit(void *c, const uint8_t *m, size_t n) {
    (void)c;
    if (n > emit_cap) { if (fail_snaps) T.snapshot = 1; return -1; }   /* fail_snaps: as cvst_put does */
    fwrite(m, 1, n, out); return 0;
}
static void commit(uint32_t *ids, unsigned n, double media) {
    st_buf m = {0};
    int r = stq_commit(&Q, &T, ids, n, ids[0], media, &m);
    if (r > 0) fwrite(m.p, 1, m.n, out);
    printf("commit %d skipped=%llu\n", r, (unsigned long long)Q.skipped_ctx);
    free(m.p);
}
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    vts = obj(0x20000); out = fopen(argv[1], "wb");
    if (!out || st_tap_init(&T) || stq_init(&Q, &stq_pins_23F77, by_id, nop, nop, nop, root_of)) return 2;
    Q.changed = seed_of; Q.emit = emit;
    if (!strcmp(argv[2], "refuse")) {   /* a root that is not the display: the reader turns itself off */
        C[0] = (ctx){5, 1, layer(100, 100, 402, 874)};
        printf("check %d\n", stq_check(&Q, 5, 402, 874));
        uint32_t ids[] = {5}; st_buf m = {0}; printf("commit %d\n", stq_commit(&Q, &T, ids, 1, 5, 1.0, &m));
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
    uint8_t *sh = layer(300, 300, 10, 10); sh[0x31] = 4; sh[0x32] = 0x40;   /* and anchor (0, 0) without an extension */
    uint8_t bgra[2 * 8 + 8] = {0};   /* 2x2 BGRA, rowbytes 12 (padding) */
    for (int i = 0; i < 24; i++) bgra[i] = (uint8_t)(i * 9 + 1);
    uint8_t *im1o = image(1, 2, 2, 12, bgra), *im1 = layer(30, 30, 2, 2); P(im1, 0x68, (uintptr_t)im1o); im1[0x26] = 2; im1[0x29] = 2 << 4;
    uint8_t a8[3] = {0, 128, 255};
    uint8_t *im2o = image(9, 3, 1, 3, a8); F(im2o, 0x48, 1); F(im2o, 0x4c, 0); F(im2o, 0x50, 0); F(im2o, 0x54, 1);
    uint8_t *im2 = layer(40, 40, 3, 1); P(im2, 0x68, (uintptr_t)im2o); P(im2, 0x68 + 0, (uintptr_t)im2o);
    uint8_t *hl = layer(201, 20, 402, 40); uint8_t *sub = obj(0x40); P(sub, 0, vt(0x2ce0)); U(sub, 0x1c, 9); P(ext(hl), 0, (uintptr_t)sub);
    /* shapes: a filled rectangle path (premultiplied fill), one with a property this reader does not ship, one with no path */
    uint8_t *pth = obj(0x40); P(pth, 0, vt(0x9960)); U(pth, 0x14, 5); U(pth, 0x18, 4);
    double pp[8] = {0, 0, 10, 0, 10, 5, 0, 5}; uint8_t *ppm = obj(64); memcpy(ppm, pp, 64); P(pth, 0x20, (uintptr_t)ppm);
    uint8_t *pc = obj(8); pc[0] = 1; pc[1] = 2; pc[2] = 2; pc[3] = 2; pc[4] = 0; P(pth, 0x28, (uintptr_t)pc);
    uint8_t *s1 = layer(60, 700, 10, 5), *s1s = obj(0xc0); P(s1s, 0, vt(0x1940)); P(s1s, 0x10, (uintptr_t)pth);
    F(s1s, 0x18, 0.25f); F(s1s, 0x24, 0.5f); D(s1s, 0x60, 1); D(s1s, 0x68, 2); D(s1s, 0x70, 10); P(ext(s1), 0, (uintptr_t)s1s);
    uint8_t *s2 = layer(80, 700, 10, 5), *s2s = obj(0xc0); memcpy(s2s, s1s, 0xc0); P(s2s, 0x98, (uintptr_t)pc); P(ext(s2), 0, (uintptr_t)s2s);
    uint8_t *s3 = layer(100, 700, 10, 5), *s3s = obj(0xc0); memcpy(s3s, s1s, 0xc0); P(s3s, 0x10, 0); P(ext(s3), 0, (uintptr_t)s3s);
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

    def run_driver(self, scenario):
        path = os.path.join(self.tmp, scenario + '.bin')
        p = subprocess.run([self.exe, path, scenario], capture_output=True, text=True, check=True)
        b = Path(path).read_bytes()
        frames, i = [], 0
        while i < len(b):
            n = struct.unpack('>I', b[i:i + 4])[0]
            frames.append(b[i:i + 4 + n])
            i += 4 + n
        return messages(frames), p.stdout.split('\n')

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
        m, out = self.run_driver('starve')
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

    def test_new_image_objects_never_starve(self):
        for n in (4, 7, 12):
            with self.subTest(n=n):
                m, out = self.run_driver('churn%d' % n)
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
        self.assertEqual(props[nr][24], ('cornerRadii',))                  # others tile their corners
        mask = props[mk][12]
        self.assertTrue(mask and mask in nodes and mask not in kids[root])   # a mask node, not a child
        self.assertNotIn(24, props[mk])
        self.assertEqual(props[mask][9][4], 1.0)
        self.assertEqual(props[sh][24], ('shadow',))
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
        self.assertEqual(props[s2][24], ('shapeProps',))
        self.assertEqual(props[s3][18]['path'], '0' * 32)                  # no path: nothing drawn
        # the next commit: one opacity, no image again
        self.assertEqual(m[4][4], [('PROPS', box, {6: 1.0})])


if __name__ == '__main__':
    unittest.main()
