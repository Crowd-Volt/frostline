"""lab 5 r19: `up --minutes 3` through the core ran 10 minutes. Which options the caller gave decides what the app's recipe
replays; the launch step read the words from its own process (`_runtime up`, `boot.launch`), so nothing was ever given and the
last launch's 10 minutes won. The step reads the words it was handed, parsed with no grammar default (test_up_launch_settings).

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_step_words"""

import argparse
import json
import os
import sys
import unittest
from pathlib import Path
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
            F._same_up_on_device(["my app", "--minutes", "3"]),
            "frostline --device auto up 'my app' --minutes 3",
        )
        self.assertEqual(
            F._same_up_on_device(["my app"], "d2"), "frostline --device d2 up 'my app'"
        )

    def busy_step(self) -> str:
        """what a solo up for the core advises while a device is up: this process was started as `_runtime up`"""
        x = {"id": "s1", "state": "ready", "app": {"name": "Demo"}, "device": "d1"}
        with (
            mock.patch.object(sys, "argv", ["frostline", "_runtime", "up"]),
            mock.patch.object(F, "live_sessions", lambda: [(Path("d1"), x)]),
            mock.patch.object(F, "_session_device", lambda _p: "d1"),
            self.assertRaises(F.Fail) as refused,
        ):
            F.busy_if_devices()
        return str(refused.exception.extra["next"])

    def test_the_box_busy_with_devices_names_her_own_words(self) -> None:
        launch_args("my app", "--runtime", "27.2")
        self.assertEqual(
            self.busy_step(), "frostline --device auto up 'my app' --runtime 27.2"
        )

    def test_an_argument_for_the_app_is_not_repeated(self) -> None:
        for words in (["--app-arg", "token=a1"], ["--app-arg=token=a1"]):
            launch_args("Demo", *words)
            self.assertEqual(
                self.busy_step(), "type the same line again with --device auto"
            )

    def test_a_process_the_core_did_not_start_reads_its_own_line(self) -> None:
        for line, step in (
            (["up", "Demo"], "frostline --device auto up Demo"),
            (
                ["up", "Demo", "--app-arg=a1"],
                "type the same line again with --device auto",
            ),
            (["up", "--", "--app-arg"], "frostline --device auto up -- --app-arg"),
        ):
            with mock.patch.object(sys, "argv", ["frostline", *line]):
                self.assertEqual(F._same_up_on_device(), step)


if __name__ == "__main__":
    unittest.main()
