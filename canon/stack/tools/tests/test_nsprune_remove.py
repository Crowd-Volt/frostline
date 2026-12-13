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
