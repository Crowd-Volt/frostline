"""device-sizes step 1: screen_geometry.h reads the device profile's size and safe area from the environment
(FROSTLINE_SCREEN_PT, FROSTLINE_SCREEN_SAFE), defaults to 402x874 / 62,34 when unset, and answers 0 for a malformed value.
Built with the host cc; no Apple frameworks or Mach calls."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROGRAM = r'''
#include <stdint.h>
#include <stdio.h>
#include "screen_geometry.h"
int main(int argc, char **argv) {
    (void)argv;
    if (argc > 1) {   // the switch, may it stand on its head after an upright and after an upside down start, its insets on its side
        typedef struct { double top, left, bottom, right; } insets;
        insets i = FL_SIDE_INSETS(insets, 62, 20);
        return printf("%d %d %d %g %g %g %g\n", fl_screen_is_pad(), fl_upside_down(1), fl_upside_down(2), i.top, i.left, i.bottom, i.right) < 0;
    }
    printf("%d %d %g %g %d %d %d\n", FL_SCREEN_PT_W, FL_SCREEN_PT_H, FL_SAFE_TOP, FL_SAFE_BOTTOM,
           fl_screen_geometry_valid(), FL_SCREEN_ROW_BYTES, (int)((FL_SCREEN_CA_MODE >> 14) & 0x3fff));
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class ScreenGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        src = Path(cls.tmp.name) / 'g.c'
        src.write_text(PROGRAM)
        cls.exe = Path(cls.tmp.name) / 'g'
        subprocess.run(['cc', '-Wall', '-Werror', '-I', str(HERE.parent), str(src), '-o', str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_with(self, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_SCREEN_')}
        e.update(env)
        return subprocess.run([str(self.exe)], env=e, capture_output=True, text=True, check=True).stdout.split()

    def test_default_is_the_iphone_17_screen(self):
        self.assertEqual(self.run_with(), ['402', '874', '62', '34', '1', str(402 * 4), '874'])

    def test_every_profile_size(self):
        for (w, h, t, b) in [(393, 852, 59, 34), (402, 874, 62, 34), (420, 912, 68, 34), (430, 932, 59, 34), (440, 956, 62, 34)]:
            out = self.run_with(FROSTLINE_SCREEN_PT='%d,%d' % (w, h), FROSTLINE_SCREEN_SAFE='%d,%d' % (t, b))
            self.assertEqual(out, [str(w), str(h), str(t), str(b), '1', str(w * 4), str(h)])

    def test_fractional_safe_area(self):
        self.assertEqual(self.run_with(FROSTLINE_SCREEN_SAFE='47.5,34')[2:5], ['47.5', '34', '1'])

    def test_only_the_word_pad_is_an_ipad(self):
        phone, pad = '0 0 1 0 62 20 62', '1 1 1 62 0 20 0'
        for word, want in [(None, phone), ('', phone), ('phone', phone), ('pa', phone), ('pads', phone), ('Pad', phone), ('pad', pad)]:
            e = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_SCREEN_IDIOM'}
            if word is not None:
                e['FROSTLINE_SCREEN_IDIOM'] = word
            said = subprocess.run([str(self.exe), 'pad'], env=e, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(said, want, word)

    def test_malformed_size_is_zero_and_invalid(self):
        for bad in ['402', '402,', ',874', '402x874', '402,874,1', '-402,874', '402.5,874', '874,402', '100,200', '402,1401',
                    ' 402,874', '402,874 ', '4021234,874', '402.,874']:
            out = self.run_with(FROSTLINE_SCREEN_PT=bad)
            self.assertEqual(out[:2] + out[4:5], ['0', '0', '0'], bad)

    def test_malformed_safe_area_is_invalid(self):
        for bad in ['62', '62,34,0', 'a,b', '62,-34', '300,34']:
            out = self.run_with(FROSTLINE_SCREEN_SAFE=bad)
            self.assertEqual(out[2:5], ['0', '0', '0'], bad)


if __name__ == '__main__':
    unittest.main()
