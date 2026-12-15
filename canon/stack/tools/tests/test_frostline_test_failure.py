"""The XCTest runner step (`_test-step run`): a blocked launch names its step and log; a finished run leaves its summary and
returns only where (the Go verb builds the answer and the failure fields: service/verbs/lifecycle/test.go)."""

import io
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_STATE = tempfile.TemporaryDirectory(prefix="fl-test-failure-")
os.environ.setdefault("FROSTLINE_STATE", _STATE.name)
sys.argv = ["frostline"]
import frostline_core as F
import frostline_test as ft
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class TestFailureResult(unittest.TestCase):
    def run_case(
        self, console, stop="suite", blocked=None, status_bar_time: str | None = None
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xr = root / "fixture.xctestrun"
            xr.touch()
            products = root / "products"
            products.mkdir()
            (products / "receipt.json").write_text(
                json.dumps(
                    dict(bundle_id="sample", executable="Sample", app_name="Sample")
                )
            )
            recipe = root / "core.json"
            recipe.write_text("{}")
            runner = root / "runner"
            runner.mkdir()
            (runner / "stdout.log").write_text(console)
            argv = [
                "xctest",  # the core's canonical words start with the action
                str(root),
                "--xctestrun",
                str(xr),
                "--name",
                "fixture",
                "--no-same-path",
                "--max-iterations",
                "1",
            ]
            if status_bar_time is not None:
                argv += ["--status-bar-time", status_bar_time]
            args = Namespace(phase="run", argv=json.dumps(argv))
            session = {"id": "fixture", "state": "ready"}
            cfg = {
                "blueprint": "ParityProbe",
                "mode": "ui",
                "app_receipt_sha256": "fixture",
            }
            cmd_up = mock.Mock()
            with (
                mock.patch.multiple(
                    F,
                    CANON=root,
                    RECIPE=recipe,
                    RUNS=root / "runs",
                    INSTALLED=False,
                    CORE_STEP=True,
                ),
                mock.patch.object(ft, "prepare", return_value=(products, cfg)),
                mock.patch.object(
                    ft, "configure", side_effect=lambda c, skip: dict(c)
                ),  # its run config, mode included
                mock.patch.object(ft, "watch", return_value=stop),
                mock.patch.object(F, "read_session", return_value=session),
                mock.patch.object(F, "supervisor_alive", return_value=True),
                mock.patch.object(F, "own_app_run", return_value=runner),
                mock.patch.object(F.time, "sleep"),
                mock.patch("frostline_commands.up_effects.execute", cmd_up),
                mock.patch.object(
                    F, "via_front", return_value=["true"]
                ),  # the iteration's own `down` is the Go core's
                mock.patch.object(F, "_test_launch_blocked", return_value=blocked),
            ):
                if blocked:
                    with self.assertRaises(F.Fail) as exc:
                        F.cmd_test_step(args)
                    output = io.StringIO()
                    F.emit(
                        dict(
                            exc.exception.extra,
                            cmd="test",
                            ok=False,
                            error=exc.exception.kind,
                            message=exc.exception.message,
                        ),
                        stream=output,
                    )
                    result = json.loads(output.getvalue())
                    self.assertIn(blocked, result["message"])
                    self.assertTrue(Path(result["evidence"]).is_file())
                    return result
                result = F.cmd_test_step(args)
                self.assertEqual(
                    cmd_up.call_args.args[0].status_bar_time, status_bar_time
                )
            self.assertTrue((Path(result["out"]) / "summary.json").is_file())
            self.assertTrue((Path(result["out"]) / "junit.xml").is_file())
            self.summary = json.loads(
                (Path(result["out"]) / "summary.json").read_text()
            )
            return result

    def test_pass_returns_only_where_the_run_is(self):
        result = self.run_case(
            "Test Case '-[ParityProbe testSteps]' started.\n"
            "Test Case '-[ParityProbe testSteps]' passed (0.100 seconds).\n"
        )
        self.assertTrue(result["ok"])
        self.assertEqual(sorted(result), ["device", "ok", "out", "same_paths"])
        self.assertEqual((self.summary["run"], self.summary["failed"]), (1, 0))

    def test_status_bar_time_reaches_test_host(self):
        result = self.run_case(
            "Test Case '-[ParityProbe testSteps]' started.\n"
            "Test Case '-[ParityProbe testSteps]' passed (0.100 seconds).\n",
            status_bar_time="09:41",
        )
        self.assertTrue(result["ok"])

    def test_blocked_launch_points_to_its_log(self):
        result = self.run_case("", blocked="controller exited with status 2")
        self.assertEqual(result["failed_step"], "test launch")
        self.assertEqual(result["failure_text"], "controller exited with status 2")
        self.assertTrue(result["evidence"].endswith("/test.log"))


if __name__ == "__main__":
    unittest.main()
