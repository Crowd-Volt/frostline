"""An app that registers a deferred-content class and shows a screen of its own is ready without that stack's notification.

The observer's Objective-C cannot run on the host; the rule's parts are pinned as text here. What it does on a phone is in the pull
request that brought it.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_own_screen_ready"""

import unittest
from pathlib import Path

UI = (
    Path(__file__).resolve().parents[4] / "runtime/app-runner/ui_observer.m"
).read_text()


def function(signature: str) -> str:
    start = UI.index(signature)
    return UI[start : UI.index("\n}\n", start)]


class OwnScreen(unittest.TestCase):
    def test_the_stacks_own_content_is_asked_first_and_the_timeout_last(self) -> None:
        ready = function("static void fl_ready_check(void)")
        own = ready.index(
            'else if (fl_own_screen(key, root.view)) content = "own-screen";'
        )
        self.assertLess(ready.index('if (found) content = "content";'), own)
        self.assertLess(own, ready.index('content = "timeout";'))

    def test_an_app_that_ships_its_script_keeps_the_whole_wait(self) -> None:
        own = function("static int fl_own_screen(")
        guard = own.index(
            "if (fl_script_known || atomic_load(&fl_deferred_shown)) return 0;"
        )
        self.assertIn('pathForResource:@"main" ofType:@"jsbundle"', own[:guard])
        self.assertLess(guard, own.index("fl_stack_shown("))

    def test_an_app_that_was_told_its_script_keeps_the_whole_wait(self) -> None:
        self.assertIn(
            'ofType:@"jsbundle"] || fl_script_named();',
            function("static int fl_own_screen("),
        )
        named = function("static int fl_script_named(")
        session = (
            Path(__file__).resolve().parents[4] / "canon/go/cli/rn/session.go"
        ).read_text()
        for word in (
            "--initialUrl",
            "-RCT_jsLocation",
        ):  # the words `rn up` starts an app with
            self.assertIn(f'containsObject:@"{word}"', named)
            self.assertIn(f'"{word}"', session)
        self.assertIn("expo.devlauncher.recentlyopenedapps", named)

    def test_a_root_view_or_an_empty_screen_starts_the_two_seconds_again(self) -> None:
        own = function("static int fl_own_screen(")
        self.assertIn(
            "if (fl_stack_shown() || !fl_labelled(root, key.bounds, 0, &labels)) fl_own_screen_s = 0;",
            own,
        )
        self.assertIn("now - fl_own_screen_s >= FL_OWN_SCREEN_S", own)
        self.assertIn("#define FL_OWN_SCREEN_S 2\n", UI)
        self.assertIn(
            "dispatch_after(", own
        )  # a still app has no run-loop pass of its own then

    def test_every_window_the_app_shows_is_looked_through(self) -> None:
        shown = function("static int fl_stack_shown(")
        self.assertIn("if (!w.hidden && fl_stack_view(w, 0, &budget)) return 1;", shown)
        self.assertNotIn("isKeyWindow", shown)

    def test_a_walk_that_ran_out_counts_as_a_root_view(self) -> None:
        self.assertIn(
            "if (depth > 80 || !*budget) return 1;",
            function("static int fl_stack_view("),
        )


if __name__ == "__main__":
    unittest.main()
