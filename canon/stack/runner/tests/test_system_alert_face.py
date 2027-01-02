"""The platter of a system question (system_alert.m) against Apple's simulator, iOS 26.5, in light and in dark: its colour over known pages, its text, its shadow."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[4] / 'runtime/arm-display/system_alert.m'
# the page under the platter (already dimmed) and the platter's colour, read from the Mac's pictures
MAC = {
    'light': {
        'black': ((0, 0, 0), (179, 179, 179)),
        'grey 102': ((102, 102, 102), (211, 211, 211)),
        'grey 192': ((192, 192, 192), (236, 236, 236)),
        'grey 204': ((204, 204, 204), (239, 239, 239)),
        'yellow': ((204, 163, 0), (255, 230, 104)),
        'purple': ((102, 61, 175), (221, 192, 255)),
        'red': ((166, 26, 26), (255, 177, 177)),
    },
    'dark': {
        'black': ((0, 0, 0), (15, 15, 15)),
        'grey 67': ((67, 67, 67), (41, 41, 41)),
        'grey 133': ((133, 133, 133), (62, 62, 62)),
        'yellow': ((133, 106, 0), (73, 54, 0)),
        'purple': ((66, 40, 114), (46, 27, 81)),
    },
}
# the outer pixel of the platter's bright edge over the same pages
EDGE = {
    'light': {'black': (239, 239, 239), 'grey 102': (247, 247, 247), 'grey 204': (253, 253, 253), 'yellow': (255, 252, 72), 'purple': (251, 229, 255), 'red': (255, 220, 220)},
    'dark': {'black': (54, 54, 54), 'grey 67': (87, 87, 87), 'grey 133': (116, 116, 116), 'yellow': (157, 106, 0), 'purple': (112, 57, 209)},
}
PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef signed char BOOL;
%s
int main(int argc, char **argv) {
    sa_matrix f = sa_face_matrix(!strcmp(argv[1], "dark"), argc == 6); float c[5] = {0, 0, 0, 1, 1}; if (argc < 5) return 2;
    for (int i = 0; i < 3; i++) c[i] = atof(argv[i + 2]) / 255;
    for (int r = 0; r < 4; r++) { float v = 0; for (int k = 0; k < 5; k++) v += f.m[r * 5 + k] * c[k]; printf("%%g ", (v < 0 ? 0 : v > 1 ? 1 : v) * 255); }
    return 0;
}
'''


class SystemAlertFace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SOURCE.read_text()

    def test_the_platters_colour_is_the_macs_over_every_page(self):
        cut = re.search(r'^typedef struct \{ float bias, luma, chroma; \} sa_face;.*?^static sa_matrix sa_face_matrix\(BOOL dark, BOOL edge\) \{.*?^\}', self.text, re.M | re.S)
        self.assertIsNotNone(cut, 'the platter has no colour matrix')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'a.c').write_text(PROGRAM % cut.group(0))
            subprocess.run(['cc', '-o', d + '/a', d + '/a.c'], check=True, capture_output=True)
            for look, pages in MAC.items():
                for name, (page, mac) in pages.items():
                    with self.subTest(f'{look}, {name}'):
                        got = [float(x) for x in subprocess.run([d + '/a', look, *map(str, page)], check=True, capture_output=True, text=True).stdout.split()]
                        self.assertEqual(got[3], 255)   # the platter hides the page
                        for g, m in zip(got, mac):
                            self.assertLessEqual(abs(g - m), 3, f'{got[:3]} and the Mac {mac}')
            for look, pages in EDGE.items():
                for name, mac in pages.items():
                    with self.subTest(f'edge, {look}, {name}'):
                        card = subprocess.run([d + '/a', look, *map(str, MAC[look][name][0])], check=True, capture_output=True, text=True).stdout.split()[:3]   # the edge lies over the card
                        got = [float(x) for x in subprocess.run([d + '/a', look, *map(str, card), 'edge'], check=True, capture_output=True, text=True).stdout.split()]
                        if look == 'dark': got = [max(0, x - .047 * 255) if x < 255 else x for x in got]   # the lift that the phone takes away again
                        for g, m in zip(got, mac):
                            self.assertLessEqual(abs(g - m), 8, f'{got[:3]} and the Mac {mac}')

    def test_the_text_has_the_screens_own_pixels(self):
        body = re.search(r'^static CATextLayer \*sa_text_layer\(.*?^\}', self.text, re.M | re.S).group(0)
        self.assertIn('contentsScale = fl_screen_is_pad() ? 2 : 3;', body)

    def test_the_shadow_lies_around_the_platter_and_under_it_in_the_order(self):
        draw = re.search(r'^static void sa_draw\(void\) \{.*?^\}', self.text, re.M | re.S).group(0)
        self.assertLess(draw.index('if (glass) [root addSublayer:sa_shadow('), draw.index('[root addSublayer:plat];'))
        self.assertIn('fillRule = kCAFillRuleEvenOdd', self.text)


if __name__ == '__main__':
    unittest.main()
