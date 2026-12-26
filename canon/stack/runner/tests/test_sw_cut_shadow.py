"""runtime/arm-genuine-ca/sw_cut_shadow.h: the software renderer's case for a shadow that is cut out under its layer (texture function 0x0e).

The header is compiled on the host with sw_minify.h, sw_vibrant.h (which installs it) and stand-ins for the dyld-cache helpers. Outside the shape the span
must be QuartzCore's own plain shadow (function 3), under it nothing, on its edge the share the shape leaves free. On arm64 the island that is written
over scanline's branch is run as it stands: each texture function must reach its own case and come back where scanline continues.
"""
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/sw_cut_shadow.h'
CC = shutil.which('cc')


def argb(a, r, g, b):
    return a << 24 | r << 16 | g << 8 | b


def cut(shadow, colour, shape):
    """QuartzCore's arithmetic, apart from the header: function 3 (0x108f80) gives (colour + 1) * shadow >> 8, function 0x0c (0x10725c) scales by 256 - alpha"""
    out = 0
    for b in (0, 8, 16, 24):
        plain = (colour >> b & 255) * (shadow >> b & 255) + (shadow >> b & 255) >> 8
        out |= (plain * (256 - (shape >> 24)) >> 8) << b
    return out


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
#define DH_CACHE_ISLAND(id, install, expr, size, site, ...) _Static_assert((expr) == (site), "island " id); enum { declared_size = size }
struct dh_img { char why[8]; };
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)im; (void)base; (void)runtime; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return 0; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { memcpy((void *)at, code, len); return 0; }
static unsigned char *island; static size_t island_len;
static void *dh_island(const void *base, uintptr_t lo, uintptr_t hi, uintptr_t add, unsigned tries, const void *code, size_t len,
                       char *why, size_t whylen) {
    (void)base; (void)lo; (void)hi; (void)add; (void)tries; (void)why; (void)whylen;
    island = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    island_len = len; memcpy(island, code, len); return island;
}
#include "sw_minify.h"
#include "sw_cut_shadow.h"
#include "sw_vibrant.h"

static uint32_t num(const char *s) { return (uint32_t)strtoul(s, 0, 0); }

/* span STEP n shadow... shape... colour...: prints the span, then whether the word behind it is untouched */
static int span(int argc, char **argv) {
    unsigned step = num(argv[0]); int n = atoi(argv[1]), nc = step ? n : 1;
    if (argc != 2 + 2 * n + nc) return 2;
    uint32_t *s = calloc(n, 4), *m = calloc(n, 4), *c = calloc(nc, 4), *out = calloc(n + 1, 4);
    for (int i = 0; i < n; i++) { s[i] = num(argv[2 + i]); m[i] = num(argv[2 + n + i]); }
    for (int i = 0; i < nc; i++) c[i] = num(argv[2 + 2 * n + i]);
    out[n] = 0x11223344u;
    cvcs_span(out, s, m, c, step, (uint64_t)n);
    for (int i = 0; i < n; i++) printf("%08x ", out[i]);
    printf("\n%d\n", out[n] == 0x11223344u);
    return 0;
}

static unsigned char stack[0x400], state[0x40], ctx[0x100];
static uint32_t shadow[2] = {0x80808080u, 0x40404040u}, shape[2] = {0, 0x80808080u}, colours[2] = {0xff000000u, 0x7f7f0000u}, dest[2] = {0xff000000u, 0xff808080u};
static uint32_t out[2];
static unsigned char *frame(unsigned function, uint32_t units, unsigned coord, uint32_t coloured) {
    unsigned char *fp = stack + 0x300; void *p;
    out[0] = 0xaaaaaaaau; out[1] = 0xbbbbbbbbu; state[0x10] = (unsigned char)function; state[0x14] = (unsigned char)coord;
    p = state; memcpy(fp - cvcs_slots - CVCS_STATE, &p, 8); p = ctx; memcpy(fp - cvvb_at->ctx, &p, 8); p = dest; memcpy(fp - cvcs_slots - CVVB_DEST, &p, 8);
    p = shadow; memcpy(fp - cvcs_slots - CVCS_UNIT0, &p, 8); p = shape; memcpy(fp - cvcs_slots - CVCS_UNIT1, &p, 8); p = colours; memcpy(fp - cvcs_slots - CVCS_COLOUR, &p, 8);
    memcpy(fp - cvcs_slots - CVCS_UNITS, &units, 4); memcpy(fp - cvcs_slots - CVCS_COLOURED, &coloured, 4);
    return fp;
}

/* a fake QuartzCore image: the pinned words and the real case table; MODE "word" and "drawn" are images that are not the pinned one */
/* scanline's case table of iOS 26.5 and of iOS 27, and where each lies in the image */
static const uint16_t real_cases[2][60] = {{0x0000,0x039b,0x03e2,0x0449,0x041b,0x0310,0x03e9,0x02d6,0x0340,0x0278,0x0404,0x02e4,0x001e,0x001e,0x02fd,0x04be,0x03c8,0x001e,0x001e,0x001e,0x04d6,0x001e,0x001e,0x001e,0x036d,0x0299,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x047b,0x03d8,0x03fa,0x01d4,0x0485,0x018a,0x001e,0x0236},
    {0x0000,0x03a7,0x03f2,0x045a,0x042c,0x031a,0x03f9,0x02df,0x034a,0x0280,0x0415,0x02ed,0x001e,0x001e,0x0306,0x04d2,0x03d6,0x001e,0x001e,0x001e,0x04eb,0x001e,0x001e,0x001e,0x0377,0x02a1,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x048e,0x03e7,0x040a,0x01dc,0x0499,0x0190,0x001e,0x023e}};
static const uint32_t table_at[2] = {0x2c1226, 0x3158ea};
static int ios;   /* the row of every table here: 0 iOS 26.5, 1 iOS 27 */
static void put(unsigned char *image, const fl_anchor_row *a) { memcpy(image + a->offset, a->words, 4 * a->nwords); }
static int tails;   /* after the install both cases go on at the no-draw case */
static int installed(const char *mode, uint32_t *branch) {
    unsigned char *image = mmap(0, 0x316000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24};
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc); memcpy(image + 40, fl_anchor_cvcs_case[ios].uuid, 16);
    put(image, &fl_anchor_cvmin_cases[ios]); put(image, &fl_anchor_cvvb_unit1[ios]); put(image, &fl_anchor_cvvb_buffer[ios]);
    put(image, &fl_anchor_cvvb_load[ios]); put(image, &fl_anchor_cvvb_branch[ios]); put(image, &fl_anchor_cvvb_case[ios]); put(image, &fl_anchor_cvcs_case[ios]);
    uint16_t *t = (uint16_t *)(image + table_at[ios]); memcpy(t, real_cases[ios], sizeof real_cases[ios]);
    if (!strcmp(mode, "word")) image[fl_anchor_cvcs_case[ios].offset + 9] ^= 1;
    if (!strcmp(mode, "drawn")) t[CVCS_FUNCTION - 1] = 0x047b;
    int rc = cvvb_install(image);
    memcpy(branch, image + fl_anchor_cvvb_branch[ios].offset + 16, 4);
    tails = cvcs_tail == (uintptr_t)image + (ios ? 0x144b60 : 0x106744) && cvvb_tail == cvcs_tail;
    return rc;
}

#ifdef __aarch64__
/* scanline's registers at its branch, then the island; 1: it came back through the tail, 2: it went on to the function's own case (x11) */
long run_island(void *island, void *frame, void *span, uint64_t x26, void *converted, uint64_t x19);
extern char island_tail[];
__asm__(".text\n.globl run_island\n.globl island_tail\n"
        "run_island: stp x29, x30, [sp, #-64]!\n str x19, [sp, #48]\n stp x23, x24, [sp, #16]\n stp x26, x27, [sp, #32]\n"
        " mov x29, x1\n mov x23, x2\n mov x26, x3\n mov x27, x4\n mov x19, x5\n adr x11, 1f\n br x0\n"
        "island_tail: mov x0, #1\n b 2f\n"
        "1: mov x0, #2\n"
        "2: ldr x19, [sp, #48]\n ldp x26, x27, [sp, #32]\n ldp x23, x24, [sp, #16]\n ldp x29, x30, [sp], #64\n ret\n");
static int run(unsigned function, int converted) {
    uint32_t branch;
    if (installed("", &branch)) return 3;
    cvvb_tail = cvcs_tail = (uintptr_t)island_tail;
    mprotect(island, 4096, PROT_READ | PROT_EXEC); __builtin___clear_cache((char *)island, (char *)island + island_len);
    float m[20] = {0}; m[19] = 1; memcpy(ctx + cvvb_at->matrix, m, sizeof m);   /* any backdrop becomes opaque black */
    long way = run_island(island, frame(function, 2, 0, 0), out, ios ? 0 : 2, converted ? stack : 0, ios ? 2 : 0);   /* the span's length */
    printf("%ld %08x %08x\n", way, out[0], out[1]);
    return 0;
}
#endif

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "27")) { ios = 1; argc--; argv++; if (!strcmp(argv[1], "case")) cvvb_choose("ios-27.2-24B8117"); }   /* the install chooses by itself */
    if (argc > 4 && !strcmp(argv[1], "span")) return span(argc - 2, argv + 2);
    if (argc == 5 && !strcmp(argv[1], "case")) {
        unsigned char *fp = frame(CVCS_FUNCTION, num(argv[2]), num(argv[3]), num(argv[4]));
        cvcs_tail = 0x123456; printf("%lx", (unsigned long)cvcs_case(fp, out, 2)); printf(" %08x %08x\n", out[0], out[1]); return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "install")) {
        uint32_t branch; int rc = installed(argv[2], &branch);
        printf("%d %d %d %d\n", rc, island ? (int)island_len == declared_size : -1, branch == 0xd61f0160u, tails); return 0;
    }
#ifdef __aarch64__
    if (argc == 4 && !strcmp(argv[1], "run")) return run(num(argv[2]), atoi(argv[3]));
#endif
    return 2;
}
'''


# the two vibrant cases of sw_vibrant.h under the frame above: a matrix that turns every pixel opaque black, mixed in by unit 0's alpha (0x80, 0x40)
VIBRANT = (['00000000', 'a0606060'],   # over unit 1: a clear pixel stays clear, a half grey one goes a quarter of the way
           ['ff000000', 'ff606060'])   # over the destination: black, and a grey one a quarter of the way


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
@unittest.skipUnless(HEADER.is_file(), 'runtime sources are outside this copy')
class SwCutShadowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        src = Path(work.name) / 'sw_cut_shadow_test.c'
        src.write_text(FIXTURE)
        cls.exe = Path(work.name) / 'sw_cut_shadow_test'
        subprocess.run([CC, '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-unused-parameter',
                        '-I', str(HEADER.parent), str(src), '-o', str(cls.exe), '-lm'], check=True, timeout=120)

    def run_exe(self, *args):
        run = subprocess.run([str(self.exe), *map(str, args)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.split('\n')

    def span(self, shadow, shape, colour):
        """colour: one word for the whole span, or a list with one for each pixel"""
        step = int(isinstance(colour, list))
        out, kept = self.run_exe('span', step, len(shadow), *shadow, *shape, *(colour if step else [colour]))[:2]
        self.assertEqual(kept, '1', 'wrote past the span')
        return [int(w, 16) for w in out.split()]

    def test_outside_the_shape_it_is_the_plain_shadow(self):
        shadow = [argb(a, a, a, a) for a in range(256)]
        for colour in (argb(102, 0, 0, 0), argb(255, 0, 0, 0), argb(255, 255, 128, 3), argb(1, 1, 1, 1)):
            self.assertEqual(self.span(shadow, [0] * 256, colour), [cut(s, colour, 0) for s in shadow])
        self.assertEqual(self.span([argb(255, 255, 255, 255)], [0], argb(102, 0, 0, 0)), [argb(102, 0, 0, 0)], 'a full shadow is its colour')

    def test_under_the_shape_there_is_none(self):
        full = argb(255, 255, 255, 255)
        self.assertEqual(self.span([full, argb(9, 9, 9, 9)], [full, full], argb(255, 255, 255, 255)), [0, 0])

    def test_the_edge_of_the_shape_takes_its_share(self):
        shape = [argb(a, a, a, a) for a in range(256)]
        out = self.span([argb(200, 200, 200, 200)] * 256, shape, argb(255, 40, 80, 120))
        self.assertEqual(out, [cut(argb(200, 200, 200, 200), argb(255, 40, 80, 120), s) for s in shape])
        alphas = [w >> 24 for w in out]
        self.assertEqual(alphas, sorted(alphas, reverse=True))

    def test_only_the_alpha_of_the_shape_counts(self):
        s, c = argb(200, 200, 200, 200), argb(255, 0, 0, 0)
        self.assertEqual(self.span([s, s], [argb(0, 255, 255, 255), argb(77, 0, 0, 0)], c), [cut(s, c, 0), cut(s, c, argb(77, 77, 77, 77))])

    def test_a_colour_for_each_pixel(self):
        shadow, colours = [argb(128, 128, 128, 128)] * 3, [argb(255, 0, 0, 0), argb(255, 255, 0, 0), argb(64, 0, 64, 0)]
        self.assertEqual(self.span(shadow, [0] * 3, colours), [cut(s, c, 0) for s, c in zip(shadow, colours)])

    def test_the_case_reads_the_frame(self):
        shadow, shape, colours = (0x80808080, 0x40404040), (0, 0x80808080), (0xff000000, 0x7f7f0000)
        for ios in ((), (27,)):
            self.assertEqual(self.run_exe(*ios, 'case', 2, 0, 0)[0].split(), ['123456', *('%08x' % cut(s, colours[0], m) for s, m in zip(shadow, shape))], ios)
            self.assertEqual(self.run_exe(*ios, 'case', 3, 0, 1)[0].split(), ['123456', *('%08x' % cut(s, c, m) for s, c, m in zip(shadow, colours, shape))], ios)

    def test_without_the_shape_nothing_is_drawn(self):
        for units, coord in ((0, 0), (1, 0), (2, 4)):
            for ios in ((), (27,)):
                self.assertEqual(self.run_exe(*ios, 'case', units, coord, 0)[0].split(), ['123456', 'aaaaaaaa', 'bbbbbbbb'], (ios, units, coord))

    def test_the_branch_is_written_only_on_the_pinned_image(self):
        for ios in ((), (27,)):
            self.assertEqual(self.run_exe(*ios, 'install', 'ok')[0].split(), ['0', '1', '0', '1'], 'the island has the size its declaration reserves, and both cases know where scanline goes on')
            for mode in ('word', 'drawn'):
                rc, _, same, _ = self.run_exe(*ios, 'install', mode)[0].split()
                self.assertEqual((rc != '0', same), (True, '1'), (ios, mode))

    @unittest.skipUnless(platform.machine() == 'aarch64', 'runs arm64 code')
    def test_the_island_sends_every_function_to_its_own_case(self):
        ours = {0x0e: ['%08x' % cut(s, 0xff000000, m) for s, m in ((0x80808080, 0), (0x40404040, 0x80808080))]}
        for ios, vibrant in (((), 0x33), ((27,), 0x34)):   # iOS 27 has one function more, below the two vibrant ones
            for function in range(1, 61):
                for converted in (0, 1):
                    way, *out = self.run_exe(*ios, 'run', function, converted)[0].split()
                    mine = function in (0x0e, vibrant) or (function == vibrant + 1 and not converted)
                    self.assertEqual(way, '1' if mine else '2', (ios, function, converted))
                    if function in ours:
                        self.assertEqual(out, ours[function], ios)
                    if mine and function not in ours:
                        self.assertEqual(out, VIBRANT[function - vibrant], (ios, function))
                    if not mine:
                        self.assertEqual(out, ['aaaaaaaa', 'bbbbbbbb'], (ios, function, converted))

    def test_the_display_host_installs_it(self):
        host = (HEADER.parent / 'genuine_ca_output.m').read_text()
        self.assertLess(host.index('#include "sw_cut_shadow.h"'), host.index('#include "sw_vibrant.h"'))
        self.assertRegex(host, re.compile(r'\(void\)cvvb_install\(_base\)'))


if __name__ == '__main__':
    unittest.main()
