"""first-hour 12-11: the docs tell a new user exactly what to copy from their Mac for `frostline test xctest`.

The quickstart said "Copy Xcode.app" (the whole app) while TESTING.md named the platform's Developer folder, and neither gave
a command. Both now give the same two lines: tar the platform's `Developer/Library` and `Developer/usr` on the Mac (what the
CI example's macOS job copies), unpack on the box into a new folder (`mktemp -d`) and pass its `Developer`. This checks the docs
say that, and that the folder the documented commands make is one `--xctest-platform` resolves.
"""

import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
ROOT = TOOLS.parents[2]
sys.path.insert(0, str(TOOLS))

import frostline_derive as DERIVE  # noqa: E402

TAR = (
    'COPYFILE_DISABLE=1 tar --no-xattrs --no-mac-metadata --no-fflags -C "$(xcode-select -p)/Platforms/iPhoneSimulator.platform" \\\n'
    "  -czf xctest-files.tgz Developer/Library Developer/usr"
)
FLAG = '--xctest-platform "$xct/Developer"'


class XCTestCopyDocs(unittest.TestCase):
    def test_quickstart_and_testing_give_the_same_copy_and_flag(self) -> None:
        for doc in ("canon/docs/ALPHA-QUICKSTART.md", "canon/docs/TESTING.md"):
            text = (ROOT / doc).read_text()
            self.assertIn(TAR, text, doc)
            self.assertIn(
                'xct=$(mktemp -d) && tar -C "$xct" -xzf /var/tmp/xctest-files.tgz',
                text,
                doc,
            )
            self.assertIn(FLAG, text, doc)
        self.assertNotIn(
            "--xctest-platform /var/tmp/Xcode.app",
            (ROOT / "canon/docs/ALPHA-QUICKSTART.md").read_text(),
        )

    def test_the_unpacked_folder_is_a_platform_the_installer_takes(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            dev = (
                Path(t) / "xct" / "Developer"
            )  # what `tar -xzf` of Developer/Library Developer/usr makes
            (dev / "Library/Frameworks/XCTest.framework").mkdir(parents=True)
            (dev / "usr/lib").mkdir(parents=True)
            self.assertEqual(DERIVE.platform_developer(dev), dev)


if __name__ == "__main__":
    unittest.main()
