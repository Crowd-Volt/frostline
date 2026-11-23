"""dj-field: the B7 review's two High items on main's member-output publication (REVIEW-DESIGN-member-stage-paths.md).

High 1: the folder walk proved neither ownership nor continued containment: an existing folder (not made by this request) was
granted because the service user owned it, a folder of another principal on the way was written into, and a folder renamed,
replaced or moved out of the stage after it was opened still received the output.
High 2: an ACL failure fell back to 0777 folders and 0666 files, readable and writable by every account on the box.
The stage admission tests exercise both lookup implementations. Publication uses a pinned component-by-component walk.
"""

import errno
import os
import stat
import tempfile
import unittest
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_flow_maestro import F

U = F.USERS


def lookups() -> Iterator[str]:
    """run a test body under each lookup implementation"""
    for name, value in (("openat2", []), ("openat", [False])):
        saved = list(U._OPENAT2)
        U._OPENAT2[:] = value
        try:
            yield name
        finally:
            U._OPENAT2[:] = saved


def acl_supported(path: Path) -> bool:
    try:
        os.setxattr(
            str(path),
            "system.posix_acl_access",
            U._acl([(1, 7, 0xFFFFFFFF), (4, 5, 0xFFFFFFFF), (0x20, 5, 0xFFFFFFFF)]),
        )
        return True
    except OSError:
        return False


class StageSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stage = self.t / "stage"
        self.stage.mkdir()
        self.outside = self.t / "outside"
        self.outside.mkdir()

    def outputs(
        self, stack: ExitStack, uid: int | None = None, strict: bool = False
    ) -> "U.Outputs":
        uid = os.getuid() if uid is None else uid
        stack.enter_context(patch.object(U, "user_uid", return_value=uid))
        stack.enter_context(patch.object(U, "stage_roots", return_value=[self.stage]))
        if (
            uid != os.getuid()
        ):  # a member uid this test cannot own files as: the stage root counts as theirs

            def split(user: str, path: object) -> tuple[int, str]:
                p = os.path.normpath(os.path.abspath(str(path)))
                r = str(self.stage)
                if p != r and not p.startswith(r + "/"):
                    raise U.StageError(13, "outside the stage", str(path))
                return os.open(
                    r, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
                ), p[len(r) + 1 :]

            stack.enter_context(patch.object(U, "stage_split", side_effect=split))
        return U.Outputs("synthetic", self.t / "scratch", strict_acl=strict)

    # High 2 -------------------------------------------------------------------------------------------------------------
    def test_acl_failure_fails_closed_with_private_recovery(self) -> None:
        for _ in lookups():
            with self.subTest(lookup=_), ExitStack() as stack:
                target = self.stage / ("take-" + _)
                out = self.outputs(stack)
                scratch = Path(out.dir(target))
                (scratch / "video.mp4").write_bytes(b"frames")
                with patch.object(
                    U.os,
                    "setxattr",
                    side_effect=OSError(errno.ENOTSUP, "ACL unavailable"),
                ):
                    problems = out.finish()
                self.assertTrue(problems)
                self.assertTrue(out.recovery)
                self.assertEqual(
                    (scratch / "video.mp4").read_bytes(), b"frames"
                )  # kept, private
                self.assertEqual(
                    stat.S_IMODE(os.stat(self.t / "scratch").st_mode), 0o700
                )
                for p in [target, *target.rglob("*")] if target.exists() else []:
                    mode = stat.S_IMODE(os.lstat(p).st_mode)
                    self.assertFalse(
                        mode & 0o007, f"{p} is open to every account: {oct(mode)}"
                    )

    def test_grant_never_falls_back_to_open_modes(self) -> None:
        f = self.stage / "f"
        f.write_bytes(b"x")
        os.chmod(f, 0o600)
        fd = os.open(f, os.O_RDONLY)
        try:
            with patch.object(
                U.os, "setxattr", side_effect=OSError(errno.ENOTSUP, "ACL unavailable")
            ):
                with self.assertRaises(OSError):
                    U.grant(fd, 12345, False)
                with self.assertRaises(OSError):
                    U.grant(fd, 12345, False, read_only=True)
        finally:
            os.close(fd)
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)

    # High 1 -------------------------------------------------------------------------------------------------------------
    def test_a_folder_that_was_already_there_is_not_granted(self) -> None:
        if not acl_supported(self.t):
            self.skipTest("no POSIX ACLs on this filesystem")
        for _ in lookups():
            with self.subTest(lookup=_), ExitStack() as stack:
                existing = self.stage / ("there-" + _)
                existing.mkdir(mode=0o700)
                ino = os.stat(existing).st_ino
                granted = []
                real = U.grant

                def spy(
                    fd: int,
                    uid: int,
                    is_dir: bool,
                    granted: list = granted,
                    real: Callable[..., None] = real,
                    **kw: object,
                ) -> None:
                    granted.append(os.fstat(fd).st_ino)
                    real(fd, uid, is_dir, **kw)

                stack.enter_context(patch.object(U, "grant", side_effect=spy))
                out = self.outputs(stack)
                scratch = Path(out.dir(existing))
                (scratch / "a.png").write_bytes(b"png")
                self.assertEqual(out.finish(), [])
                self.assertNotIn(ino, granted)
                self.assertEqual((existing / "a.png").read_bytes(), b"png")
                made = self.stage / ("made-" + _)
                out2 = self.outputs(stack)
                (Path(out2.dir(made)) / "b.png").write_bytes(b"png")
                self.assertEqual(out2.finish(), [])
                self.assertIn(
                    os.stat(made).st_ino, granted
                )  # the folder this request made is still the member's

    def test_a_folder_of_another_principal_on_the_way_is_refused(self) -> None:
        member = (
            os.getuid() + 54321
        )  # files this test makes belong to someone other than the member
        for _ in lookups():
            with self.subTest(lookup=_), ExitStack() as stack:
                foreign = self.stage / ("foreign-" + _)
                foreign.mkdir()
                out = self.outputs(stack, uid=member)
                scratch = Path(out.dir(foreign / "take"))
                (scratch / "video.mp4").write_bytes(b"frames")
                problems = out.finish()
                self.assertTrue(problems)
                self.assertEqual(list(foreign.iterdir()), [])

    def test_a_service_made_folder_for_this_member_may_be_reused(self) -> None:
        member = os.getuid() + 54321
        if not acl_supported(self.t):
            self.skipTest("no POSIX ACLs on this filesystem")
        with ExitStack() as stack:
            earlier = self.stage / "earlier"
            earlier.mkdir()
            fd = os.open(earlier, os.O_RDONLY | os.O_DIRECTORY)
            try:
                U.grant(fd, member, True)
            finally:
                os.close(fd)
            out = self.outputs(stack, uid=member)
            (Path(out.dir(earlier / "take")) / "v").write_bytes(b"v")
            self.assertEqual(out.finish(), [])
            self.assertEqual((earlier / "take" / "v").read_bytes(), b"v")

    def _swap_after_opening_target(
        self, stack: ExitStack, swap: Callable[[], None]
    ) -> None:
        real = U.Outputs._target

        def target(this: U.Outputs, path: str, mkdir: bool) -> int:
            fd = real(this, path, mkdir)
            if mkdir:
                swap()
            return fd

        stack.enter_context(patch.object(U.Outputs, "_target", target))

    def test_folder_moved_replaced_or_linked_after_open_gets_nothing(self) -> None:
        for how in ("moved-out", "replaced-by-dir", "replaced-by-link"):
            for _ in lookups():
                with self.subTest(how=how, lookup=_), ExitStack() as stack:
                    base = self.stage / f"{how}-{_}"
                    base.mkdir()
                    away = self.outside / f"{how}-{_}"
                    kept = self.stage / f"{how}-{_}.old"

                    def swap(
                        base: Path = base,
                        away: Path = away,
                        kept: Path = kept,
                        how: str = how,
                    ) -> None:
                        if how == "moved-out":
                            os.rename(base, away)
                            base.mkdir()
                        elif how == "replaced-by-dir":
                            os.rename(base, kept)
                            base.mkdir()
                        else:
                            os.rename(base, kept)
                            base.symlink_to(self.outside)

                    out = self.outputs(stack)
                    scratch = Path(out.dir(base / "take"))
                    (scratch / "video.mp4").write_bytes(b"frames")
                    self._swap_after_opening_target(stack, swap)
                    problems = out.finish()
                    self.assertTrue(problems, how)
                    for gone in (away, kept, self.outside):
                        if gone.exists():
                            self.assertFalse(
                                list(gone.rglob("video.mp4")),
                                f"{how}: output landed in {gone}",
                            )

    def test_cross_device_copy_is_rolled_back_when_revalidation_fails(self) -> None:
        with ExitStack() as stack:
            out = self.outputs(stack)
            dest = self.stage / "take"
            src = Path(out.file(dest))
            src.write_bytes(b"result")
            real_rename = os.rename

            def rename(
                src: str,
                dst: str,
                *,
                src_dir_fd: int | None = None,
                dst_dir_fd: int | None = None,
            ) -> None:
                if src_dir_fd != dst_dir_fd:
                    raise OSError(errno.EXDEV, "different filesystems")
                real_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

            real_check = out._still

            def still(path: str, fd: int) -> None:
                if dest.exists():
                    raise OSError(errno.ESTALE, "publication directory changed")
                real_check(path, fd)

            with (
                patch.object(U.os, "rename", rename),
                patch.object(out, "_still", still),
            ):
                self.assertTrue(out.finish())
            self.assertFalse(dest.exists())
            self.assertEqual(src.read_bytes(), b"result")

    def test_merge_rolls_back_new_children_and_preserves_existing_files(self) -> None:
        with ExitStack() as stack:
            out = self.outputs(stack)
            dest = self.stage / "take"
            frames = dest / "frames"
            frames.mkdir(parents=True)
            (frames / "existing").write_bytes(b"keep")
            src = Path(out.dir(dest)) / "frames"
            src.mkdir()
            (src / "new").write_bytes(b"result")
            real_check = out._still

            def still(path: str, fd: int) -> None:
                if (frames / "new").exists():
                    raise OSError(errno.ESTALE, "publication directory changed")
                real_check(path, fd)

            with patch.object(out, "_still", still):
                self.assertTrue(out.finish())
            self.assertEqual(list(frames.iterdir()), [frames / "existing"])
            self.assertEqual((src / "new").read_bytes(), b"result")

    def test_copy_only_is_checked_and_rolled_back(self) -> None:
        with ExitStack() as stack:
            out = self.outputs(stack)
            source = self.t / "report"
            source.write_bytes(b"copy")
            dest = self.stage / "saved"
            out.file(dest, copy_from=source)
            real_check = out._still

            def still(path: str, fd: int) -> None:
                if dest.exists():
                    raise OSError(errno.ESTALE, "publication directory changed")
                real_check(path, fd)

            with patch.object(out, "_still", still):
                self.assertTrue(out.finish())
            self.assertFalse(dest.exists())
            self.assertEqual(source.read_bytes(), b"copy")

    def test_empty_directory_is_revalidated_before_grant(self) -> None:
        with ExitStack() as stack:
            out = self.outputs(stack)
            out.dir(self.stage / "empty")
            with (
                patch.object(out, "_still", side_effect=OSError(errno.ESTALE, "moved")),
                patch.object(out, "_grant") as grant,
            ):
                self.assertTrue(out.finish())
            grant.assert_not_called()


if __name__ == "__main__":
    unittest.main()
