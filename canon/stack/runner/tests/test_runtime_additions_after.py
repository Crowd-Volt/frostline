"""The end-of-run check of the runtime additions reads the installed copy in the device prefix by folder fd below the guest write
root: a FIFO at its name is refused at once instead of waited on, and a link there is refused, never hashed through. A plain
copy is compared as before. Host-only; run.py and additions.py from source."""

import hashlib
import importlib.util
import os
import tempfile
import threading
import types
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]


def load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner: Any = load(
    "provider_runner_additions_after", ROOT / "runtime/demoapp-launch/run.py"
)
additions: Any = load(
    "additions_after_under_test", ROOT / "runtime/ui-runtime-inputs/additions.py"
)

DATA = b"\xcf\xfa\xed\xfe trampolines"


def finishes(fn: Callable[[], Any], timeout: float = 10.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result or the exception it raised)"""
    box: list[Any] = []

    def call() -> None:
        try:
            box.append(fn())
        except BaseException as e:  # noqa: BLE001 - handed to the test
            box.append(e)

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    return bool(box), box[0] if box else None


class AdditionsAfter(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "demoapp-launch/r/20261213T000000Z-abcd/p"
        (self.prefix / "usr/lib").mkdir(parents=True)
        self.installed = self.prefix / additions.RELATIVE
        self.outside = base / "outside.dylib"
        self.outside.write_bytes(DATA)
        self.added = {
            "directory": str(base / "tree"),
            "receipt_sha256": "r",
            "resources": [],
            "installed": str(self.installed),
            "bytes": len(DATA),
        }
        verified = {
            "resources": [],
            "sha256": hashlib.sha256(DATA).hexdigest(),
            "bytes": len(DATA),
        }
        patch = mock.patch.object(
            additions, "verify", lambda directory, digest: verified
        )
        patch.start()
        self.addCleanup(patch.stop)

    def after(self) -> dict[str, Any]:
        return runner.runtime_additions_after(additions, self.added, self.prefix)

    def test_a_plain_installed_copy_is_compared(self) -> None:
        self.installed.write_bytes(DATA)
        self.assertTrue(self.after()["source_and_installed_unchanged_after"])
        self.installed.write_bytes(DATA[:-1] + b"!")
        with self.assertRaises(AssertionError):
            self.after()

    def test_a_fifo_at_the_installed_name_is_refused_at_once(self) -> None:
        os.mkfifo(self.installed)
        done, got = finishes(self.after)
        self.assertTrue(done, "the check waited on a FIFO")
        self.assertIsInstance(got, OSError)

    def test_a_link_at_the_installed_name_is_refused(self) -> None:
        for name in (additions.RELATIVE, "usr/lib"):
            with self.subTest(link=name):
                self.setUp()
                link = self.prefix / name
                if name == "usr/lib":
                    os.rmdir(link)
                    (self.outside.parent / "lib").mkdir()
                    (self.outside.parent / "lib" / self.installed.name).write_bytes(
                        DATA
                    )
                    os.symlink(self.outside.parent / "lib", link)
                else:
                    os.symlink(self.outside, link)
                done, got = finishes(self.after)
                self.assertTrue(done)
                self.assertIsInstance(got, OSError)

    def test_a_copy_larger_than_its_pinned_size_is_refused(self) -> None:
        self.installed.write_bytes(DATA + b"more")
        with self.assertRaises(OSError):
            self.after()


class AdditionsAfterOwnRead(AdditionsAfter):
    """a harness that passes no digest: additions.after reads the installed copy itself, never through a link at its name,
    never waiting on a FIFO, and only a regular file with one link of at most its pinned size"""

    def after(self) -> dict[str, Any]:
        return additions.after(self.added)

    def test_a_link_at_the_installed_name_is_refused(self) -> None:
        os.symlink(self.outside, self.installed)
        done, got = finishes(self.after)
        self.assertTrue(done)
        self.assertIsInstance(got, OSError)

    def test_a_hard_linked_installed_copy_is_refused(self) -> None:
        os.link(self.outside, self.installed)
        with self.assertRaises(OSError):
            self.after()


if __name__ == "__main__":
    unittest.main()
