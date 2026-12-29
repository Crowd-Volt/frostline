"""runtime/indium-metal/fl_alpha_format.h: a texture of one alpha byte, and a view that reads another texture as one, give (0, 0, 0, a) as Metal does.
Compiled and run on the host with a small model of what a Vulkan view answers. On a phone only: the icons of iOS 27's Settings have Apple's colours."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADERS = ROOT / 'runtime/indium-metal'
LAYER = (HEADERS / 'FLIndiumMetal.mm').read_text()

PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include "fl_alpha_format.h"
static int bad;
/* what a view of FORMAT with the channels CH answers over the byte B: a one-byte red format gives (b, 0, 0, 1), one that Vulkan does not know no channel at all */
static void reads(const char *what, size_t format, const unsigned char *ch, int b, int r, int g, int bl, int a) {
    int from[6] = {0, 255, b, 0, 0, 255}, got[4], want[4] = {r, g, bl, a};
    if (format != FL_FORMAT_R8) { printf("%s: a format without a Vulkan one (%zu)\n", what, format); bad++; return; }
    for (int i = 0; i < 4; i++) got[i] = from[ch[i]];
    if (memcmp(got, want, sizeof want)) { printf("%s: (%d, %d, %d, %d)\n", what, got[0], got[1], got[2], got[3]); bad++; }
}
int main(void) {
    for (int b = 0; b < 256; b += 51) {
        unsigned char own[4] = {2, 3, 4, 5}, white[4] = {1, 1, 1, 5}, red[4] = {5, 0, 0, 1}, plain[4] = {2, 3, 4, 5};
        size_t f = fl_stored_format(FL_FORMAT_A8, own); reads("alpha", f, own, b, 0, 0, 0, b);
        f = fl_stored_format(FL_FORMAT_A8, white); reads("alpha on white", f, white, b, 255, 255, 255, b);
        f = fl_stored_format(FL_FORMAT_A8, red); reads("alpha as red", f, red, b, b, 0, 0, 255);
        f = fl_stored_format(FL_FORMAT_R8, plain); reads("red", f, plain, b, b, 0, 0, 255);
    }
    unsigned char ch[4] = {2, 3, 4, 5};
    if (fl_stored_format(80, ch) != 80 || memcmp(ch, "\2\3\4\5", 4)) { printf("another format is changed\n"); bad++; }
    if (!fl_view_has_channels(1, 10) || !fl_view_has_channels(10, 1) || !fl_view_has_channels(1, 1)) { printf("a view with alpha keeps the channels of the texture under it\n"); bad++; }
    if (fl_view_has_channels(10, 10) || fl_view_has_channels(81, 80)) { printf("a view without alpha is made in another way than before\n"); bad++; }
    return bad;
}
'''


class AlphaFormat(unittest.TestCase):
    def test_one_byte_of_alpha_is_read_as_alpha(self):
        cc = shutil.which('clang') or shutil.which('cc') or shutil.which('gcc')
        if not cc:
            self.skipTest('no C compiler')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 't.c').write_text(PROGRAM)
            subprocess.run([cc, '-std=gnu11', '-Wall', '-Werror', '-O1', '-I', str(HEADERS), '-o', d + '/t', d + '/t.c'], check=True, timeout=120)
            r = subprocess.run([d + '/t'], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_every_texture_and_every_view_goes_by_it(self):
        self.assertIn('td.pixelFormat = fl_cast<Indium::PixelFormat>(fl_stored(d.pixelFormat, sw, channels));', LAYER)
        views = re.findall(r'\n- \(id<MTLTexture>\)newTextureViewWithPixelFormat:.*?(?=\n}\n)', LAYER, re.S)
        self.assertEqual(len(views), 2)
        for view in views:
            self.assertLess(view.index('if (fl_alpha_views && fl_view_has_channels(f, _fmt)) return [self fl_viewA8:'), view.index('_t->newTextureView('))
        made = LAYER[LAYER.index('- (FLITexture *)fl_viewA8:'):]
        self.assertIn('fl_stored(f, self.swizzle, channels)', made[:made.index('\n}\n')])
        self.assertIn('slices.length }, channels) format:f', made[:made.index('\n}\n')])

    def test_ios_26_5_keeps_its_pictures(self):
        """the switch is thrown in one place, which a runtime whose Metal is a file never reaches"""
        self.assertIn('static bool fl_alpha_views;', LAYER)
        self.assertEqual(LAYER.count('fl_alpha_views = '), 1)
        body = LAYER.split('static void fl_metal_entry_install(void) {')[1].split('\n}\n')[0]
        self.assertLess(body.index('if (!fl_me_needed('), body.index('fl_alpha_views = fl_own_memory = true;'))


if __name__ == '__main__':
    unittest.main()
