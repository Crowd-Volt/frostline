"""device-sizes step 1: screen_geometry.h reads the device profile's size and safe area from the environment
(FROSTLINE_SCREEN_PT, FROSTLINE_SCREEN_SAFE), defaults to 402x874 / 62,34 when unset, and answers 0 for a malformed value.
Built with the host cc; no Apple frameworks or Mach calls."""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / 'runtime/app-runner'))
import device_profile  # noqa: E402  the runner's own words for both screens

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
           fl_screen_geometry_valid(), FL_FRAMEBUFFER_ROW_BYTES, (int)((FL_SCREEN_CA_MODE >> 14) & 0x3fff));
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
        e = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_SCREEN')}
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


FOLDS = r'''
#include "screen_geometry.h"
static void said(const char *when) {
    printf("%s screen %d %d safe %g %g framebuffer %d %d row %d bytes %d mode %d %d of %d %d %d valid %d edge %x\n", when, FL_SCREEN_PT_W, FL_SCREEN_PT_H,
           FL_SAFE_TOP, FL_SAFE_BOTTOM, FL_FRAMEBUFFER_W, FL_FRAMEBUFFER_H, FL_FRAMEBUFFER_ROW_BYTES, FL_FRAMEBUFFER_BYTES,
           (int)(FL_SCREEN_CA_MODE & 0x3fff), (int)((FL_SCREEN_CA_MODE >> 14) & 0x3fff), fl_picture_of_screen(466 * 678 * 4),
           fl_picture_of_screen(669 * 951 * 4), fl_picture_of_screen(402 * 874 * 4), fl_screen_geometry_valid(), fl_edge_flags(465, 300));
}
int main(int argc, char **argv) {
    if (argc > 1) {   // a line of the posture file
        fl_posture p; int fd = open(argv[1], FL_POSTURE_OPEN);
        memset(&p, 0xAA, sizeof p);
        if (!fl_posture_read(fd, &p)) return printf(p.seq == 0 || p.seq == 7 ? "no\n" : "never set: %llx\n", p.seq) < 0;   // the answer names it
        return printf("%llu %d %dx%d %d %.4f [%s]%s\n", p.seq, p.screen->id, p.screen->w, p.screen->h, p.status, p.angle, p.regions, p.motion ? " moves" : "") < 0;
    }
    const fl_screen_row *r = 0; int n = fl_screens(&r);
    printf("%d", n);
    for (int k = 0; k < n; k++) printf(" id %d %dx%d bar %g %g corners %g %g %g %g camera %g %g %g %g from %g to %g", r[k].id, r[k].w, r[k].h, r[k].bar, r[k].side_bar,
        r[k].radius[0], r[k].radius[1], r[k].radius[2], r[k].radius[3], r[k].camera[0], r[k].camera[1], r[k].camera[2], r[k].camera[3], r[k].compact, r[k].regular);
    puts("");
    said("started");
    if (n) { fl_screen_light(466, 678); said("folded"); }
    return 0;
}
'''
# where the clock is and what of the safe area it takes: SCREEN HELD ACROSS HIDDEN; with two words the middle of the phone's question, flat and half open
CLOCK = r'''
#include "screen_geometry.h"
int main(int argc, char **argv) {
    const fl_screen_row *r; double at[4], safe[4];
    if (argc < 3 || !fl_screens(&r)) return 1;
    if (r->id != atoi(argv[1])) r++;
    long o = fl_interface_on(r, atoi(argv[2]));
    if (argc == 3) return printf("%g %g\n", fl_question_middle(r, o, 0), fl_question_middle(r, o, 1)) < 0;
    fl_screen_clock(r, o, atoi(argv[3]), atoi(argv[4]), at, safe);
    printf("%ld safe %g %g %g %g clock %g %g %g %g glass", o, safe[0], safe[1], safe[2], safe[3], at[0], at[1], at[2], at[3]);
    fl_rect_on_glass(r, o, at);
    return printf(" %g %g %g %g\n", at[0], at[1], at[2], at[3]) < 0;
}
'''
OUTSIDE = r'''
#define FL_SCREEN_OUTSIDE 1
#include <fcntl.h>
#include <stdlib.h>
#define open(path, flags) open(getenv("PRESENT"), flags)
#include "screen_geometry.h"
int main(void) { return printf("%d %d\n", FL_SCREEN_PT_W, FL_SCREEN_PT_H) < 0; }
'''


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class TwoScreens(unittest.TestCase):
    """A phone that folds: one framebuffer, as large as the larger side of either screen, and the lit screen at its origin."""
    OPEN = device_profile.env(device_profile.load(ROOT / 'canon/stack/devices/iphone-duo.json'))
    ROWS = OPEN['FROSTLINE_SCREENS']

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.at = Path(cls.tmp.name)
        for name, text in (('folds', FOLDS), ('outside', OUTSIDE), ('clock', CLOCK)):
            (cls.at / (name + '.c')).write_text(text)
            subprocess.run(['cc', '-Wall', '-Werror', '-I', str(HERE.parent), str(cls.at / (name + '.c')), '-o', str(cls.at / name)], check=True)

    def ask(self, *argv, exe='folds', **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_SCREEN')}
        return subprocess.run([str(self.at / exe), *argv], env={**e, **env}, capture_output=True, text=True, check=True).stdout.splitlines()

    def test_the_lit_screen_changes_and_the_framebuffer_does_not(self):
        rows, started, folded = self.ask(**self.OPEN)
        self.assertEqual(rows, '2 id 1 466x678 bar 2 0 corners 8 8 59 59 camera 399 30 37 37 from 0 to 480'
                               ' id 3 669x951 bar 2 2 corners 55 55 55 55 camera 0 0 0 0 from 667 to 480')
        same = 'framebuffer 669 951 row 2676 bytes %d mode 669 951 of 1 1 0 valid 1' % (669 * 951 * 4)
        self.assertEqual(started, 'started screen 669 951 safe 82 34 %s edge 0' % same)
        self.assertEqual(folded, 'folded screen 466 678 safe 0 34 %s edge 4040000' % same)   # x 465 is the outer screen's right edge

    def test_an_app_stands_on_each_screen_as_on_apples(self):
        """MEASURED on Apple's iPhone Duo simulator (24B91016s), turned to every side: the app's orientation, its safe area (top, left, bottom,
        right) and the clock's corner, in the app's points and on the glass"""
        for screen, held, want in (
                (1, 1, '1 safe 0 0 34 84 clock 382 0 84 174 glass 382 0 84 174'),
                (1, 3, '3 safe 0 84 34 0 clock 0 0 84 82 glass 384 0 82 84'),
                (1, 4, '4 safe 0 0 34 84 clock 594 384 84 82 glass 384 0 82 84'),
                (3, 1, '4 safe 0 0 34 84 clock 867 0 84 124 glass 0 0 124 84'),
                (3, 2, '3 safe 0 0 34 84 clock 867 0 84 124 glass 545 867 124 84'),
                (3, 3, '1 safe 82 0 34 0 clock 525 0 144 82 glass 525 0 144 82'),
                (3, 4, '2 safe 82 0 34 0 clock 525 0 144 82 glass 0 869 144 82')):
            self.assertEqual(self.ask(str(screen), str(held), '0', '0', exe='clock', **self.OPEN), [want], (screen, held))

    def test_an_app_may_want_its_clock_across_or_not_at_all(self):
        for argv, want in ((('1', '1', '1', '0'), '1 safe 82 0 34 0 clock 266 0 200 82 glass 266 0 200 82'),
                           (('3', '1', '1', '0'), '4 safe 82 0 34 0 clock 807 0 144 82 glass 0 0 82 144'),
                           (('1', '1', '0', '1'), '1 safe 0 0 34 84 clock 382 0 84 82 glass 382 0 84 82'),    # the camera is still there
                           (('3', '1', '0', '1'), '4 safe 0 0 34 0 clock 0 0 0 0 glass 0 951 0 0')):
            self.assertEqual(self.ask(*argv, exe='clock', **self.OPEN), [want], argv)

    def test_the_phones_own_question_stands_where_apples_does(self):
        """MEASURED on Apple's simulator, a question of 320 pt: from 31 on the outer screen, 315.7 on the opened inner one, 551.3 half open"""
        for screen, held, want in ((1, 1, '191 191'), (3, 1, '475.5 711.25'), (3, 3, '334.5 334.5'), (1, 3, '381 381')):
            self.assertEqual(self.ask(str(screen), str(held), exe='clock', **self.OPEN), [want], (screen, held))

    def test_the_question_and_the_banner_ask_for_their_places(self):
        """in the display process, which only a phone can run: by its text"""
        text = (HERE.parent / 'system_alert.m').read_text()
        self.assertIn('fl_question_middle(sa_on, sa_turn, sa_half())', text)
        self.assertIn('return CGRectMake(SA_BANNER_TWO_EDGE, top + SA_BANNER_TWO_EDGE, SA_BANNER_TWO, height);', text)
        self.assertRegex(text, r'#define SA_BANNER_TWO 352\n#define SA_BANNER_TWO_EDGE 24\n')
        host = (HERE.parents[1] / 'arm-frontboard-provider/host_scene.m').read_text()
        self.assertIn('if (cv_system_overlay_fold) cv_system_overlay_fold();', host)   # from half open to open no new tree comes

    def test_a_phone_with_one_screen_has_none_of_it(self):
        self.assertEqual(self.ask(), ['0', 'started screen 402 874 safe 62 34 framebuffer 402 874 row 1608 bytes %d mode 402 874 of 0 0 0 valid 1 edge 4040000'
                                      % (402 * 874 * 4)])
        self.assertIn('valid 0', self.ask(FROSTLINE_SCREEN_PT='874,402')[1])

    def test_a_malformed_pair_of_screens_refuses_the_start(self):
        one = self.ROWS.split(';')[0]
        for bad in (one, self.ROWS + ';' + one, self.ROWS + ';', self.ROWS + ',1', self.ROWS.replace('466', '-466'), self.ROWS.replace('3:669', '3:69'),
                    self.ROWS.replace(':', ','), self.ROWS.replace('480;', '480,1;'), self.ROWS.replace('8,8,', '8,300,'), self.ROWS.replace('678,1,', '678,2,'), 'x', self.ROWS.replace('1:', '1.5:')):
            out = self.ask(**{**self.OPEN, 'FROSTLINE_SCREENS': bad})
            self.assertEqual(out[0], '0', bad)
            self.assertIn('valid 0', out[1], bad)
        self.assertIn('valid 0', self.ask(**{**self.OPEN, 'FROSTLINE_SCREEN_PT': '402,874'})[1])   # it starts on neither

    def test_only_a_whole_posture_line_of_a_screen_it_has_is_read(self):
        at = self.at / 'posture'
        def read(line):
            at.write_text(line)
            return self.ask(str(at), **self.OPEN)[0]
        good = 'seq=7 posture=half screen=3 hinge=2,1.5708 regions=division:0,455.5,669,40,20,0,20,0:fold'
        self.assertEqual(read(good + '\n'), '7 3 669x951 2 1.5708 [division:0,455.5,669,40,20,0,20,0:fold]')
        whole = device_profile.load(ROOT / 'canon/stack/devices/iphone-duo.json')
        for name, p in whole['postures'].items():
            self.assertIn('[%s]' % p['regions'], read(device_profile.posture_line(whole, name, 18446744073709551615)))
        self.assertEqual(read('seq=8 posture=closed screen=1 hinge=1,0 regions=\n'), '8 1 466x678 1 0.0000 []')
        seen = good.replace(' regions=', ' motion=1 regions=')   # somebody is to see it fold (fold_motion.h)
        self.assertEqual(read(seen + '\n'), '7 3 669x951 2 1.5708 [division:0,455.5,669,40,20,0,20,0:fold] moves')
        for bad in ('', 'seq=7', seen.replace('motion=1', 'motion=2'), good.replace('screen=3', 'screen=2'), good.replace('hinge=2', 'hinge=4'), good.replace('1.5708', '7'),
                    good.replace('1.5708', 'nan'), good.replace(' regions=', ' region='), good.replace('669,40', '0,' * 256)):
            self.assertEqual(read(bad), 'no', bad)
        at.unlink()
        at.symlink_to(self.at / 'folds.c')
        self.assertEqual(self.ask(str(at), **self.OPEN)[0], 'no')

    def test_a_process_of_its_own_asks_the_display_which_screen_is_lit(self):
        """and believes only one of the two sizes; on a phone with one screen it does not ask"""
        present = self.at / 'display.present'
        def says(w, h, **env):
            present.write_bytes(struct.pack('<IIQQQddIIII', 0x52504C46, 1, 2, 1, 9, 0, 0, w, h, 1, 0))
            return self.ask(exe='outside', PRESENT=str(present), **env)[0]
        self.assertEqual([says(466, 678, **self.OPEN), says(669, 951, **self.OPEN), says(466, 951, **self.OPEN)], ['466 678', '669 951', '669 951'])
        self.assertEqual(says(466, 678), '402 874')


if __name__ == '__main__':
    unittest.main()
