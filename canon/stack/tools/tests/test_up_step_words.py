"""lab 5 r19: `up --minutes 3` through the core ran 10 minutes. Which options the caller gave decides what the app's recipe
replays; the launch step read the words from its own process (`_runtime up`, `boot.launch`), so nothing was ever given and the
last launch's 10 minutes won. The step reads the words it was handed, parsed with no grammar default (test_up_launch_settings).

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_step_words"""

import argparse
import json
import os
import shlex
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402

RECIPE = {"minutes": 10, "variant": "noautoservices"}


def launch_args(*words: str) -> argparse.Namespace:
    step = argparse.Namespace(argv=json.dumps(list(words)), app_path=None)
    return lifecycle._launch_args(
        F.CommandHost(vars(F), entry_file=F.CLI_FILE), "up", step
    )


class TypedWords(unittest.TestCase):
    def setUp(self) -> None:
        typed = mock.patch.object(F, "TYPED_UP", [])
        typed.start()
        self.addCleanup(typed.stop)

    def test_a_minutes_the_caller_typed_beats_the_recipe(self) -> None:
        ua = launch_args("helloswiftui", "--minutes", "3")
        given, replayed = F.H.up_recipe(ua, dict(RECIPE))
        self.assertEqual((given["minutes"], ua.minutes), (3, 3))
        self.assertNotIn("minutes", replayed)
        self.assertEqual(
            replayed["variant"], "noautoservices"
        )  # what she did not type is still replayed

    def test_a_command_to_type_again_takes_one_more_option_at_its_end(self) -> None:
        for argv, typed in (
            (["--minutes=3", "--", "My App"], ["My App", "--minutes=3"]),
            (["--", "--odd"], ["--", "--odd"]),
            (["--minutes=3"], ["--minutes=3"]),
        ):
            self.assertEqual(lifecycle._as_typed(argv), typed)
        launch_args("--minutes=3", "--", "helloswiftui")
        again = F._same_up_on_device().said()["next"] + " --json"
        self.assertEqual(
            again, "frostline --device auto up helloswiftui --minutes=3 --json"
        )
        self.assertEqual(launch_args(*again.split()[4:-1]).target, "helloswiftui")

    def test_what_she_did_not_type_is_replayed(self) -> None:
        ua = launch_args("helloswiftui")
        given, replayed = F.H.up_recipe(ua, dict(RECIPE))
        self.assertIsNone(given["minutes"])
        self.assertEqual(replayed, RECIPE)

    def test_a_variant_she_typed_is_not_replaced(self) -> None:
        ua = launch_args("helloswiftui", "--variant", "pwpicker")
        given, replayed = F.H.up_recipe(ua, dict(RECIPE))
        self.assertEqual((given["variant"], ua.variant), ("pwpicker", "pwpicker"))
        self.assertNotIn("variant", replayed)

    def test_the_next_step_of_a_busy_device_names_her_own_words(self) -> None:
        self.assertEqual(
            F._same_up_on_device(["my app", "--minutes", "3"]).said("d1")["next"],
            "frostline --device auto up 'my app' --minutes 3",
        )
        self.assertEqual(
            F._same_up_on_device(["my app"], "d2").said("d1")["next"],
            "frostline --device d2 up 'my app'",
        )

    def test_the_next_step_takes_one_more_option_at_its_end(self) -> None:
        """MEASURED 12-24: `frostline --device auto up -- settings`, as the core hands the words over, ended with 2 once ` --json` was added"""
        for words, step in (
            (["--", "settings"], "frostline --device auto up settings"),
            (
                ["--minutes", "3", "--", "my app"],
                "frostline --device auto up 'my app' --minutes 3",
            ),
            (["--", "-odd"], "frostline --device auto up -- -odd"),  # a name, no option
        ):
            with self.subTest(words=words):
                self.assertEqual(F._same_up_on_device(words).said()["next"], step)
                if "--" not in step.split():
                    line = shlex.split(f"{step} --timeout 60")[3:]
                    a = F.parser().parse_args(line)
                    self.assertEqual((a.target, a.timeout), (words[-1], 60))
        argv = [
            "frostline",
            "--solo",
            "up",
            "--",
            "Demo",
        ]  # what stands first is no verb
        with mock.patch.object(sys, "argv", argv):
            step = F._same_up_on_device().said()["next"]
        self.assertEqual(step, "frostline --device auto --solo up -- Demo")

    def busy_step(self, *argv: str) -> dict[str, Any]:
        """what a solo launch for the core advises while a device is up: this process was started as `_runtime up`, or as ARGV"""
        x = {"id": "s1", "state": "ready", "app": {"name": "Demo"}, "device": "d1"}
        with (
            mock.patch.object(
                sys, "argv", ["frostline", *(argv or ("_runtime", "up"))]
            ),
            mock.patch.object(F, "live_sessions", lambda: [(Path("d1"), x)]),
            mock.patch.object(F, "_session_device", lambda _p: "d1"),
            self.assertRaises(F.Fail) as refused,
        ):
            F.busy_if_devices()
        extra = refused.exception.extra
        return {key: extra[key] for key in ("next", "hint", "or") if key in extra}

    def test_the_box_busy_with_devices_names_her_own_words(self) -> None:
        launch_args("my app", "--runtime", "27.2")
        self.assertEqual(
            self.busy_step(),
            {
                "next": "frostline --device auto up 'my app' --runtime 27.2",
                "or": ["frostline up 'my app' --runtime 27.2 --queue 600"],
            },
        )

    def test_a_flow_names_a_free_device_and_nothing_that_the_core_added(self) -> None:
        inner = ("--failure-as=/home/me/failure.png", "--flow-root=/home/me/flows")
        flow = ("--app=Demo", "/home/me/flows/a.yaml")
        with mock.patch.object(F, "TYPED_UP", []):
            self.assertEqual(
                self.busy_step("test", "flow", *inner, *flow),
                {
                    "next": "frostline --device d2 test flow --app=Demo /home/me/flows/a.yaml",
                    "hint": "or type the same line again when they have ended",
                },
            )
            self.assertEqual(
                self.busy_step("test", "flow", *inner, "--env-file=-", *flow),
                {
                    "hint": "type the same line again with --device d2, or when they have ended"
                },
            )

    def test_an_argument_for_the_app_is_not_repeated(self) -> None:
        for words in (["--app-arg", "token=a1"], ["--app-arg=token=a1"]):
            launch_args("Demo", *words)
            self.assertEqual(
                self.busy_step(),
                {
                    "hint": "type the same line again with --device auto, or with --queue at its end: then it waits in line and starts by itself"
                },
            )

    def test_a_process_the_core_did_not_start_reads_its_own_line(self) -> None:
        for line, step in (
            (["up", "Demo"], {"next": "frostline --device auto up Demo"}),
            (
                ["up", "Demo", "--app-arg=a1"],
                {"hint": "type the same line again with --device auto"},
            ),
            (
                ["up", "--", "--app-arg"],
                {"next": "frostline --device auto up -- --app-arg"},
            ),
        ):
            with mock.patch.object(sys, "argv", ["frostline", *line]):
                self.assertEqual(F._same_up_on_device().said(), step)


if __name__ == "__main__":
    unittest.main()
