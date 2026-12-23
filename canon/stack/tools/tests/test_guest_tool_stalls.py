"""Host readers and lockers of names below a device's write root: the hosted text channel's replies and announcements
(frostline_core), the display's present record and the app's log (frostline_stats), and the exec lock files below the
prefix (frostline_exec). The device can plant a link to a host file, a FIFO or a sparse file at each name, swap a folder
above it for a link, and hold a lock on any file it can name. Each case plants one and checks that no host byte comes
back, that the call returns within a few seconds and that its memory stays bounded; the plain file still works.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_guest_tool_stalls"""

import fcntl
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import GIVE_AWAY_SKIP, can_give_away, give_away, scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-toolstalls-"))
import frostline_core as F  # noqa: E402
import frostline_exec as E  # noqa: E402
import frostline_stats as ST  # noqa: E402

SPARSE = (
    64 << 20
)  # well past every cap here; pr_check counts sparse size in its scratch budget
CANARY = "CANARY-HOST-ONLY"
PRESENT = struct.pack("<IIQQ", 0x52504C46, 1, 2, 777)
COMPOSED = struct.pack("<IIQQQ", 0x4F434C46, 1, 2, 555, 0)
HOSTED_MAX = 8  # hosted processes one tree read asks at most
STATS_LINE = b"FLIndiumMetal: framestats mode=linear frames=30 interval_ms p50=16.7 p90=17.0 mean=16.7 fps=60.0\n"


def finishes(fn: Callable[[], Any], timeout: float = 5.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result or the exception it raised): a reader that blocks on a FIFO never finishes"""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["r"] = fn()
        except BaseException as error:  # the caller asserts on it
            box["r"] = error

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return (not t.is_alive()), box.get("r")


def peak(fn: Callable[[], Any]) -> tuple[int, Any]:
    """(peak bytes Python allocated while FN ran, its result)"""
    tracemalloc.start()
    try:
        out = fn()
        return tracemalloc.get_traced_memory()[1], out
    finally:
        tracemalloc.stop()


class DeviceRoot(unittest.TestCase):
    """a device write root (dn-<hex8>/p/frames, dn-<hex8>/run) and a host folder outside it holding canary files"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "dn-0123abcd"
        self.frames = self.root / "p" / "frames"
        self.frames.mkdir(parents=True)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.host = self.base / "host"
        self.host.mkdir()

    def plant(self, path: Path, kind: str, body: bytes) -> None:
        """KIND at PATH: a link to a host file holding BODY, a FIFO, a sparse file that starts with BODY, or BODY itself"""
        if kind == "link":
            canary = self.host / ("canary-" + path.name)
            canary.write_bytes(body)
            os.symlink(canary, path)
        elif kind == "fifo":
            os.mkfifo(path)
            self.addCleanup(self.release, path)
        elif kind == "sparse":
            with open(path, "wb") as f:
                f.write(body)
                f.truncate(SPARSE)
        else:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(body)
            os.replace(tmp, path)

    @staticmethod
    def release(fifo: Path) -> None:
        """a writer that opens and closes at once, so a reader that blocked on the FIFO gets end of file"""
        try:
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass

    def swap_frames(self, names: dict[str, bytes]) -> None:
        """p/frames replaced by a link to a host folder holding NAMES"""
        other = self.host / "frames"
        other.mkdir()
        for name, body in names.items():
            (other / name).write_bytes(body)
        os.rmdir(self.frames)
        os.symlink(other, self.frames)


class HostedReply(DeviceRoot):
    """hosted_cmd reads the hosted process's reply file the device writes"""

    PID = 4242

    def ask(self, kind: str, body: bytes) -> tuple[bool, Any]:
        cmd = self.frames / f"frostline-hosted-{self.PID}-text-cmd-1.txt"
        result = self.frames / f"frostline-hosted-{self.PID}-text-result-1.json"

        def answer() -> None:
            until = time.monotonic() + 3
            while not cmd.exists() and time.monotonic() < until:
                time.sleep(0.005)
            self.plant(result, kind, body)

        threading.Thread(target=answer, daemon=True).start()
        return finishes(
            lambda: F.hosted_cmd(
                {"frames": str(self.frames)}, self.PID, "tree", timeout=1.0
            )
        )

    def test_a_link_to_a_host_file_is_no_reply(self) -> None:
        done, out = self.ask(
            "link", json.dumps({"status": "ok", "nodes": [{"l": CANARY}]}).encode()
        )
        self.assertTrue(done)
        self.assertIsNone(out)

    def test_a_fifo_does_not_block(self) -> None:
        done, out = self.ask("fifo", b"")
        self.assertTrue(done, "hosted_cmd blocked on a FIFO reply")
        self.assertIsNone(out)

    def test_a_sparse_reply_is_read_no_further_than_the_cap(self) -> None:
        used, (done, out) = peak(lambda: self.ask("sparse", b'{"status": "ok"}'))
        self.assertTrue(done)
        self.assertIsNone(out)
        self.assertLess(used, 16 << 20)

    def test_a_deeply_nested_reply_is_no_reply(self) -> None:
        done, out = self.ask("plain", b"[" * 200000)
        self.assertTrue(done)
        self.assertIsNone(out)

    def test_a_plain_reply_is_returned(self) -> None:
        done, out = self.ask("plain", b'{"status": "ok", "nodes": [{"l": "Done"}]}')
        self.assertTrue(done)
        self.assertEqual(out, {"status": "ok", "nodes": [{"l": "Done"}]})


class HostedAnnouncement(DeviceRoot):
    """hosted_trees names each hosted process from its announcement file (frostline-hosted-PID.ready)"""

    def trees(self) -> tuple[bool, Any]:
        reply = {"status": "ok", "nodes": [{"i": 0, "l": "x"}]}
        with mock.patch.object(F, "hosted_cmd", lambda *a, **k: reply):
            return finishes(lambda: F.hosted_trees(self.session))

    @property
    def session(self) -> dict[str, Any]:
        """a session whose runner is this test's parent: the test process is in its launch"""
        return {"frames": str(self.frames), "runsh_pid": os.getppid()}

    @property
    def ready(self) -> Path:
        return self.frames / f"frostline-hosted-{os.getpid()}.ready"

    def test_a_link_to_a_host_file_names_no_process(self) -> None:
        self.plant(self.ready, "link", f"/host/{CANARY}\n".encode())
        done, out = self.trees()
        self.assertTrue(done)
        self.assertEqual(out, [])

    def test_a_fifo_does_not_block(self) -> None:
        self.plant(self.ready, "fifo", b"")
        done, out = self.trees()
        self.assertTrue(done, "hosted_trees blocked on a FIFO announcement")
        self.assertEqual(out, [])

    def test_a_sparse_announcement_is_read_no_further_than_the_cap(self) -> None:
        self.plant(self.ready, "sparse", b"/x/Big")
        used, (done, out) = peak(self.trees)
        self.assertTrue(done)
        self.assertLess(used, 4 << 20)
        self.assertLessEqual(len(out[0]["process"]), 4096)

    def test_a_swapped_frames_folder_names_no_process(self) -> None:
        self.swap_frames({self.ready.name: f"/host/{CANARY}\n".encode()})
        done, out = self.trees()
        self.assertTrue(done)
        self.assertEqual(out, [])

    def test_a_plain_announcement_names_its_process(self) -> None:
        self.plant(self.ready, "plain", b"/x/ShareSheet\n")
        done, out = self.trees()
        self.assertTrue(done)
        self.assertEqual([t["process"] for t in out], ["ShareSheet"])

    def test_a_process_that_gives_no_tree_is_said(self) -> None:
        """what it shows may be on the screen; one that shows nothing, or that ended meanwhile, says nothing"""
        unread = "part of the app was not read: ShareSheet answered too slowly"
        no_time = (
            "part of the app was not read: there was no time for all of it in one look"
        )
        for reply, ended, want in (
            (None, False, [unread]),
            ({"status": "busy"}, False, [unread]),
            ({"status": "ok", "nodes": []}, False, []),
            ({"status": "ok", "nodes": [], "ax_budget_hit": True}, False, [no_time]),
            (None, True, []),
        ):
            with self.subTest(reply=reply, ended=ended):
                self.plant(self.ready, "plain", b"/x/ShareSheet\n")
                # it is in the launch when it is asked, and after that unless it ended
                launch = mock.Mock(side_effect=[True, not ended])
                with (
                    mock.patch.object(F, "hosted_cmd", mock.Mock(return_value=reply)),
                    mock.patch("frostline_runs.below_session", launch),
                ):
                    done, out = finishes(lambda: F.hosted_trees(self.session))
                self.assertTrue(done)
                self.assertEqual([t.get("unread") for t in out], want)
                self.assertEqual([t["nodes"] for t in out], [[] for _ in want])

    def test_the_app_tree_says_what_a_process_did_not_answer(self) -> None:
        silent = {"pid": 7, "process": "ShareSheet", "nodes": [], "unread": "not read"}
        app = {"status": "ok", "nodes": [{"i": 0, "p": -1, "label": "Home"}]}
        with (
            mock.patch.object(F, "text_cmd", lambda *a, **k: dict(app)),
            mock.patch.object(F, "hosted_trees", lambda *a, **k: [silent]),
            mock.patch.object(F, "system_alert", lambda *a: None),
        ):
            tree = F.get_tree(self.session)
        self.assertEqual(F.H.unread(tree), "not read")
        self.assertNotIn("hosted", tree)

    def test_a_tree_command_says_how_long_its_reader_waits(self) -> None:
        self.assertEqual(F.say_wait("tree", "", 10), "wait=10000")
        self.assertEqual(F.say_wait("tree", "all hit", 4.0), "all hit wait=4000")
        self.assertEqual(F.say_wait("hitnodes", "1,2", 4.0), "1,2")
        self.assertEqual(
            F.say_wait("tree", "noax", 4.0, time.monotonic() - 1), "noax wait=1"
        )
        said = F.say_wait("tree", "noax", 60, time.monotonic() + 5)
        self.assertLessEqual(int(said.removeprefix("noax wait=")), 5000)

    def test_the_app_and_a_hosted_process_are_told_the_wait(self) -> None:
        s, sent = {**self.session, "id": "stalls"}, list[str]()
        with (
            mock.patch.object(
                F.OA, "write_beneath", lambda _r, _p, body: sent.append(body.decode())
            ),
            mock.patch.object(F, "_control_receipt", lambda *a: {"status": "ok"}),
        ):
            F.text_cmd(s, "tree", "all", 5, pinned_frames=self.frames)
            F.hosted_cmd(s, os.getpid(), "tree", "all", 3)
        self.assertEqual(sent, ["tree\nall wait=5000", "tree\nall wait=3000"])

    def test_a_process_that_answers_does_not_hide_one_that_did_not(self) -> None:
        node = {"i": 0, "p": -1, "label": "Send", "c": [1, 1], "f": [0, 0, 2, 2]}
        silent = {"pid": 7, "process": "ShareSheet", "nodes": [], "unread": "not read"}
        rest = {"pid": 8, "process": "Alert", "nodes": [node], "ax_rest": True}
        whole = {"pid": 9, "process": "Keyboard", "nodes": [node]}
        app = {"status": "ok", "nodes": [{"i": 0, "p": -1, "label": "Home"}]}
        with (
            mock.patch.object(F, "text_cmd", lambda *a, **k: dict(app)),
            mock.patch.object(F, "hosted_trees", lambda *a, **k: [silent, rest, whole]),
            mock.patch.object(F, "place_hosted", lambda *a, **k: None),
            mock.patch.object(F, "hosted_occlusion", lambda *a, **k: None),
            mock.patch.object(F, "system_alert", lambda *a: None),
        ):
            tree = F.get_tree(self.session)
        self.assertEqual(tree["hosted_unread"], "not read")
        self.assertTrue(F.is_rest(tree))
        self.assertEqual([h["pid"] for h in tree["hosted"]], [8, 9])

    def test_typing_does_not_take_a_silent_process_for_empty_fields(self) -> None:
        silent = {"pid": 7, "process": "ShareSheet", "nodes": [], "unread": "not read"}
        with (
            mock.patch.object(F, "TYPE_SETTLE", True),
            mock.patch.object(F, "hosted_trees", lambda *a, **k: [silent]),
        ):
            self.assertIsNone(F.field_values(self.session, only_pid=7))

    def test_only_a_bounded_number_of_launch_processes_is_asked_at_once(self) -> None:
        kids = [subprocess.Popen(["sleep", "30"]) for _ in range(HOSTED_MAX + 4)]
        for kid in kids:
            self.addCleanup(kid.wait)
            self.addCleanup(kid.kill)
        pid_max = int(Path("/proc/sys/kernel/pid_max").read_text())
        dead = [pid_max + i for i in range(24)]
        # live, but not in the launch (EPERM, or not below the runner)
        foreign = [1, os.getppid()]
        ours = [os.getpid()] + [kid.pid for kid in kids]
        for pid in dead + foreign + ours:
            ready = self.frames / f"frostline-hosted-{pid}.ready"
            self.plant(ready, "plain", b"/x/Sheet%d\n" % pid)
        asked: list[int] = []
        now, most = [0], [0]
        lock = threading.Lock()

        def reply(
            _s: dict[str, Any], pid: int, *_a: object, **_k: object
        ) -> dict[str, Any]:
            with lock:
                asked.append(pid)
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(0.3)  # a process that answers at the end of its wait
            with lock:
                now[0] -= 1
            return {"status": "ok", "nodes": [{"i": 0, "l": "x"}]}

        with mock.patch.object(F, "hosted_cmd", reply):
            started = time.monotonic()
            done, out = finishes(lambda: F.hosted_trees(self.session))
            took = time.monotonic() - started
        self.assertTrue(done)
        self.assertLess(took, 1.5, "every announcement was asked in turn")
        self.assertLessEqual(most[0], HOSTED_MAX)
        # all of them: what a process shows that is not asked would be missing without a word
        self.assertEqual(sorted(asked), sorted(ours))
        self.assertEqual(len(out), len(asked))


class PresentRecord(DeviceRoot):
    """frame stats reads the display's present record (frames/display.present)"""

    BODY = PRESENT + b"\0" * (64 - len(PRESENT)) + COMPOSED

    @property
    def present(self) -> Path:
        return self.frames / "display.present"

    def test_a_link_to_a_host_record_is_no_record(self) -> None:
        self.plant(self.present, "link", self.BODY)
        self.assertEqual(
            finishes(
                lambda: (ST.read_present(self.present), ST.read_composed(self.present))
            ),
            (True, (None, None)),
        )

    def test_a_fifo_does_not_block(self) -> None:
        self.plant(self.present, "fifo", b"")
        done, out = finishes(
            lambda: (ST.read_present(self.present), ST.read_composed(self.present))
        )
        self.assertTrue(done, "frame stats blocked on a FIFO present record")
        self.assertEqual(out, (None, None))

    def test_a_sparse_record_is_read_no_further_than_the_record(self) -> None:
        self.plant(self.present, "sparse", self.BODY)
        used, (done, out) = peak(
            lambda: finishes(lambda: ST.read_present(self.present))
        )
        self.assertEqual((done, out), (True, 777))
        self.assertLess(used, 1 << 20)

    def test_a_swapped_frames_folder_is_no_record(self) -> None:
        self.swap_frames({"display.present": self.BODY})
        self.assertEqual(finishes(lambda: ST.read_present(self.present)), (True, None))

    def test_a_plain_record_is_read(self) -> None:
        self.plant(self.present, "plain", self.BODY)
        self.assertEqual(
            (ST.read_present(self.present), ST.read_composed(self.present)), (777, 555)
        )


class AppLog(DeviceRoot):
    """frame stats reads the Metal layer's statistics lines from the app's log (run/stderr.log)"""

    @property
    def log(self) -> Path:
        return self.run_dir / "stderr.log"

    def test_a_link_to_a_host_log_is_no_log(self) -> None:
        self.plant(self.log, "link", STATS_LINE * 4)
        done, out = finishes(lambda: ST.framestats(self.log, 0))
        self.assertTrue(done)
        self.assertEqual((out["fps"], out["lines"], out["log"]), (None, 0, False))

    def test_a_fifo_does_not_block(self) -> None:
        self.plant(self.log, "fifo", b"")
        done, out = finishes(lambda: ST.framestats(self.log, 0))
        self.assertTrue(done, "frame stats blocked on a FIFO log")
        self.assertFalse(out["log"])

    def test_a_sparse_log_is_read_no_further_than_the_cap(self) -> None:
        self.plant(self.log, "sparse", STATS_LINE)
        used, (done, out) = peak(lambda: finishes(lambda: ST.framestats(self.log, 0)))
        self.assertTrue(done)
        self.assertEqual(out["lines"], 1)
        self.assertLess(used, ST.LOG_CAP + (4 << 20))

    def test_a_swapped_run_folder_is_no_log(self) -> None:
        other = self.host / "run"
        other.mkdir()
        (other / "stderr.log").write_bytes(STATS_LINE * 4)
        os.rmdir(self.run_dir)
        os.symlink(other, self.run_dir)
        done, out = finishes(lambda: ST.framestats(self.log, 0))
        self.assertTrue(done)
        self.assertFalse(out["log"])

    def test_a_plain_log_gives_the_window_and_the_bytes_before_it(self) -> None:
        self.plant(self.log, "plain", b"boot\n" + STATS_LINE * 2)
        win = ST.framestats(self.log, 0)
        self.assertEqual((win["fps"], win["lines"], win["frames"]), (59.9, 2, 60))
        self.assertEqual(ST.framestats(self.log, 0, 5)["lines"], 0)
        self.assertEqual(ST.framestats(self.log, 5, 5 + len(STATS_LINE))["lines"], 1)


HOLDER = r"""
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDONLY)
fcntl.flock(fd, fcntl.LOCK_EX)
print('held', flush=True)
time.sleep(60)
"""


class ExecLocks(unittest.TestCase):
    """--map and --same-path take lock files below the prefix (p/.frostline-exec), which the device can name"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "launch/r/20261213T000000Z-abcd" / "p"
        self.prefix.mkdir(parents=True)
        self.lockdir = self.prefix / ".frostline-exec"
        self.lockdir.mkdir(mode=0o700)
        self.host = base / "products"
        self.host.mkdir()
        self.canary = base / "canary"
        self.canary.write_text(CANARY)
        patch = mock.patch.object(E, "LOCK_WAIT_S", 0.5, create=True)
        patch.start()
        self.addCleanup(patch.stop)

    def maps(self) -> "E.Maps":
        return E.Maps(self.prefix, [self.host])

    def hold(self, name: str) -> None:
        """another process holds LOCK_EX on the lock file NAME (it opens it read-only, as the device can)"""
        lock = self.lockdir / name
        lock.touch()
        proc = subprocess.Popen(
            [sys.executable, "-c", HOLDER, str(lock)], stdout=subprocess.PIPE, text=True
        )
        self.release_holder = lambda: (
            proc.kill(),
            proc.wait(),
            proc.stdout and proc.stdout.close(),
        )
        self.addCleanup(self.release_holder)
        self.assertEqual(proc.stdout.readline().strip() if proc.stdout else "", "held")

    def refused(self, taking: "E.Maps | E.SamePaths", pattern: str) -> None:
        began = time.monotonic()
        done, out = finishes(taking.__enter__)
        self.assertTrue(done, "took a lock the device holds without a bound")
        self.assertIsInstance(out, E.ExecError)
        self.assertRegex(str(out), pattern)
        self.assertLess(time.monotonic() - began, 4)

    def test_a_held_mutex_is_refused_within_the_bound(self) -> None:
        self.hold("maps.lock")
        for taking in (
            self.maps(),
            E.SamePaths(self.prefix, [f"{self.host}=/Users/runner/src"]),
        ):
            with self.subTest(type(taking).__name__):
                self.refused(taking, "held for")

    def test_a_held_link_lock_is_refused_within_the_bound(self) -> None:
        guest = self.maps().items[0][1]
        self.hold(guest[1:] + ".lock")
        self.refused(self.maps(), "held for")

    def test_a_held_same_path_lock_is_refused_within_the_bound(self) -> None:
        same = E.SamePaths(self.prefix, [f"{self.host}=/Users/runner/src"])
        self.hold(same._key("/Users/runner/src") + ".lock")
        self.refused(same, "held for")

    def test_a_fifo_at_the_mutex_is_refused(self) -> None:
        os.mkfifo(self.lockdir / "maps.lock")
        self.refused(self.maps(), "EINVAL")

    def test_a_link_at_the_mutex_is_refused(self) -> None:
        os.symlink(self.canary, self.lockdir / "maps.lock")
        self.refused(self.maps(), "ELOOP")
        self.assertEqual(self.canary.read_text(), CANARY)

    def test_a_hard_link_at_the_mutex_is_refused(self) -> None:
        other = self.prefix / "elsewhere"
        other.write_text(CANARY)
        os.link(other, self.lockdir / "maps.lock")
        self.refused(self.maps(), "EINVAL")

    @unittest.skipUnless(can_give_away(), GIVE_AWAY_SKIP)
    def test_a_mutex_of_another_owner_is_refused(self) -> None:
        lock = self.lockdir / "maps.lock"
        # writable by this user, so the open succeeds and the owner is what refuses it
        lock.touch()
        lock.chmod(0o666)
        give_away(lock)
        self.refused(self.maps(), "EINVAL")

    def swapping(self, times: int) -> Callable[..., None]:
        """_flock that, the first TIMES calls, first moves the lock file aside and leaves a new file at its name"""
        real, calls = E._flock, [0]

        def swap(fd: int, op: int, path: Path | str) -> None:
            if calls[0] < times:
                calls[0] += 1
                os.rename(path, f"{path}.old{calls[0]}")
                Path(path).touch()
            real(fd, op, path)

        return swap

    def test_a_mutex_swapped_while_locked_is_taken_again(self) -> None:
        lock = self.lockdir / "maps.lock"
        with mock.patch.object(E, "_flock", self.swapping(1)):
            fd = E._lock_open(self.prefix, lock, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        st, now = os.fstat(fd), os.stat(lock)
        self.assertEqual((st.st_dev, st.st_ino), (now.st_dev, now.st_ino))

    def test_a_mutex_swapped_every_time_is_refused(self) -> None:
        with mock.patch.object(E, "_flock", self.swapping(100)):
            self.refused(self.maps(), "replaced while it was locked")

    def test_a_mutex_held_at_exit_keeps_the_result(self) -> None:
        maps = self.maps()
        link = self.prefix / maps.items[0][1][1:]
        said: list[str] = []
        with mock.patch.object(E, "say", lambda msg, *_a: said.append(msg)):
            done, out = finishes(lambda: self.held_at_exit(maps))
        self.assertTrue(done)
        self.assertEqual(out, "the result")
        self.assertRegex(" ".join(said), "left 1 link")
        self.assertTrue(os.path.islink(link))
        self.release_holder()
        other = self.host.parent / "other-products"
        other.mkdir()
        with E.Maps(self.prefix, [other]) as later:
            self.assertEqual(later.swept, [maps.items[0][1]])
        self.assertFalse(os.path.lexists(link))

    def held_at_exit(self, maps: "E.Maps") -> str:
        with maps:
            self.hold("maps.lock")
            return "the result"

    def test_a_plain_map_is_taken_and_given_back(self) -> None:
        maps = self.maps()
        link = self.prefix / maps.items[0][1][1:]
        with maps:
            self.assertEqual(os.readlink(link), E.SYSTEM_ROOT + str(self.host))
        self.assertFalse(os.path.lexists(link))


if __name__ == "__main__":
    unittest.main()
