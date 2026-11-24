"""The pinned push-file lock accepts only private regular lock inodes."""

import os
import stat
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import appdata
from _scratch import scratch_dir


class PushStoreLockTest(unittest.TestCase):
    def test_pinned_lock_validates_metadata_before_flock(self) -> None:
        parent = Path(scratch_dir())
        store = parent / "store"
        parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, parent_fd)
        with appdata.store_lock(store, parent_fd=parent_fd):
            pass

        mode = stat.S_IFREG | 0o600
        uid = os.getuid()
        cases = {
            "type": SimpleNamespace(
                st_mode=stat.S_IFIFO | 0o600, st_uid=uid, st_nlink=1
            ),
            "owner": SimpleNamespace(st_mode=mode, st_uid=uid + 1, st_nlink=1),
            "links": SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=2),
        }
        for name, metadata in cases.items():
            with (
                self.subTest(name=name),
                mock.patch.object(appdata.os, "fstat", return_value=metadata),
                self.assertRaisesRegex(ValueError, "private regular file"),
                appdata.store_lock(store, parent_fd=parent_fd),
            ):
                self.fail("invalid lock accepted")
