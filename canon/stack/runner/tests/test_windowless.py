"""An app without a window of its own is told from one that is only slow (runtime/app-runner/windowless.h), played through without a phone."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime'
CC = shutil.which('clang') or shutil.which('cc')

# One line a case: a start of LOOKS looks, each LATE s after the one before, the app using CPU s of every second. Prints the second of the answer, or -1.
PLAY = r'''
#include <stdio.h>
#include <stdlib.h>
#include "windowless.h"
int main(int c, char **v) {
    (void)c; fl_windowless w = {0};
    double late = atof(v[1]), cpu = atof(v[2]); int looks = atoi(v[3]), window_at = atoi(v[4]), said = 0;
    double now = 100, used = 5, first = 0;
    for (int i = 0; i < looks; i++, now += late, used += late * cpu)
        if (fl_windowless_look(&w, window_at >= 0 && i >= window_at, now, used)) { if (!said++) first = now - 100; }
    printf("%.2f %d\n", said ? first : -1.0, said);
    return 0;
}
'''


@unittest.skipUnless(CC, 'no C compiler')
class Windowless(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory(prefix='fl-windowless-')
        cls.addClassCleanup(cls.dir.cleanup)
        src = Path(cls.dir.name) / 'play.c'
        src.write_text(PLAY)
        subprocess.run([CC, '-Wall', '-Wextra', '-Werror', '-I', RUNTIME / 'app-runner', src, '-o', src.with_suffix('')], check=True)

    def play(self, late=0.25, cpu=0.0, looks=2000, window_at=-1):
        out = subprocess.run([Path(self.dir.name) / 'play', str(late), str(cpu), str(looks), str(window_at)],
                             check=True, capture_output=True, text=True).stdout.split()
        return float(out[0]), int(out[1])

    def test_a_still_app_is_windowless_after_ten_seconds_and_says_it_once(self):
        at, times = self.play()
        self.assertEqual(times, 1)
        self.assertAlmostEqual(at, 10.0, delta=0.3)

    def test_an_app_that_opens_its_window_late_is_not(self):
        self.assertEqual(self.play(window_at=39), (-1.0, 0))

    def test_a_busy_app_is_not_called_so_soon(self):
        at, _ = self.play(cpu=0.9)
        self.assertGreaterEqual(at, 119)

    def test_on_a_loaded_machine_looks_that_come_late_do_not_count(self):
        at, _ = self.play(late=0.8)
        self.assertGreaterEqual(at, 300)

    def test_passes_of_the_run_loop_between_two_looks_do_not_make_it_sooner(self):
        at, _ = self.play(late=0.01, looks=20000)
        self.assertGreaterEqual(at, 9.0)


if __name__ == '__main__':
    unittest.main()
