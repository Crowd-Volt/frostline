"""core-438: a core built with D251 declares the `live-time-page` capability (core_record.py, the writer of both core
routes), keyed on the symbol the D251 patch adds to libsystem_kernel's clock_gettime.c, so `up --variant framestep` can refuse a core without the time page."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'canon/darling'))
import core_record  # noqa: E402

D251 = next((ROOT / 'canon/darling/series').glob('*-D251-*.patch'))
FILE = 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/ext/clock_gettime.c'


class LiveTimePageCapability(unittest.TestCase):
    def test_the_build_declares_it_from_the_d251_symbol(self):
        self.assertEqual(core_record.CAPABILITIES['live-time-page'], ((FILE, '__fl_ts_live'),))

    def test_the_d251_patch_adds_that_symbol_to_that_file(self):
        patch = D251.read_text()
        part = patch.split('+++ b/' + FILE, 1)
        self.assertEqual(len(part), 2, 'D251 does not touch ' + FILE)
        body = part[1].split('\ndiff --git', 1)[0]
        self.assertRegex(body, r'\n\+.*\bint __fl_ts_live;')


if __name__ == '__main__':
    unittest.main()
