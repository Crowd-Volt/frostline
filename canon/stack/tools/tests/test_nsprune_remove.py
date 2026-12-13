"""nsprune's namespace removal walks and removes by folder fd: a folder below the namespace that is swapped for a link while the
removal runs is removed as a link, and the folder the link names keeps its files. A plain namespace is removed whole."""

import importlib.util
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "nsprune_under_test", HERE.parent / "nsprune.py"
)
assert spec is not None and spec.loader is not None
nsprune: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nsprune)


class Remove(unittest.TestCase):
    def setUp(self) -> None:
        base = Path(scratch_dir(self.addCleanup))
        self.ns = base / "dn-0123abcd"
        self.folder = self.ns / "p/Documents"
        self.folder.mkdir(parents=True)
        self.outside = base / "outside"
        self.outside.mkdir()
        for name in ("a", "b", "c"):
            (self.folder / name).write_text("guest")
            (self.outside / name).write_text("kept")

    def test_a_plain_namespace_is_removed_whole(self) -> None:
        os.symlink(self.outside, self.ns / "p/link")
        self.assertEqual(nsprune.remove(str(self.ns)), 0)
        self.assertFalse(os.path.lexists(self.ns))
        self.assertEqual(sorted(os.listdir(self.outside)), ["a", "b", "c"])

    def test_a_folder_swapped_for_a_link_during_the_removal_is_not_followed(
        self,
    ) -> None:
        real_unlink = os.unlink
        swapped: list[bool] = []

        def unlink(path: str, *, dir_fd: int | None = None) -> None:
            if not swapped:
                # after the walk listed the folder, before its names are gone
                swapped.append(True)
                os.rename(self.folder, self.folder.with_name("Documents.moved"))
                os.symlink(self.outside, self.folder)
            real_unlink(path, dir_fd=dir_fd)

        with mock.patch.object(os, "unlink", unlink):
            nsprune.remove(str(self.ns))
        self.assertTrue(swapped)
        self.assertEqual(sorted(os.listdir(self.outside)), ["a", "b", "c"])
        self.assertTrue(all((self.outside / n).read_text() == "kept" for n in "abc"))


if __name__ == "__main__":
    unittest.main()


class SpareViewFolders(unittest.TestCase):
    """a launch's spare view build folder (protected/views/.ns-<hex>, launch.py tree_grant) goes with its namespace: `own` takes
    both, `stale` takes a spare whose namespace is gone and keeps one whose namespace is still there"""

    def setUp(self) -> None:
        self.R = Path(scratch_dir(self.addCleanup))
        self.views = self.R / "protected/views"
        self.views.mkdir(parents=True)
        for patch in (
            mock.patch.object(nsprune, "R", str(self.R)),
            mock.patch.object(nsprune, "mounts", return_value=[]),
            mock.patch.object(nsprune, "users", return_value=(set(), set())),
            mock.patch.object(nsprune, "busy", return_value=None),
            mock.patch.object(nsprune, "age", return_value=1e9),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def run_prune(self, *argv: str) -> None:
        with mock.patch("builtins.print"):
            self.assertEqual(nsprune.main(list(argv)), 0)

    def test_own_takes_the_namespace_and_its_spare(self) -> None:
        (self.R / "dn-0123abcd/p").mkdir(parents=True)
        (self.views / ".ns-0123abcd/p").mkdir(parents=True)
        (self.views / ".ns-89abcdef").mkdir()
        self.run_prune("own", str(self.R / "dn-0123abcd"))
        self.assertFalse((self.R / "dn-0123abcd").exists())
        self.assertEqual(sorted(os.listdir(self.views)), [".ns-89abcdef"])

    def test_stale_takes_only_the_spares_whose_namespace_is_gone(self) -> None:
        (self.R / "dn-89abcdef").mkdir()
        for name in (".ns-0123abcd", ".ns-89abcdef", ".ns-zz", "f0a3"):
            (self.views / name).mkdir()
        self.run_prune("stale", str(self.R / "dn-89abcdef"))
        self.assertEqual(
            sorted(os.listdir(self.views)), [".ns-89abcdef", ".ns-zz", "f0a3"]
        )
