"""The daily cleanup unit, as make_kit412.py writes it, run against temporary state folders."""

import ast
import os
import shlex
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[2] / "kit" / "make_kit412.py"
UNIT = "install/systemd/frostline-gc.service"


def unit_text() -> str:
    for node in ast.walk(ast.parse(BUILDER.read_text())):
        if not (isinstance(node, ast.Call) and node.args):
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and first.value == UNIT):
            continue
        for keyword in node.keywords:
            if keyword.arg == "text" and isinstance(keyword.value, ast.Constant):
                return str(keyword.value.value)
    raise AssertionError("make_kit412.py no longer writes " + UNIT)


def gc_command() -> list[str]:
    start = "ExecStart="
    line = next(row for row in unit_text().splitlines() if row.startswith(start))
    return shlex.split(line[len(start) :])


class CleanupUnit(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "frostline"

    def item(self, rel: str, days: int) -> Path:
        path = self.state / rel
        path.mkdir(parents=True)
        (path / "record").write_text("x")
        then = time.time() - days * 86400
        os.utime(path, (then, then))
        return path

    def run_unit(self) -> "subprocess.CompletedProcess[str]":
        env = dict(os.environ, FROSTLINE_STATE=str(self.state))
        return subprocess.run(
            gc_command(), env=env, capture_output=True, text=True, timeout=60
        )

    def test_an_account_with_no_state_is_not_a_failure(self) -> None:
        done = self.run_unit()
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_state_without_the_launch_folder_still_cleans_what_is_there(self) -> None:
        old_run, new_run = self.item("runs/old", 10), self.item("runs/new", 1)
        done = self.run_unit()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual((old_run.exists(), new_run.exists()), (False, True))

    def test_each_folder_keeps_its_own_age(self) -> None:
        gone = [
            self.item("dn-old", 3),
            self.item("runs/old", 9),
            self.item("demoapp-launch/r/old", 9),
        ]
        kept = [
            self.item("dn-new", 0),
            self.item("runs/five-days", 5),
            self.item("demoapp-launch/r/five-days", 5),
            self.item("apps", 30),
        ]
        done = self.run_unit()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([p.name for p in gone if p.exists()], [])
        self.assertEqual([p.name for p in kept if not p.exists()], [])

    @unittest.skipIf(os.geteuid() == 0, "root can delete from any folder")
    def test_an_item_it_cannot_delete_fails_the_unit_and_the_rest_is_still_cleaned(
        self,
    ) -> None:
        locked = self.item("runs/stuck/locked", 0)
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        then = time.time() - 10 * 86400
        os.utime(locked.parent, (then, then))
        launch = self.item("demoapp-launch/r/old", 9)
        done = self.run_unit()
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(launch.exists())


if __name__ == "__main__":
    unittest.main()
