import hashlib
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from frostline_app_blobs import BlobStore, manifest_files, native_changed


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class AppBlobs(unittest.TestCase):
    def test_manifest_deduplicates_and_checks_path_hierarchy(self) -> None:
        row = [digest(b"hello"), 5, 0o644]
        self.assertEqual(manifest_files({"A": row, "B/C": row}), {row[0]: 5})
        for path in ("../A", "A/B", "C//D", "C\\D", "/A"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                manifest_files({"A": row, path: row})

    def test_store_evicts_old_blobs_and_validates_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = BlobStore(Path(temp), capacity=3 * 4097)
            with store.locked():
                for index, data in enumerate((b"a", b"b", b"c"), 1):
                    store.put(digest(data), 1, io.BytesIO(data))
                    os.utime(store.root / digest(data), (index, index))
                with self.assertRaisesRegex(ValueError, "hash mismatch"):
                    store.put(digest(b"d"), 1, io.BytesIO(b"e"))
                self.assertEqual(store.missing({digest(b"a"): 1}, touch=True), [])
                store.put(digest(b"d"), 1, io.BytesIO(b"d"))
                self.assertEqual(
                    store.missing(
                        {digest(item): 1 for item in (b"a", b"b", b"c", b"d")}
                    ),
                    [digest(b"b")],
                )
                self.assertEqual(len(list(Path(temp).glob("[0-9a-f]*"))), 3)

    def test_resource_only_guard_refuses_macho_and_signature_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            old, new = Path(temp, "old.app"), Path(temp, "new.app")
            old.mkdir()
            (old / "Demo").write_bytes(bytes.fromhex("cffaedfe") + b"executable")
            (old / "_CodeSignature").mkdir()
            (old / "_CodeSignature/CodeResources").write_bytes(b"sealed")
            (old / "main.jsbundle").write_bytes(b"original")
            shutil.copytree(old, new)
            (new / "main.jsbundle").write_bytes(b"edited")
            self.assertFalse(native_changed(old, new))
            (new / "_CodeSignature/CodeResources").write_bytes(b"modified")
            self.assertTrue(native_changed(old, new))
            (new / "_CodeSignature/CodeResources").write_bytes(b"sealed")
            (new / "Demo").write_bytes(bytes.fromhex("cffaedfe") + b"modified")
            self.assertTrue(native_changed(old, new))

    def test_case_collisions_and_chained_links_are_refused(self) -> None:
        row = [digest(b"x"), 1, 0o644]
        for rows in (
            {"Info.plist": row, "info.plist": row},
            {"Assets/one": row, "assets/two": row},
            {"a/b": ["symlink", ".."], "a/c": ["symlink", "b/../.."]},
            {"a": ["symlink", "b"], "b": ["symlink", "a"]},
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                manifest_files(rows)
        self.assertEqual(
            manifest_files(
                {"a": ["directory"], "a/b": row, "current": ["symlink", "a/b"]}
            ),
            {digest(b"x"): 1},
        )

    def test_batch_preserves_pinned_blobs_and_has_no_evict_on_bad_blob(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = BlobStore(Path(temp), capacity=2 * 4097)
            a, b, c, d = (digest(x) for x in (b"a", b"b", b"c", b"d"))
            with store.locked():
                store.put(a, 1, io.BytesIO(b"a"))
                store.put(b, 1, io.BytesIO(b"b"))
                os.utime(store.root / a, (1, 1))
                os.utime(store.root / b, (1, 1))
                with self.assertRaisesRegex(ValueError, "hash mismatch"):
                    store.put_batch({c: 1, d: 1}, [c, d], io.BytesIO(b"cx"))
                self.assertEqual(store.missing({a: 1, b: 1}), [])
                store.put_batch({a: 1, c: 1}, [c], io.BytesIO(b"c"))
                self.assertEqual(store.missing({a: 1, c: 1}), [])
                store.put(a, 1, io.BytesIO(b"a"))
                self.assertEqual(store.missing({a: 1, c: 1}), [])

    def test_read_verifies_blob_and_does_not_follow_symlinks(self) -> None:
        from frostline_app_blobs import BlobMiss, write_archive

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = BlobStore(root / "blobs")
            key = digest(b"a")
            with store.locked():
                store.put(key, 1, io.BytesIO(b"a"))
                stored = store.root / key
                self.assertEqual(stored.stat().st_mode & 0o777, 0o400)
                stored.chmod(0o600)
                stored.write_bytes(b"b")
                with self.assertRaises(BlobMiss):
                    write_archive(
                        store, root / "bad.tar", "Demo.app", {"file": [key, 1, 0o644]}
                    )
                self.assertFalse(stored.exists())
                target = root / "outside"
                target.write_bytes(b"a")
                stored.symlink_to(target)
                self.assertEqual(store.missing({key: 1}), [key])
                with self.assertRaises(BlobMiss):
                    write_archive(
                        store,
                        root / "bad-link.tar",
                        "Demo.app",
                        {"file": [key, 1, 0o644]},
                    )
                self.assertEqual(target.read_bytes(), b"a")

    def test_native_metadata_is_case_insensitive(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            old, new = Path(temp, "old"), Path(temp, "new")
            old.mkdir()
            new.mkdir()
            self.assertFalse(native_changed(old, new))
            for relative in ("info.plist", "_codesignature/CodeResources"):
                path = new / relative
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"native metadata")
                self.assertTrue(native_changed(old, new))
                path.unlink()
