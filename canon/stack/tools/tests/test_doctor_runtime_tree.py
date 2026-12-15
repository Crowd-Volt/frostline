"""`frostline doctor` checks the composed runtime with the tree verifier every launch runs first (runtime-before), so a tree
the launch refuses fails doctor and the installer's Self-test instead of every `up` (dogfood 12-14: the tree root took the
installer's umask, doctor said ready, and each launch ended in about 2 s).
Run: python3 -m unittest canon/stack/tools/tests/test_doctor_runtime_tree.py"""

import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import frostline_hostcheck as HC  # noqa: E402

MT = 1778107543000000000
DATA = b"<plist/>"


class DoctorRuntimeTree(unittest.TestCase):
    def setUp(self) -> None:
        verifier = HC._tree_verifier()
        if verifier is None:
            self.skipTest("no tree verifier (runtime/arm-inputs) in this tree")
        self.verifier: ModuleType = verifier
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / "derived/runtime"
        tree = self.dest / "simruntime"
        (tree / "Contents").mkdir(parents=True)
        (tree / "Contents/Info.plist").write_bytes(DATA)
        os.chmod(tree / "Contents/Info.plist", 0o644)
        os.utime(tree / "Contents/Info.plist", ns=(MT, MT))
        os.chmod(tree / "Contents", 0o775)
        os.utime(tree / "Contents", ns=(MT, MT))
        os.chmod(tree, 0o775)
        entries = [
            {
                "path": "Contents",
                "type": "dir",
                "mode": 0o40775,
                "mtime_ns": MT,
                "uid": 0,
                "gid": 80,
            },
            {
                "path": "Contents/Info.plist",
                "type": "file",
                "mode": 0o100644,
                "mtime_ns": MT,
                "uid": 0,
                "gid": 80,
                "size": len(DATA),
                "sha256": hashlib.sha256(DATA).hexdigest(),
            },
        ]
        trailer = {
            "counts": {"dir": 1, "file": 1, "symlink": 0},
            "excluded_contents": [],
            "root": {"gid": 80, "mode": 0o40775, "mtime_ns": MT, "uid": 0},
            "trailer": True,
        }
        lines = [json.dumps({"kind": "ui-runtime-combined-manifest", "schema": 1})] + [
            json.dumps(e) for e in entries
        ]
        (self.dest / "manifest.jsonl").write_text(
            "\n".join([*lines, json.dumps(trailer)]) + "\n"
        )
        self.machine = {"derived": {"runtime": {"path": str(self.dest)}}}

    def check(self) -> dict[str, Any]:
        got = HC.runtime_tree_check(self.machine, self.verifier)
        assert got is not None
        return got

    def test_a_tree_that_matches_its_manifest_is_ok(self) -> None:
        got = self.check()
        self.assertEqual(
            (got["name"], got["status"], got["fix"]), ("runtime tree", "ok", None)
        )
        self.assertEqual(got["saw"], "2 entries match the manifest")

    def test_a_root_that_took_the_umask_fails_with_the_installer_as_its_fix(
        self,
    ) -> None:
        os.chmod(self.dest / "simruntime", 0o755)
        got = self.check()
        self.assertEqual(got["status"], "fail")
        self.assertIn(
            "(first: mode of the tree root); every launch refuses this tree", got["saw"]
        )
        self.assertIn("sudo bash ./install-*.sh --yes", got["fix"])

    def test_a_changed_file_fails(self) -> None:
        f = self.dest / "simruntime/Contents/Info.plist"
        os.chmod(f, 0o600)
        got = self.check()
        self.assertEqual(got["status"], "fail")
        self.assertIn("first: mode of Contents/Info.plist", got["saw"])

    def test_an_unreadable_manifest_fails_and_no_record_is_no_row(self) -> None:
        (self.dest / "manifest.jsonl").unlink()
        got = self.check()
        self.assertEqual(got["status"], "fail")
        self.assertIn("cannot check", got["saw"])
        self.assertIsNone(HC.runtime_tree_check({}, self.verifier))
        self.assertIsNone(HC.runtime_tree_check({"derived": {}}, self.verifier))

    def test_the_kit_and_the_repository_share_one_verifier(self) -> None:
        self.assertTrue(stat.S_ISREG(Path(str(self.verifier.__file__)).stat().st_mode))
        self.assertTrue(hasattr(self.verifier, "verify_tree"))

    def test_an_extra_entry_is_named(self) -> None:
        (self.dest / "simruntime/Contents/extra").write_bytes(b"x")
        os.utime(self.dest / "simruntime/Contents", ns=(MT, MT))
        got = self.check()
        self.assertEqual(got["status"], "fail")
        self.assertIn("first: unlisted entry of Contents/extra", got["saw"])

    def test_a_kit_never_loads_a_verifier_from_the_folder_above_it(self) -> None:
        src = Path(str(self.verifier.__file__)).read_text()
        for top, found in (("kit", False), ("canon", True)):
            with self.subTest(layout=top):
                root = Path(self.tmp.name) / ("box-" + top)
                (root / top / "stack/tools").mkdir(parents=True)
                (root / "runtime/arm-inputs").mkdir(parents=True)
                (root / "runtime/arm-inputs/verify_extract.py").write_text(src)
                fake = root / top / "stack/tools/frostline_hostcheck.py"
                with mock.patch.object(HC, "__file__", str(fake)):
                    self.assertEqual(HC._tree_verifier() is not None, found)

    def test_doctor_shows_the_row_for_the_runtime_it_records(self) -> None:
        state = Path(self.tmp.name) / "state"
        base = Path(self.tmp.name) / "base"
        state.mkdir()
        base.mkdir()
        (base / "receipt.json").write_text("{}")
        machine = dict(self.machine, runtime_base={"path": str(base)})
        (state / "machine.json").write_text(json.dumps(machine))
        os.chmod(self.dest / "simruntime", 0o755)
        cfg = SimpleNamespace(
            state=str(state), installed=False, cache=str(state), stack=str(HERE.parent)
        )
        with mock.patch.object(HC, "_tree_verifier", return_value=self.verifier):
            rows = {c["name"]: c for c in HC.run(cfg)["checks"]}
        self.assertEqual(rows["runtime tree"]["status"], "fail", rows.get("runtime"))
        self.assertIn("mode of the tree root", rows["runtime tree"]["saw"])


if __name__ == "__main__":
    unittest.main()
