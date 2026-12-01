"""A runner that was killed never ran its EXIT trap: `down` of the ended session releases its two mounts."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_shutdown as shutdown  # noqa: E402
from test_flow_maestro import F as core  # noqa: E402


class ReleaseDeadMountsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name).resolve()
        self.prefix = self.state / "dn-0123abcd" / "p"
        self.prefix.mkdir(parents=True)

    def release(
        self, mounted: list[Path], session: dict[str, str] | None = None
    ) -> list[list[str]]:
        calls: list[list[str]] = []

        def run(argv: list[str], **_: object) -> "subprocess.CompletedProcess[str]":
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0)

        rows = [{"target": str(p), "root": "/", "mount_id": "1"} for p in mounted]
        with mock.patch.object(shutdown, "mount_census", return_value=rows):
            shutdown.release_dead_mounts(
                self.state,
                session or {"prefix": str(self.prefix)},
                ["helper", "umount"],
                run=run,
            )
        return calls

    def test_the_view_goes_before_the_prefix_it_is_in(self) -> None:
        view = self.prefix / "runtime-resources"
        self.assertEqual(
            self.release([self.prefix, view, self.state / "sr-1/p"]),
            [["helper", "umount", str(view)], ["helper", "umount", str(self.prefix)]],
        )

    def test_only_what_is_mounted_is_unmounted(self) -> None:
        self.assertEqual(self.release([]), [])
        self.assertEqual(
            self.release([self.prefix]), [["helper", "umount", str(self.prefix)]]
        )

    def test_a_prefix_that_is_not_a_private_root_of_this_state_is_left_alone(
        self,
    ) -> None:
        (self.state / "dn-aaaaaaaa").symlink_to(self.prefix.parent)
        for bad in (
            "/etc/dn-0123abcd/p",
            str(self.state / "sr-0123abcd" / "p"),
            str(self.state / "dn-aaaaaaaa" / "p"),
            str(self.state / "dn-0123abcd"),
            str(self.prefix / ".." / "p"),
        ):
            with self.subTest(prefix=bad):
                self.assertEqual(
                    self.release([Path(bad), self.prefix], {"prefix": bad}), []
                )
        self.assertEqual(self.release([self.prefix], {"id": "no-prefix"}), [])

    def test_a_helper_that_cannot_run_is_not_an_error_here(self) -> None:
        rows = [{"target": str(self.prefix), "root": "/", "mount_id": "1"}]
        with mock.patch.object(shutdown, "mount_census", return_value=rows):
            shutdown.release_dead_mounts(
                self.state,
                {"prefix": str(self.prefix)},
                ["helper", "umount"],
                run=mock.Mock(side_effect=OSError("no sudo")),
            )


class EndedSessionTests(ReleaseDeadMountsTests):
    """alpha-4.38.5 team box: two dn mounts had no session record. A device has one record; `up` replaces it, so it
    cleans up first (the rest of that path: test_up_over_dead_supervisor)."""

    def clear(self, mounted: list[Path], session: dict[str, str] | None = None) -> int:
        record = dict(
            {"id": "was"},
            **({"prefix": str(self.prefix)} if session is None else session),
        )
        rows = [{"target": str(p), "root": "/", "mount_id": "1"} for p in mounted]
        reap = mock.Mock(return_value=([], [], []))

        def cleanup(_s: dict) -> tuple[list, list, list]:
            rows.clear()
            return reap()

        with (
            mock.patch.object(shutdown, "mount_census", side_effect=lambda: rows),
            mock.patch.object(core, "R", self.state),
            mock.patch.object(core, "INSTALLED", True, create=True),
            mock.patch.object(core, "supervisor_alive", return_value=False),
            mock.patch.object(core, "note_stop"),
            mock.patch.object(core, "reap_dead_session", cleanup),
        ):
            core.clear_dead_session(record)
        return reap.call_count

    def test_a_mount_left_behind_is_cleaned_up_before_the_record_goes(self) -> None:
        for mounted in ([self.prefix], [self.prefix / "runtime-resources"]):
            with self.subTest(mounted):
                self.assertEqual(self.clear(mounted), 1)

    def test_a_session_that_ended_clean_costs_no_inspection(self) -> None:
        self.assertEqual(self.clear([self.state / "sr-1"]), 0)
        self.assertEqual(self.clear([self.prefix], {"id": "no-prefix"}), 0)


class CoreReleaseRetriesTests(unittest.TestCase):
    """lab 5, 12-01: right after killrun saw no process, the last of a killed launch can still be leaving its prefix busy: the first umount
    fails and `down --all --wait` answered cleanup-failed (private-mounts) where a second down, a moment later, was clean."""

    def release(self, busy_for: int) -> int:
        calls = {"n": 0}

        def release(*_: object) -> None:
            calls["n"] += 1

        def mounted(*_: object) -> bool:
            return calls["n"] <= busy_for

        with (
            mock.patch.object(shutdown, "release_dead_mounts", release),
            mock.patch.object(shutdown, "has_mounts", mounted),
            mock.patch.object(core.time, "sleep"),
            mock.patch.object(
                core.time, "monotonic", side_effect=iter(range(0, 10**6, 1))
            ),
            mock.patch.object(core, "INSTALLED", True, create=True),
            mock.patch.object(core, "in_namespace", return_value=True),
        ):
            core.release_dead_mounts({"id": "s1"})
        return calls["n"]

    def test_it_asks_again_until_the_mounts_are_gone(self) -> None:
        self.assertEqual(self.release(0), 1)
        self.assertEqual(self.release(3), 4)

    def test_it_gives_up_after_ten_seconds(self) -> None:
        self.assertEqual(
            self.release(10**6), 10
        )  # the clock advances one second a look


class ReapKillsTheLaunchUnitTests(unittest.TestCase):
    """killrun's listing goes by argv and environment; the launch unit is what a device cannot leave, so in the account's own namespace
    reap_leftovers ends it first, even when the listing finds nothing (a session whose supervisor died)."""

    def reap(self, in_namespace: bool) -> mock.Mock:
        kill = mock.Mock()
        with (
            mock.patch.object(core, "in_namespace", return_value=in_namespace),
            mock.patch.object(core, "cgroup_kill_launch_unit", kill),
            mock.patch.object(core, "killrun", return_value=[]),
        ):
            self.assertEqual(core.reap_leftovers({"id": "s1"}), ([], []))
        return kill

    def test_the_unit_is_killed_in_the_namespace(self) -> None:
        self.reap(True).assert_called_once_with({"id": "s1"})

    def test_a_box_without_the_namespace_is_left_as_it_was(self) -> None:
        self.reap(False).assert_not_called()


class OwnerRecordTests(unittest.TestCase):
    def test_the_runner_names_its_prefix_before_it_mounts_on_it(self) -> None:
        script = (TOOLS.parent / "runner/run.sh").read_text()
        named = script.index('\necho "prefix=$PREFIX"\n')
        self.assertLess(script.index('mkdir -m 700 "$PREFIX"'), named)
        self.assertLess(named, script.index("if do_tmpfs; then"))

    def test_up_releases_before_it_replaces_the_record(self) -> None:
        source = (TOOLS / "frostline_commands/up_effects.py").read_text()
        reserve = source[source.index("def reserve_launch(") :]
        busy = reserve.index("One app runs per device")
        locked = reserve.index("host._launch_lock(lock_fd, fcntl.LOCK_EX)")
        released = reserve.index("host.clear_dead_session(host.read_session())")
        self.assertLess(busy, locked)
        self.assertLess(locked, released)
        self.assertLess(released, reserve.index("host.preflight()"))
        self.assertLess(released, reserve.index("def stage_launch("))


if __name__ == "__main__":
    unittest.main()
