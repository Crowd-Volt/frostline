"""np1 (re-land of #2242): runtime/indium-metal/fl_qc_scope.h gives the Indium device to QuartzCore's -[CAMetalLayer init] call
only, and to no QuartzCore call when the site is not pinned (another QuartzCore build, other call words, no header). Compiled
and run on the host, with a fake QuartzCore image (mach_header_64 + LC_UUID, the call's words at the anchored offset)."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/indium-metal/fl_qc_scope.h'
DESCRIPTORS = [ROOT / 'canon/stack/runtimes' / name for name in ('ios-26.5-23F77.json', 'ios-27.2-24B8117.json')]


def anchor(descriptor):
    d = json.loads(descriptor.read_text())
    return next(a for a in d['patch_anchors'] if a['id'] == 'quartzcore.cametallayer-init.default-device')


PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "fl_qc_scope.h"
static uint8_t *img;
static void image(const uint8_t *uuid, const uint32_t *words, unsigned n) {
    uint32_t h[8] = {0xfeedfacfu, 0x0100000c, 0, 6, 2, 72 + 24, 0, 0};
    memset(img, 0, SIZE); memcpy(img, h, sizeof h);
    uint32_t filler[2] = {0x19, 72}; memcpy(img + 32, filler, 8);
    uint32_t lc[2] = {0x1b, 24}; memcpy(img + 32 + 72, lc, 8); memcpy(img + 32 + 72 + 8, uuid, 16);
    memcpy(img + OFFSET, words, 4 * n);
}
int main(void) {
    int bad = 0; const char *why; uintptr_t site;
    img = calloc(1, SIZE);
    static const uint8_t uuid[16] = {UUID};
    static const uint32_t words[] = {WORDS};
    const unsigned n = sizeof words / sizeof words[0];
    /* the pinned QuartzCore: the site is the call's return address; only that address gets the device */
    image(uuid, words, n); site = fl_qc_site(img, &why);
    if (site != (uintptr_t)img + OFFSET + 4 || why) { printf("pinned: site %lx why %s\n", (unsigned long)site, why ? why : "-"); bad++; }
    if (!fl_qc_gives_device((uintptr_t)img + OFFSET + 4, site)) { printf("pinned: the layer's call got no device\n"); bad++; }
    if (fl_qc_gives_device((uintptr_t)img + 0x28cc50, site)) { printf("pinned: another call got the device\n"); bad++; }
    /* other call words: no site, and then no call gets the device (not even the layer's address) */
    uint32_t other[sizeof words / sizeof words[0]]; memcpy(other, words, sizeof other); other[0] ^= 1;
    image(uuid, other, n); site = fl_qc_site(img, &why);
    if (site || !why || !strstr(why, "words differ")) { printf("words: site %lx why %s\n", (unsigned long)site, why ? why : "-"); bad++; }
    if (fl_qc_gives_device((uintptr_t)img + OFFSET + 4, site) || fl_qc_gives_device(0, site)) { printf("words: a call got the device\n"); bad++; }
    /* another QuartzCore build (LC_UUID): no row, no site */
    uint8_t u2[16]; memcpy(u2, uuid, 16); u2[0] ^= 1;
    image(u2, words, n); site = fl_qc_site(img, &why);
    if (site || !why || !strstr(why, "no anchor row")) { printf("uuid: site %lx why %s\n", (unsigned long)site, why ? why : "-"); bad++; }
    if (fl_qc_gives_device((uintptr_t)img + OFFSET + 4, site)) { printf("uuid: the layer's call got the device\n"); bad++; }
    /* no header */
    site = fl_qc_site(0, &why);
    if (site || !why) { printf("null: site %lx\n", (unsigned long)site); bad++; }
    if (fl_qc_gives_device(0, 0)) { printf("null: lr 0 with no site got the device\n"); bad++; }
    free(img);
    return bad;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host C compiler')
class LayerCallOnlyNeverFallsBackToTheDevice(unittest.TestCase):
    def test_pinned_mismatch_and_absent(self):
        for descriptor in DESCRIPTORS:
            with self.subTest(descriptor.name):
                self.one_runtime(anchor(descriptor))

    def one_runtime(self, a):
        self.assertEqual(a['c']['file'], 'runtime/indium-metal/fl_qc_scope.h')
        words = [int(w, 16) for w in a['pattern_hex'].split()]
        self.assertTrue(words)
        src = PROGRAM.replace('SIZE', str(a['offset_hint'] + 64)).replace('OFFSET', '0x%x' % a['offset_hint'])
        src = src.replace('{UUID}', '{%s}' % ','.join('0x%02x' % b for b in bytes.fromhex(a['uuid'])))
        src = src.replace('{WORDS}', '{%s}' % ','.join('0x%08xu' % w for w in words))
        with tempfile.TemporaryDirectory() as t:
            c = Path(t) / 'qc.c'
            c.write_text(src)
            exe = Path(t) / 'qc'
            r = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(HEADER.parent), '-o', str(exe), str(c)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, ''))


if __name__ == '__main__':
    unittest.main()
