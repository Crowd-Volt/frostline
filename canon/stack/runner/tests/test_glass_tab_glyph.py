"""parityfix r6 (11-27): runtime/linux-ui-observer/glass/tab_glyph.h, which floating-tab-bar glyphs lose their backdrop-aware
vibrantColorMatrix and what colour replaces it (r7: and which other glyphs, those a mask cuts off from their glass), compiled and driven on the host (cc). The regression: SelectedContentView was
left out, so the selected tab's icon and label came out empty at 1x and 2x (they colour a backdrop that is not there in the
software renderer's portal pass). No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLASS = HERE.parents[3] / 'runtime/linux-ui-observer/glass'   # in the repository; a buildkit-only copy has no runtime sources
PLATTER = 'UIKit._UITabBarPlatterView'
PROVIDER = '_UITabBarVisualProvider_Floating.'

KINDS = [
    (PLATTER, PROVIDER + 'ContentView', 'PLAIN'),
    (PLATTER, PROVIDER + 'SelectedContentView', 'SELECTED'),
    (PLATTER, '_UILiquidLensView', 'NONE'),
    (PLATTER, 'ContentViewHost', 'NONE'),
    (PLATTER, 'UIView', 'NONE'),
    # a content view outside the tab bar's platter (any other vibrant label) keeps its filter
    ('UIView', PROVIDER + 'SelectedContentView', 'NONE'),
    ('_UIPopoverView', 'UIKit._UIVisualEffectContentView', 'NONE'),
]
# a CAColorMatrix as the layer probe read it on ntfy's selected glyphs (light): half the backdrop plus an offset per channel
NTFY_SELECTED = [.5, 0, 0, 0, -.600, 0, .5, 0, 0, .006, 0, 0, .5, 0, -.067, 0, 0, 0, 1, 0]
# the pinned Mac captures of that selected tab: (0, 119..120, 101) on a (237, 237, 237) pill
NTFY_MAC = (0, 120, 101)
# the same selected glyph in dark, and what 4.38.1's 3x native render (the vibrant filter itself) drew for it on its pill
NTFY_SELECTED_DARK = [.5, 0, 0, 0, -.100, 0, .5, 0, 0, .506, 0, 0, .5, 0, .433, 0, 0, 0, 1, 0]
NTFY_DARK_3X = (3, 158, 139)
# parityfix r7: the TipKit popover tip's text and close button as the layer probe read them on aShell (light and dark): under - 1,
# alpha gain 1 and 0.55
TIP_TEXT = [1, 0, 0, 0, -1, 0, 1, 0, 0, -1, 0, 0, 1, 0, -1, 0, 0, 0, 1, 0]
TIP_BUTTON = TIP_TEXT[:18] + [.55, 0]
# the layer chain from the text up: masks at level 4 (SwiftUI's scroll content), the glass in a lower sibling at level 7; from
# the close button up: the lower sibling with the glass at level 3, masks only above it
CHAINS = [('00001000', '00000001', 1), ('000001', '000100', 0),
          ('0001', '0001', 1),   # the masked layer itself is the one beside the glass: still its own group
          ('0000', '0001', 0),   # nothing masked: CA has the glass under the glyph
          ('0110', '0000', 0),   # no glass under it at all: not this rule's glyph
          ('', '', 0)]

# synthetic unselected matrix (a tenth of the backdrop): only the grey it is applied to is under test
PLAIN_LIGHT = [.1, 0, 0, 0, 0, 0, .1, 0, 0, 0, 0, 0, .1, 0, 0, 0, 0, 0, 1, 0]

PROGRAM = r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "tab_glyph.h"
int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "kinds")) {
        for (int i = 2; i + 1 < argc; i += 2) {
            int k = gh_tab_glyph_kind(argv[i], argv[i + 1]);
            puts(k == GH_TAB_GLYPH_PLAIN ? "PLAIN" : k == GH_TAB_GLYPH_SELECTED ? "SELECTED" : "NONE");
        }
        printf("%d%d\n", gh_tab_glyph_kind(0, "ContentView"), gh_tab_glyph_kind("UIKit._UITabBarPlatterView", 0));
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1], "cut")) {
        unsigned char masked[32] = {0}, glass[32] = {0};
        int n = argc > 3 ? (int)strlen(argv[2]) : 0;
        for (int i = 0; i < n && i < 32; i++) { masked[i] = argv[2][i] == '1'; glass[i] = argv[3][i] == '1'; }
        printf("%d\n", gh_cut_off_from_glass(masked, glass, n));
        return 0;
    }
    float m[20];
    if (argc > 1 && !strcmp(argv[1], "alpha")) {
        for (int i = 0; i < 20; i++) m[i] = (float)atof(argv[3 + i]);
        printf("%.2f\n", gh_vibrant_alpha(m, atof(argv[2])));
        return 0;
    }
    for (int i = 0; i < 20; i++) m[i] = (float)atof(argv[3 + i]);
    double rgb[3];
    gh_tab_glyph_tint(m, gh_tab_glyph_under(atoi(argv[1]) ? GH_TAB_GLYPH_SELECTED : GH_TAB_GLYPH_PLAIN, atoi(argv[2])), rgb);
    for (int k = 0; k < 3; k++) printf("%ld ", lround(rgb[k] * 255));
    return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'tab_glyph.h').is_file(), 'runtime sources are outside this copy')
class TabGlyphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        src = Path(cls.dir.name) / 't.c'
        cls.exe = Path(cls.dir.name) / 't'
        src.write_text(PROGRAM)
        build = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', '-I', str(GLASS), str(src), '-o', str(cls.exe), '-lm'],
                               capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def drive(self, *argv):
        run = subprocess.run([str(self.exe), *map(str, argv)], capture_output=True, text=True, timeout=60,
                             env={'PATH': '/usr/bin:/bin'})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout.split()

    def tint(self, selected, light, matrix):
        return tuple(int(v) for v in self.drive(int(selected), int(light), *matrix))

    def test_both_content_views_of_the_platter_and_nothing_else(self):
        got = self.drive('kinds', *[name for case in KINDS for name in case[:2]])
        self.assertEqual(got, [case[2] for case in KINDS] + ['00'])

    def test_selected_glyph_takes_the_mac_colour(self):
        got = self.tint(True, True, NTFY_SELECTED)
        for channel, mac in zip(got, NTFY_MAC):
            self.assertLessEqual(abs(channel - mac), 1, got)

    def test_selected_glyph_in_dark_sits_on_the_dark_pill(self):
        got = self.tint(True, False, NTFY_SELECTED_DARK)
        for channel, native in zip(got, NTFY_DARK_3X):
            self.assertLessEqual(abs(channel - native), 1, got)

    def test_unselected_glyph_keeps_its_grey(self):
        self.assertEqual(self.tint(False, True, PLAIN_LIGHT), (22, 22, 22))   # 0.1 * 0.88
        self.assertEqual(self.tint(False, False, PLAIN_LIGHT), (5, 5, 5))     # 0.1 * 0.20

    def test_a_glyph_is_cut_off_only_by_a_mask_up_to_the_glass(self):
        for masked, glass, want in CHAINS:
            argv = ['cut', masked, glass] if masked else ['cut']
            self.assertEqual(self.drive(*argv), [str(want)], (masked, glass))

    def test_popover_tip_takes_the_mac_black_and_keeps_its_alpha_gain(self):
        for light in (True, False):
            self.assertEqual(self.tint(False, light, TIP_TEXT), (0, 0, 0))
        self.assertEqual(self.drive('alpha', .88, *TIP_TEXT), ['1.00'])
        self.assertEqual(self.drive('alpha', .88, *TIP_BUTTON), ['0.55'])


if __name__ == '__main__':
    unittest.main()
