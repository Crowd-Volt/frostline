"""lab 3 v196: stage_app names an unchanged app's staged copy from a tree verdict, without hashing a file or loading the machine's
file verdicts (MEASURED lab 3: loading them was 0.89 s of a 0.91 s stage_app, the largest CLI cost of a warm claim). The tree rule
is the verdict store's own (lstat identity of every entry, directories included, recorded only when nothing changed while the
full check ran); any change to the app goes back to the full check."""

from __future__ import annotations

import ast
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from frostline_appstage import stage_app

Record = dict[str, Any]

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
NAMES = {
    "stage_app",
    "_stage_app",
    "_hold_copy",
    "_mark_given",
    "_is_at",
    "rmtree_staged",
    "_force_rmtree",
    "_sweep_unfinished",
}
HELD: dict[str, int] = {}
CONSTS = {"GENERIC_KIND", "STAGE_APP_TREE", "_UNFINISHED"}


def verdicts_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "v196_verdicts", ROOT / "runtime/ui-runtime-inputs/verdicts.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    vars(module)["RACY_S"] = (
        0.0  # the test's files are seconds old; the racy-clean rule itself is the module's
    )
    module.Store._local = lambda self, dev: (
        True
    )  # the test's temporary filesystem (zfs on dev-box) stands in for ext4
    return module


class Fail(Exception):
    def __init__(self, kind: str, message: str, **extra: object) -> None:
        super().__init__(message)
        self.kind = kind


class Helper:
    """verdict_store's shape (store / trees / flush), on a test directory; counts how often the file verdicts were loaded"""

    def __init__(self, module: ModuleType, directory: Path) -> None:
        self.module, self.directory = module, directory
        self.full = self.tree = None
        self.full_loads = 0

    def store(self) -> object:
        if self.full is None:
            self.full_loads += 1
            self.full = self.module.Store(self.directory, [])
        return self.full

    def trees(self) -> object:
        if self.tree is None:
            self.tree = self.module.Store(self.directory, [], content=False)
        return self.tree

    def flush(self) -> None:
        for s in (self.full, self.tree):
            if s is not None:
                s.flush()


def load(apps: Path, helper: Helper) -> Record:
    tree = ast.parse((HERE.parent / "frostline_core.py").read_text())
    keep: list[ast.stmt] = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in NAMES)
        or (
            isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id in CONSTS for t in n.targets)
        )
    ]
    ns = {
        "os": os,
        "re": re,
        "json": json,
        "hashlib": hashlib,
        "fcntl": fcntl,
        "_HELD": HELD,
        "Path": Path,
        "Fail": Fail,
        "contextlib": contextlib,
        "time": time,
        "H": SimpleNamespace(
            is_registry_path=lambda _cfg, _path: False,
            FILED_BUILD="",
            OWN_COPY=None,
        ),
        "CFG": None,
        "APPS": apps,
        "_verdict_helper": lambda: helper,
    }
    exec(compile(ast.Module(body=keep, type_ignores=[]), "frostline.py", "exec"), ns)
    return ns


class StageAppTree(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.verdicts = root / "verdicts"
        self.verdicts.mkdir(mode=0o700)
        os.chmod(self.verdicts, 0o700)
        self.apps = root / "apps"
        self.apps.mkdir()
        self.app = root / "Demo.app"
        (self.app / "Frameworks").mkdir(parents=True)
        (self.app / "Info.plist").write_bytes(
            __import__("plistlib").dumps(
                {"CFBundleIdentifier": "dev.example.demo", "CFBundleExecutable": "Demo"}
            )
        )
        (self.app / "Demo").write_bytes(b"v1")
        (self.app / "Frameworks/lib.dylib").write_bytes(b"lib")
        self.module = verdicts_module()

    def stage(self) -> tuple[Path, str, Record, Helper]:
        helper = Helper(self.module, self.verdicts)  # a fresh CLI process
        d, digest, receipt = load(self.apps, helper)["stage_app"](self.app)
        return d, digest, receipt, helper

    def test_unchanged_app_is_named_without_the_file_verdicts(self) -> None:
        d1, digest1, receipt1, first = self.stage()
        self.assertEqual(first.full_loads, 1)
        d2, digest2, receipt2, second = self.stage()
        self.assertEqual((d2, digest2, receipt2), (d1, digest1, receipt1))
        self.assertEqual(second.full_loads, 0, "the 16 MB file verdicts were not read")
        self.assertEqual(
            hashlib.sha256((d2 / "receipt.json").read_bytes()).hexdigest(), digest2
        )

    def test_any_change_goes_back_to_the_full_check(self) -> None:
        _d1, digest1, _r, _h = self.stage()
        for change in (
            lambda: (self.app / "Demo").write_bytes(b"v2"),  # same size, new bytes
            lambda: (self.app / "Frameworks/new.dylib").write_bytes(
                b"n"
            ),  # an added entry
            lambda: os.chmod(self.app / "Frameworks/lib.dylib", 0o600),
        ):  # metadata only
            change()
            d, digest, receipt, helper = self.stage()
            self.assertEqual(helper.full_loads, 1)
            self.assertNotEqual(digest, digest1)
            self.assertEqual(
                hashlib.sha256((d / "receipt.json").read_bytes()).hexdigest(), digest
            )
            digest1 = digest
            _d, again, _r, helper = self.stage()
            self.assertEqual((again, helper.full_loads), (digest, 0))

    def test_a_removed_staged_copy_is_staged_again(self) -> None:
        d, digest, _r, _h = self.stage()
        shutil.rmtree(d)
        d2, digest2, _r, helper = self.stage()
        self.assertEqual((d2, digest2, helper.full_loads), (d, digest, 1))
        self.assertTrue((d2 / "expanded/Demo.app/Demo").is_file())

    def test_a_build_aside_is_not_answered_from_what_was_kept_for_its_path(
        self,
    ) -> None:
        """what is kept goes by the path, and another build lies there when this one is aside (frostline_appstage.filed_tree)"""
        theirs, digest, _r, _h = self.stage()
        aside = self.app.parent / "aside" / self.app.name
        shutil.copytree(self.app, aside)
        (aside / "Demo").write_bytes(b"v0")
        helper: Any = Helper(self.module, self.verdicts)
        mine, own, receipt = stage_app(
            self.app,
            self.apps,
            helper,
            shutil.rmtree,
            Fail,
            aside,
        )
        self.assertNotEqual((mine, own), (theirs, digest))
        self.assertEqual((mine / "expanded/Demo.app/Demo").read_bytes(), b"v0")
        self.assertEqual(receipt["app"], str(self.app))
        again, kept, _r, helper = self.stage()  # and the other's is not overwritten
        self.assertEqual((again, kept, helper.full_loads), (theirs, digest, 0))

    def test_tree_only_store_never_reads_or_writes_file_verdicts(self) -> None:
        full = self.module.Store(self.verdicts, [])
        full.sha(self.app / "Demo")
        full.flush()
        trees = self.module.Store(self.verdicts, [], content=False)
        self.assertIsNone(trees._files)
        before = sorted(p.name for p in self.verdicts.iterdir())
        self.assertEqual(
            trees.sha(self.app / "Demo"), hashlib.sha256(b"v1").hexdigest()
        )
        self.assertEqual((trees.hits, trees.recorded), (0, 0))
        trees.flush()
        self.assertEqual(sorted(p.name for p in self.verdicts.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
