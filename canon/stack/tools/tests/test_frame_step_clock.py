"""#1631 review: host tools against a device clock that a freeze moved, held or made unknown, and the member-safe off reasons.

  clock     frostline_frame.device_clock's four answers; a held or unknown clock gives an unknown age, never offset 0
  record    a recording re-reads the clock, so a freeze in the middle of it does not stretch its window
  doctor    DisplayHost's mono_us stamps are device time and are mapped through the launch record's live segments
  next      every off reason's hint is one a member may follow, and DisplayHost's own setup failure has a reason

Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_frame_step_clock"""

import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-frame-clock-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_doctor as DOCTOR  # noqa: E402
import frostline_frame as FRAME  # noqa: E402
import frostline_record as REC  # noqa: E402
from frostline_adapters.tap_shadow import DisplayClock  # noqa: E402
from frostline_run import safe_next  # noqa: E402

RUN_PY = (HERE.parents[2] / "runtime/demoapp-launch/run.py").read_text()


class Control(unittest.TestCase):
    def setUp(self) -> None:
        self.ctl = Path(scratch_dir(self.addCleanup, prefix="fl-frame-clock-ctl-"))
        self.state = self.ctl / "frostline-time-page.state.json"
        patcher = mock.patch.object(FRAME, "frame_ctl", return_value=self.ctl)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.session = {"id": "s"}

    def publish(self, clock: str, n: int = 1, h: int = 5000, a: int = 3000) -> None:
        self.state.write_text(
            json.dumps({"clock": clock, "n": n, "host_mono_ns": h, "app_mono_ns": a})
        )


class DeviceClock(Control):
    def test_the_four_answers(self) -> None:
        self.assertEqual(FRAME.device_clock(F, self.session), ("launch", None))
        self.assertEqual(F._host_offset_ns(self.session), 0)
        self.publish("live")
        self.assertEqual(
            FRAME.device_clock(F, self.session), ("segment", (1, 5000, 3000))
        )
        self.assertEqual(F._host_offset_ns(self.session), 2000)
        self.publish("live", a=5000)
        self.assertEqual(FRAME.device_clock(F, self.session), ("launch", None))
        self.publish("held")
        self.assertEqual(FRAME.device_clock(F, self.session), ("held", 3000))
        self.publish("unknown")
        self.assertEqual(FRAME.device_clock(F, self.session), ("unknown", None))
        self.state.write_text("{")
        self.assertEqual(FRAME.device_clock(F, self.session), ("unknown", None))

    def test_held_or_unknown_is_never_offset_zero(self) -> None:
        for clock in ("held", "unknown"):
            with self.subTest(clock=clock):
                self.publish(clock)
                self.assertIsNone(F._host_offset_ns(self.session))
                with mock.patch.object(F, "session_time_scale", return_value=1):
                    self.assertIsNone(F._last_present_age(self.session))
                    self.assertEqual(F._record_clock(self.session)[0], clock)

    def test_the_tap_shadow_gets_no_host_time_for_an_unknown_clock(self) -> None:
        self.assertIsNone(DisplayClock(0, None).host_time(7000))

    def test_the_runner_publishes_a_hold(self) -> None:
        self.assertNotIn("and state != 'held':", RUN_PY)


class RecordingClock(unittest.TestCase):
    def recorder(self, answers: list[tuple[str, Any]]) -> "REC._LiveClock":
        rec = REC._LiveClock()
        rec.ts_n, rec.ts_epoch, rec.ts_app = 1, None, None
        rec.clock_source = lambda: answers[0]
        return rec

    def dev(self, rec: "REC._LiveClock", host_ns: int) -> int:
        return REC.Recorder.dev_ns(cast(REC.Recorder, rec), host_ns)

    def test_a_freeze_in_the_middle_of_a_recording(self) -> None:
        answers = [("map", None)]
        rec = self.recorder(answers)
        rec.refresh_clock(force=True)
        self.assertEqual(self.dev(rec, 9000), 9000)
        answers[0] = ("held", 4000)
        rec.refresh_clock(force=True)
        self.assertEqual(self.dev(rec, 9000), 4000)  # device time stands
        answers[0] = ("map", (1, 9000, 4000))  # resumed after 5000 ns
        rec.refresh_clock(force=True)
        self.assertEqual(
            self.dev(rec, 9500), 4500
        )  # not 9500: the hold is not in the window
        answers[0] = ("unknown", None)
        rec.refresh_clock(force=True)
        self.assertEqual(self.dev(rec, 9600), 4600)  # the last mapping

    def test_an_estimated_epoch_survives_a_reread(self) -> None:
        rec = self.recorder([("map", (6, None))])
        rec.ts_n, rec.ts_epoch = 6, 1200
        rec.refresh_clock(force=True)
        self.assertEqual((rec.ts_n, rec.ts_epoch), (6, 1200))

    def test_rereads_are_rate_limited_and_the_end_forces_one(self) -> None:
        answers = [("map", None)]
        rec = self.recorder(answers)
        rec.refresh_clock(force=True)
        answers[0] = ("held", 4000)
        rec._clock_read = time.monotonic()
        rec.refresh_clock()
        self.assertIsNone(rec.ts_held)
        source = Path(REC.__file__).read_text()
        self.assertEqual(
            len(
                re.findall(
                    r"refresh_clock\(force=True\)\n +self\.ended_ns = self\.dev_ns\(",
                    source,
                )
            ),
            2,
        )

    def test_both_recorders_read_it_when_they_start(self) -> None:
        source = Path(REC.__file__).read_text()
        self.assertEqual(
            source.count(
                "self.clock_source = clock\n        self.refresh_clock(force=True)"
            ),
            2,
        )
        capture = (HERE / "frostline_commands/capture.py").read_text()
        self.assertEqual(capture.count("clock=lambda: host._record_clock(s),"), 2)


class DoctorStamps(unittest.TestCase):
    def test_displayhost_stamps_go_through_the_live_segments(self) -> None:
        root = Path(scratch_dir(self.addCleanup, prefix="fl-frame-clock-doc-"))
        run = DOCTOR.Run(str(root))
        result = root / "result.json"
        segments = [
            {"n": 1, "host_mono_ns": 1_000_000, "app_mono_ns": 1_000_000},
            {"n": 1, "host_mono_ns": 9_000_000, "app_mono_ns": 4_000_000},  # held 5 ms
        ]
        result.write_text(
            json.dumps({"time_scale": {"live": True, "segments": segments}})
        )
        DOCTOR.p_launch_result(run, str(result))
        self.assertEqual(run.host_mono_us(3000), 3000)  # before the freeze
        self.assertEqual(run.host_mono_us(4500), 9500)  # after it
        self.assertEqual(run.host_mono_us(500), 500)  # before the first segment
        phases = {name: phase for name, _, _, phase, _ in DOCTOR.PARSERS}
        self.assertEqual(phases["launch-result"], 0)  # read before any log line
        source = Path(DOCTOR.__file__).read_text()
        self.assertIn("if part.startswith('linux-display '):", source)

    def test_a_static_record_maps_nothing(self) -> None:
        root = Path(scratch_dir(self.addCleanup, prefix="fl-frame-clock-doc2-"))
        run = DOCTOR.Run(str(root))
        (root / "result.json").write_text(json.dumps({"time_scale": {"n": 6}}))
        DOCTOR.p_launch_result(run, str(root / "result.json"))
        self.assertEqual(run.host_mono_us(4500), 4500)


class OffReasons(Control):
    def test_every_code_run_py_writes_has_a_next(self) -> None:
        codes = set(
            re.findall(
                r"', '(box-off|xct|time-scale|no-guard|path|setup|core-lacks-d251)'",
                RUN_PY,
            )
        )
        codes |= set(
            re.findall(r"return [^\n]*?, '(core-lacks-d251|xct|no-guard|path)'", RUN_PY)
        )
        self.assertLessEqual(
            {"box-off", "xct", "no-guard", "path", "core-lacks-d251"}, codes
        )
        self.assertEqual(
            set(FRAME.OFF_NEXT),
            {
                "box-off",
                "xct",
                "time-scale",
                "no-guard",
                "path",
                "core-lacks-d251",
                "setup",
            },
        )

    def test_every_next_reaches_a_member(self) -> None:
        for code, hint in FRAME.OFF_NEXT.items():
            with self.subTest(code=code):
                self.assertEqual(safe_next(hint, member=True), hint)
                self.assertNotIn("--variant", hint)
        self.assertEqual(safe_next(FRAME.RELAUNCH, member=True), FRAME.RELAUNCH)

    def test_displayhost_failing_its_part_has_its_own_reason(self) -> None:
        why, _ = FRAME.frame_step_off(self.ctl)
        self.assertIn("older kit", why)
        (self.ctl / FRAME.FRAME_STEP_ON).write_text('{"on": true}\n')
        why, nxt = FRAME.frame_step_off(self.ctl)
        self.assertIn("DisplayHost did not set up", why)
        self.assertEqual(nxt, FRAME.RELAUNCH)
        self.assertNotIn("--variant", why)
        self.assertIn(f"FRAME_STEP_ON = '{FRAME.FRAME_STEP_ON}'", RUN_PY)


if __name__ == "__main__":
    unittest.main()
