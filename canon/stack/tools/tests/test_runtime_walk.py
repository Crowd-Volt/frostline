"""The walk over the iOS runtime that the runner leaves to the kit's helper while it prepares the rest: the helper's answer is the verdict
store's own, byte for byte; without one the store walks itself; and what the runner took from the last full check holds only when the
identity is the one of that check, before a view of the runtime is chosen."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(HERE))

from test_resident_worker import worker_binary  # noqa: E402
from test_runner_park_state import runner  # noqa: E402


def verdicts() -> Any:  # noqa: ANN401 - a module loaded by its path
    path = ROOT / "runtime/ui-runtime-inputs/verdicts.py"
    spec = importlib.util.spec_from_file_location("walk_verdicts", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    vars(module)["LOCAL_FS"] = frozenset(module._mount_types().values())
    return module


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.V, self.d = verdicts(), Path(tmp.name)
        self.tree = self.d / "runtime"
        for rel in ("a/b/c", "a-b", "a/B", "Z", "\u00e9/\u4e2d"):
            (self.tree / rel).mkdir(parents=True)
            (self.tree / rel / "file one").write_text(rel)
        (self.tree / "a/link").symlink_to("../gone")
        os.link(self.tree / "Z/file one", self.tree / "Z/second")
        (self.d / "store").mkdir(mode=0o700)
        self.store = self.V.Store(self.d / "store", [])
        self.assertTrue(self.store.enabled, self.store.reason)

    def helper(self, text: str) -> Path:
        path = self.d / f"helper-{len(text)}"
        path.write_text("#!/bin/sh\n" + text)
        path.chmod(0o700)
        return path


class TheAnswer(Case):
    def test_the_helpers_is_the_stores_own(self) -> None:
        mine = self.store.tree_identity(self.tree)
        self.assertEqual(mine[1], 15)
        with mock.patch.object(
            self.store, "tree_identity", side_effect=AssertionError("it walked itself")
        ):
            for root in (self.tree, self.d / "by-link"):
                if root != self.tree:
                    root.symlink_to(self.tree)
                self.assertEqual(
                    self.V.Walk(self.store, root, worker_binary()).result(), mine
                )

    def test_without_a_right_answer_the_store_walks(self) -> None:
        mine = self.store.tree_identity(self.tree)
        for text in (
            "exit 1",
            f"echo {'0' * 64} 3; exit 1",
            "echo no",
            f"echo {'0' * 64}",
            f"echo {'0' * 64} 3 4",
            "kill -9 $$",
        ):
            self.assertEqual(
                self.V.Walk(self.store, self.tree, self.helper(text)).result(),
                mine,
                text,
            )
        self.assertEqual(
            self.V.Walk(self.store, self.tree, self.d / "none").result(), mine
        )

    def test_a_file_system_without_a_clock_of_its_own_gets_no_identity(self) -> None:
        self.V.LOCAL_FS = frozenset()
        self.assertEqual(
            self.V.Walk(
                self.store, self.tree, self.helper("echo never; touch ran")
            ).result(),
            (None, 0),
        )

    def test_it_runs_beside_its_caller(self) -> None:
        began = time.monotonic()
        walk = self.V.Walk(self.store, self.tree, self.helper("sleep 1; exit 1"))
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertFalse(walk.ended(0))
        self.assertTrue(walk.ended(5))
        self.assertGreater(time.monotonic() - began, 0.9)
        walk.result()
        self.assertTrue(walk.ended(0))  # also once it is reaped, or never ran
        self.assertTrue(self.V.Walk(self.store, self.tree, self.d / "none").ended(5))


class TheRunner(Case):
    """runtime_walk_start and runtime_settle of run.py"""

    def setUp(self) -> None:
        super().setUp()
        self.runner: Any = runner()
        self.runtime = {"receipt_sha256": "r", "manifest_sha256": "m"}

    def settle(
        self,
        recorded: str | None,
        verified: dict[str, Any] | Exception | None = None,
    ) -> tuple[dict, dict, int]:
        asked: list[int] = []

        def verify() -> dict[str, object]:
            asked.append(1)
            if isinstance(verified, Exception):
                raise verified
            return verified or {}

        owed = {"step": {"verdict": "kept"}, "identity": recorded, "verify": verify}
        integrity: dict[str, object] = {}
        walk = self.V.Walk(self.store, self.tree, worker_binary())
        self.runner.runtime_settle(owed, walk, self.runtime, integrity)
        return owed["step"], integrity, len(asked)

    def test_the_same_tree_needs_no_check(self) -> None:
        identity, n = self.store.tree_identity(self.tree)
        step, integrity, asked = self.settle(identity)
        self.assertEqual(
            step, {"verdict": "hit", "tree_entries": n, "tree_identity": identity}
        )
        self.assertEqual((integrity, asked), ({"runtime_tree": identity}, 0))

    def test_another_tree_is_checked_in_full_before_anything_uses_it(self) -> None:
        good = {"pass": True, "receipt_sha256": "r", "manifest_sha256": "m"}
        identity = self.store.tree_identity(self.tree)[0]
        (self.tree / "Z/second").chmod(0o600)
        step, integrity, asked = self.settle(identity, good)
        self.assertEqual((step["verdict"], asked), ("changed since", 1))
        self.assertEqual(
            integrity["runtime_tree"], self.store.tree_identity(self.tree)[0]
        )
        for bad in (
            {},
            dict(good, **{"pass": 1}),
            dict(good, receipt_sha256="x"),
            dict(good, manifest_sha256="x"),
        ):
            with self.assertRaisesRegex(RuntimeError, "not the one that was installed"):
                self.settle(identity, bad)
        with self.assertRaises(subprocess.CalledProcessError):
            self.settle(identity, subprocess.CalledProcessError(1, "verify"))

    def test_a_full_check_that_has_run_owes_nothing(self) -> None:
        self.runner.runtime_settle({}, None, self.runtime, {})

    def test_when_the_helper_is_asked(self) -> None:
        home = self.d / "home"
        (home / "stack/tools").mkdir(parents=True)
        args = SimpleNamespace(runtime_composition=self.tree)
        start = self.runner.runtime_walk_start
        with mock.patch.dict(os.environ, {"FROSTLINE_HOME": str(home)}):
            self.assertIsNone(start(args, self.store, self.V))  # a kit without it
            (home / "stack/tools/frostline-resident").symlink_to(worker_binary())
            walk = start(args, self.store, self.V)
            self.assertEqual(walk.result(), self.store.tree_identity(self.tree))
            self.assertIsNone(
                start(SimpleNamespace(runtime_composition=None), self.store, self.V)
            )
            self.assertIsNone(
                start(
                    SimpleNamespace(runtime_composition=self.d / "none"),
                    self.store,
                    self.V,
                )
            )
            self.assertIsNone(start(args, None, None))
            self.store.enabled = False
            self.assertIsNone(start(args, self.store, self.V))
            self.store.enabled = True
            with mock.patch.dict(os.environ, {"FROSTLINE_DEV_OVERLAY_EXPECTED": "1"}):
                self.assertIsNone(start(args, self.store, self.V))

    def test_what_was_kept_is_for_the_same_binding_and_not_for_ever(self) -> None:
        store = self.store
        with mock.patch.object(self.V, "RACY_S", -1):
            before = store.tree_identity(self.tree)
            self.assertTrue(
                store.tree_record("runtime-before", ["b"], self.tree, before, b"said")
            )
        self.assertEqual(store.tree_kept("runtime-before", ["b"]), (b"said", before[0]))
        self.assertIsNone(store.tree_kept("runtime-before", ["c"]))
        self.assertIsNone(store.tree_kept("other", ["b"]))
        with mock.patch.object(self.V, "MAX_AGE_S", 0):
            self.assertIsNone(store.tree_kept("runtime-before", ["b"]))
        (self.tree / "Z/second").chmod(0o600)
        self.assertEqual(
            store.tree_lookup("runtime-before", ["b"], self.tree, before)[0], b"said"
        )  # the caller's own word
        self.assertIsNone(store.tree_lookup("runtime-before", ["b"], self.tree)[0])


if __name__ == "__main__":
    unittest.main()
