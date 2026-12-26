"""runtime/arm-genuine-ca/sw_opacity_pair.h: the software renderer's case for a glass drop that settles (opacityPair, texture function 0x55).

The header is compiled on the host with the headers it follows and stand-ins for the dyld-cache helpers. The span must be Apple's shader to the last
level: picture x (1 - a) / (1 - a x alpha). On arm64 the island that is written over scanline's way for the late functions is run as it stands:
0x55 must reach the case and come back where scanline continues, every other function must run the word that was there and go on behind it.
"""
from pathlib import Path
import os
import platform
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/sw_opacity_pair.h'
CC = shutil.which('cc')
MOST = 0.998039186


def shader(word, a):
    """each byte of the premultiplied word as the shader gives it, before it is rounded"""
    share = (1 - a) / (1 - a * (word >> 24) / 255)
    return [(word >> b & 255) * share for b in (24, 16, 8, 0)]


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
#define ISLAND_NAME(line) ISLAND_JOIN(declared_, line)
#define ISLAND_JOIN(a, b) a##b
#define DH_CACHE_ISLAND(id, install, expr, size, site, ...) _Static_assert((expr) == (site), "island " id); \
    static const struct { const char *what; size_t len; } ISLAND_NAME(__LINE__) __attribute__((used, section("declared"))) = {id, size}
extern const struct { const char *what; size_t len; } __start_declared[], __stop_declared[];
struct dh_img { char why[8]; };
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)im; (void)base; (void)runtime; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return 0; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { memcpy((void *)at, code, len); return 0; }
static unsigned char *island; static size_t island_len; static int no_room;
static void *dh_island(const void *base, uintptr_t lo, uintptr_t hi, uintptr_t add, unsigned tries, const void *code, size_t len,
                       char *why, size_t whylen) {
    (void)base; (void)lo; (void)hi; (void)add; (void)tries;
    if (no_room) { snprintf(why, whylen, "no room"); return 0; }
    island = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    island_len = len; memcpy(island, code, len); return island;
}
#include "sw_minify.h"
#include "sw_cut_shadow.h"
#include "sw_vibrant.h"
#include "sw_opacity_pair.h"

static uint32_t num(const char *s) { return (uint32_t)strtoul(s, 0, 0); }

/* span AMOUNT word...: prints the span, then whether the word behind it is untouched; twice: into a buffer of its own, and in place */
static int span(int n, char **argv) {
    float a = strtof(argv[0], 0); uint32_t *in = calloc(n, 4), *out = calloc(n + 1, 4);
    for (int i = 0; i < n; i++) in[i] = num(argv[1 + i]);
    out[n] = 0x11223344u;
    cvop_span(out, in, a, (uint64_t)n); cvop_span(in, in, a, (uint64_t)n);
    for (int i = 0; i < n; i++) printf("%08x ", out[i]);
    printf("\n%d %d\n", out[n] == 0x11223344u, !memcmp(in, out, 4 * (size_t)n));
    return 0;
}

static unsigned char stack[0x400], state[0x40];
/* the slots as the pinned code names them, not as the header does: sub xN, x29, #A; ldur xN, [xN, #-0x100] and ldr s0, [x8, #B] */
static uint32_t slot(uint32_t sub) { return (sub >> 10 & 0xfff) + 0x100; }
static uint32_t picture[2] = {0xff102030u, 0x80402010u}, out[2];
static unsigned char *frame(unsigned function, float amount) {
    unsigned char *fp = stack + 0x300; void *p;
    out[0] = 0xaaaaaaaau; out[1] = 0xbbbbbbbbu; state[0x10] = (unsigned char)function; memcpy(state + 4 * (fl_anchor_cvop_amount[0].words[2] >> 10 & 0xfff), &amount, 4);
    p = state; memcpy(fp - slot(fl_anchor_cvop_amount[0].words[0]), &p, 8); p = picture; memcpy(fp - slot(fl_anchor_cvcs_case[0].words[7]), &p, 8);
    return fp;
}

/* a fake QuartzCore image: the pinned words and the real case table */
static const uint16_t real_cases[59] = {REAL_CASES};
static unsigned char *image;
static void put(const fl_anchor_row *a) { memcpy(image + a->offset, a->words, 4 * a->nwords); }
static int installed(const char *mode) {
    image = mmap(0, 0x2c2000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24};
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc); memcpy(image + 40, fl_anchor_cvop_late[0].uuid, 16);
    put(&fl_anchor_cvmin_cases[0]); put(&fl_anchor_cvvb_load[0]); put(&fl_anchor_cvcs_case[0]); put(&fl_anchor_cvop_late[0]); put(&fl_anchor_cvop_amount[0]);
    uint16_t *t = (uint16_t *)(image + 0x2c1226); memcpy(t, real_cases, sizeof real_cases);
    if (!strcmp(mode, "site")) image[fl_anchor_cvop_late[0].offset + 5] ^= 1;
    if (!strcmp(mode, "amount")) image[fl_anchor_cvop_amount[0].offset + 9] ^= 1;
    if (!strcmp(mode, "load")) image[fl_anchor_cvvb_load[0].offset + 1] ^= 1;
    if (!strcmp(mode, "unit0")) image[fl_anchor_cvcs_case[0].offset + 1] ^= 1;
    if (!strcmp(mode, "uuid")) image[40] ^= 1;
    if (!strcmp(mode, "tail")) for (int i = 0; i < 59; i++) if (t[i] == 0x1e) t[i] = 0x1f;
    if (!strcmp(mode, "bent")) t[43] = 0;   /* cvmin_cases_install ran first */
    no_room = !strcmp(mode, "room");
    return cvop_install(image);
}

#ifdef __aarch64__
/* scanline's registers where a late function arrives, then the island. Behind the site stands the test's own code: 2 and the flags of cmp w8, #0x4a */
long run_island(void *at, void *frame, void *span, uint64_t n, unsigned function);
extern char island_tail[], island_behind[];
__asm__(".text\n.globl run_island\n.globl island_tail\n.globl island_behind\n"
        "run_island: stp x29, x30, [sp, #-64]!\n stp x23, x24, [sp, #16]\n stp x26, x27, [sp, #32]\n"
        " mov x29, x1\n mov x23, x2\n mov x26, x3\n mov w8, w4\n br x0\n"
        "island_tail: mov x0, #1\n b 2f\n"
        "island_behind: cset x0, eq\n add x0, x0, #2\n"
        "2: ldp x26, x27, [sp, #32]\n ldp x23, x24, [sp, #16]\n ldp x29, x30, [sp], #64\n ret\n");
static int run(void) {
    if (installed("")) return 3;
    uintptr_t behind = (uintptr_t)island_behind, site = (uintptr_t)image + 0x106a1c, back; uint32_t b;
    memcpy(&b, (void *)site, 4); if (b >> 26 != 5) return 4;                        /* a branch now, */
    memcpy(&back, island + 48, 8); if (back != site + 4) return 5;                  /* and its way back is the word behind it */
    memcpy(island + 48, &behind, 8); cvop_tail = (uintptr_t)island_tail;
    mprotect(island, 4096, PROT_READ | PROT_EXEC); __builtin___clear_cache((char *)island, (char *)island + island_len);
    for (unsigned f = 0; f < 256; f++) { long way = run_island(island, frame(f, .5f), out, 2, f); printf("%u %ld %08x %08x\n", f, way, out[0], out[1]); }
    return 0;
}
#endif

int main(int argc, char **argv) {
    if (argc > 3 && !strcmp(argv[1], "span")) return span(argc - 3, argv + 2);
    if (argc == 3 && !strcmp(argv[1], "case")) {
        unsigned char *fp = frame(CVOP_FUNCTION, strtof(argv[2], 0));
        cvop_tail = 0x123456; printf("%lx", (unsigned long)cvop_case(fp, out, 2)); printf(" %08x %08x\n", out[0], out[1]); return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "install")) {
        int rc = installed(argv[2]); size_t declared = 0;
        for (size_t i = 0; i < (size_t)(__stop_declared - __start_declared); i++) if (!strcmp(__start_declared[i].what, "sw-opacity-pair")) declared = __start_declared[i].len;
        uint32_t w[4]; memcpy(w, image + 0x106a1c, 16);
        printf("%d %d %d %d\n", rc, w[0] == fl_anchor_cvop_late[0].words[0], !memcmp(w + 1, fl_anchor_cvop_late[0].words + 1, 12) || !strcmp(argv[2], "site"),
               island ? declared == island_len && cvop_tail == (uintptr_t)image + 0x106744 : -1);
        return 0;
    }
#ifdef __aarch64__
    if (argc == 2 && !strcmp(argv[1], "run")) return run();
#endif
    return 2;
}
'''


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
@unittest.skipUnless(HEADER.is_file(), 'runtime sources are outside this copy')
class SwOpacityPairTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cases = re.search(r'real_cases\[2\]\[60\] = \{\{([^}]*)\}', (Path(__file__).parent / 'test_sw_cut_shadow.py').read_text()).group(1)   # 23F77's case table
        src = Path(work.name) / 'sw_opacity_pair_test.c'
        src.write_text(FIXTURE.replace('REAL_CASES', cases))
        cls.exe = Path(work.name) / 'sw_opacity_pair_test'
        subprocess.run([CC, '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-Wno-unused-parameter', '-Wno-parentheses',
                        '-I', str(HEADER.parent), str(src), '-o', str(cls.exe), '-lm'], check=True, timeout=120)

    def run_exe(self, *args, **env):
        clean = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_SW_OPACITY_PAIR'}
        run = subprocess.run([str(self.exe), *map(str, args)], env={**clean, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.split('\n'), run.stderr

    def span(self, amount, words):
        (out, kept, *_), _ = self.run_exe('span', amount, *words)
        self.assertEqual(kept, '1 1', 'wrote past the span, or in place it is another picture')
        return [int(w, 16) for w in out.split()]

    def test_it_is_the_shader_to_the_last_level(self):
        words = [a << 24 | a << 16 | a // 2 << 8 | a // 7 for a in range(256)]
        for amount in (0.0028, 0.0541, 0.2224, 0.437, 0.5, 0.8319, 0.99, MOST):
            for word, got in zip(words, self.span(amount, words)):
                for want, byte in zip(shader(word, amount), (got >> 24, got >> 16 & 255, got >> 8 & 255, got & 255)):
                    self.assertLess(abs(want - byte), 0.51, (amount, hex(word), hex(got)))

    def test_what_is_opaque_stays_and_what_is_clear_stays_clear(self):
        words = [0xff102030, 0, 0xffffffff, 0xff000000]
        for amount in (0, 0.3, 0.7, MOST, 1):
            self.assertEqual(self.span(amount, words), words, amount)

    def test_an_amount_of_nothing_changes_nothing(self):
        words = [a << 24 | a << 16 | a << 8 | a for a in range(256)]
        for amount in ('0', '-0', '-0.4', '-inf', 'nan'):
            self.assertEqual(self.span(amount, words), words, amount)

    def test_at_and_above_apples_limit_there_is_no_division_by_nothing(self):
        words = [a << 24 | a << 16 | a << 8 | a for a in range(256)]
        most = self.span(MOST, words)
        for amount in ('1', '1.5', 'inf'):
            self.assertEqual(self.span(amount, words), most, amount)
        self.assertEqual(most[255], 0xffffffff)
        self.assertLessEqual(most[128], 0x01010101, 'half a glass is gone at the end, but for a rounded half level')

    def test_a_colour_is_never_brighter_than_its_alpha(self):
        words = [a << 24 | a << 16 | max(a - 1, 0) << 8 | a for a in range(256)]
        for amount in (0.01, 0.33, 0.66, 0.97):
            out = self.span(amount, words)
            for w in out:
                self.assertLessEqual(max(w >> 16 & 255, w >> 8 & 255, w & 255), w >> 24, hex(w))
            self.assertEqual([w >> 24 for w in out], sorted(w >> 24 for w in out))

    def test_the_case_reads_the_frame(self):
        (line, *_), _ = self.run_exe('case', 0.5)
        half = [round(v) for v in shader(0x80402010, 0.5)]
        self.assertEqual(line.split(), ['123456', 'ff102030', '%02x%02x%02x%02x' % tuple(half)])

    def test_the_branch_is_written_only_on_the_pinned_image(self):
        for mode in ('ok', 'bent'):
            (line, *_), said = self.run_exe('install', mode)
            self.assertEqual(line.split(), ['0', '0', '1', '1'], 'one word is written, and the island has the size its declaration reserves')
            self.assertIn('MEASURED frostline-sw-opacity-pair installed', said)
        for mode in ('site', 'amount', 'load', 'unit0', 'uuid', 'tail', 'room'):
            (line, *_), said = self.run_exe('install', mode)
            rc, same, rest, _ = line.split()
            self.assertEqual((rc != '0', same, rest), (True, '1', '1'), mode)
            self.assertIn('refused', said)
            self.assertNotIn('installed', said)

    def test_the_switch_leaves_it_as_it_was(self):
        (line, *_), said = self.run_exe('install', 'ok', FROSTLINE_SW_OPACITY_PAIR='0')
        self.assertEqual(line.split(), ['0', '1', '1', '-1'])
        self.assertIn('frostline-sw-opacity-pair off', said)
        (line, *_), _ = self.run_exe('install', 'ok', FROSTLINE_SW_OPACITY_PAIR='1')   # only 0 turns it off
        self.assertEqual(line.split(), ['0', '0', '1', '1'])

    @unittest.skipUnless(platform.machine() == 'aarch64', 'runs arm64 code')
    def test_the_island_takes_only_its_own_function(self):
        lines, _ = self.run_exe('run')
        half = '%02x%02x%02x%02x' % tuple(round(v) for v in shader(0x80402010, 0.5))
        for f, line in zip(range(256), lines):
            if f == 0x55:
                self.assertEqual(line.split(), ['85', '1', 'ff102030', half])
            else:   # 3: with the flags of the word that was there, which its next word reads (b.eq to 0x4a's case)
                self.assertEqual(line.split(), [str(f), '3' if f == 0x4a else '2', 'aaaaaaaa', 'bbbbbbbb'])

    def test_the_runner_knows_the_switch(self):
        rows = re.search(r'^ROLLBACK_SWITCHES = \((.*?)^\)', (ROOT / 'runtime/app-runner/run.py').read_text(), re.S | re.M).group(1)
        self.assertRegex(rows, r"\('FROSTLINE_SW_OPACITY_PAIR', '0', \('DisplayHost',\)\)")
        self.assertIn('getenv("FROSTLINE_SW_OPACITY_PAIR")', HEADER.read_text())

    def test_the_display_host_installs_it(self):
        host = (HEADER.parent / 'genuine_ca_output.m').read_text()
        self.assertLess(host.index('#include "sw_vibrant.h"'), host.index('#include "sw_opacity_pair.h"'))
        self.assertRegex(host, re.compile(r'\(void\)cvvb_install\(_base\);[^\n]*\n\s*\(void\)cvop_install\(_base\)'))


if __name__ == '__main__':
    unittest.main()
