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

    def test_one_unmount_of_the_prefix_takes_the_view_with_it(self) -> None:
        view = self.prefix / "runtime-resources"
        self.assertEqual(
            self.release([self.prefix, view, self.state / "sr-1/p"]),
            [["helper", "umount", str(self.prefix)]],
        )
        self.assertEqual(self.release([view]), [["helper", "umount", str(view)]])

    def test_what_the_host_showed_the_device_goes_with_its_prefix(self) -> None:
        ns = self.prefix.parent
        apps, data = ns / "v/apps/com.example-1a2b", ns / "v/appdata/default"
        other = self.state / "dn-89abcdef/v/apps/com.example-1a2b"
        self.assertEqual(
            self.release([self.prefix, apps, data, other, ns / "v/apps"]),
            [["helper", "umount", str(m)] for m in (self.prefix, data, apps)],
        )
        self.assertEqual(self.release([data]), [["helper", "umount", str(data)]])

    def test_a_shown_store_and_its_lock_go_with_the_prefix(self) -> None:
        ns = self.prefix.parent
        store, lock = ns / "v/appdata/d1/com.a", ns / "v/appdata/d1/.com.a.lock"
        self.assertEqual(
            self.release([self.prefix, store, lock, ns / "v/appdata/d1/com.a/x"]),
            [["helper", "umount", str(m)] for m in (self.prefix, lock, store)],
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
