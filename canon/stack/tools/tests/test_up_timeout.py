"""L4-0183: `frostline up` honours --ui-timeout.

The supervisor decides a launch that never shows a first screen at ui_timeout (state -> ready with ui=false), so the
CLI's readiness budget must reach at least ui_timeout. Before this fix, `--ui-timeout 300` was silently cut short by the
--timeout default of 240 s (MEASURED canon4.33: the build stream's Authenticator launch returned "home not ready within
240 s" at 240 s while the session kept booting).

Run: python3 -m unittest canon/stack/tools/tests/test_up_timeout.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-upto-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class UpReadinessBudget(unittest.TestCase):
    def test_defaults_yield_the_first_screen_budget(self):
        # neither flag set: --timeout defaults to 240, --ui-timeout to 300 -> the CLI must wait 300
        self.assertEqual(F.up_readiness_budget(None, None), 300.0)
        self.assertEqual(F.up_readiness_budget(240.0, 300.0), 300.0)

    def test_ui_timeout_is_honoured_when_it_extends_the_default(self):
        self.assertEqual(F.up_readiness_budget(None, 300.0), 300.0)
        self.assertEqual(F.up_readiness_budget(240.0, 500.0), 500.0)

    def test_timeout_wins_when_larger(self):
        self.assertEqual(F.up_readiness_budget(400.0, 150.0), 400.0)
        self.assertEqual(F.up_readiness_budget(400.0, 300.0), 400.0)

    def test_zero_keeps_a_nonzero_budget(self):
        # --timeout 0 with a default --ui-timeout still waits for the first screen (as before, use --no-wait to not wait)
        self.assertEqual(F.up_readiness_budget(0.0, None), 300.0)


if __name__ == '__main__':
    unittest.main()