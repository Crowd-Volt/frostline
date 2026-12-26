"""Which apps start with the parts that load web pages (launch.py app_links_webkit), on fake bundles. Host-only; nothing is launched.

Safari's own program links MobileSafariUI and no WebKit: started without those parts it opens, takes an address, and shows no page."""

import importlib.util
import tempfile
import unittest
from pathlib import Path

from test_screen_scale import bundle, macho

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "launch_under_test_pages", HERE.parent / "launch.py"
)
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)

SYSTEM = "/usr/lib/libSystem.B.dylib"
WEBKIT = "/System/Library/Frameworks/WebKit.framework/WebKit"
SAFARI = "/System/Library/PrivateFrameworks/MobileSafariUI.framework/MobileSafariUI"
SERVICES = "/System/Library/Frameworks/SafariServices.framework/SafariServices"


class WebPages(unittest.TestCase):
    def found(self, *links: str, inside: tuple[str, ...] = ()) -> list:
        """what the rule names, for an app as `up` stages it and for the same app under a UI test"""
        with tempfile.TemporaryDirectory() as d:
            staged = Path(d) / "expanded"
            staged.mkdir()
            app = bundle(staged, macho(links))
            if inside:
                own = app / "Frameworks/Own.framework"
                own.mkdir(parents=True)
                (own / "Own").write_bytes(macho(inside))
            return [launch.app_links_webkit(d), launch.app_bundle_links(app)]

    def test_who_gets_them(self) -> None:
        for what, links, inside, want in (
            ("an app with a web view", (SYSTEM, WEBKIT), (), "X"),
            (
                "one whose framework has the web view",
                (SYSTEM,),
                (WEBKIT,),
                "Frameworks/Own.framework/Own",
            ),
            ("Safari", (SAFARI, SYSTEM), (), "X"),
            ("an app without a web page", (SYSTEM,), (SYSTEM,), None),
            ("one that opens Safari's sheet", (SYSTEM, SERVICES), (), None),
        ):
            with self.subTest(what):
                self.assertEqual(self.found(*links, inside=inside), [want, want])


if __name__ == "__main__":
    unittest.main()
