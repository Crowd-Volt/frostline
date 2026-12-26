"""The signature that `up` answers is what a script works out itself, with the words of content_signature, from the folder it gave.

Run: cd canon/stack/tools && python3 -m unittest tests.test_content_signature"""

import os
import plistlib
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
from frostline_appstage import content_signature, stage_app  # noqa: E402
from frostline_commands.host import Host  # noqa: E402
from frostline_commands.up_effects import app_record  # noqa: E402

WORDS = re.search(r"cd Runner\.app && (.*)", content_signature.__doc__ or "")


def by_hand(app: Path) -> str:
    """the documented words, run in APP"""
    assert WORDS is not None
    out = subprocess.run(
        ["bash", "-c", WORDS[1]], cwd=app, capture_output=True, text=True, check=True
    )
    return out.stdout.split()[0]


class ContentSignature(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup))
        self.app = self.root / "one" / "Runner.app"
        (self.app / "Res" / "de.lproj").mkdir(parents=True)
        (self.app / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": "com.example.mine",
                    "CFBundleExecutable": "Runner",
                }
            )
        )
        (self.app / "Runner").write_bytes(b"binary")
        # names that a sort by folder, by locale or by Path would put in another order, and those sha256sum writes escaped
        for name in (
            "Res/a.txt",
            "Res-b.txt",
            "Res.txt",
            "Ä.txt",
            "z z.txt",
            "Res/de.lproj/x",
            "back\\slash",
            "new\nline",
        ):
            (self.app / name).write_bytes(name.encode())
        (self.app / "Res" / "._a.txt").write_bytes(b"left out")
        (self.app / ".DS_Store").write_bytes(b"left out")
        (self.app / "link").symlink_to("Runner")

    def stage(self, app: Path) -> tuple[Path, str, dict[str, Any]]:
        def fail(kind: str, message: str, **_: object) -> Exception:
            return AssertionError(f"{kind}: {message}")

        staging = self.root / "copies"
        staging.mkdir(exist_ok=True)
        return stage_app(app, staging, None, shutil.rmtree, fail)

    def signed(self, app: Path) -> str:
        return content_signature(self.stage(app)[2])

    def test_the_record_of_a_launch_names_it(self) -> None:
        d, digest, receipt = self.stage(self.app)
        core = SimpleNamespace(app_info=lambda _: {"display": "Mine"})
        host = cast(Host, SimpleNamespace(H=core))
        app = app_record(host, str(self.app), d, digest, receipt)
        self.assertEqual(app["signature"], by_hand(self.app))
        self.assertEqual((app["dir"], app["receipt_sha256"]), (str(d), digest))
        self.assertEqual((app["source"], app["display"]), (str(self.app), "Mine"))

    def test_a_script_gets_the_same_from_its_folder(self) -> None:
        self.assertEqual(self.signed(self.app), by_hand(self.app))

    def test_it_goes_by_the_files_alone(self) -> None:
        first = self.signed(self.app)
        moved = self.root / "two" / "Other.app"
        shutil.copytree(self.app, moved, symlinks=True)
        os.utime(moved / "Runner", (1, 1))
        self.assertEqual(self.signed(moved), first)
        (moved / "Runner").write_bytes(b"binarY")
        self.assertNotEqual(self.signed(moved), first)
        shutil.copy2(self.app / "Runner", moved / "Runner")
        os.rename(moved / "Res.txt", moved / "Res2.txt")
        self.assertNotEqual(self.signed(moved), first)


if __name__ == "__main__":
    unittest.main()
