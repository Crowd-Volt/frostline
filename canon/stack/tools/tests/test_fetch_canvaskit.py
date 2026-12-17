"""kit/fetch_canvaskit.py: only the pinned archive's two pinned files reach CACHE/canvaskit."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

KIT = Path(__file__).resolve().parents[2] / "kit"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "fetch_canvaskit_under_test", KIT / "fetch_canvaskit.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


JS, WASM = b"var CanvasKitInit;", b"\0asm\1\0\0\0"


def archive(path: Path, members: dict[str, bytes], links: tuple[str, ...] = ()) -> str:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tf.addfile(info)
    return sha(path.read_bytes())


class FetchCanvasKit(unittest.TestCase):
    def setUp(self) -> None:
        self.fc = load()
        vars(self.fc)["FILES"] = {
            "canvaskit.js": sha(JS),
            "canvaskit.wasm": sha(WASM),
        }  # the fakes' pin
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cache = self.tmp / "cache"
        self.cache.mkdir()
        self.tgz = self.tmp / "ck.tgz"

    def test_the_two_pinned_files_are_kept_and_nothing_else(self) -> None:
        pin = archive(
            self.tgz,
            {
                "package/bin/canvaskit.js": JS,
                "package/bin/canvaskit.wasm": WASM,
                "package/bin/other.js": b"no",
                "package/types/index.d.ts": b"no",
            },
        )
        target = self.fc.build(self.cache, self.tgz, pin)
        self.assertEqual(
            sorted(p.name for p in target.iterdir()), ["canvaskit.js", "canvaskit.wasm"]
        )
        self.assertEqual((target / "canvaskit.wasm").read_bytes(), WASM)
        self.assertEqual(self.fc.canvaskit_dir(self.cache), target)

    def test_another_archive_is_refused_before_it_is_opened(self) -> None:
        archive(
            self.tgz,
            {"package/bin/canvaskit.js": JS, "package/bin/canvaskit.wasm": WASM},
        )
        with self.assertRaisesRegex(SystemExit, "not the pinned archive"):
            self.fc.build(self.cache, self.tgz, "0" * 64)
        self.assertFalse((self.cache / "canvaskit").exists())

    def test_a_changed_file_is_refused_and_the_old_copy_stays(self) -> None:
        pin = archive(
            self.tgz,
            {"package/bin/canvaskit.js": JS, "package/bin/canvaskit.wasm": WASM},
        )
        self.fc.build(self.cache, self.tgz, pin)
        pin = archive(
            self.tgz,
            {"package/bin/canvaskit.js": JS, "package/bin/canvaskit.wasm": WASM + b"x"},
        )
        with self.assertRaisesRegex(
            SystemExit, "canvaskit.wasm is not the pinned file"
        ):
            self.fc.build(self.cache, self.tgz, pin)
        self.assertEqual(
            (self.cache / "canvaskit" / "canvaskit.wasm").read_bytes(), WASM
        )

    def test_a_link_or_a_missing_file_is_refused(self) -> None:
        pin = archive(
            self.tgz,
            {"package/bin/canvaskit.js": JS},
            links=("package/bin/canvaskit.wasm",),
        )
        with self.assertRaisesRegex(SystemExit, "not a regular file"):
            self.fc.build(self.cache, self.tgz, pin)
        pin = archive(self.tgz, {"package/bin/canvaskit.js": JS})
        with self.assertRaisesRegex(SystemExit, "has no canvaskit.wasm"):
            self.fc.build(self.cache, self.tgz, pin)

    def test_an_extra_file_in_the_cache_fails_the_check(self) -> None:
        pin = archive(
            self.tgz,
            {"package/bin/canvaskit.js": JS, "package/bin/canvaskit.wasm": WASM},
        )
        target = self.fc.build(self.cache, self.tgz, pin)
        (target / "planted.js").write_bytes(b"x")
        with self.assertRaisesRegex(SystemExit, "holds"):
            self.fc.canvaskit_dir(self.cache)


if __name__ == "__main__":
    unittest.main()
