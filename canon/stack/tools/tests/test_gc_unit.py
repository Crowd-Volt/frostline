"""The daily cleanup unit, as make_kit412.py writes it, run against temporary state folders."""

import ast
import os
import re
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


def gc_commands(state: Path) -> list[list[str]]:
    """every ExecStart, as install.sh writes it (@PREFIX@) and the account's manager reads it (%S); the repository's canon
    folder stands for the kit"""
    start = "ExecStart="
    return [
        shlex.split(
            row[len(start) :]
            .replace("@PREFIX@", str(BUILDER.parents[2]))
            .replace("%S", str(state.parent))
            .replace("/usr/local/bin/frostline", str(state.parent / "front"))
        )
        for row in unit_text().splitlines()
        if row.startswith(start)
    ]


class CleanupUnit(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "frostline"

    def item(self, rel: str, days: float) -> Path:
        path = self.state / rel
        path.mkdir(parents=True)
        (path / "record").write_text("x")
        then = time.time() - days * 86400
        os.utime(path / "record", (then, then))
        os.utime(path, (then, then))
        return path

    def front_calls(self) -> list[str]:
        log = self.state.parent / "front.log"
        return log.read_text().splitlines() if log.exists() else []

    def run_unit(self, front_exit: int = 0) -> "subprocess.CompletedProcess[str]":
        front = (
            self.state.parent / "front"
        )  # stands for the installed `frostline` command
        front.write_text(
            '#!/bin/sh\necho "$1 records-left=$(ls "$FROSTLINE_STATE/runs" 2>/dev/null | grep -c old)" >> "$0.log"\n'
            f"exit {front_exit}\n"
        )
        front.chmod(0o700)
        env = dict(os.environ, FROSTLINE_STATE=str(self.state))
        for command in gc_commands(self.state):  # a oneshot unit stops at a failed step
            done = subprocess.run(
                command, env=env, capture_output=True, text=True, timeout=60
            )
            if done.returncode:
                break
        return done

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
            self.item("launch/r/old", 9),
        ]
        kept = [
            self.item("dn-new", 0),
            self.item("runs/five-days", 5),
            self.item("runs/seven-and-a-half-days", 7.5),
            self.item("launch/r/five-days", 5),
            self.item("apps", 30),
        ]
        done = self.run_unit()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([p.name for p in gone if p.exists()], [])
        self.assertEqual([p.name for p in kept if not p.exists()], [])

    def test_a_pinned_record_stays_however_old(self) -> None:
        kept = []
        for folder in ("runs", "launch/r"):
            for marker in ("KEEP", "PINNED", ".pin"):
                path = self.item(f"{folder}/by-{marker.strip('.')}", 30)
                (path / marker).write_text("")
                then = time.time() - 30 * 86400
                os.utime(path / marker, (then, then))
                os.utime(path, (then, then))
                kept.append(path)
            kept.append(self.item(f"{folder}/listed", 30))
        (self.state / "gc-pins.json").write_text('["listed"]')
        gone = self.item("runs/plain", 30)
        done = self.run_unit()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([str(p) for p in kept if not p.exists()], [])
        self.assertFalse(gone.exists())

    def test_a_list_of_pins_that_cannot_be_read_keeps_every_record_and_fails_the_unit(
        self,
    ) -> None:
        old, other = self.item("runs/old", 30), self.item("dn-old", 3)
        (self.state / "gc-pins.json").write_text('["old"')
        done = self.run_unit()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"{self.state}/gc-pins.json names the runs to keep", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual((old.exists(), other.exists()), (True, False))
        self.assertEqual(self.front_calls(), ["_session-expire records-left=1"])

    def test_sessions_nobody_watches_end_after_the_records_and_cannot_fail_the_unit(
        self,
    ) -> None:
        self.item("runs/old", 9)
        done = self.run_unit(front_exit=1)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(self.front_calls(), ["_session-expire records-left=0"])

    def test_what_is_no_record_goes_by_its_own_age(self) -> None:
        gone: list[Path] = []
        kept: list[Path] = []
        for folder in ("runs", "launch/r"):
            for days, rows in ((9, gone), (5, kept)):
                hidden = self.item(f"{folder}/.stage-{days}", days)
                lock = self.state / folder / f"{days}.test.lock"
                lock.write_text("")
                link = self.state / folder / f"{days}.link"
                link.symlink_to(self.state / "apps")
                then = time.time() - days * 86400
                for path in (lock, link):
                    os.utime(path, (then, then), follow_symlinks=False)
                rows += [hidden, lock, link]
        target = self.item("apps", 30)
        done = self.run_unit()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([str(p) for p in gone if os.path.lexists(p)], [])
        self.assertEqual([str(p) for p in kept if not os.path.lexists(p)], [])
        self.assertTrue((target / "record").exists())

    @unittest.skipIf(os.geteuid() == 0, "root can delete from any folder")
    def test_a_prefix_it_cannot_delete_does_not_stop_the_records(self) -> None:
        locked = self.item("dn-stuck/locked", 3)
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        then = time.time() - 3 * 86400
        os.utime(locked.parent, (then, then))
        old = self.item("runs/old", 9)
        done = self.run_unit()
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(old.exists())
        self.assertEqual(len(self.front_calls()), 1)  # and the sessions still end

    @unittest.skipIf(os.geteuid() == 0, "root can delete from any folder")
    def test_an_item_it_cannot_delete_fails_the_unit_and_the_rest_is_still_cleaned(
        self,
    ) -> None:
        locked = self.item("runs/stuck/locked", 10)
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        then = time.time() - 10 * 86400
        os.utime(locked.parent, (then, then))
        launch = self.item("launch/r/old", 9)
        done = self.run_unit()
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(launch.exists())


class NoLineOfOursDeletesAtOnce(unittest.TestCase):
    def test_every_advice_lists_first(self) -> None:
        """`gc --yes` deletes at once. The advice of a refusal, of `status` and of `doctor` told people to type it before they had seen the
        list; the list itself ends with that command, and is the one place that does"""
        root = Path(__file__).resolve().parents[4]
        tools, go = root / "canon/stack/tools", root / "canon/go"
        ours = {
            tools / "frostline_commands/host_reads.py": 1,  # the list's own last line
            tools
            / "frostline_commands/specs.py": 1,  # an example in the command's own help
        }
        files = [
            *tools.glob("*.py"),
            *tools.glob("frostline_commands/*.py"),
            root / "canon/stack/kit/install.sh",
            *(
                p
                for p in go.rglob("*.go")
                if not p.name.endswith(("_test.go", "_gen.go"))
            ),
        ]
        self.assertGreater(len(files), 500)
        said = re.compile(r"""frostline gc [^"'`]*--yes""")
        found = {p: n for p in files if (n := len(said.findall(p.read_text())))}
        self.assertEqual(found, ours)


if __name__ == "__main__":
    unittest.main()
