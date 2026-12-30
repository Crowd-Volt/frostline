"""A glass whose layers name no corner radius (scene_rotate.h gh_unrounded_corners, read by glass_hint.m, drawn by glass_cpu.c).

Core Animation says a capsule with a corner radius that is no number and a square corner with 0. Both were drawn as a capsule, so the side
column of a split view on the opened iPhone Duo had a big round shape in it. Host build of the two sources; that the reader asks the
layers for the capsule is read from the source."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[3] / "runtime"
HINT = RUNTIME / "linux-ui-observer/glass"
DRAW = RUNTIME / "arm-display/glass"

PROGRAM = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "glass_cpu.h"
#include "scene_rotate.h"
/* CAPSULE X Y: how far X, Y is outside (> 0) the glass 0,0 320x669, with the radii as they go through the hint file */
int main(int argc, char **argv) {
    double r[4]; gh_unrounded_corners(atoi(argv[1]), r);
    char line[64]; snprintf(line, sizeof line, "%.2f %.2f %.2f %.2f", r[0], r[1], r[2], r[3]);
    fg_shape s; memset(&s, 0, sizeof s); s.n = 1; s.w[0] = 320; s.h[0] = 669;
    if (sscanf(line, "%f %f %f %f", &s.cr[0][0], &s.cr[0][1], &s.cr[0][2], &s.cr[0][3]) != 4) return 2;
    float nx, ny; printf("%.1f\n", fg_shape_sdf(&s, 0, (float)atof(argv[2]), (float)atof(argv[3]), &nx, &ny));
    return argc > 4;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
@unittest.skipUnless(
    (HINT / "scene_rotate.h").is_file(), "runtime sources are outside this copy"
)
class UnroundedGlassTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dir = tempfile.TemporaryDirectory()
        src, cls.exe = Path(cls.dir.name) / "t.c", Path(cls.dir.name) / "t"
        src.write_text(PROGRAM)
        subprocess.run(
            ["cc", "-std=gnu11", "-w", "-I", str(RUNTIME / "arm-display")]
            + ["-I", str(DRAW), "-I", str(HINT), str(src), str(DRAW / "glass_cpu.c")]
            + ["-o", str(cls.exe), "-lm"],
            check=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.dir.cleanup()

    def outside(self, capsule: int, x: float, y: float) -> float:
        words = [str(self.exe), str(capsule), str(x), str(y)]
        return float(subprocess.run(words, capture_output=True, check=True).stdout)

    def test_a_square_glass_reaches_into_its_corners(self) -> None:
        for x, y in ((1, 1), (319, 1), (1, 668), (319, 668)):
            self.assertEqual(self.outside(0, x, y), -1.0, (x, y))

    def test_a_capsule_does_not(self) -> None:
        self.assertGreater(self.outside(1, 1, 1), 60)
        self.assertEqual(self.outside(1, 160, 334), -160)

    def test_the_reader_asks_every_layer_for_the_capsule(self) -> None:
        source = (HINT / "glass_hint.m").read_text()
        self.assertIn("c.capsule = isnan(r);", source)
        find = source[source.index("static gh_corner gh_corner_find(") :]
        find = find[: find.index("\n}\n")]
        asked, kept = find.count("= gh_corner_of("), find.count("capsule |= c.capsule")
        self.assertEqual((asked, kept), (5, 4))  # the first one begins it
        self.assertIn('isEqualToString:@"bounds"]', find)
        self.assertIn("gh_unrounded_corners(capsule, c.r);", find)


if __name__ == "__main__":
    unittest.main()
