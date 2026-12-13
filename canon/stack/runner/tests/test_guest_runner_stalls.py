"""Files the runner reads below the app's write roots while a run goes on or ends: the resource view spill RUN/view-record-lists.json,
DisplayHost's frames/app-only.done, the shader counters (frames/gl-shaders-*.json and RUN/stderr.log) and the files the end-of-run
integrity checks hash (the app's copy in the prefix, p/bin/*, frames/ui-* and frames/uis-*). Each is read through the guarded reader:
a link (even one naming the same bytes), FIFO, sparse file over the cap, hard link or a swapped folder is refused, never followed,
waited on or read whole, and the plain file still works. Host-only; the runner module is loaded from source."""

import contextlib
import hashlib
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/demoapp-launch/run.py"
spec = importlib.util.spec_from_file_location("provider_runner_guest_stalls", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CANARY = b"# canary: an account file outside the run\n"


def finishes(fn: Callable[[], Any], timeout: float = 5.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result): a reader that waits on a FIFO does not finish; what FN raised is raised here"""
    box: dict[str, Any] = {}

    def call() -> None:
        try:
            box["r"] = fn()
        except BaseException as e:  # a failed assertion in the thread fails the test
            box["e"] = e

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    if "e" in box:
        raise box["e"]
    return not t.is_alive(), box.get("r")


def refused(fn: Callable[[], Any]) -> bool:
    """FN raised OSError (the guarded reader's refusal) within a few seconds"""

    def call() -> bool:
        try:
            fn()
        except OSError:
            return True
        return False

    done, out = finishes(call)
    return done and out is True


class GuestTree(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "demoapp-launch/r/20261213T000000Z-abcd"
        self.prefix = self.run_dir / "p"
        (self.prefix / "frames").mkdir(parents=True)
        (self.prefix / "bin").mkdir()
        self.home = base / "home"
        self.home.mkdir()
        self.canary = self.home / "canary"
        self.canary.write_bytes(CANARY)

    def host_copy(self, path: Path) -> Path:
        """an account file outside the run holding the same bytes as PATH"""
        copy = self.home / ("copy-" + path.name)
        copy.write_bytes(path.read_bytes())
        return copy

    def plant(
        self, what: str, path: Path, size: int = 1 << 40, same: bool = False
    ) -> None:
        """the app's move at PATH: a link (to the canary, or SAME: to a host file with PATH's bytes), FIFO, sparse file or hard link"""
        target = self.host_copy(path) if same else self.canary
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        if what == "link":
            os.symlink(target, path)
        elif what == "fifo":
            os.mkfifo(path)
        elif what == "sparse":
            with open(path, "xb") as f:
                f.truncate(size)
        else:
            os.link(target, path)

    def swap_folder(self, folder: Path) -> Path:
        """FOLDER renamed away and a link to an account folder holding the same names put in its place; -> that folder"""
        host = self.home / ("host-" + folder.name)
        os.rename(folder, folder.with_name(folder.name + ".away"))
        os.rename(folder.with_name(folder.name + ".away"), host)
        os.symlink(host, folder)
        return host


class ViewSpill(GuestTree):
    """the resource view's big lists, spilled to RUN/view-record-lists.json and read back once when the launch ends"""

    def spill(self) -> dict[str, Any]:
        view = {"base_layer_links": [{"path": f"x/{i}"} for i in range(2500)]}
        return runner.spill_view_lists(view, self.run_dir)

    def test_a_plain_spill_comes_back(self) -> None:
        view = runner.restore_view_lists(self.spill())
        self.assertEqual(len(view["base_layer_links"]), 2500)
        self.assertNotIn("spilled_lists", view)

    def test_a_link_fifo_sparse_or_hard_link_is_refused(self) -> None:
        for what in ("link", "fifo", "sparse", "hard link"):
            with self.subTest(what=what):
                view = self.spill()
                path = Path(view["spilled_lists"]["path"])
                self.plant(what, path, same=True)
                t0 = time.monotonic()
                self.assertTrue(
                    refused(lambda view=view: runner.restore_view_lists(view))
                )
                self.assertLess(time.monotonic() - t0, 10)


class AppOnlyDone(GuestTree):
    """DisplayHost's frames/app-only.done after it replaced the app killed for a relaunch request"""

    def setUp(self) -> None:
        super().setUp()
        self.done = self.prefix / "frames/app-only.done"
        self.done.write_bytes(b'{"cycle":1,"old":5,"new":6,"replace_us":10}\n')
        self.canary.write_bytes(b'{"cycle":9,"old":5,"new":666,"replace_us":1}\n')

    def poll(self) -> dict[str, Any] | None:
        done, out = finishes(
            lambda: runner.app_only_poll(self.prefix, {"killed_app_pid": 5})
        )
        self.assertTrue(done)
        return out

    def test_a_plain_reply_is_read(self) -> None:
        self.assertEqual((self.poll() or {}).get("new"), 6)

    def test_a_link_fifo_sparse_or_hard_link_is_no_reply(self) -> None:
        for what in ("link", "fifo", "sparse", "hard link"):
            with self.subTest(what=what):
                self.plant(what, self.done)
                self.assertIsNone(self.poll())

    def test_a_swapped_frames_folder_is_no_reply(self) -> None:
        host = self.swap_folder(self.prefix / "frames")
        (host / "app-only.done").write_bytes(self.canary.read_bytes())
        self.assertIsNone(self.poll())

    def test_a_reply_that_is_not_an_object_is_no_reply(self) -> None:
        for body in (b"[1]\n", b'"s"\n', b"1e999999\n", b"null\n"):
            with self.subTest(body=body):
                self.done.write_bytes(body)
                self.assertIsNone(self.poll())


class ShaderCounts(GuestTree):
    """save()'s shader counts: the per-process frames/gl-shaders-*.json and the marker lines of RUN/stderr.log"""

    ACTIVE = b'{"gl_shader_counter_active":true,"gl_shader_build_failed":7}'

    def setUp(self) -> None:
        super().setUp()
        self.record: dict[str, Any] = {}
        _, _, self.shader_counts, _ = runner.record_writer(
            self.record, SimpleNamespace(), self.run_dir, {}, lambda: self.prefix
        )
        self.stderr = self.run_dir / "stderr.log"
        self.stderr.write_bytes(b"")

    def counts(self) -> dict[str, Any]:
        done, _ = finishes(self.shader_counts, 20)
        self.assertTrue(done)
        return self.record

    def test_plain_counters_and_log_lines_are_counted_once(self) -> None:
        (self.prefix / "frames/gl-shaders-1.json").write_bytes(self.ACTIVE)
        self.stderr.write_bytes(
            b"frostline-metal-pipeline-failed\nunrelated\nfrostline-metal-pipe"
        )
        self.assertEqual(
            (
                self.counts()["gl_shader_build_failed"],
                self.record["metal_pipeline_failed"],
            ),
            (7, 1),
        )
        with open(self.stderr, "ab") as f:
            f.write(b"line-failed\nfrostline-metal-pipeline-failed\n")
        self.assertEqual(
            self.counts()["metal_pipeline_failed"], 3
        )  # the split line once, nothing counted twice
        self.assertEqual(self.counts()["metal_pipeline_failed"], 3)

    def test_a_counter_that_is_a_link_fifo_hard_link_or_sparse_is_not_counted(
        self,
    ) -> None:
        self.canary.write_bytes(self.ACTIVE)
        counter = self.prefix / "frames/gl-shaders-1.json"
        for what in ("link", "fifo", "hard link", "sparse"):
            with self.subTest(what=what):
                self.plant(what, counter)
                self.assertIsNone(self.counts()["gl_shader_build_failed"])

    def test_a_swapped_frames_folder_is_not_counted(self) -> None:
        self.swap_folder(self.prefix / "frames")
        (self.home / "host-frames/gl-shaders-1.json").write_bytes(self.ACTIVE)
        self.assertIsNone(self.counts()["gl_shader_build_failed"])

    def test_a_log_that_is_a_link_fifo_or_hard_link_is_not_counted(self) -> None:
        self.canary.write_bytes(b"frostline-metal-pipeline-failed\n" * 3)
        for what in ("link", "fifo", "hard link"):
            with self.subTest(what=what):
                self.setUp()
                self.canary.write_bytes(b"frostline-metal-pipeline-failed\n" * 3)
                self.plant(what, self.stderr)
                self.assertEqual(self.counts()["metal_pipeline_failed"], 0)

    def test_carriage_returns_partial_and_overlong_lines_count_as_the_resident_worker_counts_them(
        self,
    ) -> None:
        marker = b"frostline-metal-pipeline-failed"
        self.stderr.write_bytes(b"a\r" + marker + b"\r\n" + marker)
        self.assertEqual(
            self.counts()["metal_pipeline_failed"], 2
        )  # \r ends a line; the open last one is counted
        with open(self.stderr, "ab") as f:
            f.write(b"\n" + b"x" * (runner.GUEST_LINE_CAP + 10))
        self.assertEqual(
            self.counts()["metal_pipeline_failed"], 2
        )  # the finished line once, not again
        with open(self.stderr, "ab") as f:
            f.write(marker + b"\n")
        self.assertEqual(
            self.counts()["metal_pipeline_failed"], 2
        )  # the end of an overlong line is not a line of its own

    def test_the_idle_check_stats_only_the_counted_names(self) -> None:
        _, changed, _, _ = runner.record_writer(
            {}, SimpleNamespace(), self.run_dir, {}, lambda: self.prefix
        )
        frames = self.prefix / "frames"
        for i in range(2000):
            (frames / f"gl-shaders-{i:05d}.json").write_bytes(b"{}")
        real, seen = runner.guest_lstat, []
        with mock.patch.object(
            runner, "guest_lstat", lambda a, p: seen.append(p) or real(a, p)
        ):
            self.assertTrue(changed())
            self.assertFalse(changed())
            self.assertLessEqual(
                len(seen), 2 * (256 + 1)
            )  # stderr.log and 256 names a pass
            (frames / "gl-shaders-00001.json").write_bytes(b'{"a":1}')
            self.assertTrue(changed())  # a counted file's change is seen
            (frames / "gl-shaders-01999.json").write_bytes(b'{"a":1}')
            self.assertFalse(changed())  # one past the 256 counted is not
        real_read, read = runner.guest_read, []
        with mock.patch.object(
            runner, "guest_read", lambda a, p, n: read.append(p) or real_read(a, p, n)
        ):
            self.counts()
        self.assertEqual(len(read), 256)

    def test_a_save_stopped_at_its_budget_reads_on_at_the_next_idle_check(
        self,
    ) -> None:
        _, changed, shader_counts, _ = runner.record_writer(
            self.record, SimpleNamespace(), self.run_dir, {}, lambda: self.prefix
        )
        self.plant("sparse", self.stderr, size=runner.GUEST_LINES_BUDGET + (1 << 20))
        with open(self.stderr, "r+b") as f:
            f.seek(runner.GUEST_LINES_BUDGET + 10)
            f.write(b"\nfrostline-metal-pipeline-failed\n")
        changed()
        shader_counts()
        self.assertEqual(self.record["metal_pipeline_failed"], 0)
        self.assertTrue(
            changed()
        )  # nothing changed on disk, but the log is not read through
        shader_counts()
        self.assertEqual(self.record["metal_pipeline_failed"], 1)
        self.assertFalse(changed())

    def test_a_sparse_log_with_no_newline_is_read_a_bounded_amount_per_save(
        self,
    ) -> None:
        self.plant("sparse", self.stderr)
        t0 = time.monotonic()
        self.counts()
        self.counts()
        self.assertLess(time.monotonic() - t0, 10)
        state = self.shader_counts.__closure__
        err = next(
            c.cell_contents
            for c in state
            if isinstance(c.cell_contents, dict) and "pos" in c.cell_contents
        )
        self.assertEqual(err["pos"], 2 * runner.GUEST_LINES_BUDGET)
        self.assertLessEqual(len(err["carry"]), runner.GUEST_LINE_CAP)


def lines_of(
    path: Path, state: dict[str, Any], budget: int | None = None
) -> tuple[bool, list[str]]:
    """one guest_lines call: (fresh, every line of every chunk)"""
    budget = runner.GUEST_LINES_BUDGET if budget is None else budget
    parts = list(runner.guest_lines(path.parent, path, state, budget))
    return parts[0][0], [line for _, lines in parts for line in lines]


LINES_PEAK = """
import importlib.util, resource, sys
spec = importlib.util.spec_from_file_location("r", sys.argv[1]); r = importlib.util.module_from_spec(spec); spec.loader.exec_module(r)
from pathlib import Path
log, base, n, size = Path(sys.argv[2]), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, 0, 0
for _, lines in r.guest_lines(log.parent, log, {"pos": 0}):
    n, size = n + len(lines), size + sum(len(line) + 1 for line in lines)
print(n, size, (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - base) >> 10)
"""


class GuestLines(GuestTree):
    def test_lines_go_on_from_the_last_call_and_a_new_file_starts_again(self) -> None:
        log, state = self.run_dir / "x.log", {"pos": 0}
        log.write_bytes(b"a\nb")
        self.assertEqual(lines_of(log, state), (True, ["a"]))
        with open(log, "ab") as f:
            f.write(b"c\n" + b"z" * (runner.GUEST_LINE_CAP + 1))
        self.assertEqual(lines_of(log, state), (False, ["bc"]))
        self.assertEqual(
            state["carry"], b"z" * runner.GUEST_LINE_CAP
        )  # an overlong unfinished line keeps its start
        with open(log, "ab") as f:
            f.write(b"tail\re\n")
        self.assertEqual(
            lines_of(log, state), (False, ["z" * runner.GUEST_LINE_CAP, "e"])
        )
        log.unlink()
        log.write_bytes(b"d\n")
        self.assertEqual(lines_of(log, state), (True, ["d"]))

    def test_at_most_the_budget_per_call(self) -> None:
        log, state = self.run_dir / "x.log", {"pos": 0}
        log.write_bytes(b"1\n2\n3\n")
        self.assertEqual(lines_of(log, state, budget=4), (True, ["1", "2"]))
        self.assertTrue(state["behind"])
        self.assertEqual(lines_of(log, state, budget=4), (False, ["3"]))
        self.assertFalse(state["behind"])

    def test_chunks_give_the_same_lines_as_one_read(self) -> None:
        log = self.run_dir / "x.log"
        log.write_bytes(b"ab\r\ncd\re" + b"f" * 40 + b"\n\ngh\nij")
        whole = lines_of(log, {"pos": 0})
        with mock.patch.object(runner, "GUEST_LINES_CHUNK", 3):
            self.assertEqual(lines_of(log, {"pos": 0}), whole)
        self.assertEqual(whole, (True, ["ab", "", "cd", "e" + "f" * 40, "", "gh"]))

    def test_64_mib_of_short_lines_is_read_in_bounded_memory(self) -> None:
        log = self.run_dir / "stderr.log"
        data = (b"ab\n" * ((runner.GUEST_LINES_BUDGET // 3) + 1))[
            : runner.GUEST_LINES_BUDGET
        ]
        log.write_bytes(data)
        out = subprocess.run(
            [sys.executable, "-c", LINES_PEAK, str(RUN_PY), str(log)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        n, size, peak_mib = map(int, out.stdout.split())
        self.assertEqual((n, size), (data.count(b"\n"), data.rindex(b"\n") + 1))
        self.assertLess(peak_mib, 200)  # all of it split at once peaked at 2.4 GiB


class EndChecks(GuestTree):
    """the end-of-run integrity checks: the app's copy in the prefix against its receipt, and guest_sha of p/bin/* and frames/*"""

    def app(self) -> tuple[Path, dict[str, Any]]:
        app = self.prefix / "Applications/A.app"
        (app / "Frameworks").mkdir(parents=True)
        (app / "A").write_bytes(b"executable")
        (app / "Frameworks/F").write_bytes(b"framework")
        os.symlink("Frameworks/F", app / "L")
        entries = []
        for p in sorted(app.rglob("*")):
            st = os.lstat(p)
            e = {"path": str(p.relative_to(app)), "mode": st.st_mode & 0o7777}
            if p.is_symlink():
                e.update(kind="symlink", target=os.readlink(p))
            elif p.is_dir():
                e.update(kind="directory")
            else:
                e.update(
                    kind="file",
                    bytes=st.st_size,
                    sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
                )
            entries.append(e)
        return app, {"entries": entries}

    def verify(self, app: Path, receipt: dict[str, Any]) -> bool:
        """True: the copy passed; False: it was refused (an assertion or the guarded reader), within a few seconds"""

        def call() -> bool:
            try:
                runner.verify_app(app, receipt, runner.guest_root(self.prefix))
            except (AssertionError, OSError):
                return False
            return True

        done, out = finishes(call)
        self.assertTrue(done)
        return out

    def test_a_plain_copy_passes(self) -> None:
        self.assertTrue(self.verify(*self.app()))

    def test_a_link_fifo_sparse_or_hard_link_in_the_copy_fails(self) -> None:
        for what in ("link", "fifo", "sparse", "hard link"):
            with self.subTest(what=what):
                self.setUp()
                app, receipt = self.app()
                self.plant(what, app / "Frameworks/F", same=True)
                if what == "hard link":
                    os.chmod(
                        app / "Frameworks/F",
                        next(
                            e for e in receipt["entries"] if e["path"] == "Frameworks/F"
                        )["mode"],
                    )
                self.assertFalse(self.verify(app, receipt))

    def test_a_swapped_folder_in_the_copy_fails(self) -> None:
        app, receipt = self.app()
        self.swap_folder(app / "Frameworks")
        self.assertFalse(self.verify(app, receipt))

    def test_guest_sha_hashes_a_plain_file_and_refuses_the_rest(self) -> None:
        anchor, dh = runner.guest_root(self.prefix), self.prefix / "bin/DisplayHost"
        dh.write_bytes(b"display host")
        self.assertEqual(
            runner.guest_sha(anchor, dh, 1 << 20),
            (hashlib.sha256(b"display host").hexdigest(), 12),
        )
        for what in ("link", "fifo", "sparse", "hard link"):
            with self.subTest(what=what):
                dh.unlink(missing_ok=True)
                dh.write_bytes(b"display host")
                self.plant(what, dh, same=True)
                self.assertTrue(refused(lambda: runner.guest_sha(anchor, dh, 1 << 20)))
        dh.unlink()
        dh.write_bytes(b"display host")
        self.swap_folder(self.prefix / "bin")
        self.assertTrue(refused(lambda: runner.guest_sha(anchor, dh, 1 << 20)))

    def test_the_end_checks_hash_prefix_files_only_through_guest_sha(self) -> None:
        text = RUN_PY.read_text()
        end = text[text.index("\ndef _generations(S):") + 1 :]
        end = end[: end.index("\ndef ")]
        self.assertEqual(
            re.findall(r"\bsha\((?:Path\(prefix\)|capture|output)\b", end), []
        )
        self.assertEqual(end.count("guest_sha(guest_root(prefix), "), 2)
        self.assertNotIn(
            ".glob('ui-'", end
        )  # frames/ui-* is listed by its fd, at most 256 names
        self.assertIn(
            "guest_digests(guest_root(prefix), Path(prefix) / 'frames', 'ui-' + nonce + '-', 4096 * 4096 * 4, 256)",
            end,
        )
        self.assertIn("guest_digests(guest_root(prefix), ", end)


if __name__ == "__main__":
    unittest.main()
