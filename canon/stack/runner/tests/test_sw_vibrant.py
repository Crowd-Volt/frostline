"""runtime/arm-genuine-ca/sw_vibrant.h: the software case for backdrop-aware vibrancy (texture function 0x33), on the Linux host.

The header is compiled with sw_minify.h and stand-ins for the dyld-cache helpers. The span kernel must apply the context's
colour matrix to the unit-1 backdrop sample (unpremultiplied; the colour clamped, then premultiplied by the clamped alpha) and
mix it over that sample by the unit-0 image's alpha; the 0x33 case must read scanline's frame slots, leave the span alone when
unit 1 was not sampled, and return the no-draw case's address; the 0x34 case does the same over the destination span. The installer must check every pinned word and the case table, place the island and
branch to it from scanline's br x11, and change nothing on any mismatch.
"""
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/sw_vibrant.h'
CC = shutil.which('cc')


def argb(a, r, g, b):
    return a << 24 | r << 16 | g << 8 | b


def channels(w):
    return [(w >> s) & 255 for s in (16, 8, 0, 24)]   # the matrix's input order: bits 16.., 8.., 0.., alpha


def matrix(w, m):
    """the expected M w, computed apart from the header; m is CA's column-major 4x5 (columns in, then bias)"""
    r, g, b, a = channels(w)
    if not a:
        return 0
    x = [r / a, g / a, b / a, a / 255]
    o = [m[16 + k] + sum(m[4 * c + k] * x[c] for c in range(4)) for k in range(4)]
    oa = min(1.0, max(0.0, o[3]))
    out = int(oa * 255 + .5) << 24
    for k, shift in enumerate((16, 8, 0)):
        out |= int(min(1.0, max(0.0, o[k])) * oa * 255 + .5) << shift
    return out


def mix(b, c, t):
    """each byte: b + (c - b) * t / 255, rounded half away from zero"""
    out = 0
    for s in (0, 8, 16, 24):
        x, y = (b >> s) & 255, (c >> s) & 255
        d = (y - x) * t
        q = (d + 127) // 255 if d >= 0 else -((-d + 127) // 255)
        out |= (x + q) << s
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
#define DH_CACHE_ISLAND(id, install, expr, size, site, ...) _Static_assert((expr) == (site), "island " id)
struct dh_img { char why[8]; };
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)im; (void)base; (void)runtime; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return 0; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { memcpy((void *)at, code, len); return 0; }
static unsigned char island_mem[4096] __attribute__((aligned(16)));
static size_t island_len; static int island_calls;
static void *dh_island(const void *base, uintptr_t lo, uintptr_t hi, uintptr_t add, unsigned tries, const void *code, size_t len,
                       char *why, size_t whylen) {
    (void)base; (void)lo; (void)hi; (void)add; (void)tries; (void)why; (void)whylen;
    island_calls++; island_len = len; memcpy(island_mem, code, len); return island_mem;
}
#include "sw_minify.h"
#include "sw_cut_shadow.h"
#include "sw_vibrant.h"

static uint32_t num(const char *s) { return (uint32_t)strtoul(s, 0, 0); }

/* span m0..m19 n backdrop... image...: prints the span */
static int span(int argc, char **argv) {
    float m[20];
    for (int i = 0; i < 20; i++) m[i] = strtof(argv[i], 0);
    int n = atoi(argv[20]);
    if (argc != 21 + 2 * n) return 2;
    uint32_t *bd = calloc(n, 4), *im = calloc(n, 4), *out = calloc(n + 1, 4);
    for (int i = 0; i < n; i++) { bd[i] = num(argv[21 + i]); im[i] = num(argv[21 + n + i]); }
    out[n] = 0x11223344u;
    cvvb_span(out, bd, im, (uint64_t)n, m);
    for (int i = 0; i < n; i++) printf("%08x ", out[i]);
    printf("\n%d\n", out[n] == 0x11223344u);
    return 0;
}

/* frame UNITS COORD: a fake scanline frame; prints the returned address and the span */
static int frame(const char *units_s, const char *coord_s) {
    static unsigned char stack[0x400]; unsigned char *fp = stack + 0x300;
    static unsigned char state[0x40], ctx[0x100];
    static uint32_t bd[2] = {0xff102030u, 0xff102030u}, im[2] = {0xff000000u, 0}, out[2] = {0xaaaaaaaau, 0xbbbbbbbbu};
    float m[20] = {0}; m[0] = m[5] = m[10] = m[15] = 0; m[16] = 0.5f; m[17] = 0.25f; m[18] = 1.f; m[19] = 1.f;
    memcpy(ctx + cvvb_at->matrix, m, sizeof m);
    state[0x10] = cvvb_at->function; state[0x14] = (unsigned char)atoi(coord_s);
    uint32_t units = num(units_s);
    void *p;
    p = state; memcpy(fp - cvcs_slots - CVVB_STATE, &p, 8);
    p = ctx; memcpy(fp - cvvb_at->ctx, &p, 8);
    p = bd; memcpy(fp - cvcs_slots - CVVB_UNIT1, &p, 8);
    p = im; memcpy(fp - cvcs_slots - CVVB_UNIT0, &p, 8);
    memcpy(fp - cvcs_slots - CVVB_UNITS, &units, 4);
    cvvb_tail = 0x123456;
    uintptr_t r = cvvb_case(fp, out, 2);
    printf("%lx %08x %08x\n", (unsigned long)r, out[0], out[1]);
    return 0;
}

/* plain: the 0x34 case over a fake frame (destination slot); prints the returned address and the span */
static int plain(void) {
    static unsigned char stack[0x400]; unsigned char *fp = stack + 0x300;
    static unsigned char ctx[0x100];
    static uint32_t dst[2] = {0xff000000u, 0xff808080u}, im[2] = {0xff000000u, 0}, out[2] = {0xaaaaaaaau, 0xbbbbbbbbu};
    float m[20] = {0}; m[0] = m[5] = m[10] = 1; m[15] = 0.48f; m[16] = m[17] = m[18] = 1;   /* a vibrancy background: identity + 1, alpha 0.48 */
    memcpy(ctx + cvvb_at->matrix, m, sizeof m);
    void *p;
    p = ctx; memcpy(fp - cvvb_at->ctx, &p, 8);
    p = dst; memcpy(fp - cvcs_slots - CVVB_DEST, &p, 8);
    p = im; memcpy(fp - cvcs_slots - CVVB_UNIT0, &p, 8);
    cvvb_tail = 0x654321;
    uintptr_t r = cvvb_plain_case(fp, out, 2);
    printf("%lx %08x %08x\n", (unsigned long)r, out[0], out[1]);
    return 0;
}

/* install MODE: a fake QuartzCore image holding the pinned words and the case table; prints rc, island calls and length, the
 * word at br x11 (a branch to the island when installed), the tail, and whether the case table is unchanged */
/* scanline's case table of iOS 26.5 and of iOS 27, and where each lies in the image */
static const uint16_t real_cases[2][60] = {{0x0000,0x039b,0x03e2,0x0449,0x041b,0x0310,0x03e9,0x02d6,0x0340,0x0278,0x0404,0x02e4,0x001e,0x001e,0x02fd,0x04be,0x03c8,0x001e,0x001e,0x001e,0x04d6,0x001e,0x001e,0x001e,0x036d,0x0299,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x047b,0x03d8,0x03fa,0x01d4,0x0485,0x018a,0x001e,0x0236},
    {0x0000,0x03a7,0x03f2,0x045a,0x042c,0x031a,0x03f9,0x02df,0x034a,0x0280,0x0415,0x02ed,0x001e,0x001e,0x0306,0x04d2,0x03d6,0x001e,0x001e,0x001e,0x04eb,0x001e,0x001e,0x001e,0x0377,0x02a1,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x048e,0x03e7,0x040a,0x01dc,0x0499,0x0190,0x001e,0x023e}};
static const uint32_t table_at[2] = {0x2c1226, 0x3158ea};
static int ios;   /* the row of every table here: 0 iOS 26.5, 1 iOS 27 */
static void put(unsigned char *image, const fl_anchor_row *a) { memcpy(image + a->offset, a->words, 4 * a->nwords); }
static int install(const char *mode) {
    size_t len = 0x316000;
    unsigned char *image = mmap(0, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24};
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc);
    memcpy(image + 40, fl_anchor_cvvb_branch[ios].uuid, 16);
    put(image, &fl_anchor_cvmin_cases[ios]);
    put(image, &fl_anchor_cvvb_unit1[ios]); put(image, &fl_anchor_cvvb_buffer[ios]); put(image, &fl_anchor_cvvb_load[ios]);
    put(image, &fl_anchor_cvvb_branch[ios]); put(image, &fl_anchor_cvvb_case[ios]); put(image, &fl_anchor_cvcs_case[ios]);
    uint16_t *t = (uint16_t *)(image + table_at[ios]);
    memcpy(t, real_cases[ios], sizeof real_cases[ios]);
    if (!strcmp(mode, "downsampled")) { t[26] = t[27] = t[28] = t[43] = 0; }   /* cvmin_cases_install ran first */
    if (!strcmp(mode, "word")) image[fl_anchor_cvvb_case[ios].offset + 9] ^= 1;
    if (!strcmp(mode, "branch")) image[fl_anchor_cvvb_branch[ios].offset + 16] ^= 1;
    if (!strcmp(mode, "uuid")) image[40] ^= 1;
    if (!strcmp(mode, "drawn")) t[cvvb_frames[ios].function - 1] = 0x047b;   /* the function has a case of its own: not the pinned table */
    if (!strcmp(mode, "cut")) t[CVCS_FUNCTION - 1] = 0x047b;   /* the cut-out shadow's has one */
    uint16_t was[60]; memcpy(was, t, sizeof was);
    uint32_t *br = (uint32_t *)(image + fl_anchor_cvvb_branch[ios].offset + 16), br_was = *br;
    int rc = cvvb_install(image);
    long want = ((long)((uintptr_t)island_mem - (uintptr_t)br)) >> 2;
    int branched = *br == (0x14000000u | ((uint32_t)want & 0x03ffffffu)), untouched = *br == br_was;
    uintptr_t fn, fnp; memcpy(&fn, island_mem + 88, 8); memcpy(&fnp, island_mem + 96, 8);
    printf("%d %d %zu %d %d %lx %d %d\n", rc, island_calls, island_len, branched, untouched,
           (unsigned long)(cvvb_tail ? cvvb_tail - (uintptr_t)image : 0), !memcmp(was, t, sizeof was),
           island_calls ? fn == (uintptr_t)&cvvb_case && fnp == (uintptr_t)&cvvb_plain_case : -1);
    return 0;
}

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "27")) { ios = 1; argc--; argv++; if (strcmp(argv[1], "install")) cvvb_choose("ios-27.2-24B8117"); }   /* the install chooses by itself */
    if (argc > 2 && !strcmp(argv[1], "install")) return install(argv[2]);
    if (argc > 3 && !strcmp(argv[1], "frame")) return frame(argv[2], argv[3]);
    if (argc > 1 && !strcmp(argv[1], "plain")) return plain();
    if (argc > 1 && !strcmp(argv[1], "slots")) {   /* what the cases read, below x29; then the matrix in the SWContext and the length's register */
        printf("%x %x %x %x %x %x %x %x %x %u\n", cvcs_slots + CVVB_STATE, cvcs_slots + CVVB_UNITS, cvcs_slots + CVVB_UNIT0, cvcs_slots + CVVB_UNIT1, cvcs_slots + CVVB_DEST,
               cvcs_slots + CVCS_COLOURED, cvcs_slots + CVCS_COLOUR, cvvb_at->ctx, cvvb_at->matrix, cvvb_at->length);
        /* the two files name four of the slots each for itself */
        return (int)CVCS_STATE != CVVB_STATE || (int)CVCS_UNITS != CVVB_UNITS || (int)CVCS_UNIT0 != CVVB_UNIT0 || (int)CVCS_UNIT1 != CVVB_UNIT1 || cvcs_slots != cvvb_at->slots;
    }
    if (argc > 22 && !strcmp(argv[1], "span")) return span(argc - 2, argv + 2);
    return 2;
}
'''

IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0]
# a dark tint of the backdrop: about a fifth of each channel, a little more blue, opaque (column-major: r g b a columns, bias)
TINT = [0.20, 0.02, 0.02, 0, 0.02, 0.20, 0.02, 0, 0.02, 0.02, 0.45, 0, 0, 0, 0, 0, -0.10, -0.05, -0.20, 1]


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
@unittest.skipUnless(HEADER.is_file(), 'runtime sources are outside this copy')
class SwVibrantTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        src = Path(work.name) / 'sw_vibrant_test.c'
        src.write_text(FIXTURE)
        cls.exe = Path(work.name) / 'sw_vibrant_test'
        subprocess.run([CC, '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                        '-Wno-unused-parameter', '-I', str(HEADER.parent), str(src), '-o', str(cls.exe), '-lm'],
                       check=True, timeout=120)

    def run_exe(self, *args):
        run = subprocess.run([str(self.exe), *map(str, args)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.split('\n')

    def span(self, m, backdrop, image):
        out, kept = self.run_exe('span', *m, len(backdrop), *backdrop, *image)[:2]
        self.assertEqual(kept, '1', 'wrote past the span')
        return [int(w, 16) for w in out.split()]

    def test_a_covered_pixel_is_the_matrix_of_the_backdrop(self):
        bds = [argb(255, 188, 198, 255), argb(255, 90, 100, 180), argb(128, 60, 64, 120), argb(255, 255, 255, 255)]
        out = self.span(TINT, bds, [argb(255, 0, 0, 0)] * len(bds))
        self.assertEqual(out, [matrix(b, TINT) for b in bds])
        self.assertLess(channels(out[0])[0], channels(out[0])[2], 'the tint keeps the backdrop blue: navy, not grey')

    def test_an_uncovered_pixel_is_the_backdrop(self):
        bds = [argb(255, 188, 198, 255), argb(0, 0, 0, 0), argb(200, 1, 2, 3)]
        self.assertEqual(self.span(TINT, bds, [0, 0, argb(0, 255, 255, 255)]), bds)

    def test_coverage_mixes_byte_by_byte(self):
        bd = argb(255, 188, 198, 255)
        alphas = [1, 64, 128, 200, 254]
        out = self.span(TINT, [bd] * len(alphas), [argb(a, 0, 0, 0) for a in alphas])
        self.assertEqual(out, [mix(bd, matrix(bd, TINT), a) for a in alphas])

    def test_the_image_colour_does_not_matter_only_its_alpha(self):
        bd = argb(255, 40, 80, 120)
        self.assertEqual(self.span(TINT, [bd, bd], [argb(255, 0, 0, 0), argb(255, 255, 0, 255)]), [matrix(bd, TINT)] * 2)

    def test_identity_keeps_premultiplied_pixels(self):
        bds = [argb(255, 1, 2, 3), argb(128, 100, 50, 10), argb(255, 255, 255, 255), argb(17, 17, 0, 9)]
        self.assertEqual(self.span(IDENTITY, bds, [argb(255, 0, 0, 0)] * 4), bds)

    def test_a_clear_backdrop_maps_to_clear(self):
        m = TINT[:16] + [1, 1, 1, 1]   # a bias that would paint white if a clear pixel went through the matrix
        self.assertEqual(self.span(m, [0, 0], [argb(255, 0, 0, 0), argb(128, 0, 0, 0)]), [0, 0])

    def test_the_case_reads_the_frame_and_returns_the_tail(self):
        for ios in ((), (27,)):
            out = self.run_exe(*ios, 'frame', 2, 0)[0].split()
            self.assertEqual(out[0], '123456')
            # bias (0.5, 0.25, 1, 1) over an opaque backdrop under a covered pixel; the uncovered one is the backdrop
            self.assertEqual(int(out[1], 16), argb(255, 128, 64, 255), ios)
            self.assertEqual(int(out[2], 16), 0xff102030, ios)

    def test_a_translucent_bright_matrix_mixes_its_clamped_colour(self):
        # glass-4: a vibrancy background (identity + bias 1, alpha 0.48) over grey 0x80: the colour clamps to white before it is
        # premultiplied, so source-over gives 0.52 dst + 0.48 (the Mac's sheet), not dst + 0.48 (white)
        m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0.48, 1, 1, 1, 0]
        w = self.span(m, [argb(255, 128, 128, 128)], [argb(255, 0, 0, 0)])[0]
        self.assertEqual(w, argb(122, 122, 122, 122))
        r, g, b, a = channels(w)
        self.assertEqual(round(128 * (1 - a / 255) + r), 189, 'source-over of the span: 0.52 x 128 + 0.48 x 255')

    def test_the_plain_case_reads_the_destination_and_returns_the_tail(self):
        for ios in ((), (27,)):
            out = self.run_exe(*ios, 'plain')[0].split()
            self.assertEqual(out[0], '654321')
            self.assertEqual(int(out[1], 16), argb(122, 122, 122, 122), 'covered: the clamped white at alpha 0.48')
            self.assertEqual(int(out[2], 16), 0xff808080, 'uncovered: the destination')

    def test_the_span_is_untouched_when_unit_one_was_not_sampled(self):
        for units, coord in ((1, 0), (0, 0), (2, 4)):
            self.assertEqual(self.run_exe('frame', units, coord)[0].split(), ['123456', 'aaaaaaaa', 'bbbbbbbb'], (units, coord))

    def install(self, mode, *ios):
        rc, calls, length, branched, untouched, tail, table_same, fn = self.run_exe(*ios, 'install', mode)[0].split()
        return int(rc), int(calls), int(length), int(branched), int(untouched), int(tail, 16), int(table_same), int(fn)

    def test_install_branches_br_x11_to_the_island(self):
        for ios, base in (((), 0x1066cc), ((27,), 0x144ae8)):
            for mode in ('match', 'downsampled'):
                rc, calls, length, branched, untouched, tail, same, fn = self.install(mode, *ios)
                self.assertEqual((rc, calls, length, branched, untouched, same, fn), (0, 1, 112, 1, 0, 1, 1), (ios, mode))
                self.assertEqual(tail, base + 4 * 0x1e, 'the no-draw case is the tail')

    def test_island_words(self):
        text = HEADER.read_text()
        words = [int(w, 16) for w in __import__('re').findall(r'0x([0-9a-f]{8})u,\s+/\*', text)]
        self.assertEqual(words[:22], [0xd10123b0, 0xf8500210, 0x39404211, 0x7100ce3f, 0x540000e0, 0x71003a3f, 0x54000120,
                                      0x7100d23f, 0x54000041, 0xb400009b, 0xd61f0160, 0x58000170, 0x14000004, 0x58000170,
                                      0x14000002, 0x58000170, 0xaa1d03e0, 0xaa1703e1, 0xaa1a03e2, 0xd63f0200, 0xd61f0000,
                                      0xd503201f])
        # the slots the island and the case read are the ones the anchors pin
        for name, word in (('cvvb_load', 0xd10123a8), ('cvvb_buffer', 0xd10223a9), ('cvvb_unit1', 0xd101d3a8),
                           ('cvvb_case', 0x910282a4), ('cvvb_case', 0xd101c3a8), ('cvvb_case', 0xd10163a8)):
            block = text[text.index('fl_anchor_%s[]' % name):]
            self.assertIn('0x%08x' % word, block[:block.index('};')], name)

    def test_the_slots_are_the_ones_the_pinned_words_name(self):
        """scanline's own instructions say where its frame keeps what the cases read: sub xN, x29, #SLOT - 0x100 and then a load at -0x100"""
        text = HEADER.read_text() + HEADER.with_name('sw_cut_shadow.h').read_text()

        def row(name, runtime):
            block = text[text.index('fl_anchor_%s[]' % name):]
            line = next(x for x in block[:block.index('};')].split('\n') if runtime in x)
            return [int(w, 16) for w in line.split('}, 0x', 1)[1].split('{', 1)[1].split('}', 1)[0].split(',')]

        def slot(word):
            self.assertEqual(word & 0xffc003e0, 0xd10003a0, 'sub xN, x29, #imm')
            return 0x100 + (word >> 10 & 0xfff)

        for ios, runtime in (((), 'ios-26.5-23F77'), ((27,), 'ios-27.2-24B8117')):
            load, buffer, unit1, plain, inverted = (row(n, runtime) for n in ('cvvb_load', 'cvvb_buffer', 'cvvb_unit1', 'cvvb_case', 'cvcs_case'))
            self.assertEqual((plain[1] & 0xffc003ff, plain[7] & 0xffe0ffff), (0x910002a4, 0xaa0003e3), 'add x4, x21, #matrix; mov x3, the length')
            length = plain[7] >> 16 & 31
            self.assertEqual((buffer[3] & 31, inverted[6] >> 16 & 31), (length, length), 'the same register in all three places')
            self.assertEqual((slot(plain[5]), slot(inverted[7])), (slot(plain[5]),) * 2, "unit 0's span in two places")
            want = [slot(load[0]), slot(unit1[0]), slot(plain[5]), slot(buffer[0]), slot(plain[3]), slot(inverted[0]), slot(inverted[4]),
                    slot(buffer[5]), plain[1] >> 10 & 0xfff]
            self.assertEqual(self.run_exe(*ios, 'slots')[0].split(), ['%x' % v for v in want] + [str(length)], runtime)

    def test_any_mismatch_changes_nothing(self):
        for ios in ((), (27,)):
            for mode in ('word', 'branch', 'uuid', 'drawn', 'cut'):
                rc, calls, _length, branched, untouched, _tail, same, _fn = self.install(mode, *ios)
                self.assertEqual((rc != 0, calls, branched, untouched, same), (True, 0, 0, 1, 1), (ios, mode))


if __name__ == '__main__':
    unittest.main()
