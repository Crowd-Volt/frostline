"""The app writes its stderr.log and its frame logs as it likes: a sparse, flooded or still-growing file must not make the
monitor or the frame-log follower read (or hold) it by its size."""

import ast
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, BinaryIO
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_framelogs as FL  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

PASS_MAX, LINE_MAX = 8 << 20, 64 << 10  # monitor.py STDERR_PASS_MAX, LINE_MAX
REPLY = b"bootstrap-reply service=com.apple.example ok\n"


def monitor_drain(stderr: BinaryIO) -> dict[str, Any]:
    """monitor.py's drain_stderr (it runs at import, so only the function and its bounds are loaded), reading `stderr`."""
    tree = ast.parse((TOOLS / "monitor.py").read_text())
    keep: list[ast.stmt] = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef)
        and n.name == "drain_stderr"
        or isinstance(n, ast.Assign)
        and any(
            isinstance(t, ast.Tuple)
            and any(getattr(e, "id", "") == "STDERR_PASS_MAX" for e in t.elts)
            for t in n.targets
        )
    ]
    rows: list[dict[str, Any]] = []
    ns: dict[str, Any] = {
        "stderr": stderr,
        "stderr_offset": 0,
        "pending": b"",
        "count_pending": b"",
        "diag_total": 0,
        "reply_total": 0,
        "eval_at": None,
        "MARKERS": {},
        "MS_RX": re.compile(rb"frostline-milestone name=([a-z-]+)[ \n]"),
        "markers_seen": set(),
        "UI_MARKER": "evaluateJavaScript",
        "emit": lambda **kw: rows.append(kw),
        "time": __import__("time"),
        "rows": rows,
    }
    exec(compile(ast.Module(body=keep, type_ignores=[]), "monitor.py", "exec"), ns)  # noqa: S102 - the repo's own source
    return ns


class StderrDrain(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "stderr.log"

    def test_one_pass_reads_a_bounded_part_and_keeps_a_bounded_unended_line(
        self,
    ) -> None:
        with open(self.path, "wb") as f:
            f.truncate(64 << 20)  # sparse: 64 MiB of zero bytes, no newline
        with open(self.path, "rb") as f:
            ns = monitor_drain(f)
            ns["drain_stderr"]()
            self.assertEqual(ns["stderr_offset"], PASS_MAX)
            self.assertLessEqual(len(ns["count_pending"]), LINE_MAX)
            self.assertLessEqual(len(ns["pending"]), 4096)

    def test_the_passes_read_it_all_and_count_the_last_line(self) -> None:
        with open(self.path, "wb") as f:
            f.write(REPLY)
            f.truncate(20 << 20)
            f.seek(0, os.SEEK_END)
            f.write(b"\n" + REPLY)
        size = self.path.stat().st_size
        with open(self.path, "rb") as f:
            ns = monitor_drain(f)
            offsets = []
            while ns["drain_stderr"]():
                offsets.append(ns["stderr_offset"])
            self.assertEqual(ns["stderr_offset"], size)
            self.assertEqual(ns["reply_total"], 2)
            self.assertTrue(
                all(
                    b - a <= PASS_MAX
                    for a, b in zip([0, *offsets[:-1]], offsets, strict=True)
                ),
                offsets,
            )

    def test_the_final_read_is_a_bounded_loop_of_passes(self) -> None:
        tree = ast.parse((TOOLS / "monitor.py").read_text())
        finals = [
            n
            for n in tree.body
            if isinstance(n, ast.For)
            and any(
                isinstance(c, ast.Call) and getattr(c.func, "id", "") == "drain_stderr"
                for c in ast.walk(n)
            )
        ]
        self.assertEqual(len(finals), 1, "the read after the loop ends")
        self.assertEqual(ast.unparse(finals[0].iter), "range(FINAL_PASSES)")


class FrameLogFollow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.frames = Path(self.tmp.name) / "dn-1/p/frames"
        self.frames.mkdir(parents=True)
        self.out = Path(self.tmp.name) / "runs/r1/frames-logs"

    def counted(self) -> tuple[list[int], Any, Any]:
        got = [0]
        real_read, real_pread = os.read, os.pread

        def read(fd: int, n: int) -> bytes:
            b = real_read(fd, n)
            got[0] += len(b)
            return b

        def pread(fd: int, n: int, off: int) -> bytes:
            b = real_pread(fd, n, off)
            got[0] += len(b)
            return b

        return (
            got,
            mock.patch.object(os, "read", read),
            mock.patch.object(os, "pread", pread),
        )

    def test_a_far_larger_file_is_not_read_through(self) -> None:
        drop = b"the newest line\n"
        with open(self.frames / "app.stderr", "wb") as f:
            f.truncate(256 << 20)  # sparse
            f.seek(0, os.SEEK_END)
            f.write(drop)
        size = (self.frames / "app.stderr").stat().st_size
        got, r, p = self.counted()
        fl = FL.FrameLogs(self.frames, self.out, file_cap=2000, total_cap=1 << 20)
        with r, p:
            fl.finish()
        self.assertLessEqual(
            got[0], 2 * FL.CHUNK, "read only the head and the tail it keeps"
        )
        self.assertTrue((self.out / "app.stderr.tail").read_bytes().endswith(drop))
        rec = fl.files["app.stderr"]
        self.assertEqual(
            (rec["seen"], rec["pos"], rec["truncated"]), (size, size, True)
        )

    def test_a_growing_file_is_read_to_its_size_at_open(self) -> None:
        path = self.frames / "app.stderr"
        path.write_bytes(b"x" * 5000)
        fl = FL.FrameLogs(self.frames, self.out, file_cap=1 << 20, total_cap=1 << 20)
        real_take = FL.FrameLogs._take
        writes = [3]  # bounded, so a follower that reads to the end still ends

        def take(self: FL.FrameLogs, name: str, f: dict[str, Any], data: bytes) -> None:
            if writes[0]:
                writes[0] -= 1
                with open(path, "ab") as w:  # the app writes while the follower reads
                    w.write(b"y" * 1000)
            real_take(self, name, f, data)

        with mock.patch.object(FL.FrameLogs, "_take", take):
            fl.tick()
        self.assertEqual(fl.files["app.stderr"]["pos"], 5000)
        fl.finish()  # the next pass takes what was written meanwhile
        self.assertEqual(fl.files["app.stderr"]["pos"], path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
