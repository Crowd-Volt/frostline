"""The status bar goes in with the app's first picture (status_bar.m), not at the next of its half-second tries.

MEASURED 12-26 (vm, 8 CPUs, one phone): the first try comes before there is a window; the second fell into the load of the accessibility
bundles, and the app's main thread stood for 200 ms while the bar's view classes waited for them. The observer's Objective-C cannot run on
the host, so its order is pinned as text; that a phone shows the bar is a phone's test.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_status_bar_first_picture"""

import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
BAR = (RUNTIME / "linux-ui-observer/status_bar.m").read_text()
UI = (RUNTIME / "app-runner/ui_observer.m").read_text()


class FirstPicture(unittest.TestCase):
    def setUp(self) -> None:
        start = BAR.index(
            "__attribute__((constructor)) static void frostline_status_bar_install(void) {"
        )
        self.install = BAR[start : BAR.index("\n}\n", start)]

    def test_it_waits_for_the_signal_that_the_observer_posts(self) -> None:
        name = '@"FrostlineUIReady"'
        self.assertIn(f"addObserverForName:{name} object:nil queue:nil", self.install)
        self.assertIn(f"postNotificationName:{name} object:ask]", UI)
        # a phone without a status bar of ours does not ask
        self.assertLess(
            self.install.index('strcmp(on, "1")) return;'), self.install.index(name)
        )

    def test_in_a_turn_of_its_own_and_once(self) -> None:
        # the post itself starts the load of the bundles (text_input.m): the bar must not hold that up
        block = self.install[self.install.index('@"FrostlineUIReady"') :]
        own = block.index("dispatch_async(dispatch_get_main_queue(), ^{")
        self.assertLess(block.index("removeObserver:token]"), own)
        self.assertLess(own, block.index("if (fsb_window) return;"))
        self.assertLess(
            block.index("if (fsb_window) return;"), block.index("fsb_install();")
        )
        self.assertIn("@catch (NSException *x)", block)

    def test_the_tries_stay_for_a_process_without_that_signal(self) -> None:
        self.assertLess(
            self.install.index("fsb_try();"), self.install.index("addObserverForName:")
        )


if __name__ == "__main__":
    unittest.main()
