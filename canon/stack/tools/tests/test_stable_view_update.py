"""A kit update whose view differs under the same stable key: the launch succeeds and the old stable root is released.

The helper never lets a launch replace a view others may use (the stable-swap fixture in test_tree_launch holds that). So an
older view that still holds `<state>/sr-XXXXXXXX/p/runtime-resources` was fatal to the update's first launch. Now the launch
keeps its private view (mount_stable's fallback, recorded and verified by down), and the update and `down --all` release the
stable roots no launch uses.
"""

import contextlib
import fcntl
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest import mock

import frostline_views as FV

TOOLS = Path(__file__).resolve().parents[1]
RUNTIME = TOOLS.parents[2] / "runtime"
INSTALL = (TOOLS.parent / "kit" / "install.sh").read_text()


def view_cache() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "view_cache_under_test", RUNTIME / "ui-runtime-inputs/view_cache.py"
    )
    if spec is None or spec.loader is None:
        raise AssertionError("view_cache.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VC = view_cache()
STABLE = "/var/lib/frostline/sr-3d7028ce/p/runtime-resources"
OLD_VIEW = "b" * 64
NEW_VIEW = "9" * 64


class LaunchWithAnotherGenerationsStableView(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "views" / NEW_VIEW / "runtime-resources"
        self.home.mkdir(parents=True)
        self.stable = self.root / "sr-3d7028ce/p/runtime-resources"

    def refused(self) -> subprocess.CalledProcessError:
        return subprocess.CalledProcessError(
            2,
            ["view", "mount"],
            stderr=b"frostline_mount: refused: the shared stable view already has a mount\n",
        )

    def test_view_a_holds_the_stable_path_and_a_launch_with_view_b_falls_back_instead_of_failing(
        self,
    ) -> None:
        self.stable.mkdir(parents=True)
        held = [
            "1",
            "0",
            "0:0",
            f"/views/{OLD_VIEW}/runtime-resources",
            str(self.stable),
            "ro,nosuid",
        ]
        with (
            mock.patch.object(VC, "_mountinfo_entry", return_value=held),
            mock.patch.object(VC, "unmount") as unmount,
            mock.patch.object(VC, "_mount", side_effect=self.refused()),
        ):
            mounted, state, reason = VC.mount_stable(self.home, self.stable)
        self.assertEqual((mounted, state), (None, "fallback"))
        self.assertIn("already has a mount", reason)
        self.assertIn("rc 2", reason)
        unmount.assert_called_once()  # the lab route may replace it; on an installed kit the helper decides (it refused here)

    def test_the_same_view_is_reused_and_a_free_path_is_mounted(self) -> None:
        self.stable.parent.mkdir(parents=True)
        self.stable.symlink_to(
            self.home
        )  # stat follows it: the stable path shows the very view (same inode)
        entry = [
            "7",
            "0",
            "0:0",
            "/views/x/runtime-resources",
            str(self.stable),
            "ro,nosuid",
        ]
        with (
            mock.patch.object(VC, "_mountinfo_entry", return_value=entry),
            mock.patch.object(VC, "_mount") as mount,
        ):
            mounted, state, _ = VC.mount_stable(self.home, self.stable)
        self.assertEqual(state, "reused")
        self.assertEqual(mounted, {"mount_id": "7", "options": "ro,nosuid"})
        mount.assert_not_called()
        with (
            mock.patch.object(VC, "_mountinfo_entry", return_value=None),
            mock.patch.object(VC, "_mount", return_value={"mount_id": "9"}) as mount,
        ):
            mounted, state, reason = VC.mount_stable(self.home, self.stable)
        self.assertEqual((mounted, state, reason), ({"mount_id": "9"}, "mounted", None))
        mount.assert_called_once()

    def test_an_unexpected_mount_failure_also_falls_back(self) -> None:
        with (
            mock.patch.object(VC, "_mountinfo_entry", return_value=None),
            mock.patch.object(
                VC, "_mount", side_effect=AssertionError("view mount is not read-only")
            ),
        ):
            _, state, reason = VC.mount_stable(self.home, self.stable)
        self.assertEqual(state, "fallback")
        self.assertIn("not read-only", reason)

    def test_a_bind_that_is_there_after_an_unexpected_error_is_mounted_not_a_fallback(
        self,
    ) -> None:
        self.stable.parent.mkdir(parents=True)
        self.stable.symlink_to(
            self.home
        )  # stat follows it: the stable path shows the very view
        entry = [
            "12",
            "0",
            "0:0",
            "/views/x/runtime-resources",
            str(self.stable),
            "ro,nosuid",
        ]
        with (
            mock.patch.object(VC, "_mountinfo_entry", side_effect=[None, entry]),
            mock.patch.object(
                VC,
                "_mount",
                side_effect=AssertionError("view mount names another tree"),
            ),
        ):
            mounted, state, reason = VC.mount_stable(self.home, self.stable)
        self.assertEqual((state, reason), ("mounted", None))
        self.assertEqual(mounted["mount_id"], "12")
        with (
            mock.patch.object(VC, "_mountinfo_entry", side_effect=[None, None]),
            mock.patch.object(VC, "_mount", side_effect=self.refused()),
        ):
            self.assertEqual(
                VC.mount_stable(self.home, self.stable)[1], "fallback"
            )  # nothing there: the refusal stands

    def test_run_py_uses_mount_stable_and_logs_the_fallback(self) -> None:
        text = (RUNTIME / "app-runner/run.py").read_text()
        self.assertIn("view_cache_mod.mount_stable(home, stable, view_channel)", text)
        self.assertIn("this launch uses its private view", text)
        self.assertIn("'state': 'fallback'", text)
        # the fallback launch keeps its own LaunchServices store: it neither reads nor writes the shared one
        self.assertIn("args.lsd_system_store = None", text)
        self.assertIn("seeds LaunchServices itself (about 3 to 8 minutes)", text)
        # a standby claim waits for the holder to go and asks again instead of failing at once
        self.assertIn("if state == 'fallback' and args.standby_claim:", text)
        self.assertIn("standby_end = time.monotonic() + 120", text)
        # a launch on the stable root holds the shared live lock for its life, taken before the mount lock is let go
        self.assertIn("'.sr-live-' + stable_key[:8]", text)
        self.assertLess(
            text.index("fcntl.flock(live_lock, fcntl.LOCK_SH)"),
            text.index("finally:\n                    lock_file.close()"),
        )
        # the private root stays: SIMULATOR_ROOT is only set to the stable path when it was mounted or reused
        fallback = text.index("if state == 'fallback':")
        self.assertLess(
            fallback,
            text.index(
                "env['SIMULATOR_ROOT'] = env['IPHONE_SIMULATOR_ROOT']", fallback
            ),
        )


class ReleaseUnusedStableViews(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.target = str(self.state / "sr-3d7028ce/p/runtime-resources")
        self.private = str(self.state / "dn-12345678/p/runtime-resources")
        self.mounted = {self.target, self.private}
        self.calls: list[list[str]] = []
        self.logs: list[str] = []
        self.live_text = ""

    def release(self, dry_run: bool = False) -> dict:
        def run(cmd: list[str], **_kw: object) -> None:
            self.calls.append(cmd)
            self.mounted.discard(cmd[-1])

        with (
            mock.patch.object(
                FV,
                "_view_mounts",
                side_effect=lambda: [(OLD_VIEW, t) for t in sorted(self.mounted)],
            ),
            mock.patch.object(FV, "_live_text", side_effect=lambda: self.live_text),
            mock.patch.object(FV, "_umount_commands", return_value=[["umount", "-l"]]),
            mock.patch.object(FV.subprocess, "run", side_effect=run),
        ):
            return FV.release_stale_stable(log=self.logs.append, dry_run=dry_run)

    def test_an_unused_stable_root_is_released_and_logged_a_private_view_is_left(
        self,
    ) -> None:
        out = self.release()
        self.assertEqual([row["target"] for row in out["released"]], [self.target])
        self.assertEqual(self.calls, [["umount", "-l", self.target]])
        self.assertEqual((out["errors"], out["skipped"]), ([], []))
        self.assertEqual(len(self.logs), 1)
        self.assertIn(self.target, self.logs[0])
        self.assertIn(self.private, self.mounted)

    def test_a_launch_that_holds_the_live_lock_is_not_raced(self) -> None:
        # run.py takes the shared live lock before it lets go of the mount lock and keeps it for the device's whole life.
        mount_lock, live_lock = FV._stable_locks(self.target)
        launch = open(live_lock, "a")
        fcntl.flock(launch, fcntl.LOCK_SH)
        try:
            out = self.release()
            self.assertEqual(out["released"], [])
            self.assertEqual(out["skipped"][0]["why"], "in use by a launch")
            self.assertEqual(self.calls, [])
            self.assertIn(self.target, self.mounted)
        finally:
            launch.close()
        self.assertEqual(
            [row["target"] for row in self.release()["released"]], [self.target]
        )  # the launch ended
        self.assertTrue(mount_lock.exists())

    def test_a_launch_in_the_middle_of_its_mount_is_not_raced(self) -> None:
        mount_lock, _ = FV._stable_locks(self.target)
        launch = open(mount_lock, "a")
        fcntl.flock(launch, fcntl.LOCK_EX)
        try:
            self.assertEqual(self.release()["skipped"][0]["why"], "in use by a launch")
            self.assertEqual(self.calls, [])
        finally:
            launch.close()

    def test_a_process_that_names_the_root_keeps_it_even_with_no_lock_held(
        self,
    ) -> None:
        self.live_text = "SIMULATOR_ROOT=/Volumes/SystemRoot" + self.target + "\n"
        out = self.release()
        self.assertEqual(out["skipped"][0]["why"], "a process names this root")
        self.assertEqual(self.calls, [])

    def test_a_root_unmounted_while_the_locks_were_taken_is_left_alone(self) -> None:
        listings = iter([[(OLD_VIEW, self.target)], []])
        with (
            mock.patch.object(FV, "_view_mounts", side_effect=lambda: next(listings)),
            mock.patch.object(FV, "_live_text", return_value=""),
            mock.patch.object(FV.subprocess, "run") as run,
        ):
            out = FV.release_stale_stable()
        run.assert_not_called()
        self.assertEqual((out["released"], out["errors"]), ([], []))

    def test_the_sr_directory_age_no_longer_decides_anything(self) -> None:
        # A stable root untouched for a day is released only because nothing holds it; a fresh directory does not protect it.
        out = self.release()
        self.assertEqual(len(out["released"]), 1)
        self.assertNotIn(
            "st_mtime",
            (TOOLS / "frostline_views.py")
            .read_text()
            .split("def release_stale_stable", 1)[1]
            .split("def _key_doc", 1)[0],
        )

    def test_a_root_that_stays_mounted_or_times_out_is_an_error_not_an_exception(
        self,
    ) -> None:
        with (
            mock.patch.object(
                FV, "_view_mounts", return_value=[(OLD_VIEW, self.target)]
            ),
            mock.patch.object(FV, "_live_text", return_value=""),
            mock.patch.object(FV, "_umount_commands", return_value=[["umount", "-l"]]),
            mock.patch.object(
                FV.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("umount", 30),
            ),
        ):
            out = FV.release_stale_stable()
        self.assertEqual(out["released"], [])
        self.assertEqual(out["errors"][0]["error"], "still mounted after umount")

    def test_the_installer_step_never_fails_whatever_the_release_does(self) -> None:
        for failure in (
            subprocess.TimeoutExpired("umount", 30),
            OSError("state is gone"),
            RuntimeError("boom"),
        ):
            with (
                self.subTest(failure=repr(failure)),
                mock.patch.object(FV, "release_stale_stable", side_effect=failure),
            ):
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    rc = FV.main(["--release-stable"])
                self.assertEqual(rc, 0)
                self.assertTrue(json.loads(buffer.getvalue())["errors"])

    def test_dry_run_changes_nothing(self) -> None:
        out = self.release(dry_run=True)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(out["released"]), 1)


class ReleaseAViewThatDidNotPass(unittest.TestCase):
    """view_cache.py renames a view that did not pass its check to .revoked-<key>-<time> while it is mounted on the shared root."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.views = self.state / "protected/views"
        self.aside = self.views / f".revoked-{OLD_VIEW}-1700000000"
        (self.aside / "runtime-resources").mkdir(parents=True)
        two_hours_ago = time.time() - 7200
        os.utime(self.aside, (two_hours_ago, two_hours_ago))
        self.root = self.state / "sr-3d7028ce"
        self.target = str(self.root / "p/runtime-resources")
        Path(self.target).mkdir(parents=True)
        os.utime(self.root, (two_hours_ago, two_hours_ago))
        self.table = self.state / "mountinfo"
        self.table.write_text(
            f"645 453 8:1 {self.aside}/runtime-resources {self.target} ro,nosuid - ext4 /dev/root rw\n"
        )
        self.live_text = ""

    def run_with(self, call: Callable[[], dict]) -> dict:
        def reads(path: object, *a: object, **kw: object) -> object:
            at = self.table if path == "/proc/self/mountinfo" else path
            return open(at, *a, **kw)  # ty: ignore[no-matching-overload]

        def umount(cmd: list[str], **_kw: object) -> None:
            lines = self.table.read_text().splitlines(keepends=True)
            self.table.write_text("".join(x for x in lines if cmd[-1] not in x))

        with (
            mock.patch.object(FV, "open", side_effect=reads, create=True),
            mock.patch.object(FV, "_live_text", side_effect=lambda: self.live_text),
            mock.patch.object(FV, "_umount_commands", return_value=[["umount", "-l"]]),
            mock.patch.object(FV.subprocess, "run", side_effect=umount),
        ):
            return call()

    def test_down_all_and_an_update_release_its_mount(self) -> None:
        out = self.run_with(FV.release_stale_stable)
        self.assertEqual([row["target"] for row in out["released"]], [self.target])
        self.assertEqual(self.table.read_text(), "")

    def test_gc_releases_its_mount_and_then_removes_it(self) -> None:
        out = self.run_with(lambda: FV.gc(self.views, {}))
        self.assertEqual((out["stale_mounts_unmounted"], out["errors"]), (1, []))
        self.assertEqual(self.table.read_text(), "")
        self.assertFalse(self.aside.exists())

    def test_one_that_a_device_runs_on_is_never_touched(self) -> None:
        before = self.table.read_text()
        launch = open(FV._stable_locks(self.target)[1], "a")
        fcntl.flock(launch, fcntl.LOCK_SH)  # as run.py holds it for its whole life
        self.live_text = "SIMULATOR_ROOT=/Volumes/SystemRoot" + self.target + "\n"
        try:
            down = self.run_with(FV.release_stale_stable)
            gc = self.run_with(lambda: FV.gc(self.views, {}))
        finally:
            launch.close()
        self.assertEqual(down["released"], [])
        self.assertEqual(gc["stale_mounts_unmounted"], 0)
        self.assertEqual(self.table.read_text(), before)
        self.assertTrue((self.aside / "runtime-resources").is_dir())

    def test_gc_with_dry_run_only_says_it(self) -> None:
        before = self.table.read_text()
        self.run_with(lambda: FV.gc(self.views, {}, dry_run=True))
        self.assertEqual(self.table.read_text(), before)
        self.assertTrue(self.aside.is_dir())


class UpdateAndDownRelease(unittest.TestCase):
    def test_the_installer_releases_before_setup_and_never_fails_on_it(self) -> None:
        release = INSTALL.index('doit "Release unused shared stable views"')
        self.assertLess(release, INSTALL.index('log "RUN frostline setup"'))
        self.assertIn("--release-stable", INSTALL[release - 300 : release])
        self.assertIn(
            "return 0   # best effort", (TOOLS / "frostline_views.py").read_text()
        )

    def test_the_installer_step_survives_an_older_kits_tool_that_does_not_know_the_flag(
        self,
    ) -> None:
        # A rollback runs the step with the target (older) kit's frostline_views.py: argparse exits 2 on --release-stable.
        line = next(
            row.strip()
            for row in INSTALL.splitlines()
            if row.strip().startswith("release_stable_views(){")
        )
        self.assertIn("|| true", line)
        with tempfile.TemporaryDirectory() as tmp:
            old_tool = Path(tmp) / "frostline_views.py"
            old_tool.write_text(
                "import argparse\nap = argparse.ArgumentParser()\nap.add_argument('--dry-run')\nap.parse_args()\n"
            )
            tools = Path(tmp) / "stack/tools"
            tools.mkdir(parents=True)
            old_tool.rename(tools / "frostline_views.py")
            ran = subprocess.run(
                [
                    "bash",
                    "-c",
                    'as_account() { "$@"; }\n' + line + "\nrelease_stable_views",
                ],
                env={**os.environ, "PREFIX": tmp},
                capture_output=True,
                text=True,
            )
            self.assertEqual(ran.returncode, 0)
            self.assertIn(
                "unrecognized arguments", ran.stderr
            )  # the old tool did fail; the step did not


if __name__ == "__main__":
    unittest.main()
