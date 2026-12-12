"""lab_down.sh's two edges that lab_down.py had no counterpart for: a box with no `go` (labs have none: the stop runs the tree's
prebuilt core, TREE/lab-core, and never builds) and a core that answers no JSON. Run: cd canon/stack/tools && python3 -m unittest tests.test_lab_down_sh_gdt_l3c"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
SCRIPT = TOOLS / "lab_down.sh"
LAB_CORE = TOOLS / "lab_core.sh"


class GdtL3cLabDownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.tree = self.tmp / "tree"
        (self.tree / "stack/tools").mkdir(parents=True)
        shutil.copy(SCRIPT, self.tree / "stack/tools/lab_down.sh")
        shutil.copy(LAB_CORE, self.tree / "stack/tools/lab_core.sh")
        (self.tree / "go/cmd/frostline-core").mkdir(parents=True)
        (self.tree / "go/cmd/frostline-core/main.go").write_text("package main\n")
        self.private = self.tmp / "xdg"
        self.private.mkdir(mode=0o700)

    def ship(self, body: str) -> None:
        # the tree's prebuilt core and its stamp, as `lab_core.sh build` writes them where Go is
        core = self.tree / "lab-core/frostline-core"
        core.parent.mkdir()
        core.write_text(body)
        core.chmod(0o755)
        source = subprocess.run(
            ["bash", str(LAB_CORE), "source", str(self.tree)], capture_output=True, text=True, check=True
        ).stdout.strip()  # fmt: skip
        stamp = (
            f"source {source}\nbinary {hashlib.sha256(core.read_bytes()).hexdigest()}\n"
        )
        (core.parent / "frostline-core.stamp").write_text(stamp)

    def run_it(self, path: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": path,
            "FROSTLINE_STATE": str(self.tmp / "state"),
            "XDG_RUNTIME_DIR": str(self.private),
            "HOME": str(self.tmp / "home"),
        }
        return subprocess.run(
            [shutil.which("bash") or "bash", str(self.tree / "stack/tools/lab_down.sh")],
            env=env, capture_output=True, text=True, timeout=60, check=False, stdin=subprocess.DEVNULL,
        )  # fmt: skip

    def test_a_box_with_no_go_stops_with_the_shipped_core(self) -> None:
        # the tools the script and lab_core.sh need, and nothing else: no `go`
        ran = self.tmp / "ran"
        self.ship(f'#!/bin/sh\ntouch "{ran}"\necho \'{{"ok":true}}\'\n')
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        tools = (
            "bash",
            "sh",
            "dirname",
            "mktemp",
            "rm",
            "mkdir",
            "cp",
            "chmod",
            "sha256sum",
            "cut",
            "sed",
            "head",
            "find",
            "sort",
            "xargs",
            "touch",
        )
        for tool in tools:
            found = shutil.which(tool)
            self.assertIsNotNone(found, tool)
            (bin_dir / tool).symlink_to(found or "")
        self.assertIsNone(shutil.which("go", path=str(bin_dir)))
        done = self.run_it(str(bin_dir))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"ok": True})
        self.assertTrue(ran.exists())
        self.assertEqual(list(self.private.iterdir()), [])

    def test_a_core_without_stop_exits_2_with_no_object_and_the_script_passes_it_on(
        self,
    ) -> None:
        # an older frostline-core, which has no `stop` entry, answers usage on stderr and exits 2: the script says nothing more
        self.ship('#!/usr/bin/env bash\necho "unknown verb: stop" >&2\nexit 2\n')
        done = self.run_it(os.environ["PATH"])
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stdout, "")
        self.assertIn("unknown verb", done.stderr)
        self.assertEqual(list(self.private.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
