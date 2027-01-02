"""A flow's takeScreenshot writes the app's native pixels, as Maestro does on a simulator (3x: 1206x2622 on the default
iPhone), upright, and records the scale and size in the step's row. `-e FROSTLINE_FLOW_SHOT_SCALE=1` writes the
presented 1x frame. A native render that fails fails the step: it never falls back to the 1x frame. No device."""

import fcntl
import json
import os
import struct
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="flow-shot-scale-"))
import frostline_core as F  # noqa: E402
import frostline_maestro as M  # noqa: E402

POINTS = (2, 3)  # a tiny screen in points: the 1x frame is 2x3, the 3x render 6x9
SESSION = {"id": "fixture", "state": "ready", "frames": "/nonexistent-flow-shot"}


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[12:16] == b"IHDR"
    w, h = struct.unpack(">II", data[16:24])
    return w, h


class TakeScreenshot(unittest.TestCase):
    def setUp(self) -> None:
        self.out = Path(scratch_dir(prefix="flow-shot-"))
        self.calls: list[str] = []

    def native(
        self, s: object, scale: int = 0, timeout: float = 30.0
    ) -> tuple[bytes, int, int, dict]:
        self.calls.append("native")
        w, h = POINTS[0] * 3, POINTS[1] * 3
        return bytes(range(4)) * (w * h), w, h, {"ok": True, "w": w, "h": h}

    def presented(self, s: object) -> bytes:
        self.calls.append("presented")
        return b"\x10\x20\x30\xff" * (POINTS[0] * POINTS[1])

    def shoot(
        self,
        cli: dict[str, str],
        orientation: int = 1,
        native: Callable[..., tuple[bytes, int, int, dict]] | None = None,
    ) -> dict:
        runner = F._FlowRun(lambda cmd: self.out, M.Env(cli))
        runner.state["session"] = SESSION
        with (
            patch.object(F, "native_frame", native or self.native),
            patch.object(F, "frame_bytes", self.presented),
            patch.object(F, "screen_size", return_value=POINTS),
            patch.object(F, "scene_orientation", return_value=orientation),
            patch.object(F, "session_time_scale", return_value=1),
        ):
            try:
                runner.step(dict(n=1, cmd="takeScreenshot", arg="home"), M.Env({}), "")
            except F._FlowStop:
                pass
            F.shot_join(
                runner.state, runner.rows
            )  # the flow does this before its report
        return runner.rows[0]

    def test_default_is_the_native_render_like_maestro(self) -> None:
        row = self.shoot({})
        self.assertEqual((row["status"], self.calls), ("passed", ["native"]))
        detail = row["detail"]
        self.assertEqual(
            (detail["scale"], detail["width"], detail["height"]), (3, 6, 9)
        )
        self.assertEqual(png_size(Path(detail["path"])), (6, 9))
        self.assertEqual(Path(detail["path"]), self.out / "home.png")

    def test_landscape_scene_is_written_upright(self) -> None:
        detail = self.shoot({}, orientation=3)["detail"]
        self.assertEqual(
            (detail["scale"], detail["width"], detail["height"]), (3, 9, 6)
        )
        self.assertEqual(png_size(Path(detail["path"])), (9, 6))

    def test_e_option_one_writes_the_presented_frame(self) -> None:
        row = self.shoot({"FROSTLINE_FLOW_SHOT_SCALE": "1"})
        self.assertEqual((row["status"], self.calls), ("passed", ["presented"]))
        detail = row["detail"]
        self.assertEqual(
            (detail["scale"], detail["width"], detail["height"]), (1, 2, 3)
        )
        self.assertEqual(png_size(Path(detail["path"])), (2, 3))

    def test_flow_options_are_not_redacted_but_other_values_are(self) -> None:
        env = M.Env({"FROSTLINE_FLOW_SHOT_SCALE": "1", "API_TOKEN": "s3cret"})
        self.assertEqual(env.secret_values(), ["s3cret"])

    def test_other_values_fail_the_step(self) -> None:
        row = self.shoot({"FROSTLINE_FLOW_SHOT_SCALE": "2"})
        self.assertEqual((row["status"], self.calls), ("failed", []))
        self.assertIn("FROSTLINE_FLOW_SHOT_SCALE is native", row["error"])

    def test_a_failed_native_render_fails_the_step_without_a_1x_fallback(self) -> None:
        def broken(
            s: object, scale: int = 0, timeout: float = 30.0
        ) -> tuple[bytes, int, int, dict]:
            self.calls.append("native")
            raise F.Fail(
                "timeout", "DisplayHost did not answer the native screenshot in 12 s"
            )

        row = self.shoot({}, native=broken)
        self.assertEqual((row["status"], self.calls), ("failed", ["native"]))
        self.assertIn("DisplayHost did not answer", row["error"])
        self.assertEqual(list(self.out.iterdir()), [])


class OffTheStepsPath(unittest.TestCase):
    """flow-slowdown 12-17: the PNG is made on a thread while the next steps run, one shot at a time, and the flow joins it
    before its report: a report never names a shot that is not on disk, and a shot that could not be written fails the flow
    """

    W, H = 6, 9

    def raw(self) -> bytes:
        return bytes(i % 251 for i in range(self.W * self.H * 4))

    def flow(self, steps: Callable[[F._FlowRun, Path], None]) -> tuple[dict, Path]:
        """run a flow whose steps are STEPS(runner, out); its report.json and the output folder"""
        t = Path(scratch_dir(prefix="flow-shot-join-"))
        flow = t / "f.yaml"
        flow.write_text("- assertTrue: true\n")
        out = t / "out"
        out.mkdir()
        args = F.parser().parse_args(["test", "flow", str(flow), "--output", str(out)])

        def run(
            runner: F._FlowRun, body: object, env: object, prefix: str = ""
        ) -> None:
            steps(runner, out)

        with (
            patch.object(F, "live_session", side_effect=F.Fail("no-device", "none")),
            patch.object(F, "read_session", return_value=None),
            patch.object(F, "flow_left_up", return_value=None),
            patch.object(F._FlowRun, "run", run),
        ):
            try:
                F.cmd_flow(args)
            except F.Fail:
                pass
        return json.loads((out / "report.json").read_text()), out

    def slow_png(self, delay: float) -> Callable[..., bytes]:
        real = F.png_bytes

        def png(
            raw: bytes, level: int = 1, w: int | None = None, h: int | None = None
        ) -> bytes:
            time.sleep(delay)
            return real(raw, level, w=w, h=h)

        return png

    def test_the_report_waits_for_the_shot(self) -> None:
        def steps(runner: F._FlowRun, out: Path) -> None:
            F.shot_later(runner.state, out / "home.png", self.raw(), self.W, self.H, 1)

        with patch.object(F, "png_bytes", self.slow_png(0.4)):
            report, out = self.flow(steps)
            self.assertTrue(report["ok"], report)
            self.assertEqual(png_size(out / "home.png"), (self.W, self.H))

    def test_a_failed_step_still_waits_for_the_shot(self) -> None:
        def steps(runner: F._FlowRun, out: Path) -> None:
            F.shot_later(runner.state, out / "home.png", self.raw(), self.W, self.H, 1)
            raise F._FlowStop(
                {"n": "2", "cmd": "tapOn", "status": "failed", "error": "synthetic"}
            )

        with patch.object(F, "png_bytes", self.slow_png(0.4)):
            report, out = self.flow(steps)
            self.assertFalse(report["ok"])
            self.assertEqual(png_size(out / "home.png"), (self.W, self.H))

    def test_a_shot_that_cannot_be_written_fails_the_flow(self) -> None:
        def steps(runner: F._FlowRun, out: Path) -> None:
            F.shot_later(
                runner.state, out / "gone" / "home.png", self.raw(), self.W, self.H, 1
            )

        report, _ = self.flow(steps)
        self.assertFalse(report["ok"])
        row = report["steps"][-1]
        self.assertEqual((row["cmd"], row["status"]), ("takeScreenshot", "failed"))
        self.assertIn("home.png not written", row["error"])

    def test_a_shot_that_cannot_be_written_is_told_after_another_one_too(self) -> None:
        def steps(runner: F._FlowRun, out: Path) -> None:
            for path in (out / "gone" / "home.png", out / "next.png"):
                F.shot_later(runner.state, path, self.raw(), self.W, self.H, 1)

        report, out = self.flow(steps)
        self.assertEqual(png_size(out / "next.png"), (self.W, self.H))
        self.assertFalse(report["ok"])
        self.assertIn("home.png not written", report["steps"][-1]["error"])

    def test_one_shot_at_a_time_and_each_is_on_disk(self) -> None:
        busy, most = [0], [0]
        real = F.png_bytes

        def png(
            raw: bytes, level: int = 1, w: int | None = None, h: int | None = None
        ) -> bytes:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
            time.sleep(0.05)
            busy[0] -= 1
            return real(raw, level, w=w, h=h)

        out = Path(scratch_dir(prefix="flow-shot-many-"))
        state: dict = {}
        with patch.object(F, "png_bytes", png):
            for i in range(4):
                F.shot_later(state, out / f"{i}.png", self.raw(), self.W, self.H, 1)
            self.assertIsNone(F.shot_join(state, []))
        self.assertEqual(most[0], 1)
        self.assertEqual(
            sorted(p.name for p in out.iterdir()), ["0.png", "1.png", "2.png", "3.png"]
        )

    def test_the_bytes_are_those_the_step_wrote_before(self) -> None:
        out = Path(scratch_dir(prefix="flow-shot-same-"))
        for o in (1, 2, 3, 4):
            state: dict = {}
            F.shot_later(state, out / f"{o}.png", self.raw(), self.W, self.H, o)
            F.shot_join(state, [])
            raw, w, h = F.rotate_upright(self.raw(), self.W, self.H, o)
            self.assertEqual(
                (out / f"{o}.png").read_bytes(), F.png_bytes(raw, w=w, h=h), o
            )


class NativeLock(unittest.TestCase):
    """native_frame takes the device control server's native.lock: DisplayHost polls a single request name, so a flow
    shot and a `look --scale native` must not replace each other's request"""

    def test_a_held_lock_refuses_before_any_request(self) -> None:
        frames = Path(scratch_dir(prefix="flow-shot-frames-"))
        F.STATE.mkdir(parents=True, exist_ok=True)
        fd = os.open(F.STATE / "native.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(F.Fail) as caught:
                F.native_frame({"frames": str(frames)}, timeout=0.2)
        finally:
            os.close(fd)
        self.assertEqual(caught.exception.kind, "busy")
        self.assertEqual(list(frames.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
