"""Code Mode keeps only named fields of a lifecycle reply: what the core says of WebGL must be among them, or `d.relaunch()`
cannot say it restarted the device and `d.status()` cannot say a launch lacks it."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import frostline_run as RUN  # noqa: E402

NOTE = "relaunch restarted the device (down, then up) to turn WebGL on for this app: it took longer."


class WebGLInReplies(unittest.TestCase):
    def test_a_restart_reaches_the_script(self) -> None:
        reply = {
            "ok": True,
            "restarted": True,
            "session": "s2",
            "relaunch_s": 14.2,
            "webgl": {"on": True, "by": "learned", "path": "/s/x"},
            "webgl_note": NOTE,
        }
        out = RUN.device_reply("relaunch", reply)
        self.assertEqual((out["restarted"], out["session"]), (True, "s2"))
        self.assertEqual(out["webgl"], {"on": True, "by": "learned"})
        self.assertEqual(out["webgl_note"], NOTE)

    def test_status_and_up_say_the_running_launch(self) -> None:
        reply = {"ok": True, "webgl": {"on": False, "next_up": True, "by": "set"}}
        for op in ("inspect", "up"):
            self.assertEqual(
                RUN.device_reply(op, reply)["webgl"],
                {"on": False, "next_up": True, "by": "set"},
            )
        self.assertNotIn("webgl", RUN.device_reply("down", reply))


if __name__ == "__main__":
    unittest.main()
