"""runtime/arm-genuine-ca/sw_backdrop_luma.h, sw_surface_clear.h and sw_ignore_alpha.h by runtime build, on the Linux host.

The headers are compiled with stand-ins for the dyld-cache helpers and for libdispatch. A fake QuartzCore image holds one
build's words and tables, and a fake surface has its fields where that build has them. iOS 27 moved the fields by 8 bytes, the
functions to other vtable slots and the capability bit from 26 to 29; what 26.5 gets must stay what it was.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CA = ROOT / "runtime/arm-genuine-ca"
CC = shutil.which("cc")

# build: slot of create_surface, slot of calculate_average_luma, shift of the surface's fields, the gate's bit
BUILDS = {
    "ios-26.5-23F77": (91, 104, 0, 26),
    "ios-27.2-24B8117": (96, 109, 8, 29),
}

FIXTURE = r"""
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#define DH_CACHE_POINTERS(id, install, expr, off, slots) _Static_assert((expr) == (off), "pin " id)
#define DH_CACHE_TEXT(id, install, expr, off, len) _Static_assert((expr) == (off), "pin " id)
#define DH_CACHE_SCAN(id, install, expr, lo, hi, want, n) _Static_assert((expr) == (lo), "pin " id)
struct dh_img { char why[8]; };
static uintptr_t *vtable, *blend;
static uint32_t blend_at;
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)im; (void)base; (void)runtime; return 0; }
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)len; return rel == blend_at ? blend : vtable; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { memcpy((void *)at, code, len); return 0; }
static uint64_t mach_absolute_time(void) { return 0; }
#include "sw_ignore_alpha.h"
#include "sw_surface_clear.h"
#include "sw_backdrop_luma.h"
void *_Block_copy(const void *b) { return (void *)b; }
void _Block_release(const void *b) { (void)b; }

static float told = -1;
static int words;
static void tell(void *block, float luma) { (void)block; told = luma; words += luma >= 0; }
/* the whole block of update_backdrop_luma: 0x48 bytes, the layer at +0x20 and its client at +0x40 */
static struct { uint64_t zero, size; } about = {0, 0x48};
static struct { void *isa; int flags, reserved; void (*invoke)(void *, float); void *about; uint64_t layer, rest[3]; uint32_t client, pid; } block = {.invoke = tell, .about = &about, .layer = 1, .client = 1};
_Static_assert(sizeof block == 0x48, "a whole block");
/* an update of the display with one backdrop that asks for its brightness, the layer ID of client 1 (READ: see cvbl_listening) */
static char update[0x240], entry[0x10], node[0x110], layer[0x90], object[0x20], state[0x20], context[0x20];
static void lists(uint64_t id) {
    static char *data = object; char *p; uint32_t flags = 0x403, client = 1;
    memset(update, 0, sizeof update);
    if (id) { p = entry; memcpy(update + 0x230, &p, 8); }
    p = node; memcpy(entry + 8, &p, 8); p = layer; memcpy(node + 0x20, &p, 8); p = state; memcpy(node + 0x100, &p, 8);
    p = (char *)&data; memcpy(layer + 0x88, &p, 8); p = context; memcpy(state + 0x10, &p, 8);
    memcpy(object + 0xc, &flags, 4); memcpy(object + 0x10, &id, 8); memcpy(context + 0x10, &client, 4);
    cvbl_listening(update);
}
enum { W = 8, H = 4, ROW = 48 };
static unsigned char pixels[ROW * H], surface[0x100];
static unsigned shift_of_test;
static void surface_make(void) {
    unsigned char *f = surface + shift_of_test; void *p = pixels; size_t st = ROW, cap = sizeof pixels; int32_t size[2] = {W, H};
    memset(surface, 0, sizeof surface); memset(pixels, 0x5a, sizeof pixels);
    memcpy(f + 0x28, size, 8); memcpy(f + 0x38, size, 8);
    memcpy(f + 0x98, &st, 8); memcpy(f + 0xa0, &p, 8); memcpy(f + 0xa8, &cap, 8); memcpy(f + 0xb0, &cap, 8);
}
static void *create(void *ctx, int type, const void *b, unsigned flags, const void *props, const void *name) {
    (void)ctx; (void)type; (void)b; (void)flags; (void)props; (void)name; surface_make(); return surface;
}
static const fl_anchor_row *row(const fl_anchor_row *r, unsigned n, const char *build) {
    for (unsigned i = 0; i < n; i++) if (!strcmp(r[i].runtime, build)) return &r[i];
    exit(2);
}
#define ROW_OF(name) row(fl_anchor_##name, sizeof fl_anchor_##name / sizeof *fl_anchor_##name, build)

/* BUILD MODE CREATE_SLOT LUMA_SLOT SHIFT */
int main(int argc, char **argv) {
    if (argc != 6) return 2;
    const char *build = argv[1], *mode = argv[2]; int cs = atoi(argv[3]), ls = atoi(argv[4]); shift_of_test = (unsigned)atoi(argv[5]);
    const fl_anchor_row *vt = ROW_OF(cvsc_vtable), *mk = ROW_OF(cvsc_create_surface), *lu = ROW_OF(cvbl_calculate_luma),
                        *up = ROW_OF(cvbl_update_caps), *bt = ROW_OF(cvia_table);
    unsigned char *image = mmap(0, 0x200000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    uint32_t h[8] = {0xfeedfacfu, 0, 0, 0, 1, 24}, lc[2] = {0x1b, 24}, was[4], now[4];
    memcpy(image, h, sizeof h); memcpy(image + 32, lc, sizeof lc); memcpy(image + 40, vt->uuid, 16);
    if (!strcmp(mode, "uuid")) image[40] ^= 1;
    memcpy(image + up->offset, up->words, 4 * up->nwords); if (!strcmp(mode, "words")) image[up->offset + 4] ^= 1;
    memcpy(was, image + up->offset, 16);
    size_t page = (size_t)getpagesize();
    vtable = mmap(0, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    for (int i = 0; i < 200; i++) vtable[i] = (uintptr_t)image + 0x40 + (uintptr_t)i * 4;
    if (!strcmp(mode, "late")) vtable[120] = (uintptr_t)image + lu->offset;   /* behind 26.5's range, inside 27's */
    else if (strcmp(mode, "slot")) vtable[ls] = (uintptr_t)image + lu->offset;
    if (!strcmp(mode, "twice")) vtable[ls + 1] = vtable[ls];
    vtable[cs] = (uintptr_t)image + mk->offset;
    blend = mmap(0, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0); blend_at = bt->offset;
    for (int i = 0; i < 60; i++) blend[i] = i == 22 || i == 23 || i == 27 ? 0 : (uintptr_t)image + 0x400 + (uintptr_t)i;
    blend[12] = (uintptr_t)image + ROW_OF(cvia_kernel_add)->offset; blend[13] = (uintptr_t)image + ROW_OF(cvia_kernel_subs)->offset;
    blend[26] = (uintptr_t)image + ROW_OF(cvia_kernel_plusd)->offset;
    int ia = cvia_install(image), sc = cvsc_install(image), bl = cvbl_install(image);
    memcpy(now, image + up->offset, 16);
    printf("installs %d %d %d\n", !ia, !sc, !bl);
    printf("blend %d\n", blend[22] == (uintptr_t)cvia_plusl && blend[23] == (uintptr_t)cvia_subs && blend[27] == (uintptr_t)cvia_plusd);
    printf("slots %d %d\n", vtable[cs] == (uintptr_t)cvsc_create, vtable[ls] == (uintptr_t)cvbl_calculate);
    printf("words %08x %08x %d\n", now[0], now[1], was[2] == now[2] && was[3] == now[3]);
    if (bl || sc) return 0;
    cvsc_orig = create;
    unsigned char *s = cvsc_create(0, 1, 0, 0, 0, 0); int dirty = 0;
    for (size_t i = 0; i < sizeof pixels; i++) dirty += pixels[i] != 0;
    printf("dirty %d\n", dirty);
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) { unsigned char *q = pixels + y * ROW + x * 4; q[0] = q[1] = q[2] = x < W / 2 ? 0 : 255; q[3] = 255; }
    int32_t all[4] = {0, 0, W, H}, right[4] = {W / 2, 0, W, H};
    int a = cvbl_calculate(0, s, all, &block); float half = told;
    int b = cvbl_calculate(0, s, right, &block); float full = told; void *mark = s;
    int32_t left[4] = {0, 0, W / 2, H}; (void)cvbl_calculate(0, s, left, &block);   /* the place turned black */
    printf("black %.3f kept %d\n", told, (int)cvbl_kept);
    memcpy(s + shift_of_test + 0x48, &mark, 8);
    printf("luma %d %.3f %d %.3f protected %d\n", a, half, b, full, cvbl_calculate(0, s, all, &block));
    memset(s + shift_of_test + 0x48, 0, 8);
#define SAYS(place) (words = 0, (void)cvbl_calculate(0, s, place, &block), words)
    block.layer = 2;
    int never[2] = {SAYS(all), SAYS(all)};   /* nobody said who listens */
    lists(2);
    int first = SAYS(all), again = SAYS(all), other = SAYS(right), again2 = SAYS(right);
    lists(2); int on = SAYS(right);
    lists(3); lists(2); int back = SAYS(right);   /* its page went and came */
    lists(0); lists(2); int back2 = SAYS(right);
    printf("told %d %d %d %d %d %d %d %d %d\n", never[0], never[1], first, again, other, again2, on, back, back2);
    return 0;
}
"""

DISPATCH = r"""
typedef void *dispatch_queue_t;
#define DISPATCH_QUEUE_SERIAL 0
static inline dispatch_queue_t dispatch_queue_create(const char *n, void *a) { (void)a; return (void *)n; }
static inline void dispatch_async_f(dispatch_queue_t q, void *c, void (*f)(void *)) { (void)q; f(c); }
"""


@unittest.skipUnless(
    CC and (CA / "sw_backdrop_luma.h").is_file(), "needs cc and the runtime sources"
)
class SwBackdropLuma(unittest.TestCase):
    exe: Path

    @classmethod
    def setUpClass(cls) -> None:
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        d = Path(work.name)
        (d / "dispatch").mkdir()
        (d / "dispatch/dispatch.h").write_text(DISPATCH)
        (d / "t.c").write_text(FIXTURE)
        cls.exe = d / "t"
        flags = "-std=gnu11 -O2 -Wall -Werror -Wno-unused-function -Wno-misleading-indentation".split()
        subprocess.run(
            [CC, *flags, f"-I{d}", f"-I{CA}", str(d / "t.c"), "-o", str(cls.exe)],
            check=True,
            timeout=120,
        )

    def run_build(self, build: str, mode: str) -> dict[str, list[str]]:
        create, luma, shift, _ = BUILDS[build]
        argv = [str(self.exe), build, mode, str(create), str(luma), str(shift)]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = {n: v for n, *v in (line.split() for line in r.stdout.splitlines())}
        out["said"] = r.stderr.splitlines()
        return out

    def test_every_build_measures_the_backdrop_it_was_asked_for(self) -> None:
        for build, (_, _, _, bit) in BUILDS.items():
            with self.subTest(build=build):
                out = self.run_build(build, "match")
                self.assertEqual(out["installs"], ["1", "1", "1"])
                self.assertEqual(out["blend"], ["1"])
                self.assertEqual(out["slots"], ["1", "1"])
                first, second, rest = out["words"]
                want = {
                    26: (0x0006, 0x0016),
                    29: (0x0006, 0x0086),
                }[bit]
                for word, imm in zip((first, second), want, strict=True):
                    value = ((int(word, 16) >> 5) & 0xFFFF) << 16
                    self.assertEqual(value, imm << 16 | 1 << bit)
                self.assertEqual(rest, "1")
                self.assertEqual(out["dirty"], ["0"])
                self.assertEqual(
                    out["luma"], ["1", "0.500", "1", "1.000", "protected", "0"]
                )

    def test_only_a_build_whose_block_was_read_waits_with_black(self) -> None:
        for build, want in (
            ("ios-26.5-23F77", ["1.000", "kept", "1"]),
            ("ios-27.2-24B8117", ["0.000", "kept", "0"]),
        ):
            self.assertEqual(self.run_build(build, "match")["black"], want, build)

    def test_26_5_gets_the_words_it_always_got(self) -> None:
        out = self.run_build("ios-26.5-23F77", "match")
        self.assertEqual(out["words"], ["52a080c8", "52a082ca", "1"])

    def test_a_word_that_still_holds_is_not_said_again(self) -> None:
        """a tap on a tab drew the page once more, and the app heard its brightness again just after it had stopped listening: back on that page UIKit
        began with that number, and the edge under the tab bar was dark where a Mac's simulator shows it bright"""
        self.assertEqual(self.run_build("ios-26.5-23F77", "match")["told"], "1 1 1 0 1 0 0 1 1".split())
        self.assertEqual(self.run_build("ios-27.2-24B8117", "match")["told"], ["1"] * 9)   # its block was not read: every word goes out

    def test_the_display_says_who_listens_before_each_of_its_own_pictures(self) -> None:
        """also before one that is not drawn: nobody says it otherwise, and every word goes out again without any other sign"""
        text = (CA / "genuine_ca_output.m").read_text()
        raster = text[text.index("static int cvDemandRaster(void *server") :]
        says = "if(atomic_load(&cvdmg.own)==update)cvbl_listening(update);"
        self.assertEqual(text.count("cvbl_listening("), 1)
        self.assertLess(raster.index(says), raster.index("if(cvDemand.armed &&"))

    def test_a_difference_leaves_quartzcore_alone(self) -> None:
        for build in BUILDS:
            for mode in ("uuid", "words", "slot"):
                with self.subTest(build=build, mode=mode):
                    out = self.run_build(build, mode)
                    good = self.run_build(build, "match")
                    self.assertEqual(out["installs"][2], "0")
                    self.assertEqual(out["slots"][1], "0")
                    self.assertNotEqual(out["words"][:2], good["words"][:2])
                    luma = [x for x in out["said"] if "sw-backdrop-luma" in x]
                    self.assertTrue(luma and "refused" in luma[0], out["said"])

    def test_two_slots_with_the_function_are_refused(self) -> None:
        for build in BUILDS:
            with self.subTest(build=build):
                out = self.run_build(build, "twice")
                self.assertEqual((out["installs"][2], out["slots"][1]), ("0", "0"))
                self.assertIn("two slots hold", " ".join(out["said"]))

    def test_26_5_searches_no_further_than_it_always_did(self) -> None:
        for build, found in (("ios-26.5-23F77", "0"), ("ios-27.2-24B8117", "1")):
            with self.subTest(build=build):
                self.assertEqual(self.run_build(build, "late")["installs"][2], found)

    def test_an_unknown_build_is_refused_in_words_by_every_patch(self) -> None:
        for build in BUILDS:
            with self.subTest(build=build):
                out = self.run_build(build, "uuid")
                self.assertEqual(out["installs"], ["0", "0", "0"])
                self.assertEqual(out["blend"], ["0"])
                self.assertEqual(out["slots"], ["0", "0"])
                for name in ("ignore-alpha", "surface-clear", "backdrop-luma"):
                    said = [x for x in out["said"] if f"frostline-sw-{name}" in x]
                    self.assertTrue(said and "refused" in said[0], (name, out["said"]))


if __name__ == "__main__":
    unittest.main()
