"""install.sh says after an update that the build tools in the person's home stay as they were. Their folder is looked at and never read,
since the installer is root there. Run: python3 -m unittest canon/stack/tools/tests/test_install_older_tools.py"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit/install.sh").read_text()


class OlderTools(unittest.TestCase):
    def said(self, home: Path) -> str:
        function = re.search(r"^older_tools\(\) \{.*?^\}\n", INSTALL, re.S | re.M)
        assert function, "older_tools not found"
        done = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", function[0] + "older_tools; echo end"],
            env={"PATH": "/usr/bin:/bin", "ACCOUNT_HOME": str(home)},
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        return done.stdout

    def test_only_where_they_are(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            self.assertEqual(self.said(home), "end\n")
            (home / "buildkit-tc").mkdir()
            self.assertEqual(self.said(home), "end\n")
            os.mkfifo(home / "buildkit-tc/READY")  # nobody writes: a read would wait
            self.assertEqual(self.said(home), "end\n")
            (home / "buildkit-tc/READY").unlink()
            (home / "buildkit-tc/READY").touch()
            self.assertIn("buildkit/toolchain/setup.sh again", self.said(home))

    def test_after_an_update_and_not_on_the_way_back(self) -> None:
        lines = [x for x in INSTALL.splitlines() if "older_tools; fi" in x]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith('elif [ "$UPGRADE" = 1 ]'), lines[0])


if __name__ == "__main__":
    unittest.main()
