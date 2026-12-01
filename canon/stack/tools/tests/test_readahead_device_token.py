"""coldstart: readahead records name the file system, not st_dev, so a boot that renumbers the disks still prefetches.
Run: python3 -m unittest canon/stack/tools/tests/test_readahead_device_token.py

MEASURED lab-board1: the OS disk was sda on some boots and sdb on others; every record named the other number, the replay at the
start of `up` read 0 bytes and skipped ~2,400 files, and the first start took 74-81 s against 38-46 s."""

from __future__ import annotations

import contextlib
import importlib.util
import marshal
import os
import shutil
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from types import ModuleType
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "readahead.py"
VERDICTS = HERE.parents[3] / "runtime/ui-runtime-inputs/verdicts.py"
FS = 0xEA5F56FDC54A1533  # a file system's statfs id, as device_token reports it


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


readahead = load("readahead_device_token", TOOL)


@contextlib.contextmanager
def renumbered(offset: int) -> Generator[None]:
    """os.stat and os.fstat report st_dev + offset: the same files after the disks were enumerated in another order"""
    real_stat, real_fstat = os.stat, os.fstat

    def shift(st: os.stat_result) -> os.stat_result:
        fields = list(st[:10])
        fields[2] += offset
        extra = [
            st.st_atime,
            st.st_mtime,
            st.st_ctime,
            st.st_atime_ns,
            st.st_mtime_ns,
            st.st_ctime_ns,
        ]
        return os.stat_result(fields + extra)

    with (
        mock.patch.object(os, "stat", lambda p, *a, **k: shift(real_stat(p, *a, **k))),
        mock.patch.object(os, "fstat", lambda fd: shift(real_fstat(fd))),
    ):
        yield


def one_file_system(dev: int) -> int:
    return FS


def raw_device(dev: int) -> int:
    return dev


class Records(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.records = self.root / "readahead"
        self.records.mkdir()
        self.files = []
        for name in ("lib-a", "lib-b"):
            path = self.root / name
            path.write_bytes(os.urandom(256 * 1024))
            self.files.append(str(path))
        self.ids = mock.patch.object(readahead, "_dev_id", one_file_system)
        self.ids.start()
        self.addCleanup(self.ids.stop)

    def working_set(self) -> Path:
        """a version 1 record written by record() itself"""
        out = self.records / "key.marshal"
        present = {path: [(0, os.path.getsize(path))] for path in self.files}
        with (
            mock.patch.object(readahead, "present", return_value=present),
            mock.patch.object(readahead, "descendants", return_value=set()),
        ):
            readahead.record([], out)
        return out

    def order_rows(
        self,
    ) -> list[tuple[int, str, int, int, int, int, list[tuple[int, int]]]]:
        rows = []
        for path in self.files:
            st = os.stat(path)
            rows.append(
                (
                    0,
                    path,
                    readahead._dev_id(st.st_dev),
                    st.st_ino,
                    st.st_size,
                    st.st_mtime_ns,
                    [(0, st.st_size)],
                )
            )
        return rows

    def order_record(self, rows: list) -> Path:
        out = self.records / "key.order.marshal"
        out.write_bytes(
            marshal.dumps({"version": 2, "recorded": 0.0, "stats": {}, "order": rows})
        )
        return out

    def test_the_record_stores_the_file_system_not_the_device_number(self) -> None:
        record = marshal.loads(self.working_set().read_bytes())
        self.assertEqual({entry[1] for entry in record["files"]}, {FS})

    def test_a_renumbered_disk_still_prefetches(self) -> None:
        self.working_set()
        with renumbered(16):
            result = readahead.replay(self.records, "key")
        self.assertEqual(
            (result["skipped_files"], result["issued_bytes"]), (0, 2 * 256 * 1024)
        )

    def test_a_renumbered_disk_still_prefetches_in_first_touch_order(self) -> None:
        self.order_record(self.order_rows())
        with (
            renumbered(16),
            mock.patch.object(readahead, "_warm_sample", return_value=None),
        ):
            result = readahead.replay_order(self.records, "key", "key")
        self.assertEqual(result["mode"], "order")
        # read now, or found already in the page cache (where the file system can say so): either way the files were accepted
        self.assertEqual(
            result["read_bytes"] + result["already_resident_bytes"], 2 * 256 * 1024
        )
        self.assertFalse(result["skipped_files"])

    def test_the_warm_sample_sees_the_files_on_a_renumbered_disk(self) -> None:
        jobs = [(row[1], row[2:6], 0, 64 * 1024, 0) for row in self.order_rows()]
        # the page cache probe (RWF_NOWAIT) is not offered by every file system: what is tested is which files it is asked about
        with (
            renumbered(16),
            mock.patch.object(
                os, "preadv", lambda fd, buffers, offset, flags: len(buffers[0])
            ),
        ):
            self.assertEqual(
                readahead._warm_sample(jobs)["sampled_bytes"], 2 * 64 * 1024
            )
            with mock.patch.object(readahead, "_dev_id", lambda dev: FS + 1):
                self.assertEqual(readahead._warm_sample(jobs)["sampled_bytes"], 0)

    def test_with_the_raw_device_number_a_renumbered_disk_prefetched_nothing(
        self,
    ) -> None:
        """the behaviour before"""
        with mock.patch.object(readahead, "_dev_id", raw_device):
            self.working_set()
            with renumbered(16):
                result = readahead.replay(self.records, "key")
        self.assertEqual((result["skipped_files"], result["issued_bytes"]), (2, 0))

    def test_another_file_system_is_not_prefetched(self) -> None:
        self.working_set()
        with (
            renumbered(16),
            mock.patch.object(readahead, "_dev_id", lambda dev: FS + 1),
        ):
            result = readahead.replay(self.records, "key")
        self.assertEqual((result["skipped_files"], result["issued_bytes"]), (2, 0))

    def test_a_changed_file_is_still_skipped(self) -> None:
        self.working_set()
        Path(self.files[0]).write_bytes(b"changed")
        with renumbered(16):
            result = readahead.replay(self.records, "key")
        self.assertEqual(result["skipped_files"], 1)

    def test_an_older_record_with_the_raw_number_still_replays_on_the_same_numbering(
        self,
    ) -> None:
        with mock.patch.object(readahead, "_dev_id", raw_device):
            self.working_set()  # written before this change
        self.assertEqual(readahead.replay(self.records, "key")["skipped_files"], 0)

    def test_a_record_stays_current_across_a_renumbering(self) -> None:
        record = self.order_record(self.order_rows())
        with renumbered(16):
            self.assertIsNone(
                readahead.freshness(record, self.root / "dyld", "none")["stale"]
            )
        with (
            renumbered(16),
            mock.patch.object(readahead, "_dev_id", lambda dev: FS + 1),
        ):
            self.assertEqual(
                readahead.freshness(record, self.root / "dyld", "none")["stale"],
                "files",
            )

    def test_the_shared_cache_a_record_names_is_the_same_one_after_a_renumbering(
        self,
    ) -> None:
        dyld = self.root / "dyld"
        (dyld / ("k" * 64)).mkdir(parents=True)
        cache = dyld / ("k" * 64) / readahead.CACHE_BASE
        cache.write_bytes(os.urandom(256 * 1024))
        self.files = [str(cache.resolve())]
        record = self.order_record(self.order_rows())
        with renumbered(16):
            self.assertIsNone(readahead.freshness(record, dyld, "k" * 64)["stale"])
        with (
            renumbered(16),
            mock.patch.object(readahead, "_dev_id", lambda dev: FS + 1),
        ):
            self.assertIsNotNone(readahead.freshness(record, dyld, "k" * 64)["stale"])

    def test_an_older_record_still_names_the_shared_cache_it_mapped_on_the_same_numbering(
        self,
    ) -> None:
        dyld = self.root / "dyld"
        (dyld / ("k" * 64)).mkdir(parents=True)
        cache = dyld / ("k" * 64) / readahead.CACHE_BASE
        cache.write_bytes(os.urandom(256 * 1024))
        self.files = [str(cache.resolve())]
        with mock.patch.object(readahead, "_dev_id", raw_device):
            record = self.order_record(self.order_rows())  # written before this change
        self.assertIsNone(readahead.freshness(record, dyld, "k" * 64)["stale"])

    def test_the_boot_replays_row_check_accepts_what_a_record_stores(self) -> None:
        st = os.stat(self.files[0])
        row = (0, self.files[0], FS, st.st_ino, st.st_size, st.st_mtime_ns, [(0, 4096)])
        self.assertIsNotNone(readahead._boot_entry(row, [self.root]))


class SharedToken(unittest.TestCase):
    def test_the_stored_number_is_the_file_system_id_of_the_shared_device_token(
        self,
    ) -> None:
        with mock.patch.object(
            readahead, "_DEVICE_TOKEN", [lambda dev: f"ext4:{FS:x}"]
        ):
            self.assertEqual(readahead._dev_id(2065), FS)
        with mock.patch.object(readahead, "_DEVICE_TOKEN", [raw_device]):
            self.assertEqual(readahead._dev_id(2065), 2065)

    def test_the_repository_layout_loads_verdicts_device_token(self) -> None:
        function = readahead._load_device_token()
        self.assertEqual(
            (function.__name__, Path(function.__code__.co_filename)),
            ("device_token", VERDICTS),
        )

    def test_the_installed_kit_layout_loads_verdicts_device_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp).resolve()
            (kit / "stack/tools").mkdir(parents=True)
            (kit / "frostline/runtime/ui-runtime-inputs").mkdir(parents=True)
            shutil.copy(TOOL, kit / "stack/tools/readahead.py")
            shutil.copy(
                VERDICTS, kit / "frostline/runtime/ui-runtime-inputs/verdicts.py"
            )
            shutil.copy(
                VERDICTS.with_name("store_trust.py"),
                kit / "frostline/runtime/ui-runtime-inputs/store_trust.py",
            )
            installed = load("readahead_installed", kit / "stack/tools/readahead.py")
            function = installed._load_device_token()
            self.assertEqual(function.__name__, "device_token")
            self.assertEqual(
                Path(function.__code__.co_filename),
                kit / "frostline/runtime/ui-runtime-inputs/verdicts.py",
            )


if __name__ == "__main__":
    unittest.main()
