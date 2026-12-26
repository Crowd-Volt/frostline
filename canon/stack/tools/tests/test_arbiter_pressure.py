"""density-2x: the arbiter's report of what a member's own slice says (PSI + memory.events), over a fake cgroup tree: the
parsers, the hour kept, the warning rule and its edges, a kernel without PSI, the tick's sampling pass and `slot.status`.
Run: python3 -m unittest canon/stack/tools/tests/test_arbiter_pressure.py"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_arbiter as ARB  # noqa: E402
import test_arbiter as T  # noqa: E402

UID = 4242
T0 = 1_000_000.0
GIB = 1 << 30


def psi(a10: float, a60: float) -> str:
    return (
        f"some avg10={a10:.2f} avg60={a60:.2f} avg300=0.00 total=1\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
    )


def write_slice(
    root: str,
    uid: int = UID,
    *,
    cur: int = 4 * GIB,
    high: str = str(5 * GIB),
    ev: int = 0,
    mem: tuple[float, float] | None = (0.0, 0.0),
    io: tuple[float, float] | None = (0.0, 0.0),
) -> None:
    base = os.path.join(root, f"user-{uid}.slice")
    os.makedirs(base, exist_ok=True)
    files = {
        "memory.current": f"{cur}\n",
        "memory.high": f"{high}\n",
        "memory.events": f"low 0\nhigh {ev}\nmax 0\noom 0\noom_kill 0\n",
    }
    if mem is not None:
        files["memory.pressure"] = psi(*mem)
    if io is not None:
        files["io.pressure"] = psi(*io)
    for name in ("memory.pressure", "io.pressure"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(base, name))
    for name, text in files.items():
        Path(base, name).write_text(text)


@contextlib.contextmanager
def tree() -> Generator[tuple[str, str]]:
    with tempfile.TemporaryDirectory() as d:
        cg, hist = os.path.join(d, "cg"), os.path.join(d, "pressure")
        os.makedirs(cg)
        yield cg, hist


class Pressure(unittest.TestCase):
    def of(self, cg: str, hist: str, now: float) -> dict:
        got = ARB.pressure_of(UID, now, hist, cg)
        assert got is not None
        return got

    def test_the_kernels_files_are_read(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg, ev=7, mem=(3.5, 2.0), io=(30.0, 12.0))
            s = ARB.pressure_sample(UID, T0, cg)
            assert s is not None
            self.assertEqual(
                (
                    s["cur"],
                    s["high"],
                    s["ev"],
                    s["mem10"],
                    s["mem60"],
                    s["io10"],
                    s["io60"],
                ),
                (4 * GIB, 5 * GIB, 7, 3.5, 2.0, 30.0, 12.0),
            )

    def test_no_slice_is_no_report(self) -> None:
        with tree() as (cg, hist):
            self.assertIsNone(ARB.pressure_of(UID, T0, hist, cg))
            self.assertFalse(ARB.pressure_record(UID, T0, hist, cg))

    def test_memory_high_max_is_no_limit_and_a_kernel_without_psi_says_so(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg, high="max", mem=None, io=None)
            got = self.of(cg, hist, T0)
            self.assertIsNone(got["memory_high"])
            self.assertFalse(got["psi"])
            self.assertEqual(got["warn"], "")

    def test_a_calm_slice_does_not_warn(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg, ev=0, io=(2.0, 1.0))
            ARB.pressure_record(UID, T0, hist, cg)
            write_slice(cg, ev=0, io=(2.0, 1.0))
            got = self.of(cg, hist, T0 + 60)
            self.assertEqual(
                (got["warn"], got["high_events_5m"], got["samples"]), ("", 0, 1)
            )
            self.assertTrue(got["psi"])

    def test_a_hit_of_the_slices_max_counts_like_one_of_its_high(self) -> None:
        """DESIGN-mem-borrow: a member slice has no MemoryHigh any more; a member alone at the cap hits `max`."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "memory.events")
            with open(path, "w") as f:
                f.write("low 0\nhigh 3\nmax 4\noom 0\noom_kill 0\n")
            self.assertEqual(ARB._events_high(path), 7)
            self.assertIsNone(ARB._events_high(os.path.join(d, "none")))

    def test_the_rule_needs_both_memory_high_hits_and_stall_over_the_line(self) -> None:
        # hits without stall, and stall without hits, are numbers and no warning
        for hits, level, warns in (
            (5, ARB.PRESSURE_WARN_PCT - 0.1, False),
            (5, ARB.PRESSURE_WARN_PCT, True),
            (0, 90.0, False),
            (1, 46.0, True),
        ):
            with self.subTest(hits=hits, level=level), tree() as (cg, hist):
                write_slice(cg, ev=10, io=(0.0, 0.0))
                ARB.pressure_record(UID, T0, hist, cg)
                write_slice(cg, ev=10 + hits, io=(level, level))
                got = self.of(cg, hist, T0 + 60)
                self.assertEqual(bool(got["warn"]), warns, got)
                self.assertEqual(got["high_events_5m"], hits)
                if warns:
                    self.assertIn("disk reads", got["warn"])
                    self.assertIn("run fewer devices", got["warn"])

    def test_the_worse_of_memory_and_io_is_named(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg, ev=1)
            ARB.pressure_record(UID, T0, hist, cg)
            write_slice(cg, ev=3, mem=(60.0, 55.0), io=(10.0, 8.0))
            got = self.of(cg, hist, T0 + 60)
            self.assertIn("memory reclaim stalled 55%", got["warn"])
            self.assertEqual(got["peak_avg60_1h"], 55.0)

    def test_hits_older_than_five_minutes_do_not_count(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg, ev=1)
            ARB.pressure_record(UID, T0, hist, cg)
            write_slice(cg, ev=9, io=(80.0, 80.0))
            ARB.pressure_record(UID, T0 + 60, hist, cg)
            write_slice(cg, ev=9, io=(80.0, 80.0))  # the count has not moved since
            got = self.of(cg, hist, T0 + ARB.PRESSURE_WINDOW_S + 120)
            self.assertEqual(got["high_events_5m"], 0)
            self.assertEqual(got["warn"], "")
            self.assertEqual(got["peak_avg60_1h"], 80.0)  # the hour still remembers it

    def test_an_hour_is_kept_and_no_more(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg)
            for i in range(80):
                ARB.pressure_record(UID, T0 + i * ARB.PRESSURE_EVERY_S, hist, cg)
            rows = json.loads(Path(hist, f"{UID}.json").read_text())
            self.assertEqual(len(rows), ARB.PRESSURE_KEEP_S // ARB.PRESSURE_EVERY_S)
            self.assertEqual(rows[-1]["t"], T0 + 79 * ARB.PRESSURE_EVERY_S)
            # a reader two hours later sees none of it
            self.assertEqual(ARB.pressure_history(UID, T0 + 80 * 60 + 7200, hist), [])

    def test_a_damaged_history_is_no_history(self) -> None:
        with tree() as (cg, hist):
            os.makedirs(hist)
            for text in ("not json", "{}", '[1, "x", {"t": "no"}]'):
                Path(hist, f"{UID}.json").write_text(text)
                self.assertEqual(ARB.pressure_history(UID, T0, hist), [])


def slot_table(d: str, uids: list[int]) -> str:
    """a slot table in D where each of UIDS holds one live slot (this process)"""
    sd = os.path.join(d, "slots")
    for u in uids:
        os.makedirs(os.path.join(sd, str(u)), exist_ok=True)
        Path(sd, str(u), "dev").write_text(
            json.dumps(
                {
                    "uid": u,
                    "device": "d",
                    "pid": os.getpid(),
                    "start": ARB.N.start_time(os.getpid()),
                }
            )
        )
    return sd


class Sweep(unittest.TestCase):
    def slots(self, d: str, uids: list[int]) -> str:
        return slot_table(d, uids)

    def test_only_members_that_hold_a_slot_are_sampled_and_the_rest_age_out(
        self,
    ) -> None:
        with tree() as (cg, hist), tempfile.TemporaryDirectory() as d:
            write_slice(cg, UID)
            write_slice(cg, UID + 1)
            slots = self.slots(d, [UID])
            self.assertEqual(ARB.pressure_sweep(T0, hist, slots, cg), 1)
            self.assertTrue(os.path.exists(os.path.join(hist, f"{UID}.json")))
            self.assertFalse(os.path.exists(os.path.join(hist, f"{UID + 1}.json")))
            # the member's devices end: its hour stays for an hour, then the file goes
            empty = self.slots(tempfile.mkdtemp(dir=d), [])
            ARB.pressure_sweep(T0 + 600, hist, empty, cg)
            self.assertTrue(os.path.exists(os.path.join(hist, f"{UID}.json")))
            ARB.pressure_sweep(T0 + 4000, hist, empty, cg)
            self.assertFalse(os.path.exists(os.path.join(hist, f"{UID}.json")))

    def test_the_tick_samples_once_a_minute_on_a_team_box_only(self) -> None:
        with tree() as (cg, hist), tempfile.TemporaryDirectory() as d:
            slots = self.slots(d, [UID])
            write_slice(cg)
            with T.box(None):
                self.assertFalse(ARB.pressure_due(T0, hist))
            with T.box(T.doc({T.MYNAME: T.member()})):
                self.assertTrue(ARB.pressure_due(T0, hist))
                ARB.pressure_sweep(T0, hist, slots, cg)
                self.assertFalse(ARB.pressure_due(T0 + 30, hist))
                self.assertTrue(ARB.pressure_due(T0 + 60, hist))

    def test_a_writers_crash_temp_file_is_swept_once_stale(self) -> None:
        with tree() as (cg, hist), tempfile.TemporaryDirectory() as d:
            write_slice(cg, UID)
            os.makedirs(hist)
            old, fresh = Path(hist, f"{UID}.json.111"), Path(hist, f"{UID}.json.222")
            old.write_text("[")
            fresh.write_text("[")
            os.utime(old, (T0 - 120, T0 - 120))
            os.utime(fresh, (T0 - 5, T0 - 5))
            ARB.pressure_sweep(T0, hist, self.slots(d, [UID]), cg)
            self.assertEqual((old.exists(), fresh.exists()), (False, True))


class NsdTick(unittest.TestCase):
    """REV-2238 finding 2: the namespace service's tick is what samples; without it the warning can never fire."""

    def setUp(self) -> None:
        import frostline_nsd

        self.N = frostline_nsd
        self.none = os.path.join(tempfile.gettempdir(), "no-such-frostline-file")
        copy = mock.patch.object(self.N, "RESOLVER_COPY", self.none)
        copy.start()
        self.addCleanup(copy.stop)

    def paths(self, cg: str, hist: str, slots: str) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        for name, value in (
            ("BUILD_LEASE", self.none),
            ("CGROUP_USERS", cg),
            ("PRESSURE_DIR", hist),
            ("SLOTS_DIR", slots),
        ):
            stack.enter_context(mock.patch.object(ARB, name, value))
        stack.enter_context(mock.patch.object(ARB, "limits_due", return_value=False))
        return stack

    def test_a_tick_is_due_for_the_pressure_minute_alone(self) -> None:
        with (
            mock.patch.object(self.N, "forwards_guarded", return_value=False),
            mock.patch.object(ARB, "limits_due", return_value=False),
            mock.patch.object(ARB, "BUILD_LEASE", self.none),
        ):
            with mock.patch.object(ARB, "pressure_due", return_value=True):
                self.assertTrue(self.N.tick_due())
            with mock.patch.object(ARB, "pressure_due", return_value=False):
                self.assertFalse(self.N.tick_due())
                self.assertTrue(self.N.tick_due(force=True))

    def test_a_team_box_ticks_every_time_its_ceilings_follow_what_members_hold(
        self,
    ) -> None:
        with (
            mock.patch.object(ARB, "limits_due", return_value=True),
            mock.patch.object(ARB, "BUILD_LEASE", self.none),
            mock.patch.object(ARB, "pressure_due", return_value=False),
        ):
            self.assertTrue(self.N.tick_due())

    def test_the_fast_check_runs_the_tick_only_for_a_member_close_to_a_ceiling(
        self,
    ) -> None:
        with mock.patch.object(ARB, "limits_due", return_value=True):
            with mock.patch.object(ARB, "ceiling_short", return_value=True):
                self.assertTrue(self.N.short_due())
            with mock.patch.object(ARB, "ceiling_short", return_value=False):
                self.assertFalse(self.N.short_due())
            with mock.patch.object(ARB, "ceiling_short", side_effect=OSError("cgroup")):
                self.assertFalse(
                    self.N.short_due()
                )  # the 30 s tick makes them all again
        with (
            mock.patch.object(ARB, "limits_due", return_value=False),
            mock.patch.object(ARB, "ceiling_short") as short,
        ):
            self.assertFalse(self.N.short_due())  # a personal box reads nothing
            short.assert_not_called()

    def test_the_main_loop_tells_systemd_it_is_alive_and_fair_shares_is_roots(
        self,
    ) -> None:
        """SEC-2425-r2 MEDIUM-1: the unit's watchdog ends a stalled loop; a service that ends by a failure puts the shares back."""
        import socket
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "notify")
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.bind(path)
                with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": path}):
                    self.N.notify(b"WATCHDOG=1")
                self.assertEqual(s.recv(64), b"WATCHDOG=1")
        with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": ""}):
            self.N.notify(b"WATCHDOG=1")  # not started by systemd: nothing to tell
        with mock.patch.object(ARB, "fair_shares") as fair:
            with mock.patch.object(self.N.os, "geteuid", return_value=1000):
                self.assertEqual(self.N.main(["fair-shares"]), 2)
            fair.assert_not_called()
            with mock.patch.object(self.N.os, "geteuid", return_value=0):
                self.assertEqual(self.N.main(["fair-shares"]), 0)
            fair.assert_called_once_with()

    def test_a_failing_reconcile_does_not_stop_the_sampling(self) -> None:
        with (
            mock.patch.object(ARB, "reconcile", side_effect=OSError("apply_slice")),
            mock.patch.object(ARB, "pressure_due", return_value=True),
            mock.patch.object(ARB, "pressure_sweep") as sweep,
            mock.patch.object(self.N, "guard_forwards"),
            mock.patch.object(self.N, "keep_table"),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.N.tick_work(now=lambda: T0)
        sweep.assert_called_once_with(T0)
        self.assertIn("tick: reconcile: OSError", err.getvalue())

    def test_tick_forks_the_worker_when_only_the_pressure_minute_is_due(self) -> None:
        class Exited(Exception):
            pass

        def exit_(code: int) -> None:
            raise Exited(code)

        with (
            mock.patch.object(ARB, "limits_due", return_value=False),
            mock.patch.object(ARB, "BUILD_LEASE", self.none),
            mock.patch.object(ARB, "pressure_due", return_value=True),
            mock.patch.object(self.N, "tick_work") as work,
            mock.patch.object(self.N.os, "fork", return_value=0),
            mock.patch.object(self.N.os, "_exit", side_effect=exit_),
            mock.patch.object(self.N.signal, "signal"),
            self.assertRaises(Exited),
        ):
            self.N.tick(
                {}
            )  # the child's side of the fork: it runs the work, then exits
        work.assert_called_once_with(False)
        workers: dict[int, int] = {}
        with (
            mock.patch.object(ARB, "limits_due", return_value=False),
            mock.patch.object(ARB, "BUILD_LEASE", self.none),
            mock.patch.object(ARB, "pressure_due", return_value=True),
            mock.patch.object(self.N.os, "fork", return_value=4242),
        ):
            self.N.tick(workers)  # the parent's side: the worker is recorded for reap()
        self.assertEqual(workers, {4242: 0})

    def test_two_ticks_of_a_stalled_slice_warn_in_slot_status(self) -> None:
        # the whole path with no fork: due -> sample -> due a minute later -> sample -> slot.status words the warning
        with tree() as (cg, hist), tempfile.TemporaryDirectory() as d:
            slots = slot_table(d, [T.ME])
            with (
                T.box(T.doc({T.MYNAME: T.member()})),
                self.paths(cg, hist, slots),
                mock.patch.object(ARB, "reconcile"),
                mock.patch.object(self.N, "forwards_guarded", return_value=False),
                mock.patch.object(self.N, "keep_table"),
            ):  # box first: it sets paths too
                write_slice(cg, T.ME, ev=1)
                self.assertTrue(self.N.tick_due(now=lambda: T0))
                self.N.tick_work(now=lambda: T0)
                self.assertFalse(self.N.tick_due(now=lambda: T0 + 30))
                write_slice(cg, T.ME, ev=4, io=(70.0, 60.0))
                self.assertTrue(self.N.tick_due(now=lambda: T0 + 60))
                self.N.tick_work(now=lambda: T0 + 60)
                with mock.patch("time.time", return_value=T0 + 60):
                    status = ARB.op_slot_status(None, T.peer(), {}, [])
            self.assertIn("re-reading files", status["pressure"]["warn"])


class SlotStatus(unittest.TestCase):
    def test_slot_status_carries_the_callers_own_report(self) -> None:
        with tree() as (cg, hist):
            write_slice(cg, T.ME, ev=1)
            ARB.pressure_record(T.ME, T0, hist, cg)
            write_slice(cg, T.ME, ev=4, io=(70.0, 60.0))
            with (
                T.box(T.doc({T.MYNAME: T.member()})),
                mock.patch.object(ARB, "CGROUP_USERS", cg),
                mock.patch.object(ARB, "PRESSURE_DIR", hist),
                mock.patch("time.time", return_value=T0 + 60),
            ):
                status = ARB.op_slot_status(None, T.peer(), {}, [])
            self.assertTrue(status["free"])
            self.assertEqual(status["pressure"]["high_events_5m"], 3)
            self.assertIn("re-reading files", status["pressure"]["warn"])
            # sums of the caller's own slice only: nothing names another account
            self.assertNotIn(str(UID), json.dumps(status))

    def test_an_account_with_no_slice_has_no_pressure_key(self) -> None:
        with tree() as (cg, hist):
            with (
                T.box(T.doc({T.MYNAME: T.member()})),
                mock.patch.object(ARB, "CGROUP_USERS", cg),
                mock.patch.object(ARB, "PRESSURE_DIR", hist),
            ):
                self.assertNotIn("pressure", ARB.op_slot_status(None, T.peer(), {}, []))


if __name__ == "__main__":
    unittest.main()
