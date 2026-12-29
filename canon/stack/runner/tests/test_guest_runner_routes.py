"""More runner reads and writes below the app's write roots, routed through the guarded helpers: the app-data record
p/.frostline-appdata.json (written by guest_write), a standby claim's wait on RUN/stderr.log (read on by guest_lines), the frame-step
pause loop's listing (guest_names), the idle loop's change check (lstat by the folder fd) and a claim's restore of the saved home
into its staged copy PREFIX/Users/.claim-home-* (by descriptor, with standby_prepare_home). A link, FIFO, hard link or swapped
folder the app left is never written through, followed or waited on; the plain case still works. Host-only; run.py from source."""

import contextlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/app-runner/run.py"
spec = importlib.util.spec_from_file_location("provider_runner_guest_routes", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CANARY = b"# canary: an account file outside the run\n"
RELAUNCHED = b"linux-display job-relaunch tag=lsd generation=1 pid=42 \n"


def finishes(fn: Callable[[], Any], timeout: float = 5.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result or the exception it raised)"""
    box: dict[str, Any] = {}

    def call() -> None:
        try:
            box["r"] = fn()
        except BaseException as e:  # returned, so the caller asserts on it
            box["r"] = e

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive(), box.get("r")


class GuestTree(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "launch/r/20261213T000000Z-abcd"
        self.prefix = self.run_dir / "p"
        (self.prefix / "frames").mkdir(parents=True)
        self.home = base / "home"
        self.home.mkdir()
        self.canary = self.home / "canary"
        self.canary.write_bytes(CANARY)

    def plant(self, what: str, path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        if what == "link":
            os.symlink(self.canary, path)
        elif what == "fifo":
            os.mkfifo(path)
        elif what == "hard link":
            os.link(self.canary, path)
        else:
            with open(path, "xb") as f:
                f.truncate(1 << 40)

    def swap_folder(self, folder: Path) -> Path:
        host = self.home / ("host-" + folder.name)
        os.rename(folder, host)
        os.symlink(host, folder)
        return host


class AppDataRecord(GuestTree):
    """app_data_restore's record PREFIX/.frostline-appdata.json, which run.sh's save reads"""

    def restore(self) -> tuple[bool, Any]:
        store = self.home / "store"
        store.mkdir(exist_ok=True)
        users = self.prefix / "Users/runner"
        return finishes(
            lambda: runner.app_data_restore(users, store, set(), self.prefix)
        )

    def test_a_plain_record_is_written(self) -> None:
        done, out = self.restore()
        self.assertTrue(done)
        self.assertEqual(
            json.loads((self.prefix / ".frostline-appdata.json").read_text()), out
        )

    def test_a_link_fifo_or_hard_link_at_the_record_is_replaced_not_written_through(
        self,
    ) -> None:
        record = self.prefix / ".frostline-appdata.json"
        for what in ("link", "fifo", "hard link"):
            with self.subTest(what=what):
                self.plant(what, record)
                done, out = self.restore()
                self.assertTrue(done)
                self.assertEqual(self.canary.read_bytes(), CANARY)
                self.assertFalse(record.is_symlink())
                self.assertEqual(os.stat(record).st_nlink, 1)
                self.assertEqual(json.loads(record.read_text()), out)

    def test_a_swapped_prefix_is_refused(self) -> None:
        host = self.swap_folder(self.prefix)
        done, out = self.restore()
        self.assertTrue(done)
        self.assertIsInstance(out, OSError)
        self.assertFalse((host / ".frostline-appdata.json").exists())


class StandbyJobsWait(GuestTree):
    """a standby claim's wait for the device host's relaunched home jobs, read on from RUN/stderr.log"""

    def setUp(self) -> None:
        super().setUp()
        self.log = self.run_dir / "stderr.log"
        self.log.write_bytes(b"before the exchange\n")

    def wait(self) -> tuple[bool, Any]:
        device = SimpleNamespace(pid=1, poll=lambda: None)
        identity = SimpleNamespace(why_refused=lambda pid, root: None)
        offset = len(b"before the exchange\n")
        return finishes(
            lambda: runner.standby_wait_home_jobs(
                device, identity, {7: "lsd"}, self.log, offset, timeout=0.5
            )
        )

    def test_a_relaunch_line_in_the_log_is_seen(self) -> None:
        with open(self.log, "ab") as f:
            f.write(RELAUNCHED)
        self.assertEqual(self.wait(), (True, [{"job": "lsd", "pid": 42}]))

    def test_a_job_that_waits_for_its_next_message_is_enough(self) -> None:
        # The words are the device host's own: a warm phone that rested over half a minute lost every claim of an app with saved
        # data when only the line of a new start counted.
        launcher = Path(runner.__file__).parents[1] / "arm-display/launcher.c"
        said = re.search(
            r'"(linux-display job-idle tag=%s .*\(next message launches it\))\\n"',
            launcher.read_text(),
        )
        assert said
        line = re.sub(r"%l?[dx]", "9", said[1].replace("%s", "lsd", 1))
        with open(self.log, "ab") as f:
            f.write(line.encode() + b"\n")
        self.assertEqual(self.wait(), (True, [{"job": "lsd", "pid": None}]))

    def test_the_jobs_names_being_back_is_enough(self) -> None:
        # The app is not held up for the start of the job's new process: its messages wait at the names that the device host holds.
        display = Path(runner.__file__).parents[1] / "arm-display/display.c"
        said = re.search(
            r'"(linux-display job-reclaim owner=%ld [^"]*)\\n"', display.read_text()
        )
        assert said
        line = re.sub(r"%l?[dx]", "9", said[1].replace("%ld", "7", 1))
        with open(self.log, "ab") as f:
            f.write(line.encode() + b"\n")
        self.assertEqual(self.wait(), (True, [{"job": "lsd", "pid": None}]))

    def test_another_jobs_names_are_not_enough(self) -> None:
        with open(self.log, "ab") as f:
            f.write(b"linux-display job-reclaim owner=77 returned=1 fresh=1\n")
            f.write(b"linux-display job-reclaim owner=%s returned=1\n" % (b"9" * 5000))
        done, out = self.wait()
        self.assertTrue(done)
        self.assertIsInstance(out, RuntimeError)

    def test_another_jobs_rest_is_not_enough(self) -> None:
        with open(self.log, "ab") as f:
            f.write(
                b"linux-display job-idle tag=geod idx=1 relaunches=1 status=9 "
                b"(next message launches it)\n"
            )
        done, out = self.wait()
        self.assertTrue(done)
        self.assertIsInstance(out, RuntimeError)

    def test_a_link_fifo_or_hard_link_at_the_log_is_not_read(self) -> None:
        self.canary.write_bytes(b"before the exchange\n" + RELAUNCHED)
        for what in ("link", "fifo", "hard link"):
            with self.subTest(what=what):
                self.plant(what, self.log)
                done, out = self.wait()
                self.assertTrue(done)
                self.assertIsInstance(out, RuntimeError)

    def test_a_flood_of_relaunch_lines_ends_at_the_deadline(self) -> None:
        with open(self.log, "ab") as f:
            f.write(
                b"".join(
                    b"linux-display job-relaunch tag=lsd generation=1 pid=%d \n"
                    % (100 + i)
                    for i in range(2000)
                )
            )

        def refuse(pid: int, root: int) -> str:
            time.sleep(0.005)  # a process tree walk per forged line
            return "not below this launch"

        device = SimpleNamespace(pid=1, poll=lambda: None)
        identity = SimpleNamespace(why_refused=refuse)
        offset = len(b"before the exchange\n")
        t0 = time.monotonic()
        done, out = finishes(
            lambda: runner.standby_wait_home_jobs(
                device, identity, {7: "lsd"}, self.log, offset, timeout=0.5
            ),
            20,
        )
        self.assertTrue(done)
        self.assertIsInstance(out, RuntimeError)
        self.assertLess(time.monotonic() - t0, 3)  # every line looked at: 10 s

    def test_a_sparse_log_is_read_a_bounded_amount_per_look(self) -> None:
        self.plant("sparse", self.log)
        t0 = time.monotonic()
        done, out = self.wait()
        self.assertTrue(done)
        self.assertIsInstance(out, RuntimeError)
        self.assertLess(time.monotonic() - t0, 10)


class FolderListings(GuestTree):
    def test_guest_names_lists_a_plain_folder_and_nothing_through_a_swapped_one(
        self,
    ) -> None:
        frames = self.prefix / "frames"
        (frames / "ui-x-1").write_bytes(b"a")
        self.assertEqual(runner.guest_names(self.run_dir, frames), ["ui-x-1"])
        self.swap_folder(frames)
        self.assertEqual(runner.guest_names(self.run_dir, frames), [])

    def test_guest_names_lists_no_more_than_its_cap(self) -> None:
        frames = self.prefix / "frames"
        for i in range(11):
            (frames / f"n-{i:02d}").write_bytes(b"")
        self.assertEqual(len(runner.guest_names(self.run_dir, frames, most=11)), 11)
        self.assertEqual(runner.guest_names(self.run_dir, frames, most=10), [])
        self.assertGreater(runner.GUEST_NAMES_MAX, 1025 + 256)  # uis-* and ui-* fit

    def test_the_idle_check_lstats_by_the_folder_fd(self) -> None:
        record: dict[str, Any] = {}
        _, changed, _, _ = runner.record_writer(
            record, SimpleNamespace(), self.run_dir, {}, lambda: self.prefix
        )
        log = self.run_dir / "stderr.log"
        log.write_bytes(b"a\n")
        changed()
        with open(log, "ab") as f:
            f.write(b"b\n")
        self.assertTrue(changed())  # the plain log's growth is seen
        self.plant("link", log)
        changed()
        self.canary.write_bytes(CANARY * 2)
        self.assertFalse(changed())  # the link is lstat'd, its target never stat'd
        host = self.swap_folder(self.prefix / "frames")
        changed()
        (host / "gl-shaders-1.json").write_bytes(b"{}")
        self.assertFalse(changed())  # a swapped frames folder is not listed

    def test_the_pause_loop_lists_frames_by_its_fd(self) -> None:
        self.assertNotIn(".glob('frostline-input-plan-", RUN_PY.read_text())


class StagedClaimRestore(GuestTree):
    """a standby claim's restore of the saved home into the staged copy PREFIX/Users/.claim-home-*, after the standby ran"""

    def setUp(self) -> None:
        super().setUp()
        self.users = self.prefix / "Users/runner"
        (self.users / "Library/Preferences").mkdir(parents=True)
        (self.users / "Documents").mkdir()
        (self.users / "Library/Preferences/seed.plist").write_bytes(b"seed")
        self.staged = self.prefix / "Users/.claim-home-x"
        shutil.copytree(self.users, self.staged, symlinks=True)
        saved = self.home / "store/home"
        (saved / "Documents").mkdir(parents=True)
        (saved / "Library/Preferences").mkdir(parents=True)
        (saved / "Documents/note.txt").write_bytes(b"saved note")
        (saved / "Library/Preferences/seed.plist").write_bytes(b"app changed")
        (saved / "Library/Preferences/app.plist").write_bytes(b"app prefs")
        os.symlink("Documents/note.txt", saved / "alias")

    def restore(self) -> tuple[bool, Any]:
        seeded = {"Library/Preferences/seed.plist"}
        return finishes(
            lambda: runner.app_data_restore(
                self.staged, self.home / "store", seeded, self.prefix, staged=True
            )
        )

    def test_a_plain_staged_restore_copies_the_saved_home(self) -> None:
        done, out = self.restore()
        self.assertTrue(done)
        self.assertEqual(out["restore"], "restored")
        self.assertEqual((out["files"], out["seed_kept"]), (2, 1))
        self.assertEqual(
            (self.staged / "Documents/note.txt").read_bytes(), b"saved note"
        )
        self.assertEqual(
            (self.staged / "Library/Preferences/app.plist").read_bytes(), b"app prefs"
        )
        self.assertEqual(
            (self.staged / "Library/Preferences/seed.plist").read_bytes(), b"seed"
        )
        self.assertEqual(os.readlink(self.staged / "alias"), "Documents/note.txt")
        self.assertFalse(
            (self.users / "Documents/note.txt").exists(), "the live home is not written"
        )

    def test_a_link_to_a_host_folder_or_file_at_a_staged_name_is_not_written_through(
        self,
    ) -> None:
        os.mkdir(self.home / "host-dir")
        for what, name, target in (
            ("folder", "Documents", self.home / "host-dir"),
            ("file", "Library/Preferences/app.plist", self.canary),
        ):
            with self.subTest(what=what):
                path = self.staged / name
                if path.is_dir():
                    shutil.rmtree(path)
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
                os.symlink(target, path)
                done, out = self.restore()
                self.assertTrue(done)
                self.assertEqual(out["restore"], "restored")
                self.assertEqual(self.canary.read_bytes(), CANARY)
                self.assertEqual(os.listdir(self.home / "host-dir"), [])
                self.assertTrue(path.is_symlink())

    def test_a_hard_link_or_fifo_at_a_staged_file_is_replaced_not_written_through(
        self,
    ) -> None:
        for what in ("hard link", "fifo"):
            with self.subTest(what=what):
                path = self.staged / "Library/Preferences/app.plist"
                self.plant(what, path)
                done, out = self.restore()
                self.assertTrue(done)
                self.assertEqual(self.canary.read_bytes(), CANARY)
                self.assertEqual(os.lstat(path).st_nlink, 1)
                self.assertEqual(path.read_bytes(), b"app prefs")

    def test_a_wrong_kind_of_entry_at_a_staged_name_is_a_skipped_restore(
        self,
    ) -> None:
        for name, make in (
            ("Documents/note.txt", os.mkdir),
            ("Library/Preferences", lambda p: p.write_bytes(b"a file")),
        ):
            with self.subTest(name=name):
                self.setUp()
                path = self.staged / name
                if path.is_dir():
                    shutil.rmtree(path)
                make(path)
                done, out = self.restore()
                self.assertTrue(done)
                self.assertEqual(out["restore"], "skipped", out)
                self.assertIn("Error", out["why"])

    def test_a_swapped_users_or_staged_folder_is_refused(self) -> None:
        for name in ("Users", "Users/.claim-home-x"):
            with self.subTest(name=name):
                self.setUp()
                host = self.swap_folder(self.prefix / name)
                done, out = self.restore()
                self.assertTrue(done)
                self.assertEqual(out["restore"], "skipped", out)
                self.assertEqual(
                    [p.name for p in host.rglob("note.txt")],
                    [],
                    "nothing is written in the host folder",
                )

    def test_prepare_home_refuses_a_link_at_its_folders(self) -> None:
        (self.home / "old.app").mkdir()
        caches = self.staged / "Library/Caches"
        os.symlink(self.home, caches)
        done, out = finishes(
            lambda: runner.standby_prepare_home(
                runner.guest_root(self.prefix), self.staged, "old.app", "new.app"
            )
        )
        self.assertTrue(done)
        self.assertEqual(
            [r["path"] for r in out],
            ["Library/Caches/new.app"],
            "the folder the link stopped is returned as refused",
        )
        self.assertTrue(
            (self.home / "old.app").is_dir(), "a host folder is not removed"
        )
        self.assertFalse(
            (self.home / "new.app").exists(), "nothing is made in a host folder"
        )
        os.unlink(caches)
        done, out = finishes(
            lambda: runner.standby_prepare_home(
                runner.guest_root(self.prefix), self.staged, "old.app", "new.app"
            )
        )
        self.assertEqual((done, out), (True, []))
        self.assertTrue((caches / "new.app").is_dir())


if __name__ == "__main__":
    unittest.main()
