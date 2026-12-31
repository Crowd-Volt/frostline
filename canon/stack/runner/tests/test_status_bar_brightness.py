"""The status bar's writing on a page of an app that asks for nothing (status_bar.m): dark on a bright page, light on a dark one, as the page under the
bar is and not as the light or dark mode is. The rule's own C is compiled on the host; that a phone follows its page is a phone's test."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[4] / "runtime/linux-ui-observer/status_bar.m"
).read_text()
CC = shutil.which("cc")


def line(start: str) -> str:
    found = [text for text in SOURCE.splitlines() if text.startswith(start)]
    assert len(found) == 1, (start, found)
    return found[0].split("   /*")[0]


def body(name: str) -> str:
    """the function's text up to the closing brace at the start of a line"""
    found = re.search(
        r"^static [\w ]+\b" + name + r"\([^;{]*\) \{\n(.*?)^\}", SOURCE, re.M | re.S
    )
    assert found, name
    return found.group(1)


class StatusBarBrightness(unittest.TestCase):
    @unittest.skipUnless(CC, "no C compiler")
    def test_only_an_app_that_asks_for_nothing_gets_the_pages_colour(self) -> None:
        parts = [
            line("enum { FSB_LIGHT = 1"),
            line("static BOOL fsb_automatic("),
            line("enum { FSB_PAGE_LIGHT = 1"),
            line("static NSInteger fsb_writing_on("),
            line("typedef struct { double dark, light; } fsb_boundaries;"),
            line("static const fsb_boundaries fsb_luma_boundaries"),
        ]
        program = "\n".join(
            [
                "#include <stdio.h>",
                "typedef long NSInteger; typedef unsigned long NSUInteger; typedef int BOOL;",
                *parts,
                "int main(void) {",
                '    printf("%d %d %d %d %d\\n", fsb_automatic(0), fsb_automatic(FSB_AUTO_LIGHT_FIRST), fsb_automatic(FSB_AUTO_DARK_FIRST), fsb_automatic(FSB_LIGHT), fsb_automatic(FSB_DARK));',
                '    printf("%d %d\\n", fsb_writing_on(FSB_PAGE_DARK) == FSB_LIGHT, fsb_writing_on(FSB_PAGE_LIGHT) == FSB_DARK);',
                '    printf("%.1f %.1f\\n", fsb_luma_boundaries.dark, fsb_luma_boundaries.light);',
                "    return FSB_INHERITED != 4;",
                "}",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "t.c"
            source.write_text(program)
            subprocess.run(
                [CC or "cc", "-w", "-o", tmp + "/t", str(source)], check=True
            )
            out = subprocess.run(
                [tmp + "/t"], check=True, capture_output=True, text=True, timeout=60
            ).stdout.splitlines()
        # an app that says light or dark keeps what it says; the page in the middle (0.4 to 0.7) changes nothing
        self.assertEqual(out, ["1 1 1 0 0", "1 1", "0.4 0.7"])

    def test_the_page_decides_and_the_mode_only_begins(self) -> None:
        """before, the light or dark mode chose the colour: black writing on every dark page of an app in light mode"""
        style = body("fsb_style")
        self.assertIn('"statusBarResolvedStyle"', style)
        self.assertIn("? FSB_AUTO_DARK_FIRST : FSB_AUTO_LIGHT_FIRST;", style)
        install = body("fsb_install")
        self.assertLess(install.index("fsb_luma_install("), install.index('fsb_follow("install");'))
        self.assertNotIn("setForegroundColor:", SOURCE)   # a fixed colour would stand over what the page asks for
        follow = body("fsb_follow")
        self.assertIn('"unpauseAfterSeedingWithLumaLevel:"', follow)
        self.assertLess(follow.index('"setPaused:"'), follow.index('"unpauseAfterSeedingWithLumaLevel:"'))

    def test_the_squares_are_parts_of_the_bar_for_every_reader_of_the_tree(self) -> None:
        """what drops the status bar from an element tree does it by the class name (frostline_core.py, canon/go/review/names.go)"""
        core = (Path(__file__).resolve().parents[2] / "tools/frostline_core.py").read_text()
        rule = re.search(r"^STATUS_BAR_CLASS = re\.compile\(r'(.*)'\)$", core, re.M)
        assert rule
        name = re.search(r'objc_allocateClassPair\(square, "(\w+)", 0\)', SOURCE)
        assert name
        self.assertRegex(name.group(1), rule.group(1))
        self.assertIn("id raw = [fsb_luma_class() alloc];", body("fsb_luma_add"))

    def test_an_answer_that_comes_late_does_not_paint_over_what_the_app_asks_for(self) -> None:
        delegate = SOURCE[SOURCE.index("- (void)backgroundLumaGroup:") :]
        delegate = delegate[: delegate.index("\n}\n")]
        self.assertLess(
            delegate.index("if (!fsb_automatic(fsb_cur_style)) return;"),
            delegate.index("fsb_show("),
        )

    def test_every_style_change_and_every_return_of_the_bar_begins_anew(self) -> None:
        self.assertIn("fsb_follow(why);", body("fsb_sync_style"))
        shown = body("fsb_sync_visibility")
        self.assertLess(shown.index("fsb_window.hidden = h;"), shown.index("fsb_follow(why);"))

    def test_a_system_alert_lies_over_the_bar_and_is_not_measured_by_it(self) -> None:
        """under a permission alert Apple's bar is dimmed with the page: 255 is 204, on its pictures. Below the bar the dim made the page darker
        for the squares: a page in the middle changed the writing, and kept it so after the alert was gone"""
        host = (Path(__file__).resolve().parents[4] / "runtime/arm-genuine-ca/genuine_ca_output.m").read_text()
        for method in ("- (CALayer *)newHostedRootForRecords:", "- (CALayer *)newOwnedPortraitRoot:"):
            text = host[host.index(method) :]
            text = text[: text.index("\n}\n")]
            self.assertEqual(text.count("cvAddSystemOverlay("), 1, method)
            self.assertLess(text.rindex("addSublayer:"), text.index("cvAddSystemOverlay(root,"), method)

    def test_the_measuring_side_knows_which_window_is_the_bars(self) -> None:
        """where nothing lies under the bar it hears of the black display (sw_backdrop_luma.h, its rule is run in test_sharp_picture_brightness.py)"""
        host = (Path(__file__).resolve().parents[4] / "runtime/arm-genuine-ca/genuine_ca_output.m").read_text()
        self.assertEqual(host.count("cvbl_bar=cvIsStatusBar;"), 1)
        rule = host[host.index("static int cvIsStatusBar(uint32_t context) {") :]
        self.assertIn("cvHostedBoundLevel[k]==FL_STATUS_BAR_LEVEL", rule[: rule.index("\n}\n")])


if __name__ == "__main__":
    unittest.main()
