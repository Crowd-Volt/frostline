"""An app that registers a deferred-content class and shows a screen of its own is ready without that stack's notification.

The observer's Objective-C cannot run on the host; the rule's parts are pinned as text here. What it does on a phone is in the pull
request that brought it.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_own_screen_ready"""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
UI = (ROOT / "runtime/app-runner/ui_observer.m").read_text()
TEXT = (ROOT / "runtime/app-runner/text_input.m").read_text()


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
        given = json.loads((ROOT / "canon/extensions/rn/markers.json").read_text())[
            "deferred_content"
        ][0]["given"]
        session = (ROOT / "canon/go/cli/rn/session.go").read_text()
        for word in given["args"]:  # `rn up` starts an app with the same words
            self.assertIn(f'"{word}"', session)
        self.assertEqual(len(given["args"]), 2)

    def test_a_root_view_or_an_empty_screen_starts_the_two_seconds_again(self) -> None:
        own = function("static int fl_own_screen(")
        self.assertIn(
            "if (stack || !fl_page_shown(root, key.bounds, 0, &labels)) fl_own_screen_s = 0;",
            own,
        )
        self.assertIn("now - fl_own_screen_s >= FL_OWN_SCREEN_S", own)
        self.assertIn("#define FL_OWN_SCREEN_S 2\n", UI)
        self.assertIn(
            "dispatch_after(", own
        )  # a still app has no run-loop pass of its own then

    def test_the_labels_it_looks_for_are_asked_for(self) -> None:
        """A UILabel and SwiftUI's texts have none before the accessibility runtime runs, and that starts at ui-ready otherwise."""
        own = function("static int fl_own_screen(")
        ask = own.index('postNotificationName:@"FrostlineAXWanted"')
        self.assertLess(own.index("if (stack) fl_no_stack_s = 0;"), ask)
        self.assertLess(ask, own.index("fl_page_shown("))
        start = TEXT[
            TEXT.index("static void ax_runtime_after_first_frame(void) {") :
        ].split("\n}\n")[0]
        for name in ("FrostlineUIReady", "FrostlineAXWanted"):
            self.assertIn(
                f'addObserverForName:@"{name}" object:nil queue:nil usingBlock:begin]',
                start,
            )
        self.assertIn("if (stage) return;", start)  # once, whoever asks first

    def test_they_are_asked_for_once_after_a_second_without_a_root_view(self) -> None:
        own = " ".join(function("static int fl_own_screen(").split())
        for part in (
            "else if (!fl_no_stack_s) fl_no_stack_s = now; else if (now - fl_no_stack_s >= FL_OWN_SCREEN_ASK_S) {",
            "static int asked; if (!asked++) [[NSNotificationCenter defaultCenter]",
            # a still app has no run-loop pass of its own: it is looked at again
            "if (!stack) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{});",
        ):
            self.assertIn(part, own)
        self.assertIn("#define FL_OWN_SCREEN_ASK_S 1\n", UI)

    def test_ready_waits_for_a_start_that_is_on_its_way_and_for_no_other(self) -> None:
        start = TEXT[
            TEXT.index("static void ax_runtime_after_first_frame(void) {") :
        ].split("\n}\n")[0]
        wait = start.index(
            "if (stage < 2 && [note.object isKindOfClass:[NSMutableDictionary class]])"
        )
        self.assertLess(wait, start.index("if (stage) return;"))
        self.assertLess(start.index("if (stage) return;"), start.index("stage = 1;"))
        self.assertLess(
            start.index("stage = 2;"),
            start.index('postNotificationName:@"FrostlineAXStarted"'),
        )

    def test_a_picture_is_not_a_page(self) -> None:
        """what counts is an element with a label on the screen, in a view that is shown, or held by one of SwiftUI's; the look has an end"""
        page = function("static int fl_page_shown(")
        for part in (
            'if (v.isAccessibilityElement || strstr(class_getName(object_getClass(v)), "HostingView"))',
            "if (!v || v.hidden || v.alpha < 0.01 || depth > 80 || !*budget) return 0;\n    (*budget)--;",
            "for (UIView *c in v.subviews) if (fl_page_shown(c, screen, depth + 1, budget)) return 1;",
        ):
            self.assertIn(part, page)
        element = function("static int fl_element_shown(")
        for part in (
            "if (!e || depth > 8 || !*budget) return 0;\n    (*budget)--;",
            "return [[e accessibilityLabel] length] && CGRectIntersectsRect([e accessibilityFrame], screen);",
            "n != NSNotFound && k < n && *budget",
            "@catch (NSException *x)",
        ):
            self.assertIn(part, element)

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
