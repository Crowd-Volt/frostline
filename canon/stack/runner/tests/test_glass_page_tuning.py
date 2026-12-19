"""The page draws glass with the device's own model (review/live/scene/glass.js, a port of runtime/arm-display/glass/glass_cpu.c
fg_render to one SkSL shader): its TUNE must be fg_default_tuning's values, and the switches the port assumes (the paths it does
not port) must still be at the values it was ported against. A change to the C model fails here until the page follows it.
Host build of glass_cpu.c with a driver that prints the tuning from the struct itself."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
GLASS = REPO / 'runtime/arm-display/glass'
PAGE = REPO / 'review/live/scene/glass.js'

# fg_tuning fields the port does not read but assumes (glass.js): the value each had when it was ported
ASSUMED = {
    'inner_scale': 1,      # the lens is the material's own InnerRefractionAmount
    'half_res': 1,         # large panels take the fast path: the 0.25 grid (glassPlan's grid)
    'shadow_model': 1,     # the erfc shadow (shad uniforms)
    'native_highlight': 1, # SDF key / fill lights when the group has them
    'pm_mk': 0, 'pm_mk_l': 0,  # no SDF-matrix mix over the face
    'native_face': 0,      # the levels face, not the affine one
    'gauss_self': 1, 'gauss_k': 1,
    'smooth_on': 1, 'smooth_scale': 1,   # the union's smooth minimum at the SDF layer's own smoothness
}


def snake(name):
    return re.sub(r'([A-Z])', lambda m: '_' + m.group(1).lower(), name)


def page_tune():
    text = PAGE.read_text()
    block = re.search(r'export const TUNE = Object\.freeze\(\{(.*?)\}\);', text, re.S)
    if not block:
        raise AssertionError('glass.js: no TUNE block')
    pairs = re.findall(r'(\w+):\s*(-?[0-9.]+)', block.group(1))
    return {snake(k): float(v) for k, v in pairs}


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
@unittest.skipUnless((GLASS / 'glass_cpu.c').is_file() and PAGE.is_file(), 'runtime or page sources are outside this copy')
class PageTuningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tune = page_tune()
        names = sorted(set(cls.tune) | set(ASSUMED))
        prints = '\n'.join(f'    printf("{n} %.9g\\n", (double)t.{n});' for n in names)
        program = f'#include "glass_cpu.h"\n#include <stdio.h>\nint main(void) {{\n    fg_tuning t; fg_default_tuning(&t);\n{prints}\n    return 0;\n}}\n'
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 'tune.c', Path(d) / 'tune'
            src.write_text(program)
            build = subprocess.run(['cc', '-std=gnu11', '-O1', '-w', '-I', str(REPO / 'runtime/arm-display'), '-I', str(GLASS), str(src),
                                    str(GLASS / 'glass_cpu.c'), '-o', str(exe), '-lm'], capture_output=True, text=True)
            if build.returncode:
                raise AssertionError(build.stderr)   # a TUNE name that is not a field fails here, by name
            out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout
        cls.c = {k: float(v) for k, v in (line.split() for line in out.splitlines())}

    def test_page_tune_is_the_default_tuning(self):
        self.assertGreaterEqual(len(self.tune), 30)
        for name, value in self.tune.items():
            with self.subTest(name=name):
                self.assertAlmostEqual(value, self.c[name], places=6)

    def test_paths_the_port_does_not_draw_are_off(self):
        for name, value in ASSUMED.items():
            with self.subTest(name=name):
                self.assertAlmostEqual(self.c[name], value, places=6)

    def test_snake(self):
        self.assertEqual([snake(n) for n in ('adLmaxL', 'pmSig0', 'adW0', 'chCap', 'shadowOffPt')],
                         ['ad_lmax_l', 'pm_sig0', 'ad_w0', 'ch_cap', 'shadow_off_pt'])


if __name__ == '__main__':
    unittest.main()
