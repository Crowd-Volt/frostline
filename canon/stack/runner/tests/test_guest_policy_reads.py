"""The runner's watch loop reads two files the device can replace: the app's PID receipt (p/frames/client-pid.txt) and the
generation's log (run/stderr.log, for DisplayHost's retained-ruleset line). A link to a host file, a FIFO or a sparse file
at either name is not followed, never blocks and is read no further than its cap; a swapped frames folder yields at most a
PID the kernel then checks. The plain files still work.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_guest_policy_reads"""

import importlib.util
import os
import subprocess
import tempfile
import threading
import tracemalloc
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "guest_policy", ROOT / "runtime/arm-cpu-query/guest_policy.py"
)
assert spec is not None and spec.loader is not None
GP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(GP)

SPARSE = 64 << 20  # past both caps; pr_check counts sparse size in its scratch budget
RETAINED = b"linux-display guest-policy retained fd=%d\n"


def finishes(fn: Callable[[], Any], timeout: float = 5.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result): a reader that blocks on a FIFO never finishes"""
    box: dict[str, Any] = {}
    t = threading.Thread(target=lambda: box.__setitem__("r", fn()), daemon=True)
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


def release(fifo: Path) -> None:
    """a writer that opens and closes at once, so a reader that blocked on the FIFO gets end of file"""
    try:
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
    except OSError:
        pass


class GuestPolicyReads(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "demoapp-launch/r/20261213T000000Z-abcd"
        self.frames = self.run_dir / "p" / "frames"
        self.frames.mkdir(parents=True)
        self.receipt = self.frames / "client-pid.txt"
        self.log = self.run_dir / "stderr.log"
        self.host = base / "host"
        self.host.mkdir()
        # a generation leader (sh) with the app (sleep) below it
        self.leader = subprocess.Popen(
            ["sh", "-c", "sleep 30 & echo $!; wait"],
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(
            lambda: (
                os.killpg(self.leader.pid, 9),
                self.leader.wait(),
                self.close_leader(),
            )
        )
        self.app = int(self.leader.stdout.readline()) if self.leader.stdout else 0

    def close_leader(self) -> None:
        if self.leader.stdout:
            self.leader.stdout.close()

    def canary(self, name: str, body: bytes) -> Path:
        path = self.host / name
        path.write_bytes(body)
        return path

    def fifo(self, path: Path) -> None:
        os.mkfifo(path)
        self.addCleanup(release, path)

    def sparse(self, path: Path, body: bytes) -> None:
        with open(path, "wb") as f:
            f.write(body)
            f.truncate(SPARSE)

    def below(self) -> tuple[bool, Any]:
        return finishes(
            lambda: GP.app_below(self.run_dir, self.receipt, self.leader.pid)
        )

    def held(self) -> tuple[bool, Any]:
        return finishes(
            lambda: GP.display_policy_held(
                self.run_dir, self.log, 0, self.leader.pid, 0
            )
        )

    def test_a_receipt_linked_to_a_host_file_is_not_read(self) -> None:
        os.symlink(self.canary("pid", b"%d\n" % self.app), self.receipt)
        self.assertEqual(self.below(), (True, False))

    def test_a_fifo_receipt_does_not_block(self) -> None:
        self.fifo(self.receipt)
        self.assertEqual(
            self.below(), (True, False), "app_below blocked on a FIFO receipt"
        )

    def test_a_sparse_receipt_is_read_no_further_than_the_cap(self) -> None:
        self.sparse(self.receipt, b"%d\n" % self.app)
        used, (done, out) = peak(self.below)
        self.assertTrue(done)
        self.assertLess(used, 1 << 20)

    def test_a_swapped_frames_folder_yields_only_a_pid_the_kernel_checks(self) -> None:
        other = self.host / "frames"
        other.mkdir()
        os.mkfifo(other / "client-pid.txt")
        self.addCleanup(release, other / "client-pid.txt")
        os.rmdir(self.frames)
        os.symlink(other, self.frames)
        self.assertEqual(self.below(), (True, False))

    def test_a_swapped_frames_folder_is_not_followed(self) -> None:
        other = self.host / "frames"
        other.mkdir()
        (other / "client-pid.txt").write_bytes(b"%d\n" % self.app)
        os.rmdir(self.frames)
        os.symlink(other, self.frames)
        self.assertEqual(self.below(), (True, False))

    def test_a_receipt_outside_the_write_root_is_not_read(self) -> None:
        receipt = self.canary("client-pid.txt", b"%d\n" % self.app)
        self.assertEqual(
            finishes(lambda: GP.app_below(self.run_dir, receipt, self.leader.pid)),
            (True, False),
        )

    def test_a_plain_receipt_names_the_app(self) -> None:
        self.receipt.write_bytes(b"%d\n" % self.app)
        self.assertEqual(self.below(), (True, True))

    def test_a_log_linked_to_a_host_file_is_not_read(self) -> None:
        os.symlink(self.canary("log", RETAINED % 3), self.log)
        done, out = self.held()
        self.assertTrue(done)
        self.assertFalse(out["logged"])

    def test_a_fifo_log_does_not_block(self) -> None:
        self.fifo(self.log)
        done, out = self.held()
        self.assertTrue(done, "display_policy_held blocked on a FIFO log")
        self.assertFalse(out["logged"])

    def test_a_sparse_log_is_read_no_further_than_the_cap(self) -> None:
        self.sparse(self.log, RETAINED % 3)
        used, (done, out) = peak(self.held)
        self.assertTrue(done)
        self.assertTrue(out["logged"])
        self.assertLess(used, 32 << 20)  # the 16 MiB cap, never the 64 MiB file

    def test_a_descriptor_past_nine_digits_is_not_logged(self) -> None:
        self.log.write_bytes(
            b"linux-display guest-policy retained fd=" + b"7" * 5000 + b"\n"
        )
        done, out = self.held()
        self.assertTrue(done)
        self.assertIsInstance(out, dict, out)
        self.assertFalse(out["logged"])

    def test_a_plain_log_names_the_descriptor(self) -> None:
        self.log.write_bytes(b"frostline-relaunch generation=2\n" + RETAINED % 3)
        done, out = self.held()
        self.assertTrue(done)
        self.assertTrue(out["logged"])
        self.assertFalse(
            GP.display_policy_held(
                self.run_dir, self.log, self.log.stat().st_size, self.leader.pid, 0
            )["logged"]
        )


if __name__ == "__main__":
    unittest.main()
