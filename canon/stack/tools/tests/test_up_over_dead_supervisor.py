"""Lab 5 case 5B (also on sealed 4.38.6): a supervisor killed mid-up after run.sh started, then `up` again with no `down`,
left run.sh, darlingserver, DisplayHost and two mounts. `up` now runs `down`'s cleanup of that session first, under the
device lock. Real processes and the real reservation, over the fake core's session store.
Run: cd canon/stack/tools/tests && PYTHONPATH=.. python3 -m unittest test_up_over_dead_supervisor"""

import argparse
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import frostline_sessions as SESS
import frostline_shutdown as shutdown
import frostline_unit as FUN
import session_store_fake as SSF
from _scratch import scratch_dir
from frostline_commands import up_effects
from test_wait import F

REAP = F.reap_leftovers  # the real one


class UpOverADeadSupervisor(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(scratch_dir(self.addCleanup, prefix="fl-5b-")).resolve()
        self.device = root / "devices" / "d1"
        self.device.mkdir(parents=True)
        self.prefix = root / "dn-0123abcd" / "p"
        self.prefix.mkdir(parents=True)
        self.mounted = [self.prefix, self.prefix / "runtime-resources"]
        # what the dead supervisor left: run.sh and its children, each naming the session's prefix
        self.orphans = [
            self.process(name) for name in ("run.sh", "darlingserver", "DisplayHost")
        ]
        self.survivors: set[int] = set()
        self.signalled: list[int] = []
        gone = subprocess.Popen(["true"])
        gone.wait()
        self.record = {
            "id": "was",
            "state": "booting",
            "prefix": str(self.prefix),
            "unit": FUN.new_name(),
            "boot_id": F._boot_id(),
            "supervisor_pid": gone.pid,
            "t_up": 1.0,
            "run": str(root / "runs" / "was"),
        }
        ready = subprocess.CompletedProcess([], 0, "{}", "")
        patches = mock.patch.multiple(
            F,
            R=root,
            AGENT_ROOT=root,
            STATE=self.device,
            LAUNCH_LOCK=self.device / "LAUNCH.lock",
            HOST_LOCK=root / "LAUNCH.lock",
            DEVICE="d1",
            _DEV_ARG="d1",
            INSTALLED=True,
            create=True,
            release_dead_mounts=self.unmount,
            stop_execs=lambda sid=None: [],
            _ls_prep_wait=lambda *_a, **_k: None,
            _bg_stop_recording=lambda: None,
            readahead_start=lambda _a: None,
            capacity_check=lambda *_a, **_k: None,
            preflight=self.preflight,
            live_sessions=lambda: [],
            _run_up_preparation=lambda *_a, **_k: ready,
            _UpPreparation=lambda *_a, **_k: SimpleNamespace(
                result=lambda _deadline: ready, end=lambda: None
            ),
        )
        patches.start()
        self.addCleanup(patches.stop)
        stand_in = mock.patch.object(FUN, "stop", self.stop_unit)
        stand_in.start()
        self.addCleanup(stand_in.stop)
        census = mock.patch.object(
            shutdown,
            "mount_census",
            lambda: [
                {"target": str(p), "root": "/", "mount_id": "1"} for p in self.mounted
            ],
        )
        census.start()
        self.addCleanup(census.stop)

    def process(self, name: str) -> "subprocess.Popen[bytes]":
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(60)",
                name,
                str(self.prefix),
            ]
        )
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def alive(self) -> list[int]:
        return [p.pid for p in self.orphans if p.poll() is None]

    def stop_unit(self, unit: str, **_: object) -> tuple[list[str], list[str]]:
        """frostline_unit.stop's part, over this test's own processes only: the dead session's unit, by exact PID"""
        self.assertEqual(unit, self.record["unit"])
        with (
            open(self.device / "LAUNCH.lock") as other,
            self.assertRaises(BlockingIOError),
        ):
            fcntl.flock(
                other, fcntl.LOCK_EX | fcntl.LOCK_NB
            )  # only ever under the device lock
        found = [f"owned {pid}" for pid in self.alive()]
        for child in self.orphans:
            if child.poll() is None and child.pid not in self.survivors:
                self.signalled.append(child.pid)
                child.send_signal(signal.SIGKILL)
                child.wait()
        return found, [f"owned {pid}" for pid in self.alive()]

    def unmount(self, _s: dict) -> None:
        self.assertEqual(self.alive(), [], "never under a live process")
        self.mounted.clear()

    def preflight(self) -> float:
        self.at_preflight = (
            self.alive(),
            list(self.mounted),
        )  # the solo path refuses beside a stray mldr
        return 99.0

    def up(self) -> up_effects.Reservation:
        args = argparse.Namespace(no_wait=False, standby=False, _pool=None, _locks=[])
        intent = up_effects.LaunchIntent(
            None, None, None, float("inf"), 0, None, {}, {}
        )
        got = up_effects.reserve_launch(args, F.CommandHost(vars(F)), intent)
        while args._locks:
            os.close(args._locks.pop())
        return got

    def test_the_wait_for_the_box_is_not_the_ups_own_time(self) -> None:
        """an `up` that waited 40 s for the kit's own first start still has its whole limit for the launch"""
        limits: list[float] = []

        def step(
            _argv: list[str], deadline: float, **_: object
        ) -> subprocess.CompletedProcess[str]:
            limits.append(deadline)
            return subprocess.CompletedProcess([], 0, "{}", "")

        limit = time.monotonic() + 100
        args = argparse.Namespace(no_wait=False, standby=False, _pool=None, _locks=[])
        intent = up_effects.LaunchIntent(None, None, None, limit, 0, None, {}, {})
        with (
            mock.patch.object(up_effects, "share_the_box", return_value=40.0),
            mock.patch.object(F, "_run_up_preparation", step),
        ):
            got = up_effects.reserve_launch(args, F.CommandHost(vars(F)), intent)
        while args._locks:
            os.close(args._locks.pop())
        self.assertGreaterEqual(got.waited_s, 40)
        # what it prunes there, if anything is stale
        self.assertGreaterEqual(min(limits, default=limit + 40), limit + 40)

    def test_up_removes_the_dead_sessions_processes_and_mounts_before_it_starts(
        self,
    ) -> None:
        for case, record in (
            ("its supervisor is gone", self.record),
            (
                "the restarted core already called it",
                dict(self.record, state="failed", orphaned=True),
            ),
        ):
            with self.subTest(case):
                self.orphans = [
                    self.process(n) for n in ("run.sh", "darlingserver", "DisplayHost")
                ]
                self.mounted[:] = [self.prefix, self.prefix / "runtime-resources"]
                SSF.put(self.device, record)
                pids = self.alive()
                self.signalled.clear()
                self.up()
                self.assertEqual(
                    (sorted(self.signalled), self.at_preflight),
                    (sorted(pids), ([], [])),
                )

    def test_what_cannot_be_removed_refuses_the_up_and_keeps_the_record(self) -> None:
        SSF.put(self.device, self.record)
        self.survivors = {self.orphans[1].pid}
        with self.assertRaises(F.Fail) as raised:
            self.up()
        self.assertEqual(raised.exception.kind, "cleanup-failed")
        self.assertEqual(
            raised.exception.extra["leftover"], [f"owned {self.orphans[1].pid}"]
        )
        self.assertIn(
            "frostline --device d1 down", json.dumps(raised.exception.extra["next"])
        )
        self.assertEqual(SSF.get(self.device), self.record)
        self.assertEqual(len(self.mounted), 2)

    def test_a_session_that_ended_clean_costs_no_inspection(self) -> None:
        self.mounted.clear()
        SSF.put(self.device, dict(self.record, state="ended", leftover=[]))
        self.up()
        self.assertEqual((self.signalled, len(self.alive())), ([], 3))

    def locked(self, device: Path) -> bool:
        with open(device / "LAUNCH.lock") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def open_fds(self) -> int:
        return len(os.listdir("/proc/self/fd"))

    def launch(self) -> None:
        """`up` as every in-process caller runs it, to its first refusal"""
        intent = up_effects.LaunchIntent(
            None, None, None, float("inf"), 0, None, {}, {}
        )
        args = argparse.Namespace(no_wait=False, standby=False, _pool=None)
        with (
            mock.patch.multiple(F, IN_RUN=False, create=True),
            mock.patch.object(F, "_sweep_launch_secrets", lambda: None),
            mock.patch.object(up_effects, "configure_launch", return_value=intent),
        ):
            up_effects.launch(args, F.CommandHost(vars(F)))

    def test_a_refusal_after_the_device_lock_closes_it(self) -> None:
        # REVIEW-1756 N1 (probe L): the fd stayed open, so a second `up` in the same process was `busy`
        full = mock.patch.object(
            F, "capacity_check", side_effect=F.Fail("full", "the box is full")
        )
        refusal = F.Fail("usage", "run name was already used")
        for kind, step in (
            ("full", full),
            ("cleanup-failed", contextlib.nullcontext()),
            (
                "usage",
                mock.patch.object(up_effects, "stage_launch", side_effect=refusal),
            ),
            (
                "usage",
                mock.patch.multiple(
                    up_effects,
                    stage_launch=mock.DEFAULT,
                    start_supervisor=mock.Mock(side_effect=refusal),
                ),
            ),
        ):
            with self.subTest(kind):
                self.orphans = [
                    self.process(n) for n in ("run.sh", "darlingserver", "DisplayHost")
                ]
                self.mounted[:] = [self.prefix, self.prefix / "runtime-resources"]
                self.survivors = (
                    {self.orphans[1].pid} if kind == "cleanup-failed" else set()
                )
                SSF.put(self.device, self.record)
                before = self.open_fds()
                with step, self.assertRaises(F.Fail) as raised:
                    self.launch()
                self.assertEqual(raised.exception.kind, kind)
                self.assertEqual(
                    (self.open_fds(), self.locked(self.device)), (before, False)
                )

    def auto(self, *names: str) -> "contextlib.AbstractContextManager[object]":
        return mock.patch.multiple(
            F, DEVICE=None, _DEV_ARG="auto", _auto_names=lambda: list(names)
        )

    def test_auto_takes_the_next_free_slot_past_one_it_cannot_clean(self) -> None:
        # REVIEW-1756 S2: every `up --device auto` stopped at the first such slot
        SSF.put(self.device, self.record)
        self.survivors = {self.orphans[1].pid}
        with self.auto("d1", "d2"):
            before = self.open_fds()
            self.up()
            self.assertEqual(F.DEVICE, "d2")
        self.assertEqual((self.open_fds(), self.locked(self.device)), (before, False))
        self.assertEqual(SSF.get(self.device), self.record)

    def test_auto_with_no_usable_slot_gives_each_slots_reason(self) -> None:
        SSF.put(self.device, self.record)
        self.survivors = {self.orphans[1].pid}
        second = self.device.parent / "d2"
        second.mkdir()
        SSF.put(
            second,
            dict(self.record, state="ready", **self.live_supervisor()),
        )
        before = self.open_fds()
        with self.auto("d1", "d2"), self.assertRaises(F.Fail) as raised:
            try:
                self.up()
            except (
                AssertionError
            ) as e:  # d2's live session taken as dead: up went on to clean it
                raise AssertionError(f"{e}\n{self.liveness(second)}") from e
        self.assertEqual(raised.exception.kind, "cleanup-failed", self.liveness(second))
        for part in ("d1: processes or mounts", "d2: in use"):
            self.assertIn(part, raised.exception.message, self.liveness(second))
        self.assertIn("frostline --device d1 down", str(raised.exception.extra["next"]))
        self.assertEqual(self.open_fds(), before)

    def test_a_unit_that_cannot_be_asked_ends_in_cleanup_failed(self) -> None:
        # REVIEW-1756 N2: `up` runs it under the device lock
        with (
            mock.patch.object(
                FUN, "stop", side_effect=subprocess.TimeoutExpired("systemctl", 1)
            ),
            self.assertRaises(F.Fail) as raised,
        ):
            REAP(self.record)
        self.assertEqual(raised.exception.kind, "cleanup-failed")
        self.assertFalse(
            raised.exception.extra["shutdown_resources"]["cleanup_verified"]
        )

    def test_a_live_supervisors_session_is_busy_and_nothing_is_touched(self) -> None:
        supervisor = self.live_supervisor()
        SSF.put(self.device, dict(self.record, **supervisor))
        try:
            self.up()
        except F.Fail as e:
            refused = e
        else:  # 12-09 pr_check, once: up took the session as dead; say what the liveness check had to go on
            self.fail(
                "up did not refuse a live supervisor's session\n"
                + self.liveness(self.device)
            )
        self.assertEqual(refused.kind, "busy", self.liveness(self.device))
        self.assertEqual(
            (self.signalled, len(self.alive()), len(self.mounted)), ([], 3, 2)
        )

    def live_supervisor(self) -> dict[str, int | None]:
        """a running supervisor's record fields: its pid and pidfs inode (#2134 A: liveness is the pair)"""
        pid = self.process_supervisor()
        return {"supervisor_pid": pid, "supervisor_ino": SESS.pidfs_inode(pid)}

    def liveness(self, device: Path) -> str:
        """What frostline_core.supervisor_alive reads for the session stored for DEVICE, read again now: the record (path and
        contents), its supervisor's pid and pidfs inode (stored and read now), and the boot id stored and read. It is a failure
        message, built on passing asserts too, so it never raises: a step that does adds `<step>: <type>: <message>` instead."""
        lines: list[str] = []

        def step(name: str, read: Callable[[], str]) -> None:
            try:
                lines.append(read())
            except Exception as e:  # noqa: BLE001 - a dump that raises would hide the failure it explains
                lines.append(f"{name}: {type(e).__name__}: {e}")

        record: dict[str, Any] = {}

        def read_record() -> str:
            record.update(SSF.get(device))
            return f"record: {device} (store key {SSF.key_of(device)}): {json.dumps(record, sort_keys=True)}"

        step("record", read_record)
        pid, ino = record.get("supervisor_pid"), record.get("supervisor_ino")
        lines.append(f"supervisor pid {pid!r}, pidfs inode stored {ino!r}")
        step(
            "pidfs inode",
            lambda: (
                f"  pidfs inode now {SESS.pidfs_inode(pid) if isinstance(pid, int) else None!r}"
            ),
        )
        step("runs", lambda: f"  runs(pid, inode) {SESS.runs(pid, ino)}")
        step(
            "boot id",
            lambda: f"boot id stored {record.get('boot_id')!r}, read {F._boot_id()!r}",
        )
        step(
            "supervisor_alive",
            lambda: f"supervisor_alive now: {F.supervisor_alive(record)}",
        )
        return "\n".join(lines)

    def test_the_liveness_dump_of_a_device_with_no_record_is_a_message(self) -> None:
        empty = self.device.parent / "d9"
        empty.mkdir()
        got = self.liveness(empty)
        self.assertIsInstance(got, str)
        self.assertIn("supervisor pid None", got)
        self.assertIn("supervisor_alive", got)
        with mock.patch.object(SSF, "get", side_effect=RuntimeError("store gone")):
            got = self.liveness(self.device)
        self.assertIn("record: RuntimeError: store gone", got)

    def process_supervisor(self) -> int:
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(60)",
                "/kit/stack/tools/frostline.py",
                "_supervise",
                "was",
            ]
        )
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child.pid


if __name__ == "__main__":
    unittest.main()
