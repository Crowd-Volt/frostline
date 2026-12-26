"""#2134 B': the core's background-build holders are named by pid and pidfs inode and judged by a pidfd, and a unit's processes
are read from cgroupfs, never from /proc (a core step and a supervisor are not dumpable; hidepid=invisible hides them)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="hidden-holders-"))
import frostline_core as F
import frostline_sessions as SS


class HiddenHolders(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup, prefix="hidden-holders-"))
        self.child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(self.child.wait)
        self.addCleanup(self.child.kill)
        ino = SS.pidfs_inode(self.child.pid)
        assert ino is not None
        self.ino: int = ino

    def test_a_starting_build_is_the_worker_its_file_names_by_inode(self) -> None:
        starting = self.root / "bgcache.starting"
        with (
            mock.patch.object(F, "BG_STARTING", starting),
            mock.patch.object(F, "_bg_record", return_value={}),
        ):
            for text, want in (
                (f"{self.child.pid} {self.ino}", True),
                (
                    f"{self.child.pid} {self.ino + 1}",
                    False,
                ),  # its pid names another task now
                (f"{self.child.pid}", False),
            ):  # a file from before the inode
                with self.subTest(text=text):
                    starting.write_text(text)
                    self.assertIs(F._bg_starting(), want)

    def test_a_build_holder_is_live_only_by_its_inode(self) -> None:
        holder = self.root / "bgcache.holder"
        with (
            mock.patch.object(F, "BG_HOLDER", holder),
            mock.patch.object(F, "_bg_busy", return_value=True),
        ):
            for rec, want in (
                ({"pid": self.child.pid, "ino": self.ino, "kind": "build"}, True),
                ({"pid": self.child.pid, "ino": self.ino + 1, "kind": "build"}, False),
                ({"pid": self.child.pid, "kind": "build"}, False),
                ({"pid": self.child.pid, "ino": self.ino, "kind": "reorder"}, False),
            ):
                with self.subTest(rec=rec):
                    holder.write_text(json.dumps(rec))
                    self.assertIs(F._bg_building(), want)

    def test_the_holder_names_itself_by_inode(self) -> None:
        holder = self.root / "bgcache.holder"
        with mock.patch.object(F, "BG_HOLDER", holder):
            F._bg_holder_write("build")
        rec = json.loads(holder.read_text())
        self.assertEqual(
            (rec["pid"], rec["ino"]), (os.getpid(), SS.pidfs_inode(os.getpid()))
        )

    def test_a_units_processes_come_from_cgroupfs(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            manager = (
                Path(t)
                / f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
            )
            unit = manager / "app.slice" / "ios-linux-app-x.service"
            (unit / "payload").mkdir(parents=True)
            (unit / "cgroup.procs").write_text("11\n12\n")
            (unit / "payload" / "cgroup.procs").write_text("13\n")
            other = manager / "app.slice" / "ios-linux-app-y.service"
            other.mkdir()
            (other / "cgroup.procs").write_text("99\n")
            self.assertEqual(
                F.unit_pids("ios-linux-app-x.service", Path(t)), {11, 12, 13}
            )
            self.assertEqual(
                F.unit_pids("ios-linux-app-[xy].service", Path(t)), set()
            )  # a name, not a pattern

    def test_bg_processes_finds_the_bare_recorded_unit_in_its_service_cgroup(
        self,
    ) -> None:
        """4.38.38 canary check 4: the session records launch.py's bare --unit= name and systemd's cgroup is <unit>.service; the
        warm job's mldr runs in that cgroup (not below the supervisor), so a solo up refused it as a leftover launch"""
        with tempfile.TemporaryDirectory() as t:
            uid = os.getuid()
            manager = Path(t) / f"user.slice/user-{uid}.slice/user@{uid}.service"
            unit = (
                manager
                / "app.slice"
                / "ios-linux-app-h85-I-20261213T173147Z-abc123.service"
            )
            (unit / "payload").mkdir(parents=True)
            (unit / "cgroup.procs").write_text("21\n")
            (unit / "payload" / "cgroup.procs").write_text("22\n")
            real = F.unit_pids
            session = {
                "state": "launching",
                "supervisor_pid": 1,
                "unit": "ios-linux-app-h85-I-20261213T173147Z-abc123",
            }
            for recorded in (session["unit"], session["unit"] + ".service"):
                with (
                    mock.patch.object(
                        F.SS, "read", return_value=dict(session, unit=recorded)
                    ),
                    mock.patch.object(F, "supervisor_alive", return_value=True),
                    mock.patch.object(F, "_descendants", return_value=[1]),
                    mock.patch.object(
                        F, "launch_unit", side_effect=lambda s: s["unit"]
                    ),
                    mock.patch.object(
                        F, "unit_pids", side_effect=lambda u: real(u, Path(t))
                    ),
                ):
                    self.assertEqual(F._bg_processes(), {1, 21, 22}, recorded)

    def test_a_quiet_start_on_bgls_is_the_kits_own_too(self) -> None:
        """a solo up looks for leftover launches: neither the shared-cache build nor a quiet start is one. Only the build is moved
        between CPUs"""
        pids = {"bgcache": 11, "bgls": 12}
        with (
            mock.patch.object(
                F.SS,
                "read",
                side_effect=lambda d: {"state": "ready", "supervisor_pid": pids[d]},
            ),
            mock.patch.object(F, "supervisor_alive", return_value=True),
            mock.patch.object(F, "_descendants", side_effect=lambda p: [p]),
            mock.patch.object(F, "launch_unit", return_value=None),
        ):
            self.assertEqual(F._bg_processes(), {11, 12})
            self.assertEqual(F._bg_processes((F.BG_DEVICE,)), {11})


if __name__ == "__main__":
    unittest.main()
