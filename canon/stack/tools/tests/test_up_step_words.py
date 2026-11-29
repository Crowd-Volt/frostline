"""lab 5 r19: `up --minutes 3` through the core ran 10 minutes. Which options the caller gave decides what the app's recipe
replays; the launch step read the words from its own process (`_up-step launch --argv ...`), so nothing was ever given and the
last launch's 10 minutes won. The step reads the words it was handed.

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
    step = F.parser().parse_args(
        ["_up-step", "launch", "--argv", json.dumps(list(words))]
    )
    return lifecycle._launch_args(
        F.CommandHost(vars(F), entry_file=F.CLI_FILE), "up", step
    )


class TypedWords(unittest.TestCase):
    def test_a_minutes_the_caller_typed_beats_the_recipe(self) -> None:
        ua = launch_args("helloswiftui", "--minutes", "3")
        given, replayed = F.H.up_recipe(ua, dict(RECIPE), [])
        self.assertEqual((given["minutes"], ua.minutes), (3, 3))
        self.assertNotIn("minutes", replayed)
        self.assertEqual(
            replayed["variant"], "noautoservices"
        )  # what she did not type is still replayed

    def test_what_she_did_not_type_is_replayed(self) -> None:
        ua = launch_args("helloswiftui")
        given, replayed = F.H.up_recipe(ua, dict(RECIPE), [])
        self.assertIsNone(given["minutes"])
        self.assertEqual(replayed, RECIPE)

    def test_a_variant_she_typed_is_not_replaced(self) -> None:
        ua = launch_args("helloswiftui", "--variant", "pwpicker")
        given, replayed = F.H.up_recipe(ua, dict(RECIPE), [])
        self.assertEqual((given["variant"], ua.variant), ("pwpicker", "pwpicker"))
        self.assertNotIn("variant", replayed)

    def test_the_next_step_of_a_busy_device_names_her_own_words(self) -> None:
        self.assertEqual(
            F._same_up_on_device(["my app", "--minutes", "3"]),
            "frostline --device auto up 'my app' --minutes 3",
        )


class MembersOwnLaunch(unittest.TestCase):
    """lab 5 r19: a member's `add` warm-up (`_up-step run --argv [--app her installed path]`) was refused as a path she cannot read:
    the runtime's own launch skipped the step that knows her installed apps."""

    def test_her_installed_path_is_a_registry_app_in_the_runtime_launch(self) -> None:
        mine = str(F.H.apps_dir(F.CFG) / "alice" / "Demo.app")
        step = F.parser().parse_args(
            ["_up-step", "run", "--argv", json.dumps(["--app", mine])]
        )
        with (
            mock.patch.object(F, "MULTI", True),
            mock.patch.object(F, "CALLER", "alice"),
            mock.patch.object(F.USERS, "is_admin", return_value=False),
            mock.patch.object(
                F.USERS, "member_may_read", side_effect=AssertionError("read as a file")
            ),
            mock.patch.object(F.H, "list_apps", return_value=[{"path": mine}]),
        ):
            ua = lifecycle._launch_args(
                F.CommandHost(vars(F), entry_file=F.CLI_FILE),
                "up",
                step,
                registry=False,
            )
            self.assertEqual(F._checked_member_app_path(ua, ua.app), mine)


if __name__ == "__main__":
    unittest.main()
