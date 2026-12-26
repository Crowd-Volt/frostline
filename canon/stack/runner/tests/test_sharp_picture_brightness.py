"""runtime/arm-genuine-ca/sw_backdrop_luma.h: only a picture that is shown tells the app how bright the page behind its glass is.

A sharp picture (`look --scale native`, `record --native`) renders the screen once more, at 2 or 3 pixels a point. QuartzCore asks for the brightness in that
render too, and the app took the answer for a change of the page: its tab bar went over to another material and back, half a second without its glass.
A page that turned black is told when it is black still after 310 ms. One that an animation brings in is empty until the animation begins.
The header is compiled on the host, with stand-ins for the dyld-cache helpers, for dispatch and for the clock, and asked as QuartzCore asks it.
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
#include <time.h>
#include <unistd.h>
#define DH_CACHE_SCAN(...) _Static_assert(1, "")
#define DH_CACHE_TEXT(...) _Static_assert(1, "")
struct dh_img { char why[8]; };
static int dh_img_for(struct dh_img *im, const void *base) { (void)im; (void)base; return 0; }
static void *dh_img_addr(const struct dh_img *im, uint64_t rel, size_t len) { (void)im; (void)rel; (void)len; return 0; }
static int dh_code_write(uintptr_t at, const void *code, size_t len) { (void)at; (void)code; (void)len; return 0; }
static int dh_row_27(const char *runtime) { return !strncmp(runtime, "ios-27.", 7); }
static int dh_img_row(struct dh_img *im, const void *base, const char *runtime) { (void)runtime; return dh_img_for(im, base); }
static unsigned cvsc_field_shift(const char *runtime) { return dh_row_27(runtime) ? 8 : 0; }
static uint64_t mach_absolute_time(void) { return 0; }
static uint64_t ms;   /* the clock */
#define clock_gettime(c, t) ((t)->tv_sec = (time_t)(ms / 1000), (t)->tv_nsec = (long)(ms % 1000 * 1000000))
#include "sw_backdrop_luma.h"

void *_Block_copy(const void *b) { return (void *)b; }
void _Block_release(const void *b) { (void)b; }
static int told, called, loud; static float value;
static void invoke(void *block, float luma) { called++; (void)block; if (loud) printf(luma < 0 ? "x" : "=%.2f", luma); if (luma >= 0) { told++; value = luma; } }

static uint8_t px[8 * 8 * 4], s[0x100]; static int32_t bounds[4] = {0, 0, 8, 8};
/* the block QuartzCore hands over: 0x48 bytes, the layer at +0x20 and its client at +0x40 */
static struct { uint64_t zero, size; } about = {0, 0x48};
typedef struct { void *isa; int flags, reserved; void (*invoke)(void *, float); void *about; uint64_t layer, rect; void *surface, *context; uint32_t client, pid; } asked;
_Static_assert(sizeof(asked) == 0x48 && __builtin_offsetof(asked, invoke) == 0x10 && __builtin_offsetof(asked, about) == 0x18 && __builtin_offsetof(asked, layer) == 0x20 &&
               __builtin_offsetof(asked, client) == 0x40, "the block of update_backdrop_luma");
static int accepted;
static void paint(int white) { memset(px, white == 1 ? 255 : 0, sizeof px); if (white != 2) for (int i = 3; i < (int)sizeof px; i += 4) px[i] = 255; }
/* at AT ms the LAYER of CLIENT is asked for, white (1), black (0) or with nothing drawn there (2). What went out by then is printed by invoke */
static int ask(uint64_t at, int white, uint64_t layer, uint32_t client) {
    static asked blocks[400]; static int n; asked *b = &blocks[n++];
    *b = (asked){.invoke = invoke, .about = &about, .layer = layer, .client = client};
    ms = at; paint(white); int a = cvbl_calculate(0, s, bounds, b); accepted += a; return a;
}
static void page(uint64_t at, int white) { printf(" %llu:", (unsigned long long)at); if (!ask(at, white, 7, 1)) printf("no"); }
static int ours(uint32_t client) { return client == 9; }   /* the status bar's window */
static void bar(uint64_t at, int white, uint64_t layer) { printf(" %llu:", (unsigned long long)at); if (!ask(at, white, layer, 9)) printf("no"); }
static void look(uint64_t at) { printf(" %llu", (unsigned long long)at); ms = at; int owed = cvbl_look_again(at * 1000000); printf(owed ? "?" : "."); }
static void line(const char *name) { printf("\n%s:", name); loud = 1; }

int main(void) {
    int32_t size[2] = {8, 8};
    size_t row = 32, cap = sizeof px; void *p = px; asked block = {.invoke = invoke, .about = &about, .layer = 1, .client = 1};
    memset(px, 255, sizeof px); ms = 5000; cvbl_waits = 1;   /* as on a build whose block was read */
    memcpy(s + 0x38, size, sizeof size); memcpy(s + 0x98, &row, sizeof row); memcpy(s + 0xa0, &p, sizeof p); memcpy(s + 0xb0, &cap, sizeof cap);
    int a = cvbl_calculate(0, s, bounds, &block); accepted += a; printf("shown %d told %d %.2f\n", a, told, value);
    paint(0);   /* the page is black in the sharp render */
    cvbl_hold = 1; a = cvbl_calculate(0, s, bounds, &block); printf("sharp %d told %d %.2f\n", a, told, value);
    cvbl_hold = 0; memset(px, 128, sizeof px); a = cvbl_calculate(0, s, bounds, &block); accepted += a; printf("shown %d told %d %.2f", a, told, value);
    line("a new page is black"); page(6000, 0); look(6400);
    line("turns black and rests"); page(7000, 1); page(7010, 0); look(7011); look(7269); look(7270); look(7271); look(7319); look(7320); look(7321); page(7400, 0); printf(" %d", cvbl_kept);
    line("stays black and moves"); page(8000, 1); page(8010, 0); page(8250, 0); look(8270); page(8320, 0); page(8330, 0); look(8400);
    line("brought in"); page(10000, 1); page(10010, 0); look(10100); page(10250, 1); look(10400); printf(" %d", cvbl_kept);
    line("brought in, seen by nobody"); page(11000, 1); page(11010, 0); look(11270); page(11275, 1); look(11400);
    line("nearly black"); ms = 11500; memset(px, 3, sizeof px); block.layer = 7; accepted += cvbl_calculate(0, s, bounds, &block);
    line("a late clock"); page(12000, 1); page(12010, 0); look(13000); look(13049); page(13049, 1); look(13100);
    line("a sharp picture between"); page(14000, 1); page(14010, 0); cvbl_hold = 1; page(14200, 0); cvbl_hold = 0; look(14320); look(14459); look(14460); cvbl_hold = 1; page(14480, 0); cvbl_hold = 0; look(14740); look(14790);
    line("a sharp one of another place"); page(15000, 1); page(15010, 0); cvbl_hold = 1; ask(15200, 0, 8, 1); cvbl_hold = 0; look(15270); look(15320);
    line("two places"); ask(16000, 1, 7, 1); ask(16000, 1, 7, 2); ask(16010, 0, 7, 1); ask(16020, 1, 7, 2); ask(16030, 1, 8, 1); look(16270); look(16320);
    line("a block of another length"); about.size = 0x50; page(17000, 1); page(17010, 0); printf(" %d", cvbl_kept); cvbl_hold = 1; page(17020, 0); cvbl_hold = 0; about.size = 0x48;
    line("a build whose block nobody read"); cvbl_waits = 0; page(17500, 1); page(17510, 0); printf(" %d", cvbl_kept); cvbl_waits = 1;
    line("nothing drawn there"); page(17600, 1); page(17610, 2); bar(17620, 2, 50); cvbl_bar = ours; page(17630, 2);
    line("nothing under the status bar"); bar(17640, 2, 50); look(17850); look(17900); look(17950); bar(17960, 2, 50);
    line("an app that draws later"); bar(17970, 2, 51); bar(17980, 1, 51); look(17990); printf(" %d", cvbl_kept);
    line("many places"); loud = 0; told = 0; for (uint64_t i = 0; i < 72; i++) ask(18000 + i, i < 32, 100 + (i < 64 ? i % 32 : i), 1);
    printf(" %d kept %d", told, cvbl_kept); cvbl_hold = 1; ask(18300, 0, 999, 1); cvbl_hold = 0; ms = 18400; cvbl_look_again(18400000000ull); cvbl_look_again(18460000000ull); printf(" then %d kept %d", told, cvbl_kept);
    printf("\naccepted %d called %d\n", accepted, called);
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
            out = subprocess.run([str(d / 't')], check=True, capture_output=True, text=True, timeout=60).stdout.splitlines()
        self.assertEqual(out[:3], ['shown 1 told 1 1.00', 'sharp 0 told 1 1.00', 'shown 1 told 2 0.50'])
        # MS: asked at; =VALUE goes out, x a kept one is let go unsaid, no: refused. MS? a whole picture is owed, MS. none is
        self.assertEqual(out[3:], [
            'a new page is black: 6000:=0.00 6400.',   # as before: at once
            'turns black and rests: 7000:=1.00 7010: 7011. 7269. 7270? 7271. 7319. 7320=0.00. 7321. 7400:=0.00 0',   # QuartzCore asks once: the kept one goes out
            'stays black and moves: 8000:=1.00 8010: 8250:x 8270? 8320:x=0.00 8330:=0.00 8400.',   # asked again: told as soon as the time is up
            'brought in: 10000:=1.00 10010: 10100. 10250:x=1.00 10400. 0',   # the app never hears of black
            'brought in, seen by nobody: 11000:=1.00 11010: 11270? 11275:x=1.00 11400.',   # the owed picture asks again
            'nearly black:=0.01',   # only a page with nothing in it waits
            'a late clock: 12000:=1.00 12010: 13000? 13049. 13049:x=1.00 13100.',   # the owed picture has its time also then
            'a sharp picture between: 14000:=1.00 14010: 14200:no 14320. 14459. 14460? 14480:no 14740? 14790=0.00.',   # it used up the turn of the shown one
            'a sharp one of another place: 15000:=1.00 15010: 15270? 15320=0.00.',
            'two places:=1.00=1.00=1.00=1.00 16270? 16320=0.00.',   # the same layer number of another client, and another layer
            'a block of another length: 17000:=1.00 17010:=0.00 0 17020:no',   # nothing is known about it, so nobody waits
            'a build whose block nobody read: 17500:=1.00 17510:=0.00 0',
            'nothing drawn there: 17600:=1.00 17610:no 17620:no 17630:no',   # a glass keeps what it last heard
            'nothing under the status bar: 17640: 17850. 17900? 17950=0.00. 17960:=0.00',   # what lies there is the display, black, when it is so for a while
            'an app that draws later: 17970: 17980:x=1.00 17990. 0',   # a starting app: the bar never hears of black
            'many places: 48 kept 24 then 72 kept 0',   # one that has to make room goes out
            out[-1]])
        self.assertRegex(out[-1], r'^accepted (\d+) called \1$')   # a block that was accepted and never called keeps its client's context for good

    def test_every_sharp_render_is_one_the_app_does_not_hear_of(self):
        """renderNative is the only render that nothing shows, and the word stands for exactly as long as it runs"""
        lines = [l.strip() for l in OUTPUT.read_text().splitlines()]
        at = [i for i, l in enumerate(lines) if '_nativeBuffer,0,0,&t' in l]
        self.assertEqual(len(at), 1)
        self.assertTrue(lines[at[0] - 1].startswith('atomic_store(&cvbl_hold,1);'))
        self.assertTrue(lines[at[0] + 1].startswith('atomic_store(&cvbl_hold,0);'))
        self.assertEqual(sum(l.count('cvbl_hold') for l in lines), 2)

    def test_the_picture_that_asks_again_is_whole_and_the_clock_waits_for_it(self):
        lines = [l.strip() for l in OUTPUT.read_text().splitlines()]
        self.assertEqual([l.split('   /*')[0] for l in lines if 'cvbl_look_again' in l],
                         ['if(!mode || !_pcReady){if(cvbl_look_again(nowNS()))cvdmg.settleFull=1;return YES;}',   # without a clock (nopace, a refused place): nobody else sends it
                          'if(cvbl_look_again(now)){cvdmg.settleFull=1;want=YES;}'])
        self.assertEqual(len([l for l in lines if l.startswith('cvPace.calm=') and '&& !cvbl_kept &&' in l]), 1)


if __name__ == '__main__':
    unittest.main()
