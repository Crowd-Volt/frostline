"""`up --instant-navigation`: one launch token, for one launch, that a standby does not take and every answer names.

What the token does to the device is canon/stack/runner/tests/test_backlight_level.py; the refusal of an app that is up already is
test_up_already_runtime.py; a take's summary is test_record_session_end.py. Run: python3 -m unittest canon/stack/tools/tests/test_instant_navigation.py"""

import os
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_human as H  # noqa: E402
import frostline_warm_pool as WP  # noqa: E402
from frostline_commands import up_plan  # noqa: E402
from frostline_commands.specs import UpArgs  # noqa: E402

GO = TOOLS.parents[1] / "go"


def variant(instant: bool, given: str | None = None) -> str:
    args = UpArgs(instant_navigation=instant, variant=given)
    return up_plan.target_plan(args, "App").variant


class InstantNavigation(unittest.TestCase):
    def test_it_is_off_unless_asked_for_and_one_token(self) -> None:
        self.assertEqual(variant(False), "")
        self.assertEqual(variant(True), "instantnav")
        self.assertEqual(variant(True, "lean+instantnav"), "lean+instantnav")

    def test_a_later_launch_does_not_replay_it(self) -> None:
        self.assertIn("instantnav", H.DIAGNOSTIC_TOKENS)
        self.assertNotIn("instant_navigation", H.RECIPE_KEYS)

    def test_a_standby_neither_has_it_nor_is_taken_for_it(self) -> None:
        self.assertIn(
            ("instant_navigation", "--instant-navigation"), WP.STANDBY_REFUSED
        )
        self.assertIn("instant_navigation", WP.WARM_DEFAULT_ONLY)

    def test_it_is_named_in_the_same_words_everywhere(self) -> None:
        self.assertIsNone(up_plan.navigation(None))
        self.assertIsNone(up_plan.navigation("lean+instantnavx"))
        words = up_plan.navigation("lean+instantnav")
        self.assertIn(
            f'const InstantNavigation = "{words}"',
            (GO / "domain/status/status.go").read_text(),
        )


if __name__ == "__main__":
    unittest.main()
