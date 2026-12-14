"""release-ready 12-14 (#3073): a busy message said an flb exec-host device "started 17:00 … ends by 17:01" and it was still up at
17:06. The 17:01 was its 24 h hard cap (EXEC_HOST_BOUND_S) printed as HH:MM with no day; the device really ends 10 idle minutes
after its last tool (--idle 10m), as designed. Now an exec host's "ends by" is its idle end, read from its own device folder,
and an end on another day says which day. Fails before: ends_by was the bound's bare HH:MM."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FROSTLINE_HOME"] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="holder-ends-by-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402


class HolderEndsBy(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.dev = self.root / "devices/flb-u1000"
        (self.dev / "exec-slots").mkdir(parents=True)
        self.p = patch.object(F, "AGENT_ROOT", self.root)
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()
        self.td.cleanup()

    def test_an_idle_exec_host_ends_at_its_idle_end_not_its_day_long_cap(self) -> None:
        now = time.time()
        (self.dev / F.EXEC_ACTIVITY).write_text("")
        os.utime(self.dev / F.EXEC_ACTIVITY, (now - 60, now - 60))
        x = {
            "t_up": now - 360,
            "ready_at": now - 350,
            "bound_end": now - 360 + F.EXEC_HOST_BOUND_S,
            "exec_host": {"idle_s": 600, "bound_s": F.EXEC_HOST_BOUND_S},
            "state": "ready",
        }
        h = F._holder("flb-u1000", x)
        self.assertEqual(h["ends_by"], F._clock(now + 540))

    def test_an_end_on_another_day_names_the_day(self) -> None:
        now = time.time()
        x = {"t_up": now, "bound_end": now + 86400, "state": "ready"}
        self.assertEqual(
            F._holder("d1", x)["ends_by"],
            time.strftime("%a %H:%M", time.localtime(now + 86400)),
        )

    def test_an_end_today_stays_a_clock_time(self) -> None:
        now = time.time()
        x = {"t_up": now - 60, "app_seconds": 120, "state": "ready"}
        end = now + 60
        want = (
            F._clock(end)
            if time.localtime(end)[:3] == time.localtime(now)[:3]
            else time.strftime("%a %H:%M", time.localtime(end))
        )
        self.assertEqual(F._holder("d1", x)["ends_by"], want)


if __name__ == "__main__":
    unittest.main()
