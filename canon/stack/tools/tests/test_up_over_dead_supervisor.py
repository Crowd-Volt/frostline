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
import unittest
from pathlib import Path
from unittest import mock

import frostline_shutdown as shutdown
import session_store_fake as SSF
from _scratch import scratch_dir
from frostline_commands import up_effects
from test_wait import F

KILLRUN = F.killrun  # the real one: setUp stands a fake in for it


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
        self.helper_listings = 0  # how many listings after a kill still show a helper that is on its way out
        self.signalled: list[int] = []
        gone = subprocess.Popen(["true"])
        gone.wait()
        self.record = {
            "id": "was",
            "state": "booting",
            "prefix": str(self.prefix),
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
            MULTI=False,
            INSTALLED=True,
            create=True,
            killrun=self.killrun,
            release_dead_mounts=self.unmount,
            stop_execs=lambda sid=None: [],
            _ls_prep_wait=lambda *_a, **_k: None,
            _bg_stop_recording=lambda: None,
            readahead_start=lambda _a: None,
            _member_cap_check=lambda _d: None,
            capacity_check=lambda **_k: None,
            preflight=self.preflight,
            live_sessions=lambda: [],
            _run_up_preparation=lambda *_a, **_k: ready,
        )
        patches.start()
        self.addCleanup(patches.stop)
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

    def killrun(self, s: dict, sig: str | None, **_: object) -> list[str]:
        """killrun.py's part, over this test's own processes only: those of the session's prefix, by exact PID"""
        self.assertEqual(s["prefix"], str(self.prefix))
        with (
            open(self.device / "LAUNCH.lock") as other,
            self.assertRaises(BlockingIOError),
        ):
            fcntl.flock(
                other, fcntl.LOCK_EX | fcntl.LOCK_NB
            )  # only ever under the device lock
        if sig:
            for child in self.orphans:
                if child.poll() is None and child.pid not in self.survivors:
                    self.signalled.append(child.pid)
                    child.send_signal(signal.SIGKILL)
                    child.wait()
        left = [f"owned {pid}" for pid in self.alive()]
        if not sig and self.signalled and self.helper_listings:
            self.helper_listings -= 1
            left.append("owned 0 sudo -n python3 -B killrun.py --list LIST")
        return left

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
        args = argparse.Namespace(
            no_wait=False, standby=False, _pool=None, owner_force=False, _locks=[]
        )
        intent = mock.Mock(overlay_expected=None, deadline=float("inf"))
        got = up_effects.reserve_launch(args, F.CommandHost(vars(F)), intent)
        while args._locks:
            os.close(args._locks.pop())
        return got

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

    def test_a_teardown_helper_that_is_listed_as_it_ends_does_not_refuse_the_up(
        self,
    ) -> None:
        # lab 5 case 5A: `down` listed the dying runner's own `killrun --list`, and nothing stayed
        SSF.put(self.device, self.record)
        self.helper_listings = 1
        self.up()
        self.assertEqual(self.at_preflight, ([], []))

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
        intent = mock.Mock(overlay_expected=None, deadline=float("inf"))
        args = argparse.Namespace(
            no_wait=False, standby=False, _pool=None, owner_force=False
        )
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
            dict(self.record, state="ready", supervisor_pid=self.process_supervisor()),
        )
        before = self.open_fds()
        with self.auto("d1", "d2"), self.assertRaises(F.Fail) as raised:
            self.up()
        self.assertEqual(raised.exception.kind, "cleanup-failed")
        for part in ("d1: processes or mounts", "d2: in use"):
            self.assertIn(part, raised.exception.message)
        self.assertIn("frostline --device d1 down", str(raised.exception.extra["next"]))
        self.assertEqual(self.open_fds(), before)

    def test_a_kill_helper_that_hangs_ends_in_cleanup_failed(self) -> None:
        # REVIEW-1756 N2: `up` runs it under the device lock
        def hangs(argv: list[str], **kwargs: object) -> None:
            self.assertIsInstance(kwargs.get("timeout"), (int, float), "unbounded")
            raise subprocess.TimeoutExpired(argv, 1)

        with (
            mock.patch.object(F.subprocess, "run", hangs),
            self.assertRaises(F.Fail) as raised,
        ):
            KILLRUN(self.record, None)
        self.assertEqual(raised.exception.kind, "cleanup-failed")
        self.assertFalse(
            raised.exception.extra["shutdown_resources"]["cleanup_verified"]
        )

    def test_a_live_supervisors_session_is_busy_and_nothing_is_touched(self) -> None:
        supervisor = self.process_supervisor()
        SSF.put(self.device, dict(self.record, supervisor_pid=supervisor))
        with self.assertRaises(F.Fail) as raised:
            self.up()
        self.assertEqual(raised.exception.kind, "busy")
        self.assertEqual(
            (self.signalled, len(self.alive()), len(self.mounted)), ([], 3, 2)
        )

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
