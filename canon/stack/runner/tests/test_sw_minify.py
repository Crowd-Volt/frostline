"""runtime/arm-genuine-ca/sw_minify.h: the area filter for minified image samples, on the Linux host.

The header is compiled with stand-ins for the dyld-cache helpers. A fake nearest sampler over a known texture plays
QuartzCore's: the filter must average exactly the pixel's 3x3 (2x2) block byte by byte on premultiplied words (so a
flattened image minifies to what its layers do one by one), leave
spans that are not minified to the genuine function, tap only through clamped samplers, put the sampler data back, and
swap the table only when every pinned entry matches.
"""
from pathlib import Path
import math
import os
import platform
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/sw_minify.h'
GEOMETRY = ROOT / 'runtime/arm-display/screen_geometry.h'
CC = shutil.which('cc')


def argb(a, r, g, b):
    return a << 24 | r << 16 | g << 8 | b


def area(words):
    """the expected pixel, computed apart from the header: each byte of the premultiplied words is their rounded mean"""
    n = len(words)
    return sum((sum((w >> shift) & 255 for w in words) + n // 2) // n << shift for shift in (0, 8, 16, 24))


def over(top, bottom):
    """premultiplied source-over in stored byte values, as QuartzCore blends"""
    keep = 255 - (top >> 24)
    return sum(min(255, ((top >> s) & 255) + (((bottom >> s) & 255) * keep + 127) // 255) << s for s in (0, 8, 16, 24))


FIXTURE = r'''
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <stdint.h>
#define DH_CACHE_POINTERS(id, install, expr, off, slots) _Static_assert((expr) == (off), "pin " id)
#define DH_CACHE_TEXT(id, install, expr, off, len) _Static_assert((expr) == (off), "pin " id)
struct dh_img { char why[8]; };
static uintptr_t *fake_table;
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)im; (void)base; (void)runtime; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return fake_table; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { memcpy((void *)at, code, len); return 0; }
#include "sw_minify.h"

typedef struct { const uint32_t *data; int w, h; } tex_t;
static int genuine_calls, genuine_variant, unclamped_taps;
static uint32_t word(const unsigned char *d, int at) { uint32_t v; memcpy(&v, d + at, 4); return v; }
/* a sampler variant: nearest, clamped or not, affine or not. A coordinate function (1 radial, 2 conic) first turns the place into one in the strip */
static void sample(int idx, void *data, uint32_t n, uint32_t *out, uint32_t extra) {
    unsigned char *d = data; const tex_t *t; memcpy(&t, d, sizeof t); (void)extra;
    int32_t s = (int32_t)word(d, 0x34), ds = (int32_t)word(d, 0x38), y = (int32_t)word(d, 0x3c), dt = (int32_t)word(d, 0x40);
    for (uint32_t i = 0; i < n; i++, s += ds, y += (idx & 1) ? dt : 0) {
        int px = s >> 16, py = y >> 16;
        if (d[0x30] == 1 || d[0x30] == 2) {
            double u = s / 65536.0 / t->w, v = y / 65536.0 / t->h;
            px = (int)((d[0x30] == 1 ? sqrt(u * u + v * v) : atan2(v, u) / (2 * M_PI) + 0.5) * t->w); py = 0;
        }
        if (idx & 2) {
            px = px < 0 ? 0 : px >= t->w ? t->w - 1 : px;
            py = py < 0 ? 0 : py >= t->h ? t->h - 1 : py;
        } else if (px < 0 || px >= t->w || py < 0 || py >= t->h) { out[i] = 0xdeadbeefu; continue; }
        out[i] = t->data[py * t->w + px];
    }
}
#define V(i) static void v##i(void *d, uint32_t n, uint32_t *o, uint32_t x) { \
    genuine_calls++; genuine_variant = i; if (!(i & 2)) unclamped_taps++; sample(i, d, n, o, x); }
V(0) V(1) V(2) V(3) V(4) V(5) V(6) V(7) V(8) V(9) V(10) V(11) V(12) V(13) V(14) V(15)
static const cvmin_fn fake_row[16] = {v0,v1,v2,v3,v4,v5,v6,v7,v8,v9,v10,v11,v12,v13,v14,v15};

/* span IDX COORD W H n s ds t dt word... : one span over a W x H texture; prints the output, then calls, variant, unclamped, restored */
static int span(int argc, char **argv) {
    unsigned idx = (unsigned)atoi(argv[0]);
    int coord = atoi(argv[1]); argv++; argc--;
    tex_t tex = {0, atoi(argv[1]), atoi(argv[2])};
    uint32_t n = (uint32_t)atoi(argv[3]);
    uint32_t *data = calloc((size_t)tex.w * tex.h, 4), *out = calloc(n + 1, 4);
    if (argc != 8 + tex.w * tex.h) return 2;
    for (int i = 0; i < tex.w * tex.h; i++) data[i] = (uint32_t)strtoul(argv[8 + i], 0, 0);
    tex.data = data;
    unsigned char sd[0x80]; memset(sd, 0x5a, sizeof sd);
    const tex_t *tp = &tex; memcpy(sd, &tp, sizeof tp);
    sd[0x30] = (unsigned char)coord;
    for (int i = 0; i < 4; i++) { uint32_t v = (uint32_t)strtol(argv[4 + i], 0, 0); memcpy(sd + 0x34 + 4 * i, &v, 4); }
    unsigned char before[sizeof sd]; memcpy(before, sd, sizeof sd);
    out[n] = 0x11223344u;
    cvmin_span(fake_row, idx, sd, n, out, 0);
    for (uint32_t i = 0; i < n; i++) printf("%08x ", out[i]);
    printf("\n%d %d %d %d\n", genuine_calls, genuine_variant, unclamped_taps,
           !memcmp(before, sd, sizeof sd) && out[n] == 0x11223344u);
    return 0;
}

/* install MODE: a fake QuartzCore image (header + LC_UUID) and table; prints rc, then whether the table was swapped */
static int install(const char *mode, const char *build) {
    static unsigned char image[4096]; int fake_build = -1;
    for (unsigned i = 0; i < sizeof cvmin_targets / sizeof *cvmin_targets; i++)
        if (!strcmp(cvmin_targets[i].runtime, build) && !strcmp(fl_anchor_cvmin_table[i].runtime, build)) fake_build = (int)i;
    if (fake_build < 0) return 2;
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24};
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc);
    memcpy(image + 40, fl_anchor_cvmin_table[fake_build].uuid, 16);
    if (!strcmp(mode, "uuid")) image[40] ^= 1;
    size_t page = (size_t)getpagesize(), bytes = CVMIN_FORMATS * 16 * sizeof(uintptr_t);
    fake_table = mmap(0, (bytes / page + 2) * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    for (int i = 0; i < CVMIN_FORMATS * 16; i++) fake_table[i] = 0x1000 + (uintptr_t)i;
    for (int r = 0; r < CVMIN_ROWS; r++)
        for (int i = 0; i < 16; i++) fake_table[cvmin_format[r] * 16 + i] = (uintptr_t)image + cvmin_targets[fake_build].at[r][i];
    if (!strcmp(mode, "entry")) fake_table[cvmin_format[CVMIN_ROWS - 1] * 16 + 15] += 4;   /* the last one checked */
    static uintptr_t was[CVMIN_FORMATS * 16]; memcpy(was, fake_table, bytes);
    int rc = cvmin_install(image), swapped = 0, other = 0, kept = 0;
    for (int f = 0; f < CVMIN_FORMATS; f++)
        for (int i = 0; i < 16; i++) {
            int r = -1; for (int k = 0; k < CVMIN_ROWS; k++) if (cvmin_format[k] == f) r = k;
            if (fake_table[f * 16 + i] == was[f * 16 + i]) continue;
            if (r >= 0 && fake_table[f * 16 + i] == (uintptr_t)cvmin_wrap[r][i]) {
                swapped++; kept += (uintptr_t)cvmin_orig[r][i] == was[f * 16 + i];
            } else other++;
        }
    printf("%d %d %d %d %d\n", rc, swapped, kept, other, CVMIN_ROWS * 16);
    return 0;
}

/* cases MODE IOS: a fake QuartzCore image holding scanline's adrp/add and the case table it addresses; prints rc, cases 1 / 27 / 28 / 29 / 44 after the
 * install, and whether every other case is unchanged */
/* scanline's case table of iOS 26.5 and of iOS 27, and where each lies in the image */
static const uint16_t real_cases[2][60] = {{0x0000,0x039b,0x03e2,0x0449,0x041b,0x0310,0x03e9,0x02d6,0x0340,0x0278,0x0404,0x02e4,0x001e,0x001e,0x02fd,0x04be,0x03c8,0x001e,0x001e,0x001e,0x04d6,0x001e,0x001e,0x001e,0x036d,0x0299,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x047b,0x03d8,0x03fa,0x01d4,0x0485,0x018a,0x001e,0x0236},
    {0x0000,0x03a7,0x03f2,0x045a,0x042c,0x031a,0x03f9,0x02df,0x034a,0x0280,0x0415,0x02ed,0x001e,0x001e,0x0306,0x04d2,0x03d6,0x001e,0x001e,0x001e,0x04eb,0x001e,0x001e,0x001e,0x0377,0x02a1,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x048e,0x03e7,0x040a,0x01dc,0x0499,0x0190,0x001e,0x023e}};
static const uint32_t table_at[2] = {0x2c1226, 0x3158ea};
static int ios;   /* the row of every table here: 0 iOS 26.5, 1 iOS 27 */
static int cases(const char *mode) {
    size_t len = 0x316000;
    unsigned char *image = mmap(0, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24};
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc);
    memcpy(image + 40, fl_anchor_cvmin_cases[ios].uuid, 16);
    memcpy(image + fl_anchor_cvmin_cases[ios].offset, fl_anchor_cvmin_cases[ios].words, 4 * fl_anchor_cvmin_cases[ios].nwords);
    uint16_t *t = (uint16_t *)(image + table_at[ios]);
    memcpy(t, real_cases[ios], sizeof real_cases[ios]);
    if (!strcmp(mode, "word")) image[fl_anchor_cvmin_cases[ios].offset + 4] ^= 1;
    if (!strcmp(mode, "last")) t[ios ? 51 : 50] = 0x047b;   /* the last function that draws nothing has a case: 51, and 52 on iOS 27 */
    if (!strcmp(mode, "drawn27")) t[26] = 0x047b;   /* 27 has a case of its own: not the pinned table */
    if (!strcmp(mode, "drawn29")) t[28] = 0x047b;   /* and 29 */
    if (!strcmp(mode, "table")) t[40] += 1;   /* a no-draw function that now draws: the table is not the pinned one */
    if (!strcmp(mode, "bent")) t[43] = 0;   /* 44 already runs the texture's case */
    if (!strcmp(mode, "bent-other")) t[43] = 0x047b;   /* 44 has a case of its own */
    uint16_t was[60]; memcpy(was, t, sizeof was);
    int rc = strcmp(mode, "unread") ? cvmin_cases_install(image) : cvmin_bent_install(t, "ios-27.9-24Z999"), same = 1;   /* a build whose number nobody has read */
    for (int i = 0; i < 60; i++) if ((i < 26 || i > 28) && i != 43 && t[i] != was[i]) same = 0;
    printf("%d %u %u %u %u %u %d\n", rc, t[0], t[26], t[27], t[28], t[43], same);
    return 0;
}

int main(int argc, char **argv) {
    if (argc > 3 && !strcmp(argv[1], "cases")) { ios = atoi(argv[3]); return cases(argv[2]); }
    if (argc > 3 && !strcmp(argv[1], "install")) return install(argv[2], argv[3]);
    if (argc > 10 && !strcmp(argv[1], "span")) return span(argc - 2, argv + 2);
    return 2;
}
'''

WHITE, BLACK, CLEAR = argb(255, 255, 255, 255), argb(255, 0, 0, 0), 0


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
@unittest.skipUnless(HEADER.is_file(), 'runtime sources are outside this copy')
class SwMinifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        src = Path(work.name) / 'sw_minify_test.c'
        src.write_text(FIXTURE)
        cls.exe = Path(work.name) / 'sw_minify_test'
        subprocess.run([CC, '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                        '-Wno-unused-parameter', '-I', str(HEADER.parent), str(src), '-o', str(cls.exe), '-lm'],
                       check=True, timeout=120)

    def span(self, rows, n, s, ds, t, dt=0, idx=8, coord=0):
        """rows: the texture; idx 8 = linear, not clamped (what a backing store draws with); coord: the unit's coordinate function"""
        args = [str(idx), str(coord), str(len(rows[0])), str(len(rows)), str(n), str(s), str(ds), str(t), str(dt)]
        run = subprocess.run([str(self.exe), 'span', *args, *[str(w) for row in rows for w in row]],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        out, tail = run.stdout.split('\n')[:2]
        calls, variant, unclamped, restored = map(int, tail.split())
        self.assertEqual(restored, 1, 'sampler data or the word past the span changed')
        return [int(w, 16) for w in out.split()], calls, variant, unclamped

    @staticmethod
    def blocks(rows, n):
        return [[rows[y][x] for y in range(n) for x in range(k * n, k * n + n)] for k in range(len(rows[0]) // n)]

    def filtered(self, rows, n, idx=8):
        """one destination row at an exact n:1 step, centred on the block's centre as QuartzCore does"""
        count = len(rows[0]) // n
        out, calls, variant, unclamped = self.span(rows, count, n << 15, n << 16, n << 15, idx=idx)
        self.assertEqual((calls, variant & 2, variant & 8, unclamped), (n * n * ((count + 127) // 128), 2, 0, 0))
        self.assertEqual(out, [area(b) for b in self.blocks(rows, n)])
        return out

    def test_three_by_three_block_is_averaged_byte_by_byte(self):
        rows = [[WHITE, WHITE, WHITE, argb(255, 10, 200, 30), WHITE, BLACK],
                [BLACK, BLACK, BLACK, WHITE, argb(255, 90, 90, 90), BLACK],
                [BLACK, BLACK, BLACK, BLACK, BLACK, argb(255, 1, 2, 3)]]
        out = self.filtered(rows, 3)
        self.assertEqual(out[0], argb(255, 85, 85, 85))   # a third of the stored value, as QuartzCore blends

    def test_two_by_two_at_scale_two(self):
        self.assertEqual(self.filtered([[BLACK, WHITE], [WHITE, BLACK]], 2), [argb(255, 128, 128, 128)])

    def test_premultiplied_coverage(self):
        black_text = [[BLACK, CLEAR, CLEAR], [CLEAR, BLACK, CLEAR], [CLEAR, CLEAR, BLACK]]
        self.assertEqual(self.filtered(black_text, 3), [argb(85, 0, 0, 0)])
        white_text = [[WHITE, CLEAR, CLEAR]] * 3
        self.assertEqual(self.filtered(white_text, 3), [argb(85, 85, 85, 85)])   # white stays white under its alpha
        half = argb(128, 128, 0, 0)
        self.filtered([[half, half, CLEAR], [WHITE, CLEAR, half], [CLEAR, BLACK, half]], 3)
        self.assertEqual(self.filtered([[CLEAR] * 3] * 3, 3), [CLEAR])

    def test_flattened_text_minifies_like_its_layers_drawn_one_by_one(self):
        """a transition's raster cache or offscreen group holds text already blended on its background: minified, it must
        give the pixels the glyph layer gives when it is minified and then blended (MEASURED: a linear-light average drew the
        flattened text at 78 % of its ink until the transition's last commit, then the glyph layer at full ink)"""
        cover = [0, 40, 255, 255, 128, 0, 200, 255, 16]
        for ink, paper in ((argb(255, 0, 0, 0), WHITE), (argb(255, 20, 40, 200), argb(255, 250, 240, 230)),
                           (argb(255, 255, 255, 255), argb(255, 30, 30, 30))):
            glyphs = [[((ink >> s & 255) * a + 127) // 255 << s for s in (0, 8, 16)] for a in cover]
            glyphs = [g[0] | g[1] | g[2] | a << 24 for g, a in zip(glyphs, cover)]
            layer = self.filtered([glyphs[0:3], glyphs[3:6], glyphs[6:9]], 3)[0]
            flat = [over(g, paper) for g in glyphs]
            cached = self.filtered([flat[0:3], flat[3:6], flat[6:9]], 3)[0]
            want = over(layer, paper)
            for s in (0, 8, 16, 24):
                self.assertLessEqual(abs((cached >> s & 255) - (want >> s & 255)), 1, (hex(ink), hex(cached), hex(want)))

    def test_flat_blocks_keep_their_bytes(self):
        for value in (argb(255, 1, 127, 254), argb(3, 2, 1, 3), argb(200, 13, 77, 199)):
            self.assertEqual(self.filtered([[value] * 24] * 3, 3), [value] * 8)

    def test_additive_pixels_keep_colour_above_alpha(self):
        glow = [[0x00404040, 0x00202020], [0x00404040, 0x00202020]]
        self.assertEqual(self.filtered(glow, 2), [0x00303030])
        self.assertEqual(self.filtered([[0x10808080, 0x10000000]] * 2, 2), [0x10404040])

    def test_long_span_crosses_the_chunk(self):
        rows = [[argb(255, (x * 7 + y * 31) % 256, x % 256, y * 40) for x in range(3 * 301)] for y in range(3)]
        self.filtered(rows, 3)

    def test_mirrored_and_quarter_turned_spans(self):
        rows = [[argb(255, x * 20, y * 20, 0) for x in range(6)] for y in range(6)]
        out, *_ = self.span(rows, 2, (6 << 16) - (3 << 15), -(3 << 16), 3 << 15)
        self.assertEqual(out, [area(b) for b in self.blocks(rows[:3], 3)][::-1])
        # turned: s stays, t steps along the span (the affine variants)
        out, *_ = self.span(rows, 2, 3 << 15, 0, 3 << 15, dt=3 << 16, idx=9)
        self.assertEqual(out, [area([rows[y][x] for y in range(k, k + 3) for x in range(3)]) for k in (0, 3)])

    def test_a_turned_span_is_judged_by_the_length_of_its_step(self):
        rows = [[argb(255, x * 20, y * 20, 0) for x in range(6)] for y in range(6)]
        _, calls, _, _ = self.span(rows, 2, 3 << 16, 0x13333, 1 << 16, dt=0x13333, idx=9)   # 1.2 each way = 1.7
        self.assertEqual(calls, 4)

    def test_edge_taps_repeat_the_edge_texel(self):
        out, _, _, unclamped = self.span([[WHITE, BLACK]], 1, 1 << 15, 3 << 16, 1 << 15)
        self.assertEqual(unclamped, 0)
        self.assertEqual(out, [area([WHITE, WHITE, BLACK] * 3)])

    def test_a_span_that_is_not_minified_runs_the_genuine_function(self):
        rows = [[argb(255, x * 20, 0, 0) for x in range(8)] for _ in range(2)]
        for step in (0x8000, 0x10000, 0x17fff, -0x10000):
            start = 7 << 16 if step < 0 else 1 << 15
            for idx in (8, 10, 0):
                _, calls, variant, _ = self.span(rows, 4, start, step, 1 << 15, idx=idx)
                self.assertEqual((calls, variant), (1, idx), (step, idx))
        _, calls, _, _ = self.span(rows, 4, 1 << 15, 0x18000, 1 << 15)
        self.assertEqual(calls, 4)

    def test_a_gradient_whose_colour_is_computed_from_the_place_is_the_genuine_samplers(self):
        """a radial or conic gradient: one row of colours, and (s, t) is the place in the gradient's own space, centre 0. LOOKED AT on a phone:
        filtered as a minified picture, a centred radial gradient showed two faint blobs at its upper and lower edge and no centre"""
        strip, size = [argb(255, 255 - x, 255 - x, 255) for x in range(256)], 110
        step = 2 * 256 * 65536 // size
        for coord, where in ((1, lambda u, v: math.hypot(u, v)), (2, lambda u, v: math.atan2(v, u) / (2 * math.pi) + 0.5)):
            for y in (0, 27, 55, 100):
                v = (y + 0.5) * 2 / size - 1
                out, calls, variant, _ = self.span([strip], size, -256 * 65536 + step // 2, step, int(v * 65536), idx=15, coord=coord)
                self.assertEqual((calls, variant), (1, 15), (coord, y))
                for x in range(size):
                    want = min(255, int(where((x + 0.5) * 2 / size - 1, v) * 256))
                    self.assertLessEqual(abs((255 - (out[x] >> 16 & 255)) - want), 1, (coord, x, y))
        for coord in (0, 3, 5):   # an axial gradient and wrapped or clamped pictures have real texel coordinates: still filtered
            _, calls, _, _ = self.span([strip], 8, 1 << 17, 4 << 16, 1 << 15, idx=8, coord=coord)
            self.assertEqual(calls, 16, coord)

    def test_table_swap_needs_every_pinned_entry(self):
        def install(mode, build):
            run = subprocess.run([str(self.exe), 'install', mode, build], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            return [int(v) for v in run.stdout.split()]
        for build in ('ios-26.5-23F77', 'ios-27.2-24B8117'):
            with self.subTest(build=build):
                rc, swapped, kept, other, entries = install('match', build)
                self.assertEqual((rc, swapped, kept, other), (0, entries, entries, 0))
                for mode in ('entry', 'uuid'):
                    rc, swapped, _, other, _ = install(mode, build)
                    self.assertNotEqual(rc, 0, mode)
                    self.assertEqual((swapped, other), (0, 0), mode)

    def test_every_build_with_a_table_has_its_samplers(self):
        text = HEADER.read_text()
        table = text.split('fl_anchor_cvmin_table[] ', 1)[1].split('\n};', 1)[0]
        samplers = text.split('} cvmin_targets[] = {', 1)[1].split('\n};', 1)[0]
        builds = re.findall(r'\{"(ios-[^"]+)"', table)
        self.assertEqual(builds, re.findall(r'\{"(ios-[^"]+)"', samplers))
        self.assertGreater(len(builds), 1)

    def cases(self, mode, ios=0, **env):
        """[rc, cases 1 / 27 / 28 / 29 / 44, whether every other case is unchanged], and what the install said"""
        clean = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_SW_BENT'}
        run = subprocess.run([str(self.exe), 'cases', mode, str(ios)], env={**clean, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return [int(v) for v in run.stdout.split()], run.stderr

    def test_downsample_functions_take_the_texture_case(self):
        """MEASURED: the backdrop capture draws with function 27 below scale 0.5 and with 29 below 0.25; scanline's case table sent
        both to its no-draw case, so a 1/16 luma capture stayed all zero and a backdrop at 0.35 showed nothing. They and 28 take
        function 1's case, only when the pinned adrp/add and the table's no-draw cases are what this build holds."""
        for ios in (0, 1):   # iOS 26.5 and 27.2
            (rc, one, c27, c28, c29, _, same), _ = self.cases('match', ios)
            self.assertEqual((rc, one, c27, c28, c29, same), (0, 0, 0, 0, 0, 1), ios)
            for mode in ('word', 'table', 'drawn27', 'drawn29', 'last'):
                (rc, *after), _ = self.cases(mode, ios)
                self.assertNotEqual(rc, 0, (mode, ios))
                self.assertEqual(after, [0, 0x47b if mode == 'drawn27' else 0x1e, 0x1e, 0x47b if mode == 'drawn29' else 0x1e, 0x1e, 1], (mode, ios))

    def test_bent_content_takes_the_texture_case(self):
        """a glass tab bar's chosen icon is drawn with function 44 (displacementMap) while the drop moves; scanline's case table
        sent it to the no-draw case, so the drop was empty. It takes function 1's case, straight."""
        for ios in (0, 1):
            (rc, *after), said = self.cases('match', ios)
            self.assertEqual((rc, after), (0, [0, 0, 0, 0, 0, 1]), ios)
            self.assertIn('MEASURED frostline-sw-bent installed (SW draws displacementMap\'s content, function 44, unbent)', said)

    def test_bent_content_waits_until_its_number_is_read_in_that_build(self):
        """the number of displacementMap comes from the library, not from the build before: iOS 27 has one function more, and another filter
        may have 44 in the next one. A build whose number nobody has read keeps the function as it is."""
        (rc, *after), said = self.cases('unread', 1)
        self.assertNotEqual(rc, 0)
        self.assertEqual(after, [0, 0x1e, 0x1e, 0x1e, 0x1e, 1])
        self.assertIn("frostline-sw-bent refused: displacementMap's function is not known for ios-27.9-24Z999", said)
        self.assertEqual(re.findall(r'\{"(ios-[^"]+)", (\d+)\}', HEADER.read_text().split(' cvmin_bent[] = ', 1)[1].split(';', 1)[0]),
                         [('ios-26.5-23F77', '44'), ('ios-27.2-24B8117', '44'), ('ios-27.2-duo-24B91016s', '44')], 'a new build: read DisplacementMapFilter::texture_function there first')

    def test_bent_content_is_left_alone_when_44_is_not_the_no_draw_case(self):
        (rc, *after), said = self.cases('bent')   # written by someone else: 27 to 29 still go in, 44 is not touched
        self.assertNotEqual(rc, 0)
        self.assertEqual(after, [0, 0, 0, 0, 0, 1])
        self.assertIn('frostline-sw-bent refused', said)
        self.assertNotIn('frostline-sw-bent installed', said)
        (rc, *after), said = self.cases('bent-other')   # a table that is not the pinned one: nothing is written
        self.assertNotEqual(rc, 0)
        self.assertEqual(after, [0, 0x1e, 0x1e, 0x1e, 0x047b, 1])
        self.assertNotIn('installed', said)

    def test_the_switch_leaves_bent_content_as_it_was(self):
        (rc, *after), said = self.cases('match', FROSTLINE_SW_BENT='0')
        self.assertEqual((rc, after), (0, [0, 0, 0, 0, 0x1e, 1]))   # 27 to 29 are not its business
        self.assertIn('frostline-sw-bent off', said)
        self.assertNotIn('frostline-sw-bent installed', said)
        (rc, *after), _ = self.cases('match', FROSTLINE_SW_BENT='1')   # only 0 turns it off
        self.assertEqual((rc, after), (0, [0, 0, 0, 0, 0, 1]))


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
@unittest.skipUnless(GEOMETRY.is_file(), 'runtime sources are outside this copy')
class DefaultImageSizeTest(unittest.TestCase):
    def test_default_frame_stays_in_points_when_apps_draw_at_3x(self):
        """look, streams and recordings read the framebuffer; the filter must not be paid for with a bigger one"""
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'size.c'
            src.write_text('#include <stdio.h>\n#include "screen_geometry.h"\nint main(void) '
                           '{ printf("%d %d %u", FL_SCREEN_PX_W, FL_SCREEN_PX_H, fl_screen_app_scale()); return 0; }\n')
            exe = Path(d) / 'size'
            subprocess.run([CC, '-std=gnu11', '-I', str(GEOMETRY.parent), str(src), '-o', str(exe)], check=True, timeout=120)
            run = subprocess.run([str(exe)], env={'LINUX_DISPLAY_SCREEN_SCALE': '3'}, capture_output=True, text=True,
                                 timeout=60, check=True)
        self.assertEqual(run.stdout, '402 874 3')


if __name__ == '__main__':
    unittest.main()
