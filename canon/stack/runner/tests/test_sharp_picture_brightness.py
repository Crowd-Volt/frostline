"""runtime/arm-genuine-ca/sw_backdrop_luma.h: only a picture that is shown tells the app how bright the page behind its glass is.

A sharp picture (`look --scale native`, `record --native`) renders the screen once more, at 2 or 3 pixels a point. QuartzCore asks for the brightness in that
render too, and the app took the answer for a change of the page: its tab bar went over to another material and back, half a second without its glass.
The header is compiled on the host, with stand-ins for the dyld-cache helpers and for dispatch, and asked as QuartzCore asks it.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/arm-genuine-ca/sw_backdrop_luma.h'
OUTPUT = ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m'
CC = shutil.which('cc')

DISPATCH = '''
typedef void *dispatch_queue_t;
#define DISPATCH_QUEUE_SERIAL 0
static dispatch_queue_t dispatch_queue_create(const char *n, void *a) { (void)n; (void)a; return (void *)1; }
static void dispatch_async_f(dispatch_queue_t q, void *c, void (*f)(void *)) { (void)q; f(c); }
'''

FIXTURE = r'''
#include <errno.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#define DH_CACHE_SCAN(...) _Static_assert(1, "")
#define DH_CACHE_TEXT(...) _Static_assert(1, "")
struct dh_img { char why[8]; };
static int dh_img_for(struct dh_img *im, const void *base) { (void)im; (void)base; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return 0; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { (void)at; (void)code; (void)len; return 0; }
static uint64_t mach_absolute_time(void) { return 0; }
#include "sw_backdrop_luma.h"

void *_Block_copy(const void *b) { return (void *)b; }
void _Block_release(const void *b) { (void)b; }
static int told; static float value;
static void invoke(void *block, float luma) { (void)block; told++; value = luma; }

int main(void) {
    static uint8_t px[8 * 8 * 4], s[0x100]; int32_t size[2] = {8, 8}, bounds[4] = {0, 0, 8, 8};
    size_t row = 32, cap = sizeof px; void *p = px; struct { void *isa; int flags, reserved; void (*invoke)(void *, float); } block = {0, 0, 0, invoke};
    _Static_assert(__builtin_offsetof(__typeof__(block), invoke) == 0x10, "a block's function");
    memset(px, 255, sizeof px);
    memcpy(s + 0x38, size, sizeof size); memcpy(s + 0x98, &row, sizeof row); memcpy(s + 0xa0, &p, sizeof p); memcpy(s + 0xb0, &cap, sizeof cap);
    int a = cvbl_calculate(0, s, bounds, &block); printf("shown %d told %d %.2f\n", a, told, value);
    memset(px, 0, sizeof px); for (int i = 3; i < (int)sizeof px; i += 4) px[i] = 255;   /* the page is black in the sharp render */
    cvbl_hold = 1; a = cvbl_calculate(0, s, bounds, &block); printf("sharp %d told %d %.2f\n", a, told, value);
    cvbl_hold = 0; a = cvbl_calculate(0, s, bounds, &block); printf("shown %d told %d %.2f\n", a, told, value);
    (void)cvbl_install; return 0;
}
'''


@unittest.skipUnless(CC, 'no C compiler')
class SharpPictureBrightness(unittest.TestCase):
    def test_the_app_hears_only_of_pictures_that_are_shown(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); (d / 'dispatch').mkdir(); (d / 'dispatch/dispatch.h').write_text(DISPATCH)
            anchors = '#define fl_anchor_cvsc_vtable_23F77 0\nstatic const struct fl_anchor_row *fl_test_no_vtable;\n'
            text = HEADER.read_text().replace('FL_ANCHOR(cvsc_vtable, qcBase)', 'fl_test_no_vtable')
            (d / 'sw_backdrop_luma.h').write_text(text); (d / 't.c').write_text(FIXTURE.replace('#include "sw_backdrop_luma.h"', anchors + '#include "sw_backdrop_luma.h"'))
            subprocess.run([CC, '-std=gnu11', '-O1', '-Wall', '-Wno-unused-function', '-I', str(d), '-o', str(d / 't'), str(d / 't.c')], check=True)
            out = subprocess.run([str(d / 't')], check=True, capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(out, ['shown 1 told 1 1.00', 'sharp 0 told 1 1.00', 'shown 1 told 2 0.00'])

    def test_every_sharp_render_is_one_the_app_does_not_hear_of(self):
        """renderNative is the only render that nothing shows, and the word stands for exactly as long as it runs"""
        lines = [l.strip() for l in OUTPUT.read_text().splitlines()]
        at = [i for i, l in enumerate(lines) if '_nativeBuffer,0,0,&t' in l]
        self.assertEqual(len(at), 1)
        self.assertTrue(lines[at[0] - 1].startswith('atomic_store(&cvbl_hold,1);'))
        self.assertTrue(lines[at[0] + 1].startswith('atomic_store(&cvbl_hold,0);'))
        self.assertEqual(sum(l.count('cvbl_hold') for l in lines), 2)


if __name__ == '__main__':
    unittest.main()
