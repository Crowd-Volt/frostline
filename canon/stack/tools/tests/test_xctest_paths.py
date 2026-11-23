"""lab 2 t120: multitouch --semantics xctest plays pointer paths as testmanagerd + Recap do on Apple's simulator."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-xct-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402

# Apple's simulator (iOS 26.5 23F77), BikeShare, agent-device 0.21.38 `swipe 201 700 201 250`: the y of every touch UIKit
# dispatched (touchdiag, inbox/lab2/mac-swipe-trace-results take 1), down at 0 ms, one every 16.67 ms, lift at 200 ms.
APPLE_Y = [700, 670, 633.7, 594.3, 552.7, 510, 467, 424.7, 382.7, 343, 306, 273.7, 250]


class XCTestPaths(unittest.TestCase):
    def test_agent_device_swipe_matches_apple_trace(self):
        frames = F.xctest_pointer_frames([[(0, 201, 700), (100, 201, 250), (200, 201, 250)]])
        self.assertEqual(len(frames), len(APPLE_Y))
        for k, (t, fs) in enumerate(frames):
            self.assertAlmostEqual(t, k * 1000 / 60.0, places=6)
            self.assertEqual(len(fs), 1)
            self.assertLess(abs(fs[0][2] - APPLE_Y[k]), 0.25)
        self.assertEqual([fs[0][3] for _, fs in frames], [F.PH_DOWN] + [F.PH_MOVE] * 11 + [F.PH_UP])

    def test_plan_delays_stay_on_the_absolute_schedule(self):
        plan = F.plan_xctest_paths([[(0, 201, 700), (100, 201, 250), (200, 201, 250)]])
        delays = [struct.unpack('<IIddII', s)[1] for s in plan if struct.unpack('<IIddII', s)[0] == F.STEP_TOUCH_FRAME]
        self.assertEqual(sum(delays), 200)
        self.assertTrue(all(d in (16, 17) for d in delays[:-1]))

    def test_rest_in_a_longer_path_is_sampled(self):
        frames = F.xctest_pointer_frames([[(0, 100, 100), (100, 100, 300), (200, 100, 300), (300, 100, 300)]])
        rest = [fs[0] for t, fs in frames if 100 < t < 300]
        self.assertTrue(rest and all(f[3] == F.PH_MOVE and f[2] == 300 for f in rest))


if __name__ == '__main__':
    unittest.main()
