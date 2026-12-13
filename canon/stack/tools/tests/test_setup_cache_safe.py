"""setup refuses a cache another account could change (cache_safe, run by cache_lock on every route that writes the cache):
the cache root is the running account's real folder, and neither it, a folder above it, its runtimes/, work/ and tools/, nor
anything directly in those can be written by another account. A refused cache is not repaired in place.
Run: python3 -m unittest canon/stack/tools/tests/test_setup_cache_safe.py"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_setup as S  # noqa: E402


class TheCacheCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.top / "cache"

    def locked(self, cache: Path | None = None) -> None:
        with S.cache_lock(cache or self.cache):
            pass

    def refused(self, said: str, cache: Path | None = None) -> None:
        cache = cache or self.cache
        had = os.path.lexists(cache / ".lock")
        with self.assertRaisesRegex(
            S.SetupError, f"setup does not trust the cache {cache}: .*{said}"
        ) as got:
            self.locked(cache)
        text = str(got.exception)
        self.assertIn(f"rm -rf {cache}", text)
        self.assertIn("--cache-dir", text)
        self.assertNotIn(
            "chmod", text
        )  # no "fix the mode and carry on": the contents may be changed already
        self.assertEqual(
            os.path.lexists(cache / ".lock"), had
        )  # refused before the lock file is opened

    def test_a_cache_of_this_account_alone_is_taken(self) -> None:
        self.locked()
        for n in S.CACHE_FOLDERS:
            (self.cache / n).mkdir(mode=0o755)
            (self.cache / n / "entry").mkdir(mode=0o755)
        self.locked()

    def test_a_folder_every_account_can_write_is_refused(self) -> None:
        for where in ("", *S.CACHE_FOLDERS):
            with (
                self.subTest(folder=where or "the cache root"),
                tempfile.TemporaryDirectory() as t,
            ):
                cache = Path(t).resolve() / "cache"
                (cache / where).mkdir(parents=True, exist_ok=True)
                (cache / where).chmod(0o777)
                self.refused("can be written by every account", cache)

    def test_what_this_run_uses_inside_the_three_is_checked_too(self) -> None:
        """the top of a layer, a work folder, a staging folder and a tool's folder: one lstat each"""
        for rel in (
            "runtimes/key",
            "runtimes/.staging-key",
            "work/key",
            "tools/7zip",
            "runtimes/key.setup.json",
        ):
            with self.subTest(entry=rel), tempfile.TemporaryDirectory() as t:
                cache = Path(t).resolve() / "cache"
                p = cache / rel
                p.parent.mkdir(parents=True)
                if rel.endswith(".json"):
                    p.write_text("{}")
                else:
                    p.mkdir()
                p.chmod(0o777 if p.is_dir() else 0o666)
                self.refused(f"{p} can be written by every account", cache)

    def test_a_folder_above_the_cache_is_checked_and_a_sticky_one_is_not_a_writer(
        self,
    ) -> None:
        self.top.chmod(0o777)
        try:
            self.refused(f"{self.top} can be written by every account")
            self.top.chmod(
                0o1777
            )  # like /tmp: no other account can rename the cache away
            self.locked()
        finally:
            self.top.chmod(0o700)

    def test_a_link_or_a_file_in_place_of_a_folder_is_refused(self) -> None:
        self.cache.mkdir()
        (self.top / "elsewhere").mkdir()
        os.symlink(self.top / "elsewhere", self.cache / "runtimes")
        self.refused("runtimes is not a folder")
        (self.cache / "runtimes").unlink()
        (self.cache / "work").write_text("a plain file")
        self.refused("work is not a folder")

    def test_a_cache_root_that_is_a_link_is_refused(self) -> None:
        """SEC-2838 R1: the link itself was lstat'ed and passed, and its parents were walked instead of the target's"""
        open_dir = self.top / "open"
        (open_dir / "real").mkdir(parents=True)
        open_dir.chmod(0o777)
        (open_dir / "real").chmod(0o777)
        os.symlink(open_dir / "real", self.cache)
        try:
            self.refused("is a link or below one")
        finally:
            open_dir.chmod(0o700)

    def test_the_default_cache_is_the_real_folder_behind_a_link(self) -> None:
        xdg = self.top / "xdg"
        xdg.mkdir()
        open_dir = self.top / "open"
        (open_dir / "real").mkdir(parents=True)
        open_dir.chmod(0o777)
        (open_dir / "real").chmod(0o777)
        os.symlink(open_dir / "real", xdg / "frostline")
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("FROSTLINE_CACHE", "FROSTLINE_HOME")
        }
        try:
            with mock.patch.dict(
                os.environ, dict(env, XDG_CACHE_HOME=str(xdg)), clear=True
            ):
                cache = S.cache_root(None)
            self.assertEqual(cache, open_dir / "real")
            self.refused("can be written by every account", cache)
        finally:
            open_dir.chmod(0o700)

    def test_the_lock_file_is_not_followed(self) -> None:
        self.cache.mkdir()
        os.symlink(self.top / "planted", self.cache / ".lock")
        with self.assertRaises(OSError):
            self.locked()
        self.assertFalse((self.top / "planted").exists())

    def test_a_cache_of_another_account_is_refused(self) -> None:
        self.cache.mkdir()
        with mock.patch.object(S.os, "geteuid", return_value=os.geteuid() + 1):
            self.refused("belongs to uid")

    def test_setup_makes_nothing_writable_by_group_or_others(self) -> None:
        old = os.umask(0o002)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                S.main(["--list"])
            self.assertEqual(os.umask(0o002) & 0o022, 0o022)
        finally:
            os.umask(old)


class TheToolRoutes(unittest.TestCase):
    """SEC-2838 R2: --runtime-tools and --fetch-tools write the cache too, so they take the lock (and its check) first"""

    def setUp(self) -> None:
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.top / "cache"
        self.enterContext(mock.patch.dict(os.environ, {"FROSTLINE_HOME": ""}))

    def run_main(self, *argv: str) -> int:
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            rc = S.main([*argv, "--cache-dir", str(self.cache), "--json"])
        self.said = err.getvalue()
        return rc

    def test_runtime_tools_refuses_an_open_runtimes_folder_before_writing(self) -> None:
        (self.cache / "runtimes").mkdir(parents=True)
        (self.cache / "runtimes").chmod(0o777)
        dmg = self.top / "x.dmg"
        dmg.write_bytes(b"x")
        with (
            mock.patch.object(S, "extract_runtime_tools") as extract,
            mock.patch.object(S, "tools") as tools,
        ):
            rc = self.run_main("--runtime-tools", "--runtime-tools-dmg", str(dmg))
        self.assertEqual(rc, 2)
        extract.assert_not_called()
        tools.assert_not_called()
        self.assertEqual(list((self.cache / "runtimes").iterdir()), [])

    def test_fetch_tools_refuses_an_open_tools_folder_before_downloading(self) -> None:
        (self.cache / "tools").mkdir(parents=True)
        (self.cache / "tools").chmod(0o777)
        fetched = mock.Mock(return_value={})
        with (
            mock.patch.object(S, "tools", fetched),
            mock.patch.object(
                S, "_fetch", return_value=mock.Mock(download_tools=fetched)
            ),
        ):
            rc = self.run_main("--fetch-tools")
        self.assertEqual(rc, 2)
        fetched.assert_not_called()
        self.assertEqual(list((self.cache / "tools").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
