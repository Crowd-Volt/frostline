"""`frostline test` -> `up`: the xct launch lifecycle's run step hands up_effects is the one up_effects reads. #3096 read the
run config's mode from `xct["config"]`, which is the config's path (a str): every XCTest launch then failed at once with an
internal AttributeError ('str' object has no attribute 'get'), MEASURED on the canary recording's xct leg 12-15. The tests on
either side never met: lifecycle's replaced up_effects.execute with a mock, up_effects' built `up --app` arguments.

Run: cd canon/stack/tools/tests && python3 -m unittest test_xct_launch_seam"""

import contextlib
import json
import os
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_STATE = tempfile.TemporaryDirectory(prefix="fl-xct-seam-")
os.environ.setdefault("FROSTLINE_STATE", _STATE.name)
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_test as ft  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

run_folder_tmp()


TARGET = {
    "app_name": "Target.app",
    "bundle_id": "example.target",
    "executable": "Target",
}


class XctLaunchSeam(unittest.TestCase):
    def configured(self, cfg: dict[str, object], skip: Path) -> dict[str, object]:
        self.skipped = Path(skip).read_text().split("\n")[:-1]
        return dict(cfg)

    def test_a_skipped_name_reaches_xctest_with_its_module_too(self) -> None:
        """Xcode writes no module; XCTest finds a Swift test, and one skipped method, only with it"""
        said = ["TitleTests/testA", "Titles/short()", "Whole", "Probes.Titles/long()"]
        both = [
            "TitleTests/testA",
            "Probes.TitleTests/testA",
            "Titles/short()",
            "Probes.Titles/short()",
            "Whole",
            "Probes.Whole",
            "Probes.Titles/long()",
        ]
        for module, want in (("Probes", both), (None, said)):
            with tempfile.TemporaryDirectory() as folder:
                self.launch_args(
                    Path(folder), "logic", module=module, skip_identifiers=said
                )
                self.assertEqual(self.skipped, want)

    def launch_args(
        self,
        root: Path,
        mode: str,
        variant: str = "",
        others: Path | None = None,
        **more: object,
    ) -> Namespace:
        """the arguments lifecycle's `_test-step run` hands up_effects.execute for a run config of MODE"""
        xr = root / "fixture.xctestrun"
        xr.touch()
        products = root / "products"
        products.mkdir()
        (products / "receipt.json").write_text(
            json.dumps(dict(bundle_id="sample", executable="Sample", app_name="Sample"))
        )
        recipe = root / "core.json"
        recipe.write_text("{}")
        runner = root / "runner"
        runner.mkdir()
        (runner / "stdout.log").write_text("")
        argv = [
            "xctest",
            str(root),
            "--xctestrun",
            str(xr),
            "--name",
            "seam",
            "--no-same-path",
            "--max-iterations",
            "1",
            *(["--variant", variant] if variant else []),
        ]
        cfg = {
            "blueprint": "Probe",
            "mode": mode,
            "app_receipt_sha256": "fixture",
        } | more
        if mode == "hosted":  # as frostline_test.prepare gives a UI test's target
            cfg["ui_target"] = TARGET | {"path": "/state/target/Target.app"}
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
                ft, "configure", side_effect=self.configured
            ),  # the mode is the run config's own
            mock.patch.object(ft, "watch", return_value="suite") as watched,
            mock.patch.object(
                F, "read_session", return_value={"id": "seam", "state": "ready"}
            ),
            mock.patch.object(F, "supervisor_alive", return_value=True),
            mock.patch.object(F, "own_app_run", side_effect=[None, *[runner] * 9]),
            mock.patch.object(F, "_app_run_since", return_value=others),
            mock.patch.object(F.time, "sleep"),
            mock.patch("frostline_commands.up_effects.execute", cmd_up),
            mock.patch.object(F, "via_front", return_value=["true"]),
            mock.patch.object(F, "_test_launch_blocked", return_value=None),
        ):
            F.cmd_test_step(Namespace(phase="run", argv=json.dumps(argv)))
        cmd_up.assert_called()
        self.assertEqual(watched.call_args.args[0], runner)
        return cmd_up.call_args.args[0]

    def test_a_test_follows_its_own_run_and_not_the_newest_one(self) -> None:
        """the phone at rest that starts after a `down` is newer than the test's first second: its end was told as the test's
        ("launch-failed", exit 8) although the test had passed"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            other = root / "the-phone-at-rest"
            other.mkdir()
            (other / "stderr.log").write_text("")
            self.launch_args(root, "hosted", others=other)

    def up(self, stack: contextlib.ExitStack, root: Path, args: Namespace) -> mock.Mock:
        """up_effects.execute on ARGS with the boot stubbed past the app choice (test_up_refusal's harness); -> metal_refused"""
        recipe = root / "recipe.json"
        recipe.write_text("{}")
        for key, value in dict(
            STATE=root,
            RUNS=root / "runs",
            AGENT_ROOT=root,
            R=root,
            RECIPE=recipe,
            CANON=root,
            LAUNCH_LOCK=root / "launch.lock",
            DEVICE=None,
            SOLO=True,
            GATED=False,
            _DEV_ARG=None,
        ).items():
            stack.enter_context(mock.patch.object(F, key, value))
        for name, result in (
            ("_ls_prep_wait", None),
            ("readahead_start", str(root / ".trace.stop")),
            ("read_session", None),
            ("live_sessions", []),
            ("preflight", 60),
            ("capacity_check", None),
            ("_launch_secrets", (None, None)),
            ("prune_staged", []),
            ("_bg_processes", []),
            ("_bg_freeze", None),
            ("_bg_release_if_due", None),
            ("_bg_retune", None),
            ("_cache_launch_warning", None),
            ("allocate_cpus", (None, {"mode": "none"})),
        ):
            stack.enter_context(mock.patch.object(F, name, return_value=result))
        stack.enter_context(mock.patch.object(F.H, "launch_settings", return_value={}))
        stack.enter_context(
            mock.patch.object(
                F,
                "_run_up_preparation",
                return_value=types.SimpleNamespace(returncode=0, stdout="", stderr=""),
            )
        )
        stack.enter_context(
            mock.patch.object(F, "_UpPreparation")
        ).return_value.result.return_value.returncode = 0
        self.written = stack.enter_context(mock.patch.object(F, "write_session"))
        stack.enter_context(
            mock.patch.object(
                F.subprocess,
                "Popen",
                return_value=types.SimpleNamespace(pid=4242, poll=lambda: None),
            )
        )
        refused = stack.enter_context(
            mock.patch.object(F, "metal_refused", return_value=None)
        )
        up_effects.execute(args, F.CommandHost(vars(F)))
        return refused

    def test_the_test_step_launch_reaches_up_and_only_a_hosted_run_takes_the_metal_rule(
        self,
    ) -> None:
        for mode, hosted in (("hosted", True), ("logic", False), ("ui", False)):
            with (
                self.subTest(mode=mode),
                tempfile.TemporaryDirectory() as td,
                contextlib.ExitStack() as stack,
            ):
                root = Path(td)
                args = self.launch_args(root, mode)
                self.assertIsInstance(
                    args.xct["config"], str
                )  # the run config's path: up_effects never reads it as a dict
                refused = self.up(stack, root, args)
                # the session's app is the runner; the core sends motion, camera and shake to the app it tests (undertest_linux.go)
                app = self.written.call_args_list[0].args[0]["app"]
                self.assertEqual(app["app_name"], "Sample")
                self.assertEqual(app.get("under_test"), TARGET if hosted else None)
                if hosted:
                    refused.assert_called_once_with(
                        args.xct["dir"], args.variant, "--app APP"
                    )
                else:
                    refused.assert_not_called()

    def test_the_launcher_hears_which_ios_the_tests_run_on(self) -> None:
        """the core names another iOS by the token runtime.KEY; the launcher binds it only when `up` says the same key in its environment,
        and refused a test run otherwise: \"up asked for ''\""""
        second = "ios-27.2-24B8117-arm64"
        key = second
        with (
            tempfile.TemporaryDirectory() as td,
            contextlib.ExitStack() as stack,
        ):
            root = Path(td)
            made = {"additions-xct": {"path": "${STATE}/xct"}}
            stack.enter_context(mock.patch.object(F, "R", root))
            (root / "machine.json").write_text(
                json.dumps({"runtimes": {key: {"derived": made}}})
            )
            args = self.launch_args(root, "hosted", f"uisdark+runtime.{key}")
            self.up(stack, root, args)
            started = F.subprocess.Popen
            assert isinstance(started, mock.Mock)
            env = started.call_args.kwargs["env"]
            self.assertEqual(env["FROSTLINE_RUNTIME_ASKED"], key)
            self.assertEqual(
                args.variant.split("+").count(f"runtime.{key}"), 1, args.variant
            )


if __name__ == "__main__":
    unittest.main()
