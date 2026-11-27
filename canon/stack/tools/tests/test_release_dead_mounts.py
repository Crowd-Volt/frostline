"""A runner that was killed never ran its EXIT trap: `down` of the ended session releases its two mounts."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_shutdown as shutdown  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
