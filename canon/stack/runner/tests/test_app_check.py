"""verify_app, the runner's check of an app's folder against its receipt before the app may start: every way in which a folder can
differ from its receipt is refused, and the check looks a path up whole only where a link could lead out of the app. Host-only;
the runner module is loaded from source."""

import hashlib
import importlib.util
import os
import shutil
import stat
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_app_check", ROOT / "runtime/app-runner/run.py"
)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def receipt_of(app: Path) -> dict[str, Any]:
    entries = []
    for p in sorted(app.rglob("*")):
        st = p.lstat()
        entry: dict[str, Any] = {
            "path": str(p.relative_to(app)),
            "mode": stat.S_IMODE(st.st_mode),
        }
        if stat.S_ISLNK(st.st_mode):
            entry.update(kind="symlink", target=os.readlink(p))
        elif stat.S_ISDIR(st.st_mode):
            entry.update(kind="directory")
        else:
            entry.update(
                kind="file",
                bytes=st.st_size,
                sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
            )
        entries.append(entry)
    return {"entries": entries}


class AppCheck(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.app = self.base / "A.app"
        (self.app / "Frameworks/F.framework").mkdir(parents=True)
        (self.app / "en.lproj").mkdir()
        (self.app / "A").write_bytes(b"program")
        (self.app / "Frameworks/F.framework/F").write_bytes(b"framework")
        for i in range(30):
            (self.app / f"en.lproj/{i}.strings").write_bytes(b"%d" % i)
        os.symlink("Frameworks/F.framework/F", self.app / "inside")
        os.symlink("Frameworks", self.app / "folder")
        self.receipt = receipt_of(self.app)

    def passes(self) -> bool:
        try:
            runner.verify_app(self.app, self.receipt)
        except (AssertionError, OSError):
            return False
        return True

    def test_the_app_of_the_receipt_passes_and_is_counted(self) -> None:
        self.assertEqual(
            runner.verify_app(self.app, self.receipt),
            {"entries": len(self.receipt["entries"]), "files_rehashed": 32},
        )

    def test_the_order_of_the_receipt_does_not_matter(self) -> None:
        self.receipt["entries"].reverse()
        self.assertTrue(self.passes())

    def test_every_difference_is_refused(self) -> None:
        inner = self.app / "Frameworks/F.framework/F"
        outside = self.base / "outside"
        outside.mkdir()
        shutil.copytree(self.app / "en.lproj", outside / "en.lproj")

        def bytes_differ() -> None:
            inner.write_bytes(b"FRAMEWORK")

        def folder_becomes_a_link_out() -> None:
            shutil.rmtree(self.app / "en.lproj")
            os.symlink(outside / "en.lproj", self.app / "en.lproj")

        def file_becomes_a_link_to_the_same_bytes() -> None:
            shutil.copy2(inner, outside / "F")
            inner.unlink()
            os.symlink(outside / "F", inner)

        def link_leads_elsewhere() -> None:
            (self.app / "inside").unlink()
            os.symlink("A", self.app / "inside")

        def file_becomes_a_fifo() -> None:
            mode = stat.S_IMODE(inner.stat().st_mode)
            inner.unlink()
            os.mkfifo(inner)
            os.chmod(inner, mode)

        changes: tuple[Callable[[], object], ...] = (
            bytes_differ,
            folder_becomes_a_link_out,
            file_becomes_a_link_to_the_same_bytes,
            link_leads_elsewhere,
            file_becomes_a_fifo,
            lambda: inner.write_bytes(b"longer than before"),
            lambda: inner.chmod(0o600),
            lambda: inner.unlink(),
            lambda: (self.app / "en.lproj/new.strings").write_bytes(b""),
            lambda: (self.app / "empty").mkdir(),
        )
        for i, change in enumerate(changes):
            with self.subTest(change=getattr(change, "__name__", i), i=i):
                kept = self.base / "kept"
                shutil.copytree(self.app, kept, symlinks=True)
                self.assertTrue(self.passes())
                change()
                self.assertFalse(self.passes())
                shutil.rmtree(self.app)
                kept.rename(self.app)
                shutil.rmtree(outside / "F", ignore_errors=True)
                (outside / "F").unlink(missing_ok=True)

    def test_a_link_out_of_the_app_is_refused_though_the_receipt_names_it(self) -> None:
        for target in ("../elsewhere", "/etc/hostname"):
            with self.subTest(target=target):
                where = self.app / "out"
                os.symlink(target, where)
                self.receipt = receipt_of(self.app)
                self.assertFalse(self.passes())
                where.unlink()

    def test_only_links_are_looked_up_whole(self) -> None:
        looked: list[Path] = []
        resolve = Path.resolve

        def noted(path: Path, strict: bool = False) -> Path:
            looked.append(path)
            return resolve(path, strict)

        with mock.patch.object(Path, "resolve", noted):
            runner.verify_app(self.app, self.receipt)
        self.assertEqual(sorted(p.name for p in looked), ["folder", "inside"])


if __name__ == "__main__":
    unittest.main()
