"""The keyboard of a phone that folds (runtime/linux-ui-observer/two_screens_keyboard.m): asleep on every phone with one screen, in both
libraries that an app's process can load, and only ever UIKit's own rule for the margins and the regions of the window behind. What it does
on a phone is counted there: the keys' places against those of Apple's simulator."""
import re
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
SOURCE = RUNTIME / "linux-ui-observer/two_screens_keyboard.m"


@unittest.skipUnless(SOURCE.is_file(), "runtime sources are outside this copy")
class TwoScreensKeyboard(unittest.TestCase):
    def setUp(self) -> None:
        self.text = re.sub(r"/\*.*?\*/", "", SOURCE.read_text(), flags=re.S)
        self.install = self.text[self.text.index("__attribute__((constructor))") :]

    def test_nothing_runs_on_a_phone_with_one_screen(self) -> None:
        gate = self.install.index('getenv("FROSTLINE_SCREENS")')
        self.assertRegex(self.install[gate - 8 : gate + 140], r'if \(!getenv\("FROSTLINE_SCREENS"\).*\) return;')
        for later in ("NSSelectorFromString", "objc_getClass", "method_setImplementation"):
            self.assertGreater(self.install.index(later), gate, later)
        self.assertEqual(self.text.count("__attribute__((constructor))"), 1)

    def test_every_method_is_there_before_the_first_is_changed(self) -> None:
        check, change = (self.install.index(x) for x in ("not installed", "method_setImplementation"))
        self.assertLess(check, change)
        self.assertIn("return; }", self.install[check:change])

    def test_the_margins_are_uikit_s_own_rule(self) -> None:
        body = self.text[self.text.index("tk_padding(id self") :]
        body = body[: body.index("\n}\n")]
        self.assertIn("tk_by_class", body)
        self.assertNotRegex(body, r"\b\d{2,}\b")  # no measure of ours

    def test_a_region_of_its_own_comes_first_and_only_a_window_of_that_size_answers(self) -> None:
        self.assertRegex(self.text, r"if \(has\.count \|\| !window .*\) return has;")
        self.assertIn("CGSizeEqualToSize(key.bounds.size, window.bounds.size)", self.text)

    def test_the_keyboard_of_the_screen_that_went_dark_says_nothing(self) -> None:
        left = self.text[self.text.index("static BOOL tk_left(") :]
        left = left[: left.index("\n}\n")]
        self.assertRegex(left, r"\.screen == keyboard\.screen\) return NO;")
        self.assertTrue(left.endswith("return elsewhere;"))  # an app without a scene in front keeps its keyboard
        for call in (r"tk_laid\(self, cmd\)", r"tk_placed\(self, cmd, placement"):
            self.assertRegex(self.text, r"if \(!tk_left\(self\)\) " + call)
        for name in ("viewDidLayoutSubviews", "setPlacement:quietly:animated:generateSplitNotification:"):
            self.assertIn(name, self.install)

    def test_the_app_under_a_ui_test_has_it_too(self) -> None:
        runner = (RUNTIME / "app-runner/run.py").read_text()
        shared = runner[runner.index("APP_SCREEN_PIECES = {") :]
        self.assertIn("'two_screens_keyboard.m'", shared[: shared.index("}")])
        self.assertIn("observer_o2('two-screens-keyboard-compile', 'two_screens_keyboard.m')", runner)


if __name__ == "__main__":
    unittest.main()
