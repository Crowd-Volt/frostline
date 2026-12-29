"""The open-application service of the display host (arm-uis-initialization/listener.m): lsd opens every URL through it. It asked for the
protocol of FrontBoardServices before anything had loaded that framework, which only the default iOS had there by itself, and on iOS 27.2
the service was silently missing: `device open-url` of an app's own scheme was declined. It runs on a phone only, so this reads the source."""

import re
import unittest
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[2] / "arm-uis-initialization/listener.m"
).read_text()
HELPER = SOURCE[SOURCE.index("static Protocol *arm_open_application_protocol(void) {") :]
HELPER = HELPER[: HELPER.index("\n}\n")]
ASK = 'NSProtocolFromString(@"FBSOpenApplicationServiceServerInterface")'


class TheProtocol(unittest.TestCase):
    def test_its_framework_is_loaded_where_it_is_missing(self) -> None:
        load = 'dlopen("/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices"'
        self.assertEqual(HELPER.count(load), 1)
        # asked first, so an iOS that has it loads nothing; and once more after the load
        self.assertRegex(
            HELPER,
            re.escape(f"known={ASK};")
            + r"\s+if\(!known && "
            + re.escape(load)
            + r"[^;]*\)\)\s+"
            + re.escape(f"known={ASK};"),
        )

    def test_nothing_asks_for_it_past_the_load(self) -> None:
        self.assertEqual(SOURCE.count(ASK), HELPER.count(ASK))
        for needs in (
            'BOOL appOpen=getenv("LINUX_DISPLAY_VIEW_SERVICES")&&arm_open_application_protocol();',
            "if(!domains||!listeners||!configurations||!arm_open_application_protocol())return ENOSYS;",
            "Protocol *protocol=arm_open_application_protocol();",
        ):
            self.assertEqual(SOURCE.count(needs), 1, needs)


if __name__ == "__main__":
    unittest.main()
