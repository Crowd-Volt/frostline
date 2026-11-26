"""glass-artifact (11-23): runtime/arm-display/glass/native_space.h, the pixel space a native render's glass pass is drawn in,
compiled and driven on the host (cc). The regression: a 0.5 backdrop at N = 2 (input 1 px per point) handed the 2x root surface
was treated as an ordinary 1x pass, so the glass landed at half its position (DJ's tray sheet, Ice Cubes' Add Account sheet).
No Apple frameworks or Darling."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parents[3] / 'runtime/arm-display'   # in the repository; a buildkit-only copy has no runtime sources

# (in px per point, N, native off, output w, output h, expected); screen 402x874 points
CASES = [
    # 1x frames: never decided here
    (1.0, 1, 0, 402, 874, 'INPUT'), (0.5, 1, 0, 402, 874, 'INPUT'), (0.25, 1, 0, 409, 876, 'INPUT'),
    # native, input below 1 px per point: glass_ca.c's subscale rule decides
    (0.5, 2, 0, 804, 1748, 'INPUT'), (0.75, 3, 0, 1206, 2622, 'INPUT'),
    # a lifted backdrop: input and output both at N
    (2.0, 2, 0, 804, 1748, 'INPUT'), (3.0, 3, 0, 1206, 2622, 'INPUT'),
    # lab 2 t134: 0.5 at N = 3 with the 3x root = the render's space (unchanged)
    (1.5, 3, 0, 1206, 2622, 'RENDER'), (1.5, 3, 0, 603, 1311, 'INPUT'),
    # the bug: 0.5 at N = 2 with the 2x root (was drawn as a 1x pass at half its position)
    (1.0, 2, 0, 804, 1748, 'RENDER'), (1.0, 2, 0, 810, 1752, 'RENDER'),
    # same with native glass off (FROSTLINE_GLASS_NATIVE=0): left plain, never drawn at half its position
    (1.0, 2, 1, 804, 1748, 'SKIP'),
    # 1/3 at N = 3 (input 1 px per point) with the 3x root
    (1.0, 3, 0, 1206, 2622, 'RENDER'),
    # input 1 px per point with an output in that space (a capture at 1 px per point): drawn there, as before
    (1.0, 2, 0, 402, 874, 'INPUT'), (1.0, 2, 0, 120, 60, 'INPUT'), (1.0, 2, 0, 409, 876, 'INPUT'),
    # an output bigger than the render: not drawn
    (1.0, 2, 0, 2000, 1748, 'SKIP'),
]

PROGRAM = r'''
#include <stdio.h>
#include <stdlib.h>
#include "glass/native_space.h"
int main(int argc, char **argv) {
    for (int i = 1; i + 4 < argc; i += 5) {
        int r = fg_native_space((float)atof(argv[i]), atoi(argv[i + 1]), atoi(argv[i + 2]), atoi(argv[i + 3]), atoi(argv[i + 4]), 402, 874);
        printf("%s\n", r == FG_SPACE_INPUT ? "INPUT" : r == FG_SPACE_RENDER ? "RENDER" : r == FG_SPACE_SKIP ? "SKIP" : "?");
    }
    return 0;
}
'''


class NativeSpaceTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    @unittest.skipUnless((DISPLAY / 'glass/native_space.h').is_file(), 'runtime sources are outside this copy')
    def test_native_render_output_space(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 't.c'; exe = Path(d) / 't'
            src.write_text(PROGRAM)
            build = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-g', '-fsanitize=address,undefined',
                                    '-fno-sanitize-recover=all', '-I', str(DISPLAY), str(src), '-o', str(exe)],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            argv = [str(v) for case in CASES for v in case[:5]]
            run = subprocess.run([str(exe), *argv], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            got = run.stdout.split()
            self.assertEqual(len(got), len(CASES))
            for case, g in zip(CASES, got):
                with self.subTest(case=case[:5]):
                    self.assertEqual(g, case[5])


if __name__ == '__main__':
    unittest.main()
