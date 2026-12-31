"""The status bar of an iPad (status_bar.m): its date, its height, and its width after a turn. An iPhone takes none of these paths: each of
the three functions asks fl_screen_is_pad (screen_geometry.h, tested by itself) before it does anything. On a phone only: what is drawn."""

import re
import unittest
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[4] / "runtime/linux-ui-observer/status_bar.m"
).read_text()


def body(name: str) -> str:
    """the function's text up to the closing brace at the start of a line"""
    found = re.search(
        r"^static [\w ]+\b" + name + r"\([^;{]*\) \{\n(.*?)^\}", SOURCE, re.M | re.S
    )
    assert found, name
    return found.group(1)


class IPadStatusBar(unittest.TestCase):
    def test_a_phone_leaves_before_anything_is_done(self) -> None:
        for name in ("fsb_set_date", "fsb_pad_height"):
            first = body(name).split("\n", 1)[0].strip()
            self.assertRegex(
                first, r"^if \(!fl_screen_is_pad\(\) \|\| .*\) return( 0)?;$", name
            )
        # the third also follows a phone's scene from one of its two screens to the other
        self.assertEqual(
            body("fsb_fit").split("\n", 1)[0].strip(),
            "if (!fsb_window || !fsb_bar || !fsb_window_scene || "
            "!(fl_screen_is_pad() || fsb_column)) return;",
        )

    def test_nothing_else_of_the_ipad_runs_unasked(self) -> None:
        """the turn is watched only on an iPad and on a phone with two screens, and its answer does nothing but fsb_fit; the fifth place chooses where the page's brightness is measured, the sixth leaves out the phone's faint bars"""
        install = body("fsb_install")
        two = install.index("if (fl_screens(NULL)) {")
        asked = install.index("if (fl_screen_is_pad()) {")
        self.assertIn("fsb_watch(ws);", install[two:asked])
        self.assertIn("fsb_watch(ws);", install[asked:])
        self.assertEqual(install.count("fsb_watch(ws);"), 2)
        self.assertEqual(SOURCE.count("addObserver:fsb_geometry"), 1)
        self.assertEqual(SOURCE.count("fl_screen_is_pad()"), 6)
        self.assertIn("BOOL pad = fl_screen_is_pad();", body("fsb_luma_install"))

    def test_a_phone_with_two_screens_has_its_column_and_no_other_phone(self) -> None:
        """such a phone never makes the bar that lies across the top; the framework of the column is loaded nowhere else"""
        install = body("fsb_install")
        self.assertLess(
            install.index("if (fl_screens(NULL)) {"),
            install.index('NSClassFromString(@"_UIStatusBar")'),
        )
        self.assertEqual(SOURCE.count('fsb_column_show("install")'), 1)
        self.assertEqual(SOURCE.count("fsb_column = YES;"), 1)
        self.assertEqual(SOURCE.count("SystemStatusUI.framework/SystemStatusUI"), 1)
        self.assertIn("SystemStatusUI.framework/SystemStatusUI", body("fsb_column_show"))

    def test_the_column_is_laid_out_anew_for_the_other_screen(self) -> None:
        self.assertIn("if (fsb_column) {", body("fsb_fit"))
        self.assertIn("fsb_column_show(why);", body("fsb_fit"))
        # its entries' makers differ from build to build: an argument is given by its name, never by its place
        self.assertIn("words[names[k]]", body("fsb_column_entry"))
        # each screen has its own window: one that UIKit made on the other stayed turned (MEASURED 24B91016s, opened and then closed)
        show = body("fsb_column_show")
        self.assertLess(
            show.index("if (fsb_window && row != shown) {"),
            show.index("[[FSBBandWindow alloc]"),
        )

    def test_an_ipads_height_is_asked_with_its_type_and_follows_a_turn(self) -> None:
        self.assertIn(
            'if (!m || strcmp(method_getTypeEncoding(m), "{CGSize=dd}24@0:8q16")) {',
            body("fsb_pad_height"),
        )
        self.assertEqual(
            SOURCE.count(
                'dispatch_async(dispatch_get_main_queue(), ^{ fsb_fit("geometry"); });'
            ),
            1,
        )

    def test_a_bar_that_takes_no_date_is_said_once(self) -> None:
        text = body("fsb_set_date")
        missing = text[text.index('"setDateEntry:")) {') :]
        self.assertRegex(
            missing[: missing.index("}")],
            r"static BOOL said;\s+if \(!said\) FSB_LOG\(.*\);\s+said = YES;\s+return;",
        )

    def test_a_phones_height_is_asked_first(self) -> None:
        """the iPad's provider is asked only when the old question had no answer, as on an iPad"""
        install = body("fsb_install")
        self.assertLess(
            install.index('sel_registerName("height")'),
            install.index("fsb_pad_height("),
        )


if __name__ == "__main__":
    unittest.main()
