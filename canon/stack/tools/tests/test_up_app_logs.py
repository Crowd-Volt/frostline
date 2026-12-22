"""`up --app-logs`: the option is the variant token `applogs`, launch.py turns it into three variables of the app child only, a
recipe never replays it, and an app that is up without it is not answered as `already`.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_app_logs"""

import argparse
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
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
    pass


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

    def already(self, variant: str, app_logs: bool) -> dict[str, object]:
        host = mock.Mock(DEVICE="d1", Fail=lambda cls, msg, **kw: Fail(cls, msg))
        host.read_session.return_value = {
            "id": "s1",
            "state": "ready",
            "app": {"bundle_id": "com.example.demo", "display": "Demo"},
            "variant": variant,
        }
        host.supervisor_alive.return_value = True
        host._holder.return_value = {"app": "Demo"}
        host._resolve_caller_app.return_value = None
        host.H.norm = str.lower
        a = argparse.Namespace(target="Demo", app_logs=app_logs)
        got = up_effects.running_app_reply(a, host)
        assert got is not None
        return dict(got)

    def test_an_app_that_is_up_without_it_is_refused(self) -> None:
        self.assertTrue(self.already("lean+applogs", True)["already"])
        self.assertTrue(self.already("lean+applogs", False)["already"])
        self.assertTrue(self.already("lean", False)["already"])
        with self.assertRaisesRegex(
            Fail, "without its log lines: frostline down first"
        ):
            self.already("lean", True)


if __name__ == "__main__":
    unittest.main()
