"""SEC-H1-appexit: host-side readers of app-written files (stderr.log, stdout.log, frames/client-pid.txt) must not follow a
guest symlink into the host namespace, must not block on a guest FIFO, and must bound the read. The untrusted app has
REMOVE_FILE + MAKE_SYM + MAKE_FIFO over its own run dir (guest_policy.guest_ruleset, confirmed on a device), so it can
replace any of these names. Before this fix frostline_runs.app_exit read the symlink target's last 4 lines into log_tail
(a host-file read, MEASURED on a device) and blocked forever on a FIFO.
Run: python3 -m unittest canon.stack.tools.tests.test_guest_file_readers"""

import os
import re
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_runs as FRU  # noqa: E402


def finishes(fn: Callable[[], Any], timeout: float = 3.0) -> tuple[bool, Any]:
    """(finished_within_timeout, result_or_None): proves a reader does not block on a FIFO."""
    box: dict[str, Any] = {}
    t = threading.Thread(target=lambda: box.__setitem__("r", fn()), daemon=True)
    t.start()
    t.join(timeout)
    return (not t.is_alive()), box.get("r")


def _rmtree(d: Path) -> None:
    for p in sorted(d.rglob("*"), reverse=True):
        try:
            (p.rmdir if p.is_dir() and not p.is_symlink() else p.unlink)()
        except OSError:
            pass
    d.rmdir()


class ReadGuestFile(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-guard-"))
        self.host_secret = self.d / "host-only"
        self.host_secret.write_text("first\nsecond\nHOST-ONLY-DO-NOT-LEAK\n")

    def tearDown(self) -> None:
        _rmtree(self.d)

    def test_regular_file_reads_head_and_tail_bounded(self) -> None:
        p = self.d / "f"
        p.write_bytes(b"ABCDEFGHIJ")
        self.assertEqual(FRU.read_guest_file(p, 4), b"ABCD")
        self.assertEqual(FRU.read_guest_file(p, 4, tail=True), b"GHIJ")
        self.assertEqual(FRU.read_guest_file(p, 100), b"ABCDEFGHIJ")

    def test_symlink_to_a_host_file_reads_as_empty(self) -> None:
        link = self.d / "link"
        os.symlink(self.host_secret, link)
        self.assertEqual(FRU.read_guest_file(link, 1 << 20), b"")
        self.assertIsNone(FRU.open_guest_file(link))

    def test_fifo_does_not_block_and_reads_as_empty(self) -> None:
        fifo = self.d / "fifo"
        os.mkfifo(fifo)
        done, out = finishes(lambda: FRU.read_guest_file(fifo, 1 << 20))
        self.assertTrue(done, "read_guest_file blocked on a FIFO")
        self.assertEqual(out, b"")

    def test_directory_reads_as_empty(self) -> None:
        sub = self.d / "sub"
        sub.mkdir()
        self.assertEqual(FRU.read_guest_file(sub, 1 << 20), b"")

    def test_huge_sparse_file_is_bounded_and_fast(self) -> None:
        p = self.d / "big"
        with open(p, "wb") as f:
            f.truncate(
                16 << 20
            )  # past the 64 KiB cap; pr_check counts sparse size in its scratch budget
            f.seek(0, 2)
            f.write(b"TAIL\n")
        t0 = time.time()
        tail = FRU.read_guest_file(p, 64 << 10, tail=True)
        self.assertLessEqual(len(tail), 64 << 10)
        self.assertIn(b"TAIL", tail)
        self.assertLess(time.time() - t0, 3)


class AppExitReader(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-appexit-"))
        self.app_run = self.d / "run"
        self.app_run.mkdir()
        self.host_secret = self.d / "host-only"
        self.host_secret.write_text("k1\nk2\nk3\nHOST-ONLY-DO-NOT-LEAK\n")
        self.pid = 999999
        self.s = {
            "id": "x",
            "state": "ready",
            "app_run": str(self.app_run),
            "frames": str(self.app_run),
            "app_exit": {"pid": self.pid, "verified": True},
        }

    def tearDown(self) -> None:
        _rmtree(self.d)

    def test_symlink_stderr_does_not_leak_a_host_file_into_log_tail(self) -> None:
        os.symlink(self.host_secret, self.app_run / "stderr.log")
        ev = FRU.app_exit(self.s, self.pid, scrub=lambda b: b)
        self.assertEqual(ev["log_tail"], ["stderr.log not read: it is a symbolic link"])
        self.assertNotIn("HOST-ONLY-DO-NOT-LEAK", str(ev))

    def test_fifo_stderr_does_not_block(self) -> None:
        os.mkfifo(self.app_run / "stderr.log")
        done, ev = finishes(lambda: FRU.app_exit(self.s, self.pid, scrub=lambda b: b))
        self.assertTrue(done, "app_exit blocked on a guest FIFO at stderr.log")
        self.assertEqual(ev["log_tail"], ["stderr.log not read: it is a FIFO"])

    def test_a_real_stderr_log_still_yields_the_receipt_and_tail(self) -> None:
        p = self.pid
        (self.app_run / "stderr.log").write_text(
            f"boot\nlinux-display real-child pid={p} waited={p} status=b\nlast line\n"
        )
        ev = FRU.app_exit(self.s, p, scrub=lambda b: b)
        self.assertEqual(ev.get("exit_signal"), "SIGSEGV")  # status 0xb = SIGSEGV
        self.assertIn("last line", ev.get("log_tail", []))


class ClientPidReader(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-cpid-"))
        self.s = {
            "id": "x",
            "state": "ready",
            "app_run": str(self.d),
            "frames": str(self.d),
            "app_exit": {"pid": 4321, "verified": True},
        }

    def tearDown(self) -> None:
        _rmtree(self.d)

    def test_dead_app_pid_fifo_does_not_block(self) -> None:
        os.mkfifo(self.d / "client-pid.txt")
        done, out = finishes(lambda: FRU.dead_app_pid(self.s))
        self.assertTrue(done, "dead_app_pid blocked on a FIFO at client-pid.txt")
        self.assertIsNone(out)

    def test_dead_app_pid_symlink_is_refused(self) -> None:
        host = self.d / "host-pid"
        host.write_text("4321\n")
        os.symlink(host, self.d / "client-pid.txt")
        self.assertIsNone(FRU.dead_app_pid(self.s))

    def test_core_app_pid_fifo_does_not_block(self) -> None:
        import frostline_core as FC

        os.mkfifo(self.d / "client-pid.txt")
        done, out = finishes(lambda: FC.app_pid(self.s))
        self.assertTrue(done, "core.app_pid blocked on a FIFO at client-pid.txt")
        self.assertIsNone(out)


SECRET = "HOST-ONLY-DO-NOT-LEAK"


class _GuestRun(unittest.TestCase):
    """a temp app run plus a host-only file the guest must never get read back through a name it controls"""

    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-guest-"))
        self.app_run = self.d / "run"
        self.app_run.mkdir()
        self.host = self.d / "host-only"
        self.host.write_text(
            f'{{"server_death": {{"signal": "{SECRET}"}}, "cgroup": {{"k": "{SECRET}"}}}}\nerror: {SECRET}\n'
        )

    def tearDown(self) -> None:
        _rmtree(self.d)

    def plant(self, name: str, kind: str) -> Path:
        p = self.app_run / name
        if kind == "symlink":
            os.symlink(self.host, p)
        elif kind == "fifo":
            os.mkfifo(p)
        elif kind == "hardlink":
            os.link(self.host, p)
        return p


class ResultJsonReaders(_GuestRun):
    """SEC-2516 F2: result.json is device-rewritable; run show / status / autopsy / core read it through the helper"""

    def test_server_death_refuses_a_symlink_a_hardlink_and_a_fifo(self) -> None:
        for kind in ("symlink", "hardlink", "fifo"):
            p = self.plant("result.json", kind)
            done, out = finishes(lambda: FRU.server_death(str(self.app_run)))
            self.assertTrue(done, f"server_death blocked on a {kind} result.json")
            self.assertIsNone(out, kind)
            p.unlink()

    def test_server_death_reads_a_plain_record(self) -> None:
        (self.app_run / "result.json").write_text(
            '{"server_death": {"signal": "SIGKILL"}}'
        )
        self.assertEqual(FRU.server_death(str(self.app_run)), {"signal": "SIGKILL"})

    def test_recorded_cgroup_refuses_a_symlink_and_a_fifo(self) -> None:
        for kind in ("symlink", "fifo"):
            p = self.plant("result.json", kind)
            done, out = finishes(lambda p=p: FRU.recorded_cgroup(p))
            self.assertTrue(done, f"recorded_cgroup blocked on a {kind} result.json")
            self.assertIsNone(out, kind)
            p.unlink()

    def test_devices_result_json_refuses_a_symlink_and_a_fifo(self) -> None:
        import frostline_devices as FD

        for kind in ("symlink", "fifo"):
            p = self.plant("result.json", kind)
            done, out = finishes(lambda: FD._read_result_json(str(self.app_run)))
            self.assertTrue(
                done, f"devices._read_result_json blocked on a {kind} result.json"
            )
            self.assertIsNone(out, kind)
            p.unlink()

    def test_shutdown_inspection_refuses_a_fifo_and_a_symlink(self) -> None:
        import frostline_shutdown as SH

        for kind in ("fifo", "symlink"):
            p = self.plant("result.json", kind)
            box: dict[str, Any] = {}

            def read(p: Path = p, box: dict[str, Any] = box) -> None:
                try:
                    box["r"] = SH.read_bounded(p, 1 << 20)
                except (OSError, ValueError) as e:
                    box["e"] = e

            done, _ = finishes(read)
            self.assertTrue(
                done, f"shutdown.read_bounded blocked on a {kind} result.json"
            )
            self.assertNotIn("r", box, kind)
            p.unlink()

    def test_oversize_record_is_refused_without_reading_it_all(self) -> None:
        with open(self.app_run / "result.json", "wb") as f:
            f.write(b"{}")
            f.truncate(FRU.GUEST_JSON_MAX + 4096)
        t0 = time.time()
        self.assertIsNone(FRU.read_guest_json(self.app_run / "result.json"))
        self.assertLess(time.time() - t0, 3)

    def test_every_result_json_reader_goes_through_the_helper(self) -> None:
        """a source guard: any function in these modules that names 'result.json' and parses it must use read_guest_json"""
        import ast

        allowed = {
            "read_guest_json",
            "recorded_cgroup",
            "_read_result_json",
            "read_bounded",
        }
        for mod in ("frostline_core.py", "frostline_runs.py", "frostline_devices.py"):
            src = (HERE / mod).read_text()
            for node in ast.walk(ast.parse(src)):
                if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                body = ast.get_source_segment(src, node) or ""
                names = {
                    n.value
                    for n in ast.walk(node)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                }
                if "result.json" not in names or not (
                    "json.load" in body or "_json(" in body
                ):
                    continue
                inner = [
                    c
                    for c in ast.walk(node)
                    if c is not node and isinstance(c, ast.FunctionDef)
                ]
                if any(
                    "result.json" in (ast.get_source_segment(src, c) or "")
                    for c in inner
                ):
                    continue  # the nested function is checked on its own
                self.assertTrue(
                    any(a + "(" in body for a in allowed),
                    f"{mod}:{node.lineno} {node.name} parses result.json directly",
                )


class HelperStderrLine(_GuestRun):
    """SEC-2516 F2: helper_stderr_line on app_run/*.stderr reads through the helper"""

    def test_symlinked_helper_stderr_does_not_leak(self) -> None:
        import frostline_errors as ERR

        self.plant("dns-sd.stderr", "symlink")
        self.assertNotIn(
            SECRET, str(ERR.helper_stderr_line(str(self.app_run), "DNS-SD failed"))
        )

    def test_fifo_helper_stderr_does_not_block(self) -> None:
        import frostline_errors as ERR

        self.plant("dns-sd.stderr", "fifo")
        done, _ = finishes(
            lambda: ERR.helper_stderr_line(str(self.app_run), "DNS-SD failed")
        )
        self.assertTrue(done, "helper_stderr_line blocked on a FIFO")

    def test_a_plain_helper_stderr_still_names_the_line(self) -> None:
        import frostline_errors as ERR

        (self.app_run / "dns-sd.stderr").write_text("starting\nerror: bad flag --x\n")
        self.assertIn(
            "bad flag", str(ERR.helper_stderr_line(str(self.app_run), "DNS-SD failed"))
        )


class TestLogs(_GuestRun):
    """SEC-2516 F3: frostline_test.logs reads the app's stdout/stderr through the helper, bounded"""

    def test_symlink_and_hardlink_logs_do_not_leak(self) -> None:
        import frostline_test as FT

        self.plant("stdout.log", "symlink")
        self.plant("stderr.log", "hardlink")
        self.assertNotIn(SECRET, FT.logs(str(self.app_run)))

    def test_fifo_log_does_not_block(self) -> None:
        import frostline_test as FT

        self.plant("stderr.log", "fifo")
        done, _ = finishes(lambda: FT.logs(str(self.app_run)))
        self.assertTrue(done, "frostline_test.logs blocked on a FIFO")

    def test_huge_log_is_bounded(self) -> None:
        import frostline_test as FT

        with open(self.app_run / "stderr.log", "wb") as f:
            f.truncate(
                64 << 20
            )  # twice TEST_LOG_MAX; pr_check counts sparse size in its scratch budget
            f.seek(0, 2)
            f.write(b"Test Suite 'All tests' passed\n")
        t0 = time.time()
        out = FT.logs(str(self.app_run))
        self.assertLessEqual(len(out), FT.TEST_LOG_MAX)
        self.assertIn("passed", out)
        self.assertLess(time.time() - t0, 10)


class KeepHelperLogs(_GuestRun):
    """SEC-2516 F4: keep_helper_logs copies from the fd it checked, never a name reopened after helper_logs' lstat"""

    def test_a_name_swapped_to_a_symlink_after_the_listing_is_not_copied(self) -> None:
        dest = self.d / "frames-logs"
        swapped = self.plant("dns-sd.stderr", "symlink")
        # the listing saw a plain file; the guest swapped it after
        with mock.patch.object(FRU, "helper_logs", lambda app_run: {"dns-sd": swapped}):
            kept = FRU.keep_helper_logs(str(self.app_run), dest)
        self.assertEqual(kept, [])
        self.assertFalse(
            (dest / "dns-sd.stderr").exists()
            and SECRET in (dest / "dns-sd.stderr").read_text()
        )

    def test_a_plain_helper_log_is_kept(self) -> None:
        dest = self.d / "frames-logs"
        (self.app_run / "dns-sd.stderr").write_text("usage: dns-sd\n")
        self.assertEqual(FRU.keep_helper_logs(str(self.app_run), dest), ["dns-sd"])
        self.assertIn("usage", (dest / "dns-sd.stderr").read_text())


class SwappedParentFolder(_GuestRun):
    """SEC-2516 F5: the guest can swap run/p/frames for a link to a host folder; lookups below the state root are
    anchored and refuse a link in any component, as the Go core's adapters/guest does"""

    def setUp(self) -> None:
        super().setUp()
        hostdir = self.d / "hostdir"
        hostdir.mkdir()
        (hostdir / "client-pid.txt").write_text("4321\n")
        (self.app_run / "p").mkdir()
        os.symlink(hostdir, self.app_run / "p" / "frames")
        self.frames = self.app_run / "p" / "frames"

    def test_explicit_anchor_refuses_a_swapped_parent(self) -> None:
        self.assertEqual(
            FRU.read_guest_file(self.frames / "client-pid.txt", 64, anchor=self.d), b""
        )
        self.assertIsNone(
            FRU.open_guest_file(self.frames / "client-pid.txt", anchor=self.d)
        )

    def test_state_root_anchor_refuses_a_swapped_parent(self) -> None:
        saved = os.environ.get("FROSTLINE_STATE")
        # the state root an entry point's frostline_config.resolve() exports
        os.environ["FROSTLINE_STATE"] = str(self.d)
        try:
            s = {
                "id": "x",
                "state": "ready",
                "app_run": str(self.app_run),
                "frames": str(self.frames),
                "app_exit": {"pid": 4321, "verified": True},
            }
            self.assertIsNone(FRU.dead_app_pid(s))
        finally:
            if saved is None:
                os.environ.pop("FROSTLINE_STATE", None)
            else:
                os.environ["FROSTLINE_STATE"] = saved

    def test_a_plain_folder_below_the_anchor_still_reads(self) -> None:
        plain = self.app_run / "q"
        plain.mkdir()
        (plain / "client-pid.txt").write_text("77\n")
        self.assertEqual(
            FRU.read_guest_file(plain / "client-pid.txt", 64, anchor=self.d), b"77\n"
        )


class LinkCountAndOwner(_GuestRun):
    """SEC-2516 F7: as the Go core, a guest file must have one link and be owned by its folder's owner"""

    def test_hard_link_to_a_host_file_is_refused(self) -> None:
        p = self.plant("stderr.log", "hardlink")
        self.assertEqual(FRU.read_guest_file(p, 1 << 20), b"")

    def test_app_exit_does_not_tail_a_hard_link(self) -> None:
        self.plant("stderr.log", "hardlink")
        s = {
            "id": "x",
            "state": "ready",
            "app_run": str(self.app_run),
            "frames": str(self.app_run),
            "app_exit": {"pid": 999999, "verified": True},
        }
        self.assertNotIn(SECRET, str(FRU.app_exit(s, 999999, scrub=lambda b: b)))

    def test_monitor_refuses_a_hard_link(self) -> None:
        import ast

        # monitor.py is a script (argv at import): take the one function out of it
        src = (HERE / "monitor.py").read_text()
        fn = next(
            n
            for n in ast.parse(src).body
            if isinstance(n, ast.FunctionDef) and n.name == "_open_guest_stderr"
        )
        ns: dict[str, Any] = {"os": os}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "monitor.py", "exec"), ns)  # noqa: S102
        p = self.plant("stderr.log", "hardlink")
        self.assertIsNone(ns["_open_guest_stderr"](str(p)))
        plain = self.app_run / "plain.log"
        plain.write_text("ok\n")
        f = ns["_open_guest_stderr"](str(plain))
        self.assertIsNotNone(f)
        f.close()


class ReviewNits(_GuestRun):
    """REV-2516 NITs: an empty log keeps log_tail [] as before; a refused one says why in one line, never its target"""

    def _exit(self) -> dict[str, Any]:
        s = {
            "id": "x",
            "state": "ready",
            "app_run": str(self.app_run),
            "frames": str(self.app_run),
        }
        return FRU.app_exit(s, 999999, scrub=lambda b: b)

    def test_empty_log_keeps_an_empty_tail(self) -> None:
        (self.app_run / "stderr.log").write_bytes(b"")
        self.assertEqual(self._exit().get("log_tail"), [])

    def test_missing_log_has_no_tail(self) -> None:
        self.assertNotIn("log_tail", self._exit())

    def test_refusal_reasons(self) -> None:
        cases = {
            "symlink": "a symbolic link",
            "fifo": "a FIFO",
            "hardlink": "hard-linked (2 links)",
        }
        for kind, why in cases.items():
            p = self.plant("stderr.log", kind)
            self.assertEqual(FRU.guest_file_refusal(p), why)
            self.assertEqual(
                self._exit()["log_tail"], [f"stderr.log not read: it is {why}"]
            )
            self.assertNotIn(str(self.host), str(self._exit()))
            p.unlink()
        self.assertIsNone(FRU.guest_file_refusal(self.app_run / "stderr.log"))

    def test_a_refusal_logs_one_line_without_content(self) -> None:
        import contextlib
        import io

        p = self.plant("stdout.log", "symlink")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for _ in range(3):
                self.assertEqual(FRU.read_guest_file(p, 1 << 20), b"")
        lines = err.getvalue().splitlines()
        self.assertEqual(
            lines, [f"frostline: refused guest file {p}: it is a symbolic link"]
        )
        self.assertNotIn(SECRET, err.getvalue())

    def test_a_missing_file_logs_nothing(self) -> None:
        import contextlib
        import io

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(FRU.read_guest_file(self.app_run / "nothing.log", 64), b"")
        self.assertEqual(err.getvalue(), "")


class UiGenerationReceipt(_GuestRun):
    """REV-2516 F1: with no readable client-pid.txt (missing, a symlink, a FIFO) there is no app generation, so the
    waitForAnimationToEnd step never reuses the previous tap's settle floor (it cannot tell whether the app restarted)"""

    def _floor(self) -> object:
        import frostline_core as FC

        s = {"frames": str(self.app_run)}
        state = {"_settle_floor": (FC._ui_generation(s), 99.5), "session": s}
        got: dict[str, Any] = {}

        def settle(s: object, ms: object, timeout: object, **kw: object) -> bool:
            got.update(kw)
            return True

        with (
            mock.patch.object(FC, "flow_settle", settle),
            mock.patch.object(FC, "session_time_scale", lambda s: 1),
        ):
            FC._flow_step(s, {"cmd": "waitForAnimationToEnd", "arg": {}}, None, state)
        return got.get("quiet_floor")

    def test_symlink_or_fifo_receipt_does_not_reuse_the_floor(self) -> None:
        import frostline_core as FC

        for kind in ("symlink", "fifo"):
            p = self.plant("client-pid.txt", kind)
            self.assertIsNone(FC._ui_generation({"frames": str(self.app_run)}), kind)
            self.assertIsNone(self._floor(), kind)
            p.unlink()

    def test_missing_receipt_does_not_reuse_the_floor(self) -> None:
        self.assertIsNone(self._floor())

    def test_a_plain_receipt_reuses_the_floor(self) -> None:
        (self.app_run / "client-pid.txt").write_text("4321\n")
        self.assertEqual(self._floor(), 99.5)


class NoOpenat2Fallback(_GuestRun):
    """F5 on a kernel without openat2: frostline_openat's one-O_NOFOLLOW-per-component walk refuses the same"""

    def test_swapped_parent_is_refused_without_openat2(self) -> None:
        import frostline_openat as FOA

        hostdir = self.d / "hostdir"
        hostdir.mkdir()
        (hostdir / "client-pid.txt").write_text("4321\n")
        (self.app_run / "p").mkdir()
        os.symlink(hostdir, self.app_run / "p" / "frames")
        (self.app_run / "q").mkdir()
        (self.app_run / "q" / "client-pid.txt").write_text("77\n")
        saved = list(FOA._OPENAT2)
        FOA._OPENAT2[:] = [False]
        try:
            target = self.app_run / "p" / "frames" / "client-pid.txt"
            self.assertEqual(FRU.read_guest_file(target, 64, anchor=self.d), b"")
            plain = self.app_run / "q" / "client-pid.txt"
            self.assertEqual(FRU.read_guest_file(plain, 64, anchor=self.d), b"77\n")
        finally:
            FOA._OPENAT2[:] = saved


GUEST_NAME = re.compile(
    r"app_run|\bframes\b|stderr\.log|stdout\.log|client-pid|result\.json|dyld-cache-builder|\.stderr['\"]"
    r"|js-console|scene-orientation|display\.present|system-alert"
)
# (module, function): why a raw read there is not a guest-file read, or the follow-up that owns it. A new entry needs a reason.
RAW_READ_ALLOWED = {
    (
        "frostline_core.py",
        "up_phase_times",
    ): "ctl/app.stderr: the controller's control folder, host-owned",
    (
        "frostline_core.py",
        "stop",
    ): "flow-recorder-result.json in the caller's own output folder",
    (
        "frostline_core.py",
        "_supervise_resume",
    ): "RUN/frames-logs: the host-owned run record",
    (
        "frostline_demand.py",
        "_create_page",
    ): "a writer, O_CREAT|O_EXCL|O_NOFOLLOW|O_NONBLOCK (sec-h2-writer owns writers)",
    ("frostline_framelogs.py", "_follow"): "os.open with O_NOFOLLOW|O_NONBLOCK (RD)",
    ("frostline_gc.py", "_result_tail"): "os.open with O_NOFOLLOW|O_NONBLOCK",
    (
        "frostline_record.py",
        "run",
    ): "frames.raw written in the recorder's own output folder",
    (
        "frostline_record.py",
        "encode",
    ): "frames.json in the recorder's own output folder",
    (
        "frostline_record.py",
        "convert",
    ): "frames.raw written in the recorder's own output folder",
    (
        "frostline_runs.py",
        "keep_helper_logs",
    ): "the O_NOFOLLOW write of the kept copy into the host-owned run record",
    # follow-up after #2516: frames/ readers that can hang on a FIFO; they leak at most an int or a flag
    ("frostline_core.py", "frame_bytes"): "follow-up R2: frames/display.rgba",
    (
        "frostline_core.py",
        "scene_orientation",
    ): "follow-up R2: frames/scene-orientation",
    (
        "frostline_core.py",
        "system_alert",
    ): "follow-up R2: frames/frostline-system-alert.json",
    (
        "frostline_devices.py",
        "read_present_size",
    ): "follow-up R2: frames/display.present",
    ("frostline_record.py", "orientation_at"): "follow-up R2: frames/scene-orientation",
}


class NoRawGuestReads(unittest.TestCase):
    """SEC-2516-r2: a tripwire over every tools module: an open / read_text / read_bytes whose path names an app-run or
    frames file goes through the guest-file helper, or is listed with its reason (R1 hid in _bg_cache_diagnostics)"""

    def test_every_raw_read_of_a_guest_name_is_listed(self) -> None:
        import ast

        found = set()
        for f in sorted(HERE.glob("*.py")):
            src = f.read_text()
            tree = ast.parse(src)
            owner = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    for child in ast.walk(node):
                        owner.setdefault(id(child), node.name)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                name = (
                    fn.attr
                    if isinstance(fn, ast.Attribute)
                    else fn.id
                    if isinstance(fn, ast.Name)
                    else None
                )
                if name in ("open", "read_text", "read_bytes") and GUEST_NAME.search(
                    ast.get_source_segment(src, node) or ""
                ):
                    key = (f.name, owner.get(id(node), "<module>"))
                    found.add(key)
                    self.assertIn(
                        key,
                        RAW_READ_ALLOWED,
                        f"{f.name}:{node.lineno} reads a guest file name by path",
                    )
        self.assertEqual(
            set(RAW_READ_ALLOWED) - found,
            set(),
            "allowlist entries with no read left: remove them",
        )


class CacheBuildDiagnostics(_GuestRun):
    """SEC-2516-r2 R1: the shared-cache build's failure text reads app_run/dyld-cache-builder.log through the helper"""

    def _diag(self) -> tuple[object, dict[str, Any]]:
        import frostline_core as FC

        return FC._bg_cache_diagnostics({}, {}, 1, "", "", "", str(self.app_run))

    def test_symlinked_builder_log_does_not_leak(self) -> None:
        self.plant("dyld-cache-builder.log", "symlink")
        reason, output = self._diag()
        self.assertNotIn(SECRET, f"{reason} {output}")
        self.assertEqual(output["builder"], [])

    def test_fifo_builder_log_does_not_block(self) -> None:
        self.plant("dyld-cache-builder.log", "fifo")
        done, _ = finishes(self._diag)
        self.assertTrue(
            done, "_bg_cache_diagnostics blocked on a FIFO (it holds the build lease)"
        )

    def test_a_plain_builder_log_still_gives_its_last_line(self) -> None:
        (self.app_run / "dyld-cache-builder.log").write_text(
            "start\nbuilder: out of space\n"
        )
        reason, output = self._diag()
        self.assertEqual(output["builder"][-1], "builder: out of space")
        self.assertIn("out of space", str(reason))


if __name__ == "__main__":
    unittest.main(verbosity=2)
