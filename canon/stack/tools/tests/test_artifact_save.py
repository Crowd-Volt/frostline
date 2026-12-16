"""dj-field B7: `frostline artifacts save ID DEST` copies a whole code-mode artifact to a file of the caller's.

Review REVIEW-DESIGN-member-stage-paths.md (Medium, readback): byte-for-byte output for a large allowed artifact, another
caller's handle, a missing or invalid handle, an existing destination, interruption and retry. The folder is made by the
caller (OutputDirectory), never by the service user, so no privileged walk or grant is involved.
"""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_artifacts as art
import frostline_client_main as client


def publish(root: Path, data: bytes, kind: str = "recording") -> str:
    work = root / "out" / art.WORKSPACE
    work.mkdir(parents=True, exist_ok=True)
    src = work / f"src-{len(data)}"
    src.write_bytes(data)
    return art.publish(root, src, kind, "run1")["id"]


class ArtifactSave(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.alice = self.tmp / "alice-area"
        self.bob = self.tmp / "bob-area"
        self.home = self.tmp / "home"
        self.home.mkdir()

    def save(self, root: Path, *argv: str) -> dict:
        return art.cli(root, ["save", *argv], open_dir=client._pinned_folder)

    def test_large_artifact_is_saved_byte_for_byte_into_new_folders(self) -> None:
        data = os.urandom(3 * art.SAVE_CHUNK + 12345)
        aid = publish(self.alice, data)
        dest = self.home / "takes" / "lane1" / "deep" / "take.mp4"
        reply = self.save(self.alice, aid, str(dest))
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["bytes"], len(data))
        self.assertEqual(reply["path"], str(dest))
        self.assertEqual(dest.read_bytes(), data)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            [p.name for p in dest.parent.iterdir()], ["take.mp4"]
        )  # no partial left

    def test_maximum_utf8_name_is_saved(self) -> None:
        aid = publish(self.alice, b"data")
        dest = self.home / ("界" * 85)
        reply = self.save(self.alice, aid, str(dest))
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(dest.read_bytes(), b"data")
        self.assertEqual(list(self.home.iterdir()), [dest])

    def test_invalid_leaf_never_creates_parent_directories(self) -> None:
        aid = publish(self.alice, b"data")
        for leaf in ("..", ".", "x" * 256, ""):
            with self.subTest(leaf=leaf):
                reply = self.save(self.alice, aid, f"{self.home}/new/{leaf}")
                self.assertEqual(reply.get("error"), "usage", reply)
                self.assertFalse((self.home / "new").exists())

    def test_missing_payload_reports_the_source_and_skips_cleanup(self) -> None:
        aid = publish(self.alice, b"data")
        (art.catalog(self.alice) / aid / "data").unlink()
        with mock.patch.object(art.os, "unlink", side_effect=PermissionError) as unlink:
            reply = self.save(self.alice, aid, str(self.home / "take"))
        self.assertEqual(reply["error"], "not-found", reply)
        unlink.assert_not_called()

    def test_empty_artifact_and_exact_size(self) -> None:
        aid = publish(self.alice, b"")
        dest = self.home / "empty"
        self.assertTrue(self.save(self.alice, aid, str(dest))["ok"])
        self.assertEqual(dest.read_bytes(), b"")

    def test_another_callers_handle_is_not_found_and_makes_nothing(self) -> None:
        aid = publish(self.bob, b"bob's take")
        publish(self.alice, b"x")
        dest = self.home / "new" / "take"
        reply = self.save(self.alice, aid, str(dest))
        self.assertEqual(reply["error"], "not-found", reply)
        self.assertFalse((self.home / "new").exists())

    def test_missing_and_invalid_ids(self) -> None:
        publish(self.alice, b"x")
        self.assertEqual(
            self.save(self.alice, "0" * 32, str(self.home / "a"))["error"], "not-found"
        )
        self.assertEqual(
            self.save(self.alice, "../../etc", str(self.home / "a"))["error"], "usage"
        )
        self.assertFalse((self.home / "a").exists())

    def test_existing_file_is_kept(self) -> None:
        aid = publish(self.alice, b"new")
        dest = self.home / "take"
        dest.write_bytes(b"old")
        reply = self.save(self.alice, aid, str(dest))
        self.assertEqual(reply["error"], "exists", reply)
        self.assertEqual(dest.read_bytes(), b"old")
        self.assertEqual([p.name for p in self.home.iterdir()], ["take"])

    def test_planted_link_at_dest_is_not_followed(self) -> None:
        aid = publish(self.alice, b"new")
        outside = self.tmp / "sentinel"
        outside.write_bytes(b"keep")
        (self.home / "take").symlink_to(outside)
        reply = self.save(self.alice, aid, str(self.home / "take"))
        self.assertFalse(reply["ok"])
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertTrue((self.home / "take").is_symlink())

    def test_link_in_the_folder_path_is_refused(self) -> None:
        aid = publish(self.alice, b"new")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.home / "via").symlink_to(elsewhere)
        reply = self.save(self.alice, aid, str(self.home / "via" / "take"))
        self.assertEqual(reply["error"], "path", reply)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_interrupted_copy_leaves_nothing_and_a_retry_succeeds(self) -> None:
        data = os.urandom(2 * art.SAVE_CHUNK + 7)
        aid = publish(self.alice, data)
        dest = self.home / "take"
        real_write = os.write
        calls = []

        def flaky(fd: int, buf: memoryview) -> int:
            calls.append(1)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real_write(fd, buf)

        with mock.patch.object(art.os, "write", flaky):
            reply = self.save(self.alice, aid, str(dest))
        self.assertEqual(reply["error"], "path", reply)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertTrue(self.save(self.alice, aid, str(dest))["ok"])
        self.assertEqual(dest.read_bytes(), data)

    def test_payload_that_does_not_match_its_handle_is_refused(self) -> None:
        aid = publish(self.alice, b"12345")
        (art.catalog(self.alice) / aid / "data").write_bytes(b"123")
        reply = self.save(self.alice, aid, str(self.home / "t"))
        self.assertEqual(reply["error"], "not-found", reply)
        self.assertFalse((self.home / "t").exists())

    def test_save_needs_the_installed_command(self) -> None:
        aid = publish(self.alice, b"x")
        self.assertEqual(
            art.cli(self.alice, ["save", aid, str(self.home / "t")])["error"], "usage"
        )

    def test_client_entry_resolves_the_callers_area(self) -> None:
        # the member's own run files: XDG_STATE_HOME/frostline/code-mode-files, as the Go broker keeps them
        state = self.tmp / "state"
        mine = state / "frostline" / "code-mode-files"
        mine.mkdir(parents=True)
        aid = publish(mine, b"abc")
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)}, clear=False),
            contextlib.redirect_stdout(out),
        ):
            os.environ.pop("FROSTLINE_MCP_RUN_AUTH", None)
            code = client.artifacts_as_caller(["save", aid, str(self.home / "t")])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual((self.home / "t").read_bytes(), b"abc")


if __name__ == "__main__":
    unittest.main()
