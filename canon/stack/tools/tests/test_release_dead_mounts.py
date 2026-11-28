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
    """alpha-4.38.5 team box: two dn mounts had no session record. A device has one record; `up` replaces it."""

    def release_ended(
        self,
        mounted: list[Path],
        left: list[str] | Exception,
        session: dict[str, str] | None = None,
    ) -> tuple[list[str], int]:
        record = {"prefix": str(self.prefix)} if session is None else session
        rows = [{"target": str(p), "root": "/", "mount_id": "1"} for p in mounted]
        killrun = mock.Mock(side_effect=[left])
        release = mock.Mock()
        with (
            mock.patch.object(shutdown, "mount_census", return_value=rows),
            mock.patch.object(core, "R", self.state),
            mock.patch.object(core, "INSTALLED", True, create=True),
            mock.patch.object(core, "killrun", killrun),
            mock.patch.object(core, "release_dead_mounts", release),
        ):
            core.release_ended_session(record)
        for call in killrun.call_args_list:
            self.assertIsNone(call.args[1], "an inspection only: nothing is signalled")
        return [str(c.args[0]["prefix"]) for c in release.call_args_list], (
            killrun.call_count
        )

    def test_what_a_killed_runner_left_is_released_before_the_record_goes(self) -> None:
        for mounted in ([self.prefix], [self.prefix / "runtime-resources"]):
            with self.subTest(mounted):
                self.assertEqual(
                    self.release_ended(mounted, []), ([str(self.prefix)], 1)
                )

    def test_nothing_is_unmounted_under_a_process_or_when_that_is_unknown(self) -> None:
        for left in (["owned 123 runtime"], OSError("no sudo")):
            with self.subTest(left=repr(left)):
                self.assertEqual(self.release_ended([self.prefix], left), ([], 1))

    def test_a_session_that_ended_clean_costs_no_inspection(self) -> None:
        self.assertEqual(self.release_ended([self.state / "sr-1"], []), ([], 0))
        self.assertEqual(
            self.release_ended([self.prefix], [], {"id": "no-prefix"}), ([], 0)
        )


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
        released = reserve.index("host.release_ended_session(s)")
        self.assertLess(busy, released)
        self.assertLess(released, reserve.index("def stage_launch("))


if __name__ == "__main__":
    unittest.main()
