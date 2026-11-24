import hashlib
import io
import lzma
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_app_blobs as app_blobs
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

    def test_wire_entries_reject_invalid_lengths_and_patch_metadata(self) -> None:
        key, base = digest(b"target"), digest(b"base")
        invalid = (
            ({key: 10}, [key, key], 20),
            ({key: 10}, [key], 9),
            ({key: 10}, [[key, True]], 1),
            ({key: 10}, [[key, 0]], 0),
            ({key: 10}, [[key, 1035]], 1035),
            ({key: 10}, [[key, 5, "bad", 4]], 5),
            ({key: 10}, [[key, 5, base, 0]], 5),
            ({key: 10}, [[key, 5, base, (64 << 20) + 1]], 5),
            ({key: (64 << 20) + 1}, [[key, 5, base, 4]], 5),
        )
        for blobs, entries, length in invalid:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                app_blobs.wire_entries(blobs, entries, length)

    def test_single_standard_zstd_frame_is_required(self) -> None:
        # Standard frame, no content size, 1 KiB window, one one-byte raw block.
        frame = bytes.fromhex("28b52ffd0000090000") + b"a"
        foreign = lzma.compress(b"ordinary fixture")
        app_blobs.validate_zstd_frame(io.BytesIO(frame), len(frame), 1)
        for payload in (
            b"\x00" + frame[1:],  # otherwise valid header with the wrong magic
            foreign,
            frame + foreign,
            frame + frame,
            frame[:-1],
            frame + b"x",
            frame[:4] + b"\x08" + frame[5:],
            frame[:5] + b"\x90" + frame[6:],  # 256 MiB window
            frame[:6] + b"\x0f" + frame[7:],  # reserved block type
            frame[:4] + b"\x04" + frame[5:],  # checksum flag without checksum
            bytes.fromhex("28b52ffd2002090000") + b"a",  # wrong content size
        ):
            with self.subTest(prefix=payload[:10]), self.assertRaises(ValueError):
                app_blobs.validate_zstd_frame(io.BytesIO(payload), len(payload), 1)

    def test_decoder_limits_output_and_kills_a_stalled_child(self) -> None:
        frame = bytes.fromhex("28b52ffd0000090000") + b"a"
        key = digest(b"a")
        for script, message in (
            ("import sys; sys.stdout.write('ab')", "expanded size"),
            ("import time; time.sleep(60)", "deadline"),
        ):
            with (
                tempfile.TemporaryDirectory() as temp,
                mock.patch.object(app_blobs.shutil, "which", return_value="zstd"),
                mock.patch.object(app_blobs, "DECODE_TIMEOUT_S", 0.5),
            ):
                store = BlobStore(Path(temp))
                with (
                    store.locked(),
                    mock.patch.object(
                        app_blobs.subprocess, "Popen", wraps=subprocess.Popen
                    ) as spawn,
                ):

                    def child(
                        command: list[str],
                        *,
                        script_text: str = script,
                        **kwargs: object,
                    ) -> subprocess.Popen[bytes]:
                        self.assertIn("-M128MB", command)
                        self.assertIn("--single-thread", command)
                        return spawn([sys.executable, "-c", script_text], **kwargs)

                    with self.assertRaisesRegex(ValueError, message):
                        store.put_batch(
                            {key: 1},
                            [key],
                            io.BytesIO(frame),
                            wire={key: (len(frame), ())},
                            spawn=child,
                        )
                    self.assertFalse(store.blob_path(key).exists())
                    self.assertEqual(list(store.root.glob(".partial-*")), [])

    @unittest.skipUnless(shutil.which("zstd"), "zstd is unavailable")
    def test_bad_patch_base_size_preserves_blob_and_corruption_is_evicted(self) -> None:
        base = random.Random(0).randbytes(10000)
        target = base + b"edit"
        old, new = digest(base), digest(target)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            reference, source = root / "reference", root / "source"
            reference.write_bytes(base)
            source.write_bytes(target)
            frame = subprocess.check_output(
                ["zstd", "-qc", f"--patch-from={reference}", str(source)],
                stderr=subprocess.DEVNULL,
            )
            store = BlobStore(root / "cache")
            with store.locked():
                store.put(old, len(base), io.BytesIO(base))
                with (
                    self.assertRaises(app_blobs.BlobMiss),
                    store.open(old, len(base) + 1),
                ):
                    pass
                blob = store.blob_path(old)
                self.assertEqual(blob.read_bytes(), base)
                blob.chmod(0o600)
                blob.write_bytes(b"x" * len(base))
                with self.assertRaisesRegex(app_blobs.BlobMiss, "hash mismatch"):
                    store.put_batch(
                        {new: len(target)},
                        [new],
                        io.BytesIO(frame),
                        wire={new: (len(frame), (old, len(base)))},
                    )
                self.assertFalse(blob.exists())
                self.assertEqual(list(store.root.glob(".partial-*")), [])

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
