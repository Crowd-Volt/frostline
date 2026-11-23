"""core-438: a core built with D251 declares the `live-time-page` capability (build_canon3.py), keyed on the symbol the D251
patch adds to libsystem_kernel's clock_gettime.c, so `up --variant framestep` can refuse a core without the time page."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BUILD = ROOT / 'canon/darling/build_canon3.py'
D251 = next((ROOT / 'canon/darling/series').glob('*-D251-*.patch'))
FILE = 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/ext/clock_gettime.c'


class LiveTimePageCapability(unittest.TestCase):
    def test_the_build_declares_it_from_the_d251_symbol(self):
        src = BUILD.read_text()
        rule = re.search(r"if '(\w+)' in \(T / '([^']+)'\)\.read_text\(errors='replace'\):\n\s+core\['capabilities'\] = .*\{'live-time-page'\}", src)
        self.assertIsNotNone(rule, 'build_canon3.py has no live-time-page rule')
        self.assertEqual(rule.group(2), FILE)
        self.assertEqual(rule.group(1), '__fl_ts_live')

    def test_the_d251_patch_adds_that_symbol_to_that_file(self):
        patch = D251.read_text()
        part = patch.split('+++ b/' + FILE, 1)
        self.assertEqual(len(part), 2, 'D251 does not touch ' + FILE)
        body = part[1].split('\ndiff --git', 1)[0]
        self.assertRegex(body, r'\n\+.*\bint __fl_ts_live;')

    def test_the_core_builder_requires_it(self):
        self.assertIn("'live-time-page'", (ROOT / 'canon/valtools/c438/c438core.sh').read_text())


if __name__ == '__main__':
    unittest.main()
