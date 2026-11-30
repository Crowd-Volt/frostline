"""The frame verb is served by the Go core (service/verbs/observe/media_frame.go, with its own tests). What stays Python is what
`take` and the recorder read of the same runner: the device clock's segment after a freeze, and the protocol names the Go side
speaks. The names are checked against run.py and against the Go handler so the two cannot drift.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_frame_protocol"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-frame-proto-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_frame as FRAME  # noqa: E402

RUN_PY = (HERE.parents[2] / "runtime/demoapp-launch/run.py").read_text()
GO_FRAME = (
    HERE.parents[2] / "canon/go/service/verbs/observe/media_frame.go"
).read_text()
RUN_NAME = "20261122T220000Z-f5e1"


class DeviceSegment(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(scratch_dir(self.addCleanup, prefix="fl-frame-proto-run-"))
        self.app_run, self.ctl = (
            self.t / "demoapp-launch/r" / RUN_NAME,
            self.t / "control" / RUN_NAME,
        )
        self.app_run.mkdir(parents=True)
        self.ctl.mkdir(parents=True)
        self.ctl.chmod(0o700)
        patch = mock.patch.object(F, "R", self.t)
        patch.start()
        self.addCleanup(patch.stop)
        self.session = {
            "state": "ready",
            "id": "fv1",
            "run": str(self.t / "cli"),
            "app_run": str(self.app_run),
        }

    def test_the_device_segment_after_a_freeze(self) -> None:
        """live frame step: the runner's last live commit says where the device clock is; after a freeze it runs behind the host
        by the time it was held, and every host-vs-present comparison maps through it (recorder, tap-ready age, status)"""
        import frostline_record as REC

        state = self.ctl / "frostline-time-page.state.json"
        self.assertIsNone(
            FRAME.device_segment(F, self.session)
        )  # no record: the launch mapping
        self.assertEqual(F._host_offset_ns(self.session), 0)
        doc = {"clock": "live", "n": 1, "host_mono_ns": 5000, "app_mono_ns": 5000}
        state.write_text(json.dumps(doc))
        self.assertIsNone(FRAME.device_segment(F, self.session))  # identity
        state.write_text(json.dumps(dict(doc, app_mono_ns=3000)))  # held 2000 ns
        self.assertEqual(FRAME.device_segment(F, self.session), (1, 5000, 3000))
        self.assertEqual(F._host_offset_ns(self.session), 2000)
        with mock.patch.object(F, "read_session", return_value=self.session):
            self.assertEqual(F._record_time_scale(self.session), (1, 5000, 3000))
        self.assertEqual(REC.dev_clock_ns(9000, 1, 5000, 3000), 7000)
        self.assertEqual(REC.host_clock_ns(7000, 1, 5000, 3000), 9000)
        self.assertEqual(REC.dev_clock_ns(9000, 1, None), 9000)
        self.assertEqual(REC.dev_clock_ns(9000, 4, 1000), 3000)  # (n, epoch): unchanged
        self.assertEqual(REC.host_clock_ns(3000, 4, 1000), 9000)
        state.write_text(
            json.dumps(dict(doc, n=4, app_mono_ns=3000))
        )  # a live switch to 4 after a freeze
        seg = FRAME.device_segment(F, self.session)
        assert seg is not None
        self.assertEqual(REC.dev_clock_ns(9000, *seg), 4000)
        self.assertIsNone(
            F._host_offset_ns(self.session)
        )  # another rate: no cheap comparison
        for bad in (
            dict(doc, clock="unknown", app_mono_ns=3000),
            dict(doc, n=True, app_mono_ns=3000),
            dict(doc, app_mono_ns="3000"),
            dict(doc, n=0, app_mono_ns=3000),
        ):
            state.write_text(json.dumps(bad))
            self.assertIsNone(FRAME.device_segment(F, self.session), bad)
        state.write_text("{")
        self.assertIsNone(FRAME.device_segment(F, self.session))

    def test_the_protocol_names_are_run_pys(self) -> None:
        for name in (
            "self.ctl_dir / ('frostline-frame-step-%s.cmd' % self.rid)",
            "self.ctl_dir / ('frostline-frame-step-%s.step-%s.json' % (self.rid, seq))",
            "self.ctl_dir / ('frame-step-%s' % self.rid)",
            "ctl / ('frostline-time-scale-%s.json' % rid)",
            "ctl.glob('frostline-time-scale-*.req')",
            "TIME_PAGE['page'].poll(control, record, err, save",
            "self._status(state='frozen'",
            "kw.setdefault('interactive', True)",
            "'core-lacks-d251'",
        ):
            self.assertIn(name, RUN_PY)
        for name in (
            "frostline-frame-step-",
            "frostline-time-scale-",
            ".req",
            ".cmd",
            ".step-",
            "frame-step-",
            '"core-lacks-d251":',
            "frostline-time-page.state.json",
            "frostline-time-page.warden.json",
        ):
            self.assertIn(name, GO_FRAME)


if __name__ == "__main__":
    unittest.main()
