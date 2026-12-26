"""runtime/arm-genuine-ca/sw_opacity_pair.h: the software renderer's draw of a layer that fades as one of a pair (Apple's opacityPair filter).

The header is compiled on the host with sw_minify.h and stand-ins for the dyld-cache helpers, and installed into a made-up image that holds the pinned
words. On arm64 the 13 words it writes are run as they stand, with made-up functions at their two calls: the draw must ask for function 8 with a clear
colour and the strength 1 - a x a, and leave every register its caller needs.
"""
from pathlib import Path
import os
import platform
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/sw_opacity_pair.h'
CC = shutil.which('cc')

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
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)im; (void)base; (void)runtime; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return 0; }
static int writes;
static int dh_code_write(uintptr_t at, const void *code, size_t len) { writes++; memcpy((void *)at, code, len); return 0; }
#include "sw_minify.h"
#include "sw_opacity_pair.h"

static const uint16_t real_cases[59] = {0x0000,0x039b,0x03e2,0x0449,0x041b,0x0310,0x03e9,0x02d6,0x0340,0x0278,0x0404,0x02e4,0x001e,0x001e,0x02fd,0x04be,0x03c8,0x001e,0x001e,0x001e,0x04d6,0x001e,0x001e,0x001e,0x036d,0x0299,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x001e,0x047b,0x03d8,0x03fa,0x01d4,0x0485,0x018a,0x001e,0x0236};
enum { IMAGE = 0x2c2000, DRAW = 0xd209c };
static void put(unsigned char *image, const fl_anchor_row *a) { memcpy(image + a->offset, a->words, 4 * a->nwords); }

/* install MODE: a made-up QuartzCore; prints rc, writes, the 13 words, and whether every other byte is unchanged */
static unsigned char *installed(const char *mode, int *rc, int *same) {
    unsigned char *image = mmap(0, IMAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0), *was = malloc(IMAGE);
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24};
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc); memcpy(image + 40, fl_anchor_cvop_draw[0].uuid, 16);
    put(image, &fl_anchor_cvmin_cases[0]); put(image, &fl_anchor_cvop_draw[0]); put(image, &fl_anchor_cvop_quads[0]); put(image, &fl_anchor_cvop_colour[0]);
    uint16_t *t = (uint16_t *)(image + 0x2c1226); memcpy(t, real_cases, sizeof real_cases);
    if (!strcmp(mode, "draw")) image[DRAW + 13] ^= 1;
    if (!strcmp(mode, "quads")) image[DRAW + 49] ^= 1;
    if (!strcmp(mode, "colour")) image[fl_anchor_cvop_colour[0].offset + 1] ^= 1;
    if (!strcmp(mode, "case")) t[7] = 0x001e;   /* function 8 draws nothing */
    if (!strcmp(mode, "table")) t[40] += 1;
    if (!strcmp(mode, "uuid")) image[40] ^= 1;
    memcpy(was, image, IMAGE);
    *rc = cvop_install(image);
    *same = !memcmp(image, was, DRAW) && !memcmp(image + DRAW + 52, was + DRAW + 52, IMAGE - DRAW - 52);
    return image;
}

#ifdef __aarch64__
static unsigned char state[0x40], context[0x40];
static struct { uint64_t x0, x1, x2; float s0; int calls; } bound, quads;
static void bind_filter(uint64_t x0, uint64_t x1, uint64_t x2, float s0) {
    bound.x0 = x0; bound.x1 = x1; bound.x2 = x2; bound.s0 = s0; bound.calls++;
    __asm__ volatile("movi v0.2d, #0\n movi v1.2d, #0\n mov x8, #0\n mov x9, #0\n" ::: "v0", "v1", "x8", "x9");   /* a call keeps none of these */
}
static void quads_colour(uint64_t x0, uint64_t x1, uint64_t x2, float s0) { quads.x0 = x0; quads.x1 = x1; quads.x2 = x2; quads.s0 = s0; quads.calls++; }
static int plain_quads;
static void quads_plain(void) { plain_quads++; }
/* the words' surroundings as the filter leaves them: x19 context, x20 surface, d8 scale, s1 the amount */
void run_draw(void *code, void *ctx, void *surface, float scale, float amount);
__asm__(".text\n.globl run_draw\nrun_draw: stp x29, x30, [sp, #-64]!\n stp x19, x20, [sp, #16]\n stp d8, d9, [sp, #32]\n mov x29, sp\n sub sp, sp, #32\n"
        " mov x19, x1\n mov x20, x2\n fmov s8, s0\n mov x16, x0\n mov x0, x19\n mov x1, x20\n mov w2, #0\n blr x16\n"
        " mov sp, x29\n ldp d8, d9, [sp, #32]\n ldp x19, x20, [sp, #16]\n ldp x29, x30, [sp], #64\n ret\n");
static void jump(unsigned char *at, void *to) { uint32_t c[2] = {0x58000050u, 0xd61f0200u}; memcpy(at, c, 8); memcpy(at + 8, &to, 8); }
static int run(float amount) {
    int rc, same; unsigned char *image = installed("", &rc, &same); void *p = state;
    if (rc) return 3;
    jump(image + 0x1ecb6c, (void *)bind_filter); jump(image + 0x1ecdd4, (void *)quads_plain); jump(image + 0x1ecc30, (void *)quads_colour);
    uint32_t ret[4] = {0xa9bf7bfdu, 0, 0xa8c17bfdu, 0xd65f03c0u};   /* stp x29, x30, [sp, #-16]!   the 13 words   ldp x29, x30, [sp], #16   ret */
    memcpy(image + DRAW - 4, ret, 4); memcpy(image + DRAW + 52, ret + 2, 8);
    memcpy(context + 16, &p, 8); memset(state, 0x5a, sizeof state);
    mprotect(image, IMAGE, PROT_READ | PROT_EXEC); __builtin___clear_cache((char *)image, (char *)image + IMAGE);
    run_draw(image + DRAW - 4, context, state + 0x30, 3.f, amount);
    float t; memcpy(&t, state + 24, 4);
    printf("%d %.6f %d %d %d %d %d\n", state[16], t, bound.calls, quads.calls, plain_quads,
           quads.x0 == (uint64_t)context && quads.x1 == (uint64_t)(state + 0x30) && quads.x2 == 0 && quads.s0 == 3.f,
           state[15] == 0x5a && state[17] == 0x5a && state[23] == 0x5a && state[28] == 0x5a);
    return 0;
}
#endif

int main(int argc, char **argv) {
    if (argc == 3 && !strcmp(argv[1], "install")) {
        int rc, same; unsigned char *image = installed(argv[2], &rc, &same);
        printf("%d %d %d", rc, writes, same);
        for (int i = 0; i < 13; i++) { uint32_t w; memcpy(&w, image + DRAW + 4 * i, 4); printf(" %08x", w); }
        printf("\n"); return 0;
    }
#ifdef __aarch64__
    if (argc == 3 && !strcmp(argv[1], "run")) return run(strtof(argv[2], 0));
#endif
    return 2;
}
'''

APPLE = ('3d8003e1 94046ab3 f9400a68 52800aa9 39004109 f9400a68 3dc003e0 4e040400 3c818100 aa1303e0 aa1403e1 4ea81d00 94046b42').split()
OURS = ('1e204029 94046ab3 f9400a68 52800109 39004109 1e2e1000 1f098120 bd001900 d2800002 aa1303e0 aa1403e1 4ea81d00 94046ad9').split()


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
@unittest.skipUnless(HEADER.is_file(), 'runtime sources are outside this copy')
class SwOpacityPairTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        src = Path(work.name) / 'sw_opacity_pair_test.c'
        src.write_text(FIXTURE)
        cls.exe = Path(work.name) / 'sw_opacity_pair_test'
        subprocess.run([CC, '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-unused-parameter',
                        '-I', str(HEADER.parent), str(src), '-o', str(cls.exe), '-lm'], check=True, timeout=120)

    def run_exe(self, *args, **env):
        clean = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_SW_')}
        run = subprocess.run([str(self.exe), *map(str, args)], env={**clean, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.split(), run.stderr

    def test_seven_words_are_written_on_the_pinned_image(self):
        (rc, writes, same, *words), said = self.run_exe('install', 'ok')
        self.assertEqual((rc, writes, same, words), ('0', '1', '1', OURS))
        self.assertEqual(sum(a != b for a, b in zip(APPLE, OURS)), 7)
        self.assertIn('MEASURED frostline-sw-opacity-pair installed', said)

    def test_nothing_is_written_when_a_word_differs(self):
        for mode in ('draw', 'quads', 'colour', 'case', 'table', 'uuid'):
            (rc, writes, same, *words), said = self.run_exe('install', mode)
            self.assertEqual((rc != '0', writes, same), (True, '0', '1'), mode)
            self.assertNotEqual(words, OURS, mode)
            self.assertIn('refused', said, mode)
            self.assertNotIn('installed', said, mode)

    def test_the_switch_leaves_the_filter_as_it_was(self):
        (rc, writes, same, *words), said = self.run_exe('install', 'ok', FROSTLINE_SW_OPACITY_PAIR='0')
        self.assertEqual((rc, writes, same, words), ('0', '0', '1', APPLE))
        self.assertIn('frostline-sw-opacity-pair off', said)
        self.assertEqual(self.run_exe('install', 'ok', FROSTLINE_SW_OPACITY_PAIR='1')[0][3:], OURS, 'only 0 turns it off')

    @unittest.skipUnless(platform.machine() == 'aarch64', 'runs arm64 code')
    def test_the_words_draw_with_function_8_a_clear_colour_and_the_strength(self):
        for a in (0, 0.25, 0.5, 0.75, 0.998):
            function, strength, bound, coloured, plain, args, rest = self.run_exe('run', a)[0]
            self.assertEqual((function, bound, coloured, plain, args, rest), ('8', '1', '1', '0', '1', '1'), a)
            self.assertAlmostEqual(float(strength), 1 - a * a, places=5)

    def test_the_display_host_installs_it(self):
        host = (HEADER.parent / 'genuine_ca_output.m').read_text()
        self.assertLess(host.index('#include "sw_minify.h"'), host.index('#include "sw_opacity_pair.h"'))
        self.assertLess(host.index('(void)cvmin_cases_install(_base);'), host.index('(void)cvop_install(_base);'))


if __name__ == '__main__':
    unittest.main()
