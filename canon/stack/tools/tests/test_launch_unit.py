"""A launch ends by its unit's cgroup (root ruling 5, 12-01): kill, wait until empty, then the helpers outside the unit by the
process groups the supervisor recorded."""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import frostline_unit as FUN
from test_wait import F


def gone(pid: int, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            return True
        if state in ("Z", "X"):
            return True
        time.sleep(0.01)
    return False


class Names(unittest.TestCase):
    def test_a_new_name_is_a_launch_unit_and_nothing_else_is_asked_of_systemd(
        self,
    ) -> None:
        self.assertRegex(FUN.new_name(), FUN.NAME)
        for bad in (
            "frostline-core",
            "ios-linux-app-h85-I-../x",
            "ios-linux-app-h85-I-20260101T000000Z-abcdef.service",
        ):
            with (
                self.subTest(bad),
                mock.patch.object(FUN, "_systemctl") as ask,
                self.assertRaises(OSError),
            ):
                FUN.cgroup(bad)
            ask.assert_not_called()

    def test_a_session_that_never_named_a_unit_has_nothing_to_end(self) -> None:
        with mock.patch.object(FUN, "_systemctl") as ask:
            self.assertEqual((FUN.stop(None), FUN.inspect(None)), (([], []), []))
        ask.assert_not_called()


class WaitEmpty(unittest.TestCase):
    def test_empty_populated_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            events = Path(d, "cgroup.events")
            events.write_text("populated 0\nfrozen 0\n")
            self.assertTrue(FUN.wait_empty(Path(d), 0.2))
            events.write_text("populated 1\nfrozen 0\n")
            self.assertFalse(FUN.wait_empty(Path(d), 0.2))
        self.assertTrue(FUN.wait_empty(Path(d), 0.2), "a removed cgroup holds nothing")

    def test_an_event_that_never_comes_is_not_waited_for(self) -> None:
        """a cgroup that is removed right after its last process ended loses the event, and `down` took 60 s"""
        with tempfile.TemporaryDirectory() as d:
            events = Path(d, "cgroup.events")  # a plain file: it never raises POLLPRI
            events.write_text("populated 1\nfrozen 0\n")
            emptied = threading.Timer(
                0.1, events.write_text, ("populated 0\nfrozen 0\n",)
            )
            emptied.start()
            began = time.monotonic()
            self.assertTrue(FUN.wait_empty(Path(d), 10))
            self.assertLess(time.monotonic() - began, 5)
            emptied.join()


class HelperScopes(unittest.TestCase):
    def test_each_helper_has_a_scope_named_for_its_launch_and_not_as_a_device(
        self,
    ) -> None:
        unit = FUN.new_name()
        names = [FUN.helper_scope(unit, h) for h in FUN.HELPERS]
        self.assertEqual(len(set(names)), 2)
        for name in names:
            self.assertIn(unit.removeprefix(FUN.PREFIX), name)
            self.assertFalse(name.startswith("ios-linux-app-"), name)
        argv = FUN.in_helper_scope(unit, "run", ["bash", "run.sh"])
        self.assertEqual(argv[:3], ["systemd-run", "--user", "--scope"])
        self.assertEqual(argv[-3:], ["--", "bash", "run.sh"])
        self.assertIn(f"--unit={names[0]}", argv)

    def test_a_launch_is_ended_by_its_unit_alone(self) -> None:
        session = {"id": "s", "runsh_pid": 41, "unit": FUN.new_name()}
        with mock.patch.object(FUN, "stop", return_value=([], [])) as stop:
            self.assertEqual(F.reap_leftovers(session), ([], []))
        stop.assert_called_once_with(session["unit"])


def user_manager() -> bool:
    try:
        return (
            subprocess.run(
                ["systemctl", "--user", "show-environment"],
                capture_output=True,
                timeout=5,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(user_manager(), "needs a systemd user manager")
class RealUnit(unittest.TestCase):
    def test_stop_ends_every_process_of_the_unit_whatever_its_argv_says(self) -> None:
        unit = FUN.new_name()
        subprocess.run(
            [
                "systemd-run",
                "--user",
                "--collect",
                f"--unit={unit}",
                "--service-type=exec",
                "sh",
                "-c",
                "setsid sleep 60 & exec sleep 60",
            ],
            capture_output=True,
            timeout=15,
            check=True,
        )
        self.addCleanup(
            subprocess.run,
            ["systemctl", "--user", "stop", unit],
            capture_output=True,
            check=False,
        )
        end = time.monotonic() + 5
        while len(FUN.pids(FUN.cgroup(unit))) < 2 and time.monotonic() < end:
            time.sleep(0.01)
        running = FUN.pids(FUN.cgroup(unit))
        self.assertEqual(len(running), 2)
        found, left = FUN.stop(unit, timeout=15)
        self.assertEqual((len(found), left), (2, []))
        self.assertTrue(all(gone(pid) for pid in running))
        self.assertEqual(FUN.stop(unit), ([], []), "safe to repeat")
        self.assertNotIn(os.getpid(), running)

    def test_stop_ends_what_a_helper_left_outside_its_process_group(self) -> None:
        """REVIEW-1970 F2: a helper's child in a session of its own, naming nothing of the launch, outlived `down`"""
        unit = FUN.new_name()
        for helper in FUN.HELPERS:
            shell = subprocess.Popen(
                FUN.in_helper_scope(
                    unit,
                    helper,
                    ["sh", "-c", "setsid sleep 60 >/dev/null 2>&1 & echo $!"],
                ),
                stdout=subprocess.PIPE,
                start_new_session=True,
            )
            stray = int(shell.communicate(timeout=20)[0])
            self.addCleanup(
                subprocess.run,
                [
                    "systemctl",
                    "--user",
                    "stop",
                    FUN.helper_scope(unit, helper),
                ],
                capture_output=True,
                check=False,
            )
            self.assertFalse(gone(stray, 0.2), helper)
            self.assertTrue(any(f"owned {stray} " in r for r in FUN.inspect(unit)))
            found, left = FUN.stop(unit, timeout=15)
            self.assertEqual(left, [], helper)
            self.assertTrue(any(f"owned {stray} " in r for r in found), found)
            self.assertTrue(gone(stray), helper)

    def test_the_runner_stops_its_launch_from_its_own_scope_and_goes_on(self) -> None:
        """run.sh ends the unit itself, in its teardown, from inside the `run` scope: that call must not end the scope"""
        unit = FUN.new_name()
        script = Path(FUN.__file__)
        done = subprocess.run(
            FUN.in_helper_scope(
                unit,
                "run",
                [
                    "sh",
                    "-c",
                    '"$1" -I "$2" stop "$3" >/dev/null; "$1" -I "$2" list "$3"; echo went-on',
                    "sh",
                    sys.executable,
                    str(script),
                    unit,
                ],
            ),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            start_new_session=True,
        )
        self.assertEqual(
            (done.returncode, done.stdout.strip()), (0, "went-on"), done.stderr
        )

    def test_the_runner_ends_the_sampler_too(self) -> None:
        """nobody else does when the supervisor was killed"""
        unit = FUN.new_name()
        with subprocess.Popen(
            FUN.in_helper_scope(unit, "sample", ["sleep", "60"]), start_new_session=True
        ) as sampler:
            end = time.monotonic() + 15
            while not FUN.inspect(unit) and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue(FUN.inspect(unit))
            done = subprocess.run(
                [sys.executable, "-I", str(Path(FUN.__file__)), "stop", unit],
                capture_output=True,
                timeout=60,
                check=False,
            )
            left = FUN.inspect(unit)
            sampler.kill()
        self.assertEqual((done.returncode, left), (0, []))


if __name__ == "__main__":
    unittest.main()
