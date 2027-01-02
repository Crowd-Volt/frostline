"""SEC-H1-appexit: host-side readers of app-written files (stderr.log, stdout.log, frames/client-pid.txt) must not follow a
guest symlink into the host namespace, must not block on a guest FIFO, and must bound the read. The untrusted app has
REMOVE_FILE + MAKE_SYM + MAKE_FIFO over its own run dir (guest_policy.guest_ruleset, confirmed on a device), so it can
replace any of these names. Before this fix frostline_runs.app_exit read the symlink target's last 4 lines into log_tail
(a host-file read, MEASURED on a device) and blocked forever on a FIFO.
Run: python3 -m unittest canon.stack.tools.tests.test_guest_file_readers"""

import json
import os
import re
import stat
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
from _scratch import SYSTEM_TMP, run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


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

    def test_an_abort_names_its_own_last_words_scrubbed(self) -> None:
        # density-5: a flow relaunches the app per launchApp; the reason is the fatal line after this pid's launch and before its
        # abort, never an earlier launch's, and never read out without the scrubber
        p = self.pid
        (self.app_run / "stderr.log").write_text(
            "linux-display launched actual-child pid=11 mono_us=1\nFatal error: an earlier launch's words\n"
            f"linux-display launched actual-child pid={p} mono_us=2\n"
            "libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError: Value is undefined, expected an Object\n"
            "Error: Value is undefined, expected an Object\n"
            f"frostline-abort pid={p} caller=libc++abi.dylib+0x147d0 frames=x mono_us=3\n"
        )
        ev = FRU.app_exit(
            self.s, p, scrub=lambda b: b.replace(b"JSError", b"[redacted]")
        )
        self.assertEqual(ev["exit_signal"], "SIGABRT")
        self.assertEqual(
            ev["abort_reason"],
            "libc++abi: terminating due to uncaught exception of type "
            "facebook::jsi::[redacted]: Value is undefined, expected an Object",
        )
        self.assertNotIn("abort_reason", FRU.app_exit(self.s, p))
        self.assertNotIn(
            "abort_reason", FRU.app_exit(self.s, 11, scrub=lambda b: b)
        )  # pid 11 has no abort line

    def test_an_abort_reason_quotes_no_terminal_control(self) -> None:
        # SEC-2571 M1: the guest wrote the line; an escape (OSC 52, a screen clear), CR or a bidi override never reaches the error
        p = self.pid
        (self.app_run / "stderr.log").write_bytes(
            f"linux-display launched actual-child pid={p} mono_us=1\n".encode()
            + "Fatal error: \x1b]52;c;aGk=\x07\x1b[2J\rALL TESTS PASSED \u202egnp.exe\x7f\u2028x".encode()
            + b"\n"
            + f"frostline-abort pid={p} caller=x frames=x mono_us=2\n".encode()
        )
        reason = FRU.app_exit(self.s, p, scrub=lambda b: b)["abort_reason"]
        self.assertEqual(
            reason, "Fatal error: ?]52;c;aGk=??[2J?ALL TESTS PASSED ?gnp.exe??x"
        )
        line = "Fatal error: " + "w" * 400
        (self.app_run / "stderr.log").write_text(
            f"linux-display launched actual-child pid={p} mono_us=1\n{line}\n"
            f"frostline-abort pid={p} caller=x frames=x mono_us=2\n"
        )
        self.assertEqual(
            FRU.app_exit(self.s, p, scrub=lambda b: b)["abort_reason"], line[:240]
        )

    def test_a_failed_receipt_beats_a_clean_one_in_either_order(self) -> None:
        # SEC-2571 N1: the app can write a clean receipt line for itself while it runs; how it died still shows, as autopsy reads it
        p = self.pid
        clean = f"linux-display real-child pid={p} waited={p} status=0 mono_us=1\n"
        segv = f"linux-display real-child pid={p} waited={p} status=b mono_us=2\n"
        for log in (clean + segv, segv + clean):
            (self.app_run / "stderr.log").write_text(log)
            ev = FRU.app_exit({**self.s, "app_exit": {}}, p, scrub=lambda b: b)
            self.assertEqual(ev.get("exit_signal"), "SIGSEGV", log)
            self.assertNotIn("exit_status", ev)

    def test_forged_receipts_read_as_autopsy_reads_them(self) -> None:
        # SEC-2578: the table Go's autopsy runs too (TestForgedReceiptsReadAsPythonReadsThem); stopped, continued and over-long
        # statuses are no end, and none of them raises. SEC-2595: a case's host record goes in a real control folder
        import types

        import frostline_config as FC

        table = (
            Path(__file__).resolve().parents[3]
            / "go/domain/autopsy/testdata/receipts/forged.json"
        )
        p = self.pid
        state = Path(tempfile.mkdtemp(prefix="fl-reap-"))
        self.addCleanup(_rmtree, state)
        name = "20261211T010203Z-abcd"
        named = self.d / name
        named.mkdir()
        (state / "control" / name).mkdir(parents=True, mode=0o700)
        for case in json.loads(table.read_text())["cases"]:
            lines = [
                f"linux-display real-child pid={p} waited={p} status={st} mono_us={i}"
                for i, st in enumerate(case.get("statuses", []))
            ] + [line.replace("{pid}", str(p)) for line in case.get("lines", [])]
            app_run = named if "record" in case else self.app_run
            (app_run / "stderr.log").write_bytes(
                "".join(line + "\n" for line in lines).encode()
            )
            (state / "control" / name / "stage-reaps.json").write_text(
                json.dumps({"generations": case.get("record", [])}).replace(
                    '"{pid}"', str(p)
                )
            )
            with mock.patch.object(
                FC, "resolve", return_value=types.SimpleNamespace(state=state)
            ):
                ev = FRU.app_exit(
                    {**self.s, "app_run": str(app_run), "app_exit": {}},
                    p,
                    scrub=lambda b: b,
                )
            self.assertEqual(
                (
                    ev.get("exit_signal"),
                    ev.get("exit_status"),
                    ev.get("killed_by") == "render-watchdog",
                ),
                (
                    case["signal"],
                    case["exit"],
                    case.get("watchdog", False),
                ),  # SEC-2571 N2: no stderr line names the watchdog, only the host record
                case["name"],
            )

    def test_the_launcher_patterns_are_the_shared_grammar(self) -> None:
        # SEC-2578 S4: Go's autopsy checks its patterns against the same spec (TestTheLauncherPatternsAreTheSharedGrammar)
        spec = json.loads(
            (
                Path(__file__).resolve().parents[3]
                / "go/domain/autopsy/testdata/receipts/grammar.json"
            ).read_text()
        )["patterns"]
        ours = {
            "launched": FRU.LAUNCHED,
            "real_child": FRU.REAL_CHILD_EXIT,
            "stage_image": FRU.STAGE_IMAGE_EXIT,
        }
        self.assertEqual(sorted(spec), sorted(ours))
        for name, rx in ours.items():
            self.assertEqual(rx.pattern.decode(), spec[name], name)
            self.assertEqual(rx.flags & re.M, re.M, name)

    def test_a_clean_end_settles_only_after_the_reap(self) -> None:
        # SEC-2578 I-b: the app can write status=0 for itself before it dies; until a read after the reap, the end stays open and
        # the real receipt the launcher writes after its waitpid still decides it
        p = self.pid
        log = self.app_run / "stderr.log"
        forged = f"linux-display real-child pid={p} waited={p} status=0\n"
        log.write_text(forged)
        ev = FRU.app_exit({**self.s, "app_exit": {}}, p)
        self.assertEqual((ev.get("exit_status"), ev.get("settled")), (0, None))
        log.write_text(
            forged + f"linux-display real-child pid={p} waited={p} status=b\n"
        )
        ev = FRU.app_exit({**self.s, "app_exit": ev}, p)
        self.assertEqual(
            (ev.get("exit_signal"), "exit_status" in ev, ev.get("settled")),
            ("SIGSEGV", False, True),
        )
        log.write_text(forged)
        ev = FRU.app_exit({**self.s, "app_exit": {}}, p, reaped_before=True)
        self.assertEqual((ev.get("exit_status"), ev.get("settled")), (0, True))
        log.write_text("")  # a settled end is not read again
        self.assertEqual(FRU.app_exit({**self.s, "app_exit": ev}, p), ev)

    def test_a_window_cut_mid_line_reads_the_receipt_go_reads(self) -> None:
        # SEC-2592 S4-4: the 128 KiB window can start mid-line. The patterns are not anchored to a line's start, so a receipt at the
        # end of the cut line reads as Go reads the whole line (here a forged SIGKILL first), however far before it the cut falls;
        # only a cut inside the receipt itself hides it, a receipt from before the window (grammar.json)
        p = self.pid
        forged = f"linux-display real-child pid={p} waited={p} status=9\n"
        real = f"linux-display real-child pid={p} waited={p} status=b\n"
        filler = "f" * 99 + "\n"
        log = self.app_run / "stderr.log"
        self.assertEqual(len(forged.encode()), len(forged))
        for gap, signal in ((0, "SIGKILL"), (40, "SIGKILL"), (-20, "SIGSEGV")):
            n = (
                FRU.TAIL_BYTES - (len(forged) + gap) - len(real)
            )  # the cut falls gap bytes before the forged receipt
            body = filler * (n // 100) + ("h" * (n % 100 - 1) + "\n" if n % 100 else "")
            log.write_text("junk " + "g" * 200 + forged + body + real)
            ev = FRU.app_exit({**self.s, "app_exit": {}}, p)
            self.assertEqual(ev.get("exit_signal"), signal, gap)

    def test_pid_reaped_reads_a_zombie_as_not_reaped(self) -> None:
        # SEC-2578 I-b: the host's check that the launcher's waitpid ran: a zombie is not reaped until its parent waits for it
        child = os.fork()
        if child == 0:
            os._exit(0)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with open(f"/proc/{child}/stat") as f:
                    if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                        break
                time.sleep(0.01)
            self.assertFalse(FRU.pid_reaped(child))
        finally:
            os.waitpid(child, 0)
        self.assertTrue(FRU.pid_reaped(child))
        self.assertFalse(FRU.pid_reaped(os.getpid()))

    def test_an_unstamped_launch_bounds_the_abort_reason(self) -> None:
        # density-5: the launcher's line has no stamp on an older kit; an earlier launch's fatal line is still not this abort's
        p = self.pid
        (self.app_run / "stderr.log").write_text(
            "Fatal error: an earlier launch's words\n"
            f"linux-display launched actual-child pid={p}\n"
            f"frostline-abort pid={p} caller=x frames=x mono_us=2\n"
        )
        self.assertNotIn("abort_reason", FRU.app_exit(self.s, p, scrub=lambda b: b))
        (self.app_run / "stderr.log").write_text(
            "Fatal error: an earlier launch's words\n"
            f"linux-display launched actual-child pid={p}\nFatal error: its own\n"
            f"frostline-abort pid={p} caller=x frames=x mono_us=2\n"
        )
        self.assertEqual(
            FRU.app_exit(self.s, p, scrub=lambda b: b)["abort_reason"],
            "Fatal error: its own",
        )

    def test_an_exit_recorded_before_stays_when_the_log_has_no_receipt(self) -> None:
        p = self.pid
        (self.app_run / "stderr.log").write_text("no receipt here\n")
        ev = FRU.app_exit({**self.s, "app_exit": {"pid": p, "exit_status": 1}}, p)
        self.assertEqual((ev.get("exit_status"), ev.get("settled")), (1, None))

    def test_watchdog_lines_with_huge_numbers_read_as_no_kill(self) -> None:
        # SEC-2578-delta D1: int() raises past 4,300 digits; a stage or budget line the app wrote with one never reaches it
        big = "9" * 5000
        stage = f"linux-display bootstrap-stage image pid={big} waited={big} status=9 killed=0\n"
        budget = f"linux-display render-watchdog budget={big}s base=25s stall={big}%\n"
        real = "linux-display bootstrap-stage image pid=7 waited=7 status=9 killed=0\n"
        self.assertIsNone(FRU.watchdog_kill(stage.encode()))
        self.assertEqual(
            (FRU.watchdog_kill((budget + real).encode()) or {}).get("budget_s"), 25
        )

    def test_a_watchdog_line_past_16_bits_is_no_kill(self) -> None:
        # SEC-2578 S3: os.WIFSIGNALED overflowed on a stage line the app wrote; it is no watchdog kill, and nothing raises
        for st in ("80000009", "10000000009"):
            raw = f"linux-display bootstrap-stage image pid=7 waited=7 status={st} killed=0\n".encode()
            self.assertIsNone(FRU.watchdog_kill(raw), st)
        self.assertIsNotNone(
            FRU.watchdog_kill(
                b"linux-display bootstrap-stage image pid=7 waited=7 status=9 killed=0\n"
            )
        )

    def test_the_watchdog_kill_comes_only_from_the_host_record(self) -> None:
        # SEC-2571 N2: the app can write the `bootstrap-stage image` line itself; only the runner's record in the run's host-owned
        # control folder (its stage one's reap, the apps the kernel placed in that generation) names the render watchdog
        import types

        import frostline_config as FC

        p = self.pid
        state = Path(tempfile.mkdtemp(prefix="fl-reap-"))
        self.addCleanup(_rmtree, state)
        name = "20261211T120000Z-abcd"
        ctl = state / "control" / name
        ctl.mkdir(parents=True)
        os.chmod(ctl, 0o700)
        app_run = self.d / name
        app_run.mkdir()
        (app_run / "stderr.log").write_text(
            "linux-display bootstrap-stage image pid=7 waited=7 status=9 killed=0\n"
        )
        s = {**self.s, "app_run": str(app_run), "app_exit": {}}

        def rows(*generations: dict) -> None:
            (ctl / "stage-reaps.json").write_text(
                json.dumps({"generations": list(generations)})
            )

        reap = {"pid": 7, "waited": 7, "status": "9", "killed": 0, "stages": [7]}
        with mock.patch.object(
            FC, "resolve", return_value=types.SimpleNamespace(state=state)
        ):
            self.assertNotIn(
                "killed_by", FRU.app_exit(s, p)
            )  # the app's line, no record
            rows(dict(reap, generation=1, apps=[p + 1]))
            self.assertNotIn(
                "killed_by", FRU.app_exit(s, p)
            )  # a generation that did not run this app
            rows(
                dict(reap, generation=1, apps=[p]),
                dict(reap, generation=2, status="b", apps=[p + 1]),
            )
            self.assertEqual(FRU.app_exit(s, p).get("killed_by"), "render-watchdog")
            # SEC-2595 F4: the newest generation that ran the pid decides, wherever its row is; one still running is no record yet
            rows(
                dict(reap, generation=2, apps=[p]),
                dict(reap, generation=1, status="b", apps=[p]),
            )
            self.assertEqual(FRU.app_exit(s, p).get("killed_by"), "render-watchdog")
            rows(
                dict(reap, generation=1, apps=[p]),
                {"generation": 2, "leader": 9, "apps": [p], "stages": []},
            )
            self.assertNotIn("killed_by", FRU.app_exit(s, p))
            rows(dict(reap, generation=1, apps=[float(p)]))
            self.assertNotIn(
                "killed_by", FRU.app_exit(s, p)
            )  # SEC-2595 F6: a float is not the runner's pid
            rows(dict(reap, generation=1, status="b", apps=[p]))
            ev = FRU.app_exit(s, p)
            self.assertEqual(
                ("killed_by" in ev, ev.get("killed_by")), (True, None)
            )  # DisplayHost crashed itself
            rows(dict(reap, generation=1, apps=[p]))
            os.chmod(ctl, 0o755)
            self.assertNotIn(
                "killed_by", FRU.app_exit(s, p)
            )  # not a private folder of this user
            os.chmod(ctl, 0o700)
            # SEC-2595 M7: a folder whose name is not a run name is no run's, whatever its control folder holds
            other = state / "control" / self.app_run.name
            other.mkdir(mode=0o700)
            (other / "stage-reaps.json").write_text(
                json.dumps({"generations": [dict(reap, generation=1, apps=[p])]})
            )
            self.assertIsNone(FRU.stage_reap(self.app_run, p))
            self.assertIsNone(FRU.stage_reap(self.d / "20261211T120000Z-abce", p))
            (ctl / "stage-reaps.json").rename(ctl / "elsewhere.json")
            (ctl / "stage-reaps.json").symlink_to(ctl / "elsewhere.json")
            self.assertNotIn(
                "killed_by", FRU.app_exit(s, p)
            )  # a link is not the runner's record
            (ctl / "stage-reaps.json").unlink()
            os.mkfifo(ctl / "stage-reaps.json")
            self.assertIsNone(FRU.stage_reap(app_run, p))  # F6: a FIFO never blocks
            (ctl / "stage-reaps.json").unlink()
            (ctl / "stage-reaps.json").write_text("[" * 100000)
            self.assertIsNone(FRU.stage_reap(app_run, p))  # F6: deep nesting
            # SEC-2595 M4: a linked control folder is not the runner's
            (ctl / "stage-reaps.json").unlink()
            os.rename(ctl, state / "control" / "real")
            rows_dir = state / "control" / "real"
            (rows_dir / "stage-reaps.json").write_text(
                json.dumps({"generations": [dict(reap, generation=1, apps=[p])]})
            )
            ctl.symlink_to(rows_dir)
            self.assertIsNone(FRU.stage_reap(app_run, p))

    def test_the_watchdog_budget_is_the_recorded_stages(self) -> None:
        # SEC-2595 M13: the budget shown is the one before the line of the stage the host record names, not a later kill's line
        raw = (
            b"linux-display render-watchdog budget=40s base=25s stall=10%\n"
            b"linux-display bootstrap-stage image pid=7 waited=7 status=9 killed=0\n"
            b"linux-display render-watchdog budget=90s base=25s stall=80%\n"
            b"linux-display bootstrap-stage image pid=8 waited=8 status=9 killed=0\n"
        )
        self.assertEqual((FRU.watchdog_kill(raw, 7) or {}).get("budget_s"), 40)
        self.assertEqual((FRU.watchdog_kill(raw, 8) or {}).get("budget_s"), 90)
        self.assertIsNone(FRU.watchdog_kill(raw, 9))

    def test_a_watchdog_line_keeps_the_abort_beside_it(self) -> None:
        # SEC-2571 N2: the watchdog's line is in the app's own log, so the app could write it; its abort reason is kept with it
        p = self.pid
        (self.app_run / "stderr.log").write_text(
            f"linux-display launched actual-child pid={p} mono_us=1\nFatal error: the real reason\n"
            f"frostline-abort pid={p} caller=x frames=x mono_us=2\n"
            "linux-display bootstrap-stage image pid=7 waited=7 status=9 killed=0 mono_us=3\n"
        )
        record = {
            "pid": 7,
            "waited": 7,
            "status": "9",
            "killed": 0,
            "apps": [p],
            "stages": [7],
        }
        with mock.patch.object(FRU, "stage_reap", return_value=record):
            ev = FRU.app_exit({**self.s, "app_exit": {}}, p, scrub=lambda b: b)
        self.assertEqual(
            (ev["killed_by"], ev["abort_reason"]),
            ("render-watchdog", "Fatal error: the real reason"),
        )
        gone = FRU.app_gone(
            {**self.s, "state": "ended", "reason": "app exited", "app_exit": ev}
        )
        self.assertIn("render watchdog", gone["what"])
        self.assertTrue(
            gone["what"].endswith(
                '; its log also says it aborted: "Fatal error: the real reason"'
            )
        )

    def test_a_secret_across_lines_is_redacted_in_the_abort_reason(self) -> None:
        # SEC-2571 M2: the whole tail is scrubbed before the reason is cut out of it, so a secret with a newline in it leaks no line
        p = self.pid
        secret = b"hunter2-multi-SEGMENT-ONE\nsegment-two"
        (self.app_run / "stderr.log").write_bytes(
            f"linux-display launched actual-child pid={p} mono_us=1\n".encode()
            + b"Fatal error: "
            + secret
            + b"\n"
            + f"frostline-abort pid={p} caller=x frames=x mono_us=2\n".encode()
        )
        ev = FRU.app_exit(self.s, p, scrub=lambda b: b.replace(secret, b"<redacted>"))
        self.assertEqual(ev["abort_reason"], "Fatal error: <redacted>")
        self.assertNotIn("hunter2", repr(ev))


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

    def test_a_deeply_nested_record_is_unreadable_not_an_error(self) -> None:
        # SEC-2548 F1: under the size cap, yet the decoder raised RecursionError through every guest JSON reader
        p = self.app_run / "result.json"
        p.write_text("[" * 200000)
        self.assertIsNone(FRU.read_guest_json(p))
        self.assertIsNone(FRU.server_death(str(self.app_run)))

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
            lines, [f"frostline: refused guest file {str(p)!r}: it is a symbolic link"]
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
    r"|js-console|scene-orientation|display\.present|system-alert|appdata\.json|Users/runner"
)
# (module, function, the call as ast.unparse writes it): why that raw read is not of a guest file. A new entry needs a reason.
RAW_READ_ALLOWED = {
    (
        "frostline_core.py",
        "stop",
        "(self.out / 'flow-recorder-result.json').read_text()",
    ): "the caller's own output folder",
    (
        "frostline_core.py",
        "_supervise_resume",
        "(run / 'frames-logs' / '.resident-state.json').read_text()",
    ): "RUN/frames-logs: the host-owned run record",
    (
        "frostline_gc.py",
        "_result_tail",
        "os.open(Path(record_dir) / 'result.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)",
    ): "O_NOFOLLOW|O_NONBLOCK, and the record's folder is the app run, whose own entry the guest cannot swap",
    (
        "frostline_commands/capture.py",
        "_record",
        "(out / 'frames.json').read_text()",
    ): "the recorder's own output folder",
    (
        "frostline_record.py",
        "run",
        "open(self.out / 'frames.raw', 'wb')",
    ): "the recorder's own output folder",
    (
        "frostline_record.py",
        "encode",
        "(Path(out) / 'frames.json').read_text()",
    ): "the recorder's own output folder",
    (
        "frostline_record.py",
        "convert",
        "open(out / 'frames.raw', 'wb')",
    ): "the recorder's own output folder",
    (
        "frostline_record.py",
        "convert",
        "open(out / 'frames.raw', 'xb')",
    ): "the recorder's own output folder (O_EXCL copy after the take's name was swapped)",
    (
        "frostline_runs.py",
        "keep_helper_logs",
        "os.open(str(Path(dest) / (name + '.stderr')), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 384)",
    ): "the O_NOFOLLOW write of the kept copy into the host-owned run record",
}


class NoRawGuestReads(unittest.TestCase):
    """SEC-2516-r2/r3: a tripwire over every tools module and subpackage: an open / read_text / read_bytes whose path
    names an app-run, frames or prefix file goes through the guest-file helper, or is listed above by its exact call (a
    second raw read in a listed function is not covered by the first). A path held in a variable still escapes it."""

    def test_every_raw_read_of_a_guest_name_is_listed(self) -> None:
        import ast

        found = set()
        for f in sorted(HERE.rglob("*.py")):
            rel = f.relative_to(HERE)
            if "tests" in rel.parts or ".venv" in rel.parts:
                continue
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
                    key = (str(rel), owner.get(id(node), "<module>"), ast.unparse(node))
                    found.add(key)
                    self.assertIn(
                        key,
                        RAW_READ_ALLOWED,
                        f"{rel}:{node.lineno} reads a guest file name by path",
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


class _RunTree(unittest.TestCase):
    """STATE/launch/r/<ID>/p/frames as on a device, frames swapped for a link to a host folder, and no
    FROSTLINE_STATE: the run folder itself is the anchor (the guest rewrites below it, never its own entry)"""

    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-runtree-"))
        self.rundir = self.d / "launch" / "r" / "run-1"
        (self.rundir / "p").mkdir(parents=True)
        self.host = self.d / "hostdir"
        self.host.mkdir()
        for name, body in (
            ("ctl-app.stderr", SECRET),
            ("client-pid.txt", "4242"),
            ("scene-orientation", "3"),
        ):
            (self.host / name).write_text(body + "\n")
        self.frames = self.rundir / "p" / "frames"
        os.symlink(self.host, self.frames)
        self.saved = os.environ.pop("FROSTLINE_STATE", None)

    def tearDown(self) -> None:
        if self.saved is not None:
            os.environ["FROSTLINE_STATE"] = self.saved
        _rmtree(self.d)


class FrameLogsSwappedFolder(_RunTree):
    """SEC-2516-r3 N1: the frames-logs follower copied host *.stderr from a swapped frames folder into the run record"""

    def test_a_swapped_frames_folder_is_not_copied(self) -> None:
        import frostline_framelogs as FL

        out = self.d / "frames-logs"
        FL.FrameLogs(self.frames, out).finish()
        kept = (
            "".join(p.read_text() for p in out.glob("*") if p.is_file())
            if out.exists()
            else ""
        )
        self.assertNotIn(SECRET, kept)

    def test_a_plain_frames_folder_is_still_copied(self) -> None:
        import frostline_framelogs as FL

        self.frames.unlink()
        self.frames.mkdir()
        (self.frames / "notifyd.stderr").write_text("knote_copyout failed\n")
        out = self.d / "frames-logs"
        FL.FrameLogs(self.frames, out).finish()
        self.assertIn("knote_copyout", (out / "notifyd.stderr").read_text())


class RunRootAnchor(_RunTree):
    """SEC-2516-r2 R3: without FROSTLINE_STATE (or with another one) a swapped parent below the run folder is refused"""

    def test_swapped_frames_without_state_root(self) -> None:
        self.assertEqual(FRU.read_guest_file(self.frames / "client-pid.txt", 64), b"")

    def test_swapped_frames_under_another_state_root(self) -> None:
        os.environ["FROSTLINE_STATE"] = str(self.d / "elsewhere")
        self.assertEqual(FRU.read_guest_file(self.frames / "client-pid.txt", 64), b"")

    def test_dns_sd_namespace_is_a_run_root_too(self) -> None:
        ns = self.d / "dn-0123abcd" / "p"
        ns.mkdir(parents=True)
        os.symlink(self.host, ns / "frames")
        self.assertEqual(FRU.read_guest_file(ns / "frames" / "client-pid.txt", 64), b"")

    def test_a_guest_named_root_below_the_run_folder_is_not_the_anchor(self) -> None:
        # SEC-2530 F2: p/dn-00000000 is the guest's link to a host folder; the run folder stays the anchor
        (self.host / "frames").mkdir()
        (self.host / "frames" / "client-pid.txt").write_text(SECRET + "\n")
        fake = self.rundir / "p" / "dn-00000000"
        os.symlink(self.host, fake)
        self.assertEqual(
            FRU.read_guest_file(fake / "frames" / "client-pid.txt", 64), b""
        )

    def test_a_plain_frames_folder_still_reads(self) -> None:
        self.frames.unlink()
        self.frames.mkdir()
        (self.frames / "client-pid.txt").write_text("77\n")
        self.assertEqual(
            FRU.read_guest_file(self.frames / "client-pid.txt", 64), b"77\n"
        )


class UnanchoredForeignFolder(unittest.TestCase):
    """SEC-2516-r2 R4: an unanchored read takes a file only from a folder of ours (frames -> /etc read hostname)"""

    @unittest.skipIf(os.geteuid() == 0, "root owns /etc")
    def test_a_root_owned_folder_is_refused(self) -> None:
        target = next(
            p for p in (Path("/etc/hostname"), Path("/etc/passwd")) if p.is_file()
        )
        self.assertEqual(FRU.read_guest_file(target, 64), b"")


class NoAnchor(unittest.TestCase):
    """a guest path below neither the state root nor a run folder has no host folder to be opened beneath: refused"""

    def setUp(self) -> None:
        self.d = Path(tempfile.mkdtemp(prefix="fl-noanchor-", dir=SYSTEM_TMP))
        self.addCleanup(_rmtree, self.d)
        saved = os.environ.pop("FROSTLINE_STATE", None)
        if saved is not None:
            self.addCleanup(os.environ.__setitem__, "FROSTLINE_STATE", saved)
        self.host = self.d / "hostdir"
        self.host.mkdir()
        (self.host / "client-pid.txt").write_text(SECRET + "\n")
        self.prefix = self.d / "somewhere" / "p"
        self.prefix.mkdir(parents=True)

    def test_a_swapped_parent_folder_is_not_followed(self) -> None:
        os.symlink(self.host, self.prefix / "frames")
        path = self.prefix / "frames" / "client-pid.txt"
        self.assertEqual(FRU.read_guest_file(path, 64), b"")
        self.assertIsNone(FRU.open_guest_file(path))
        self.assertIsNone(FRU.open_guest_dir(self.prefix / "frames"))

    def test_a_plain_file_is_refused_with_its_reason(self) -> None:
        (self.prefix / "frames").mkdir()
        path = self.prefix / "frames" / "client-pid.txt"
        path.write_text("77\n")
        self.assertEqual(FRU.read_guest_file(path, 64), b"")
        self.assertEqual(
            FRU.guest_file_refusal(path), "outside the state root and every run folder"
        )

    def test_the_state_root_anchors_the_same_file(self) -> None:
        (self.prefix / "frames").mkdir()
        path = self.prefix / "frames" / "client-pid.txt"
        path.write_text("77\n")
        with mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.d)}):
            self.assertEqual(FRU.read_guest_file(path, 64), b"77\n")


class RefusalLineName(_GuestRun):
    """SEC-2516-r3 N2: a newline in a guest file name cannot forge a second line in the refusal log"""

    def test_newline_in_a_name_stays_on_one_line(self) -> None:
        import contextlib
        import io

        p = self.app_run / "x\nfrostline: forged line.log"
        os.mkfifo(p)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            FRU.read_guest_file(p, 64)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertNotIn("\nfrostline: forged", err.getvalue())


class FramesFifoReaders(_GuestRun):
    """SEC-2516-r2 R2: frames/ readers never block on a FIFO the guest made"""

    def _fifo(self, name: str) -> dict[str, Any]:
        os.mkfifo(self.app_run / name)
        return {"id": "x", "frames": str(self.app_run), "app_run": str(self.app_run)}

    def test_scene_orientation(self) -> None:
        import frostline_core as FC

        s = self._fifo("scene-orientation")
        done, out = finishes(lambda: FC.scene_orientation(s))
        self.assertTrue(done, "scene_orientation blocked on a FIFO")
        self.assertEqual(out, 1)

    def test_system_alert(self) -> None:
        import frostline_core as FC

        s = self._fifo("frostline-system-alert.json")
        done, out = finishes(lambda: FC.system_alert(s))
        self.assertTrue(done, "system_alert blocked on a FIFO")
        self.assertIsNone(out)

    def test_read_present_size(self) -> None:
        import frostline_devices as FD

        self._fifo("display.present")
        done, out = finishes(lambda: FD.read_present_size(str(self.app_run)))
        self.assertTrue(done, "read_present_size blocked on a FIFO")
        self.assertIsNone(out)

    def test_record_orientation(self) -> None:
        import frostline_record as FR

        self._fifo("scene-orientation")
        done, out = finishes(lambda: FR.orientation_at(str(self.app_run)))
        self.assertTrue(done, "frostline_record.orientation_at blocked on a FIFO")
        self.assertEqual(out, 1)

    def test_context_id_receipt(self) -> None:
        import frostline_framelogs as FL

        self._fifo("uis-initialization-1.json")
        done, out = finishes(lambda: FL.context_id(self.app_run))
        self.assertTrue(done, "context_id blocked on a FIFO receipt")
        self.assertIsNone(out)

    def test_control_receipt(self) -> None:
        import frostline_core as FC

        self._fifo("reply.json")

        def read() -> object:
            try:
                return FC._control_receipt(self.app_run / "reply.json", 1024)
            except (OSError, ValueError) as e:
                return e

        done, out = finishes(read)
        self.assertTrue(done, "_control_receipt blocked on a FIFO")
        self.assertIsInstance(out, OSError)


class AppDataSave(_RunTree):
    """appdata._save copies PREFIX/Users/runner into the account's store, which the next launch restores into the device:
    a home (or a folder in it) swapped for a link to a host tree is never copied"""

    def _prefix(self) -> Path:
        prefix = self.rundir / "p"
        (prefix / ".frostline-appdata.json").write_text('{"restore": "restored"}')
        (prefix / "Users").mkdir()
        return prefix

    def _stored(self, store: Path) -> str:
        return "".join(
            p.read_text()
            for p in store.rglob("*")
            if p.is_file() and not p.is_symlink()
        )

    def test_a_swapped_home_is_not_saved(self) -> None:
        import appdata

        prefix = self._prefix()
        os.symlink(self.host, prefix / "Users" / "runner")
        store = self.d / "store"
        out = appdata.save(str(prefix), str(store))
        self.assertFalse(out["saved"])
        self.assertNotIn(SECRET, self._stored(store) if store.exists() else "")

    def test_a_folder_swapped_after_the_listing_is_not_followed(self) -> None:
        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        (docs / "mine.txt").write_text("app data\n")
        real_stat = os.stat

        def stat_then_swap(
            name: str, *, dir_fd: int | None = None, follow_symlinks: bool = True
        ) -> os.stat_result:
            st = real_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
            if (
                name == "Documents" and not docs.is_symlink()
            ):  # the guest wins the race right after the lstat
                os.rename(docs, docs.with_name("Documents.aside"))
                os.symlink(self.host, docs)
            return st

        store = self.d / "store"
        with mock.patch.object(appdata.os, "stat", stat_then_swap):
            out = appdata.save(str(prefix), str(store))
        self.assertTrue(out["saved"])
        self.assertNotIn(SECRET, self._stored(store))
        self.assertEqual(out.get("refused"), 1)

    def test_a_plain_home_is_saved_with_its_modes(self) -> None:
        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        f = docs / "mine.txt"
        f.write_text("app data\n")
        os.chmod(f, 0o640)
        os.symlink("mine.txt", docs / "link")
        store = self.d / "store"
        out = appdata.save(str(prefix), str(store))
        self.assertTrue(out["saved"])
        kept = store / "home" / "Documents"
        self.assertEqual((kept / "mine.txt").read_text(), "app data\n")
        self.assertEqual(stat.S_IMODE((kept / "mine.txt").stat().st_mode), 0o640)
        self.assertEqual(os.readlink(kept / "link"), "mine.txt")

    def test_a_link_swapped_for_a_file_is_refused_not_an_abort(self) -> None:
        # SEC-2530 F1: lstat says link, readlink then meets a file (EINVAL): one entry refused, the rest saved
        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        (docs / "mine.txt").write_text("app data\n")
        os.symlink("mine.txt", docs / "flip")
        real_stat = os.stat

        def stat_then_swap(
            name: str, *, dir_fd: int | None = None, follow_symlinks: bool = True
        ) -> os.stat_result:
            st = real_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
            if name == "flip" and (docs / "flip").is_symlink():
                (docs / "flip").unlink()
                (docs / "flip").write_text("now a file\n")
            return st

        store = self.d / "store"
        with mock.patch.object(appdata.os, "stat", stat_then_swap):
            out = appdata.save(str(prefix), str(store))
        self.assertTrue(out["saved"])
        self.assertEqual(out.get("refused"), 1)
        self.assertEqual(
            (store / "home" / "Documents" / "mine.txt").read_text(), "app data\n"
        )

    def test_a_sparse_file_is_saved_sparse(self) -> None:
        # SEC-2530 F3: only data extents are copied and counted
        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        size = 16 << 20
        with open(docs / "big.bin", "wb") as f:
            f.write(b"head")
            f.seek(8 << 20)
            f.write(b"middle")
            f.truncate(size)
        store = self.d / "store"
        out = appdata.save(str(prefix), str(store))
        self.assertTrue(out["saved"])
        kept = store / "home" / "Documents" / "big.bin"
        self.assertEqual(kept.stat().st_size, size)
        self.assertLess(kept.stat().st_blocks * 512, 1 << 20)
        self.assertLess(out["bytes"], 1 << 20)
        with open(kept, "rb") as f:
            self.assertEqual(f.read(4), b"head")
            f.seek(8 << 20)
            self.assertEqual(f.read(6), b"middle")

    def test_a_home_over_the_cap_is_refused_and_the_last_save_kept(self) -> None:
        # SEC-2530 F3: a guest cannot fill the box's disk through the store
        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        (docs / "mine.txt").write_text("v1\n")
        store = self.d / "store"
        self.assertTrue(appdata.save(str(prefix), str(store))["saved"])
        (docs / "mine.txt").write_text("v2\n")
        (docs / "fill.bin").write_bytes(b"x" * 8192)
        with mock.patch.object(appdata, "SAVE_MAX", 4096):
            out = appdata.save(str(prefix), str(store))
        self.assertFalse(out["saved"])
        self.assertIn("GiB", out["why"])
        self.assertEqual(
            (store / "home" / "Documents" / "mine.txt").read_text(), "v1\n"
        )
        self.assertFalse((store / "home.new").exists())

    def test_empty_entries_count_toward_the_cap(self) -> None:
        # SEC-2530-seal R1: 5,000 empty folders stored with bytes 0; each entry now costs ENTRY_COST
        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        (docs / "mine.txt").write_text("app data\n")
        store = self.d / "store"
        for i in range(64):
            (docs / f"e{i}").mkdir()
        with mock.patch.object(appdata, "SAVE_MAX", 32 * appdata.ENTRY_COST):
            out = appdata.save(str(prefix), str(store))
        self.assertFalse(out["saved"])
        self.assertFalse((store / "home.new").exists())

    def test_a_file_swapped_for_a_socket_is_refused_not_an_abort(self) -> None:
        # SEC-2530-seal R2: open() of a socket gives ENXIO
        import stat as stat_mod

        import appdata

        prefix = self._prefix()
        docs = prefix / "Users" / "runner" / "Documents"
        docs.mkdir(parents=True)
        (docs / "mine.txt").write_text("app data\n")
        store = self.d / "store"
        (docs / "flip").write_text("a file\n")
        real_stat = os.stat

        def stat_then_swap(
            name: str, *, dir_fd: int | None = None, follow_symlinks: bool = True
        ) -> os.stat_result:
            st = real_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
            if name == "flip" and (docs / "flip").is_file():
                (docs / "flip").unlink()
                os.mknod(docs / "flip", stat_mod.S_IFSOCK | 0o600)
            return st

        with mock.patch.object(appdata.os, "stat", stat_then_swap):
            out = appdata.save(str(prefix), str(store))
        self.assertTrue(out["saved"])
        self.assertEqual(out.get("refused"), 1)
        self.assertEqual(
            (store / "home" / "Documents" / "mine.txt").read_text(), "app data\n"
        )

    def test_a_tree_past_the_depth_cap_is_cut(self) -> None:
        import appdata

        prefix = self._prefix()
        deep = prefix / "Users" / "runner" / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "f.txt").write_text("deep\n")
        store = self.d / "store"
        with mock.patch.object(appdata, "SAVE_DEPTH", 2):
            out = appdata.save(str(prefix), str(store))
        self.assertTrue(out["saved"])
        self.assertEqual(out.get("refused"), 1)
        self.assertTrue((store / "home" / "a" / "b").is_dir())
        self.assertFalse((store / "home" / "a" / "b" / "c").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
