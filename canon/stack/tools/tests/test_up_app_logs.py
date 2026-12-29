"""`up --app-logs`: the option is the variant token `applogs`, launch.py turns it into three variables of the app child only, a
recipe never replays it, and an app that is up without it is not answered as `already`.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_app_logs"""

import argparse
import importlib.util
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_human as H  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

SPEC = importlib.util.spec_from_file_location(
    "launch_app_logs_under_test", TOOLS.parent / "runner/launch.py"
)
assert SPEC is not None and SPEC.loader is not None
launch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launch)

PRE = "FROSTLINE_CHILD_ENV_"


class Fail(Exception):
    def __init__(self, cls: str, message: str, **fields: object) -> None:
        super().__init__(cls, message)
        self.message, self.fields = message, fields


class AppLogs(unittest.TestCase):
    def test_the_option_is_a_token_the_launcher_accepts(self) -> None:
        for given, want in ((True, "lean+applogs"), (False, "lean")):
            a = argparse.Namespace(variant="lean", app_logs=given)
            up_effects.staged_variant(a, mock.Mock(DEVICE_SETTING_FLAGS=()), [])
            self.assertEqual(a.variant, want)
        self.assertEqual(launch.check_variant("lean+applogs")["dropped"], [])

    def test_the_app_child_gets_the_variables_and_nobody_else(self) -> None:
        env: dict[str, str] = {}
        launch.app_logs_child_env({"applogs"}, env)
        self.assertEqual(
            env,
            {
                PRE + "OS_ACTIVITY_DT_MODE": "YES",
                PRE + "OS_ACTIVITY_MODE": "debug",
                PRE + "NSUnbufferedIO": "YES",
            },
        )

    def test_without_the_token_nothing_changes(self) -> None:
        env = {"X": "1"}
        launch.app_logs_child_env({"lean"}, env)
        self.assertEqual(env, {"X": "1"})

    def test_the_callers_own_value_stays(self) -> None:
        env = {PRE + "OS_ACTIVITY_MODE": "default"}
        launch.app_logs_child_env({"applogs"}, env)
        self.assertEqual(env[PRE + "OS_ACTIVITY_MODE"], "default")

    def test_a_recipe_never_replays_it(self) -> None:
        self.assertEqual(
            H._recipe_without_diagnostics({"variant": "lean+applogs"}),
            {"variant": "lean"},
        )

    def host(self, variant: str) -> mock.Mock:
        host = mock.Mock(DEVICE="d1", _DEV_ARG="d1", Fail=Fail, ERR=F.ERR)
        host.read_session.return_value = {
            "id": "s1",
            "state": "ready",
            "app": {"bundle_id": "com.example.demo", "display": "Demo"},
            "variant": variant,
        }
        host.supervisor_alive.return_value = True
        host._holder.return_value = {"app": "Demo", "device": "d1"}
        host._resolve_caller_app.return_value = None
        host._down_cmd, host._next_down = F._down_cmd, F._next_down
        self.enterContext(mock.patch.object(F, "DEVICE", "d1"))
        host.busy_next = F.busy_next
        host.H.norm = str.lower
        return host

    def already(self, variant: str, app_logs: bool) -> dict[str, object]:
        a = argparse.Namespace(target="Demo", app_logs=app_logs)
        got = up_effects.running_app_reply(a, self.host(variant))
        assert got is not None
        return dict(got)

    def test_an_app_that_is_up_without_it_is_refused(self) -> None:
        self.assertTrue(self.already("lean+applogs", True)["already"])
        self.assertTrue(self.already("lean+applogs", False)["already"])
        self.assertTrue(self.already("lean", False)["already"])
        with self.assertRaisesRegex(Fail, "without its log lines") as no:
            self.already("lean", True)
        said = F.ERR.settled(no.exception.fields, "d1")
        self.assertEqual(said["next"], "frostline --device d1 status")
        self.assertIn("take the device down if you started it", said["hint"])

    def test_whose_localhost_is_refused_the_same_way(self) -> None:
        for name, has, lacks, without in (
            ("own_localhost", "lean+ownlocalhost", "lean", "a localhost of its own"),
            (
                "machine_localhost",
                "lean",
                "lean+ownlocalhost",
                "this machine's localhost",
            ),
        ):
            with self.subTest(name):
                a = argparse.Namespace(target="Demo", **{name: True})
                self.assertTrue(up_effects.running_app_reply(a, self.host(has)))
                with self.assertRaisesRegex(Fail, f"is up without {without}\\.") as no:
                    up_effects.running_app_reply(a, self.host(lacks))
                flag = "--" + name.replace("_", "-")
                said = F.ERR.settled(no.exception.fields, "d1")
                self.assertEqual(said["next"], "frostline --device d1 status")
                self.assertTrue(
                    said["hint"].endswith(f"start the app again with {flag}")
                )
        no = self.refused("lean", "com.example.demo", "Demo", "--own-localhost")
        self.assertEqual(
            no.message,
            "Demo is up on device d1 without a localhost of its own, and only a launch gives it one.",
        )
        said = F.ERR.settled(no.fields, "d1")
        self.assertEqual(said["next"], "frostline --device d1 status")
        self.assertTrue(
            said["hint"].endswith("start the app again with --own-localhost")
        )

    def refused(
        self, variant: str, bundle_id: str, *typed: str, device: str | None = "d1"
    ) -> Fail:
        """what `frostline --device d1 up TYPED` answers while com.example.demo is up; the core hands the app over as a path"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = Path(folder.name) / "Any.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": bundle_id})
        )
        a = argparse.Namespace(
            target=None,
            app=str(app),
            app_logs="--app-logs" in typed,
            own_localhost="--own-localhost" in typed,
            no_wait=False,
            _typed_argv=list(typed),
        )
        host = self.host(variant)
        host.H.app_info = H.app_info
        host.DEVICE = device
        host.other_ios = F.other_ios
        host.own_first_start.return_value = None
        host.busy_solo_holds_box.side_effect = Fail("busy", "the machine is taken")
        self.enterContext(mock.patch.object(F, "DEVICE", device))
        self.enterContext(mock.patch.object(F, "TYPED_UP", ["up", *typed]))
        intent = up_effects.LaunchIntent(
            None, None, None, float("inf"), 0, None, {}, {}
        )
        with self.assertRaises(Fail) as got:
            up_effects.reserve_launch(a, host, intent)
        return got.exception

    def test_a_device_on_another_ios_says_which(self) -> None:
        no = self.refused("runtime.ios-99.0-99Z99-arm64", "com.example.demo", "Demo")
        self.assertIn("is already running on device d1 on iOS 99.0 (", no.message)
        said = F.ERR.settled(no.fields, "d1")
        self.assertIn("d1 runs iOS 99.0: for iOS 26.5 give the up", said["hint"])

    def test_at_the_command_line_the_refusal_names_the_one_command(self) -> None:
        no = self.refused(
            "lean", "com.example.demo", "My Demo", "--minutes", "9", "--app-logs"
        )
        self.assertEqual(
            no.message,
            "Demo is up on device d1 without its log lines, and only a launch turns them on.",
        )
        said = F.ERR.settled(no.fields, "d1")
        self.assertEqual(said["next"], "frostline --device d1 status")
        self.assertIn(
            "take the device down if you started it, then start the app again with --app-logs",
            said["hint"],
        )
        for variant, bundle_id, typed, way in (
            ("lean", "com.example.demo", ("Demo",), "look"),  # none were asked for
            ("lean+applogs", "com.example.demo", ("Demo", "--app-logs"), "look"),
            ("lean", "com.example.other", ("Other", "--app-logs"), "status"),
        ):
            with self.subTest(variant=variant, typed=typed):
                no = self.refused(variant, bundle_id, *typed)
                self.assertNotIn("log lines", no.message)
                self.assertEqual(
                    F.ERR.settled(no.fields, "d1")["next"],
                    f"frostline --device d1 {way}",
                )  # the phone of the call, and no other one

    def test_the_app_that_has_the_machine_is_gone_on_with(self) -> None:
        """A second `up` of the app on the device without a name would wait half an hour for the caller's own phone."""
        demo = "com.example.demo"
        no = self.refused("lean", demo, "Demo", device=None)
        self.assertEqual(
            no.message,
            "Demo is already running (live). It has no device name, so it has the whole machine: another starts when it ends.",
        )
        said = F.ERR.settled(no.fields, None)
        self.assertEqual(
            (said["next"], said["or"]),
            ("frostline look", ["frostline up Demo --queue 600"]),
        )
        for bundle_id, typed in (
            (demo, ("Demo", "--queue", "60")),  # it asked for a place in line
            ("com.example.other", ("Other",)),
        ):
            with self.subTest(typed):
                no = self.refused("lean", bundle_id, *typed, device=None)
                self.assertEqual(no.message, "the machine is taken")

    def test_an_app_that_has_exited_is_not_called_running(self) -> None:
        gone = {"why": "app-exited"}
        for bundle_id, way in (
            ("com.example.demo", "relaunch"),
            ("com.example.other", "status"),
        ):
            with (
                self.subTest(bundle_id),
                mock.patch.object(up_effects.FRU, "app_gone", lambda _s: gone),
            ):
                no = self.refused("lean", bundle_id, "Demo")
                self.assertTrue(
                    no.message.startswith(
                        "Demo has exited, and is still up on device d1 "
                    ),
                    no.message,
                )
                said = F.ERR.settled(no.fields, "d1")
                self.assertEqual(said["next"], f"frostline --device d1 {way}")
                self.assertEqual(said["holders"][0]["state"], "app-exited")


if __name__ == "__main__":
    unittest.main()
