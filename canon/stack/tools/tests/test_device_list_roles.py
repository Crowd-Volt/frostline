"""An agent session's device list carries each row's role and what ends it (DESIGN-multidev 4a.6): the broker keeps them."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import frostline_run as RUN  # noqa: E402


class DeviceListRoles(unittest.TestCase):
    def test_role_and_ends_reach_the_script(self) -> None:
        reply = {
            "ok": True,
            "devices": [
                {
                    "device": "a-sessa",
                    "state": "ready",
                    "role": "session",
                    "ends": "session",
                    "prefix": "/s/x",
                },
                {"device": "b", "state": "ready", "role": "started", "ends": "session"},
                {"device": "named", "state": "ready", "role": "session", "ends": None},
            ],
        }
        rows = RUN.device_reply("device_list", reply)["devices"]
        self.assertEqual(
            rows,
            [
                {
                    "device": "a-sessa",
                    "state": "ready",
                    "role": "session",
                    "ends": "session",
                },
                {"device": "b", "state": "ready", "role": "started", "ends": "session"},
                {"device": "named", "state": "ready", "role": "session", "ends": None},
            ],
        )


if __name__ == "__main__":
    unittest.main()
